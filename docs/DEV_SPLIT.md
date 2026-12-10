# Dev split: 18 tuning tasks, 11 held-out tasks

The public dev set has 29 tasks. Tune on 18. Report the other 11 once, after the
code is frozen. The held-out half is the only honest number in the writeup.

## Why the split is stratified

A random split can leave one discipline or one grading mode with no held-out
task, and then the writeup cannot say whether a change helped all task types.
This split keeps every discipline and every grading mode in both halves, in
rough proportion to the full set.

| Group | Full set | Tuning | Held out |
|---|---:|---:|---:|
| Mechanical engineering | 7 | 5 | 2 |
| Structural engineering | 4 | 3 | 1 |
| Civil engineering | 9 | 5 | 4 |
| Electrical engineering | 9 | 5 | 4 |
| Grading `checks` | 12 | 8 | 4 |
| Grading `rubric` | 14 | 9 | 5 |
| Grading `checks-judge` | 3 | 1 | 2 |

The held-out half has two judge tasks, so the judge path is exercised in the
reported number. The tuning half has one, which is enough to debug it.

## Tuning set (18)

| Task | Domain | Grading |
|---|---|---|
| `data-hall-mep-routing` | Mechanical engineering | checks |
| `data-hall-mep-routing-offset` | Mechanical engineering | checks |
| `fire-test-validation-memo` | Mechanical engineering | rubric |
| `les-mesh-resolution` | Mechanical engineering | rubric |
| `cooling-water-flush-plan` | Mechanical engineering | checks |
| `eor-review-corrections` | Structural engineering | checks-judge |
| `wind-diaphragm-shear` | Structural engineering | checks |
| `seismic-diaphragm-shear` | Structural engineering | checks |
| `landscape-sheet-revision` | Civil engineering | rubric |
| `data-center-site-model` | Civil engineering | checks |
| `footing-settlement-verification` | Civil engineering | rubric |
| `fill-compaction-acceptance` | Civil engineering | rubric |
| `emergency-spillway-check` | Civil engineering | rubric |
| `solar-supplemental-review` | Electrical engineering | rubric |
| `mv-conveyance-study` | Electrical engineering | checks |
| `division-26-specifications` | Electrical engineering | checks |
| `pre-application-capacity-response` | Electrical engineering | rubric |
| `backfeed-energization-reply` | Electrical engineering | rubric |

## Held-out set (11)

| Task | Domain | Grading |
|---|---|---|
| `fire-solve-convergence` | Mechanical engineering | rubric |
| `heat-rejection-life-cycle-cost` | Mechanical engineering | checks |
| `roof-deck-design` | Structural engineering | checks |
| `engineers-estimate-check` | Civil engineering | rubric |
| `frame-extension-method` | Civil engineering | checks |
| `foundation-strategy` | Civil engineering | checks-judge |
| `shoring-design-verification` | Civil engineering | rubric |
| `solar-witness-test-package` | Electrical engineering | rubric |
| `permission-to-operate-memo` | Electrical engineering | rubric |
| `data-hall-device-takeoff` | Electrical engineering | checks |
| `lv-cable-sizing` | Electrical engineering | checks-judge |

## Commands

From the kit checkout (`<repo>/.ref/ple`), so the harness root is `../..`:

```bash
# Tuning set, as often as needed.
uv run python eval/run.py ../.. --out runs/tune \
  --tasks data-hall-mep-routing,data-hall-mep-routing-offset,fire-test-validation-memo,les-mesh-resolution,cooling-water-flush-plan,eor-review-corrections,wind-diaphragm-shear,seismic-diaphragm-shear,landscape-sheet-revision,data-center-site-model,footing-settlement-verification,fill-compaction-acceptance,emergency-spillway-check,solar-supplemental-review,mv-conveyance-study,division-26-specifications,pre-application-capacity-response,backfeed-energization-reply

# Held-out set, once, after the code freeze.
uv run python eval/run.py ../.. --out runs/holdout \
  --tasks fire-solve-convergence,heat-rejection-life-cycle-cost,roof-deck-design,engineers-estimate-check,frame-extension-method,foundation-strategy,shoring-design-verification,solar-witness-test-package,permission-to-operate-memo,data-hall-device-takeoff,lv-cable-sizing
```

`eval/run.py` also writes `results.json` with every task's score and usage.
Summarize a run with:

```bash
python scripts/analyze_run.py runs/holdout --artifacts artifacts
```

## The rule

Tune only on the 18. Do not read the held-out scores until the last commit is
made. Report the held-out mean once, in the writeup, next to the tuning mean.
If a change is made after the held-out run, the held-out number is stale and
must be measured again on a fresh split.
