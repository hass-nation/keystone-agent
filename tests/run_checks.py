"""Local checks for the harness: document parsing, builders, compaction, and a
full protocol round trip.

Runs without Docker or a paid model:

* a mock evaluator connects to `serve.py` exactly as the competition evaluator
  does and executes exec/read_file/write_file/http on a temporary workdir;
* a mock OpenAI-compatible server plays a scripted model (bash, MCP, extract,
  make_file, write_file, read_file, verifier FAIL then PASS);
* a mock MCP app server exercises Streamable HTTP tool calls;
* the test asserts that `done` arrives, the deliverables exist and parse, and
  the phase logs show the real pipeline.

Usage: python tests/run_checks.py
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import taskbridge  # noqa: E402
import deliverables  # noqa: E402
import docs_build  # noqa: E402
import docs_extract  # noqa: E402
from agent import Agent, Model, _tokens  # noqa: E402
from agent_config import Config  # noqa: E402
from state import Manifest  # noqa: E402
from tools import Toolbox  # noqa: E402

FAILURES: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    print(("PASS  " if condition else "FAIL  ") + name + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


# ---------------------------------------------------------------------------
# Mock model
# ---------------------------------------------------------------------------


def tool_call(call_id: str, name: str, arguments: dict) -> dict:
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


def answer(text: str) -> dict:
    return {
        "index": 0,
        "message": {"role": "assistant", "content": text},
        "finish_reason": "stop",
    }


def system_text(messages: list[dict]) -> str:
    first = messages[0].get("content") if messages else ""
    if isinstance(first, list):
        return " ".join(block.get("text", "") for block in first)
    return first or ""


def tool_text(messages: list[dict]) -> list[str]:
    return [m.get("content") or "" for m in messages if m.get("role") == "tool"]


class MockModel:
    """Scripted OpenAI-compatible model for the harness roles."""

    def __init__(self) -> None:
        self.verifier_calls = 0
        self.requests = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                outer.requests += 1
                choice = outer.decide(body)
                payload = json.dumps(
                    {
                        "id": "chatcmpl-mock",
                        "object": "chat.completion",
                        "created": int(time.time()),
                        "model": body.get("model", "mock"),
                        "choices": [choice],
                        "usage": {
                            "prompt_tokens": 900,
                            "completion_tokens": 60,
                            "total_tokens": 960,
                        },
                    }
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def decide(self, body: dict) -> dict:
        messages = body.get("messages") or []
        tools = {t["function"]["name"] for t in body.get("tools") or []}
        system = system_text(messages)
        results = tool_text(messages)

        if "closing summary" in system:
            return answer(
                "## Delivered\n- out/report.md - Markdown - design flow\n\n"
                "## Key results\n- Design flow 42.0 L/s\n\n"
                "## Checks performed\n- Report reopened and checked against spec.pdf"
            )

        if "licensed reviewing engineer" in system:
            if not results:
                self.verifier_calls += 1
                return tool_call("v1", "bash", {"command": "ls -la out"})
            if self.verifier_calls == 1 and os.environ.get("MOCK_FAIL_FIRST", "1") == "1":
                return answer(
                    json.dumps(
                        {
                            "verdict": "FAIL",
                            "checked": ["out/report.md"],
                            "gaps": ["out/report.md is missing the notes line"],
                            "values": {},
                        }
                    )
                )
            return answer(
                json.dumps(
                    {
                        "verdict": "PASS",
                        "checked": ["out/report.md reopened"],
                        "gaps": [],
                        "values": {"flow": "42.0 L/s"},
                    }
                )
            )

        if "lead engineer" in system:
            if not results:
                return tool_call("p1", "bash", {"command": "ls -la"})
            return answer(
                "1. DELIVERABLES: out/report.md with the flow; out/notes.txt with the method.\n"
                "2. INPUTS: spec.pdf holds the design flow.\n"
                "3. METHOD: read the PDF text, report litres per second.\n"
                "4. RISKS: unit conversion, missing heading.\n"
                "5. CHECKS: cat out/report.md."
            )

        if "write_file" in tools:
            joined = "\n".join(results)
            if not any(r.startswith("exit") for r in results):
                return tool_call("w1", "bash", {"command": "ls -la"})
            if "mcp_tools" in tools and "read_sheet" not in joined:
                return tool_call("w2", "mcp_tools", {})
            if "mcp_call" in tools and "MCP says 42" not in joined:
                return tool_call("w3", "mcp_call", {"tool": "read_sheet", "arguments": {}})
            if "PDF:" not in joined:
                return tool_call("w4", "extract", {"path": "spec.pdf"})
            if "xlsx" not in joined:
                return tool_call(
                    "w5",
                    "make_file",
                    {
                        "path": "out/loads.xlsx",
                        "format": "xlsx",
                        "spec": {
                            "sheets": [
                                {
                                    "name": "Loads",
                                    "rows": [["Level", "Flow L/s"], ["Design", 42]],
                                }
                            ]
                        },
                    },
                )
            if not any(r.startswith("wrote") and "report.md" in r for r in results):
                return tool_call(
                    "w6",
                    "write_file",
                    {
                        "path": "out/report.md",
                        "content": "# Report\n\nFlow rate: 42.0 L/s\n",
                    },
                )
            if "out/report.md:" not in joined:
                return tool_call("w7", "read_file", {"path": "out/report.md"})
            extra = " (MCP says 42 L/s)" if "MCP says 42" in joined else ""
            return answer("Delivered out/report.md with the design flow 42.0 L/s." + extra)
        return answer("nothing to do")


# ---------------------------------------------------------------------------
# Mock MCP application server
# ---------------------------------------------------------------------------


class MockMcp:
    """Minimal Streamable-HTTP MCP server with one tool."""

    def __init__(self) -> None:
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                method = body.get("method")
                if method == "initialize":
                    reply = {
                        "jsonrpc": "2.0",
                        "id": body.get("id"),
                        "result": {
                            "protocolVersion": "2025-06-18",
                            "capabilities": {"tools": {}},
                            "serverInfo": {"name": "mock-apps", "version": "1"},
                        },
                    }
                elif method == "tools/list":
                    reply = {
                        "jsonrpc": "2.0",
                        "id": body.get("id"),
                        "result": {
                            "tools": [
                                {
                                    "name": "read_sheet",
                                    "description": "Read the project workbook",
                                    "inputSchema": {"type": "object", "properties": {}},
                                }
                            ]
                        },
                    }
                elif method == "tools/call":
                    reply = {
                        "jsonrpc": "2.0",
                        "id": body.get("id"),
                        "result": {
                            "content": [{"type": "text", "text": "MCP says 42 L/s"}]
                        },
                    }
                else:
                    reply = None
                payload = b"" if reply is None else json.dumps(reply).encode()
                self.send_response(202 if reply is None else 200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Mcp-Session-Id", "mock-session")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


# ---------------------------------------------------------------------------
# Mock evaluator
# ---------------------------------------------------------------------------


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def await_port(port: int, timeout: float = 40.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.2)
    return False


def _http(message: dict) -> dict:
    """Forwards an http request to a mock MCP server and returns a result frame."""
    body = base64.b64decode(message.get("body_b64") or "")
    request = urllib.request.Request(
        message["url"],
        data=body,
        headers=message.get("headers") or {},
        method=message.get("method") or "POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = response.read()
            return {
                "ok": True,
                "status": response.status,
                "headers": dict(response.headers.items()),
                "body_b64": base64.b64encode(payload).decode(),
                "truncated": False,
            }
    except urllib.error.HTTPError as exc:
        payload = exc.read()
        return {
            "ok": True,
            "status": exc.code,
            "headers": dict(exc.headers.items()),
            "body_b64": base64.b64encode(payload).decode(),
            "truncated": False,
        }
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


async def run_task(
    port: int, workdir: Path, instruction: str, mcp_url: str
) -> dict:
    try:
        from websockets.asyncio.client import connect
    except ImportError:  # websockets < 13
        from websockets import connect  # type: ignore

    state = {"done": None, "error": None, "logs": [], "usage": 0}
    async with connect(f"ws://127.0.0.1:{port}", max_size=16 << 20, ping_interval=None) as ws:
        await ws.send(
            json.dumps(
                {
                    "type": "task",
                    "protocol": 1,
                    "session": "test-session",
                    "instruction": instruction,
                    "workdir": str(workdir).replace("\\", "/"),
                    "limits": {
                        "agent_timeout_sec": 900,
                        "exec_timeout_sec": 120,
                        "max_output_bytes": 100_000,
                        "max_write_bytes": 10_000_000,
                    },
                    "mcp_servers": [
                        {"name": "apps", "url": mcp_url, "transport": "streamable-http"}
                    ],
                }
            )
        )
        bash = shutil.which("bash")
        if not bash:
            raise RuntimeError("bash is required for the local test")
        while True:
            try:
                frame = await asyncio.wait_for(ws.recv(), timeout=180)
            except asyncio.TimeoutError:
                state["error"] = "timeout waiting for the harness"
                break
            message = json.loads(frame)
            kind = message.get("type")
            if kind in ("log", "usage"):
                if kind == "log":
                    state["logs"].append(message.get("text", ""))
                else:
                    state["usage"] += 1
                continue
            if kind == "done":
                state["done"] = message.get("final_message", "")
                break
            if kind == "error":
                state["error"] = message.get("message", "")
                break
            rid = message.get("id")
            result: dict = {"type": "result", "id": rid}
            try:
                if kind == "exec":
                    proc = await asyncio.create_subprocess_exec(
                        bash,
                        "-c",
                        message["command"],
                        cwd=str(workdir),
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.STDOUT,
                    )
                    try:
                        out, _ = await asyncio.wait_for(
                            proc.communicate(),
                            timeout=min(120, message.get("timeout_sec") or 120),
                        )
                    except asyncio.TimeoutError:
                        proc.kill()
                        out, _ = await proc.communicate()
                        result.update(
                            exit_code=124,
                            output=out.decode("utf-8", "replace")[:100_000],
                            timed_out=True,
                            truncated=False,
                        )
                        await ws.send(json.dumps(result))
                        continue
                    text = out.decode("utf-8", "replace")
                    result.update(
                        exit_code=proc.returncode or 0,
                        output=text[:100_000],
                        timed_out=False,
                        truncated=len(text) > 100_000,
                    )
                elif kind == "read_file":
                    path = Path(message["path"])
                    if not path.is_absolute():
                        path = workdir / path
                    data = path.read_bytes()
                    result.update(
                        ok=True,
                        content_b64=base64.b64encode(data).decode(),
                        size=len(data),
                        truncated=False,
                    )
                elif kind == "write_file":
                    path = Path(message["path"])
                    if not path.is_absolute():
                        path = workdir / path
                    path.parent.mkdir(parents=True, exist_ok=True)
                    data = base64.b64decode(message.get("content_b64") or "")
                    with path.open("ab" if message.get("append") else "wb") as handle:
                        handle.write(data)
                    result.update(ok=True, size=path.stat().st_size)
                elif kind == "http":
                    result.update(await asyncio.to_thread(_http, message))
                else:
                    result.update(ok=False, error=f"unsupported request {kind}")
            except Exception as exc:
                result.update(ok=False, error=f"{type(exc).__name__}: {exc}")
            await ws.send(json.dumps(result))
    return state


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_docs(tmp: Path) -> None:
    import fitz
    from docx import Document
    from openpyxl import Workbook

    pdf_path = tmp / "spec.pdf"
    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "CHILLED WATER DESIGN FLOW 42 L/S")
    doc.save(pdf_path)
    doc.close()

    text = docs_extract.summarize("spec.pdf", pdf_path.read_bytes())
    check("pdf text extraction", "42 L/S" in text and "page 1" in text, text[:200])

    png, label = docs_extract.pdf_render(pdf_path.read_bytes(), "1")
    check("pdf page render", png.startswith(b"\x89PNG") or png.startswith(b"\xff\xd8"), label)

    report = deliverables.inspect("spec.pdf", pdf_path.read_bytes())
    check("pdf with text passes the check", report.ok, str(report.problems))
    blank = fitz.open()
    blank.new_page()
    blank_bytes = blank.tobytes()
    blank.close()
    report = deliverables.inspect("blank.pdf", blank_bytes)
    check(
        "empty pdf is a problem",
        not report.ok and "text" in " ".join(report.problems),
        str(report.problems),
    )

    import ezdxf

    drawing = ezdxf.new("R2010")
    drawing.modelspace().add_text("DXF FLOW 42 L/S", dxfattribs={"height": 2.5})
    buffer = io.StringIO()
    drawing.write(buffer)
    dxf = docs_extract.summarize("layout.dxf", buffer.getvalue().encode())
    check("ascii dxf extraction", "DXF:" in dxf and "42 L/S" in dxf, dxf[:200])

    book = Workbook()
    sheet = book.active
    sheet.title = "Loads"
    sheet.append(["Level", "Dead kN", "Live kN"])
    sheet.append(["Roof", 120, 40])
    xlsx_path = tmp / "loads.xlsx"
    book.save(xlsx_path)
    table = docs_extract.summarize("loads.xlsx", xlsx_path.read_bytes())
    check("xlsx extraction", "Level" in table and "120" in table and "Loads" in table, table[:200])

    docx_path = tmp / "memo.docx"
    document = Document()
    document.add_paragraph("The footing is 2.4 m square.")
    document.save(docx_path)
    memo = docs_extract.summarize("memo.docx", docx_path.read_bytes())
    check("docx extraction", "2.4 m square" in memo, memo[:200])

    ifc = (
        b"ISO-10303-21;\nHEADER;\nFILE_SCHEMA(('IFC4'));\nENDSEC;\nDATA;\n"
        b"#1=IFCBUILDINGSTOREY('0YvctVUKr0kugbFTf53O9L',$,'Level 1',$,$,$,$,$,$,.ELEMENT.,0.);\n"
        b"#2=IFCPROPERTYSINGLEVALUE('FlowRate',$,IFCREAL(42.),$);\nENDSEC;\nEND-ISO-10303-21;\n"
    )
    model = docs_extract.summarize("model.ifc", ifc)
    check("ifc extraction", "IFC4" in model and "Level 1" in model and "FlowRate" in model, model[:300])


def test_builders() -> None:
    xlsx = docs_build.build(
        "xlsx",
        {
            "sheets": [
                {
                    "name": "Loads",
                    "rows": [["Level", "Dead kN"], ["Roof", 120], ["Total", "=SUM(B2:B2)"]],
                }
            ]
        },
    )
    text = docs_extract.summarize("x.xlsx", xlsx)
    check("xlsx builder round trip", "Level" in text and "120" in text, text[:200])

    docx = docs_build.build(
        "docx",
        {
            "title": "Settlement memo",
            "blocks": [
                {"type": "heading", "text": "Result", "level": 1},
                {"type": "paragraph", "text": "Settlement is 18 mm."},
                {"type": "bullets", "items": ["Clay layer 4 m"]},
                {"type": "table", "rows": [["Case", "mm"], ["A", 18]]},
            ],
        },
    )
    text = docs_extract.summarize("m.docx", docx)
    check("docx builder round trip", "Settlement is 18 mm" in text and "Clay layer" in text, text[:300])

    pdf = docs_build.build(
        "pdf",
        {
            "title": "Cooling tower study",
            "blocks": [
                {"type": "heading", "text": "25-year cost", "level": 1},
                {"type": "paragraph", "text": "NPV is 1.2 M USD."},
                {"type": "table", "rows": [["Year", "USD"], ["2030", 120000]]},
            ],
        },
    )
    text = docs_extract.summarize("r.pdf", pdf)
    check("pdf builder round trip", "Cooling tower study" in text and "NPV is 1.2 M USD" in text, text[:300])

    try:
        docs_build.build("docx", {"blocks": []})
        check("empty docx builds", True)
    except Exception as exc:  # noqa: BLE001
        check("empty docx builds", False, str(exc))


def test_manifest() -> None:
    manifest = Manifest(
        "Write the memo to out/report.md and the table to out/loads.csv. "
        "See https://example.com/a.pdf and read data/inputs.xlsx.",
        "/app",
    )
    check(
        "deliverable path parsing",
        "out/report.md" in manifest.candidates
        and "out/loads.csv" in manifest.candidates
        and "data/inputs.xlsx" in manifest.candidates
        and not any("example.com" in c for c in manifest.candidates),
        str(manifest.candidates),
    )


class _FakeSession:
    async def log(self, text: str) -> None:
        return None

    async def usage(self, *args, **kwargs) -> None:
        return None


def test_compaction() -> None:
    cfg = Config(
        model="m",
        effort=None,
        max_output_tokens=100,
        context_tokens=3000,
        result_chars=1000,
        vision=False,
        verify_rounds=0,
    )
    session = _FakeSession()
    toolbox = Toolbox(session, Manifest("x", "/app"), cfg)
    agent = Agent(session, cfg, None, toolbox, "test")  # type: ignore[arg-type]
    messages = [
        {"role": "system", "content": "s" * 200},
        {"role": "user", "content": "u" * 200},
    ]
    for number in range(40):
        messages.append(
            {
                "role": "assistant",
                "content": f"step {number}",
                "tool_calls": [
                    {
                        "id": f"c{number}",
                        "type": "function",
                        "function": {"name": "bash", "arguments": "{}"},
                    }
                ],
            }
        )
        messages.append({"role": "tool", "tool_call_id": f"c{number}", "content": "o" * 800})
    before = _tokens(messages)
    asyncio.run(agent._compact(messages))
    after = _tokens(messages)
    check("compaction reduces the context", after < before, f"{before} -> {after}")
    check("compaction reaches the target", after <= cfg.context_tokens * 0.72, str(after))
    paired = all(
        any(
            m.get("role") == "assistant"
            and m.get("tool_calls")
            and m["tool_calls"][0]["id"] == message.get("tool_call_id")
            for m in messages[: index]
        )
        for index, message in enumerate(messages)
        if message.get("role") == "tool"
    )
    check("compaction keeps tool pairs valid", paired)
    asyncio.run(agent._compact(messages))
    check("compaction converges", _tokens(messages) <= cfg.context_tokens * 0.72)


class _RefusingModel:
    """OpenAI-compatible endpoint that refuses one parameter per request."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                outer.requests.append(body)
                if "max_completion_tokens" in body:
                    self.reply(
                        400,
                        {"error": {"message": "Unsupported parameter: max_completion_tokens"}},
                    )
                elif "reasoning_effort" in body:
                    self.reply(
                        400,
                        {"error": {"message": "Unsupported parameter: reasoning_effort"}},
                    )
                else:
                    self.reply(
                        200,
                        {
                            "id": "chatcmpl-refuse",
                            "object": "chat.completion",
                            "created": int(time.time()),
                            "model": body.get("model", "m"),
                            "choices": [answer("ok")],
                            "usage": {
                                "prompt_tokens": 1,
                                "completion_tokens": 1,
                                "total_tokens": 2,
                            },
                        },
                    )

            def reply(self, code: int, payload: dict) -> None:
                data = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


