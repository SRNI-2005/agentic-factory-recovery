# End-to-end COE manuscript and evaluation design

## Scope and research questions

Expand the original IEEE Access draft into one paper with two independently evaluated tracks. RQ-R asks how corroboration, a decision clock, and solver-derived clarification deadlines affect useful recovery and independently audited schedule consistency. RQ-Q asks how a fixed placement budget and QAOA sampling affect the feasibility, quality, and cost of offline repair. Neither track depends on the other completing an experiment. The paper uses one notation and documents the complete path from source data to persisted recovery and offline experiments.

The original v3 study stays attributed to `60fe62d`. The archived Phase 5 measurements identify their own revision. Fresh runs use a clean pinned revision and record solver, model, corpus, and environment provenance. Uncommitted production edits are excluded from benchmark inputs.

## Coverage

- Describe imported Brandimarte, worker-flexibility and GASS data, deterministic scenario assembly, typed telemetry and reports, versioned schedules, resource restoration and simulator pacing. Keep infrastructure details proportional to their role in the experiment.
- Document implemented CP-SAT assignment, intervals, precedence, setup circuits, time windows, inventory reservoir, frozen history, decision-clock handling, objective, horizon, warm start and terminal states. Expose translation validation, bounded strategy actions, invariant gate, persistence verification and rollback.
- Formalize audit denominators, independent state and cutoff, evidence and abstention, nonanticipative common-prefix assignments and verified deadline bounds. List exact feasibility and uncertainty states.
- Derive Phase 4 placement pruning, one-start and pair penalties, terminal-placement tardiness, penalty separation, QUBO-to-Ising transformation, QAOA and sample selection. Describe Phase 5 direct and dependency-aware neighborhoods, shared domains, frozen outside assignments, independent auditing, and full and restricted CP-SAT controls. QAOA remains offline.
- Build a citation matrix from both dated repository reviews and the current bibliography. Verify primary sources used for technical claims, replace proposed shadow deployment with the implemented offline study, and avoid unsupported priority and hardware-advantage claims.

## Independent experiment protocols

| Experiment | Comparison and initial matrix |
|---|---|
| Recovery replay | Reproduce the pinned Phase 5 held-out and factory recipes. Expand with machine, worker and material cases including restoration, explicit and ambiguous reports, and independent labels. Keep shop-level development and evaluation groups disjoint. Compare structured, deterministic text, LLM translation and full graph, with matched evidence on/off where supported. Publish eligible attempts, committed and audited denominators, all outcomes, paired effects by case, and separate latency accounting. |
| Live translation | Use Gemini 3.5 Flash-Lite. Start with a separate 12-report pilot to verify schema, actual token usage and failure logging. Final target is 144 held-out unique report/context pairs, balanced across three disruption families and four evidence categories where supported. Pace at 10 requests/minute, with a 250-request session cap including retries. Preserve raw responses, model ID, request settings, token counts, service time, backoff and failures. Reuse each response across recovery policies and label that replay as cached. Count only original calls for live provider latency. Use synthetic reports. |
| Clarification | Match immediate hold, top interpretation, robust schedule and shared prefix/continuation on distinct held-out machine-outage cases. Include early and late reply, no common productive prefix, newly observed outage and omitted interpretation. Report invalid starts, productive minutes, tardiness, delay and proof status. |
| Phase 4 quantum | Reproduce the pinned micro-fixture, exact CP-SAT optimum, QAOA depths 1–3 and 1,024 shots. Run identical-fixture seeds separately, including seed 42 for comparability. Keep independent weighted tardiness and relative makespan distinct. |
| Offline repair | Reproduce the original 128-shot seed-42 check, then target at least 12 saved outages from at least three layout groups. Include direct-only, dependency-beneficial, infeasible and over-budget situations using predeclared input criteria. Sweep logical ceilings 8, 16, 24 and 32, with seeds 17, 42 and 73. Run exact controls once per domain, then matched 128-shot classical and Aer sampling; run depth one for the full matrix and depths two and three on a predeclared tractable subset. Preserve the 24-qubit Aer support ceiling. |

Use nonoverlapping timing windows on the same host. Run database cases only on disposable research state on port 5433. Phase 4 and offline repair use the locked quantum environment and may run independently of database and provider availability. Keep optimizer effort and wall caps explicit. Use a development pilot to size computations, then freeze the held-out manifest before measuring its outcomes. Report partial runs and unavailable measurements explicitly.

## Deliverables

The manuscript has complete recovery and quantum methods/results, source mapping for equations, algorithms in appendices, and generated tables tied to archived measurements. Include run settings, denominators, seeds, exact proof and timeout states, input hashes, configuration and dependency versions. A small saved-input reproduction must verify table bytes and a clean PDF build when the IEEE Access template is present. The PDF must identify itself as a draft until author and affiliation metadata are confirmed.
