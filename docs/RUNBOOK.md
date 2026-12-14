# Runbook: dev set, artifacts, submission

`artifacts/` is not in this repository yet. It must be produced by
`eval/run.py` on the 29 public dev tasks, with the harness unchanged afterwards.
Do not create or edit it by hand.

## Prerequisites

* Docker daemon, local (the kit bind-mounts local directories).
* `uv`, `git`, Node 22 (only needed by some sample entries; not by Keystone).
* The competition repository cloned next to this one (here: `.ref/ple`).
* Tasks: a Hugging Face read token in `HF_TOKEN` (`eval/run.py` downloads the
  dev set from the dataset named in `eval/dev_set.yaml`).
* A model endpoint for local runs: either the kit's Vertex AI proxy
  (`VERTEXAI_PROJECT`, `MODEL_PROXY_URL`, `MODEL_PROXY_KEY`) or a personal
  OpenAI/Anthropic/Gemini key, or a vLLM server.

### Windows

The kit imports `fcntl`, so it cannot run on Windows Python. Run it inside
WSL 2, where Docker Desktop serves the same engine. Set that side up once:

```bash
winget install --id Docker.DockerDesktop -e     # asks for admin; then start it
wsl --install -d Ubuntu                         # if the distro is absent
wsl -d Ubuntu -- bash -lc '
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
  git clone https://github.com/google-research/ple ~/ple
  cd ~/ple && uv sync
  uv tool install "harbor==0.20.0" --with websockets'
```

Turn on **Settings > Resources > WSL integration > Ubuntu** in Docker Desktop.
`bash scripts/dev_run.sh` then moves itself into WSL: it passes `HF_TOKEN`,
`MODEL_PROXY_URL` and `MODEL_PROXY_KEY` from the Windows shell, and points
`HF_HOME` at the Windows Hugging Face cache whenever that cache holds a token
(`hf auth login` writes one).
`WSL_DISTRO` (default `Ubuntu`) and `WSL_KIT` (default `~/ple`) change that.

## One command for the first gate

```bash
bash scripts/dev_run.sh --check   # preflight only, spends nothing
bash scripts/dev_run.sh           # kit check, four-task pilot, analysis
bash scripts/dev_run.sh --full    # pilot, then the 18 tuning tasks
```

On Windows this command continues inside WSL (see [Windows](#windows)).

`scripts/preflight.py` names every missing gate and the command that closes it.
It prints no secret values.

## First local check

```bash
git init && git add -A && git commit -m "keystone harness"   # kit needs a repo

cd .ref/ple
uv tool install harbor==0.20.0 --with websockets
export HF_TOKEN=<your-token>

# Vertex proxy (billed to your GCP project) or a personal key:
gcloud auth application-default login
export VERTEXAI_PROJECT=<project> MODEL_PROXY_KEY=$(openssl rand -hex 24)
kit/model_proxy/start.sh &
export MODEL_PROXY_URL=http://localhost:4000

uv run python -m kit check ../..                 # build, model, listen, smoke, artifacts
```

`kit check` writes logs to `~/.cache/pele/keystone-agent/` (`build.log`,
`serve.log`, `relay.log`, `egress.log`). Fix every failure before a dev run.

## Dev run and artifacts

```bash
cd .ref/ple
uv run python eval/run.py ../..                  # 29 tasks, writes ../../artifacts/
uv run python -m kit artifacts ../..             # validate the folder
uv run python eval/run.py --artifacts ../..      # optional: regrade committed files
cd ../.. && git add -A && git commit -m "dev artifacts"
```

Analyze a run into tables for the writeup:

```bash
.venv/bin/python scripts/analyze_run.py runs/<name>-<time> --artifacts artifacts \
  --out docs/figures/run_summary.md --csv docs/figures/run_summary.csv
.venv/bin/python scripts/plot_run.py runs/<name>-<time> --artifacts artifacts \
  --out-dir docs/figures          # Figure 2 and Figure 3
.venv/bin/python scripts/replay.py artifacts/<task>/trajectory.json   # one traced task
```

The 18/11 tuning and held-out split is in `docs/DEV_SPLIT.md`. Tune on the 18,
then read the 11 once, after the code is frozen.

If a single task fails or scores nothing, rerun only it:

```bash
uv run python eval/run.py ../.. --tasks <task-id>
```

An interrupted export leaves the previous `artifacts/` untouched. Every finished
run also keeps a copy under `.ref/ple/runs/`.

## Before submitting

1. `submission.yaml` names one `google-cloud/<id>` model. Keystone targets
   `google-cloud/claude-opus-5-5`; change it only with a dev run behind the
   comparison, and rerun the dev set if the code changes.
2. `uv run python -m kit check ../..` ends with `ready to submit`.
3. `uv run python -m kit artifacts ../..` accepts `artifacts/`.
4. No harness file changed after the dev run (`manifest.json` hashes them).
5. Push the commit and record `git rev-parse HEAD` (40 characters).

## Writeup (Stage 1, 100 points)

The draft is `docs/WRITEUP.md`; Figure 1 is `docs/figures/architecture.png`
(regenerate with `.venv/Scripts/python.exe docs/figures/architecture.py`). Fill
every ⟨…⟩ from the dev run before you submit.

Submit one Kaggle Writeup under 2,000 words with the repo URL and commit SHA at
the top. It must cover:

| Criterion | Points | Evidence to include |
|---|---|---|
| Insight & failure analysis | 25 | Real dev failures (callout misread, wrong clause, unit error, early stop) and controlled ablations with before/after scores (`docs/DESIGN.md` lists five) |
| Engineering reasoning | 25 | One dev task traced step by step against a licensed engineer's workflow: where the plan held, where it shortcut |
| Cross-model generalizability | 15 | Dev table for at least two models, including which changes help all models and which help one |
| Efficiency & scaling | 20 | Score vs compute (calls, tokens, wall time, attempts), plateau and remaining headroom |
| Clarity & visuals | 15 | Headline finding near the top; under 2,000 words; the 3 required figures |

Required figures:

1. Architecture diagram (survey → plan → build → verify → repair → seal, plus
   the protocol boundary).
2. Score-vs-cost plot from the dev runs.
3. Failure breakdown over the 29 dev tasks (by discipline and by cause).

Also state the judge model used for local dev scores if it was not a frontier
model.

## Follow-ups blocked on the dev run

These need a run or the competition rules, so they wait:

* The dev run and `artifacts/` themselves: Docker, the kit, `HF_TOKEN`, and a
  model endpoint must exist first. `bash scripts/dev_run.sh --check` names each
  missing gate.
* Judge noise: regrade one artifacts set three times with `--regrade`, then report the spread.
* A second model on 10 stratified tasks from `docs/DEV_SPLIT.md`, not on the full set.
* The rules on a second entry (`docs/rules.md`). Read them before spending any time on it.

Everything else is in place: `docs/CHECKLIST.md` maps each rule to its check,
`scripts/fair_play.py` lints the submission files, `scripts/plot_run.py` draws
Figures 2 and 3 from a run, and `scripts/replay.py` turns a trajectory into a
trace for the writeup.

## Fair play

No task-specific branches, no answer lookup, no precomputed deliverables.
`artifacts/` must be the unaltered output of the submitted commit. The harness
must call the declared model only.
