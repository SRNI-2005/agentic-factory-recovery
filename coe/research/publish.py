"""Assemble publication tables from saved Phase 3–5 artifacts only."""
import csv
import hashlib
import json
import math
import platform
import statistics
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path


_SOLVER_COLUMNS = ["engine", "p_or_null", "seconds_build", "seconds_optimize",
                   "seconds_sample_or_solve", "feasible_rate", "makespan",
                   "weighted_tardiness", "cp_sat_gap_tardiness",
                   "cp_sat_relative_makespan", "optimizer_status"]
_LATENCY_COLUMNS = ["scope", "stage", "median_seconds", "p95_seconds", "observations"]


def _read(path: Path) -> tuple[dict, bytes]:
    raw = path.read_bytes()
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid JSON artifact {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"artifact must be a JSON object: {path}")
    return value, raw


def _hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _scope_name(scope) -> str:
    if isinstance(scope, dict):
        return ",".join(sorted(scope))
    if isinstance(scope, list):
        return ",".join(sorted(str(item) for item in scope))
    return str(scope)


def _finite(value, label):
    _require(isinstance(value, (int, float)) and math.isfinite(value), f"invalid {label}")
    return value


def _fidelity_rows(report: dict) -> list[dict]:
    _require("translation" in report and "strategy" in report,
             "fidelity artifact needs translation and strategy sections")
    tr, st = report["translation"], report["strategy"]
    rows = []
    for kind, metrics in sorted(tr.get("per_kind", {}).items()):
        rows.append({"metric": "exact_match_rate", "scope": kind,
                     "value": _finite(metrics["exact_match_rate"], "fidelity rate"),
                     "measured": True, "excluded_baseline_infeasible": ""})
        rows.append({"metric": "corpus_pass_rate", "scope": kind,
                     "value": _finite(metrics["corpus_pass_rate"], "fidelity rate"),
                     "measured": True, "excluded_baseline_infeasible": ""})
    for metric, value in sorted(tr.get("aggregate", {}).items()):
        rows.append({"metric": metric, "scope": "aggregate",
                     "value": _finite(value, "fidelity rate"), "measured": True,
                     "excluded_baseline_infeasible": ""})
    for metric in ("validity_rate", "non_degradation_rate"):
        measured = bool(st.get("measured")) if metric == "non_degradation_rate" else True
        rows.append({"metric": metric, "scope": "strategy",
                     "value": _finite(st[metric], "strategy rate") if measured else None,
                     "measured": measured,
                     "excluded_baseline_infeasible": st.get("baseline_infeasible", 0) if metric == "non_degradation_rate" else ""})
    return rows


def _quantum_rows(quantum: dict, fixture_path: Path) -> tuple[list[dict], dict]:
    results, timings = quantum.get("results", {}), quantum.get("timings", {})
    fixture = results.get("fixture", {})
    reference = results.get("reference", {})
    _require(fixture.get("fixture_id") == "coe-research-v1", "unexpected Phase 4 fixture identity")
    expected_hash = hashlib.sha256(fixture_path.read_bytes()).hexdigest()
    _require(fixture.get("fixture_sha256") == expected_hash,
             "Phase 4 fixture SHA-256 does not match the versioned fixture")
    _require(reference.get("status") == "OPTIMAL", "Phase 4 CP-SAT reference must be OPTIMAL")
    depths, depth_times = results.get("depths"), timings.get("depths")
    _require(isinstance(depths, list) and isinstance(depth_times, list), "missing Phase 4 depth rows")
    def indexed(rows, label):
        out = {}
        for row in rows:
            p = row.get("p")
            _require(isinstance(p, int) and p not in out, f"missing or duplicate {label} depth")
            out[p] = row
        return out
    result_map, timing_map = indexed(depths, "result"), indexed(depth_times, "timing")
    _require(bool(result_map), "Phase 4 has no depth rows")
    _require(result_map.keys() == timing_map.keys(), "Phase 4 result/timing depths do not match")
    max_p = results.get("settings", {}).get("max_p")
    if max_p is not None:
        _require(set(result_map) == set(range(1, max_p + 1)), "Phase 4 depth rows are incomplete")
    base_t, base_m = reference["weighted_tardiness"], reference["makespan"]
    _require(base_t > 0 and base_m > 0, "invalid CP-SAT reference metrics")
    rows = [{"engine": "CP-SAT", "p_or_null": "", "seconds_build": "",
             "seconds_optimize": "", "seconds_sample_or_solve": _finite(timings["cp_sat_seconds"], "CP-SAT seconds"),
             "feasible_rate": 1.0, "makespan": base_m, "weighted_tardiness": base_t,
             "cp_sat_gap_tardiness": 0, "cp_sat_relative_makespan": 0,
             "optimizer_status": reference["status"]}]
    for p in sorted(result_map):
        r, t = result_map[p], timing_map[p]
        rate = _finite(r["feasible_rate"], "feasible rate")
        wt, mk = (r.get("decoded_tardiness"), r.get("decoded_makespan")) if rate > 0 else (None, None)
        rows.append({"engine": "QAOA", "p_or_null": p,
                     "seconds_build": _finite(t["build_seconds"], "build seconds"),
                     "seconds_optimize": _finite(t["optimize_seconds"], "optimizer seconds"),
                     "seconds_sample_or_solve": _finite(t["sample_seconds"], "sampling seconds"),
                     "feasible_rate": rate, "makespan": mk, "weighted_tardiness": wt,
                     "cp_sat_gap_tardiness": (wt - base_t) / base_t if wt is not None else None,
                     "cp_sat_relative_makespan": (mk - base_m) / base_m if mk is not None else None,
                     "optimizer_status": r["optimizer_status"]})
    return rows, {"shared_build_calibration_seconds": timings.get("shared_build_calibration_seconds"),
                  "cp_sat_seconds": timings["cp_sat_seconds"], "fixture": fixture}


