"""Independent sample scoring and stable benchmark report generation."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import platform
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Mapping

from .calibration import Calibration, calibrate
from .fixture import Fixture, load_fixture
from .reference import Reference, solve_reference
from .schedule import InvalidSchedule, Placement, score_schedule
from .qubo import Qubo, build_qubo

if TYPE_CHECKING:
    from ..config import Settings
    from .qaoa import DepthSamples


@dataclass(frozen=True)
class PreparedBenchmark:
    fixture: Fixture
    reference: Reference
    qubo: Qubo
    calibration: Calibration
    fixture_path: Path
    seed: int
    ceiling: int
    preparation_seconds: float


def prepare(path: Path, *, seed: int, ceiling: int) -> PreparedBenchmark:
    """Run shared fixture validation, CP-SAT reference, QUBO build and calibration once."""
    path = Path(path)
    fixture = load_fixture(path)
    start = monotonic()
    reference = solve_reference(fixture, seed=seed)
    qubo = build_qubo(fixture, horizon=reference.makespan, ceiling=ceiling)
    calibration = calibrate(qubo)
    return PreparedBenchmark(fixture, reference, qubo, calibration, path, seed, ceiling,
                             monotonic() - start)


def _gap(value: int, reference: int) -> float | None:
    if reference:
        return (value - reference) / reference
    return 0.0 if value == 0 else None


def _select_scored(valid: list[tuple[int, int, str, int]]) -> tuple[int, int, str, int] | None:
    return min(valid, key=lambda row: (row[0], row[1], row[2])) if valid else None


def _score_counts(prepared: PreparedBenchmark, counts: Mapping[str, int], *, depth: int,
                  optimizer_status: str, shots: int | None = None) -> dict:
    width = len(prepared.qubo.placements)
    if not isinstance(counts, Mapping) or not counts:
        raise ValueError("sample counts must be a nonempty mapping")
    total = 0
    valid = []
    valid_bits = set()
    for bits, count in counts.items():
        if not isinstance(bits, str) or len(bits) != width or any(bit not in "01" for bit in bits):
            raise ValueError(f"invalid sampled bitstring: {bits!r}")
        if type(count) is not int or count <= 0:
            raise ValueError(f"invalid sample count for {bits!r}: {count!r}")
        total += count
        components = prepared.qubo.components(bits)
        chosen = tuple(placement for bit, placement in zip(bits, prepared.qubo.placements) if bit == "1")
        try:
            score = score_schedule(prepared.fixture, chosen, horizon=prepared.reference.makespan)
        except InvalidSchedule:
            if components[1:] == (0, 0):
                raise RuntimeError("independent schedule validator disagrees with zero-penalty QUBO")
            continue
        if components[1:] != (0, 0):
            raise RuntimeError("independent feasible schedule disagrees with QUBO penalties")
        energy = prepared.qubo.energy(bits, prepared.calibration.p_sum, prepared.calibration.p_pair)
        if energy != score.weighted_tardiness:
            raise RuntimeError("independent schedule score disagrees with calibrated QUBO energy")
        if score.weighted_tardiness < prepared.reference.weighted_tardiness:
            raise RuntimeError("decoded schedule beats the proven CP-SAT reference")
        valid.append((score.weighted_tardiness, score.makespan, bits, energy))
        valid_bits.add(bits)
    if shots is not None and total != shots:
        raise ValueError(f"sample counts total {total}, expected {shots} shots")
    chosen = _select_scored(valid)
    tardiness, makespan, bits, objective = chosen if chosen else (None, None, None, None)
    return {
        "p": depth, "qubits": width, "optimizer_status": optimizer_status,
        "feasible_rate": sum(count for bits, count in counts.items() if bits in valid_bits) / total,
        "best_objective": objective, "decoded_makespan": makespan,
        "decoded_tardiness": tardiness,
        "cp_sat_gap_tardiness": _gap(tardiness, prepared.reference.weighted_tardiness) if chosen else None,
        "cp_sat_relative_makespan": _gap(makespan, prepared.reference.makespan) if chosen else None,
    }


def score_depth(prepared: PreparedBenchmark, depth: int, samples: DepthSamples, *,
                shots: int | None = None) -> dict:
    return _score_counts(prepared, samples.counts, depth=depth,
                         optimizer_status=samples.optimizer_status, shots=shots)


def _normalized(value):
    if isinstance(value, float):
        if not isfinite(value):
            raise ValueError("canonical results cannot contain nonfinite floats")
        rounded = round(value, 12)
        return 0 if rounded == 0 else rounded
    if isinstance(value, dict):
        return {key: _normalized(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalized(item) for item in value]
    return value


def canonical_bytes(results: dict) -> bytes:
    return json.dumps(_normalized(results), sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def build_report(results: dict, timings: dict, environment: dict) -> dict:
    normalized = _normalized(results)
    digest = hashlib.sha256(canonical_bytes(normalized)).hexdigest()
    return {"schema_version": 1, "results": normalized, "timings": timings,
            "environment": environment, "determinism_hash": digest}


def write_report(report: dict, destination: Path) -> None:
    """Serialize once to a sibling temporary file, then atomically replace destination."""
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(report, sort_keys=True, indent=2, allow_nan=False) + "\n"
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=destination.parent,
                                         prefix=f".{destination.name}.", suffix=".tmp", delete=False) as stream:
            temp_path = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, destination)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _package_versions() -> dict[str, str | None]:
    def version(name):
        try:
            return importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            return None
    return {"qiskit": version("qiskit"), "aer": version("qiskit-aer"),
            "ortools": version("ortools")}


def benchmark(path: Path, *, settings: Settings, depths: tuple[int, ...],
              output: Path | None) -> dict:
    shots, seed = settings.quantum_shots, settings.quantum_seed
    seconds, max_iter = settings.quantum_time_limit_seconds, settings.quantum_optimizer_max_iter
    ceiling = settings.quantum_var_ceiling
    if not depths or any(type(value) is not int or value < 1 for value in depths):
        raise ValueError("depths must be a nonempty tuple of positive integers")
    if len(set(depths)) != len(depths):
        raise ValueError("depths cannot contain duplicates")
    if any(depth > settings.quantum_max_p for depth in depths):
        raise ValueError("requested depth exceeds quantum_max_p")
    if any(type(value) is not int or value < 1 for value in (shots, max_iter, ceiling)):
        raise ValueError("shots, max_iter, and ceiling must be positive integers")
    if type(seed) is not int or seed < 0 or not isfinite(seconds) or seconds <= 0:
        raise ValueError("seed must be nonnegative and seconds must be positive")
    prepared = prepare(path, seed=seed, ceiling=ceiling)
    depth_rows, depth_timings = [], []
    # Runtime import stays behind this call; pure preparation and scoring need no Aer.
    from .qaoa import run_depth
    for depth in depths:
        samples = run_depth(prepared.qubo, prepared.calibration, depth=depth, shots=shots,
                            seed=seed, max_iter=max_iter, seconds=seconds)
        depth_rows.append(score_depth(prepared, depth, samples, shots=shots))
        depth_timings.append({"p": depth, "build_seconds": samples.build_seconds,
                              "optimize_seconds": samples.optimize_seconds,
                              "sample_seconds": samples.sample_seconds})
    fixture = prepared.fixture
    calibration = asdict(prepared.calibration)
    results = {
        "fixture": {"fixture_id": fixture.fixture_id, "schema_version": fixture.schema_version,
                    "fixture_sha256": fixture.sha256, "variable_count": len(prepared.qubo.placements),
                    "horizon": prepared.reference.makespan},
        "reference": {"status": prepared.reference.status,
                      "weighted_tardiness": prepared.reference.weighted_tardiness,
                      "makespan": prepared.reference.makespan},
        "calibration": calibration,
        "settings": {"max_p": settings.quantum_max_p, "shots": shots, "seed": seed, "seconds": seconds,
                     "max_iter": max_iter, "ceiling": ceiling},
        "depths": depth_rows,
    }
    timings = {"cp_sat_seconds": prepared.reference.solve_seconds,
               "shared_build_calibration_seconds": max(
                   0.0, prepared.preparation_seconds - prepared.reference.solve_seconds),
               "depths": depth_timings}
    environment = {"fixture_path": str(Path(path)), "host": platform.node(),
                   "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                   "python": platform.python_version(), "packages": _package_versions()}
    report = build_report(results, timings, environment)
    if output is not None:
        write_report(report, output)
    return report
