"""Summarize the paired replay and regenerate its manuscript tables."""
from __future__ import annotations

from collections import Counter
import gzip
import json
from pathlib import Path
import sys

import numpy as np

from docs.paper.study import POLICIES, SEED

DISPLAY = {
    "current": "Current narrative path",
    "clock": "Clock only",
    "evidence": "Evidence only",
    "both": "Evidence + clock",
    "rules": "Deterministic evidence + clock",
    "reference": "Structured reference + clock",
}
BUDGETS_MS = [25, 50, 100, 200, 500, 1000, 2000, 5000, 10000]


def coherent(trial):
    return trial["committed"] and not trial["inconsistent"]


def percentiles(timings):
    return [round(float(x), 1) for x in np.percentile(timings, (50, 95))] if timings else None


def describe(trials):
    successful = [trial for trial in trials if trial["committed"]]
    return {
        "attempts": len(trials),
        "reference_consistent": sum(coherent(trial) for trial in trials),
        "inconsistent": sum(trial["inconsistent"] for trial in trials),
        "committed": len(successful),
        "unresolved": len(trials) - len(successful),
        "misbound": sum(trial["misbound"] for trial in trials),
        "outage_overlap": sum(bool(trial["audit"]["outage_conflicts"]) for trial in successful),
        "preclock": sum(bool(trial["audit"]["preclock_starts"]) for trial in successful),
        "inherited_outage_overlap": sum(bool(trial["audit"]["frozen_outage_conflicts"])
                                        for trial in successful),
        "retained_baseline_overlap": sum(bool(trial["retained_outage_exposure"]) for trial in trials),
        "statuses": dict(sorted(Counter(trial["status"] for trial in trials).items())),
        "solver_statuses": dict(sorted(Counter(
            trial["solver_status"] for trial in trials if trial["solver_status"] is not None
        ).items())),
        "deferrals": dict(sorted(Counter(
            trial["evidence"] for trial in trials if trial["status"] == "DEFERRED"
        ).items())),
        "elapsed_p50_p95_ms": percentiles([trial["elapsed_ms"] for trial in trials]),
        "committed_p50_p95_ms": percentiles([trial["elapsed_ms"] for trial in successful]),
        "consistent_by_budget": [
            sum(coherent(trial) and trial["elapsed_ms"] <= budget for trial in trials)
            for budget in BUDGETS_MS
        ],
    }


def paired_cluster_interval(index, cases, arm, measure, reference="current"):
    """Percentile bootstrap of the paired risk difference, resampling shops."""
    shops = sorted({case["shop"] for case in cases})
    differences = []
    counts = []
    for shop in shops:
        matched = [case["id"] for case in cases if case["shop"] == shop]
        differences.append(sum(
            int(measure(index[key, arm])) - int(measure(index[key, reference]))
            for key in matched
        ))
        counts.append(len(matched))
    rng = np.random.default_rng(SEED)
    draws = rng.integers(0, len(shops), size=(10_000, len(shops)))
    distribution = np.array(differences)[draws].sum(axis=1) / np.array(counts)[draws].sum(axis=1)
    lower, upper = np.percentile(distribution, (2.5, 97.5))
    return [round(float(value) * 100, 1)
            for value in (sum(differences) / sum(counts), lower, upper)]


def compare_schedules(index, cases, before, after):
    matched = [
        (index[case["id"], before], index[case["id"], after])
        for case in cases
        if index[case["id"], before]["committed"] and index[case["id"], after]["committed"]
    ]
    if not matched:
        return {"paired_commits": 0}
    differences = {
        "makespan": [b["makespan"] - a["makespan"] for a, b in matched],
        "machine_changes": [b["schedule_change"]["machine_changes"] -
                            a["schedule_change"]["machine_changes"] for a, b in matched],
        "total_start_shift_minutes": [b["schedule_change"]["total_start_shift_minutes"] -
                                      a["schedule_change"]["total_start_shift_minutes"]
                                      for a, b in matched],
        "total_tardiness": [b["schedule_change"]["total_tardiness"] -
                            a["schedule_change"]["total_tardiness"] for a, b in matched
                            if a["schedule_change"]["jobs_with_deadlines"] > 0],
    }
    return {
        "paired_commits": len(matched),
        "identical_entries": sum(a["entries"] == b["entries"] for a, b in matched),
        "deltas": {
            metric: {"n": len(values), "median": float(np.median(values)),
                     "min": min(values), "max": max(values)}
            for metric, values in differences.items() if values
        },
    }


