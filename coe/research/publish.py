"""Assemble publication tables from saved Phase 3–5 artifacts only."""
import csv
import hashlib
import json
import io
import math
import re
import shlex
from contextlib import contextmanager
from tempfile import TemporaryDirectory
from pathlib import Path

from coe.quantum.report_format import SCHEMA_VERSION, determinism_hash

from .replay_latency import LATENCY_COLUMNS, latency_rows


_SOLVER_COLUMNS = ["engine", "p_or_null", "seconds_build", "seconds_optimize",
                   "seconds_sample_or_solve", "feasible_rate", "makespan",
                   "weighted_tardiness", "cp_sat_gap_tardiness",
                   "cp_sat_relative_makespan", "optimizer_status"]


def _read(path: Path) -> tuple[dict, bytes]:
    try:
        raw = path.read_bytes()
        value = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid JSON artifact {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"artifact must be a JSON object: {path}")
    return value, raw


def _hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _json(value) -> str:
    return json.dumps(value, sort_keys=True, allow_nan=False)


def _csv(columns, rows, *, live=False) -> str:
    stream = io.StringIO(newline="")
    if live:
        stream.write("# client_mode=live\n")
    writer = csv.DictWriter(stream, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: _json(value) if isinstance(value, (list, dict)) else value
                         for key, value in row.items()})
    return stream.getvalue()


@contextmanager
def _validating(path: Path):
    try:
        yield
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
        raise ValueError(f"{path}: {exc}") from exc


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
    _require(type(value) in (int, float) and math.isfinite(value), f"invalid {label}")
    return value


def _fidelity_rows(report: dict) -> list[dict]:
    _require("translation" in report and "strategy" in report,
             "fidelity artifact needs translation and strategy sections")
    tr, st = report["translation"], report["strategy"]
    _require(type(st.get("measured")) is bool, "missing strategy measurement flag")
    _mapping(tr["per_kind"], "translation per_kind")
    _mapping(tr["aggregate"], "translation aggregate")
    rows = []
    for kind, metrics in sorted(tr["per_kind"].items()):
        rows.append({"metric": "exact_match_rate", "scope": kind,
                     "value": _finite(metrics["exact_match_rate"], "fidelity rate"),
                     "measured": True, "excluded_baseline_infeasible": ""})
        rows.append({"metric": "corpus_pass_rate", "scope": kind,
                     "value": _finite(metrics["corpus_pass_rate"], "fidelity rate"),
                     "measured": True, "excluded_baseline_infeasible": ""})
    for metric, value in sorted(tr["aggregate"].items()):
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
    schema = quantum.get("schema_version")
    _require(type(schema) is int and schema == SCHEMA_VERSION, "unsupported Phase 4 schema")
    results = _mapping(quantum.get("results"), "Phase 4 results")
    _require(quantum.get("determinism_hash") == determinism_hash(results),
             "Phase 4 determinism hash is missing or does not match canonical results")
    timings = _mapping(quantum.get("timings"), "Phase 4 timings")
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
            _require(type(p) is int and p > 0 and p not in out, f"missing or duplicate {label} depth")
            out[p] = row
        return out
    result_map, timing_map = indexed(depths, "result"), indexed(depth_times, "timing")
    _require(bool(result_map), "Phase 4 has no depth rows")
    _require(result_map.keys() == timing_map.keys(), "Phase 4 result/timing depths do not match")
    max_p = results.get("settings", {}).get("max_p")
    _require(type(max_p) is int and max_p == len(result_map) and max(result_map) == max_p,
             "Phase 4 depth rows are incomplete or max_p is invalid")
    base_t = _finite(reference["weighted_tardiness"], "reference weighted tardiness")
    base_m = _finite(reference["makespan"], "reference makespan")
    _require(base_t > 0 and base_m > 0, "invalid CP-SAT reference metrics")
    rows = [{"engine": "CP-SAT", "p_or_null": "", "seconds_build": "",
             "seconds_optimize": "", "seconds_sample_or_solve": _finite(timings["cp_sat_seconds"], "CP-SAT seconds"),
             "feasible_rate": 1.0, "makespan": base_m, "weighted_tardiness": base_t,
             "cp_sat_gap_tardiness": 0, "cp_sat_relative_makespan": 0,
             "optimizer_status": reference["status"]}]
    for p in sorted(result_map):
        r, t = result_map[p], timing_map[p]
        rate = _finite(r["feasible_rate"], "feasible rate")
        _require(0 <= rate <= 1, "feasible rate outside [0, 1]")
        wt = _finite(r.get("decoded_tardiness"), "decoded tardiness") if rate else None
        mk = _finite(r.get("decoded_makespan"), "decoded makespan") if rate else None
        if wt is not None:
            _require(wt >= base_t, "decoded tardiness is below the OPTIMAL reference")
        rows.append({"engine": "QAOA", "p_or_null": p,
                     "seconds_build": _finite(t["build_seconds"], "build seconds"),
                     "seconds_optimize": _finite(t["optimize_seconds"], "optimizer seconds"),
                     "seconds_sample_or_solve": _finite(t["sample_seconds"], "sampling seconds"),
                     "feasible_rate": rate, "makespan": mk, "weighted_tardiness": wt,
                     "cp_sat_gap_tardiness": (wt - base_t) / base_t if wt is not None else None,
                     "cp_sat_relative_makespan": (mk - base_m) / base_m if mk is not None else None,
                     "optimizer_status": r["optimizer_status"]})
    return rows, {"shared_build_calibration_seconds": _finite(timings.get("shared_build_calibration_seconds"),
                                                             "shared build/calibration seconds"),
                  "cp_sat_seconds": timings["cp_sat_seconds"], "fixture": fixture}


