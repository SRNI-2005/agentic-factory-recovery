"""Freeze synthetic recovery layouts and labeled reports for the paper."""

import argparse
import json
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from random import Random

from coe.research.cases import (Alternative, Assignment, Event, Observation, Operation,
                               PublicCase, ReplayCase, Requirement, Snapshot, Variant, load_cases)


CORPUS = Path("data/corpus/paper-recovery-v1")
CONDITIONS = ("explicit", "corroborated", "ambiguous", "conflicting")


@dataclass(frozen=True)
class Shop:
    seed: int
    machines: int
    workers: int
    jobs: int
    machine_index: int
    worker_index: int
    sku_index: int
    minute: int
    machine_duration: int
    worker_duration: int
    stock_loss: int
    stock_slack: int


# Register the event facts independently of the report and attachment templates.
# Indexes are zero-based. Slack is time-zero stock above total incumbent demand.
DEVELOPMENT = (
    Shop(86103, 3, 3, 4, 0, 1, 0, 15, 15, 19, 3, 2),
    Shop(86287, 5, 4, 5, 3, 3, 1, 29, 21, 11, 4, 6),
)
EVALUATION = (
    Shop(91307, 4, 3, 4, 1, 2, 0, 17, 17, 12, 2, 4),
    Shop(91423, 5, 4, 6, 3, 0, 2, 18, 11, 24, 5, 5),
    Shop(91511, 3, 4, 5, 2, 1, 1, 19, 24, 18, 3, 2),
    Shop(91673, 6, 4, 7, 0, 3, 0, 20, 30, 14, 6, 9),
    Shop(91733, 4, 5, 6, 3, 4, 2, 21, 13, 20, 4, 4),
    Shop(91813, 5, 3, 5, 2, 1, 1, 22, 27, 10, 2, 1),
    Shop(91921, 6, 5, 7, 5, 2, 2, 23, 18, 25, 5, 8),
    Shop(92003, 4, 4, 5, 1, 0, 1, 24, 22, 17, 3, 3),
    Shop(92107, 5, 4, 6, 4, 3, 0, 25, 15, 29, 6, 5),
    Shop(92203, 3, 3, 4, 0, 2, 0, 26, 31, 15, 2, 3),
    Shop(92311, 6, 3, 6, 3, 1, 1, 27, 14, 22, 4, 6),
    Shop(92413, 5, 5, 7, 2, 4, 2, 28, 26, 13, 5, 4),
)


def build_snapshot(shop):
    rng = Random(shop.seed)
    machines = tuple(f"M{i + 1}" for i in range(shop.machines))
    workers = tuple(f"W{i + 1}" for i in range(shop.workers))
    skus = ("MAT-101", "MAT-207", "MAT-314")
    affected_machine = machines[shop.machine_index]
    affected_worker = workers[shop.worker_index]
    affected_sku = skus[shop.sku_index]
    machine_free = dict.fromkeys(machines, 0)
    worker_free = dict.fromkeys(workers, 0)
    demand = Counter(dict.fromkeys(skus, 0))
    operations = []
    assignments = []
    for job_number in range(shop.jobs):
        job = f"j{job_number + 1:02}"
        release = shop.minute + 2 if job_number == 0 else rng.randint(0, shop.minute - 5)
        due = release + rng.randint(18, 36)
        weight = rng.randint(1, 4)
        family = rng.choice(("cut", "finish", "inspect"))
        predecessor_end = release
        for sequence in range(rng.randint(2, 3)):
            operation = f"{job}-op{sequence + 1}"
            is_anchor = job_number == sequence == 0
            machine = affected_machine if is_anchor else rng.choice(machines)
            worker = affected_worker if is_anchor else rng.choice(workers)
            duration = rng.randint(4, 9)
            alternates = []
            eligible_machines = [machine]
            if is_anchor or rng.random() < 0.75:
                eligible_machines.extend(rng.sample([m for m in machines if m != machine],
                                                   rng.randint(1, min(2, len(machines) - 1))))
            for option in eligible_machines:
                other_worker = rng.choice([w for w in workers if w != worker])
                if option == machine:
                    times = {worker: duration}
                else:
                    times = {other_worker: duration + rng.randint(2, 6)}
                if rng.random() < 0.45:
                    unused = [w for w in workers if w not in times]
                    times[rng.choice(unused)] = duration + rng.randint(2, 6)
                alternates.append(Alternative(machine_id=option, processing_time=min(times.values()),
                                               workers=times))
            sku = affected_sku if is_anchor else rng.choice(skus)
            quantity = rng.randint(2, 5)
            demand[sku] += quantity
            operations.append(Operation(operation_id=operation, job_id=job, sequence=sequence,
                                        family=family, release=release, due=due, weight=weight,
                                        alternatives=tuple(alternates),
                                        requirements=(Requirement(sku=sku, quantity=quantity),)))
            start = max(predecessor_end, machine_free[machine], worker_free[worker])
            end = start + duration
            assignments.append(Assignment(operation_id=operation, job_id=job, machine_id=machine,
                                          worker_id=worker, start=start, end=end, processing_time=duration,
                                          setup_start=start, setup_end=start, setup_time=0))
            machine_free[machine] = worker_free[worker] = predecessor_end = end
    stock = {sku: units + 3 for sku, units in demand.items()}
    stock[affected_sku] = demand[affected_sku] + shop.stock_slack
    return Snapshot(horizon=max(machine_free.values()) + 48, machines=machines, workers=workers,
                    operations=tuple(operations), assignments=tuple(assignments), initial_stock=stock)


