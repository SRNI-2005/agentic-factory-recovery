# End-to-end COE paper expansion implementation plan

> **For agentic workers:** Use the approved research design in `docs/superpowers/specs/2026-12-05-paper-expansion-design.md`. Track results and unresolved execution dependencies against the steps below.

**Goal:** Produce an end-to-end IEEE Access manuscript with independently reproducible recovery and quantum studies.

**Architecture:** Keep the original paper inputs, the previously verified Phase 5 inputs and the new measurements separately attributed. Use the existing recovery, clarification, quantum and publication runners. Paper calculations consume their saved outputs; the manuscript never invokes a live service to build a table.

**Tech stack:** LaTeX, BibTeX, Python/uv, TimescaleDB, OR-Tools CP-SAT, pinned Qiskit Aer, Gemini Developer API.

### Task 1 — Draft verified methods and bring in existing results

- [x] Draft the end-to-end methods, source-traced equations and algorithm appendix.
- [x] Reconcile the two literature ledgers with the original bibliography and add primary references for the methods and data introduced here.
- [x] Extract first-pass results from the verified Phase 5 inputs. Attribute each result, case count, missing measurement and denominator to its protocol.
- [x] Resolve LaTeX inputs and citations. Regenerate the original summary and its three tables byte for byte.

### Task 2 — Paper recovery evidence

- [ ] Reproduce the manifest’s scripted commands using a clean pinned checkout and dedicated database. Keep new outputs outside the source corpus. Check the factory expected-state guard and compare stable hashes against the prior rehearsal.
- [ ] Add versioned cases alongside the current corpus under `data/corpus/`; preserve the original corpus hashes. Index cases by underlying layout, event family and evidence strata. Use development cases to verify the new fixtures and seal distinct evaluation groups before executing the measured sweep.
- [ ] Run `coe.cli benchmark e2e` on the sealed split with explicit repeat, seed, evidence mode, solver budget and output path. Retain all unsuccessful attempts, and inspect the structured-control audit separately from the narrative outcomes.
- [ ] Use the locked translation prompt and a translation-only collector for one 12-report pilot, followed by the sealed 144-report evaluation at 10 RPM. Record and replay each accepted captured response under the same paired policy inputs. Do not compare cached end-to-end timing with real provider latency. Keep the collector and response schema scoped to the paper until the pilot verifies the adapter.
- [x] Run `coe.cli benchmark clarification` on the existing held-out clarification corpus. All 20 stable rows matched the verified archive.

### Task 3 — Paper quantum evidence

- [x] Reproduce Phase 4 at depths 1–3 using seeds 17, 42, and 73. The seed-42 canonical digest matched the verified archive.
- [x] Reproduce the previous matched repair benchmark. Run the first-outage sweep and the targeted 12-outage depth-one sweep at ceilings 8, 16, 24, and 32 with three seeds and the existing Aer guard.
- [x] Save exact/classical/Aer statuses, domains, shot counts, relative and absolute gaps, and timing rows. Record infeasibility, oversize and empty domains.
- [x] Evaluate depths two and three under ceiling eight on one slot-duration outage per layout. Document the limits of the targeted last-operation layout family.

### Task 4 — Results and paper build

- [ ] Publish compatible saved inputs with `benchmark publish`. Generate manuscript tables with explicit attempt and feasibility denominators and separate service versus solver timings. Add vector figures from the versioned data. Report limitations against the actual corpus, latency conditions, and simulator hardware.
- [x] Build and check the draft PDF using the IEEE Access template. Archive reproducibility commands and hashes for the completed studies.

## Current draft checkpoint

The repository contains a rebuilt draft, raw inputs, and a generated
baseline publication bundle. The scripted authored replay reproduced
the original 112-row digest. The factory timing comparison uses the
previously verified archive. The live collector completed a 12-prompt
development pilot and nine unique prompts covering 12 existing held-out
variants, followed by a cached three-policy replay. The remaining
recovery dataset expansion requires distinct, independently labeled
scenarios across resource and evidence conditions before the 144-prompt
run. The source and PDF use placeholder authorship metadata.
