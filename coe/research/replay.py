"""Paired replay orchestration; database execution is supplied by an adapter."""

from __future__ import annotations

import csv
import hashlib
import json
import statistics
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from .replay_db import DatabaseReplayAdapter

POLICIES = ("structured", "deterministic_text", "llm_translation", "full_llm")


class ReplayAdapter(Protocol):
    def run_trajectory(self, case, *, policy: str, repeat: int, seed: int,
                       evidence_enabled: bool) -> Sequence[dict]: ...


def _stable_seed(seed: int, case_id: str, repeat: int) -> int:
    digest = hashlib.sha256(f"{seed}:{case_id}:{repeat}".encode()).digest()
    return int.from_bytes(digest[:4], "big")


def _nearest_rank(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, int((percentile * len(ordered) + .999999)) - 1)]


def run_replay(cases, *, repeats: int, seed: int, client_mode: str,
               output: Path, adapter: ReplayAdapter,
               policies: Sequence[str] = POLICIES,
               evidence_enabled: bool = False,
               evidence_modes: Sequence[bool] | None = None) -> Path:
    """Run paired trajectories and retain one record for every attempted step."""
    if repeats < 1:
        raise ValueError("repeats must be positive")
    if client_mode not in {"scripted", "live"}:
        raise ValueError("client_mode must be scripted or live")
    if client_mode == "live" and not getattr(adapter, "supports_live", False):
        raise ValueError("live mode requires an adapter with a configured live client")
    if set(policies) - set(POLICIES):
        raise ValueError("unknown replay policy")
    modes = tuple(evidence_modes) if evidence_modes is not None else (evidence_enabled,)
    if not modes or any(type(mode) is not bool for mode in modes):
        raise ValueError("evidence_modes must contain booleans")

    attempts = []
    for case in cases:
        case_id = case.case_id if hasattr(case, "case_id") else case["case_id"]
        underlying = (case.underlying_case_id if hasattr(case, "underlying_case_id")
                     else case.get("underlying_case_id", case_id))
        for repeat in range(repeats):
            for policy in policies:
                replay_seed = _stable_seed(seed, case_id, repeat)
                for evidence_mode in modes:
                    try:
                        rows = adapter.run_trajectory(
                            case, policy=policy, repeat=repeat, seed=replay_seed,
                            evidence_enabled=evidence_mode)
                    except Exception as exc:
                        rows = [{"outcome": "ADAPTER_FAILURE",
                                 "error": f"{type(exc).__name__}: {exc}"}]
                    for index, result in enumerate(rows):
                        row = dict(result)
                        event_id = row.get("event_id", str(index))
                        row.update({
                            "attempt_id": hashlib.sha256(
                                f"{case_id}:{repeat}:{policy}:{evidence_mode}:{event_id}:{row.get('variant_id')}".encode()
                            ).hexdigest()[:20],
                            "case_id": case_id, "underlying_case_id": underlying,
                            "repeat": repeat, "policy": policy,
                            "seed": replay_seed, "client_mode": client_mode,
                            "evidence_enabled": evidence_mode,
                        })
                        row.setdefault("node_timings", {})
                        attempts.append(row)

    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    document = {
        "schema_version": 1,
        "settings": {"repeats": repeats, "seed": seed,
                      "client_mode": client_mode, "policies": list(policies),
                      "evidence_modes": list(modes)},
        "attempts": attempts,
        "summary": _summary(attempts),
        "summary_by_evidence": {str(mode): _summary(
            [row for row in attempts if row["evidence_enabled"] is mode])
            for mode in modes},
        "paired": _paired(attempts),
    }
    output.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n")
    _write_latency(output.with_name("latency_by_stage.csv"), attempts)
    return output


def _summary(attempts: list[dict]) -> dict:
    committed = [row for row in attempts if row.get("outcome") == "COMMITTED"]
    incorrect = [row for row in committed if row.get("internal_gate") is True
                 and row.get("independent_valid") is False]
    return {
        "attempts": len(attempts), "commits": len(committed),
        "incorrect_commits": len(incorrect),
        "incorrect_per_attempt": len(incorrect) / len(attempts) if attempts else None,
        "incorrect_per_commit": len(incorrect) / len(committed) if committed else None,
        "failed_solves": sum(row.get("outcome") in {"SOLVE_INFEASIBLE", "SOLVE_UNKNOWN"}
                              for row in attempts),
        "clarifications": sum(row.get("outcome") == "CLARIFICATION" for row in attempts),
    }


def _paired(attempts: list[dict]) -> list[dict]:
    grouped = defaultdict(dict)
    for row in attempts:
        grouped[(row["underlying_case_id"], row["repeat"], row.get("event_id"),
                 row["evidence_enabled"])][row["policy"]] = row
    result = []
    for (case_id, repeat, event_id, evidence_enabled), policies in sorted(grouped.items(), key=str):
        metrics = {name: {policy: value.get(name) for policy, value in sorted(policies.items())}
                   for name in ("weighted_tardiness", "deferred_count",
                                "operations_moved", "wall_seconds")}
        reference = policies.get("structured", {})
        differences = {
            name: {policy: (value.get(name) - reference.get(name)
                            if value.get(name) is not None
                            and reference.get(name) is not None else None)
                   for policy, value in sorted(policies.items())}
            for name in metrics
        }
        result.append({"underlying_case_id": case_id, "repeat": repeat,
                       "event_id": event_id, "evidence_enabled": evidence_enabled,
                       "outcomes": {key: value.get("outcome")
                                    for key, value in sorted(policies.items())},
                       "metrics": metrics, "differences_vs_structured": differences})
    return result


def _write_latency(path: Path, attempts: list[dict]) -> None:
    def formatted(value):
        return "" if value is None else f"{value:.6f}"

    samples = defaultdict(list)
    wall = defaultdict(list)
    for row in attempts:
        key = (row["policy"], row.get("event_id", ""), row["evidence_enabled"])
        if row.get("wall_seconds") is not None:
            wall[key].append(float(row["wall_seconds"]))
        timings = row.get("node_timings") or {}
        if isinstance(timings, list):
            for visit in timings:
                if visit.get("started_at") is not None and visit.get("ended_at") is not None:
                    samples[(key[0], key[1], key[2], visit["node"])].append(
                        float(visit["ended_at"]) - float(visit["started_at"]))
        else:
            for node, timing in timings.items():
                if timing is not None:
                    samples[(key[0], key[1], key[2], node)].append(float(timing))
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=(
            "policy", "event_id", "evidence_enabled", "stage", "visits", "wall_median_seconds",
            "wall_p95_seconds", "visit_median_seconds", "visit_p95_seconds"))
        writer.writeheader()
        keys = {(policy, event, evidence, "wall") for policy, event, evidence in wall}
        keys |= set(samples)
        for policy, event, evidence, stage in sorted(keys):
            visits = samples.get((policy, event, evidence, stage), []) if stage != "wall" else []
            walls = wall.get((policy, event, evidence), []) if stage == "wall" else []
            writer.writerow({
                "policy": policy, "event_id": event,
                "evidence_enabled": evidence,
                "stage": "instance" if stage == "wall" else stage,
                "visits": len(visits),
                "wall_median_seconds": formatted(statistics.median(walls) if walls else None),
                "wall_p95_seconds": formatted(_nearest_rank(walls, .95)),
                "visit_median_seconds": formatted(statistics.median(visits) if visits else None),
                "visit_p95_seconds": formatted(_nearest_rank(visits, .95)),
            })
