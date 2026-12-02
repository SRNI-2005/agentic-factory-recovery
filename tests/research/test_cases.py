import hashlib
import json
import shutil
from pathlib import Path

import pytest

from coe.research import cases
from coe.research.cases import load_cases, state_at

ROOT = Path(__file__).parents[2]
CORPUS = ROOT / "data/corpus/phase5-v1"


@pytest.fixture
def corpus_copy(tmp_path):
    return Path(shutil.copytree(CORPUS, tmp_path / "corpus"))


def _rewrite_cases(root, change):
    path = root / "cases.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    change(rows)
    _write_cases(root, "".join(json.dumps(row) + "\n" for row in rows))


def _write_cases(root, content):
    (root / "cases.jsonl").write_text(content)
    manifest = root / "manifest.json"
    data = json.loads(manifest.read_text())
    data["cases_sha256"] = hashlib.sha256(content.encode()).hexdigest()
    manifest.write_text(json.dumps(data))


def test_phase5_corpus_is_strict_hash_verified_and_split_safe():
    dev = load_cases(CORPUS, split="development")
    evaluation = load_cases(CORPUS, split="evaluation")
    assert dev and evaluation
    assert {c.underlying_case_id for c in dev}.isdisjoint(
        {c.underlying_case_id for c in evaluation}
    )
    assert state_at(dev[0], 10).machines


def test_snapshot_checksum_tamper_in_unselected_split_is_rejected(corpus_copy):
    snap = corpus_copy / "snapshots/eval-ambiguity-restoration.json"
    snap.write_text(snap.read_text() + " ")
    with pytest.raises(ValueError, match="hash"):
        load_cases(corpus_copy, split="development")


def test_duplicate_case_id_is_rejected(corpus_copy):
    _rewrite_cases(corpus_copy, lambda rows: rows.append(rows[0]))
    with pytest.raises(ValueError, match="duplicate case_id"):
        load_cases(corpus_copy, split="development")


@pytest.mark.parametrize("field", ["underlying_case_id", "scenario_seed"])
def test_grouping_cannot_leak_across_splits(corpus_copy, field):
    _rewrite_cases(corpus_copy, lambda rows: rows[-1].update({field: rows[0][field]}))
    with pytest.raises(ValueError, match="leaks across splits"):
        load_cases(corpus_copy, split="development")


def test_manifest_version_and_counts_are_enforced(corpus_copy):
    manifest = corpus_copy / "manifest.json"
    data = json.loads(manifest.read_text())
    manifest.write_text(json.dumps({**data, "version": 2}))
    with pytest.raises(ValueError, match="version"):
        load_cases(corpus_copy, split="development")
    data["counts"]["development"] += 1
    manifest.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="counts"):
        load_cases(corpus_copy, split="development")


@pytest.mark.parametrize("source", ["manifest", "rows", "snapshot"])
def test_duplicate_json_keys_are_rejected_before_model_validation(corpus_copy, source):
    if source == "manifest":
        path = corpus_copy / "manifest.json"
        path.write_text(path.read_text().replace('"version": 1', '"version": 1, "version": 1'))
    elif source == "rows":
        text = (corpus_copy / "cases.jsonl").read_text()
        _write_cases(corpus_copy, text.replace('"scenario_seed":101', '"scenario_seed":101,"scenario_seed":101'))
    else:
        path = corpus_copy / "snapshots/smoke-m3-m2.json"
        text = path.read_text().replace('"horizon":100', '"horizon":100,"horizon":100')
        path.write_text(text)
        _rewrite_cases(corpus_copy, lambda rows: rows[0].update(
            snapshot_sha256=hashlib.sha256(text.encode()).hexdigest()
        ))
    with pytest.raises(ValueError, match="duplicate JSON key"):
        load_cases(corpus_copy, split="development")


