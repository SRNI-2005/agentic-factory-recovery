"""Strict, hash-verified Phase 5 replay cases with separated policy visibility."""
from __future__ import annotations
import hashlib, json
from pathlib import Path
from typing import Literal
import re
from pydantic import BaseModel, ConfigDict, Field, StrictInt, model_validator

class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    @model_validator(mode="before")
    @classmethod
    def freeze_json_arrays(cls, value):
        if isinstance(value, dict):
            return {k: tuple(v) if isinstance(v, list) and k in {"machines", "workers", "operations", "assignments", "setups", "requirements", "alternatives", "events", "variants", "observations", "missing_fields", "visible_observations", "deferred_operations", "violations"} else v for k, v in value.items()}
        return value
class Window(StrictModel):
    start: StrictInt
    end: StrictInt
    @model_validator(mode="after")
    def positive(self):
        if self.start < 0 or self.end <= self.start: raise ValueError("window must be positive half-open interval")
        return self
class Requirement(StrictModel):
    sku: str
    quantity: StrictInt = Field(gt=0)
class Alternative(StrictModel):
    machine_id: str
    processing_time: StrictInt = Field(gt=0)
    workers: dict[str, StrictInt] = Field(default_factory=dict)
class Operation(StrictModel):
    operation_id: str
    job_id: str
    sequence: StrictInt = Field(ge=0)
    family: str = ""
    release: StrictInt = Field(default=0, ge=0)
    due: StrictInt | None = None
    weight: StrictInt = Field(default=1, ge=0)
    requirements: tuple[Requirement, ...] = ()
    alternatives: tuple[Alternative, ...]
    frozen: bool = False
    deferred: bool = False
class Assignment(StrictModel):
    operation_id: str
    job_id: str
    machine_id: str
    worker_id: str | None = None
    start: StrictInt = Field(ge=0)
    end: StrictInt = Field(gt=0)
    processing_time: StrictInt = Field(gt=0)
    setup_start: StrictInt = Field(ge=0)
    setup_end: StrictInt = Field(ge=0)
    setup_time: StrictInt = Field(ge=0)
    frozen: bool = False
class Setup(StrictModel):
    machine_id: str
    from_family: str
    to_family: str
    duration: StrictInt = Field(ge=0)
class Snapshot(StrictModel):
    horizon: StrictInt = Field(gt=0)
    machines: tuple[str, ...]
    workers: tuple[str, ...]
    operations: tuple[Operation, ...]
    assignments: tuple[Assignment, ...]
    initial_stock: dict[str, StrictInt] = Field(default_factory=dict)
    capacities: dict[str, StrictInt] = Field(default_factory=dict)
    setups: tuple[Setup, ...] = ()
    due_date_scale: Literal["absolute_minutes"] = "absolute_minutes"
    @model_validator(mode="after")
    def unique_ids(self):
        if len({o.operation_id for o in self.operations}) != len(self.operations): raise ValueError("duplicate operation_id")
        return self
class Event(StrictModel):
    event_id: str
    kind: Literal["machine_down", "machine_up", "worker_absent", "worker_return", "receipt", "defer"]
    at: StrictInt = Field(ge=0)
    resource_id: str | None = None
    start: StrictInt | None = None
    end: StrictInt | None = None
    sku: str | None = None
    quantity: StrictInt | None = None
    operation_id: str | None = None
class Observation(StrictModel):
    observation_id: str
    reveal_at: StrictInt = Field(ge=0)
    text: str
    kind: str
    resource_id: str | None = None
    start: StrictInt | None = None
    end: StrictInt | None = None
    sku: str | None = None
    quantity: StrictInt | None = None
    truth_event_id: str
class Variant(StrictModel):
    variant_id: str
    text: str
class PublicCase(StrictModel):
    case_id: str
    split: Literal["development", "evaluation"]
    variants: tuple[Variant, ...]
    observations: tuple[Observation, ...]
    missing_fields: tuple[str, ...]
    actionable: bool
    compound_report_diagnostic: str | None = None
class ReplayCase(StrictModel):
    case_id: str
    underlying_case_id: str
    split: Literal["development", "evaluation"]
    scenario_seed: StrictInt
    snapshot_path: str
    snapshot_sha256: str
    snapshot: Snapshot
    events: tuple[Event, ...]
    public_case: PublicCase
class ResourceState(StrictModel):
    minute: StrictInt
    machines: tuple[str, ...]
    workers: tuple[str, ...]
    unavailable_machines: dict[str, tuple[Window, ...]]
    unavailable_workers: dict[str, tuple[Window, ...]]
    stock: dict[str, StrictInt]
    visible_observations: tuple[Observation, ...]
def _sha(data: bytes) -> str: return hashlib.sha256(data).hexdigest()
_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,95}$")
def _stable_id(value: str, label: str) -> None:
    if not _ID.fullmatch(value):
        raise ValueError(f"invalid stable {label}: {value!r}")