_INTERPRETATION_COLUMNS = (
    "scope", "source_sha256", "attempt_id", "case_id", "underlying_case_id", "trajectory_id",
    "repeat", "seed", "event_id", "match_id", "policy", "client_mode", "evidence_enabled",
    "clock_minute", "effective_minute", "recovery_eligible", "outcome", "clarification_class",
    "committed", "internal_gate", "independent_valid", "solver_status", "llm_calls",
    "time_to_commit_seconds", "hold_latency_seconds", "wall_seconds", "weighted_tardiness",
    "deferred_count", "deferred_operations", "operations_moved", "productive_minutes",
    "paired_match_status", "paired_differences_vs_structured", "evidence_pair_differences",
)
_OPTIONAL_TABLES = {"interpretation_recovery.csv", "clarification_deadlines.csv",
                    "quantum_repair_comparison.csv"}
_FIXTURE = "tests/fixtures/quantum/micro_instance.json"
# Seed-42 factory start observed in the clean-checkout rehearsal.
# Other saved factory starts retain their publication path and exact state identity.
_CANONICAL_FACTORY_START = {
    "source": "factory_demo_01",
    "scenario_seed": 42,
    "state_sha256": "ba2b3dd93eaa0fb67e6e0a0a0def315ab75bf37daae140c34b6a4fbcc91dfd47",
    "baseline_payload_sha256": "0cf3aaa2bba4323cbc6248cfc2d41b44fbd7852d208e161659e771b38b4bef14",
    "baseline_configuration": {
        "alpha": 1.0, "beta": 1.0, "time_limit_seconds": 120,
        "random_seed": 42, "num_search_workers": 1, "normalize_objectives": True,
        "deterministic_time_limit": 10.0,
    },
    "ortools": "9.15.6755",
}
_CLI = ("uv", "run", "--locked", "--python", "3.14", "python", "-m", "coe.cli")
_QUANTUM_CLI = ("uv", "run", "--locked", "--python", "3.14", "--group", "quantum",
                "python", "-m", "coe.cli", "quantum")


def _mapping(value, label) -> dict:
    _require(isinstance(value, dict), f"{label} must be an object")
    return value


def _records(value, label) -> list[dict]:
    _require(isinstance(value, list) and all(isinstance(row, dict) for row in value),
             f"{label} must be a list of objects")
    return value


def _index(rows, fields, label):
    result = {}
    for row in rows:
        key = tuple(row[field] for field in fields)
        _require(key not in result, f"duplicate {label} key {key}")
        result[key] = row
    return result


