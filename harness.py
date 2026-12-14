"""Keystone: a staged engineering harness.

    survey (deterministic) -> plan -> build -> verify -> repair -> seal

Each phase has a deadline taken from the task's own time limit. The build phase
writes deliverables early and keeps the last summary in `session.final_message`,
and the seal runs in a `finally` block, so even a cancelled task still sends
graders a useful message naming the files on disk.
"""

from __future__ import annotations

import json
import re
import shlex
import time

import deliverables
import taskbridge
from agent import Agent, Model
from agent_config import Config
from prompts import (
    MEMO,
    MCP_HINT,
    PLANNER,
    SEAL,
    VERIFIER,
    WORKER,
    seal_brief,
    verifier_brief,
    worker_brief,
)
from shape import Shape, classify
from state import Manifest, phases
from tools import ALL_TOOLS, READ_ONLY, Toolbox, permitted

# One shell survey of the task container. It runs before any model call, so the
# first prompt already contains the real file list and the available tooling.
RECON = r"""printf '== pwd ==\n'; pwd
printf '\n== tree ==\n'; find . -maxdepth 3 -not -path './.git/*' -printf '%y %10s %p\n' 2>/dev/null | head -200
printf '\n== extensions ==\n'; find . -maxdepth 4 -type f -not -path './.git/*' 2>/dev/null | sed 's/.*\.//' | sort | uniq -c | sort -rn | head -15
printf '\n== commands ==\n'; for t in python3 pip3 pandoc libreoffice soffice pdftotext pdfinfo unzip git jq gs convert; do command -v "$t" >/dev/null 2>&1 && printf '%s ' "$t"; done; echo
printf '\n== python modules ==\n'
PY=$(command -v python3 || command -v python)
if [ -n "$PY" ]; then
"$PY" - <<'PY' 2>/dev/null || echo '(probe failed)'
import importlib.util
mods = ("numpy pandas scipy sympy matplotlib openpyxl docx pypdf fitz ezdxf ifcopenshell "
        "trimesh shapely reportlab xlsxwriter pptx PIL").split()
print(" ".join(m for m in mods if importlib.util.find_spec(m)) or "(none)")
PY
else echo '(no python interpreter)'; fi
"""


async def recon(session: taskbridge.Session) -> str:
    """Lists the task's files and available tooling with one command."""
    try:
        result = await session.exec(RECON, timeout_sec=120)
        text = (result.get("output") or "").strip()
        return text[:20_000] or "(the workdir is empty)"
    except taskbridge.TaskError as exc:
        return f"(survey failed: {exc})"


async def probe_paths(
    session: taskbridge.Session, paths: list[str]
) -> dict[str, int]:
    """Returns the size of every path that exists, including files made by bash."""
    if not paths:
        return {}
    script = "stat -c '%s %n' " + " ".join(shlex.quote(path) for path in paths)
    try:
        result = await session.exec(script, timeout_sec=60)
    except (taskbridge.TaskError, taskbridge.Cancelled):
        return {}
    found: dict[str, int] = {}
    for line in (result.get("output") or "").splitlines():
        parts = line.strip().split(maxsplit=1)
        if len(parts) == 2 and parts[0].isdigit():
            found[parts[1]] = int(parts[0])
    return found


SCRIPT_TIMEOUT_SEC = 120
# read_file stops at 10 MB, so a bigger deliverable is checked over bash instead.
MAX_CHECK_BYTES = 9_000_000
# A missing script folder is its own cause, not a script that failed.
NO_FOLDER = 66


