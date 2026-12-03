"""Latency summaries shared by replay and saved-artifact publication."""
import statistics
from collections import defaultdict


LATENCY_COLUMNS = (
    "policy", "event_id", "aggregation", "evidence_enabled", "client_mode", "stage", "runs", "visits",
    "wall_median_seconds", "wall_p95_seconds", "visit_median_seconds", "visit_p95_seconds",
    "run_stage_median_seconds", "run_stage_p95_seconds",
)


def nearest_rank(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, int((percentile * len(ordered) + .999999)) - 1)]


def latency_rows(attempts: list[dict], client_mode: str):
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
    keys = {(*key, "wall") for key in wall} | set(samples)
    for policy, event, evidence, stage in sorted(keys):
        key = (policy, event, evidence, stage)
        visits = samples.get(key, [])
        runs = stage_totals.get(key, [])
        walls = wall.get((policy, event, evidence), []) if stage == "wall" else []
        yield {
            "policy": policy, "event_id": event,
            "evidence_enabled": evidence, "client_mode": client_mode,
            "aggregation": "event" if event else "all_events",
            "stage": "instance" if stage == "wall" else stage,
            "runs": len(runs or walls), "visits": len(visits),
            "wall_median_seconds": formatted(statistics.median(walls) if walls else None),
            "wall_p95_seconds": formatted(nearest_rank(walls, .95)),
            "visit_median_seconds": formatted(statistics.median(visits) if visits else None),
            "visit_p95_seconds": formatted(nearest_rank(visits, .95)),
            "run_stage_median_seconds": formatted(statistics.median(runs) if runs else None),
            "run_stage_p95_seconds": formatted(nearest_rank(runs, .95)),
        }
