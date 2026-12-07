# Manuscript benchmark archive

The recovery and quantum reruns use COE revision
`fb67c8869392d8ea112ed098330fd66ac8efadff` with its locked
dependencies. The original machine-binding study uses `60fe62d`
and is described in the [paper README](../README.md).

| File in `baseline/` | Measurement |
| --- | --- |
| `recovery_replay.json`, `latency_by_stage.csv` | Phase 5 evaluation split, four underlying cases, one repeat, both evidence modes, seed 17, scripted client and 60-second solve budget. The stable 112-row digest matches the Phase 5 archive. |
| `factory_replay_archived.json` | Earlier verified Phase 5 factory replay at `177c0af`, one report replayed across four policies on a 168-operation baseline. |
| `benchmark_report.json` | Twelve fidelity cases with authored completions, seed 42. Strategy non-degradation is unmeasured. |
| `clarification_study.json` | Phase 5 evaluation split, seed 42, five matched answer draws per policy. All 20 stable rows match the Phase 5 archive. |
| `quantum-17.json`, `quantum-42.json`, `quantum-73.json` | Phase 4 micro-fixture, 1,024 final shots per depth, depths 1–3 and a 24-logical-qubit ceiling. Seed 42 matches the Phase 5 archive. |
| `repair-42.json` | Saved Phase 5 outage, 128 final shots, depth one, and ceilings 1 and 32. The canonical results match the Phase 5 archive. |
| `repair-sweep.json` | Four saved first-outage states, four placement ceilings, three seeds, depth one. Three states produced zero-width domains. |
| `repair-movable.json` | Twelve targeted outages grouped by three previously saved layouts, with the same budget and seed matrix. |
| `repair-depth.json` | Depths two and three on the slot-duration outage from each layout, with a ceiling of eight and the same seeds and shot budget. |
| `translation-pilot.jsonl` | Twelve raw Gemini development replies with prompts, token counts and API service times. There is one original call per report and no solver call. |
| `translation-authored.jsonl` | Nine raw Gemini replies covering 12 report variants on the existing Phase 5 evaluation split. Identical public prompts share one completion. |
| `recovery-cached.json`, `latency-cached.csv` | Paired recovery on those saved replies, with structured and deterministic text controls. Service timing comes from the capture, and replay timing comes from the local graph. |
| `phase5-publication-manifest-archived.json` | Prior Phase 5 publication manifest with source identities and producer recipes for the archived inputs. |

## Reproduce the baseline

Run in a clean checkout at the revision above. Set `OUT` to an
existing absolute output directory outside that checkout. For the
first block, use a newly created research database on the dedicated
test service and put its URL in `DATABASE_URL`. The factory
preflight recipe lives in the archived publication manifest.

```sh
export SOLVER_NORMALIZE_OBJECTIVES=true OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
uv run --locked python -m coe.cli db migrate
uv run --locked python -m coe.cli benchmark e2e \
  --corpus data/corpus/phase5-v1 --split evaluation --repeats 1 --seed 17 \
  --client-mode scripted --evidence-check both --solve-budget 60 \
  --output "$OUT/recovery_replay.json"
uv run --locked python -m coe.cli benchmark fidelity \
  --corpus data/corpus/fidelity-seed42 --seed 42 --client-mode scripted
mv benchmark_report.json "$OUT/benchmark_report.json"
```

The second block works offline. Run quantum and recovery timing
experiments in separate time windows on the host.

```sh
uv run --locked python -m coe.cli benchmark clarification \
  --corpus data/corpus/clarification-v1 --split evaluation --seed 42 --out "$OUT"
for seed in 17 42 73; do
  QUANTUM_SEED="$seed" QUANTUM_MAX_P=3 QUANTUM_SHOTS=1024 \
    QUANTUM_VAR_CEILING=24 QUANTUM_OPTIMIZER_MAX_ITER=1000 \
    QUANTUM_TIME_LIMIT_SECONDS=300 \
    uv run --locked --python 3.14 --group quantum python -m coe.cli quantum benchmark \
    --fixture tests/fixtures/quantum/micro_instance.json --out "$OUT/quantum-$seed.json"
done
uv run --locked --python 3.14 --group quantum python -m coe.cli quantum repair-benchmark \
  --corpus tests/fixtures/research/repair_study_v1.json --seed 42 --out "$OUT/repair-42.json"
```

The [translation collector](../collect_translations.py) is a
development pilot tool. To reproduce the request protocol, run it
from the pinned checkout with the paper script's absolute path,
`--corpus data/corpus/fidelity-seed42/corpus.jsonl`, and
`--out "$OUT/translation-pilot.jsonl"`. Use `--env-file` to
point to the provider settings outside the pinned checkout if
needed. Reproducing these requests consumes provider quota.
For analysis, use the saved replies.

For the held-out cached replay, set `PAPER` to the absolute path
to the paper directory and use a migrated disposable research DB.
The optional capture step uses provider quota. The replay makes
zero API requests and requires a full saved capture of the split.

```sh
PYTHONPATH="$PWD" uv run --locked python "$PAPER/collect_translations.py" \
  --protocol authored --corpus data/corpus/phase5-v1 \
  --env-file "$PAPER/../../.env" --out "$OUT/translation-authored.jsonl"
LLM_MAX_RETRIES=0 PYTHONPATH="$PWD" uv run --locked \
  python "$PAPER/replay_captured_translations.py" --corpus data/corpus/phase5-v1 \
  --capture "$PAPER/artifacts/baseline/translation-authored.jsonl" \
  --out "$OUT/recovery-cached.json"
```

For the two offline sweeps, set `PAPER` to the absolute path to the
paper source directory and run from the pinned checkout.

```sh
for protocol in first-outage movable depth; do
  PYTHONPATH="$PWD" uv run --locked --python 3.14 --group quantum \
    python "$PAPER/run_repair_sweep.py" --protocol "$protocol" \
    --out "$OUT/repair-$protocol.json"
done
```

The [publication bundle](publication/manifest.json) contains the
baseline CSV tables and the saved-input regeneration command.
See the manifest for the producer settings for each input.

The [held-out translation capture](held-out/translation-held-out.jsonl)
contains all 144 successful provider replies from the
[balanced recovery corpus](../../../data/corpus/paper-recovery-v1/README.md).
The capture records request timing and the corpus digest. Its
paired scheduler replay and manuscript results are pending.