def _optional_rows(name, data):
    timings = _records(data["timings"], "timings")
    for timing in timings:
        for field, value in timing.items():
            if field.endswith("_seconds") and value is not None:
                _finite(value, field)
    if name == "clarification":
        _require(data.get("schema_version") == "clarification-study-v1", "unsupported clarification schema")
        fields = ("case_id", "reply_draw", "policy")
        results = _index(_records(data["rows"], "clarification rows"), fields, "result")
        by_key = _index(timings, fields, "timing")
        _require(results.keys() == by_key.keys(), "clarification result/timing keys do not match")
        for timing in by_key.values():
            _finite(timing["solve_seconds"], "solve_seconds")
        return [{**row, "solve_seconds": by_key[key]["solve_seconds"]} for key, row in results.items()]

    _require(type(data.get("schema_version")) is int and data["schema_version"] == 1,
             "unsupported repair schema")
    fields = ("case_id", "policy", "ceiling", "method", "seed", "depth")
    results = _index(_records(data["results"], "repair results"), fields, "result")
    references = {"full_reference": "full_cp_sat", "restricted_reference": "restricted_cp_sat"}
    row_timings, shared = [], []
    for timing in timings:
        kind = timing.get("kind")
        if kind in {"qubo_calibration", "qubo_encoding"}:
            shared.append(timing)
        elif kind in references:
            row_timings.append({"policy": "full_recovery", "ceiling": None, **timing,
                                "method": references[kind], "seed": None, "depth": None})
        else:
            _require(kind is None, f"unknown repair timing kind {kind}")
            row_timings.append(timing)
    by_key = _index(row_timings, fields, "timing")
    _require(by_key.keys() <= results.keys(), "repair timing key has no matching result")
    full_reference_keys = {(key[0], "full_recovery", None, "full_cp_sat", None, None)
                           for key in results}
    restricted_reference_keys = {(*key[:3], "restricted_cp_sat", None, None)
                                 for key in results if key[1] != "full_recovery"}
    for kind, keys in (("full_reference", full_reference_keys),
                       ("restricted_reference", restricted_reference_keys)):
        for key in sorted(keys, key=str):
            _require(key in by_key and by_key[key].get("kind") == kind, f"missing {kind} timing for {key}")
            _finite(by_key[key].get("solve_seconds"), f"{kind} solve_seconds")
    shared_by_key = _index(shared, ("case_id", "policy", "ceiling", "kind"), "shared timing")
    neighborhoods = {key[:3] for key in results}
    _require(all(key[:3] in neighborhoods for key in shared_by_key),
             "shared repair timing key has no matching neighborhood")
    return ([{**row, **by_key.get(key, {}), "record_type": "result"} for key, row in results.items()]
            + [{**row, "record_type": "shared_timing"} for row in shared])


def _input_info(path, data, raw, supplied):
    environment = data.get("environment")
    if "environment" in data:
        _mapping(environment, "environment")
    if environment is not None and "packages" in environment:
        _mapping(environment["packages"], "environment packages")
    settings = data.get("settings")
    if "settings" in data:
        _mapping(settings, "settings")
    provenance = data.get("provenance")
    if provenance is not None:
        _mapping(provenance, "provenance")
    digest = _hash(raw)
    return {
        "path": str(path), "sha256": digest, "schema_version": data.get("schema_version"),
        "source_timestamp": ((environment or {}).get("timestamp_utc") or data.get("created_at")
                             or data.get("generated_at")),
        "host": (environment or {}).get("host"), "environment": environment,
        "settings": settings, "provenance": provenance,
        "fixture_provenance": data.get("fixture_provenance"),
        "supplied_provenance": supplied.get(digest),
    }


def _policy_differences(comparison, field, policy):
    return {metric: values[policy] for metric, values in comparison.get(field, {}).items()
            if policy in values} or None


