"""Paired replay orchestration; database execution is supplied by an adapter."""

from __future__ import annotations

import csv
import hashlib
import json
import random
import statistics
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from .replay_db import DatabaseReplayAdapter

POLICIES = ("structured", "deterministic_text", "llm_translation", "full_llm")


class ReplayAdapter(Protocol):
    def run_trajectory(self, case, *, policy: str, repeat: int, seed: int,
                       evidence_enabled: bool, client_mode: str) -> Sequence[dict]: ...


def _stable_seed(seed: int, case_id: str, repeat: int) -> int:
    digest = hashlib.sha256(f"{seed}:{case_id}:{repeat}".encode()).digest()
    return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF


def _nearest_rank(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, int((percentile * len(ordered) + .999999)) - 1)]


def run_replay(cases, *, repeats: int, seed: int, client_mode: str,
               output: Path, adapter: ReplayAdapter | None = None,
               policies: Sequence[str] = POLICIES,
               evidence_enabled: bool = False,
               evidence_modes: Sequence[bool] | None = None) -> Path:
    """Run paired trajectories and retain one record for every attempted step."""
    if repeats < 1:
        raise ValueError("repeats must be positive")
    if client_mode not in {"scripted", "live"}:
        raise ValueError("client_mode must be scripted or live")
    cases = tuple(cases)
    if adapter is None:
        is_fidelity = [isinstance(case, dict) and "ground_truth" in case for case in cases]
        if any(is_fidelity):
            if not all(is_fidelity):
                raise ValueError("run authored and factory fidelity corpora separately")
            from .replay_factory import FactoryReplayAdapter

            adapter = FactoryReplayAdapter()
        else:
            adapter = DatabaseReplayAdapter()
    if set(policies) - set(POLICIES):
        raise ValueError("unknown replay policy")
    modes = tuple(evidence_modes) if evidence_modes is not None else (evidence_enabled,)
    if not modes or any(type(mode) is not bool for mode in modes):
        raise ValueError("evidence_modes must contain booleans")

    if any(modes) and not getattr(adapter, "supports_evidence", True):
        raise ValueError("the evidence experiment requires an authored Phase 5 corpus")
    if hasattr(adapter, "validate_cases"):
        adapter.validate_cases(cases)
    attempts = []
    seen_ids = set()
    case_inventory = []
    for case in cases:
        case_id = case.case_id if hasattr(case, "case_id") else case["case_id"]
        underlying = (case.underlying_case_id if hasattr(case, "underlying_case_id")
                     else case.get("underlying_case_id", case_id))
        case_inventory.append({
            "case_id": case_id, "underlying_case_id": underlying,
            "scenario_seed": getattr(case, "scenario_seed", None),
            "snapshot_sha256": getattr(case, "snapshot_sha256", None),
        })
        for repeat in range(repeats):
            for policy in policies:
                replay_seed = _stable_seed(seed, case_id, repeat)
                for evidence_mode in modes:
                    try:
                        rows = adapter.run_trajectory(
                            case, policy=policy, repeat=repeat, seed=replay_seed,
                            evidence_enabled=evidence_mode, client_mode=client_mode)
                    except Exception as exc:
                        rows = [{"outcome": "ADAPTER_FAILURE", "recovery_eligible": False,
                                 "error": f"{type(exc).__name__}: {exc}"}]
                    for index, result in enumerate(rows):
                        row = dict(result)
                        event_id = row.get("event_id", str(index))
                        trajectory = row.get("trajectory_id", row.get("variant_id")) or "base"
                        attempt_key = (case_id, repeat, policy, evidence_mode, trajectory,
                                       row.get("match_id", event_id))
                        if attempt_key in seen_ids:
                            raise ValueError(f"duplicate replay attempt: {attempt_key!r}")
                        seen_ids.add(attempt_key)
                        row.update({
                            "attempt_id": hashlib.sha256(
                                json.dumps(attempt_key).encode()
                            ).hexdigest()[:20],
                            "case_id": case_id, "underlying_case_id": underlying,
                            "repeat": repeat, "policy": policy, "trajectory_id": trajectory,
                            "seed": replay_seed, "client_mode": client_mode,
                            "evidence_enabled": evidence_mode,
                        })
                        row.setdefault("node_timings", {})
                        attempts.append(row)

    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    timing_fields = {"run_id", "node_timings", "wall_seconds", "time_to_commit_seconds",
                     "hold_latency_seconds"}
    stable = [{k: v for k, v in row.items() if k not in timing_fields} for row in attempts]
    stable_digest = hashlib.sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()
    paired = _paired(attempts)
    evidence_pairs = _evidence_pairs(attempts)
    document = {
        "schema_version": 1,
        "settings": {"repeats": repeats, "seed": seed,
                      "client_mode": client_mode, "policies": list(policies),
                      "evidence_modes": list(modes)},
        "cases": case_inventory,
        "attempts": attempts,
        "stable_attempts_sha256": stable_digest,
        "scope": {name: max(row.get("operation_count", 0) for row in attempts
                            if row.get("scope", "adapter") == name)
                  for name in sorted({row.get("scope", "adapter") for row in attempts})},
        "summary": _summary(attempts),
        "summary_by_evidence": {str(mode): _summary(
            [row for row in attempts if row["evidence_enabled"] is mode])
            for mode in modes},
        "summary_by_policy": {
            policy: {str(mode): _summary([row for row in attempts
                                        if row["policy"] == policy and row["evidence_enabled"] is mode])
                     for mode in modes}
            for policy in policies
        },
        "paired": paired,
        "paired_by_case": _cluster_estimates(paired, "differences_vs_structured", seed),
        "evidence_pairs": evidence_pairs,
        "evidence_effect_by_case": _cluster_estimates(evidence_pairs, "differences", seed),
    }
    output.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n")
    _write_latency(output.with_name("latency_by_stage.csv"), attempts, client_mode)
    return output


