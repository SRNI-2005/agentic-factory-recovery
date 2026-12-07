# Recovery clock and suspension implementation plan

Keep schedulable work in machine-failure recoveries and enforce the decision time on all newly scheduled operations.

- [x] Add a focused graph regression in `tests/agents/test_graph.py`. Recover a two-job baseline after an M1 failure at minute 2. Reject a scripted LLM suspension proposal, schedule both jobs on M2 at or after minute 2, and verify the persisted recovery.
- [x] Add clock tests in `tests/solver/test_engine_constraints.py` and `tests/solver/test_invariants.py`. Preserve frozen history, prevent early starts, and allow historical payloads without a clock.
- [x] Reserve `SUSPEND_JOB` for deterministic material-shortfall decisions in `coe/agents/nodes/strategy.py`. Keep rejected model proposals in the run audit.
- [x] Persist `reference_clock` in `coe/solver/payload_builder.py`. Apply it as a lower bound on new processing starts in `coe/solver/engine.py` and verify it in `coe/solver/invariants.py`. Preserve the original release values in the payload used by the strategy applier.
- [x] Pass the operator's selected decision time from `coe/dashboard/pages/cockpit.py`. Update the cockpit tests to verify that the submitted clock reaches the graph.
- [x] Run focused solver, strategy, cockpit, and database regression tests. Replay the live Gemini M3 outage on a fresh clone and inspect the saved proposals, processing starts, and machine assignments.