def event_facts(shop, snapshot):
    return {
        "machine": dict(kind="machine_down", resource_id=snapshot.machines[shop.machine_index],
                        start=shop.minute, end=shop.minute + shop.machine_duration),
        "worker": dict(kind="worker_absent", resource_id=snapshot.workers[shop.worker_index],
                       start=shop.minute, end=shop.minute + shop.worker_duration),
        "material": dict(kind="material_shortage", sku=tuple(snapshot.initial_stock)[shop.sku_index],
                         quantity=shop.stock_loss),
    }


REPORTS = {
    "machine": {
        "explicit": (
            "Machine {rid} is locked out from minute {at} through minute {end} for inspection.",
            "Take machine {rid} off the dispatch board from {at} to {end}. The drive tripped.",
            "Machine {rid} has a cooling fault; block new work from minute {at} until minute {end}.",
            "The guard interlock on machine {rid} failed. The outage runs from {at} through {end}.",
        ),
        "corroborated": (
            "Machine {rid} stopped at minute {at} after the spindle alarm.",
            "The operator isolated machine {rid} at minute {at}. Check maintenance for the outage length.",
            "A pressure alarm shut down machine {rid} at minute {at}.",
            "Machine {rid} dropped off the line at minute {at} during a feeder check.",
        ),
        "ambiguous": (
            "An interlock disabled one machine at minute {at}; its asset tag is unreadable.",
            "One machine in the finishing area went down at minute {at}. Which one is still unconfirmed.",
            "One machine stopped at minute {at}; the note points to either {rid} or {other}.",
            "The machine fault logged at minute {at} shows either {other} or {rid} on the tag.",
        ),
        "conflicting": (
            "My maintenance entry puts machine {rid} out of service from minute {at} to minute {end}.",
            "On the radio they told me machine {rid} was down from {at} through {end}.",
            "I recorded machine {rid} as unavailable from minute {at} until minute {end}.",
            "Handwritten shift log: machine {rid} out from minute {at} through minute {end}.",
        ),
    },
    "worker": {
        "explicit": (
            "Worker {rid} is absent from minute {at} to minute {end} for an appointment.",
            "Worker {rid} is unavailable from {at} through {end}. Please cover that part of the shift.",
            "The roster shows worker {rid} excused from minute {at} until minute {end}.",
            "Worker {rid} needs to step off the floor from {at} to {end} for a safety briefing.",
        ),
        "corroborated": (
            "Worker {rid} left the floor at minute {at}; check the roster for the absence length.",
            "Worker {rid} became unavailable at minute {at} to deal with a personal matter.",
            "At minute {at}, worker {rid} was excused from the line for a clinic visit.",
            "I noted worker {rid} leaving the work area at minute {at}.",
        ),
        "ambiguous": (
            "One worker left the floor at minute {at}; the roster copy has no name beside the entry.",
            "A worker was excused at minute {at}, but the supervisor has yet to confirm who.",
            "One worker was marked absent at minute {at}; I cannot tell if the entry is {rid} or {other}.",
            "One worker left at minute {at}. The smudged roster could read {other} or {rid}.",
        ),
        "conflicting": (
            "The floor lead logged worker {rid} out from minute {at} to minute {end}.",
            "My radio log marks worker {rid} absent from {at} through {end}.",
            "I noted worker {rid} unavailable from minute {at} until minute {end}.",
            "Handwritten roster: worker {rid} off the floor from minute {at} through minute {end}.",
        ),
    },
    "material": {
        "explicit": (
            "{qty} units of {rid} were damaged during unloading and discarded at minute {at}.",
            "{qty} units of material {rid} spoiled at minute {at}; deduct them from available stock.",
            "{qty} units of {rid} were discarded at minute {at} after a leaking tote failed inspection.",
            "{qty} units of material {rid} were damaged at minute {at} and taken off inventory.",
        ),
        "corroborated": (
            "Material {rid} spoiled at minute {at}. The stock-loss count is on the inventory ticket.",
            "Several units of {rid} were damaged at minute {at}; stores logged the discard.",
            "A torn liner left material {rid} damaged at minute {at}. See the write-off record for the count.",
            "The damaged portion of {rid} was discarded at minute {at}; inventory issued a count.",
        ),
        "ambiguous": (
            "Material {rid} was damaged at minute {at}; nobody has counted the lost units yet.",
            "Part of the {rid} stock spoiled at minute {at}. The discarded amount is unconfirmed.",
            "Stores discarded material {rid} at minute {at}, but the quantity line is missing.",
            "The bin audit found damaged {rid} at minute {at}. We do not have a loss count.",
        ),
        "conflicting": (
            "{qty} units of material {rid} were discarded at minute {at}, according to my tally.",
            "{qty} units of {rid} were damaged at minute {at}, per the unloading crew's note.",
            "{qty} units of {rid} spoiled at minute {at} by the inventory count I copied.",
            "{qty} units of material {rid} were damaged at minute {at}. That is the write-off I radioed in.",
        ),
    },
}


