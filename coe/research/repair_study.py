"""Offline, paired QAOA and classical sampling study for saved repair cases."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import platform
import random
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .audit import audit_schedule
from .cases import Event, ResourceState, Window, load_cases, state_at
from .repair import build_neighborhood, decode_candidate, encode_qubo, solve_exact

POLICIES = ("direct_impact", "dependency_aware")
DEPTHS = (1,)
SHOTS = 128
SOLVE_BUDGET = 10.0
QAOA_MAX_ITER = 5
QAOA_SECONDS = 60.0
# Keep both dense Aer statevectors and Phase 4 exhaustive calibration bounded
# to the validated small-width range. The experimental ceilings may be larger.
AER_MAX_QUBITS = 24


@dataclass(frozen=True)
class _SavedState:
    case_id: str
    snapshot_sha256: str
    source_sha256: str
    state: ResourceState
    event: Event | None = None


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _hash(value):
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def _revision():
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parents[2],
            stderr=subprocess.DEVNULL, text=True,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def _sampling_failure_status(exc: Exception) -> str:
    message = f"{type(exc).__name__}: {exc}".lower()
    return "TIMEOUT" if isinstance(exc, TimeoutError) or "time limit" in message else "SAMPLER_FAILED"


def _sample_classical(neighborhood, shots: int, seed: int):
    """Paired baseline: choose one placement independently per operation."""
    rng = random.Random(seed)
    indexes = {}
    for i, row in enumerate(neighborhood.index_to_assignment):
        indexes.setdefault(row.operation_id, []).append(i)
    counts = {}
    for _ in range(shots):
        chosen = {rng.choice(choices) for choices in indexes.values()}
        bits = "".join("1" if i in chosen else "0" for i in range(neighborhood.actual_variables))
        counts[bits] = counts.get(bits, 0) + 1
    return counts


def _sample_metrics():
    return {
        "shots": 0, "invalid_bits": 0, "audit_rejects": 0, "encoded_feasible_shots": None,
        "encoded_feasible_rate": None, "feasible_shots": 0, "feasible_rate": None,
        "optimal_hits": None, "optimal_hit_rate": None, "best_weighted_tardiness": None,
        "qualified_gap": None, "absolute_tardiness_gap": None, "operations_moved": None,
        "total_absolute_start_shift": None, "machine_reassignments": None,
    }


def _score_samples(neighborhood, counts, reference, qubo=None):
    tally = _sample_metrics()
    tally["shots"] = sum(counts.values())
    if not tally["shots"]:
        return tally

    encoded_feasible = optimal_hits = 0
    proven_optimum = reference.status == "OPTIMAL"
    incumbent = {row.operation_id: row for row in neighborhood.state.snapshot.assignments}
    best_metrics = None
    # Prefer minimum tardiness, then the lexicographically first bitstring in
    # placement-index order. Stability measurements follow that same schedule.
    for bits, count in sorted(counts.items()):
        try:
            assignments = decode_candidate(neighborhood, bits)
        except ValueError:
            tally["invalid_bits"] += count
            continue
        if qubo is not None and qubo.components(bits)[1:] == (0, 0):
            encoded_feasible += count
        audit = audit_schedule(neighborhood.state, assignments)
        if not audit.valid:
            tally["audit_rejects"] += count
            continue
        tally["feasible_shots"] += count
        if proven_optimum and audit.weighted_tardiness == reference.weighted_tardiness:
            optimal_hits += count
        if best_metrics is None or audit.weighted_tardiness < best_metrics[0]:
            selected = [row for row in assignments if row.operation_id in neighborhood.selected_operations]
            best_metrics = (audit.weighted_tardiness, audit.operations_moved,
                            sum(abs(row.start - incumbent[row.operation_id].start) for row in selected),
                            sum(row.machine_id != incumbent[row.operation_id].machine_id for row in selected))

    tally["feasible_rate"] = tally["feasible_shots"] / tally["shots"]
    if qubo is not None:
        tally["encoded_feasible_shots"] = encoded_feasible
        tally["encoded_feasible_rate"] = encoded_feasible / tally["shots"]
    if proven_optimum:
        tally["optimal_hits"] = optimal_hits
        tally["optimal_hit_rate"] = optimal_hits / tally["shots"]
    if best_metrics is not None:
        tardiness, tally["operations_moved"], tally["total_absolute_start_shift"], tally["machine_reassignments"] = best_metrics
        tally["best_weighted_tardiness"] = tardiness
        if proven_optimum:
            tally["absolute_tardiness_gap"], tally["qualified_gap"] = _gaps(
                tardiness, reference.weighted_tardiness,
            )
    return tally


def _gaps(tardiness, optimum):
    delta = tardiness - optimum
    return delta, delta / optimum if optimum else (None if delta else 0.0)


def _solve(neighborhood, *, timing_key, neighborhood_seconds, timings):
    reference = solve_exact(neighborhood, seconds=SOLVE_BUDGET)
    timings.append({
        **timing_key, "neighborhood_seconds": neighborhood_seconds,
        "reference_wall_seconds": reference.seconds,
        "preparation_seconds": reference.preparation_seconds,
        "solve_seconds": reference.solve_seconds,
        "validation_seconds": reference.validation_seconds,
    })
    return reference


def _reference_result(row, reference, *, method):
    return {
        **row, "method": method, "seed": None, "depth": None, "status": reference.status,
        "weighted_tardiness": reference.weighted_tardiness, "operations_moved": reference.operations_moved,
        "total_absolute_start_shift": reference.total_absolute_start_shift,
        "machine_reassignments": reference.machine_reassignments,
    }


def _prepare_sampler(neighborhood, *, timings, key):
    """Encode the shared domain and calibrate only within the Aer support bound."""
    start = time.monotonic()
    try:
        qubo = encode_qubo(neighborhood)
    except Exception as exc:
        return None, None, "ENCODING_FAILED", str(exc)
    finally:
        timings.append({**key, "kind": "qubo_encoding", "preparation_seconds": time.monotonic() - start})

    if neighborhood.actual_variables == 0:
        return qubo, None, "DEGENERATE_ZERO_WIDTH", None
    if len(qubo.placements) > AER_MAX_QUBITS:
        return qubo, None, "UNSUPPORTED", f"Aer and exact calibration are limited to {AER_MAX_QUBITS} qubits"

    start = time.monotonic()
    try:
        from coe.quantum.calibration import calibrate

        return qubo, calibrate(qubo), None, None
    except Exception as exc:
        return qubo, None, "CALIBRATION_FAILED", str(exc)
    finally:
        timings.append({**key, "kind": "qubo_calibration", "preparation_seconds": time.monotonic() - start})


def _sampling_rows(neighborhood, restricted, setup, *, seeds, timings, key):
    ready = neighborhood.status == "READY"
    qubo = calibration = failure = None
    qaoa_skip = neighborhood.status
    if ready:
        qubo, calibration, qaoa_skip, failure = _prepare_sampler(neighborhood, timings=timings, key=key)

    for seed in seeds:
        baseline = {"method": "classical", "seed": seed, "depth": None}
        if ready:
            start = time.monotonic()
            counts = _sample_classical(neighborhood, SHOTS, seed)
            audit_start = time.monotonic()
            metrics = _score_samples(neighborhood, counts, restricted, qubo)
            end = time.monotonic()
            timings.append({**key, **baseline, "sampling_seconds": audit_start - start,
                            "audit_seconds": end - audit_start, "method_wall_seconds": end - start})
            yield {**setup, **baseline, "status": "OK", **metrics}
        else:
            yield {**setup, **baseline, "status": neighborhood.status, **_sample_metrics()}

        for depth in DEPTHS:
            attempt = {"method": "qaoa", "seed": seed, "depth": depth}
            if qaoa_skip is not None:
                row = {**setup, **attempt, "status": qaoa_skip, **_sample_metrics()}
                if failure is not None:
                    row["failure"] = failure
                yield row
                continue

            start = time.monotonic()
            timing = {**key, **attempt}
            try:
                from coe.quantum.qaoa import run_depth

                samples = run_depth(qubo, calibration, depth=depth, shots=SHOTS, seed=seed,
                                    max_iter=QAOA_MAX_ITER, seconds=QAOA_SECONDS)
            except Exception as exc:
                row = {"status": _sampling_failure_status(exc), "failure": str(exc), **_sample_metrics()}
            else:
                audit_start = time.monotonic()
                row = {"status": samples.optimizer_status,
                       **_score_samples(neighborhood, samples.counts, restricted, qubo)}
                timing.update(build_seconds=samples.build_seconds, solve_seconds=samples.optimize_seconds,
                              sampling_seconds=samples.sample_seconds, audit_seconds=time.monotonic() - audit_start)
            timings.append({**timing, "method_wall_seconds": time.monotonic() - start})
            yield {**setup, **attempt, **row}


def _case_identity(case, state, event):
    state_document = state.model_dump(mode="json")
    for field in ("deferred_starts", "committed_omissions"):
        if state_document[field] is not None:
            state_document[field].sort()
    return {
        "case_id": case.case_id,
        "snapshot_sha256": case.snapshot_sha256,
        "source_fixture_sha256": getattr(case, "source_sha256", None),
        "evaluation_minute": state.minute,
        "truth_through": state.truth_through,
        "state_sha256": _hash(state_document),
        "outage_event": event.model_dump(mode="json") if event is not None else None,
        "outage_intervals": state_document["unavailable_machines"],
    }


def run_repair_study(cases, *, ceilings: tuple[int, ...], seeds: tuple[int, ...], output: Path,
                     corpus_identity=None) -> Path:
    if not ceilings or any(type(x) is not int or x < 1 for x in ceilings) or len(set(ceilings)) != len(ceilings):
        raise ValueError("ceilings must be unique positive integers")
    if not seeds or any(type(x) is not int or x < 0 for x in seeds) or len(set(seeds)) != len(seeds):
        raise ValueError("seeds must be unique nonnegative integers")

    rows, timings, references = [], [], {}
    for case in cases:
        if case.case_id in references:
            raise ValueError(f"duplicate case_id: {case.case_id}")
        if isinstance(case, _SavedState):
            state, event = case.state, case.event
        else:
            event = next((event for event in case.events if event.kind == "machine_down"), None)
            if event is None:
                continue
            # This offline protocol evaluates the first outage at occurrence.
            # Other replay events belong to a different disruption experiment.
            state = state_at(case.model_copy(update={"events": (event,)}), event.at)

        identity = _case_identity(case, state, event)
        started = time.monotonic()
        full = build_neighborhood(state, policy="full_recovery", ceiling=10**9)
        full_ref = _solve(full, timing_key={"case_id": case.case_id, "kind": "full_reference"},
                          neighborhood_seconds=time.monotonic() - started, timings=timings)
        references[case.case_id] = {
            key: value for key, value in asdict(full_ref).items() if not key.endswith("seconds")
        }
        references[case.case_id]["assignments"] = [
            row.model_dump(mode="json") for row in full_ref.assignments
        ]
        rows.append(_reference_result({**identity, "policy": "full_recovery", "ceiling": None},
                                      full_ref, method="full_cp_sat"))
        for policy in POLICIES:
            for ceiling in ceilings:
                key = {"case_id": case.case_id, "policy": policy, "ceiling": ceiling}
                started = time.monotonic()
                neighborhood = build_neighborhood(state, policy=policy, ceiling=ceiling)
                restricted = _solve(neighborhood, timing_key={**key, "kind": "restricted_reference"},
                                    neighborhood_seconds=time.monotonic() - started, timings=timings)
                absolute_gap = relative_gap = None
                if full_ref.status == restricted.status == "OPTIMAL":
                    absolute_gap, relative_gap = _gaps(restricted.weighted_tardiness, full_ref.weighted_tardiness)
                comparison = {
                    "full_reference_status": full_ref.status, "full_reference_tardiness": full_ref.weighted_tardiness,
                    "restricted_reference_status": restricted.status,
                    "restricted_reference_tardiness": restricted.weighted_tardiness,
                    "restricted_to_full_absolute_tardiness_gap": absolute_gap,
                    "restricted_to_full_gap": relative_gap,
                }
                domain = {
                    **identity, "policy": policy, "ceiling": ceiling, **comparison,
                    "actual_qubits": neighborhood.actual_variables,
                    "selected_operations": list(neighborhood.selected_operations),
                    "allowed_placement_count": neighborhood.actual_variables,
                    "allowed_placements": [
                        {name: getattr(row, name) for name in
                         ("operation_id", "machine_id", "worker_id", "start", "end", "processing_time")}
                        for row in neighborhood.index_to_assignment
                    ],
                    "omitted_qubo_constraints": list(neighborhood.omitted_qubo_constraints),
                }
                rows.append(_reference_result(domain, restricted, method="restricted_cp_sat"))
                rows.extend(_sampling_rows(neighborhood, restricted, domain, seeds=seeds, timings=timings, key=key))

    versions = {}
    for name in ("qiskit", "qiskit-aer", "qiskit-algorithms", "ortools"):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = None
    payload = {"schema_version": 1, "results": rows, "references": references,
               "timings": timings, "environment": {"python": platform.python_version(), "packages": versions},
               "provenance": {"shots": SHOTS, "depths": DEPTHS, "policies": POLICIES,
                              "evaluation_clock": "outage occurrence for replay cases, saved clock for saved states",
                              "truth_scope": "first machine outage for replay cases, verbatim for saved states",
                              "sample_tie_breaker": "lexicographic bitstring in placement-index order",
                              "aer_max_qubits": AER_MAX_QUBITS,
                              "qaoa_max_iter": QAOA_MAX_ITER, "qaoa_seconds": QAOA_SECONDS,
                              "solve_budget_seconds": SOLVE_BUDGET, "ceilings": ceilings, "seeds": seeds,
                              "revision": _revision(), "corpus": corpus_identity}}
    payload["determinism_hash"] = _hash(rows)
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, sort_keys=True, indent=2, allow_nan=False) + "\n")
    return output


def _load_fixture(corpus):
    fixture_bytes = corpus.read_bytes()
    fixture_sha = hashlib.sha256(fixture_bytes).hexdigest()
    fixture = json.loads(fixture_bytes)
    if "schema_version" in fixture:
        if fixture["schema_version"] != 1:
            raise ValueError(f"unsupported repair fixture version: {fixture['schema_version']}")
        case_id, raw = fixture["case_id"], fixture["state"]
        event = Event.model_validate(fixture["outage_event"])
        corpus_id, version = fixture["corpus_id"], fixture["schema_version"]
    else:
        case_id, event = "outage_repair", None
        raw = fixture[case_id]
        corpus_id, version = corpus.stem, None

    snapshot_sha = _hash(raw["snapshot"])
    raw = {
        **raw,
        "unavailable_machines": {key: tuple(value) for key, value in raw["unavailable_machines"].items()},
        "unavailable_workers": {key: tuple(value) for key, value in raw["unavailable_workers"].items()},
        "material_events": tuple(raw["material_events"]),
        "deferred_starts": frozenset(raw["deferred_starts"]),
        "committed_omissions": (None if raw["committed_omissions"] is None
                                else frozenset(raw["committed_omissions"])),
    }
    state = ResourceState.model_validate(raw)
    if event is not None:
        if event.kind != "machine_down" or event.resource_id not in state.machines or event.start is None:
            raise ValueError("fixture outage must declare a machine-down interval on a known machine")
        horizon = state.snapshot.horizon
        if not 0 <= state.minute <= state.truth_through <= horizon:
            raise ValueError("fixture outage requires saved clocks in order within the horizon")
        if max(event.at, event.announcement) > horizon or min(event.at, event.announcement) > state.truth_through:
            raise ValueError("fixture outage must be within the horizon and known or effective by the saved cutoff")
        end = min(event.end, horizon) if event.end is not None else horizon
        if event.start >= end or state.unavailable_machines != {
            event.resource_id: (Window(start=event.start, end=end),)
        }:
            raise ValueError("fixture outage does not match the saved machine unavailability")
    return _SavedState(case_id, snapshot_sha, fixture_sha, state, event), {
        "corpus_id": corpus_id, "version": version, "source_sha256": fixture_sha,
    }


def run_corpus(corpus: Path, *, seed: int, output: Path):
    corpus = Path(corpus)
    if corpus.is_file():
        saved, corpus_identity = _load_fixture(corpus)
        cases = (saved,)
        ceilings = (1, 32)
    else:
        split = "development"
        cases = load_cases(corpus, split=split)
        manifest = json.loads((corpus / "manifest.json").read_bytes())
        corpus_identity = {key: manifest[key] for key in ("corpus_id", "version", "cases_sha256")}
        corpus_identity["split"] = split
        ceilings = (1, 32, 64, 128)
    return run_repair_study(cases, ceilings=ceilings, seeds=(seed,), output=output,
                            corpus_identity=corpus_identity)