def _replay_tables(data, fallback_scope, source_sha256):
    settings = data.get("settings", {})
    source_scope = data.get("scope", fallback_scope)
    attempts = _records(data["attempts"], "attempts")
    case_fields = ("underlying_case_id", "case_id", "trajectory_id", "repeat")
    match_fields = (*case_fields, "event_id")
    paired = _index(_records(data.get("paired", []), "paired rows"),
                    (*match_fields, "evidence_enabled"), "paired comparison")
    evidence = _index(_records(data.get("evidence_pairs", []), "evidence pairs"),
                      (*match_fields, "policy"), "evidence comparison")
    by_scope_mode = {}
    study = []
    for row in attempts:
        scope = row.get("scope", _scope_name(source_scope))
        mode = row.get("client_mode", settings.get("client_mode"))
        _require(mode in (None, "scripted", "live"), "invalid replay client mode")
        _require(isinstance(row["policy"], str) and type(row["evidence_enabled"]) is bool,
                 "invalid replay policy or evidence mode")
        if row.get("wall_seconds") is not None:
            _finite(row["wall_seconds"], "wall_seconds")
        timing = row.get("node_timings")
        if isinstance(timing, list):
            for visit in _records(timing, "node_timings"):
                _require(isinstance(visit["node"], str), "invalid node")
                for endpoint in ("started_at", "ended_at"):
                    if visit.get(endpoint) is not None:
                        _finite(visit[endpoint], endpoint)
        elif timing is not None:
            for value in _mapping(timing, "node_timings").values():
                if value is not None:
                    _finite(value, "node timing")
        if scope == "authored":
            policy = row["policy"]
            match = (*(row.get(field) for field in case_fields), row.get("match_id", row.get("event_id")))
            pair = paired.get((*match, row["evidence_enabled"]), {})
            effect = evidence.get((*match, policy), {})
            if row.get("outcome") == "CLEANUP_FAILURE":
                pair = effect = {}
            study.append({
                **{key: row.get(key) for key in _INTERPRETATION_COLUMNS},
                "scope": scope, "source_sha256": source_sha256, "client_mode": mode,
                "paired_match_status": pair.get("match_status", {}).get(policy),
                "paired_differences_vs_structured": _policy_differences(pair, "differences_vs_structured", policy),
                "evidence_pair_differences": _policy_differences(effect, "differences", policy),
            })
        by_scope_mode.setdefault((scope, mode), []).append(row)
    latency = [{"scope": scope, "source_sha256": source_sha256, **summary}
               for (scope, mode), rows in sorted(by_scope_mode.items(), key=lambda item: str(item[0]))
               for summary in latency_rows(rows, mode)]
    return source_scope, latency, study


def _replay_info(info, data, scope):
    fields = ("attempt_id", "case_id", "trajectory_id", "repeat", "event_id", "match_id",
              "policy", "evidence_enabled", "seed", "solver_configuration", "solver_call_settings",
              "factory_baseline_hash", "factory_state_sha256")
    factory_start = data.get("factory_start")
    if factory_start is not None:
        state_hash = _mapping(factory_start, "factory start").get("state_sha256")
        _require(isinstance(state_hash, str) and re.fullmatch(r"[a-f0-9]{64}", state_hash),
                 "invalid factory start state SHA-256")
        _require(_scope_name(scope) == "factory"
                 and all(row.get("scope") == "factory"
                         and row.get("factory_state_sha256") == state_hash for row in data["attempts"]),
                 "factory attempts do not match the saved start state")
    return {**info, "scope": scope, "cases": data.get("cases"), "factory_start": factory_start,
            "stable_attempts_sha256": data.get("stable_attempts_sha256"),
            "attempt_settings": [{key: row.get(key) for key in fields} for row in data["attempts"]],
            **{key: data.get(key) for key in
               ("paired", "paired_by_case", "evidence_pairs", "evidence_effect_by_case")}}


def _repair_info(info, data):
    fields = ("case_id", "state_sha256", "snapshot_sha256", "source_fixture_sha256")
    checksums = {tuple(row.get(key) for key in fields) for row in data["results"]}
    return {**info, "determinism_hash": data.get("determinism_hash"),
            "instance_checksums": [dict(zip(fields, values)) for values in sorted(checksums, key=str)]}


def _recipe(info):
    return {**(info["supplied_provenance"] or {}), **(info["provenance"] or {})}


def _checkout_path(value):
    if not value:
        return None
    path = Path(value)
    if not path.is_absolute():
        return str(path)
    repo = Path(__file__).resolve().parents[2]
    return str(path.relative_to(repo)) if path.is_relative_to(repo) else None


