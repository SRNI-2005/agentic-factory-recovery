"""Shared types for the quantum module (Phase 4 §5, §9)."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class MicroOperation:
    """One operation in the micro-instance."""
    op_id: str
    job_id: str
    sequence: int
    alternatives: list[dict]  # [{machine_id, processing_time}, ...]
    materials: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class MicroJob:
    """One job in the micro-instance."""
    job_id: str
    job_name: str
    operations: list[MicroOperation]
    deadline: int | None = None
    weight: float = 1.0


@dataclass(frozen=True)
class MicroInstance:
    """3-job / 2-machine micro-instance for quantum benchmarking."""
    source_instance: str
    machines: list[str]
    jobs: list[MicroJob]
    horizon: int  # T, seeded from CP-SAT
    fixture_hash: str = ""

    def to_dict(self) -> dict:
        from coe.quantum.extractor import _to_json
        return _to_json(self)


@dataclass
class QUBOVariable:
    """Time-indexed binary x[o, m, t]."""
    op_id: str
    machine_id: str
    time_slot: int
    index: int  # position in the flattened variable vector


@dataclass
class QUBOResult:
    """Result of a QUBO build."""
    Q: dict  # sparse QUBO dict {(i,j): coeff}
    variables: list[QUBOVariable]
    num_variables: int
    horizon: int
    p_sum: float
    p_pair: float


@dataclass
class DecodedSchedule:
    """Decoded schedule from a QAOA bitstring."""
    assignments: list[dict]  # [{op_id, machine_id, start, end}, ...]
    makespan: int
    weighted_tardiness: float
    feasible: bool
    violations: list[str]


@dataclass
class QAOADepthResult:
    """Result for a single QAOA depth."""
    p: int
    qubits: int
    optimizer_status: str
    feasible_rate: float
    best_objective: float | None
    decoded_makespan: int | None
    decoded_tardiness: float | None
    cp_sat_gap_tardiness: float | None
    cp_sat_gap_makespan: float | None
    build_seconds: float
    optimize_seconds: float
    sample_seconds: float
    best_bitstring: str | None = None
    best_params: list[float] | None = None


@dataclass
class CalibrationResult:
    """Result of the penalty calibration sweep."""
    grid: list[dict]
    selected_p_sum: float
    selected_p_pair: float
    separation_evidence: dict
    method: str  # "exhaustive" or "branch_and_bound"


@dataclass
class BenchmarkReport:
    """Full quantum benchmark report (§9)."""
    instance_identity: dict
    calibration: dict
    depth_rows: list[dict]
    environment: dict
    determinism_hash: str

    def to_dict(self) -> dict:
        return {
            "instance_identity": self.instance_identity,
            "calibration": self.calibration,
            "depth_rows": self.depth_rows,
            "environment": self.environment,
            "determinism_hash": self.determinism_hash,
        }