async def run_scripts(
    session: taskbridge.Session,
    manifest: Manifest,
    checked: list[str],
    named: set[str],
) -> list[str]:
    """Runs each named `.py` deliverable, because a grader may execute it.

    A script that compiles can still fail on an import or on a missing output.
    It runs in its own folder with a bounded timeout. Only a non-zero exit is
    reported, with enough output for the model to judge the cause; the task may
    say the grader runs it with arguments or from another folder.
    """
    issues: list[str] = []
    for path in [p for p in checked if p.lower().endswith(".py")][:3]:
        folder, _, name = path.rpartition("/")
        command = (
            'PY=$(command -v python3 || command -v python); '
            '[ -n "$PY" ] || { echo "no python interpreter on PATH"; exit 127; }; '
            f"cd {shlex.quote(folder or session.workdir)} || exit {NO_FOLDER}; "
            f"timeout {SCRIPT_TIMEOUT_SEC} "
            f'"$PY" {shlex.quote(name)}'
        )
        kind = (
            "the grader runs this script"
            if path in named
            else "this written script is not named by the task"
        )
        try:
            result = await session.exec(command, timeout_sec=SCRIPT_TIMEOUT_SEC + 30)
        except taskbridge.TaskError as exc:
            issues.append(f"{path}: {kind}; it could not start ({exc})")
            continue
        code = int(result.get("exit_code") or 0)
        if code == 0:
            continue
        if code == NO_FOLDER:
            issues.append(f"{path}: {kind}; its folder does not exist")
            continue
        tail = (result.get("output") or "").strip()[-1200:]
        reason = "timed out" if code == 124 or result.get("timed_out") else f"exit {code}"
        issues.append(
            f"{path}: {kind}; it failed ({reason}): "
            + (tail or "(no output)")
            + ". If the task runs it with arguments or from another folder, "
            "check that first."
        )
    return issues


async def folder_issues(
    session: taskbridge.Session, manifest: Manifest
) -> list[str]:
    """Returns a problem for each folder the task names that is missing or empty.

    A rubric grader reads a folder, so an empty folder scores nothing even when
    the memo is good. A file check cannot see this, because a folder has no
    bytes to open.
    """
    issues: list[str] = []
    for folder in manifest.folders[:6]:
        prefix = folder.rstrip("/") + "/"
        # A written file inside the folder proves it is not empty, so the
        # listing is skipped and a stub session cannot report a false miss.
        if any(path.startswith(prefix) for path in manifest.written):
            continue
        command = f"ls -A {shlex.quote(folder)} 2>/dev/null | head -5"
        try:
            result = await session.exec(command, timeout_sec=60)
        except taskbridge.TaskError:
            issues.append(f"{folder}: cannot be listed; check it with bash")
            continue
        if not (result.get("output") or "").strip():
            issues.append(
                f"{folder}: the task asks for this folder, but it is empty or "
                "does not exist"
            )
    return issues


async def check_written(session: taskbridge.Session, manifest: Manifest) -> list[str]:
    """Opens the named deliverables and returns the ones that are not usable.

    Only paths the task names are checked. A scratch file must not fail the
    round; when the task names no file, every written file is a deliverable.
    """
    named = [path for path in manifest.candidates if path in manifest.written]
    checked = named or list(manifest.written)
    issues: list[str] = []
    for path in checked[:12]:
        size = manifest.written.get(path, 0)
        if size > MAX_CHECK_BYTES:
            issues.append(
                f"{path}: {size:,} bytes is too large to open whole; check its "
                "structure with bash (unzip -l, head -c) before you finish"
            )
            continue
        try:
            raw = await session.read_file(path)
        except taskbridge.TaskError as exc:
            issues.append(f"{path}: cannot be read ({exc})")
            continue
        report = deliverables.inspect(path, raw)
        if report.ok:
            continue
        detail = "; ".join(report.problems[:4]) or report.summary
        issues.append(f"{path}: {detail}")
    issues += await folder_issues(session, manifest)
    issues += await run_scripts(session, manifest, checked, set(named))
    return issues


def shape_note(figure: Shape) -> str:
    """Explains to the planner how this task is graded."""
    lines = [f"# Deliverable shape\nGraded as: {figure.kind}."]
    lines += [f"- {reason}" for reason in figure.reasons]
    if figure.final_message:
        lines.append("- The grader also reads the final message: write it as a memo.")
    return "\n".join(lines) + "\n\n"


def issues_text(issues: list[str], limit: int = 8) -> str:
    """Formats harness issues for a prompt, and says how many are not shown."""
    lines = [f"- {issue}" for issue in issues[:limit]]
    if len(issues) > limit:
        lines.append(f"- ... and {len(issues) - limit} more problems of the same kind")
    return "\n".join(lines)


