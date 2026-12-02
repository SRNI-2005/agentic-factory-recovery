import hashlib
import json
from pathlib import Path

import pytest

from coe.research.cases import load_cases, state_at

ROOT = Path(__file__).parents[2]
CORPUS = ROOT / "data/corpus/phase5-v1"


def test_phase5_corpus_is_strict_hash_verified_and_split_safe():
    dev = load_cases(CORPUS, split="development")
    evaluation = load_cases(CORPUS, split="evaluation")
    assert dev and evaluation
    assert {c.underlying_case_id for c in dev}.isdisjoint(
        {c.underlying_case_id for c in evaluation}
    )
    assert all(not hasattr(c, "adjudicated_events") for c in dev)
    assert state_at(dev[0], 10).machines


def test_snapshot_checksum_tamper_is_rejected(tmp_path):
    import shutil
    shutil.copytree(CORPUS, tmp_path / "corpus")
    root = tmp_path / "corpus"
    snap = next((root / "snapshots").glob("*.json"))
    data = json.loads(snap.read_text())
    data["horizon"] += 1
    snap.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="hash"):
        load_cases(root, split="development")


def test_duplicate_case_id_is_rejected(tmp_path):
    import shutil
    shutil.copytree(CORPUS, tmp_path / "corpus")
    root = tmp_path / "corpus"
    lines = (root / "cases.jsonl").read_text().splitlines()
    (root / "cases.jsonl").write_text("\n".join([lines[0], lines[0]]) + "\n")
    manifest = json.loads((root / "manifest.json").read_text())
    manifest["cases_sha256"] = hashlib.sha256((root / "cases.jsonl").read_bytes()).hexdigest()
    (root / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="duplicate"):
        load_cases(root, split="development")


def test_observations_are_hidden_until_reveal_time():
    case = load_cases(CORPUS, split="development")[0]
    early = state_at(case, 0)
    late = state_at(case, 100)
    assert len(late.visible_observations) >= len(early.visible_observations)


def test_future_event_is_not_applied_before_its_occurrence():
    case = next(c for c in load_cases(CORPUS, split="development") if c.case_id == "smoke-m3-m2")
    assert not state_at(case, 4).unavailable_machines.get("M3")
    assert state_at(case, 5).unavailable_machines["M3"][0].start == 5


def test_report_link_is_evaluation_only_not_a_policy_fact():
    case = next(c for c in load_cases(CORPUS, split="development") if c.case_id == "smoke-m3-m2")
    observation = state_at(case, 0).visible_observations[0]
    assert observation.truth_event_id == case.events[0].event_id
    assert observation.resource_id == "M2"
    assert observation.truth_event_id != observation.resource_id