@pytest.mark.parametrize("escape", ["absolute", "traversal", "symlink"])
def test_snapshot_cannot_escape_corpus(corpus_copy, escape):
    path = corpus_copy / "snapshots/smoke-m3-m2.json"
    outside = corpus_copy.parent / "outside.json"
    path.rename(outside)
    path.symlink_to(outside)
    ref = {
        "absolute": str(outside),
        "traversal": "../outside.json",
        "symlink": str(path.relative_to(corpus_copy)),
    }[escape]
    _rewrite_cases(corpus_copy, lambda rows: rows[0].update(snapshot_path=ref))
    with pytest.raises(ValueError, match="snapshot path"):
        load_cases(corpus_copy, split="development")


def test_invalid_event_reference_is_rejected_in_unselected_split(corpus_copy):
    _rewrite_cases(corpus_copy, lambda rows: rows[-1]["events"][0].update(resource_id="M99"))
    with pytest.raises(ValueError, match="event resource"):
        load_cases(corpus_copy, split="development")


def test_events_and_observations_must_be_in_chronological_order(corpus_copy):
    _rewrite_cases(corpus_copy, lambda rows: rows[5]["events"].reverse())
    with pytest.raises(ValueError, match="chronological"):
        load_cases(corpus_copy, split="development")


def test_inconsistent_public_identity_is_rejected(corpus_copy):
    _rewrite_cases(corpus_copy, lambda rows: rows[-1]["public_case"].update(split="development"))
    with pytest.raises(ValueError, match="identity"):
        load_cases(corpus_copy, split="development")


def test_policy_view_exposes_only_revealed_observations_without_truth_links():
    case = next(c for c in load_cases(CORPUS, split="development") if c.case_id == "dev-overlapping-reports")
    variant = case.public_case.variants[0]
    early = cases.policy_view(case, 0, variant_id=variant.variant_id)
    late = cases.policy_view(case, 6)
    assert early.report == variant.text
    assert len(early.observations) == 1
    assert len(late.observations) == 3
    serialized = early.model_dump_json()
    for private in (
        "truth_event_id", "resource_state", "actionable", "missing_fields",
        "compound_report_diagnostic", "scenario_seed", "underlying_case_id",
        "deferred", case.events[0].event_id, case.public_case.observations[-1].text,
    ):
        assert private not in serialized
    wrong_case = load_cases(CORPUS, split="development")[0]
    wrong = cases.policy_view(wrong_case, 5)
    assert wrong.observations[0].resource_id == "M2"
    assert "unavailable_machines" not in wrong.model_dump()


def test_future_event_is_not_applied_before_announcement():
    case = load_cases(CORPUS, split="development")[0]
    unannounced = case.model_copy(update={
        "events": (case.events[0].model_copy(update={"known_at": None}),),
    })
    assert not state_at(unannounced, 4).unavailable_machines.get("M3")
    assert state_at(unannounced, 5).unavailable_machines["M3"][0].start == 5
    announced_events = (case.events[0].model_copy(update={"known_at": 1}),)
    announced = case.model_copy(update={"events": announced_events})
    assert state_at(announced, 1).unavailable_machines["M3"][0].start == 5


def test_variant_id_cannot_be_reused_across_splits(corpus_copy):
    def reuse(rows):
        rows[-1]["public_case"]["variants"][0]["variant_id"] = (
            rows[0]["public_case"]["variants"][0]["variant_id"]
        )

    _rewrite_cases(corpus_copy, reuse)
    with pytest.raises(ValueError, match="variant leaks across splits"):
        load_cases(corpus_copy, split="development")


def test_loaded_case_and_resource_state_maps_are_immutable():
    case = load_cases(CORPUS, split="development")[0]
    state = state_at(case, 5)
    with pytest.raises(TypeError):
        case.snapshot.initial_stock["RESIN"] = 500
    with pytest.raises(TypeError):
        state.unavailable_machines["M3"] = ()
    view = cases.policy_view(case, 5)
    assert view.model_dump(mode="json")["snapshot"]["initial_stock"] == {}


