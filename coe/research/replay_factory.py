"""Factory-scale latency benchmark for the legacy fidelity corpus (§6)."""

import json
import re
import uuid
from pathlib import Path

from .replay_db import DatabaseReplayAdapter, _cleanup, _fork, _node_end, _redact, _run_record
from .replay_policy import PolicyClient

_RESOURCE = {"MACHINE": ("machine_id", "machines"),
             "WORKER": ("worker_id", "workers"),
             "MATERIAL": ("material_sku", "materials")}


def load_fidelity_corpus(directory: Path):
    rows = tuple(json.loads(line) for line in (directory / "corpus.jsonl").read_text().splitlines()
                 if line.strip())
    _validate_fidelity_cases(rows)
    return rows


def _validate_fidelity_cases(rows):
    if not rows or len({row["case_id"] for row in rows}) != len(rows):
        raise ValueError("fidelity corpus requires nonempty, unique case IDs")
    for row in rows:
        truth = row["ground_truth"]
        field, _ = _RESOURCE[truth["kind"]]
        if not row["narrative"] or not truth[field] or type(truth["occurred_at"]) is not int:
            raise ValueError(f"invalid fidelity case: {row['case_id']}")


class FactoryReplayAdapter(DatabaseReplayAdapter):
    """Run the production recovery graph against a source with a saved baseline."""

    supports_evidence = False

    def __init__(self, *, source="factory_demo_01", solve_budget=180,
                 live_client_factory=None, expected_state=None, deterministic_time_limit=None):
        from coe.agents.nodes.translate import _fetch_valid_ids
        from coe.db.models.fjsp import Operation
        from coe.db.models.provenance import Instance, ScenarioSource
        from coe.db.session import session_scope

        from .factory_state import active_baseline, factory_state_sha256

        super().__init__(solve_budget=solve_budget, live_client_factory=live_client_factory)
        self.source = source
        self.deterministic_time_limit = (
            deterministic_time_limit if deterministic_time_limit is not None
            else min(solve_budget / 20, 10)
        )
        with session_scope() as session:
            inst = session.query(Instance).filter_by(name=source).one_or_none()
            if inst is None:
                raise ValueError(f"{source} is missing. Build the factory instance and solve its baseline.")
            baseline = active_baseline(session, inst)
            self.baseline_hash = baseline.payload_hash
            state_hash = factory_state_sha256(session, inst, baseline)
            if expected_state is not None and expected_state != state_hash:
                raise ValueError(f"{source} factory start state does not match {expected_state}")
            topology = session.query(ScenarioSource).filter_by(
                scenario_id=inst.id, contribution_type="topology").one_or_none()
            self.factory_start = {
                "source": source, "state_sha256": state_hash,
                "source_checksum": inst.source_checksum,
                "baseline_payload_sha256": baseline.payload_hash,
                "baseline_configuration": baseline.payload_json.get("config"),
                "scenario_seed": topology.random_seed if topology is not None else None,
                "replay_deterministic_time_limit": self.deterministic_time_limit,
            }
            self.resources = _fetch_valid_ids(session, inst.id)
            self.operation_count = session.query(Operation).filter_by(instance_id=inst.id).count()

    def validate_cases(self, cases):
        _validate_fidelity_cases(cases)

    def run_trajectory(self, case, *, policy, repeat, seed, evidence_enabled, client_mode="scripted"):
        from coe.agents.graph import execute_recovery
        from coe.agents.nodes.manager import run_manager_compile

        if evidence_enabled:
            raise ValueError("the evidence experiment requires an authored Phase 5 corpus")
        truth = dict(case["ground_truth"])
        field, category = _RESOURCE[truth["kind"]]
        native_resource = _native_id(truth[field], self.resources[category])
        minute = truth["occurred_at"]
        meta = {"event_id": case["case_id"], "scope": "factory", "clock_minute": minute,
                "operation_count": self.operation_count, "factory_baseline_hash": self.baseline_hash,
                "factory_state_sha256": self.factory_start["state_sha256"],
                "recovery_eligible": True}
        if native_resource is None:
            return [{**meta, "outcome": "MISSING_INPUT", "missing_input": True,
                     "reason": "fidelity resource absent from factory source",
                     "requested_resource": truth[field]}]
        report = case["narrative"]
        clone = f"p5-factory-{uuid.uuid4().hex[:12]}"
        try:
            clone_id = _fork(self.source, clone, factory_state_sha256=meta["factory_state_sha256"])
        except Exception as exc:
            return [{**meta, "outcome": "ADAPTER_FAILURE", "recovery_eligible": False,
                     "error": _redact(f"{type(exc).__name__}: {exc}", clone)}]
        rows = []
        try:
            provider, label = self._provider(client_mode, policy)
            deterministic = policy == "deterministic_text"
            structured = policy == "structured"
            translator = _FidelityClient(
                role="deterministic" if deterministic else "translation",
                instance=clone, text=report, minute=minute,
                resources=self.resources, live_client=provider, provider=label)
            strategy = PolicyClient(role="strategy", instance=clone,
                                    live_client=provider if policy == "full_llm" else None,
                                    provider=label if policy == "full_llm" else None)
            explain = PolicyClient(role="explanation", instance=clone,
                                   live_client=provider if policy == "full_llm" else None,
                                   provider=label if policy == "full_llm" else None)
            record = {**truth, "instance_id": clone, field: native_resource}
            settings = {"time_limit_seconds": self.solve_budget, "random_seed": seed,
                        "num_search_workers": 1}
            if client_mode == "scripted":
                settings["deterministic_time_limit"] = self.deterministic_time_limit
            solver_calls = []

            result = execute_recovery(
                clone, trigger="CLI", record=record if structured else None,
                source_message_id=f"p5-{clone}" if structured else None,
                narrative=None if structured else report, reference_clock=minute,
                client=explain,
                policy_options={"translation_client": translator, "strategy_client": strategy,
                                "strategy_enabled": policy == "full_llm",
                                "compile": lambda state: run_manager_compile(state, solver_options=settings),
                                "solve_budget": self.solve_budget, "record_solve": solver_calls.append})
            state = result["state"]
            status = result["status"]
            timing, wall, recorded = _run_record(result["run_id"])
            outcome = "ABSTENTION" if status == "TRANSLATION_FAILED" else status
            translated = dict(state.disruption_record or {})
            translated.pop("instance_id", None)
            responses = translator.responses + strategy.responses + explain.responses
            rows.append({
                **meta, "outcome": outcome, "status": status, "run_id": result["run_id"],
                "internal_gate": (state.gate_result or {}).get("passed"),
                "independent_valid": None, "translated": translated or None,
                "validation_error": _redact(recorded.get("validation_error") or recorded.get("error"), clone),
                "node_timings": timing, "wall_seconds": wall, "committed": status == "COMMITTED",
                "time_to_commit_seconds": _node_end(timing, "commit_node") if status == "COMMITTED" else None,
                "solver_configuration": settings, "solver_call_settings": solver_calls,
                "solver_calls": len(solver_calls), "solver_status": (state.solution or {}).get("status"),
                "llm_calls": sum(row["role"] != "deterministic" for row in responses),
                "responses": responses, "audit_scope": "latency_only",
            })
        except Exception as exc:
            rows.append({**meta, "outcome": "ADAPTER_FAILURE",
                         "error": _redact(f"{type(exc).__name__}: {exc}", clone)})
        finally:
            _cleanup(rows, [clone_id], metadata=meta)
        return rows


