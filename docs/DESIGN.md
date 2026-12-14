# Design notes

## Phases and why they exist

| Phase | Share of the time limit | What it buys |
|---|---|---|
| Survey | ~1 s, deterministic | File tree, sizes, extensions, available commands and Python modules, before the first prompt |
| Plan | 7–11%, skipped under 30 min | Deliverables with exact paths and formats, inputs, method, risks, checks |
| Build | until 80% used | Executes the plan; writes every deliverable early, then improves it |
| Verify | next 8% | Fresh context, read-only tools, JSON verdict and gaps |
| Repair | until 3 min left | Worker fixes the named gaps in its own conversation |
| Seal | last 3 min | A summary that always names every delivered file |

A single 6-hour conversation drifts: the model forgets a deliverable, re-reads a
50-page spec, or fills the context window. Splitting the work keeps the build
prompt short, gives the reviewer no attachment to the worker's reasoning, and
reserves time to fix what the reviewer finds.

## Decisions

**Parse documents in the harness container.** The task container is isolated,
offline, and its packages are unknown. `extract` reads bytes over the protocol
and parses them with the pinned dependencies of the entry: PDF text plus
detected tables plus page rendering, DOCX paragraphs and tables, XLSX sheets and
formulas, DXF layers/entities/dimensions, IFC schema/storeys/spaces/property
values. A scanned drawing still needs vision, so `mode=image` renders the page
for Claude, Gemini, and GPT models.

**Build deliverables where the libraries are.** `make_file` turns a JSON spec
into a valid XLSX workbook (sheets, formulas, bold header), DOCX memo (title,
headings, paragraphs, bullets, tables), PDF report with the same block list, or
ZIP archive (text, base64, or a file the harness already wrote), or an IFC4
model (walls, slabs, columns, and spaces as extruded solids, with the project,
site, storeys, SI units, and property sets already in place). The IFC builder
numbers every STEP entity, so the model only supplies names and dimensions in
metres. The bytes go over the protocol, so the task image's packages never
decide whether the format is possible. This matters most on the checks tasks,
where the hand-over is usually a zip of workbooks, and on the rubric tasks,
where it is a memo.

**Treat a `.py` deliverable as a program.** When the task asks for a script, a
grader runs it without arguments. The worker prompt says so, `check_deliverable`
compiles the file, and after the build the harness runs each named script in
its folder with a 120 s timeout. A crash, a missing import, or a missing output
becomes a repair item instead of a silent zero.

**Generic deliverable detection.** `state.py` scans the task text for paths with
extensions a grader reads. The list is offered to the planner and used by the
seal step; it never decides the answer. Paths that already exist in the
container are marked as inputs, not missing outputs.

**Budget from the task, not from a step count.** Every phase has an absolute
deadline derived from `limits.agent_timeout_sec`. Calls are capped by the time
left in the phase, and the last minutes are reserved for the summary. A 6-hour
task and a 20-minute task use the same code with different shares.

**One model, three roles.** All roles use the declared `model_api`; no second
key is needed. The planner and verifier get read-only tools, which removes the
risk that a reviewer "fixes" a file while checking it.

**Deterministic seal.** The last summary is assembled from tracked writes, a final
`stat` of every expected path (this catches files created through bash), the
reviewer verdict, and the worker's last message. A model call is only made
when the worker produced no usable closing text, and its output is accepted
only if it looks like a summary.

**Route by the graded shape.** `shape.py` reads the task text and the paths it
names. A folder deliverable means a rubric grader reads the whole folder, so the
worker also writes a memo: basis of design, assumptions, recomputable numbers,
a file index, and the gaps that remain. A single file deliverable means a
checker reads one file, so the worker spends its time on that file. The shape
only changes the brief, never the answer.

**Open every deliverable before the reviewer does.** `deliverables.py` checks
the bytes the harness wrote: zip members and paths, workbook sheets and formulas,
memo length, PDF pages, Python syntax, IFC header and footer. A file that does
not open fails the round even when the model says PASS, and the repair message
names the field. The check reads at most 9 MB, because the protocol caps
`read_file` at 10 MB; a bigger file is reported and must be inspected with
bash, so a large workbook is never silently unchecked. A folder the task names
is listed too, because a rubric grader that opens an empty folder scores
nothing.

**Cap the spend, not only the time.** A six-hour task can call the model
hundreds of times. `PLE_MAX_TOKENS` sets one ceiling for the whole task; when
the endpoint's reported usage reaches it, every role stops, the verification
rounds are skipped, and the seal still runs. The cap is a run setting, so a
cheap model and an expensive one can use the same commit.

**Patch templates instead of rebuilding them.** `make_file` takes an optional
`template` path and applies cell, sheet, row, or text edits to a copy. Graders
compare sheet names, formulas, headers, and revision blocks, and those survive
only if the harness copies the file it was given.

**Make ablations a runtime switch.** `PLE_TOOLS` masks the tool list, and
`PLE_VERIFY_ROUNDS`, `PLE_EFFORT`, and `PLE_CONTEXT_TOKENS` cover the rest. A
tool ablation therefore needs no code change, and one commit can produce every
run, which keeps a single artifacts set valid.

## Failure modes this targets

| Failure | Mitigation |
|---|---|
| Stops early, no deliverable | Early-write instruction, reminder after 14 steps, seal listing, `done` before timeout |
| Misreads a drawing callout | `extract` with page text and tables; page images for vision models |
| Wrong code clause or table | Planner names the edition; verifier recomputes and checks the edition |
| Unit or datum error | Prompts demand explicit units and conversions; verifier recomputes from source |
| Leaves placeholders or empty tables | Verifier reads every deliverable and returns specific gaps |
| Wrong file format, or no writer in the task image | `make_file` builds XLSX/DOCX/PDF/ZIP/IFC in the harness |
| Context overflow mid-task | Compaction stubs old tool output, re-injects the notebook, retries on context-400 |
| One malformed turn kills the run | Refused turn is dropped once; retries on 429/5xx/timeout; fallback summary |
| Timeout without a summary | `session.final_message` updated on every answer; seal in the last 3 minutes |

## Ablations worth running for the writeup

Each is a one-line change or env var, so the dev-set score can be attributed:

1. `PLE_VERIFY_ROUNDS=0` vs `2`: value of independent verification.
2. Remove `extract` from `ALL_TOOLS`: cost of reading drawings as raw text.
3. Remove the early-write reminder (step 14): partial credit on timed-out tasks.
   Remove a tool with `PLE_TOOLS` (for example `PLE_TOOLS=bash,read_file,write_file`).
4. `PLE_EFFORT=high` vs `max`: score per dollar and per hour.
5. Same harness on two model families (for example
   `google-cloud/claude-opus-5-5` and `google-cloud/gemini-4-argon`), with the
   rubric-3 comparison table.

## Cost controls

* One planner pass, two verification rounds, and no per-step summarizer model.
* Tool output clipped to 20k characters; old results compacted at 72% of the
  context budget.
* Claude prompt caching marked on the system prompt and newest message.
* Repair rounds run in the existing worker conversation, so the context is
  already cached.
* `PLE_MAX_TOKENS` stops every role at a fixed total, then seals the files.
