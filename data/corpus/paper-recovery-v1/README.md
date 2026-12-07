# Paper recovery corpus v1

The held-out split contains 144 synthetic operator prompts from 12 shop layouts. Each layout contributes the same machine outage, worker absence, and physical material loss under four public evidence conditions. The development split has 24 analogous cases from two other layouts. Every layout and its cases stay in one split. The layout seeds and routing structures also differ from the original Phase 5 layouts.

| Evidence condition | Operator report | Typed attachment | Adjudication |
|---|---|---|---|
| Explicit | Gives the resource, effective time, and applicable duration or quantity | No additional field values | Actionable |
| Corroborated | Gives the resource and time | Supplies the outage duration, absence duration, or loss quantity | Actionable with the attachment |
| Ambiguous | Leaves the machine or worker unidentified, or leaves the material quantity unknown | Leaves the same critical field unresolved | Clarification required |
| Conflicting | Gives a complete interpretation | Disagrees on machine identity, worker identity, or loss quantity | Clarification required |

The case ID ends in the resource family and evidence condition. A frozen fixture ledger records the private event facts before generating any report or attachment. Each condition for a given layout and family shares those facts and the incumbent snapshot. The report and attachment each agree with the private truth in six of the 12 held-out conflicts per family. The collector sends the narrative, reference clock, and valid IDs to the translator. The replay evidence check can also use the typed attachment. The policy view omits event truth and per-variant adjudication labels.

The fixtures represent small synthetic shops with multi-operation jobs, routing alternatives, worker qualifications, and material bills. Each case starts from a complete incumbent schedule. Machine and worker availability returns at the independently specified end of each half-open outage interval. Four held-out material cases leave insufficient stock for the full incumbent demand, and the other eight retain enough stock. These fixtures exercise the modeled recovery protocol under authored conditions.

The existing replay loader expects `phase5-v1` as the manifest schema identifier. The versioned directory identifies this dataset. `manifest.json` pins the case bytes, and the cases pin their snapshot bytes.

```bash
uv run python -m docs.paper.generate_recovery_corpus --out /path/to/output
uv run pytest -q tests/research/test_paper_recovery_corpus.py
```