def _verdict(raw: str) -> tuple[bool, str]:
    """Reads the verifier's JSON answer; falls back to PASS/FAIL detection."""
    text = raw.strip()
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            data = json.loads(text[start : end + 1])
            passed = str(data.get("verdict", "")).strip().upper() == "PASS"
            gaps = data.get("gaps") or []
            checked = data.get("checked") or []
            body = "verdict: " + ("PASS" if passed else "FAIL")
            if checked:
                body += "\nchecked:\n" + "\n".join(f"- {c}" for c in checked[:20])
            if gaps:
                body += "\nremaining gaps:\n" + "\n".join(f"- {g}" for g in gaps[:20])
            return passed, body
        except (ValueError, AttributeError):
            pass
    cleaned = re.sub(r"[*_`. ]", "", text).upper()
    return cleaned.startswith("PASS"), text[:4000]


def summary_from(
    manifest: Manifest,
    verdict: str,
    agent_text: str,
    issues: list[str] | None = None,
) -> str:
    """Builds a closing summary that always names every delivered file."""
    parts = ["## Delivered files\n" + manifest.files_text()]
    if issues:
        parts.append(
            "## Deliverable check\n" + "\n".join(f"- {item}" for item in issues[:8])
        )
    if agent_text.strip():
        parts.append("## Engineer's summary\n" + agent_text.strip()[:6000])
    if verdict.strip():
        parts.append("## Review\n" + verdict.strip()[:3000])
    if manifest.written:
        parts.append(
            "## Status\nThese files were written inside the task container at the "
            "paths shown."
        )
    else:
        parts.append(
            "## Status\nNo deliverable file was confirmed written before the task "
            "ended; the transcript above describes the attempt."
        )
    return "\n\n".join(parts)[:60_000]