def _incorrect(row):
    if (not row.get("recovery_eligible", True) or row.get("scope") == "factory"
            or row.get("outcome") in {"ADAPTER_FAILURE", "CLEANUP_FAILURE", "MISSING_INPUT"}):
        return None
    if row.get("outcome") != "COMMITTED":
        return 0
    if row.get("internal_gate") is None or row.get("independent_valid") is None:
        return None
    return int(row["internal_gate"] is True and row["independent_valid"] is False)


def _summary(rows: list[dict]) -> dict:
    eligible = [row for row in rows if row.get("recovery_eligible", True)]
    attempts = [row for row in eligible if row.get("outcome") not in
                {"MISSING_INPUT", "ADAPTER_FAILURE", "CLEANUP_FAILURE"}]
    committed = [row for row in attempts if row.get("outcome") == "COMMITTED"]
    audited = [row for row in committed if _incorrect(row) is not None]
    classified = [row for row in attempts if _incorrect(row) is not None]
    incorrect = sum(_incorrect(row) for row in audited)
    latency_only = bool(rows) and all(row.get("scope") == "factory" for row in rows)
    return {
        "rows": len(rows), "eligible_recoveries": len(eligible),
        "attempts": len(attempts), "commits": len(committed),
        "audited_commits": len(audited),
        "classified_attempts": len(classified),
        "unknown_commit_audits": len(committed) - len(audited) if not latency_only else None,
        "incorrect_commits": None if latency_only else incorrect,
        "incorrect_per_attempt": incorrect / len(classified) if classified else None,
        "incorrect_per_commit": incorrect / len(audited) if audited else None,
        "missing_inputs": sum(row.get("outcome") == "MISSING_INPUT" for row in eligible),
        "adapter_failures": sum(row.get("outcome") == "ADAPTER_FAILURE" for row in rows),
        "abstentions": sum(row.get("outcome") == "ABSTENTION" for row in attempts),
        "invalid_translations": sum(row.get("outcome") == "TRANSLATION_FAILED" for row in attempts),
        "failed_solves": sum(row.get("outcome") in {"SOLVE_INFEASIBLE", "SOLVE_UNKNOWN"}
                             for row in attempts),
        "clarifications": sum(row.get("outcome") == "CLARIFICATION" for row in rows),
        "required_clarifications": sum(row.get("clarification_class") == "required" for row in rows),
        "unnecessary_clarifications": sum(row.get("clarification_class") == "unnecessary" for row in rows),
    }


