"""Run the paper's predeclared first-outage and movable-operation sweeps."""

import argparse
from hashlib import sha256
from pathlib import Path

from coe.research.audit import audit_schedule
from coe.research.cases import Event, Snapshot, load_cases, state_at
from coe.research import repair_study

CORPUS = Path("data/corpus/phase5-v1")
FIXTURE = Path("tests/fixtures/research/repair_study_v1.json")
LAYOUTS = ("eval-ambiguity-restoration", "eval-small-restock", "eval-large-combined")
CEILINGS = (8, 16, 24, 32)
SEEDS = (17, 42, 73)


def targeted_cases(cases):
    """Vary outage duration on the last incumbent slot of each saved layout."""
    for layout in cases:
        snapshot = layout.snapshot
        last = max(snapshot.assignments, key=lambda row: (row.end, row.operation_id))
        horizon = last.end + 6
        bounded = Snapshot.model_validate(
            {**snapshot.model_dump(), "horizon": horizon})
        baseline = state_at(layout.model_copy(update={"snapshot": bounded, "events": ()}),
                            last.start)
        if not audit_schedule(baseline, bounded.assignments).valid:
            raise ValueError(f"invalid incumbent in {layout.case_id}")
        group = (
            ("one-minute", last.start + 1),
            ("slot-duration", last.end),
            ("four-minute-overrun", last.end + 4),
            ("through-horizon", horizon),
        )
        for tag, end in group:
            case_id = f"{layout.case_id}-{tag}"
            event = Event(
                event_id=f"{case_id}-outage",
                kind="machine_down",
                at=last.start,
                start=last.start,
                end=end,
                resource_id=last.machine_id,
            )
            yield layout.model_copy(update={
                "case_id": case_id, "snapshot": bounded, "events": (event,),
                "snapshot_sha256": sha256(bounded.model_dump_json().encode()).hexdigest(),
            })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--protocol", choices=("first-outage", "movable", "depth"), required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    layouts = tuple(case for case in load_cases(CORPUS, split="evaluation")
                    if case.case_id in LAYOUTS)
    if {case.case_id for case in layouts} != set(LAYOUTS):
        raise ValueError("the three predeclared evaluation layouts are required")
    identity = {"split": "evaluation",
                "cases_sha256": sha256((CORPUS / "cases.jsonl").read_bytes()).hexdigest(),
                "held_out_cases": [case.case_id for case in layouts]}
    ceilings = CEILINGS
    if args.protocol in ("movable", "depth"):
        cases = tuple(targeted_cases(layouts))
        if args.protocol == "depth":
            # One predeclared disruption per layout, with a shared tractable width cap.
            cases = tuple(case for case in cases if case.case_id.endswith("-slot-duration"))
            ceilings = (8,)
            repair_study.DEPTHS = (2, 3)
        identity.update(protocol=args.protocol, horizon_slack=6,
                        groups={case.case_id: case.underlying_case_id for case in cases})
    else:
        saved, identity["fixture"] = repair_study._load_fixture(FIXTURE)
        cases = (saved, *layouts)
    repair_study.run_repair_study(cases, ceilings=ceilings, seeds=SEEDS, output=args.out,
                                  corpus_identity=identity, corpus_path=CORPUS)


if __name__ == "__main__":
    main()