async def solve(session: taskbridge.Session) -> str:
    """Runs every phase for one task and returns the message sent in `done`."""
    cfg = Config.from_env()
    start = time.monotonic()
    horizon = session.time_left() or 6 * 3600
    plan = phases(horizon, start)
    manifest = Manifest(session.instruction, session.workdir)
    figure = classify(session.instruction, manifest.paths())
    toolbox = Toolbox(session, manifest, cfg)
    model = Model(cfg, session)
    worker = Agent(session, cfg, model, toolbox, "build")
    tools_allowed = permitted(ALL_TOOLS, cfg)
    read_only = permitted(READ_ONLY, cfg)
    summary = ""
    verdict_text = ""
    issues: list[str] = []
    final = ""

    await session.log(
        f"keystone: model={cfg.model} effort={cfg.effort} horizon={int(horizon)}s "
        f"shape={figure.kind} deliverables={manifest.candidates[:6]}"
    )
    try:
        survey = await recon(session)
        manifest.existing = set(
            (await probe_paths(session, manifest.candidates)).keys()
        )
        await session.log(f"keystone: survey\n{survey[:1500]}")

        plan_text = ""
        if plan["plan"].end - time.monotonic() > 90:
            planner = Agent(session, cfg, model, toolbox, "plan")
            messages = [
                {"role": "system", "content": PLANNER.format(workdir=session.workdir)},
                {
                    "role": "user",
                    "content": (
                        "# Task\n"
                        + session.instruction.strip()
                        + "\n\n# Container survey\n"
                        + survey
                        + "\n\n# Possible deliverable paths in the task text\n"
                        + (manifest.candidates_text() or "(none spotted)")
                        + "\n\n"
                        + shape_note(figure)
                        + MCP_HINT
                    ),
                },
            ]
            plan_text = await planner.run(messages, plan["plan"].end, read_only, max_steps=24)
            await session.log(f"keystone: plan\n{plan_text[:2500]}")

        brief = worker_brief(
            session.instruction, survey, plan_text or "(no separate plan)", manifest.candidates
        )
        if figure.final_message:
            brief += "\n\n" + MEMO
        conversation = [
            {"role": "system", "content": WORKER.format(workdir=session.workdir)},
            {"role": "user", "content": brief},
        ]
        summary = await worker.run(conversation, plan["build"].end, tools_allowed, final=True)
        await session.log(f"keystone: build done, files={list(manifest.written)[:10]}")
        issues = await check_written(session, manifest)
        await session.log(
            "keystone: deliverable check\n"
            + ("\n".join(f"- {issue}" for issue in issues) or "every file opens")
        )

        for round_number in range(cfg.verify_rounds):
            now = time.monotonic()
            if model.over_budget():
                await session.log("keystone: token budget spent; skipping verification")
                break
            if now + 120 >= plan["seal"].end or now + 90 >= plan["verify"].end:
                break
            review_deadline = min(
                now + max(240.0, 0.3 * (plan["seal"].end - now)),
                plan["seal"].end - 60,
            )
            reviewer = Agent(session, cfg, model, toolbox, f"verify{round_number + 1}")
            messages = [
                {"role": "system", "content": VERIFIER.format(workdir=session.workdir)},
                {
                    "role": "user",
                    "content": verifier_brief(
                        session.instruction, plan_text, manifest.files_text(), summary
                    )
                    + (
                        "\n\n# Harness deliverable check\n" + issues_text(issues)
                        if issues
                        else ""
                    ),
                },
            ]
            verdict = await reviewer.run(messages, review_deadline, read_only, max_steps=40)
            passed, verdict_text = _verdict(verdict)
            if issues:
                # A file that does not open is a failure, whatever the model says.
                passed = False
                verdict_text += "\n\n# Harness deliverable check\n" + issues_text(issues)
            await session.log(
                f"keystone: verify{round_number + 1} {'PASS' if passed else 'FAIL'}\n"
                f"{verdict_text[:1500]}"
            )
            if passed or plan["seal"].end - time.monotonic() < 240:
                break
            await session.log(f"keystone: repair{round_number + 1}")
            conversation.append(
                {
                    "role": "user",
                    "content": (
                        "A reviewer checked the deliverables against the task and "
                        "found these gaps. Fix every one in the files, then reply "
                        "with your updated summary.\n\n" + verdict_text
                    ),
                }
            )
            summary = (
                await worker.run(
                    conversation, plan["seal"].end - 60, tools_allowed, final=True
                )
                or summary
            )
            issues = await check_written(session, manifest)

        # Close with a summary that lists the files even if the model is silent.
        if len(summary.strip()) < 40 and plan["seal"].end - time.monotonic() > 90:
            seal_agent = Agent(session, cfg, model, toolbox, "seal")
            messages = [
                {"role": "system", "content": SEAL},
                {
                    "role": "user",
                    "content": seal_brief(
                        session.instruction,
                        manifest.files_text(),
                        verdict_text or "(no separate review)",
                        summary,
                    ),
                },
                {"role": "user", "content": "Write the closing summary now."},
            ]
            try:
                polished = await seal_agent.run(
                    messages, plan["seal"].end - 30, [], max_steps=2
                )
            except Exception:  # a missing summary must not lose the files
                polished = ""
            # Only accept a real summary; a one-line non-answer must not replace
            # the engineer's own closing message.
            if len(polished.strip()) >= 60 or "##" in polished:
                summary = polished
    except taskbridge.Cancelled:
        print("keystone: cancelled by the evaluator", flush=True)
        await session.log("keystone: cancelled; sending the summary so far")
    except Exception as exc:  # a harness bug must not lose the files
        print(f"keystone: stopped early: {type(exc).__name__}: {exc}", flush=True)
        await session.log(f"keystone: stopped early: {type(exc).__name__}: {exc}")
    finally:
        # Files created through bash were never seen by write_file: account for
        # them here so the closing summary names every deliverable that exists.
        try:
            manifest.adopt(
                await probe_paths(
                    session,
                    [c for c in manifest.candidates if c not in manifest.existing],
                )
            )
        except Exception:  # a cancelled session must still yield a summary
            pass
        final = summary_from(
            manifest, verdict_text, summary or session.final_message, issues
        )

    print(f"keystone: done, files={list(manifest.written)}", flush=True)
    await session.log(final[:2000])
    return final
