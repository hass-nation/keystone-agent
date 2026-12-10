"""Tool schemas and their execution against the task container.

Every side effect goes through the evaluator's exec/write_file/http requests, so
the harness never touches the task container directly. Parsing of documents
happens in the harness container (see docs_extract.py).
"""

from __future__ import annotations

import base64
import json
import shlex
from dataclasses import dataclass, field
from typing import Any

import taskbridge

import deliverables
import docs_build
import docs_extract
from agent_config import Config
from state import Manifest


@dataclass
class ToolResult:
    """Text plus optional images returned to the model for one tool call."""

    text: str
    images: list[tuple[bytes, str]] = field(default_factory=list)


def _fn(name: str, description: str, properties: dict[str, Any], required: list[str]):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


BASH = _fn(
    "bash",
    "Run a bash command inside the task container (starts in the workdir) and return its exit "
    "code and combined output. Use it for computation, file inspection, and running scripts. "
    "Non-interactive only. Output over ~20k characters is cut.",
    {
        "command": {"type": "string", "description": "The bash command to run."},
        "timeout_sec": {
            "type": "integer",
            "description": "Timeout in seconds (default 120, max 600).",
        },
    },
    ["command"],
)

READ = _fn(
    "read_file",
    "Read a text file from the task container with line numbers. For PDF, DOCX, XLSX, DXF, IFC, "
    "PowerPoint, or images use extract instead.",
    {
        "path": {"type": "string", "description": "Path, absolute or relative to the workdir."},
        "offset_line": {"type": "integer", "description": "First line to show (default 1)."},
        "max_lines": {"type": "integer", "description": "Lines to show (default 300, max 2000)."},
    },
    ["path"],
)

WRITE = _fn(
    "write_file",
    "Create or overwrite a file with exact text. Parent folders are created. Use it for every "
    "deliverable and every script you want to keep.",
    {
        "path": {"type": "string", "description": "Destination path."},
        "content": {"type": "string", "description": "Full UTF-8 text content."},
    },
    ["path", "content"],
)

EDIT = _fn(
    "edit_file",
    "Replace one exact, unique text snippet in a file. Fails if the snippet is absent or appears "
    "more than once, so include enough context.",
    {
        "path": {"type": "string", "description": "File to change."},
        "old_string": {"type": "string", "description": "Exact text to replace."},
        "new_string": {"type": "string", "description": "Replacement text."},
    },
    ["path", "old_string", "new_string"],
)

LIST = _fn(
    "list_dir",
    "List a directory tree with file sizes (depth 2 by default).",
    {
        "path": {"type": "string", "description": "Directory (default the workdir)."},
        "depth": {"type": "integer", "description": "Recursion depth (default 2, max 5)."},
    },
    [],
)

SEARCH = _fn(
    "search",
    "Search file contents with grep across the workdir and return matching lines.",
    {
        "pattern": {"type": "string", "description": "Basic or extended regular expression."},
        "path": {"type": "string", "description": "Directory or file to search (default .)."},
        "glob": {"type": "string", "description": "Optional include glob, e.g. '*.csv'."},
    },
    ["pattern", "path"],
)

