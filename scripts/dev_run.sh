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
PY="${PYTHON:-python3}"
PILOT="data-hall-mep-routing,fire-test-validation-memo,eor-review-corrections,data-center-site-model"
TUNE="data-hall-mep-routing,data-hall-mep-routing-offset,fire-test-validation-memo,les-mesh-resolution,cooling-water-flush-plan,eor-review-corrections,wind-diaphragm-shear,seismic-diaphragm-shear,landscape-sheet-revision,data-center-site-model,footing-settlement-verification,fill-compaction-acceptance,emergency-spillway-check,solar-supplemental-review,mv-conveyance-study,division-26-specifications,pre-application-capacity-response,backfeed-energization-reply"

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
"$PY" "$ROOT/scripts/analyze_run.py" "$KIT/runs/pilot" \
  --artifacts "$ROOT/artifacts" \
  --out "$ROOT/docs/figures/pilot_summary.md" \
  --csv "$ROOT/docs/figures/pilot_summary.csv"

if [ "${1:-}" = "--full" ]; then
  echo "== tuning set: 18 tasks"
  uv run python eval/run.py "$ROOT" --out runs/tune --tasks "$TUNE"
  "$PY" "$ROOT/scripts/analyze_run.py" "$KIT/runs/tune" \
    --artifacts "$ROOT/artifacts" \
    --out "$ROOT/docs/figures/tune_summary.md" \
    --csv "$ROOT/docs/figures/tune_summary.csv"
fi

echo "== next"
echo "Read the pilot table. Fix crashes before more spend."
echo "Then: the 11 held-out tasks in docs/DEV_SPLIT.md, once, after the freeze."