def _factory_producer(factory_start, environment):
    if not factory_start:
        return []
    controls = {key: factory_start.get(key) for key in (
        "state_sha256", "source", "scenario_seed", "baseline_payload_sha256", "baseline_configuration")}
    controls["ortools"] = ((environment or {}).get("packages") or {}).get("ortools")
    if controls != _CANONICAL_FACTORY_START:
        return []
    seed = factory_start.get("scenario_seed")
    config = factory_start.get("baseline_configuration") or {}
    flags = {
        "alpha": "--alpha", "beta": "--beta", "time_limit_seconds": "--time-limit",
        "random_seed": "--seed", "num_search_workers": "--workers",
        "deterministic_time_limit": "--deterministic-time-limit",
    }
    if (type(seed) is not int or config.get("num_search_workers") != 1
            or type(config.get("normalize_objectives")) is not bool
            or any(config.get(key) is None for key in flags)):
        return []

    instance = factory_start["source"]
    baseline = [*_CLI, "solve", "baseline", "--instance", instance]
    for key, flag in flags.items():
        baseline.extend((flag, str(config[key])))
    if config["normalize_objectives"]:
        baseline[:0] = ["env", "SOLVER_NORMALIZE_OBJECTIVES=true"]
    else:
        baseline.append("--no-normalize")
    return [
        shlex.join([*_CLI, "import", "mk01"]),
        shlex.join([*_CLI, "import", "hutter", "--path",
                    "data/raw/nouri-fjspw/extracted/SFJW/SFJW-01.txt"]),
        shlex.join([*_CLI, "import", "gass"]),
        shlex.join([*_CLI, "scenario", "build", "--name", instance, "--seed", str(seed)]),
        shlex.join(baseline),
    ]


def _benchmark_commands(inputs, sidecar):
    commands, missing = [], []
    regen_args, saved_args = [], []
    needs_db = False
    factory_producer = []
    factory_state = None

    def add(label, info, target, command):
        option = "--replay" if label.startswith("replay ") else f"--{label}"
        regen_args.extend((option, target if command else info["path"]))
        saved_args.extend((option, info["path"]))
        if command:
            commands.append(command)
        elif not info.get("fixture_provenance"):
            missing.append(label)

    for index, info in enumerate(inputs["replays"], 1):
        settings, recipe = info["settings"] or {}, _recipe(info)
        target = f"recovery_replay_{index}.json"
        modes = settings.get("evidence_modes", [])
        evidence = {(False,): "off", (True,): "on", (False, True): "both"}.get(tuple(modes))
        configs = [row["solver_configuration"] for row in info["attempt_settings"]
                   if row["solver_configuration"] is not None]
        budgets = {config.get("time_limit_seconds") for config in configs}
        budget = recipe.get("solve_budget_seconds")
        if budget is None and len(budgets) == 1:
            budget = next(iter(budgets))
        corpus, split = _checkout_path(recipe.get("corpus_path")), recipe.get("split")
        scope = _scope_name(info["scope"])
        authored = scope == "authored"
        factory = scope == "factory"
        start = info.get("factory_start")
        setup = _factory_producer(start, info["environment"]) if factory else []
        live = settings.get("client_mode") == "live"
        llm_keys = ("llm_provider", "llm_model", "llm_temperature")
        command = None
        if (corpus and (not authored or split) and evidence is not None and budget is not None
                and (not factory or (setup and factory_state in (None, start["state_sha256"])))
                and (not live or all(recipe.get(key) is not None for key in llm_keys))
                and all(settings.get(key) is not None for key in ("repeats", "seed", "client_mode"))):
            args = [*_CLI, "benchmark", "e2e", "--corpus", corpus,
                    "--repeats", str(settings["repeats"]), "--seed", str(settings["seed"]),
                    "--client-mode", settings["client_mode"], "--evidence-check", evidence,
                    "--solve-budget", str(int(budget)), "--output", target]
            if factory:
                factory_producer = setup
                factory_state = start["state_sha256"]
                args.extend(("--expected-factory-state", factory_state))
                deterministic = start.get("replay_deterministic_time_limit")
                if deterministic is not None and not live:
                    args.extend(("--deterministic-time-limit", str(deterministic)))
            if split:
                args.extend(("--split", split))
            if recipe.get("case_limit") is not None:
                args.extend(("--case-limit", str(recipe["case_limit"])))
            if live:
                args[:0] = ["env", *(f"{key.upper()}={recipe[key]}" for key in llm_keys)]
            command = shlex.join(args)
            needs_db = True
        add(f"replay {index}", info, target, command)

    info = inputs["fidelity"]
    recipe = _recipe(info)
    settings = info["settings"] or {}
    command = None
    mode = settings.get("client_mode", "live")
    llm_keys = ("llm_provider", "llm_model", "llm_temperature")
    scripted = mode == "scripted" and recipe.get("scripted_fixture") == "corpus-truth-v1"
    live = mode == "live" and all(settings.get(key) is not None for key in llm_keys)
    corpus = _checkout_path(recipe.get("corpus_path"))
    if (corpus and (scripted or live)
            and all(settings.get(key) is not None for key in
                    ("seed", "solve_budget_seconds", "translation_accuracy"))):
        env = {"BENCHMARK_TRANSLATION_ACCURACY": settings["translation_accuracy"],
               "SOLVER_TIME_LIMIT_SECONDS": settings["solve_budget_seconds"]}
        if live:
            env.update({key.upper(): settings[key] for key in llm_keys})
        command = shlex.join(["env", *(f"{key}={value}" for key, value in env.items()), *_CLI, "benchmark",
                              "fidelity", "--corpus", corpus, "--seed", str(settings["seed"]),
                              "--client-mode", mode])
        needs_db = True
    add("fidelity", info, "benchmark_report.json", command)

    info = inputs["quantum"]
    settings = info["settings"]
    env_names = {"max_p": "QUANTUM_MAX_P", "shots": "QUANTUM_SHOTS", "seed": "QUANTUM_SEED",
                 "seconds": "QUANTUM_TIME_LIMIT_SECONDS", "max_iter": "QUANTUM_OPTIMIZER_MAX_ITER",
                 "ceiling": "QUANTUM_VAR_CEILING"}
    target = "quantum_benchmark.json"
    command = None
    if all(settings.get(key) is not None for key in env_names):
        env = [f"{name}={settings[key]}" for key, name in env_names.items()]
        command = shlex.join(["env", *env, *_QUANTUM_CLI, "benchmark", "--fixture", _FIXTURE, "--out", target])
    add("quantum", info, target, command)

    if "clarification" in inputs:
        info = inputs["clarification"]
        recipe = _recipe(info)
        command = None
        corpus = _checkout_path(recipe.get("corpus_path"))
        if corpus and recipe.get("split") and info["seed"] is not None:
            command = shlex.join([*_CLI, "benchmark", "clarification", "--corpus",
                                  corpus, "--split", recipe["split"],
                                  "--seed", str(info["seed"]), "--out", "."])
        add("clarification", info, "clarification_study.json", command)

    if "repair" in inputs:
        info = inputs["repair"]
        recipe = _recipe(info)
        seeds = recipe.get("seeds") or []
        command = None
        target = "repair_study.json"
        corpus = _checkout_path(recipe.get("corpus_path"))
        if corpus and len(seeds) == 1:
            command = shlex.join([*_QUANTUM_CLI, "repair-benchmark", "--corpus",
                                  corpus, "--seed", str(seeds[0]), "--out", target])
        add("repair", info, target, command)

    if needs_db:
        commands[:0] = ["docker compose up -d", shlex.join([*_CLI, "db", "migrate"]),
                        *factory_producer]
    publish_args = [*_CLI, "benchmark", "publish"]
    saved_provenance = ["--provenance", str(sidecar)] if sidecar else []
    commands.append(shlex.join([*publish_args, *regen_args, "--out", "publication/"]))
    saved_command = shlex.join([*publish_args, *saved_args, *saved_provenance, "--out", "publication/"])
    return commands, missing, saved_command