def _match_key(row):
    return (row["underlying_case_id"], row["case_id"], row["trajectory_id"],
            row["repeat"], row.get("match_id", row.get("event_id")))


def _difference(new, old):
    return new - old if new is not None and old is not None else None


def _reference_match(row, reference):
    if row is reference:
        return "reference"
    if reference is None:
        return "no_reference"
    if row.get("clock_minute") != reference.get("clock_minute"):
        return "decision_clock_mismatch"
    if row.get("outcome") in {"MISSING_INPUT", "ADAPTER_FAILURE"} or reference.get("outcome") in {
            "MISSING_INPUT", "ADAPTER_FAILURE"}:
        return "unavailable"
    return "matched"


def _paired(attempts: list[dict]) -> list[dict]:
    grouped = defaultdict(dict)
    for row in attempts:
        if row.get("outcome") != "CLEANUP_FAILURE":
            grouped[(*_match_key(row), row["evidence_enabled"])][row["policy"]] = row
    result = []
    for (underlying, case, trajectory, repeat, event, evidence), policies in sorted(grouped.items(), key=str):
        match_status = {policy: _reference_match(row, policies.get("structured"))
                        for policy, row in policies.items()}
        metrics = {name: {policy: value.get(name) for policy, value in sorted(policies.items())}
                   for name in ("weighted_tardiness", "deferred_count", "operations_moved",
                                "time_to_commit_seconds", "wall_seconds")}
        metrics["incorrect_commit"] = {
            policy: _incorrect(row) for policy, row in sorted(policies.items())
        }
        differences = {
            name: {policy: (_difference(value, values.get("structured"))
                            if match_status[policy] in {"reference", "matched"} else None)
                   for policy, value in values.items()}
            for name, values in metrics.items()
        }
        result.append({"underlying_case_id": underlying, "case_id": case,
                       "trajectory_id": trajectory, "repeat": repeat,
                       "event_id": event, "evidence_enabled": evidence,
                       "match_status": match_status,
                       "clock_minutes": {policy: row.get("clock_minute") for policy, row in policies.items()},
                       "outcomes": {policy: value.get("outcome") for policy, value in policies.items()},
                       "metrics": metrics, "differences_vs_structured": differences})
    return result


def _evidence_pairs(attempts):
    grouped = defaultdict(dict)
    for row in attempts:
        if row.get("outcome") != "CLEANUP_FAILURE":
            grouped[(*_match_key(row), row["policy"])][row["evidence_enabled"]] = row
    result = []
    for (underlying, case, trajectory, repeat, event, policy), modes in sorted(grouped.items(), key=str):
        if modes.keys() != {False, True}:
            continue
        off, on = modes[False], modes[True]
        off_error, on_error = _incorrect(off), _incorrect(on)
        if (off_error is None or on_error is None
                or off.get("clock_minute") != on.get("clock_minute")):
            continue
        effects = {
            "incorrect_commits_prevented": int(off_error and not on_error),
            "new_incorrect_commits": int(on_error and not off_error),
            "new_clarifications": int(on.get("outcome") == "CLARIFICATION"
                                      and off.get("outcome") != "CLARIFICATION"),
            "lost_productive_minutes": _difference(off.get("productive_minutes"),
                                                  on.get("productive_minutes")),
            "extra_latency_seconds": _difference(on.get("wall_seconds"), off.get("wall_seconds")),
        }
        result.append({"underlying_case_id": underlying, "case_id": case,
                       "trajectory_id": trajectory, "repeat": repeat, "event_id": event,
                       "policy": policy, "differences": {name: {policy: value}
                                                          for name, value in effects.items()}})
    return result


