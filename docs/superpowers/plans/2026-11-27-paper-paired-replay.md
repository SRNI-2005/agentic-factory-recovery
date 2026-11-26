# COE paired recovery study plan

The paper studies whether resource corroboration and a recovery-clock
constraint improve committed schedules after a machine failure. Keep the
five-run pilot as a mechanism example. Use the existing test database and
keep all experimental variants scoped to the paper runner.

1. Pin the corpus and measures. Cross eight factory layouts with early and
   later failures and six evidence conditions. Vary eligible routes, machine
   load, and the availability of independent resource evidence. Use small
   generated shops and locally available Brandimarte instances. Keep the
   reference outcome separate from each policy's inputs.
2. Add focused tests and experimental adapters. The corroboration adapter
   accepts a single resource supported by a typed identifier, alias registry,
   or incident-matched telemetry. Conflicts and absent evidence defer. The
   clock adapter floors pending processing starts and checks stored rows.
3. Replay the current policy, each safeguard independently, both safeguards,
   a deterministic evidence resolver, and a structured reference policy on
   matched clones. Hold strategy proposals empty and set a common solver
   budget. Record forced translation inputs separately from any optional
   live-provider outputs.
4. Calculate outcomes from persisted schedules. Report misbinding, new work
   during the reference outage, pre-clock starts, unresolved incidents,
   frozen exposure, tardiness, schedule changes, and measured runtime.
   Bootstrap paired differences by shop and keep refusal/timeout counts.
5. Revise the manuscript around observed results. Generate the tables and
   figures from the replay data and validate the IEEE Access archive. List
   evidence limits and pending author details explicitly.