def publish(*, replay: Path | list[Path], fidelity: Path, quantum: Path, output: Path,
            clarification: Path | None = None, repair: Path | None = None,
            provenance: Path | None = None) -> Path:
    """Validate and render every table before atomically replacing individual files."""
    supplied = {}
    if provenance:
        provenance = Path(provenance)
        supplied, sidecar_raw = _read(provenance)
        with _validating(provenance):
            for digest, entry in supplied.items():
                _require(len(digest) == 64 and all(c in "0123456789abcdef" for c in digest),
                         "provenance keys must be source SHA-256 digests")
                _mapping(entry, "supplied provenance")
                for key in ("corpus_path", "evidence_note"):
                    if key in entry:
                        _require(isinstance(entry[key], str) and bool(entry[key]), f"invalid {key}")
                if entry.get("split") is not None:
                    _require(entry["split"] in ("development", "evaluation"), "invalid split")
                for key in ("case_limit", "solve_budget_seconds"):
                    if entry.get(key) is not None:
                        _require(type(entry[key]) is int and entry[key] > 0, f"invalid {key}")
    paths = {"fidelity": fidelity, "quantum": quantum, "clarification": clarification,
             "repair": repair}
    inputs = {}
    outputs = {}
    for name, path in paths.items():
        if path is None:
            continue
        path = Path(path)
        data, raw = _read(path)
        with _validating(path):
            info = _input_info(path, data, raw, supplied)
            if name == "fidelity":
                rows = _fidelity_rows(data)
                evidence = {"client_mode": (info["settings"] or {}).get("client_mode"),
                            "fixture_provenance": info["fixture_provenance"]}
                outputs["fidelity_metrics.csv"] = _csv(
                    ("metric", "scope", "value", "measured", "excluded_baseline_infeasible", *evidence),
                    [{**row, **evidence} for row in rows])
            elif name == "quantum":
                rows, reference = _quantum_rows(data, Path(_FIXTURE))
                info.update(settings=data["results"]["settings"], determinism_hash=data.get("determinism_hash"))
                outputs["solver_comparison.csv"] = _csv(_SOLVER_COLUMNS, rows)
            else:
                rows = _optional_rows(name, data)
                columns = sorted({key for row in rows for key in row})
                _require(bool(columns), f"{name} has no study rows")
                table = {"clarification": "clarification_deadlines.csv", "repair": "quantum_repair_comparison.csv"}[name]
                outputs[table] = _csv(columns, sorted(rows, key=_json))
                if name == "clarification":
                    info.update(seed=data.get("seed"), input_sha256=data.get("input_sha256"))
                else:
                    info = _repair_info(info, data)
            _json(info)
            inputs[name] = info

    inputs["replays"] = []
    latency, study = [], []
    replays = replay if isinstance(replay, (list, tuple)) else [replay]
    for path in map(Path, replays):
        data, raw = _read(path)
        with _validating(path):
            info = _input_info(path, data, raw, supplied)
            scope, source_latency, source_study = _replay_tables(data, path.stem, info["sha256"])
            info = _replay_info(info, data, scope)
            _json(info)
            _csv(_INTERPRETATION_COLUMNS, source_study)
            inputs["replays"].append(info)
            latency.extend(source_latency)
            study.extend(source_study)
    _require(bool(inputs["replays"]), "at least one replay artifact is required")
    contains_live = (any(row["client_mode"] == "live" for row in latency)
                     or any((info["settings"] or {}).get("client_mode") == "live" for info in inputs["replays"]))
    outputs["latency_by_stage.csv"] = _csv(("scope", "source_sha256", *LATENCY_COLUMNS), latency,
                                           live=contains_live)
    if study:
        outputs["interpretation_recovery.csv"] = _csv(_INTERPRETATION_COLUMNS, study)

    commands, missing, saved_command = _benchmark_commands(inputs, provenance)
    manifest = {
        "schema_version": 1, "inputs": inputs, "quantum_reference": reference,
        "commands": commands, "regeneration_provenance_missing": missing,
        "saved_input_command": saved_command, "tables": sorted(outputs),
        "provenance_sidecar_sha256": _hash(sidecar_raw) if provenance else None,
        "result_boundaries": {
            "cp_sat_time": "Single CP-SAT solve observation; shared build/calibration retained separately.",
            "depths": "QAOA result and timing rows joined by depth; zero-feasible metrics remain null.",
            "fidelity": "Strategy non-degradation is conditional on measurement and baseline feasibility.",
            "latency": "Recovery-eligible attempts only; visit and per-run stage totals are separate.",
            "interpretation": "Evidence differences are shared by the on/off pair; case-level estimates are under inputs.replays.",
            "repair": "Reference and method timings join their corresponding results; shared preparation appears once per neighborhood and timing kind.",
        },
    }
    evidence_notes = [info["fixture_provenance"] for info in (inputs["fidelity"], inputs["quantum"])
                      if info["fixture_provenance"]]
    evidence_notes.extend(_recipe(info)["evidence_note"] for info in inputs["replays"]
                          if _recipe(info).get("evidence_note"))
    if evidence_notes:
        manifest["evidence_notes"] = evidence_notes
    outputs["manifest.json"] = json.dumps(manifest, sort_keys=True, indent=2, allow_nan=False) + "\n"

    output = Path(output)
    obsolete = _OPTIONAL_TABLES - outputs.keys()
    for name in outputs.keys() | obsolete:
        _require(not (output / name).is_dir(), f"{output / name}: expected a publication file")
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output, prefix=".publish-") as directory:
        staging = Path(directory)
        for name, rendered in outputs.items():
            (staging / name).write_text(rendered, encoding="utf-8")
        for name in outputs.keys() - {"manifest.json"}:
            (staging / name).replace(output / name)
        for name in obsolete:
            (output / name).unlink(missing_ok=True)
        (staging / "manifest.json").replace(output / "manifest.json")
    return output
