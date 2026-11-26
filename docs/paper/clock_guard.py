"""Apply a recovery clock floor for the paper's serial experiment."""

from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import patch

from coe.agents.state import RecoveryState


@contextmanager
def enforce_recovery_clock(enabled: bool) -> Iterator[None]:
    """Wrap graph construction and execution, including gate and verification."""
    if not enabled:
        yield
        return

    from coe.agents import graph, safety

    compile_recovery = graph.run_manager_compile
    check_solution = safety.check_solution

    def compile_with_clock(state: RecoveryState) -> RecoveryState:
        clock = state.reference_clock
        if clock is None:
            raise ValueError("paper clock guard requires a resolved reference clock")
        compiled = compile_recovery(state)
        payload = compiled.compiled_payload
        jobs = [
            dict(job, release_time=max(job["release_time"], clock))
            for job in payload["jobs"]
        ]
        return compiled.model_copy(update={
            "compiled_payload": dict(payload, jobs=jobs, paper_min_start=clock),
        })

    def check_with_clock(payload: dict, solution: dict) -> list[str]:
        violations = check_solution(payload, solution)
        clock = payload.get("paper_min_start")
        if clock is None:
            return violations
        frozen = {
            op["operation_id"]
            for job in payload["jobs"]
            for op in job["operations"]
            if op.get("frozen") is not None
        }
        return violations + [
            f"{row['operation_id']} starts at {row['start']} "
            f"before recovery clock {clock}"
            for row in solution["assignments"]
            if row["operation_id"] not in frozen and row["start"] < clock
        ]

    with (
        patch.object(graph, "run_manager_compile", compile_with_clock),
        patch.object(safety, "check_solution", check_with_clock),
    ):
        yield