MAKE = _fn(
    "make_file",
    "Build a valid XLSX workbook, DOCX memo, PDF report, ZIP archive, or IFC4 model in the "
    "harness and write it to the task container. Use it whenever the task asks for a "
    "spreadsheet, Word document, PDF, zip, or IFC model: the task image may have no writer "
    "library. Specs: XLSX "
    "{\"sheets\":[{\"name\",\"rows\":[[...]]}]} (a string starting with '=' is a formula); "
    "DOCX and PDF {\"title\",\"blocks\":[{\"type\":\"heading\",\"text\",\"level\"}|"
    "{\"type\":\"paragraph\",\"text\"}|{\"type\":\"bullets\",\"items\":[...]}|"
    "{\"type\":\"table\",\"rows\":[[...]],\"header\":true}|{\"type\":\"pagebreak\"}]}; "
    "ZIP {\"members\":[{\"path\":\"submission/a.csv\",\"text\":\"...\"}]}, each member "
    "with text, b64, or source (a path you already wrote; source must be under 10 MB, "
    "else pack it with bash and add it there); IFC4 {\"storeys\":[{\"name\",\"elevation\"}], "
    "\"walls\":[{\"name\",\"storey\",\"x0\",\"y0\",\"x1\",\"y1\",\"height\",\"thickness\"}], "
    "\"slabs\":[{\"name\",\"storey\",\"outline\":[[x,y],...],\"thickness\"}], "
    "\"spaces\":[{\"name\",\"storey\",\"outline\":[[x,y],...],\"height\"}], "
    "\"columns\":[{\"name\",\"storey\",\"x\",\"y\",\"size\",\"height\"}]}, all lengths in "
    "metres. "
    "To fill a template the task gives you, set template to its path and "
    "put the cell, sheet, append, or replace edits in spec.",
    {
        "path": {"type": "string", "description": "Destination path with the right extension."},
        "format": {
            "type": "string",
            "enum": ["xlsx", "docx", "pdf", "zip", "ifc"],
            "description": "File format to build; not needed with template.",
        },
        "spec": {"type": "object", "description": "Content spec, or edits when template is set."},
        "template": {
            "type": "string",
            "description": "Path of an XLSX or DOCX template to copy and edit.",
        },
    },
    ["path", "spec"],
)

CHECK = _fn(
    "check_deliverable",
    "Open a file you wrote and report whether it is a usable deliverable: zip members, workbook "
    "sheets and formulas, memo length, PDF pages, Python syntax, IFC header. Run it on every "
    "deliverable before you finish.",
    {"path": {"type": "string", "description": "Deliverable path."}},
    ["path"],
)

EXTRACT = _fn(
    "extract",
    "Read a PDF, DOCX, PPTX, XLSX, CSV, DXF, IFC, image, or text file and return its text: page "
    "text and tables for PDFs, sheets and cells for workbooks, entities and text for drawings, "
    "storeys and properties for IFC. mode=image renders a PDF page (or shows an image) so you "
    "can look at it. Use page like '1-3,7'.",
    {
        "path": {"type": "string", "description": "File to read."},
        "mode": {
            "type": "string",
            "enum": ["text", "image", "formulas"],
            "description": "text (default), image for a rendered page, formulas for XLSX.",
        },
        "page": {"type": "string", "description": "Page or sheet name/range."},
        "max_chars": {"type": "integer", "description": "Character cap (default 24000)."},
    },
    ["path"],
)

NOTEBOOK = _fn(
    "notebook",
    "Record durable facts you must not lose: deliverable paths, unit basis, code editions, key "
    "inputs, computed values, and what remains. Notes survive context compaction.",
    {"text": {"type": "string", "description": "Fact or decision to keep."}},
    ["text"],
)

MCP_TOOLS = _fn(
    "mcp_tools",
    "List the tools of the task's MCP application servers (spreadsheets, documents, email, CAD, "
    "and so on). Call this before using mcp_call when the task mentions such an app.",
    {"server": {"type": "string", "description": "Server name (optional)."}},
    [],
)

MCP_CALL = _fn(
    "mcp_call",
    "Call one tool on a task MCP server with JSON arguments.",
    {
        "tool": {"type": "string", "description": "Tool name from mcp_tools."},
        "arguments": {"type": "object", "description": "Arguments object for the tool."},
        "server": {"type": "string", "description": "Server name when there are several."},
    },
    ["tool", "arguments"],
)

READ_ONLY = [BASH, READ, LIST, SEARCH, EXTRACT, CHECK, MCP_TOOLS, MCP_CALL]
ALL_TOOLS = [
    BASH,
    READ,
    WRITE,
    EDIT,
    MAKE,
    CHECK,
    LIST,
    SEARCH,
    EXTRACT,
    NOTEBOOK,
    MCP_TOOLS,
    MCP_CALL,
]