def test_model_fallbacks() -> None:
    server = _RefusingModel()
    saved = {key: os.environ.get(key) for key in ("OPENAI_BASE_URL", "OPENAI_API_KEY")}
    os.environ["OPENAI_BASE_URL"] = f"http://127.0.0.1:{server.port}/v1"
    os.environ["OPENAI_API_KEY"] = "test"
    try:
        cfg = Config(
            model="claude-test",
            effort="max",
            max_output_tokens=100,
            context_tokens=1000,
            result_chars=100,
            vision=False,
            verify_rounds=0,
        )
        model = Model(cfg, _FakeSession())
        reply = asyncio.run(model.chat([{"role": "user", "content": "hi"}], None))
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    check("model call succeeds after refusals", reply.choices[0].message.content == "ok")
    last = server.requests[-1]
    check(
        "token limit falls back to max_tokens",
        "max_tokens" in last and "max_completion_tokens" not in last,
        str(sorted(last)),
    )
    check("refused effort is dropped", "reasoning_effort" not in last, str(sorted(last)))
    check("one retry per refused parameter", len(server.requests) == 3, str(len(server.requests)))


def test_pptx() -> None:
    import io

    from pptx import Presentation
    from pptx.util import Inches

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(2))
    box.text_frame.text = "Cooling water flush plan\nFlush at 1.5 m/s for 20 min"
    table = slide.shapes.add_table(2, 2, Inches(1), Inches(3), Inches(4), Inches(1)).table
    table.cell(0, 0).text = "Item"
    table.cell(0, 1).text = "Flow"
    table.cell(1, 0).text = "Pump"
    table.cell(1, 1).text = "42.5 L/s"
    slide.notes_slide.notes_text_frame.text = "Pump curve note"
    buffer = io.BytesIO()
    deck.save(buffer)
    data = buffer.getvalue()
    text = docs_extract.summarize("plan.pptx", data)
    check(
        "pptx slide text",
        "Cooling water flush plan" in text and "1.5 m/s" in text,
        text[:300],
    )
    check("pptx table cells", "Pump" in text and "42.5 L/s" in text, text[:400])
    check("pptx speaker notes", "Pump curve note" in text, text[:400])
    report = deliverables.inspect("plan.pptx", data)
    check("pptx deliverable opens", report.ok, str(report.problems))
    check("pptx summary counts slides", "1 slides" in report.summary, report.summary)
    empty = Presentation()
    empty_buffer = io.BytesIO()
    empty.save(empty_buffer)
    report = deliverables.inspect("empty.pptx", empty_buffer.getvalue())
    check("empty deck is a problem", not report.ok, report.summary)
    bare = Presentation()
    bare.slides.add_slide(bare.slide_layouts[6])
    bare_buffer = io.BytesIO()
    bare.save(bare_buffer)
    report = deliverables.inspect("bare.pptx", bare_buffer.getvalue())
    check("deck with no text is a problem", not report.ok, report.summary)


