#!/usr/bin/env bash
# Runs the first dev-set gate: preflight, kit check, a four-task pilot, analysis.
#
#   bash scripts/dev_run.sh --check     # preflight only, spends nothing
#   bash scripts/dev_run.sh             # the pilot
#   bash scripts/dev_run.sh --full      # pilot, then the 18 tuning tasks
#
# Run it from a POSIX shell on the Docker host. The kit does the work; this
# script only keeps the order and the output paths in one place.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KIT="${KIT:-$ROOT/.ref/ple}"

case "${1:-}" in
  "" | --check | --full) ;;
  *)
    echo "usage: bash scripts/dev_run.sh [--check|--full]" >&2
    exit 2
    ;;
esac

# Windows runs the kit inside WSL: it imports fcntl, which Windows lacks. The
# clone in .ref/ple belongs to the Windows Python, so WSL uses its own copy
# (`WSL_KIT`, here `~/ple`, set up once as docs/RUNBOOK.md says).
case "$(uname -s)" in
  MINGW* | MSYS* | CYGWIN*)
    DISTRO="${WSL_DISTRO:-Ubuntu}"
    # Git Bash rewrites `/mnt/...` arguments into Windows paths, so paths are
    # converted here and the rewrite is switched off for every wsl call.
    wsl_() { MSYS2_ARG_CONV_EXCL='*' wsl -d "$DISTRO" -- "$@"; }
    ROOT_WSL="$(wsl_ wslpath -a "$(cygpath -m "$ROOT")" | tr -d '\r')"
    WSL_HOME="$(wsl_ bash -lc 'printf %s "$HOME"' | tr -d '\r')"
    ENV_ARGS=()
    for name in HF_TOKEN HUGGING_FACE_HUB_TOKEN MODEL_PROXY_URL \
                MODEL_PROXY_KEY VERTEXAI_PROJECT MODEL_API_KEY \
                ANTHROPIC_API_KEY OPENAI_API_KEY GEMINI_API_KEY; do
      if [ -n "${!name:-}" ]; then
        ENV_ARGS+=("$name=${!name}")
      fi
    done
    # The Windows Hugging Face cache holds the token `hf auth login` saved, and
    # its path needs converting (`C:\\...` means nothing inside WSL).
    CACHE="$(cygpath -u "${HF_HOME:-$HOME/.cache/huggingface}")"
    if [ -f "$CACHE/token" ]; then
      CACHE_WSL="$(wsl_ wslpath -a "$(cygpath -m "$CACHE")" | tr -d '\r')"
      ENV_ARGS+=("HF_HOME=$CACHE_WSL")
    fi
    echo "Windows host: running the kit in WSL ($DISTRO, kit $WSL_HOME/ple)"
    # Values travel as positional arguments: a Windows shell cannot export
    # variables into a WSL process. scripts/wsl_inner.sh exports them.
    LAUNCHER="$(wsl_ wslpath -a "$(cygpath -m "$ROOT/scripts/wsl_inner.sh")" | tr -d '\r')"
    exec env MSYS2_ARG_CONV_EXCL='*' wsl -d "$DISTRO" -- bash "$LAUNCHER" \
      "${WSL_KIT:-$WSL_HOME/ple}" "$ROOT_WSL" "${1:-}" "${ENV_ARGS[@]}"
    ;;
esac
# The tuning ids are copied from docs/DEV_SPLIT.md, which stays the owner.
PILOT="data-hall-mep-routing,fire-test-validation-memo,eor-review-corrections,data-center-site-model"
TUNE="data-hall-mep-routing,data-hall-mep-routing-offset,fire-test-validation-memo,les-mesh-resolution,cooling-water-flush-plan,eor-review-corrections,wind-diaphragm-shear,seismic-diaphragm-shear,landscape-sheet-revision,data-center-site-model,footing-settlement-verification,fill-compaction-acceptance,emergency-spillway-check,solar-supplemental-review,mv-conveyance-study,division-26-specifications,pre-application-capacity-response,backfeed-energization-reply"

pick_python() {
  local candidate
  for candidate in "${PYTHON:-}" python3 python \
                   "$ROOT/.venv/bin/python" "$ROOT/.venv/Scripts/python.exe"; do
    [ -n "$candidate" ] || continue
    if "$candidate" -c "import sys" >/dev/null 2>&1; then
      printf '%s\n' "$candidate"
      return 0
    fi
  done
  return 1
}

PY="$(pick_python)" || {
  echo "error: no Python 3 interpreter found; set PYTHON=/path/to/python" >&2
  exit 2
}

analyze() {
  local name="$1"
  "$PY" "$ROOT/scripts/analyze_run.py" "$KIT/runs/$name" \
    --artifacts "$ROOT/artifacts" \
    --out "$ROOT/docs/figures/${name}_summary.md" \
    --csv "$ROOT/docs/figures/${name}_summary.csv"
}

"$PY" "$ROOT/scripts/preflight.py"
if [ "${1:-}" = "--check" ]; then
  exit 0
fi

cd "$KIT"
echo "== kit check: the build, the model, the protocol"
uv run python -m kit check "$ROOT"

echo "== pilot: four tasks, one of each graded shape"
uv run python eval/run.py "$ROOT" --out runs/pilot --tasks "$PILOT"

echo "== analysis"
analyze pilot

if [ "${1:-}" = "--full" ]; then
  echo "== tuning set: 18 tasks"
  uv run python eval/run.py "$ROOT" --out runs/tune --tasks "$TUNE"
  analyze tune
fi

echo "== next"
echo "Read the pilot table. Fix crashes before more spend."
echo "Then run the 11 held-out tasks once, after the freeze (docs/DEV_SPLIT.md)."