def build_case(shop, snapshot, snapshot_path, snapshot_digest, split, index, family, facts, condition):
    layout = f"paper-shop-{shop.seed}"
    case_id = f"{layout}-{family}-{condition}"
    reveal = shop.minute + index % 2
    truth = Event(event_id=f"{case_id}-event", at=shop.minute, known_at=reveal, **facts)
    is_material = family == "material"
    rid = truth.sku if is_material else truth.resource_id
    ids = snapshot.machines if family == "machine" else snapshot.workers
    other = None if is_material else ids[(ids.index(rid) + 1) % len(ids)]
    quantity = truth.quantity
    fields = {}
    missing = ()
    if condition != "explicit":
        fields = dict(resource_id=truth.resource_id, start=truth.at, end=truth.end,
                      sku=truth.sku, quantity=truth.quantity)
    if condition == "ambiguous":
        if is_material:
            fields["quantity"] = None
            missing = ("quantity",)
        else:
            fields["resource_id"] = None
            missing = ("machine_id" if family == "machine" else "worker_id",)
    if condition == "conflicting":
        # Balance which public source agrees with the independently recorded event.
        field = "quantity" if is_material else "resource_id"
        wrong = quantity + (1 if index % 4 < 2 else -1) if is_material else other
        if index % 2:
            fields[field] = wrong
        elif is_material:
            quantity = wrong
        else:
            rid = wrong
    text = REPORTS[family][condition][index % 4].format(rid=rid, other=other, at=truth.at,
                                                       end=truth.end, qty=quantity)
    observation = Observation(observation_id=f"{case_id}-observation", truth_event_id=truth.event_id,
                              reveal_at=reveal, kind=truth.kind, text=text, **fields)
    variant = Variant(variant_id=f"{case_id}-report", observation_id=observation.observation_id,
                      text=text, actionable=condition in {"explicit", "corroborated"},
                      missing_fields=missing)
    public = PublicCase(case_id=case_id, split=split, observations=(observation,), variants=(variant,))
    return ReplayCase(case_id=case_id, underlying_case_id=layout, split=split, scenario_seed=shop.seed,
                      events=(truth,), snapshot=snapshot, snapshot_path=snapshot_path,
                      snapshot_sha256=snapshot_digest, public_case=public)


def canonical(data):
    return (json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n").encode()


def generate(corpus):
    (corpus / "snapshots").mkdir(parents=True, exist_ok=True)
    cases = []
    counts = Counter()
    for split, shops in (("development", DEVELOPMENT), ("evaluation", EVALUATION)):
        for index, shop in enumerate(shops):
            snapshot = build_snapshot(shop)
            snapshot_path = f"snapshots/paper-shop-{shop.seed}.json"
            snapshot_bytes = canonical(snapshot.model_dump(mode="json", exclude_defaults=True))
            (corpus / snapshot_path).write_bytes(snapshot_bytes)
            snapshot_digest = sha256(snapshot_bytes).hexdigest()
            for family, facts in event_facts(shop, snapshot).items():
                for condition in CONDITIONS:
                    case = build_case(shop, snapshot, snapshot_path, snapshot_digest,
                                      split, index, family, facts, condition)
                    cases.append(canonical(case.model_dump(mode="json", exclude={"snapshot"},
                                                           exclude_none=True)))
                    counts[split] += 1
    cases_bytes = b"".join(cases)
    (corpus / "cases.jsonl").write_bytes(cases_bytes)
    manifest = {
        "version": 1,
        "corpus_id": "phase5-v1",
        "cases_sha256": sha256(cases_bytes).hexdigest(),
        "counts": {**counts, "underlying_cases": len(DEVELOPMENT) + len(EVALUATION)},
        "interval_semantics": "Integer minutes with independently recorded half-open outage windows [start,end).",
        "material_semantics": "Positive loss quantities remove physical stock at the effective minute.",
        "provenance": "Paper recovery v1 synthetic shops and operator reports; generated by docs/paper/generate_recovery_corpus.py.",
        "references": ["docs/superpowers/specs/2026-12-05-paper-expansion-design.md"],
        "snapshot_hash_algorithm": "sha256 of exact snapshot bytes",
        "split_rule": "The entire shop layout and all of its event/report combinations belong to one split.",
    }
    (corpus / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    for split in counts:
        load_cases(corpus, split=split)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=CORPUS)
    generate(parser.parse_args().out)