def test_shape_and_deliverables() -> None:
    import io
    import zipfile

    import deliverables
    from shape import classify
    from tools import ALL_TOOLS

    folder = classify("Write the memo into /app/files/ and explain the result.", ["/app/files/"])
    check("folder deliverable is rubric", folder.kind == "rubric" and folder.final_message)
    single = classify("Write the answer to out/report.md", ["out/report.md"])
    check("file deliverable is checks", single.kind == "checks" and not single.final_message)
    prose = classify("Reply with a short review of the design.", [])
    check("prose-only task is rubric", prose.kind == "rubric" and prose.final_message)
    bad = io.BytesIO()
    with zipfile.ZipFile(bad, "w") as archive:
        archive.writestr("../escape.txt", "x")
    report = deliverables.inspect("submission.zip", bad.getvalue())
    check("zip traversal is a problem", not report.ok, report.summary)
    names = [tool["function"]["name"] for tool in ALL_TOOLS]
    check("check_deliverable is registered", "check_deliverable" in names, str(names))

    from harness import summary_from
    from state import Manifest

    manifest = Manifest(
        "Write the memo and the workbook into /app/files/ and explain the result.", "/app"
    )
    check("manifest spots a folder", manifest.folders == ["/app/files/"], str(manifest.folders))
    routed = classify(manifest.instruction, manifest.paths())
    check(
        "a folder task routes to rubric",
        routed.kind == "rubric" and routed.final_message,
        str(routed),
    )
    text = summary_from(Manifest("x", "/app"), "", "done", ["out/a.zip: empty"])
    check("summary names a failed check", "out/a.zip" in text, text[:200])