def permitted(tools: list[dict[str, Any]], cfg: Config) -> list[dict[str, Any]]:
    """Drops tools disabled with PLE_TOOLS; an empty mask keeps every tool."""
    if not cfg.tools:
        return tools
    return [t for t in tools if t["function"]["name"] in cfg.tools]


def clip(text: str, limit: int) -> str:
    """Keeps the head and tail of a long tool result."""
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n[... {len(text) - limit} characters cut ...]\n{text[-half:]}"


class Toolbox:
    """Executes tool calls and records what was written."""

    def __init__(
        self,
        session: taskbridge.Session,
        manifest: Manifest,
        cfg: Config,
    ):
        self.session = session
        self.manifest = manifest
        self.cfg = cfg
        self.result_chars = cfg.result_chars
        self.writes = 0
        self.calls = 0
        self._mcp: dict[str, taskbridge.MCPClient] = {}
        self._mcp_catalog: dict[str, list[dict[str, Any]]] = {}

    async def call(self, name: str, args: dict[str, Any]) -> ToolResult:
        """Dispatches one tool call, turning every failure into model-readable text."""
        self.calls += 1
        if self.cfg.tools and name not in self.cfg.tools:
            return ToolResult(f"error: tool {name} is disabled for this run")
        handler = getattr(self, f"_{name}", None)
        if handler is None:
            return ToolResult(f"error: there is no tool named {name}")
        try:
            result = await handler(args)
        except taskbridge.Cancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - a tool must never end the task
            return ToolResult(f"error: {type(exc).__name__}: {exc}")
        if isinstance(result, str):
            result = ToolResult(result)
        return ToolResult(clip(result.text, self.result_chars), result.images)

    # -- shell and files -----------------------------------------------------

    async def _bash(self, args: dict[str, Any]) -> str:
        command = str(args["command"])
        timeout = int(args.get("timeout_sec") or 120)
        result = await self.session.exec(command, timeout_sec=min(max(timeout, 1), 600))
        code = result.get("exit_code", 0)
        output = result.get("output") or ""
        head = f"exit {code}" + (" (timed out)" if result.get("timed_out") else "")
        if result.get("truncated"):
            head += " [output truncated by the evaluator]"
        return f"{head}\n{output}" if output else head

    async def _read_file(self, args: dict[str, Any]) -> str:
        path = str(args["path"])
        try:
            raw = await self.session.read_file(path)
        except taskbridge.TaskError as exc:
            return (
                f"error: {exc}. For a file over 10 MB use bash slices, e.g. "
                f"`head -c 200000 {shlex.quote(path)}`."
            )
        if b"\x00" in raw[:8192]:
            return (
                f"{path} is binary ({len(raw)} bytes). Use extract mode=text, or mode=image "
                "for a drawing page."
            )
        text = raw.decode("utf-8", "replace")
        lines = text.splitlines()
        start = max(1, int(args.get("offset_line") or 1))
        limit = min(max(int(args.get("max_lines") or 300), 1), 2000)
        chunk = lines[start - 1 : start - 1 + limit]
        numbered = "\n".join(f"{start + i:>6}\t{line}" for i, line in enumerate(chunk))
        tail = ""
        if start - 1 + limit < len(lines):
            tail = (
                f"\n[... {len(lines)} lines total; continue with offset_line="
                f"{start + limit} ...]"
            )
        return f"{path}: {len(lines)} lines, {len(raw)} bytes\n{numbered}{tail}"

    async def _write_file(self, args: dict[str, Any]) -> str:
        path = str(args["path"])
        content = args["content"]
        if not isinstance(content, str):
            content = json.dumps(content, indent=2, ensure_ascii=False)
        size = await self.session.write_file(path, content)
        self.writes += 1
        self.manifest.record(path, size)
        return f"wrote {size:,} bytes to {path}"

    async def _make_file(self, args: dict[str, Any]) -> str:
        path = str(args["path"])
        spec = args.get("spec") or {}
        if not isinstance(spec, dict):
            return "error: spec must be a JSON object"
        template = str(args.get("template") or "")
        if template:
            source = await self.session.read_file(template)
            fmt = template.rsplit(".", 1)[-1].lower()
            data = docs_build.patch(template, source, spec)
        else:
            fmt = str(args.get("format") or path.rsplit(".", 1)[-1]).lower()
            if fmt == "zip":
                spec = await self._zip_spec(spec)
            data = docs_build.build(fmt, spec)
        size = await self.session.write_file(path, data)
        self.writes += 1
        self.manifest.record(path, size)
        source_note = f" from {template}" if template else ""
        return f"wrote {size:,} bytes of {fmt} to {path}{source_note}"

    async def _zip_spec(self, spec: dict[str, Any]) -> dict[str, Any]:
        """Replaces {"source": path} zip members with that file's bytes as b64.

        A workbook or report the harness wrote earlier can go into the archive
        without the model copying its bytes. A source file may be up to the
        protocol's 10 MB read limit.
        """
        members = spec.get("members")
        if not isinstance(members, list):
            return spec
        resolved: list[Any] = []
        for member in members:
            if not isinstance(member, dict) or "source" not in member:
                resolved.append(member)
                continue
            if "text" in member or "b64" in member:
                raise ValueError(
                    "a zip member uses source or text/b64, not more than one"
                )
            source = str(member.get("source") or "")
            try:
                raw = await self.session.read_file(source)
            except taskbridge.TaskError as exc:
                raise ValueError(
                    f"cannot read source {source}: {exc}. A source file must be "
                    "under 10 MB; pack a bigger one with bash instead"
                ) from exc
            item = {key: value for key, value in member.items() if key != "source"}
            item["b64"] = base64.b64encode(raw).decode("ascii")
            resolved.append(item)
        return {**spec, "members": resolved}

    async def _check_deliverable(self, args: dict[str, Any]) -> str:
        path = str(args["path"])
        raw = await self.session.read_file(path)
        report = deliverables.inspect(path, raw)
        lines = [f"{path}: {'ok' if report.ok else 'PROBLEM'}", report.summary]
        lines += [f"- {problem}" for problem in report.problems[:12]]
        return "\n".join(lines)

    async def _edit_file(self, args: dict[str, Any]) -> str:
        path = str(args["path"])
        old = str(args["old_string"])
        new = str(args["new_string"])
        raw = await self.session.read_file(path)
        text = raw.decode("utf-8", "replace")
        count = text.count(old)
        if count == 0:
            return f"error: that text is not in {path}; read the file again"
        if count > 1:
            return (
                f"error: that text appears {count} times in {path}; include more context "
                "so it is unique"
            )
        updated = text.replace(old, new, 1)
        size = await self.session.write_file(path, updated)
        self.writes += 1
        self.manifest.record(path, size)
        at = text.index(old)
        first = text.count("\n", 0, at) + 1
        around = updated.splitlines()[max(0, first - 3) : first + 8]
        return f"edited {path} at line {first}, now {size:,} bytes\n" + "\n".join(around)

    async def _list_dir(self, args: dict[str, Any]) -> str:
        path = shlex.quote(str(args.get("path") or "."))
        depth = min(max(int(args.get("depth") or 2), 1), 5)
        command = (
            f"find {path} -maxdepth {depth} -not -path '*/.git/*' "
            "-printf '%y %10s %p\\n' 2>&1 | head -400"
        )
        result = await self.session.exec(command, timeout_sec=60)
        return (result.get("output") or "").strip() or "(empty)"

    async def _search(self, args: dict[str, Any]) -> str:
        pattern = shlex.quote(str(args["pattern"]))
        path = shlex.quote(str(args.get("path") or "."))
        include = ""
        glob = str(args.get("glob") or "").strip()
        if glob:
            include = f" --include={shlex.quote(glob)}"
        command = (
            f"grep -rInE --binary-files=without-match --exclude-dir=.git{include} "
            f"-e {pattern} {path} 2>&1 | head -120"
        )
        result = await self.session.exec(command, timeout_sec=90)
        output = (result.get("output") or "").strip()
        return output or "(no match)"

    # -- document understanding ---------------------------------------------

    async def _extract(self, args: dict[str, Any]) -> ToolResult:
        path = str(args["path"])
        mode = str(args.get("mode") or "text")
        page = str(args.get("page") or "")
        limit = min(max(int(args.get("max_chars") or 24_000), 2_000), 60_000)
        raw = await self.session.read_file(path)
        if mode == "image" and self.cfg.vision:
            if docs_extract.kind(path, raw) == "pdf":
                png, label = docs_extract.pdf_render(raw, page or "1")
                return ToolResult(f"rendered {path} {label}", [(png, f"{path} {label}")])
            if docs_extract.kind(path, raw) in ("image", "tiff"):
                return ToolResult(f"image {path}", [(docs_extract.shrink(raw), path)])
            return ToolResult(f"{path} is not a page image; extract mode=text instead")
        if mode == "formulas" and docs_extract.kind(path, raw) == "xlsx":
            return ToolResult(docs_extract.xlsx_text(raw, page, limit, formulas=True))
        return ToolResult(docs_extract.summarize(path, raw, limit, page))

    async def _notebook(self, args: dict[str, Any]) -> str:
        text = str(args["text"]).strip()
        if not text:
            return "error: nothing to record"
        self.manifest.note(text)
        return f"recorded ({len(self.manifest.notes)} notes kept)"

    # -- MCP applications ---------------------------------------------------

    async def _client(self, name: str) -> taskbridge.MCPClient:
        servers = {s.get("name"): s for s in self.session.mcp_servers}
        if not servers:
            raise ValueError(
                "this task has no MCP servers; use bash, read_file, extract, and make_file"
            )
        if name and name not in servers:
            raise ValueError(f"no MCP server named {name}; have {list(servers)}")
        chosen = servers[name] if name else next(iter(servers.values()))
        key = str(chosen.get("name"))
        if key not in self._mcp:
            client = taskbridge.MCPClient(self.session, str(chosen["url"]))
            await client.initialize()
            self._mcp[key] = client
        return self._mcp[key]

    async def _mcp_tools(self, args: dict[str, Any]) -> str:
        if not self.session.mcp_servers:
            return "this task has no MCP servers; use bash, read_file, and extract"
        name = str(args.get("server") or "")
        servers = self.session.mcp_servers
        chosen = [s for s in servers if not name or s.get("name") == name]
        if not chosen:
            return f"no MCP server named {name}; have {[s.get('name') for s in servers]}"
        lines: list[str] = []
        for server in chosen:
            key = str(server.get("name"))
            client = await self._client(key)
            if key not in self._mcp_catalog:
                self._mcp_catalog[key] = await client.list_tools()
            tools = self._mcp_catalog[key]
            lines.append(f"# {key}: {len(tools)} tools")
            for tool in tools[:200]:
                desc = (tool.get("description") or "").strip().replace("\n", " ")[:110]
                lines.append(f"- {tool.get('name')}: {desc}")
            if len(tools) > 200:
                lines.append(f"[... {len(tools) - 200} more tools ...]")
        return "\n".join(lines)

    async def _mcp_call(self, args: dict[str, Any]) -> str:
        if not self.session.mcp_servers:
            return "this task has no MCP servers; use bash, read_file, extract, and make_file"
        tool = str(args["tool"])
        arguments = args.get("arguments") or {}
        if not isinstance(arguments, dict):
            return "error: arguments must be a JSON object"
        client = await self._client(str(args.get("server") or ""))
        result = await client.call_tool(tool, arguments)
        content = result.get("content")
        if isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    parts.append(str(item.get("text", "")))
                else:
                    parts.append(json.dumps(item)[:2000])
            return "\n".join(parts) or json.dumps(result)[:8000]
        return json.dumps(result)[:8000]
