# Working on Keystone

Keystone is a competition entry for Physical-Engineering's Last Exam. Read
`README.md`, `docs/DESIGN.md`, and `docs/RUNBOOK.md` before changing anything.

## Rules of the game

* The entry is one commit: `submission.yaml`, `serve.py`, `harness.py`, the
  modules they import, an Apache-2.0 or MIT `LICENSE`, and the unpacked
  `artifacts/` produced by `eval/run.py`.
* Never hard-code a task answer, fingerprint a task, or edit `artifacts/` by
  hand. Organizers audit top entries and can disqualify them.
* `model_api` must name one `google-cloud/<id>` model. The harness must not
  call any other host; the serve container reaches only its model endpoint.
* The task container is offline. Anything the model needs must be parsed by
  code in this repository or produced by the task's own files.
* Re-run the whole dev set after any harness change, then commit the harness and
  `artifacts/` together: `manifest.json` hashes every harness file.

## Checks before pushing

```bash
bash scripts/dev_run.sh --check               # host gates, spends nothing
.venv/bin/python tests/run_checks.py          # local protocol + parsing checks
bash scripts/dev_run.sh                       # kit check + four-task pilot
```

On Windows the dev-run script moves itself into WSL, because the kit imports
`fcntl`; `scripts/wsl_inner.sh` carries the paths and settings across. Run the
Python suites with `.venv/Scripts/python.exe` there.

A full dev run needs Docker, `HF_TOKEN` or `hf auth login`, and a model
endpoint (`MODEL_PROXY_URL`, `MODEL_PROXY_KEY`). `bash scripts/dev_run.sh
--full` adds the 18 tuning tasks before `artifacts/` is written.

## Coding conventions

* Python 3.12, standard library plus `requirements.txt` only.
* Every tool result is text the model can act on; failures are returned as
  `error: ...`, never raised past the tool loop.
* Keep prompts in `prompts.py` task-agnostic. No project names, no answers.
* Every new behaviour needs a check in `tests/run_checks.py` that runs without
  Docker or a paid model.