class _CommandSession:
    """Minimal session that records the commands the harness sends."""

    workdir = "/app"

    def __init__(self) -> None:
        self.commands: list[str] = []

    async def exec(self, command: str, timeout_sec: int = 120) -> dict:
        self.commands.append(command)
        return {"exit_code": 0, "output": "", "timed_out": False, "truncated": False}

    async def log(self, text: str) -> None:
        return None


def test_script_folder() -> None:
    from harness import run_scripts

    session = _CommandSession()
    manifest = Manifest("Run solution.py from the workdir.", "/app")
    asyncio.run(run_scripts(session, manifest, ["solution.py"], {"solution.py"}))
    command = session.commands[0] if session.commands else ""
    check(
        "top-level script runs from the workdir",
        "cd /app" in command,
        command[:200],
    )
    check("script command names the file", "solution.py" in command, command[:200])


class _CheckSession:
    """Session stub for the deliverable check: one fixed exec answer, no reads."""

    workdir = "/app"

    def __init__(self, output: str = "", code: int = 0) -> None:
        self.output = output
        self.code = code
        self.commands: list[str] = []

    async def exec(self, command: str, timeout_sec: int = 120) -> dict:
        self.commands.append(command)
        return {
            "exit_code": self.code,
            "output": self.output,
            "timed_out": False,
            "truncated": False,
        }

    async def read_file(self, path: str) -> bytes:
        raise taskbridge.TaskError("no read in this stub")

    async def log(self, text: str) -> None:
        return None

    async def usage(self, *args, **kwargs) -> None:
        return None


