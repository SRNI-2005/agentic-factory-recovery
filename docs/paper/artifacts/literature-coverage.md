# Literature coverage

This cross-check maps the [August inventory](../../superpowers/reviews/literature-review-2026-08-22.md#1-paper-inventory) and the [September review](../../superpowers/reviews/literature-review-2026-09-11.md#h-corrected-reference-ledger-verified-2026-09-11) to the [manuscript bibliography](../references.bib). The September ledger supersedes the overlapping August entries. Rows 4a and 4b distinguish the two papers listed together under number 4.

The manuscript cites prior work where it supports a method, provides a direct comparison, or bounds how the results can be interpreted. The offline quantum comparison uses saved repairs. The reviews also discuss an always-on quantum experiment, which falls outside the protocol reported in the manuscript.

| Review entry | Work | Manuscript coverage or reason for omission |
| --- | --- | --- |
| 1 | Brandimarte, flexible job-shop scheduling | Routing model and benchmark instances. `brandimarte1993routing` |
| 2 | Venturelli et al., quantum job-shop scheduling | Time-indexed encoding. `venturelli2015jobshop` |
| 3 | Carugno et al., D-Wave job-shop evaluation | Horizon choice and encoding size. `carugno2022annealing` |
| 4a | Kurowski et al., QAOA job-shop scheduling | Gate-model scheduling comparison. `kurowski2023qaoa` |
| 4b | Kurowski et al., 2020 hybrid annealing | The cases and samplers studied here are better matched by the later QAOA paper and the flexible-shop annealing comparisons. |
| 5 | Preskill, noisy intermediate-scale quantum computing | General hardware framing. The manuscript uses a QAOA-specific review and reports simulator results. |
| 6 | Li and Gao, genetic algorithm and tabu search | Classical flexible job-shop benchmark context. `ligao2016hybrid` |
| 7 | Aggoune and Deleplanque, conference contribution on job-shop QUBO | The time-indexed formulation and its measured limitations are covered by the Venturelli and Carugno papers. |
| 8 | Schmid et al., efficient job-shop encoding | Alternative to time-indexed placements. `schmid2025encoding` |
| 9 | Fu et al., flexible job shops on a coherent Ising machine | Flexible resource assignment in an alternative quantum formulation. `fu2025quantum` |
| 10 | Schworm et al., annealing-based flexible scheduling | Problem-size comparisons between annealing and hybrid methods. `schworm2026annealing` |
| 11 | López-Ruiz et al., non-variational job-shop scheduling | Just-in-time objective and hardware comparison. `lopezruiz2025jit` |
| 12 | Doucet et al., two-penalty QUBO encoding | Feasibility separation and penalty calibration. `doucet2026qubo` |
| 13 | Giergiel et al., room scheduling | A different scheduling domain. The paper's comparisons use job-shop encodings and machine outages. |
| 14 | Howard et al., quantum-classical wireless routing | A domain analogy for splitting subproblems. Direct job-shop studies ground the comparison. |
| 15 | Schworm et al., quantum annealing for rescheduling | Closest comparison for machine-outage repair. `schworm2024rescheduling` |
| 16 | Blekos et al., QAOA review | QAOA background and variants. `blekos2024qaoa` uses the journal review identified in September. |
| 17 | Liu et al., hierarchical QAOA | A different circuit and decomposition method. The comparison fixes the circuit family and varies the placement domain. |
| 18 | Wang et al., MASC | LLM-based scheduling agent. `wang2025masc` |
| 19 | Chang and Geng, ALAS | State tracking and local disruption repair. `chang2025alas` |
| 20 | Chang and Geng, SagaLLM | Validation and compensation for stateful planning. `chang2025sagallm` |
| 21 | Cao et al., DynaSchedBench | Dynamic scheduling evaluation and case design. `cao2026dynaschedbench` |
| 22 | Xiang et al., scheduling survey | Field-level framing for LLM modeling and optimization. `xiang2026survey` |
| 23 | Huang et al., LLM-based dispatching | Evolving rules for flexible manufacturing. `huang2025dispatch` |
| 24 | Li et al., RALMAO | Retrieval-augmented scheduling agents. `li2025ralmao` follows the IEEE conference record. |
| 25 | Wang et al., multi-agent evolutionary scheduling | LLM-guided search over scheduling decisions. `wang2025evolution` |
| 26 | Wang et al., general autonomous-agent survey | Scheduling-specific work covers the interfaces and evaluation assumptions used in the paper. |
| 27 | Du et al., general LLM-agent optimization survey | General agent optimization is outside the experiments, which hold the solver and policy inputs under explicit control. |
| 28 | Ye et al., ReEvo | General hyper-heuristic generation. The scheduling-specific Huang, DSevolve, and Wang studies support the comparison. |
| 29 | Lv et al., graph-attention repair | Learned operation and machine selection after breakdowns. `lv2025graphrepair` |
| 30 | Lv et al., multi-agent reinforcement learning | Multi-agent repair for machine breakdowns. `lv2025marl` |
| 31 | Pang et al., multi-relational graph reinforcement learning | Graph representations of the shop state during breakdowns. `pang2026graph` |
| 32 | Wu et al., double deep Q-network | Learned dispatch-rule selection for tardiness. `wu2025dispatch` |
| 33 | Zhang et al., heterogeneous graph transformer | A further learned repair architecture. The manuscript already cites graph attention, multi-relational policies, and dispatch-rule selection. |
| 34 | Lassoued et al., masked policy and Petri nets | Permissible actions at each scheduling step. `lassoued2026masking` |
| 35 | Hoss et al., JobShopLab | Scheduling environment and disruption evaluation. `hoss2025jobshoplab` |
| 36 | Didden et al., negotiation-based repair | Partial rescheduling during machine downtime. `didden2024negotiation` |
| 37a | Villar et al., industrial AIoT | Industrial acquisition and decision architecture. `villar2024aiot` |
| 37b | Amiri et al., MQTT broker placement | Broker response time and deployment scope. `amiri2024mqtt` follows the paper's author list. |
| 38 | Ahmed et al., event-driven steel manufacturing | Industrial control using event-driven services and a digital twin. `ahmed2025steel` |
| 39 | Guidance | A software example of constrained generation. The paper establishes the technique through the guided-decoding and LMQL papers. |
| 40 | Willard and Louf, guided generation | Output grammar and the distinction between format and incident evidence. `willard2023guided` |
| 41 | Beurer-Kellner et al., LMQL | Declarative constraints for model output. `beurerkellner2023lmql` |
| Architecture note | Cabane and Farias, event-driven performance | Architecture-level latency as a separate measurement from the local recovery experiment. `cabane2024events` |
| Supplement | Zhao et al., manufacturing LLM agents | Machine selection and negotiation on the shop floor. `zhao2024shopfloor` |
| Supplement | Zhang et al., DScheLLM | Language descriptions of disruptions and scheduling inputs. `zhang2026dschellm` |
| Supplement | Cao and Yuan, ReflecSched | LLM analysis of heuristic simulations for dynamic scheduling. `cao2025reflecsched` |
| Supplement | Li et al., A4PS | Language interfaces for advanced planning and scheduling. `li2026a4ps` |
| Supplement | Zhou et al., DSevolve | Offline generation and online selection of dispatch heuristics. `zhou2026dsevolve` |
| Supplement | Zhang et al., LLM-QUBO | Language-generated encodings as a comparison with the fixed offline encoder. `zhang2025llmqubo` |
| Supplement | QPipe | Quantum application synthesis for software test optimization. LLM-QUBO provides the closer comparison for language-to-optimization encoding. |

The reviews also list OR-Tools recipes and forum posts, IBM CP Optimizer
documentation, the SchedulingLab benchmark mirror, HiveMQ integration
references, and a quantum-agent software example. These are implementation
resources. The manuscript instead cites the solver paper and the primary
benchmark sources for the methods and datasets it reports.