def load_cases(corpus: Path, *, split: str) -> tuple[ReplayCase, ...]:
    if split not in {"development", "evaluation"}: raise ValueError("split must be development or evaluation")
    manifest = json.loads((corpus / "manifest.json").read_text())
    cases_bytes = (corpus / "cases.jsonl").read_bytes()
    if _sha(cases_bytes) != manifest["cases_sha256"]: raise ValueError("cases hash mismatch")
    rows = [json.loads(line) for line in cases_bytes.decode().splitlines() if line.strip()]
    ids = [row["case_id"] for row in rows]
    if len(ids) != len(set(ids)): raise ValueError("duplicate case_id")
    underlying = {}
    seeds = {}
    for row in rows:
        _stable_id(row["case_id"], "case_id")
        _stable_id(row["underlying_case_id"], "underlying_case_id")
        previous = underlying.setdefault(row["underlying_case_id"], row["split"])
        if previous != row["split"]: raise ValueError("underlying case leaks across splits")
        seed_key = (row["split"], row["scenario_seed"])
        other_split = seeds.setdefault(row["scenario_seed"], row["split"])
        if other_split != row["split"]: raise ValueError("scenario seed leaks across splits")
    result=[]
    for row in rows:
        if row["split"] != split: continue
        data=(corpus / row["snapshot_path"]).read_bytes()
        if _sha(data) != row["snapshot_sha256"]: raise ValueError(f"snapshot hash mismatch: {row['case_id']}")
        case = ReplayCase.model_validate({**row, "snapshot": Snapshot.model_validate_json(data)})
        if case.public_case.case_id != case.case_id or case.public_case.split != case.split:
            raise ValueError(f"public case identity mismatch: {case.case_id}")
        event_ids = {e.event_id for e in case.events}
        if len(event_ids) != len(case.events):
            raise ValueError(f"duplicate event_id: {case.case_id}")
        if any(o.truth_event_id not in event_ids for o in case.public_case.observations):
            raise ValueError(f"observation has unknown truth_event_id: {case.case_id}")
        for event in case.events:
            if event.kind in {"machine_down", "worker_absent"} and (not event.resource_id or event.start is None or event.end is None or event.end <= event.start):
                raise ValueError(f"malformed outage event: {event.event_id}")
            if event.kind in {"machine_up", "worker_return"} and not event.resource_id:
                raise ValueError(f"malformed restoration event: {event.event_id}")
            if event.kind == "receipt" and (not event.sku or event.quantity is None or event.quantity <= 0):
                raise ValueError(f"malformed receipt event: {event.event_id}")
        result.append(case)
    if not result: raise ValueError(f"empty corpus split: {split}")
    return tuple(result)
def state_at(case: ReplayCase, minute: int) -> ResourceState:
    """Reconstruct public observations and truth state at a clock instant.

    An outage/absence starts only when its adjudicated event occurs. A later
    restoration/return truncates that outage at its event minute. Intervals
    remain half-open, so work beginning at the return minute is available.
    """
    if minute < 0 or minute > case.snapshot.horizon:
        raise ValueError("minute outside snapshot horizon")
    down: dict[str, list[Window]] = {}
    absent: dict[str, list[Window]] = {}
    events = sorted(case.events, key=lambda e: (e.at, e.event_id))
    for event in events:
        if event.at > minute:
            break
        if event.kind in {"machine_down", "worker_absent"}:
            if event.resource_id and event.start is not None and event.end is not None:
                target = down if event.kind == "machine_down" else absent
                end = min(event.end, minute) if event.end < minute else event.end
                # Keep original interval end when still active; scoring uses truth.
                if event.start <= minute and event.start < end:
                    target.setdefault(event.resource_id, []).append(Window(start=event.start, end=end))
        elif event.kind in {"machine_up", "worker_return"} and event.resource_id:
            target = down if event.kind == "machine_up" else absent
            target[event.resource_id] = [
                Window(start=w.start, end=min(w.end, event.at))
                for w in target.get(event.resource_id, ()) if w.start < event.at
            ]
    stock = dict(case.snapshot.initial_stock)
    for event in events:
        if event.kind == "receipt" and event.at <= minute and event.sku and event.quantity is not None:
            stock[event.sku] = stock.get(event.sku, 0) + event.quantity
    visible = tuple(o for o in case.public_case.observations if o.reveal_at <= minute)
    return ResourceState(
        minute=minute,
        machines=case.snapshot.machines,
        workers=case.snapshot.workers,
        unavailable_machines={k: tuple(v) for k, v in down.items()},
        unavailable_workers={k: tuple(v) for k, v in absent.items()},
        stock=stock,
        visible_observations=visible,
    )
