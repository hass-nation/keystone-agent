# Keystone

[![checks](https://github.com/hass-nation/keystone-agent/actions/workflows/checks.yml/badge.svg)](https://github.com/hass-nation/keystone-agent/actions/workflows/checks.yml)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](requirements.txt)

A staged agent harness for [Physical-Engineering's Last Exam](https://ple-bench.com/)
(Kaggle: `physical-engineerings-last-exam`).

Keystone runs as a WebSocket server, solves one long-horizon engineering task per
connection, and reports progress, token usage, and a closing summary over the
competition protocol.

## Status

The harness is feature-complete, and every local suite passes, but it has not
run on the dev set yet. The dev-set `artifacts/` are missing: a run needs
Docker, the competition kit, and a model endpoint. `docs/RUNBOOK.md` has the
commands. Until the artifacts exist, the entry is not submittable.

```
submission.yaml   entry name, target model, install and serve commands
serve.py          binds 0.0.0.0:$PORT and hands each task to harness.solve
harness.py        survey -> plan -> build -> verify -> repair -> seal
agent.py          model client, tool loop, retries, context compaction
agent_config.py   settings shared by the loop and the toolbox
tools.py          bash, read/write/edit/make, check, search, extract, MCP tools
docs_extract.py   PDF/DOCX/XLSX/PPTX/DXF/IFC parsing (runs in the harness container)
docs_build.py     XLSX/DOCX/PDF/ZIP/IFC building (same container, so format never blocks)
prompts.py        planner, worker, verifier, and closing-summary prompts
state.py          deliverable tracking and phase budgets
taskbridge.py     competition protocol (vendored from google-research/ple, Apache-2.0)
tests/            mock evaluator + mock model; runs the whole protocol locally
```

## What it does differently

* **Reads documents where the libraries are.** The task container has no
  internet and unknown packages, so `read_file` bytes are parsed in the harness
  container with PyMuPDF, python-docx, openpyxl, and ezdxf. A PDF drawing set,
  a DOCX spec, an XLSX schedule, a DXF sheet, or an IFC model becomes text even
  when the task image has no parser at all. A ZIP package is listed, and its
  small members (text, PDF, DOCX, XLSX, IFC) are read in the harness.
* **Builds the deliverable, not only the text.** `make_file` writes a valid
  XLSX workbook, DOCX memo, PDF report, ZIP archive, or IFC4 model from a JSON
  spec using the harness's own openpyxl, python-docx, PyMuPDF, and `zipfile`. The
  IFC builder numbers the STEP entities, so an IFC deliverable is a valid model
  and not an attempt at one. A task image without those libraries is no longer
  a reason to fail a spreadsheet or zip deliverable. A `.py` deliverable is
  treated as a program the grader runs.
* **Writes deliverables before it is done thinking.** The prompt requires a
  minimal valid file at every requested path within the first tool calls, and
  the harness reminds the model if nothing was written. A timeout still leaves
  gradable files.
* **Verifies with a second, independent context.** A reviewer agent reopens the
  files and recomputes the key numbers with read-only tools, returns JSON gaps,
  and the worker repairs them.
* **Seals deterministically.** The `done` message lists every deliverable path
  and size even if the model's last reply is poor, because graders read
  `done.final_message` alongside the files.
* **Keeps the budget.** Phase deadlines come from `limits.agent_timeout_sec`;
  model calls stop before the seal window, and a cancelled task sends the last
  summary. `PLE_MAX_TOKENS` caps the task's total tokens and stops the loop
  early, so one task cannot spend the whole budget.

## Local checks (no Docker, no paid model)

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt   # .venv/Scripts on Windows
.venv/bin/python tests/run_checks.py
.venv/bin/python scripts/fair_play.py
```

On Windows, use `.venv/Scripts/python.exe` for the same command. The preflight
names every missing gate and the command that closes it:

```bash
bash scripts/dev_run.sh --check
```

`--check` exits 1 while any gate is closed.

The test starts a mock evaluator that speaks the real protocol, a mock
OpenAI-compatible model that plays planner, worker, and verifier, and asserts
that commands, document extraction, repairs, usage reports, and the `done`
frame all work.

## Settings

| Variable | Default | Effect |
|---|---|---|
| `MODEL_NAME` | set by evaluator | Model id sent in requests |
| `PLE_EFFORT` | `max` for Claude/GLM, `high` otherwise | `reasoning_effort`; `off` omits it |
| `PLE_MAX_OUTPUT_TOKENS` | 32000 (8192 for Gemma/Llama) | Output cap per call |
| `PLE_CONTEXT_TOKENS` | 150000 | Compaction starts at 72% of this |
| `PLE_RESULT_CHARS` | 20000 | Tool output kept in context |
| `PLE_VERIFY_ROUNDS` | 2 | Verify/repair rounds |
| `PLE_TOOLS` | all | Comma-separated tool names to keep, for ablations |
| `PLE_MAX_TOKENS` | `0` (no cap) | Total input plus output tokens for one task; the loop stops and seals at the cap |
| `PLE_VISION` | on for Claude/Gemini/GPT | Render PDF pages as images |

## Run on the dev set

`artifacts/` is **not generated yet**: it must come from `eval/run.py` with the
competition kit, Docker, Harbor, and a model endpoint. On Windows the kit runs
inside WSL, because it imports `fcntl`. `docs/RUNBOOK.md` has the setup and the
submission checklist; `bash scripts/dev_run.sh` runs the checks, a four-task
pilot, and the analysis.

```bash
bash scripts/dev_run.sh          # kit check, pilot, analysis
bash scripts/dev_run.sh --full   # pilot, then the 18 tuning tasks
```

## Where to read next

| File | What it holds |
|---|---|
| `docs/DESIGN.md` | Why the stages, the parsers, and the budget work this way |
| `docs/RUNBOOK.md` | Setup, the dev run, and the submission checklist |
| `docs/DEV_SPLIT.md` | The 18 tuning tasks and the 11 held-out tasks |
| `docs/WRITEUP.md` | Draft competition writeup |
| `docs/CHECKLIST.md` | Every competition rule, where it is met, and how it is checked |
| `scripts/fair_play.py` | Lints the submission files for a task id, an answer, or a stray host |
| `scripts/replay.py` | Turns an exported trajectory into a readable trace |
| `scripts/plot_run.py` | Draws the score-against-tokens and failure-class figures |