def _latency_rows(replays: list[tuple[str, dict]]) -> list[dict]:
    grouped: dict[tuple[str, str], list[float]] = {}
    for scope, replay in replays:
        scope = _scope_name(scope)
        attempts = replay.get("attempts")
        _require(isinstance(attempts, list), f"replay {scope} missing attempts")
        for attempt in attempts:
            for timing in attempt.get("node_timings", []):
                start, end = timing.get("started_at"), timing.get("ended_at")
                if isinstance(start, (int, float)) and isinstance(end, (int, float)) and end >= start:
                    grouped.setdefault((scope, timing["node"]), []).append(end - start)
            if isinstance(attempt.get("wall_seconds"), (int, float)):
                grouped.setdefault((scope, "end_to_end"), []).append(attempt["wall_seconds"])
    rows = []
    for (scope, stage), values in sorted(grouped.items()):
        ordered = sorted(values)
        rows.append({"scope": scope, "stage": stage, "median_seconds": statistics.median(ordered),
                     "p95_seconds": ordered[math.ceil(.95 * len(ordered)) - 1], "observations": len(values)})
    return rows


def publish(*, replay: Path, fidelity: Path, quantum: Path, output: Path,
            clarification: Path | None = None, repair: Path | None = None) -> Path:
    """Validate every saved input, then atomically replace publication tables."""
    paths = {"fidelity": Path(fidelity), "quantum": Path(quantum)}
    if isinstance(replay, (list, tuple)):
        replays = [(Path(p).stem, Path(p)) for p in replay]
    else:
        replays = [(Path(replay).stem, Path(replay))]
    loaded = {name: _read(path) for name, path in paths.items()}
    replay_data = [(scope, path, *_read(path)) for scope, path in replays]
    optional = {}
    for name, path in (("clarification", clarification), ("repair", repair)):
        if path is not None:
            optional[name] = (Path(path), *_read(Path(path)))
    fidelity_data, quantum_data = loaded["fidelity"][0], loaded["quantum"][0]
    fixture_path = Path("tests/fixtures/quantum/micro_instance.json")
    solver_rows, reference_info = _quantum_rows(quantum_data, fixture_path)
    fidelity_rows = _fidelity_rows(fidelity_data)
    latency_rows = _latency_rows([(d.get("scope", scope), d) for scope, _, d, _ in replay_data])
    outputs = {"solver_comparison.csv": ( _SOLVER_COLUMNS, solver_rows),
               "fidelity_metrics.csv": (["metric", "scope", "value", "measured", "excluded_baseline_infeasible"], fidelity_rows),
               "latency_by_stage.csv": (_LATENCY_COLUMNS, latency_rows)}
    study_rows = []
    for scope, _, d, _ in replay_data:
        source_scope = d.get("scope", scope)
        is_authored = ("authored" in source_scope if isinstance(source_scope, dict)
                       else source_scope == "authored")
        if is_authored:
            for row in d.get("attempts", []):
                study_rows.append({"scope": _scope_name(source_scope), **{k: row.get(k) for k in (
                    "case_id", "underlying_case_id", "policy", "evidence_enabled", "outcome",
                    "committed", "internal_gate", "independent_valid", "solver_status",
                    "llm_calls", "time_to_commit_seconds", "weighted_tardiness")}})
    if study_rows:
        outputs["interpretation_recovery.csv"] = (list(study_rows[0]), study_rows)
    for name, title in (("clarification", "clarification_deadlines.csv"), ("repair", "quantum_repair_comparison.csv")):
        if name in optional:
            data = optional[name][1]
            rows = data.get("rows", data.get("results"))
            _require(isinstance(rows, list), f"{name} artifact missing rows")
            columns = sorted({key for row in rows for key in row})
            outputs[title] = (columns, sorted(rows, key=lambda row: json.dumps(row, sort_keys=True)))
    # Do not touch output until every input and derived table has validated.
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    manifest_inputs = {}
    for name, path in paths.items():
        data, raw = loaded[name]
        manifest_inputs[name] = {"path": str(path), "sha256": _hash(raw),
                                 "provenance": data.get("fixture_provenance"),
                                 "source_timestamp": (data.get("environment", {}).get("timestamp_utc") or
                                                      data.get("created_at") or data.get("generated_at") or
                                                      datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat())}
    manifest_inputs["replays"] = [{"scope": data.get("scope", scope), "path": str(path), "sha256": _hash(raw),
                                   "settings": data.get("settings"),
                                   "source_timestamp": data.get("created_at") or
                                   datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()}
                                  for scope, path, data, raw in replay_data]
    for name, (path, data, raw) in optional.items():
        manifest_inputs[name] = {"path": str(path), "sha256": _hash(raw),
                                 "source_timestamp": data.get("created_at") or
                                 datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()}
    packages = {}
    for package in ("ortools", "langgraph", "sqlalchemy", "qiskit", "qiskit-aer"):
        try: packages[package] = version(package)
        except PackageNotFoundError: packages[package] = None
    replay_commands = []
    replay_names = []
    for index, (scope, _, data, _) in enumerate(replay_data):
        scope_data = data.get("scope", scope)
        scope_name = next(iter(scope_data), scope) if isinstance(scope_data, dict) else str(scope_data)
        corpus = "data/corpus/phase5-v1" if scope_name == "authored" else "data/corpus/fidelity-seed42"
        settings = data.get("settings", {})
        output_name = f"recovery_replay_{scope_name}.json"
        replay_names.append(output_name)
        mode = settings.get("client_mode", "scripted")
        args = ["uv run python -m coe.cli benchmark e2e", "--corpus", corpus,
                "--repeats", str(settings.get("repeats", 1)), "--seed", str(settings.get("seed", 42)),
                "--client-mode", str(mode), "--output", output_name]
        if scope_name == "authored":
            args.extend(["--split", "evaluation", "--evidence-check",
                         "both" if len(settings.get("evidence_modes", [])) > 1 else "off"])
        else:
            args.extend(["--evidence-check", "off", "--case-limit", str(len(data.get("cases", [])))])
        replay_commands.append(" ".join(args))
    commands = ["docker compose up -d",
                "uv run python -m coe.cli db migrate",
                "uv run python -m coe.cli import mk01",
                "uv run python -m coe.cli scenario build --name factory_demo_01 --seed 42",
                "uv run python -m coe.cli solve baseline --instance factory_demo_01",
                "uv run python -m coe.cli benchmark fidelity --corpus data/corpus/fidelity-seed42 --seed 42",
                *replay_commands,
                "uv run --locked --python 3.14 --group quantum python -m coe.cli quantum benchmark --fixture tests/fixtures/quantum/micro_instance.json --out quantum_benchmark.json"]
    if "clarification" in optional:
        commands.append("uv run python -m coe.cli benchmark clarification --corpus data/corpus/clarification-v1 --seed 42 --out clarification_study.json")
    if "repair" in optional:
        commands.append("uv run --locked --python 3.14 --group quantum python -m coe.cli quantum repair-benchmark --corpus data/corpus/phase5-repair-aer-v1 --seed 42 --out repair_study.json")
    publish_command = ["uv run python -m coe.cli benchmark publish"]
    for name in replay_names:
        publish_command.extend(["--replay", name])
    publish_command.extend(["--fidelity", "benchmark_report.json", "--quantum", "quantum_benchmark.json"])
    if "clarification" in optional:
        publish_command.extend(["--clarification", "clarification_study.json"])
    if "repair" in optional:
        publish_command.extend(["--repair", "repair_study.json"])
    publish_command.extend(["--out", "publication/"])
    commands.append(" ".join(publish_command))
    manifest = {"schema_version": 1, "inputs": manifest_inputs,
                "quantum_reference": reference_info,
                "seeds": {"quantum": quantum_data.get("results", {}).get("settings", {}).get("seed"),
                          "replays": [{"scope": d.get("scope", scope), "seed": d.get("settings", {}).get("seed")}
                                      for scope, _, d, _ in replay_data],
                          "clarification": optional.get("clarification", (None, {}))[1].get("seed")},
                "instance_checksums": {"replays": [{"scope": d.get("scope", scope),
                                                      "cases": d.get("cases", [])}
                                                    for scope, _, d, _ in replay_data]},
                "environment": {"host": platform.node(), "python": platform.python_version(), "packages": packages},
                "commands": commands,
                "result_boundaries": {"cp_sat_time": "single cp_sat_seconds observation; shared_build_calibration_seconds retained separately",
                                      "depths": "QAOA result and timing rows joined by p; zero-feasible metrics remain null",
                                      "fidelity": "strategy validity measured separately; non-degradation measured only when strategy.measured is true; baseline infeasible excluded count retained"}}
    if manifest_inputs["fidelity"].get("provenance"):
        manifest["evidence_notes"] = [manifest_inputs["fidelity"]["provenance"]]
    if any("authored" in d.get("scope", {}) if isinstance(d.get("scope"), dict)
           else d.get("scope") == "authored" for _, _, d, _ in replay_data):
        manifest.setdefault("evidence_notes", []).append(
            "Saved Phase 5 A3 replay artifacts predate the final prompt-only commit and were not rerun against that change.")
    for filename, (columns, rows) in outputs.items():
        _csv(output / filename, columns, rows)
    (output / "manifest.json").write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n")
    return output