def _cluster_estimates(pairs, field, seed):
    """Weight underlying cases equally, bootstrapping only those independent units."""
    grouped = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for pair in pairs:
        for metric, differences in pair[field].items():
            for policy, value in differences.items():
                if value is not None:
                    key = (metric, policy, pair.get("evidence_enabled"))
                    grouped[key][pair["underlying_case_id"]][pair["event_id"]].append(value)
    estimates = []
    rng = random.Random(seed)
    for (metric, policy, evidence), cases in sorted(grouped.items(), key=str):
        means = {case: statistics.mean(statistics.mean(rows) for rows in by_event.values())
                 for case, by_event in sorted(cases.items())}
        values = list(means.values())
        draws = (sorted(statistics.mean(rng.choices(values, k=len(values))) for _ in range(2000))
                 if len(values) > 1 else [])
        estimates.append({
            "metric": metric, "policy": policy, "evidence_enabled": evidence,
            "case_means": means, "case_count": len(values), "mean_difference": statistics.mean(values),
            "bootstrap_95": [_nearest_rank(draws, .025), _nearest_rank(draws, .975)] if draws else None,
        })
    return estimates


def _write_latency(path: Path, attempts: list[dict], client_mode: str) -> None:
    def formatted(value):
        return "" if value is None else f"{value:.6f}"

    samples = defaultdict(list)
    wall = defaultdict(list)
    stage_totals = defaultdict(list)
    for row in attempts:
        if not row.get("recovery_eligible", True):
            continue
        per_run = defaultdict(list)
        timings = row.get("node_timings") or {}
        if isinstance(timings, list):
            for visit in timings:
                if visit.get("started_at") is not None and visit.get("ended_at") is not None:
                    per_run[visit["node"]].append(float(visit["ended_at"]) - float(visit["started_at"]))
        else:
            for node, timing in timings.items():
                if timing is not None:
                    per_run[node].append(float(timing))
        event = row.get("event_id", "")
        for dimension in ("", event) if event else ("",):
            key = (row["policy"], dimension, row["evidence_enabled"])
            if row.get("wall_seconds") is not None:
                wall[key].append(float(row["wall_seconds"]))
            for node, visits in per_run.items():
                samples[(*key, node)].extend(visits)
                stage_totals[(*key, node)].append(sum(visits))
    with path.open("w", newline="") as stream:
        if client_mode == "live":
            stream.write("# client_mode=live\n")
        writer = csv.DictWriter(stream, fieldnames=(
            "policy", "event_id", "aggregation", "evidence_enabled", "client_mode", "stage", "runs", "visits",
            "wall_median_seconds", "wall_p95_seconds", "visit_median_seconds", "visit_p95_seconds",
            "run_stage_median_seconds", "run_stage_p95_seconds"))
        writer.writeheader()
        keys = {(*key, "wall") for key in wall} | set(samples)
        for policy, event, evidence, stage in sorted(keys):
            key = (policy, event, evidence, stage)
            visits = samples.get(key, [])
            runs = stage_totals.get(key, [])
            walls = wall.get((policy, event, evidence), []) if stage == "wall" else []
            writer.writerow({
                "policy": policy, "event_id": event,
                "evidence_enabled": evidence, "client_mode": client_mode,
                "aggregation": "event" if event else "all_events",
                "stage": "instance" if stage == "wall" else stage,
                "runs": len(runs or walls), "visits": len(visits),
                "wall_median_seconds": formatted(statistics.median(walls) if walls else None),
                "wall_p95_seconds": formatted(_nearest_rank(walls, .95)),
                "visit_median_seconds": formatted(statistics.median(visits) if visits else None),
                "visit_p95_seconds": formatted(_nearest_rank(visits, .95)),
                "run_stage_median_seconds": formatted(statistics.median(runs) if runs else None),
                "run_stage_p95_seconds": formatted(_nearest_rank(runs, .95)),
            })