def summarize(data):
    cases = data["cases"]
    trials = data["trials"]
    index = {(trial["case"], trial["policy"]): trial for trial in trials}
    case_ids = {case["id"] for case in cases}
    if len(index) != len(trials) or set(index) != {(case, policy) for case in case_ids
                                                 for policy in POLICIES}:
        raise ValueError("Each case must contain exactly one trial for each policy")
    for trial in trials:
        if trial["committed"] and (trial["gate_passed"], trial["verify_passed"]) != (True, True):
            raise ValueError(f"Committed trial lacks checks: {trial['case']}, {trial['policy']}")
    arms = {policy: describe([index[case["id"], policy] for case in cases]) for policy in POLICIES}
    conditions = {}
    for condition in sorted({case["condition"] for case in cases}):
        selected = [case for case in cases if case["condition"] == condition]
        conditions[condition] = {
            policy: describe([index[case["id"], policy] for case in selected]) for policy in POLICIES
        }
    families = {}
    for family, selected in (
        ("generated", [case for case in cases if case["shop"].startswith("s")]),
        ("brandimarte", [case for case in cases if case["shop"].startswith("mk")]),
    ):
        if selected:
            families[family] = {
                policy: describe([index[case["id"], policy] for case in selected])
                for policy in POLICIES
            }
    effects = {
        policy: {
            "inconsistent_pp": paired_cluster_interval(index, cases, policy, lambda row: row["inconsistent"]),
            "reference_consistent_pp": paired_cluster_interval(index, cases, policy, coherent),
        }
        for policy in ("clock", "evidence", "both")
    }
    return {
        "attempts_per_arm": len(cases), "total_trials": len(trials),
        "shops": [{
            "name": shop["label"], "jobs": len(shop["deadlines"]), "machines": len(shop["machines"]),
            "operations": len(shop["baseline"]["entries"]), "baseline": shop["baseline"]["makespan"],
            "baseline_status": shop["baseline_status"],
        } for shop in data["shops"]],
        "budgets_ms": BUDGETS_MS, "arms": arms, "conditions": conditions, "families": families,
        "effects_vs_current": effects,
        "evidence_vs_both": compare_schedules(index, cases, "evidence", "both"),
        "both_vs_rules": compare_schedules(index, cases, "both", "rules"),
    }


def write_tables(summary, path):
    path.mkdir(exist_ok=True, parents=True)
    primary = []
    diagnostics = []
    for policy, result in summary["arms"].items():
        primary.append(" & ".join(map(str, [
            DISPLAY[policy], result["reference_consistent"], result["inconsistent"],
            result["unresolved"], result["misbound"], result["outage_overlap"], result["preclock"],
        ])) + r" \\")
        timings = result["committed_p50_p95_ms"]
        median, tail = [f"{value:.1f}" for value in timings] if timings else ["--", "--"]
        diagnostics.append(" & ".join(map(str, [
            DISPLAY[policy], result["committed"], result["inherited_outage_overlap"],
            result["retained_baseline_overlap"], median, tail,
        ])) + r" \\")
    shop_rows = [
        " & ".join(map(str, [row["name"].upper(), row["jobs"], row["machines"],
                             row["operations"], row["baseline"], row["baseline_status"]])) + r" \\"
        for row in summary["shops"]
    ]
    for name, rows in (("study-outcomes", primary), ("study-diagnostics", diagnostics),
                       ("study-shops", shop_rows)):
        (path / f"{name}.tex").write_text("% Generated by summarize_study.py\n"
                                         + "\n".join(rows) + "\n\\hline\n")


def main(source, output):
    source, output = Path(source), Path(output)
    with (gzip.open(source, "rt") if source.suffix == ".gz" else source.open()) as stream:
        summary = summarize(json.load(stream))
    (output / "study_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    write_tables(summary, output / "tables")
    for arm, result in summary["arms"].items():
        print(arm, result["reference_consistent"], result["inconsistent"], result["unresolved"])


if __name__ == "__main__":
    main(*sys.argv[1:])
