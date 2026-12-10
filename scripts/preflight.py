#!/usr/bin/env python3
"""Checks that this machine can run the dev set. Starts nothing, spends nothing.

    python scripts/preflight.py
    python scripts/preflight.py --json

Exit 0 means every gate is open. Exit 1 prints the command that closes each
missing gate. Values of secrets are never printed, only whether they are set.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# On Windows the dev run uses the kit inside WSL (scripts/dev_run.sh passes it
# as KIT); elsewhere the clone next to this repository does the work.
KIT = Path(os.environ.get("KIT") or ROOT / ".ref" / "ple")
MIN_DISK_GB = 20
ENDPOINT_GROUPS = (
    ("proxy", ("VERTEXAI_PROJECT", "MODEL_PROXY_URL", "MODEL_PROXY_KEY")),
    ("personal", ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GOOGLE_API_KEY")),
)


@dataclass
class Check:
    """One gate, with the command that closes it."""

    name: str
    ok: bool
    detail: str
    fix: str = ""


def hf_token() -> tuple[bool, str]:
    """Returns whether a Hugging Face token is set or cached, and where.

    `huggingface_hub` reads HF_TOKEN, then HUGGING_FACE_HUB_TOKEN, then a
    cached token, so a machine that ran `hf auth login` needs no variable.
    """
    for name in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"):
        if os.environ.get(name):
            return True, f"{name} set"
    cache = Path(os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface")
    for candidate in (cache / "token", Path.home() / ".huggingface" / "token"):
        try:
            if candidate.is_file() and candidate.read_text(encoding="utf-8").strip():
                return True, "cached token"
        except OSError:
            continue
    return False, "unset"


def run(*args: str) -> tuple[bool, str]:
    """Runs a command and returns whether it succeeded and its output."""
    try:
        result = subprocess.run(
            args, capture_output=True, text=True, timeout=90, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    return result.returncode == 0, (result.stdout or result.stderr).strip()


def main() -> int:
    """Runs every gate and prints a table plus the fix for each failure."""
    checks: list[Check] = []

    ok = sys.version_info >= (3, 10)
    checks.append(
        Check(
            "python",
            ok,
            sys.version.split()[0],
            "install Python 3.12",
        )
    )

    docker = shutil.which("docker")
    if not docker:
        checks.append(
            Check("docker", False, "not on PATH", "install Docker Desktop with WSL2")
        )
    else:
        ok, detail = run("docker", "info", "--format", "{{.ServerVersion}}")
        if detail:
            first = detail.splitlines()[0]
        else:
            first = "running" if ok else "daemon not reachable"
        checks.append(Check("docker", ok, first, "start Docker Desktop"))

    harbor = shutil.which("harbor")
    checks.append(
        Check(
            "harbor",
            bool(harbor),
            "installed" if harbor else "not on PATH",
            "uv tool install harbor==0.20.0 --with websockets",
        )
    )

    kit_ok = (KIT / "eval" / "run.py").is_file() and (
        KIT / "kit" / "spec.py"
    ).is_file()
    checks.append(
        Check(
            "kit",
            kit_ok,
            str(KIT) if kit_ok else "eval/run.py not found",
            "git clone https://github.com/google-research/ple .ref/ple",
        )
    )

    done, uv = run("uv", "--version")
    checks.append(
        Check(
            "uv",
            done,
            uv.splitlines()[0] if uv else "not on PATH",
            "install uv: https://docs.astral.sh/uv/getting-started/installation/",
        )
    )

    status_ok, status = run("git", "-C", str(ROOT), "status", "--porcelain")
    if not status_ok:
        tree_ok, tree_detail = False, "git status failed"
    elif status:
        tree_ok = False
        tree_detail = f"{len(status.splitlines())} uncommitted changes"
    else:
        tree_ok, tree_detail = True, "clean"
    checks.append(
        Check(
            "clean tree",
            tree_ok,
            tree_detail,
            "commit or stash before a dev run; the kit hashes the harness",
        )
    )

    artifacts = (ROOT / "artifacts").exists()
    checks.append(
        Check(
            "artifacts absent",
            not artifacts,
            "present" if artifacts else "absent",
            "move the old artifacts aside so a rerun cannot mix with it",
        )
    )

    free_gb = shutil.disk_usage(ROOT).free / (1024**3)
    checks.append(
        Check(
            "disk",
            free_gb >= MIN_DISK_GB,
            f"{free_gb:.1f} GB free",
            f"free at least {MIN_DISK_GB} GB for images and runs",
        )
    )

    found, how = hf_token()
    checks.append(
        Check(
            "HF_TOKEN",
            found,
            how,
            "run `hf auth login`, or export a read token from "
            "huggingface.co/settings/tokens as HF_TOKEN",
        )
    )

    named = next(
        (
            name
            for name, keys in ENDPOINT_GROUPS
            if all(os.environ.get(key) for key in keys)
        ),
        "",
    )
    missing = {
        name: [key for key in keys if not os.environ.get(key)]
        for name, keys in ENDPOINT_GROUPS
    }
    if named:
        endpoint_detail = named
    else:
        endpoint_detail = "; ".join(
            f"{name} missing {', '.join(keys)}" for name, keys in missing.items()
        )
    checks.append(
        Check(
            "model endpoint",
            bool(named),
            endpoint_detail,
            "export VERTEXAI_PROJECT, MODEL_PROXY_URL and MODEL_PROXY_KEY, then "
            "start the proxy",
        )
    )

    if "--json" in sys.argv:
        print(json.dumps([asdict(check) for check in checks], indent=2))
    else:
        for check in checks:
            mark = "OK  " if check.ok else "MISS"
            print(f"{mark}  {check.name:<16} {check.detail}")
        failed = [check for check in checks if not check.ok]
        if failed:
            print("\nNext steps:")
            for check in failed:
                print(f"- {check.name}: {check.fix}")
        else:
            print("\nready: python scripts/dev_run.sh")
    return 0 if all(check.ok for check in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
