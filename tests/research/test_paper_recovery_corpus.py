from collections import Counter
from pathlib import Path

from coe.research.audit import audit_schedule
from coe.research.cases import load_cases, policy_view, state_at
from coe.research.evidence import check_evidence
from coe.research.replay_db import DatabaseReplayAdapter, _event_draft, _public_sources, _resources
from docs.paper.collect_translations import authored_reports
from docs.paper.generate_recovery_corpus import generate


CORPUS = Path("data/corpus/paper-recovery-v1")
PRIOR = Path("data/corpus/phase5-v1")
CONDITIONS = {"explicit", "corroborated", "ambiguous", "conflicting"}
FAMILIES = {"machine", "worker", "material"}


def topology(snapshot):
    return (
        len(snapshot.machines), len(snapshot.workers),
        tuple((op.sequence, tuple(
            (snapshot.machines.index(alt.machine_id),
             tuple(sorted(snapshot.workers.index(worker) for worker in alt.workers)))
            for alt in op.alternatives
        )) for op in snapshot.operations),
    )


def test_sealed_corpus_reproduces_and_loads(tmp_path):
    generated = tmp_path / CORPUS.name
    generate(generated)
    paths = sorted(path.relative_to(CORPUS) for path in CORPUS.rglob("*.json*"))
    assert len(paths) == 16
    assert {path.relative_to(generated) for path in generated.rglob("*.json*")} == set(paths)
    assert all((generated / path).read_bytes() == (CORPUS / path).read_bytes() for path in paths)
    evaluation = load_cases(CORPUS, split="evaluation")
    development = load_cases(CORPUS, split="development")
    DatabaseReplayAdapter().validate_cases((*evaluation, *development))
    reports = authored_reports(CORPUS)
    assert len(reports) == len(evaluation) == 144
    assert all(report["variant_ids"] == [report["id"]] for report in reports)
    assert len({case.public_case.variants[0].text for case in evaluation}) == 144
    assert len(development) == 24

    layouts = Counter(case.underlying_case_id for case in evaluation)
    assert len(layouts) == 12 and set(layouts.values()) == {12}
    prior = (*load_cases(PRIOR, split="development"), *load_cases(PRIOR, split="evaluation"))
    outside = (*prior, *development)
    for field in ("underlying_case_id", "scenario_seed", "snapshot_sha256"):
        assert {getattr(case, field) for case in evaluation}.isdisjoint(
            getattr(case, field) for case in outside)
    assert len({topology(case.snapshot) for case in evaluation}) == 12
    assert {topology(case.snapshot) for case in evaluation}.isdisjoint(
        topology(case.snapshot) for case in outside)


def test_truth_and_disruption_evidence_are_matched_within_layout():
    counts = Counter()
    truths = {}
    snapshots = {}
    evaluation = load_cases(CORPUS, split="evaluation")
    for case in evaluation:
        _, family, condition = case.case_id.rsplit("-", 2)
        variant, = case.public_case.variants
        observation, = case.public_case.observations
        truth, = case.events
        counts[(family, condition)] += 1
        event_fields = truth.model_dump(exclude={"event_id"})
        assert truths.setdefault((case.underlying_case_id, family), event_fields) == event_fields
        assert snapshots.setdefault(case.underlying_case_id, case.snapshot) == case.snapshot
        assert observation.truth_event_id == truth.event_id
        assert observation.kind == truth.kind

        view = policy_view(case, observation.reveal_at, variant_id=variant.variant_id)
        assert view.report == variant.text
        assert "truth_event_id" not in view.observations[0].model_dump()
        assert audit_schedule(state_at(case, 0), case.snapshot.assignments).valid
        if family == "machine":
            violation = "MACHINE_UNAVAILABLE"
        elif family == "worker":
            violation = "WORKER_UNAVAILABLE"
        else:
            violation = None
        if violation:
            disrupted = audit_schedule(state_at(case, truth.at), case.snapshot.assignments)
            assert violation in {v.code for v in disrupted.violations}

        draft = _event_draft(truth, "test")
        sources = _public_sources(observation, variant.text, {"variant_id": variant.variant_id},
                                  _resources(case))
        partial = dict(draft)
        if condition == "corroborated":
            key = {"machine": "estimated_downtime", "worker": "estimated_absence",
                   "material": "quantity"}[family]
            partial[key] = None
            assert sources[0][key] == draft[key]
            assert not any(key in source for source in sources[1:])
        decision = check_evidence(partial, sources)
        assert variant.actionable == decision.accepted == (condition in {"explicit", "corroborated"})
        assert variant.missing_fields == decision.missing_fields
        if condition == "conflicting":
            assert decision.conflicting_fields == (
                {"machine": "machine_id", "worker": "worker_id", "material": "quantity"}[family],
            )
        else:
            assert not decision.conflicting_fields
    assert counts == {(family, condition): 12 for family in FAMILIES for condition in CONDITIONS}