@pytest.mark.parametrize("case_id,kind,reveal", [
    ("smoke-worker-return", "worker_return", 10),
    ("smoke-receipt-boundary", "receipt", 5),
])
def test_selected_later_report_cannot_be_revealed_early(case_id, kind, reveal):
    case = next(c for c in load_cases(CORPUS, split="development") if c.case_id == case_id)
    variant = case.public_case.variants[0]
    early = cases.policy_view(case, 0, variant_id=variant.variant_id)
    assert early.report is None
    assert variant.text not in early.model_dump_json()
    observation = case.public_case.observations[0]
    assert (observation.kind, observation.reveal_at) == (kind, reveal)
    assert variant.observation_id == observation.observation_id
    assert cases.policy_view(case, reveal, variant_id=variant.variant_id).report == variant.text


def test_labels_attach_to_reports_and_remain_private_on_overlapping_timeline():
    case = next(c for c in load_cases(CORPUS, split="development") if c.case_id == "dev-overlapping-reports")
    first, partial, receipt = case.public_case.variants
    assert first.actionable and first.missing_fields == ()
    assert not partial.actionable and partial.missing_fields == ("worker_return_confirmation",)
    assert receipt.actionable
    view = cases.policy_view(case, 1, variant_id=partial.variant_id)
    assert view.report == partial.text
    assert "worker_return_confirmation" not in view.model_dump_json()
    assert "missing_fields" not in view.model_dump_json()
    assert "actionable" not in view.model_dump_json()


def test_variant_requires_a_local_observation(corpus_copy):
    _rewrite_cases(corpus_copy, lambda rows: rows[0]["public_case"]["variants"][0].update(
        observation_id=rows[1]["public_case"]["observations"][0]["observation_id"]
    ))
    with pytest.raises(ValueError, match="variant has unknown observation_id"):
        load_cases(corpus_copy, split="development")


@pytest.mark.parametrize(("field", "bad_value", "error"), [
    ("sku", "UNKNOWN", "unknown SKU"),
    ("quantity", 0, "quantity"),
    ("at", -1, "greater than or equal to 0"),
    ("known_at", 101, "outside snapshot horizon"),
])
def test_material_shortage_fields_are_validated(corpus_copy, field, bad_value, error):
    def change(rows):
        case = next(row for row in rows if row["case_id"] == "eval-material-loss")
        case["events"][0][field] = bad_value

    _rewrite_cases(corpus_copy, change)
    with pytest.raises(ValueError, match=error):
        load_cases(corpus_copy, split="evaluation")


@pytest.mark.parametrize(("split", "case_id", "index", "reference_resource", "public_resource"), [
    ("development", "smoke-m3-m2", 0, "M3", "M2"),
    ("development", "dev-overlapping-reports", 0, "M3", "M3"),
    ("development", "dev-overlapping-reports", 1, "W1", "W1"),
    ("evaluation", "eval-small-restock", 0, "M1", "M1"),
    ("evaluation", "eval-large-combined", 0, "M1", "M1"),
    ("evaluation", "eval-ambiguity-restoration", 0, "M1", None),
])
def test_scheduled_disruption_is_announced_to_structured_reference_at_report_reveal(
    split, case_id, index, reference_resource, public_resource,
):
    case = next(case for case in load_cases(CORPUS, split=split) if case.case_id == case_id)
    observation = case.public_case.observations[index]
    truth = next(event for event in case.events if event.event_id == observation.truth_event_id)
    assert truth.known_at == observation.reveal_at < truth.at
    assert truth.resource_id == reference_resource
    state = state_at(case, observation.reveal_at)
    unavailable = (
        state.unavailable_machines if truth.kind == "machine_down" else state.unavailable_workers
    )
    window, = unavailable[reference_resource]
    assert (window.start, window.end) == (truth.start, truth.end)

    variant = next(item for item in case.public_case.variants if item.observation_id == observation.observation_id)
    policy = cases.policy_view(case, observation.reveal_at, variant_id=variant.variant_id)
    public = next(item for item in policy.observations if item.observation_id == observation.observation_id)
    assert public.resource_id == public_resource
    assert policy.report == variant.text
    if reference_resource != public_resource:
        assert reference_resource not in policy.report
    assert truth.event_id not in policy.model_dump_json()
