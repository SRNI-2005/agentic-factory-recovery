"""§8 corpus determinism + fidelity metrics."""
import json

import pytest

from tests.fixtures.llm.fake_client import FakeLLMClient

pytestmark = pytest.mark.db


def _strategy_stub(*_a, **_k):
    return {"status": "OPTIMAL", "makespan": 10, "tardiness_by_job": {}}


def test_corpus_generation_is_byte_deterministic(tmp_path):
    from coe.agents.benchmark import generate_corpus

    d1 = generate_corpus(42, tmp_path / "a")
    d2 = generate_corpus(42, tmp_path / "b")
    a = (d1 / "corpus.jsonl").read_bytes()
    b = (d2 / "corpus.jsonl").read_bytes()
    assert a == b
    meta = json.loads((d1 / "_meta.json").read_text())
    assert meta["seed"] == 42 and meta["synthetic"] is True
    assert set(meta["families"]) == {"MACHINE", "WORKER", "MATERIAL"}
    lines = [json.loads(x) for x in a.decode().splitlines()]
    assert len(lines) == 12
    kinds = [x["kind"] for x in lines]
    assert kinds.count("MACHINE") == 4
    assert kinds.count("WORKER") == 4
    assert kinds.count("MATERIAL") == 4


def test_translation_metrics_perfect_on_canned_truth(clean_db, tmp_path):
    from coe.agents.benchmark import (
        generate_corpus,
        materialize_case,
        run_fidelity,
    )
    from coe.agents.nodes.strategy import _SYSTEM_PROMPT as strategy_prompt
    from coe.agents.nodes.translate import build_translate_messages

    corpus = generate_corpus(42, tmp_path)
    cases = [json.loads(x) for x in
             (corpus / "corpus.jsonl").read_text().splitlines()]

    # Valid JSON in code fences should score the same as bare JSON.
    responses = []
    for c in cases:
        materialize_case(c, f"bench-{c['case_id']}")
        responses.append(f"```json\n{json.dumps(c['ground_truth'])}\n```")
        responses.append('```json\n{"candidates": [], "final": true}\n```')
        responses.append("ok.")                                # explain ask
    client = FakeLLMClient(responses)
    report = run_fidelity(corpus, client=client,
                          strategy_solver=_strategy_stub,
                          solve_budget_seconds=5)
    for index, case in enumerate(cases):
        resources = case["resources"]
        system, user = build_translate_messages(
            case["narrative"], f"bench-{case['case_id']}",
            case["ground_truth"]["occurred_at"],
            valid_ids={"machines": resources["machines"], "workers": resources["workers"],
                       "materials": resources["skus"]},
        )
        assert client.calls[3 * index] == (user, system)
        assert client.calls[3 * index + 1][1] == strategy_prompt
    tr = report["translation"]["aggregate"]
    assert tr["exact_match_rate"] == 1.0
    assert tr["corpus_pass_rate"] == 1.0
    st = report["strategy"]
    assert st["validity_rate"] == 1.0
    assert st["measured"] is True          # solver injected => rates real
    assert st["non_degradation_rate"] == 1.0
    assert report["threshold_met"] is True


def test_translation_metrics_zero_on_garbage(clean_db, tmp_path):
    from coe.agents.benchmark import (
        generate_corpus,
        materialize_case,
        run_fidelity,
    )

    corpus = generate_corpus(42, tmp_path)
    cases = [json.loads(x) for x in
             (corpus / "corpus.jsonl").read_text().splitlines()]
    for c in cases:
        materialize_case(c, f"bench-{c['case_id']}")
    responses = []
    for _ in cases:
        responses.append('{"kind":"NOPE"}')
        responses.append('{"candidates": [], "final": true}')
        responses.append("ok.")
    # No strategy_solver injected: strategy metrics are UNMEASURED — the
    # neutral 1.0 must be flagged, not passed off as a perfect score.
    report = run_fidelity(corpus, client=FakeLLMClient(responses),
                          solve_budget_seconds=5)
    tr = report["translation"]["aggregate"]
    assert tr["corpus_pass_rate"] == 0.0
    st = report["strategy"]
    assert st["measured"] is False
    assert st["non_degradation_rate"] == 1.0   # neutral default
    assert report["threshold_met"] is False


def test_scripted_fidelity_cli_prepares_and_rolls_back_cases(clean_db, tmp_path, monkeypatch):
    from sqlalchemy import select

    from coe.agents.benchmark import ScriptedFidelityClient, generate_corpus
    from coe.cli import _run_benchmark, build_parser
    from coe.db.models.provenance import Instance
    from coe.db.session import session_scope

    def unexpected_provider():
        pytest.fail("scripted fidelity constructed a provider")

    monkeypatch.setattr("coe.agents.llm_client.make_llm_client", unexpected_provider)
    corpus = generate_corpus(42, tmp_path / "corpus")
    monkeypatch.chdir(tmp_path)
    with session_scope() as session:
        session.add(Instance(name="bench-case-00", source_name="unrelated"))

    parser = build_parser()
    legacy = parser.parse_args(["benchmark", "fidelity", "--corpus", str(corpus)])
    assert legacy.client_mode == "live"
    args = parser.parse_args(["benchmark", "fidelity", "--corpus", str(corpus),
                              "--client-mode", "scripted", "--seed", "42"])
    _run_benchmark(args)
    first = json.loads((tmp_path / "benchmark_report.json").read_text())
    _run_benchmark(args)
    second = json.loads((tmp_path / "benchmark_report.json").read_text())

    assert first["translation"]["aggregate"] == {"corpus_pass_rate": 1.0, "exact_match_rate": 1.0}
    assert first["strategy"]["measured"] is False
    assert first["strategy"]["non_degradation_rate"] is None
    assert first["provenance"]["scripted_fixture"] == "corpus-truth-v1"
    assert first["settings"]["client_mode"] == "scripted"
    assert first["fixture_provenance"] == second["fixture_provenance"]
    assert first["cases"] == second["cases"]
    with session_scope() as session:
        assert session.execute(select(Instance.name, Instance.source_name)).all() == [("bench-case-00", "unrelated")]

    class InterruptedClient(ScriptedFidelityClient):
        def complete(self, *, system, user):
            if system == "explain":
                raise RuntimeError("benchmark interrupted")
            return super().complete(system=system, user=user)

    with pytest.raises(RuntimeError, match="benchmark interrupted"):
        _run_benchmark(legacy, client=InterruptedClient(corpus))
    with session_scope() as session:
        assert session.execute(select(Instance.name, Instance.source_name)).all() == [("bench-case-00", "unrelated")]
