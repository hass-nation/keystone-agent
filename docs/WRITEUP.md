# Keystone: ship a file before you think

**Repository:** https://github.com/hass-nation/keystone-agent · **Commit:** ⟨40-character SHA⟩
**Model:** `google-cloud/claude-opus-5-5` · **Dev score:** ⟨0.00⟩ over the 18 tuning tasks, ⟨0.00⟩ over the 11 held-out tasks
**Local judge:** Claude Opus 5.5, the competition judge. ⟨Change this line if the run used the fallback.⟩

> Draft. Every ⟨…⟩ comes from the dev run (`docs/RUNBOOK.md`). Fill the numbers
> and the one traced task before you submit. The body is about 1,200 words; keep
> the filled text under 2,000. Do not submit this text as it is.

## Headline

⟨One measured sentence, near the top. Shape: "Writing a minimal deliverable in
the first ten tool calls and checking it in a second context raised the dev
score from X to Y, at Z% more tokens."⟩

## The problem

A PLE task is a working day, not a question. The engineer reads a drawing set, a
specification, and a schedule, does the calculation, and hands over a file that
another engineer can open. The task container is offline. The time limit is six
hours. The grader reads files, not prose.

A single long conversation fails in four ways:

1. It stops before it writes anything.
2. It re-reads a long specification until the context is full.
3. It trusts its own arithmetic.
4. It runs out of time with a good answer in its head and nothing on disk.

## The harness

Five stages and a seal, one model, one budget (Figure 1).

![Figure 1: build, serve, task, and the five stages](figures/architecture.png)

| Stage | Share of the limit | What it does |
|---|---|---|
| Survey | about 1 s | File tree, sizes, extensions, commands, Python modules. No model call. |
| Plan | 7–11% | Deliverables with exact paths and formats, inputs, method, risks, checks. |
| Build | until 80% used | Writes a minimal valid file at every path early, then improves it. |
| Verify | next 8% | Fresh context, read-only tools, JSON verdict and gaps. |
| Repair | until 3 min left | The builder fixes the named gaps in its own conversation. |
| Seal | last 3 min | A summary that always names every delivered file. |

The planner names the code edition and the units, because most wrong answers in
this domain are a wrong clause or a wrong unit, not a wrong method.

The builder writes first. A timeout then still leaves gradable files. The
harness reminds the model after 14 steps if nothing was written.

The verifier has no attachment to the builder's reasoning. It reopens every
deliverable, recomputes the key numbers, and returns `FAIL` with specific gaps.

The repair round runs in the builder's conversation, so the context is already
cached. The seal assembles the final message from tracked writes, a final
`stat` of every expected path, the verdict, and the worker's last text.

## Documents where the libraries are

The task image is offline and its packages are unknown. A PDF drawing set may
have no parser. A workbook deliverable may have no writer. Keystone moves both
jobs into the serve container, where the pinned dependencies are known.

`extract` reads bytes over the protocol and parses them with PyMuPDF (text,
tables, page render), python-docx, openpyxl, ezdxf, and a small IFC reader. A
scanned sheet still needs vision, so `mode=image` renders the page for Claude,
Gemini, and GPT models.

`make_file` turns a JSON spec into a valid XLSX workbook, DOCX memo, or PDF
report with the same libraries. The task image's packages never decide whether
the format is possible.

## Verification with a second context

⟨Measured effect of `PLE_VERIFY_ROUNDS=0` vs `2`: score, calls, tokens.⟩

The verifier is a separate conversation with read-only tools. It sees the task,
the plan, and the deliverable paths, not the builder's tool history. That is the
point: a reviewer who watched every step tends to agree with them.

It returns one JSON object: `verdict`, `checked`, `gaps`, `values`. The harness
reads `PASS` from that object, or from a reply that starts with PASS; anything
else is a repair round, up to `PLE_VERIFY_ROUNDS`.

## Budget, retries, and the seal

Every phase has an absolute deadline from `limits.agent_timeout_sec`. Model
calls stop before the seal window. A cancelled task sends the last summary.

The client retries 429 and 5xx with backoff; a timed-out call is retried at
once. It compacts the conversation at 72% of the context budget by stubbing old
tool output and dropping old turns, and it compacts and retries when the
endpoint reports a full context. If an endpoint refuses `max_completion_tokens`
or `reasoning_effort`, it drops that parameter and sends the call again. A
refused assistant turn is dropped (at most twice), not fatal.

## Results

Table 1. Dev set: 18 tuning tasks, then the 11 held-out tasks once (29 in all), one run per model.

| Model | Dev score | Calls | Input tokens | Output tokens | Wall time | Cost |
|---|---|---|---|---|---|---|
| `claude-opus-5-5` | ⟨0.00⟩ | ⟨0⟩ | ⟨0⟩ | ⟨0⟩ | ⟨0 h⟩ | ⟨$0⟩ |
| ⟨second model⟩ | ⟨0.00⟩ | ⟨0⟩ | ⟨0⟩ | ⟨0⟩ | ⟨0 h⟩ | ⟨$0⟩ |

Figure 2 (`scripts/plot_run.py`): score against tokens, with the plateau marked.

## Failure analysis

Figure 3 (`scripts/plot_run.py`): failures over the 29 dev tasks, by discipline and by cause.

Table 2. Causes, tasks, and what the harness does now.

| Cause | Tasks | Mitigation | Measured effect |
|---|---|---|---|
| Stops early, no file | ⟨n⟩ | Early write, reminder at step 14, seal | ⟨…⟩ |
| Misreads a callout | ⟨n⟩ | Page text, tables, page images | ⟨…⟩ |
| Wrong clause or edition | ⟨n⟩ | Planner names the edition; verifier checks it | ⟨…⟩ |
| Unit or datum error | ⟨n⟩ | Explicit units; verifier recomputes | ⟨…⟩ |
| Placeholder or empty table | ⟨n⟩ | Verifier reads every deliverable | ⟨…⟩ |
| Wrong format | ⟨n⟩ | `make_file` in the serve container | ⟨…⟩ |
| Context overflow | ⟨n⟩ | Compaction and one context retry | ⟨…⟩ |
| Timeout without a summary | ⟨n⟩ | Seal in the last 3 minutes | ⟨…⟩ |

## One task, step by step

⟨Trace one dev task against a licensed engineer's workflow. Name the task, the
files it read, the numbers it computed, the check it ran, and the point where
the plan held or the model shortcut. Quote the verifier's gap text.⟩

## Cross-model generalizability

⟨Which changes helped both models, and which helped one. Use Table 1 and the
ablation runs.⟩

## Efficiency and scaling

⟨Score per dollar and per hour. Where the curve flattens. What the next 2× of
compute would buy, and what it would not.⟩

## What did not work

⟨At least two honest negatives: for example, a longer plan prompt, more verify
rounds, or a second model as a reviewer.⟩

## Reproduction

```bash
git clone https://github.com/hass-nation/keystone-agent && cd keystone-agent
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python tests/run_checks.py
.venv/bin/python scripts/fair_play.py   # no task id, answer, or stray host
```

The dev run uses the competition kit: `uv run python eval/run.py ../..`
from the kit checkout, then `uv run python -m kit artifacts ../..`. The
harness is unchanged after the run; `artifacts/manifest.json` records the hash
of every harness file.

## Fair play

No task-specific branch, no answer lookup, no precomputed deliverable. The
harness calls only the declared model, through the evaluator's gateway. Every
file in `artifacts/` is the unaltered output of the submitted commit.