def test_medium_fixes() -> None:
    from agent_config import endpoint_report
    from harness import check_written, issues_text, run_scripts

    oversized = Manifest("Write out/huge.xlsx", "/app")
    oversized.record("out/huge.xlsx", 12_000_000)
    issues = asyncio.run(check_written(_CheckSession(), oversized))
    check(
        "an oversized deliverable is reported, not skipped",
        any("too large" in issue for issue in issues),
        str(issues),
    )

    folder = Manifest("Write the memo into /app/files/ and explain it.", "/app")
    issues = asyncio.run(check_written(_CheckSession(), folder))
    check(
        "an empty named folder is reported",
        any("/app/files/" in issue for issue in issues),
        str(issues),
    )
    issues = asyncio.run(check_written(_CheckSession("memo.docx\n"), folder))
    check(
        "a filled named folder passes",
        not any("/app/files/" in issue for issue in issues),
        str(issues),
    )
    written = Manifest("Write the memo into /app/files/ and explain it.", "/app")
    written.record("/app/files/memo.docx", 1200)
    issues = asyncio.run(check_written(_CheckSession(), written))
    check(
        "a folder that holds a written file is not listed",
        not any("asks for this folder" in issue for issue in issues),
        str(issues),
    )

    text = issues_text([f"problem {number}" for number in range(12)])
    check(
        "the issue list is capped and counted",
        "problem 7" in text and "problem 8" not in text and "and 4 more" in text,
        text,
    )

    session = _CheckSession(code=66)
    manifest = Manifest("Run out/solve.py", "/app")
    issues = asyncio.run(
        run_scripts(session, manifest, ["out/solve.py"], {"out/solve.py"})
    )
    check(
        "a missing script folder is named",
        any("folder does not exist" in issue for issue in issues),
        str(issues),
    )

    cfg = Config(
        model="m",
        effort=None,
        max_output_tokens=10,
        context_tokens=1000,
        result_chars=100,
        vision=False,
        verify_rounds=0,
        max_total_tokens=100,
    )
    saved = os.environ.get("OPENAI_API_KEY")
    os.environ["OPENAI_API_KEY"] = "test"
    try:
        model = Model(cfg, _FakeSession())
    finally:
        if saved is None:
            os.environ.pop("OPENAI_API_KEY", None)
        else:
            os.environ["OPENAI_API_KEY"] = saved
    check("a fresh model has spent nothing", not model.over_budget(), str(model.spent))
    model.spent = 120
    check("a spent token budget is seen", model.over_budget(), str(model.spent))
    toolbox = Toolbox(_FakeSession(), Manifest("x", "/app"), cfg)
    agent = Agent(_FakeSession(), cfg, model, toolbox, "test")
    answer = asyncio.run(
        agent.run([{"role": "user", "content": "go"}], time.monotonic() + 60, [])
    )
    check(
        "a spent budget stops the loop before a model call",
        answer == "" and model.calls == 0,
        f"{answer!r} calls={model.calls}",
    )

    ok, lines = endpoint_report({})
    check(
        "an empty endpoint report fails and names the variable",
        not ok and "MODEL_NAME" in " ".join(lines),
        str(lines),
    )
    ok, lines = endpoint_report(
        {
            "MODEL_NAME": "m",
            "MODEL_API": "google-cloud/m",
            "OPENAI_API_KEY": "secret-value",
        }
    )
    check("a set endpoint report passes", ok, str(lines))
    check("the endpoint report hides the key", "secret-value" not in " ".join(lines))