def _native_id(resource, native):
    if resource in native:
        return resource
    match = re.fullmatch(r"(MC?|W)-?0*(\d+)", resource)
    if match is not None:
        prefix = "M" if match[1].startswith("M") else "W"
        alias = f"{prefix}{int(match[2])}"
        return alias if alias in native else None
    return None


def _report_id(report, native):
    tokens = re.findall(r"\b(?:MC?-?\d+|W-?\d+|MAT-\d+)\b", report, re.IGNORECASE)
    matched = {value for token in tokens if (value := _native_id(token.upper(), native)) is not None}
    return next(iter(matched)) if len(matched) == 1 else None


# Independent saved scripted translations for the factory fidelity narratives.
# Absolute minutes without an explicit report time are resolved at replay.
_DURATIONS = {
    "MC-04 gearbox seized mid-shift, sparks everywhere": 90,
    "M2 spindle making loud knocking, we stopped it": 45,
    "scheduled maintenance on M3 next shift, about an hour": 60,
    "M1 hydraulics dead, mechanic says half a day": 240,
    "W-03 called in sick this morning": 240,
    "operator W1 out for the rest of the day": 480,
    "W2 at training until early afternoon": 180,
    "W-04 no-show, probably overslept": None,
    "MAT-001 stock ran dry overnight": None,
}


class _FidelityClient(PolicyClient):
    def _translate(self, _fields):
        if self.role == "translation" and self.text not in _DURATIONS:
            return '{"error":"no saved translation for the factory fidelity report"}'
        field, match = next(((field, match) for field, category in _RESOURCE.values()
                             if (match := _report_id(self.text, self.resources[category]))),
                            (None, None))
        if match is None:
            return '{"error":"no factory resource recognized"}'
        kind = next(kind for kind, (resource, _) in _RESOURCE.items() if resource == field)
        event_type, duration_key = {
            "MACHINE": ("MAINTENANCE" if "maintenance" in self.text else "FAILURE",
                        "estimated_downtime"),
            "WORKER": ("WORKER_ABSENT", "estimated_absence"),
            "MATERIAL": ("MATERIAL_SHORTAGE", None),
        }[kind]
        duration = _DURATIONS.get(self.text) if self.role == "translation" else None
        record = {"kind": kind, field: match, "event_type": event_type,
                  "occurred_at": self.minute, "instance_id": self.instance,
                  "narrative_excerpt": self.text, "severity": "HIGH"}
        if duration is not None:
            record[duration_key] = duration
        return json.dumps(record)
