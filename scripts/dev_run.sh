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
KIT="$ROOT/.ref/ple"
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
