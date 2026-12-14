# Requirements checklist

Every rule the competition puts on this entry, where the entry meets it, and
how it is checked. Status is `done`, `blocked` (needs the dev run or the
competition kit) or `pending` (the check exists but has not passed on the
published commit yet).

| Requirement | Where it is met | How it is checked | Status |
|---|---|---|---|
| One commit holds the whole entry: `submission.yaml`, `serve.py`, `harness.py`, the modules they import, and the licence | `submission.yaml`, `serve.py`, `harness.py` | `python3 tests/run_checks.py` imports the same modules and solves the mock task | done |
| `LICENSE` is Apache-2.0 or MIT, so organizers can audit and run the entry | `LICENSE` | `python3 tests/test_checklist.py` reads the first lines of `LICENSE` | done |
| `model_api` names one `google-cloud/<id>` model, and no other model | `submission.yaml` | `python3 scripts/fair_play.py` reads the field and rejects anything else | done |
| The harness calls no host except the evaluator's model gateway | `agent.py`, `scripts/fair_play.py` | `python3 scripts/fair_play.py` scans for URL literals; the only host is the vendored protocol's loopback relay | done |
| The task container is offline; every document is parsed in the serve container | `tools.py`, `docs_extract.py` | `python3 tests/run_checks.py` parses a PDF, a workbook, a deck, and a DXF in the harness process | done |
| No hard-coded answer, no task fingerprint, no hand-edited `artifacts/` | `scripts/fair_play.py` | `python3 scripts/fair_play.py` searches for the 29 dev task ids and for artifact writes | done |
| `artifacts/` comes from the kit's run script, and `manifest.json` hashes every harness file | `docs/RUNBOOK.md` | `python3 -m kit artifacts` from the kit checkout, then a hash compare | blocked |
| The install and serve commands in `submission.yaml` work on Linux, with `PLE_EFFORT` set | `.github/workflows/checks.yml` | the `install` job runs those commands and starts `serve.py` on a port; it passed on commit `7123579` | done |
| Local suites pass without Docker or a paid model, and again inside the entry's install | `tests/run_checks.py` | `python3 tests/run_checks.py` on the host, then in the install job | blocked |
| The writeup is under 2,000 words, with the 3 required figures and the commit SHA | `docs/WRITEUP.md` | a word count and a figure check against `docs/RUNBOOK.md` before the Kaggle submission | blocked |
| The 18 tuning and 11 held-out tasks are split, and the report order is fixed | `docs/DEV_SPLIT.md` | `python3 tests/test_checklist.py` counts the rows of both task tables | done |

## What is left

* Run the dev set: `bash scripts/dev_run.sh`, then `--full` for the 18 tuning tasks.
* Produce `artifacts/` with the kit, and confirm `manifest.json` matches the harness.
* Report the 11 held-out tasks once, in `docs/WRITEUP.md`, after the code freeze.