def test_tool_mask() -> None:
    from agent_config import Config
    from tools import ALL_TOOLS, permitted

    def config(**extra):
        return Config(
            model="m",
            effort=None,
            max_output_tokens=1,
            context_tokens=1,
            result_chars=1,
            vision=False,
            verify_rounds=0,
            **extra,
        )

    names = [
        tool["function"]["name"]
        for tool in permitted(ALL_TOOLS, config(tools=frozenset({"bash"})))
    ]
    check("tool mask keeps only named tools", names == ["bash"], str(names))
    plain = config()
    check("empty mask keeps every tool", len(permitted(ALL_TOOLS, plain)) == len(ALL_TOOLS))


def test_end_to_end() -> None:
    model = MockModel()
    mcp = MockMcp()
    port = free_port()
    tmp = Path(tempfile.mkdtemp(prefix="keystone-test-"))
    workdir = tmp / "app"
    workdir.mkdir()
    (workdir / "data").mkdir()

    import fitz

    doc = fitz.open()
    doc.new_page().insert_text((72, 72), "CHILLED WATER DESIGN FLOW 42 L/S")
    doc.save(workdir / "spec.pdf")
    doc.close()

    instruction = (
        "A chilled-water pump serves a four-storey building. Read spec.pdf and find the design "
        "flow. Write the result to out/report.md as Markdown with the heading '# Report' and the "
        "flow rate in L/s. Keep the calculation notes in out/notes.txt."
    )

    env = {
        **os.environ,
        "PORT": str(port),
        "MODEL_NAME": "mock-engineer",
        "MODEL_API": "openai-compatible/mock-engineer",
        "MODEL_BASE_URL": f"http://127.0.0.1:{model.port}/v1",
        "MODEL_API_KEY": "test",
        "OPENAI_BASE_URL": f"http://127.0.0.1:{model.port}/v1",
        "OPENAI_API_KEY": "test",
        "PLE_EFFORT": "off",
        "PLE_VERIFY_ROUNDS": "2",
        "PYTHONUNBUFFERED": "1",
    }
    log_path = tmp / "serve.log"
    log = log_path.open("wb")
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "serve.py")],
        cwd=str(ROOT),
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    try:
        check("server listens", await_port(port), log_path.read_text(errors="replace")[-800:])
        state = asyncio.run(
            run_task(port, workdir, instruction, f"http://127.0.0.1:{mcp.port}/mcp/")
        )
        output = log_path.read_text(errors="replace")
        check("no harness error frame", not state["error"], state["error"] or "")
        check("done frame sent", state["done"] is not None, output[-1500:])
        report = workdir / "out" / "report.md"
        check("deliverable written", report.exists(), str(workdir))
        if report.exists():
            check("deliverable content", "42.0 L/s" in report.read_text(errors="replace"))
        loads = workdir / "out" / "loads.xlsx"
        check("make_file wrote a workbook", loads.exists(), str(workdir))
        if loads.exists():
            parsed = docs_extract.summarize("loads.xlsx", loads.read_bytes())
            check("workbook parses", "Design" in parsed and "42" in parsed, parsed[:300])
        final = state["done"] or ""
        check("final message names the deliverable", "out/report.md" in final, final[:400])
        notes = "\n".join(state["logs"])
        check("extract tool used", "extract" in notes)
        check("mcp tools listed", "read_sheet" in notes, notes[-1500:])
        check(
            "mcp tool called and its data reached the model",
            "mcp_call" in notes and "MCP says 42" in final,
            notes[-1500:],
        )
        check("verifier pass recorded", "verify2 PASS" in notes, notes[-1200:])
        check(
            "repair round ran",
            "verify1 FAIL" in notes and "keystone: repair1" in notes,
            notes[-1200:],
        )
        check("usage reported", state["usage"] > 0, str(state["usage"]))
        check("files listed in summary", "## Delivered files" in final)
        if FAILURES:
            print("---- serve log ----")
            print(output)
            print("---- protocol log ----")
            print("\n".join(state["logs"])[-6000:])
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="keystone-docs-"))
    try:
        test_manifest()
        test_docs(tmp)
        test_builders()
        test_compaction()
        test_model_fallbacks()
        test_pptx()
        test_shape_and_deliverables()
        test_tool_mask()
        test_script_folder()
        test_medium_fixes()
        test_end_to_end()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print()
    if FAILURES:
        print(f"{len(FAILURES)} check(s) failed: {FAILURES}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
