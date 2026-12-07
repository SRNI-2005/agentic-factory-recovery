# Methods coverage

The [methods](../sections/expanded-methods.tex), [algorithm procedures](../sections/algorithm-summary.tex), and [transformation appendix](../sections/input-and-state-transformations.tex) document the main data and decision paths. This table links each transformation to the code that implements it.

| Transformation | Source |
| --- | --- |
| Parse datasets, derive machine and worker alternatives, and construct workbook profiles | [Benchmark importers](../../../coe/parsers) |
| Validate configuration sheets and apply changes to a forked instance | [Workbook import](../../../coe/parsers/workbook.py) |
| Sample topology, job attributes, worker eligibility, setups, maintenance, and material records | [Scenario builder and transformations](../../../coe/scenario) |
| Translate typed or narrative input and validate resource identifiers | [Translation](../../../coe/agents/nodes/translate.py), [record validation](../../../coe/agents/records.py) |
| Check corroboration in the evidence experiment | [Replay evidence policy](../../../coe/research/evidence.py), [policy adapter](../../../coe/research/replay_db.py) |
| Deduplicate telemetry, merge windows, and close open resource windows | [Ingestion](../../../coe/mqtt/ingest.py), [resource actions](../../../coe/services/actions.py) |
| Investigate state, validate strategy proposals, and apply accepted changes | [Investigation](../../../coe/agents/nodes/investigate.py), [catalog](../../../coe/agents/catalog.py), [applier](../../../coe/agents/applier.py) |
| Compile frozen history, pending work, material stock, and availability | [Payload construction](../../../coe/solver/payload_builder.py), [window algebra](../../../coe/solver/windows.py), [material checks](../../../coe/solver/materials_check.py) |
| Assemble the scheduling model, warm-start it, and route solver outcomes | [CP-SAT engine](../../../coe/solver/engine.py), [recovery graph](../../../coe/agents/graph.py) |
| Gate, persist, reconstruct, verify, and roll back schedule versions | [Invariants](../../../coe/solver/invariants.py), [schedule writer](../../../coe/solver/committer.py), [verifier](../../../coe/agents/safety.py) |
| Explain schedule changes and play stored schedules at simulated times | [Explanation](../../../coe/agents/nodes/explain.py), [projector](../../../coe/simulator/projector.py), [live](../../../coe/simulator/live.py) and [scripted](../../../coe/simulator/engine.py) playback |
| Form a shared prefix, search reply deadlines, and simulate continuations | [Clarification model](../../../coe/research/clarification.py), [reply study](../../../coe/research/clarification_study.py) |
| Select placements, build and calibrate QUBOs, sample, and audit repairs | [Offline repair](../../../coe/research/repair.py), [quantum methods](../../../coe/quantum), [matched study](../../../coe/research/repair_study.py), [independent audit](../../../coe/research/audit.py) |
| Pair and aggregate replay outcomes and measure latency | [Replay metrics](../../../coe/research/replay.py), [latency](../../../coe/research/replay_latency.py), [machine-binding analysis](../summarize_study.py) |
