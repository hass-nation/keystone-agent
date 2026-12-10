"""Stress checks for the paths the happy-path suite never reaches.

`tests/run_checks.py` runs a clean session: a long horizon, an endpoint that
answers every call, and no cancellation. A real six-hour task also hits
cancellation, a full context window, and a short horizon. This file covers
those four cases with an in-memory session and a scripted endpoint, so it runs
without Docker, Harbor, or a paid model.

Usage: python tests/stress_checks.py
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import harness  # noqa: E402
import taskbridge  # noqa: E402
from state import Manifest, phases  # noqa: E402

FAILURES: list[str] = []
INSTRUCTION = (
    "Read spec.pdf and write the design flow to out/report.md as Markdown. "
    "Keep the method notes in out/notes.txt."
)
JSON_TYPE = "application/json"


def check(name: str, condition: bool, detail: str = "") -> None:
    """Prints one line and records a failure."""
    print(("PASS  " if condition else "FAIL  ") + name + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


# ---------------------------------------------------------------------------
# In-memory task session
# ---------------------------------------------------------------------------


class FakeSession:
    """A task session with no container: files live in a dict.

    `exec` answers the two commands the harness itself sends (the survey and
    the final `stat`) and nothing else, so a test that needs real shell work
    must use tools that go over `read_file`/`write_file` instead.
    """

    def __init__(
        self,
        instruction: str,
        workdir: str,
        horizon: float,
        *,
        cancel_on_usage: int | None = None,
    ) -> None:
        self.instruction = instruction
        self.workdir = workdir
        self.limits: dict[str, Any] = {"agent_timeout_sec": horizon}
        self.mcp_servers: list[dict[str, Any]] = []
        self.final_message = ""
        self.deadline = time.monotonic() + horizon
        self.files: dict[str, bytes] = {}
        self.logs: list[str] = []
        self.usage_calls = 0
        self.cancel_on_usage = cancel_on_usage

    def time_left(self) -> float:
        return self.deadline - time.monotonic()

    async def log(self, text: str) -> None:
        self.logs.append(text)

    async def usage(self, *args: Any, **kwargs: Any) -> None:
        """Counts usage reports; optionally cancels the task on one of them."""
        self.usage_calls += 1
        if self.cancel_on_usage is not None and self.usage_calls >= self.cancel_on_usage:
            raise taskbridge.Cancelled()

    async def exec(self, command: str, timeout_sec: int = 120) -> dict[str, Any]:
        if "== pwd ==" in command:
            output = (
                "== pwd ==\n/app\n\n== tree ==\n- 1000 /app/spec.pdf\n\n"
                "== commands ==\npython3\n\n== python modules ==\n(none)\n"
            )
            return {"exit_code": 0, "output": output, "truncated": False, "timed_out": False}
        if command.startswith("stat -c"):
            rows = []
            for path in _quoted(command):
                if path in self.files:
                    rows.append(f"{len(self.files[path])} {path}")
            return {
                "exit_code": 0,
                "output": "\n".join(rows),
                "truncated": False,
                "timed_out": False,
            }
        return {"exit_code": 0, "output": "", "truncated": False, "timed_out": False}

    async def read_file(self, path: str) -> bytes:
        if path not in self.files:
            raise taskbridge.TaskError(f"no such file: {path}")
        return self.files[path]

    async def write_file(self, path: str, content: Any, append: bool = False) -> int:
        raw = content if isinstance(content, bytes) else str(content).encode()
        if append and path in self.files:
            raw = self.files[path] + raw
        self.files[path] = raw
        return len(raw)

    async def request(self, kind: str, **fields: Any) -> dict[str, Any]:
        raise taskbridge.TaskError(f"no container request {kind} in this test")


def _quoted(command: str) -> list[str]:
    """Returns the single-quoted arguments of `stat -c '%s %n' ...`."""
    parts, current, inside = [], [], False
    for char in command:
        if char == "'":
            if inside:
                parts.append("".join(current))
                current = []
            inside = not inside
        elif inside:
            current.append(char)
    return parts


# ---------------------------------------------------------------------------
# Scripted endpoint
# ---------------------------------------------------------------------------


def answer(text: str) -> dict[str, Any]:
    return {
        "index": 0,
        "message": {"role": "assistant", "content": text},
        "finish_reason": "stop",
    }


def tool_call(call_id: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "index": 0,
        "message": {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(arguments)},
                }
            ],
        },
        "finish_reason": "tool_calls",
    }


class ScriptedModel:
    """OpenAI-compatible endpoint that writes one file, then closes.

    `overflow_once` answers the first request with the provider's full-context
    error, the way a real endpoint does when the prompt is over its window.
    """

    def __init__(self, *, overflow_once: bool = False) -> None:
        self.requests: list[dict[str, Any]] = []
        self.overflow_once = overflow_once
        self.overflow_sent = False
        self.planner_requests = 0
        self.worker_requests = 0
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                with outer._lock:
                    status, payload = outer.reply(body)
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", JSON_TYPE)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def reply(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        messages = body.get("messages") or []
        first = messages[0].get("content") if messages else ""
        system = first if isinstance(first, str) else ""
        results = "\n".join(
            str(m.get("content") or "") for m in messages if m.get("role") == "tool"
        )
        self.requests.append(body)
        if "lead engineer" in system:
            self.planner_requests += 1
        if "expert engineer" in system:
            self.worker_requests += 1
        if self.overflow_once and not self.overflow_sent:
            self.overflow_sent = True
            return 400, {
                "error": {"message": "prompt is too long: 210000 tokens > 150000 maximum"}
            }
        if "closing summary" in system:
            return 200, self._completion(
                body, answer("## Delivered\n- out/report.md - Markdown - flow 42.0 L/s")
            )
        if "licensed reviewing engineer" in system:
            return 200, self._completion(
                body,
                answer(
                    json.dumps(
                        {"verdict": "PASS", "checked": ["out/report.md"], "gaps": [], "values": {}}
                    )
                ),
            )
        if "wrote" in results:
            return 200, self._completion(
                body, answer("Delivered out/report.md with the design flow 42.0 L/s.")
            )
        return 200, self._completion(
            body,
            tool_call(
                "w1",
                "write_file",
                {"path": "out/report.md", "content": "# Report\n\nFlow rate: 42.0 L/s\n"},
            ),
        )

    @staticmethod
    def _completion(body: dict[str, Any], choice: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": "chatcmpl-stress",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": body.get("model", "mock"),
            "choices": [choice],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
        }


@contextlib.contextmanager
def model_env(port: int):
    """Points the model client at the scripted endpoint for one test."""
    values = {
        "MODEL_NAME": "mock-engineer",
        "OPENAI_BASE_URL": f"http://127.0.0.1:{port}/v1",
        "OPENAI_API_KEY": "test",
        "PLE_EFFORT": "off",
        "PLE_VERIFY_ROUNDS": "0",
    }
    saved = {key: os.environ.get(key) for key in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def run_task(session: FakeSession, timeout: float = 20.0) -> str:
    """Runs one task with a hard wall-clock guard so no test can hang."""
    return asyncio.run(asyncio.wait_for(harness.solve(session), timeout))


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------


def test_cancel_mid_call() -> None:
    """Cancelled after the first write, while the second model reply arrives."""
    server = ScriptedModel()
    session = FakeSession(INSTRUCTION, "/app", 900, cancel_on_usage=2)
    with model_env(server.port):
        summary = run_task(session)
    check(
        "cancel during a model call returns a summary",
        isinstance(summary, str) and "## Delivered files" in summary,
        summary[:300],
    )
    check(
        "cancel after a write still names the file",
        "out/report.md" in summary and "out/report.md" in session.files,
        summary[:600],
    )


def test_context_overflow() -> None:
    """One full-context error, then the same call succeeds after compaction."""
    server = ScriptedModel(overflow_once=True)
    session = FakeSession(INSTRUCTION, "/app", 900)
    with model_env(server.port):
        summary = run_task(session)
    check("full context error is retried", server.overflow_sent and len(server.requests) >= 3, str(len(server.requests)))
    check(
        "task still delivers after a full context error",
        "out/report.md" in session.files and "out/report.md" in summary,
        summary[:300],
    )


def test_short_horizon() -> None:
    """A 120 s task: no plan phase, and the build must still write a file."""
    horizon = 120
    plan = phases(horizon, time.monotonic())
    check(
        "short horizon skips the plan phase",
        plan["plan"].end - plan["plan"].start < 1e-6,
        f'{plan["plan"].start:.1f}..{plan["plan"].end:.1f}',
    )
    server = ScriptedModel()
    session = FakeSession(INSTRUCTION, "/app", horizon)
    with model_env(server.port):
        summary = run_task(session)
    check("short horizon sends no plan call", server.planner_requests == 0, str(server.planner_requests))
    check(
        "short horizon still builds",
        "out/report.md" in session.files and "out/report.md" in summary,
        "no file: the 120 s build window is 84 s, but Agent.run wraps at 150 s "
        "left and offers no tools",
    )


def test_cancel_before_write() -> None:
    """Cancelled on the first reply: no file, and the summary must say so."""
    server = ScriptedModel()
    session = FakeSession(INSTRUCTION, "/app", 900, cancel_on_usage=1)
    with model_env(server.port):
        summary = run_task(session)
    expected = harness.summary_from(Manifest(INSTRUCTION, "/app"), "", "")
    marker = (
        "No deliverable file was confirmed written before the task ended; "
        "the transcript above describes the attempt."
    )
    check("summary_from states the no-write case", marker in expected, expected[-300:])
    check(
        "cancel before any write says no file was written",
        marker in summary and not session.files,
        summary[-400:],
    )


def main() -> int:
    for test in (
        test_cancel_mid_call,
        test_context_overflow,
        test_short_horizon,
        test_cancel_before_write,
    ):
        try:
            test()
        except Exception as exc:  # noqa: BLE001
            check(test.__name__, False, f"{type(exc).__name__}: {exc}")
    print()
    if FAILURES:
        print(f"{len(FAILURES)} check(s) failed: {FAILURES}")
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
