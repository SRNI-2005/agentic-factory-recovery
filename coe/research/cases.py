"""Hash-verified Phase 5 cases with distinct evaluator and policy inputs."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict
from collections.abc import Collection, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Literal, TypeVar

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, PlainSerializer, StrictInt, model_validator

Split = Literal["development", "evaluation"]
_Value = TypeVar("_Value")
_FrozenMap = Annotated[
    Mapping[str, _Value],
    AfterValidator(lambda entries: MappingProxyType(dict(entries))),
    PlainSerializer(lambda entries: dict(entries)),
]
_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,95}$")
_HASH = r"^[0-9a-f]{64}$"
_ARRAY_FIELDS = {
    "machines", "workers", "operations", "assignments", "setups", "requirements",
    "alternatives", "events", "variants", "observations", "missing_fields", "references",
}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    @model_validator(mode="before")
    @classmethod
    def freeze_json_arrays(cls, value):
        if isinstance(value, dict):
            return {
                key: tuple(item) if key in _ARRAY_FIELDS and isinstance(item, list) else item
                for key, item in value.items()
            }
        return value


class Window(StrictModel):
    start: StrictInt = Field(ge=0)
    end: StrictInt = Field(gt=0)

    @model_validator(mode="after")
    def positive(self):
        if self.end <= self.start:
            raise ValueError("window must be a positive half-open interval")
        return self


class Requirement(StrictModel):
    sku: str
    quantity: StrictInt = Field(gt=0)


class Alternative(StrictModel):
    machine_id: str
    processing_time: StrictInt = Field(gt=0)
    workers: _FrozenMap[StrictInt] = Field(default_factory=dict, validate_default=True)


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
    from_family: str | None
    to_family: str
    duration: StrictInt = Field(ge=0)


class Snapshot(StrictModel):
    horizon: StrictInt = Field(gt=0)
    machines: tuple[str, ...]
    workers: tuple[str, ...]
    operations: tuple[Operation, ...]
    assignments: tuple[Assignment, ...]
    initial_stock: _FrozenMap[StrictInt] = Field(default_factory=dict, validate_default=True)
    capacities: _FrozenMap[StrictInt] = Field(default_factory=dict, validate_default=True)
    setups: tuple[Setup, ...] = ()
    machine_initial_families: _FrozenMap[str] = Field(default_factory=dict, validate_default=True)
    due_date_scale: Literal["absolute_minutes"] = "absolute_minutes"

    @model_validator(mode="after")
    def validate_references(self):
        _require_unique(self.machines, "machine")
        _require_unique(self.workers, "worker")
        _require_unique((op.operation_id for op in self.operations), "operation_id")
        _require_unique(((op.job_id, op.sequence) for op in self.operations), "job sequence")
        _require_unique((row.operation_id for row in self.assignments), "incumbent operation")
        _require_unique(
            ((row.machine_id, row.from_family, row.to_family) for row in self.setups),
            "setup transition",
        )
        machines = set(self.machines)
        workers = set(self.workers)
        if set(self.machine_initial_families) - machines or any(s.machine_id not in machines for s in self.setups):
            raise ValueError("setup references an unknown machine")
        ops = {op.operation_id: op for op in self.operations}
        for row in self.assignments:
            op = ops.get(row.operation_id)
            if op is None or row.job_id != op.job_id:
                raise ValueError(f"invalid incumbent operation reference: {row.operation_id}")
            if row.machine_id not in machines or (row.worker_id is not None and row.worker_id not in workers):
                raise ValueError(f"incumbent references an unknown resource: {row.operation_id}")
        for op in self.operations:
            _require_unique((alt.machine_id for alt in op.alternatives), "machine alternative")
            for alt in op.alternatives:
                if alt.machine_id not in machines or set(alt.workers) - workers:
                    raise ValueError(f"alternative references an unknown resource: {op.operation_id}")
                if any(duration <= 0 for duration in alt.workers.values()):
                    raise ValueError(f"nonpositive worker duration: {op.operation_id}")
        if any(quantity < 0 for quantity in (*self.initial_stock.values(), *self.capacities.values())):
            raise ValueError("initial stock and capacities must be nonnegative")
        return self


class Event(StrictModel):
    event_id: str
    kind: Literal[
        "machine_down", "machine_up", "worker_absent", "worker_return",
        "material_shortage", "receipt", "defer",
    ]
    at: StrictInt = Field(ge=0)
    known_at: StrictInt | None = Field(default=None, ge=0)
    resource_id: str | None = None
    start: StrictInt | None = Field(default=None, ge=0)
    end: StrictInt | None = Field(default=None, ge=0)
    sku: str | None = None
    quantity: StrictInt | None = Field(default=None, gt=0)
    operation_id: str | None = None

    @property
    def announcement(self) -> int:
        return self.at if self.known_at is None else self.known_at


class PolicyObservation(StrictModel):
    observation_id: str
    reveal_at: StrictInt = Field(ge=0)
    text: str
    kind: str
    resource_id: str | None = None
    start: StrictInt | None = None
    end: StrictInt | None = None
    sku: str | None = None
    quantity: StrictInt | None = None


class Observation(PolicyObservation):
    truth_event_id: str


class Variant(StrictModel):
    """A selectable report and its private per-report adjudication labels."""

    variant_id: str
    observation_id: str
    text: str
    actionable: bool
    missing_fields: tuple[str, ...]


class PublicCase(StrictModel):
    """Corpus reports and evaluator labels. Policy callers use policy_view."""

    case_id: str
    split: Split
    variants: tuple[Variant, ...]
    observations: tuple[Observation, ...]
    compound_report_diagnostic: str | None = None


class ReplayCase(StrictModel):
    case_id: str
    underlying_case_id: str
    split: Split
    scenario_seed: StrictInt = Field(ge=0)
    snapshot_path: str
    snapshot_sha256: str = Field(pattern=_HASH)
    snapshot: Snapshot
    events: tuple[Event, ...]
    public_case: PublicCase


class PolicyView(StrictModel):
    minute: StrictInt
    snapshot: Snapshot
    report: str | None
    observations: tuple[PolicyObservation, ...]


class ResourceState(StrictModel):
    minute: StrictInt
    truth_through: StrictInt
    snapshot: Snapshot
    unavailable_machines: _FrozenMap[tuple[Window, ...]]
    unavailable_workers: _FrozenMap[tuple[Window, ...]]
    material_events: tuple[Event, ...]
    deferred_starts: frozenset[str]
    committed_omissions: frozenset[str] | None

    @property
    def machines(self) -> tuple[str, ...]:
        return self.snapshot.machines

    @property
    def workers(self) -> tuple[str, ...]:
        return self.snapshot.workers


class _Counts(StrictModel):
    development: StrictInt = Field(ge=0)
    evaluation: StrictInt = Field(ge=0)
    underlying_cases: StrictInt = Field(ge=0)


class _Manifest(StrictModel):
    version: StrictInt
    corpus_id: Literal["phase5-v1"]
    cases_sha256: str = Field(pattern=_HASH)
    counts: _Counts
    interval_semantics: str
    material_semantics: str
    provenance: str
    references: tuple[str, ...]
    snapshot_hash_algorithm: Literal["sha256 of exact snapshot bytes"]
    split_rule: str


def _require_unique(values, label: str) -> None:
    seen = set()
    for value in values:
        if value in seen:
            raise ValueError(f"duplicate {label}: {value!r}")
        seen.add(value)


def _stable_id(value: str, label: str) -> None:
    if not _ID.fullmatch(value):
        raise ValueError(f"invalid stable {label}: {value!r}")


def _read_json(data: str | bytes):
    def reject_duplicates(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key!r}")
            result[key] = value
        return result

    def reject_constant(value):
        raise ValueError(f"non-JSON constant: {value}")

    return json.loads(data, object_pairs_hook=reject_duplicates, parse_constant=reject_constant)


def _snapshot_path(corpus: Path, reference: str) -> Path:
    path = Path(reference)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"invalid snapshot path: {reference}")
    resolved = (corpus / path).resolve()
    if not resolved.is_relative_to(corpus):
        raise ValueError(f"snapshot path escapes corpus: {reference}")
    return resolved


_OUTAGES = {"machine_down", "worker_absent"}
_RESTORATIONS = {"machine_up", "worker_return"}
_MACHINE_EVENTS = {"machine_down", "machine_up"}
_MATERIAL_EVENTS = {"material_shortage", "receipt"}


def _availability(events, horizon, *, require_match=False):
    down = defaultdict(list)
    absent = defaultdict(list)
    for event in events:
        target = down if event.kind in _MACHINE_EVENTS else absent
        if event.kind in _OUTAGES:
            end = min(event.end if event.end is not None else horizon, horizon)
            if event.start < end:
                target[event.resource_id].append(Window(start=event.start, end=end))
        elif event.kind in _RESTORATIONS:
            windows = target.get(event.resource_id, ())
            matched = any(window.start <= event.at <= window.end for window in windows)
            if require_match and not matched:
                raise ValueError(f"restoration has no matching outage: {event.event_id}")
            target[event.resource_id] = [
                Window(start=window.start, end=event.at)
                if window.start < event.at < window.end else window
                for window in windows
                if window.start != event.at
            ]
    return (
        {resource: tuple(windows) for resource, windows in down.items() if windows},
        {resource: tuple(windows) for resource, windows in absent.items() if windows},
    )


def _validate_case(case: ReplayCase) -> None:
    public = case.public_case
    if public.case_id != case.case_id or public.split != case.split:
        raise ValueError(f"public case identity mismatch: {case.case_id}")
    _stable_id(case.case_id, "case_id")
    _stable_id(case.underlying_case_id, "underlying_case_id")
    _require_unique((event.event_id for event in case.events), "event_id")
    _require_unique((obs.observation_id for obs in public.observations), "observation_id")
    _require_unique((variant.variant_id for variant in public.variants), "variant_id")
    for event in case.events:
        _stable_id(event.event_id, "event_id")
    for obs in public.observations:
        _stable_id(obs.observation_id, "observation_id")
    observation_ids = {obs.observation_id for obs in public.observations}
    for variant in public.variants:
        _stable_id(variant.variant_id, "variant_id")
        if variant.observation_id not in observation_ids:
            raise ValueError(f"variant has unknown observation_id: {variant.variant_id}")
        _require_unique(variant.missing_fields, "missing field")

    timestamps = [event.at for event in case.events]
    reveals = [obs.reveal_at for obs in public.observations]
    if timestamps != sorted(timestamps) or reveals != sorted(reveals):
        raise ValueError(f"events and observations must be chronological: {case.case_id}")
    event_ids = {event.event_id for event in case.events}
    if any(obs.truth_event_id not in event_ids for obs in public.observations):
        raise ValueError(f"observation has unknown truth_event_id: {case.case_id}")

    snapshot = case.snapshot
    skus = set(snapshot.initial_stock) | set(snapshot.capacities)
    skus.update(req.sku for op in snapshot.operations for req in op.requirements)
    operation_ids = {op.operation_id for op in snapshot.operations}
    if any(reveal > snapshot.horizon for reveal in reveals):
        raise ValueError(f"observation reveal outside snapshot horizon: {case.case_id}")
    for event in case.events:
        if event.at > snapshot.horizon or event.announcement > snapshot.horizon:
            raise ValueError(f"event outside snapshot horizon: {event.event_id}")
        if event.kind in _OUTAGES | _RESTORATIONS:
            resources = snapshot.machines if event.kind in _MACHINE_EVENTS else snapshot.workers
            if not event.resource_id or event.resource_id not in resources:
                raise ValueError(f"unknown event resource: {event.event_id}")
        if event.kind in _OUTAGES and (
            event.start is None or event.start >= snapshot.horizon
            or (event.end is not None and event.end <= event.start)
        ):
            raise ValueError(f"malformed outage event: {event.event_id}")
        if event.kind in _MATERIAL_EVENTS and (
            not event.sku or event.sku not in skus or event.quantity is None
        ):
            raise ValueError(f"malformed material event or unknown SKU: {event.event_id}")
        if event.kind == "defer" and event.operation_id not in operation_ids:
            raise ValueError(f"defer event has unknown operation: {event.event_id}")
        allowed = {
            "machine_down": {"resource_id", "start", "end"},
            "worker_absent": {"resource_id", "start", "end"},
            "machine_up": {"resource_id"},
            "worker_return": {"resource_id"},
            "receipt": {"sku", "quantity"},
            "material_shortage": {"sku", "quantity"},
            "defer": {"operation_id"},
        }[event.kind]
        fields = {"resource_id", "start", "end", "sku", "quantity", "operation_id"}
        if any(getattr(event, field) is not None for field in fields - allowed):
            raise ValueError(f"unexpected fields for event kind: {event.event_id}")
    _availability(case.events, snapshot.horizon, require_match=True)


def load_cases(corpus: Path, *, split: str) -> tuple[ReplayCase, ...]:
    """Validate the entire corpus before selecting the requested split."""
    if split not in {"development", "evaluation"}:
        raise ValueError("split must be development or evaluation")
    corpus = corpus.resolve()
    manifest = _Manifest.model_validate(_read_json((corpus / "manifest.json").read_bytes()))
    if manifest.version != 1:
        raise ValueError(f"unsupported corpus version: {manifest.version}")
    cases_bytes = (corpus / "cases.jsonl").read_bytes()
    if hashlib.sha256(cases_bytes).hexdigest() != manifest.cases_sha256:
        raise ValueError("cases hash mismatch")
    cases = []
    for line in cases_bytes.splitlines():
        if not line.strip():
            continue
        row = _read_json(line)
        if not isinstance(row, dict) or "snapshot" in row or not isinstance(row.get("snapshot_path"), str):
            raise ValueError("case requires a relative snapshot path")
        data = _snapshot_path(corpus, row["snapshot_path"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != row.get("snapshot_sha256"):
            raise ValueError(f"snapshot hash mismatch: {row.get('case_id')}")
        case = ReplayCase.model_validate({**row, "snapshot": _read_json(data)})
        _validate_case(case)
        cases.append(case)

    _require_unique((case.case_id for case in cases), "case_id")
    for field, label in (("underlying_case_id", "underlying case"), ("scenario_seed", "scenario seed"),
                         ("snapshot_sha256", "snapshot")):
        memberships = {}
        for case in cases:
            if memberships.setdefault(getattr(case, field), case.split) != case.split:
                raise ValueError(f"{label} leaks across splits")

    variant_splits = {}
    for case in cases:
        for variant in case.public_case.variants:
            if variant_splits.setdefault(variant.variant_id, case.split) != case.split:
                raise ValueError("variant leaks across splits")

    splits = Counter(case.split for case in cases)
    if manifest.counts.model_dump() != {
        "development": splits["development"],
        "evaluation": splits["evaluation"],
        "underlying_cases": len({case.underlying_case_id for case in cases}),
    }:
        raise ValueError("manifest counts do not match corpus")
    result = tuple(case for case in cases if case.split == split)
    if not result:
        raise ValueError(f"empty corpus split: {split}")
    return result


def _validate_minute(case: ReplayCase, minute: int) -> None:
    if type(minute) is not int or not 0 <= minute <= case.snapshot.horizon:
        raise ValueError("minute outside snapshot horizon")


def policy_view(case: ReplayCase, minute: int, *, variant_id: str | None = None) -> PolicyView:
    """Return the public snapshot, selected operator text, and revealed observations."""
    _validate_minute(case, minute)
    revealed = tuple(obs for obs in case.public_case.observations if obs.reveal_at <= minute)
    report = None
    if variant_id is not None:
        variant = next((item for item in case.public_case.variants if item.variant_id == variant_id), None)
        if variant is None:
            raise ValueError(f"unknown report variant: {variant_id}")
        if any(obs.observation_id == variant.observation_id for obs in revealed):
            report = variant.text
    return PolicyView(
        minute=minute,
        snapshot=case.snapshot,
        report=report,
        observations=tuple(
            PolicyObservation.model_validate(obs.model_dump(exclude={"truth_event_id"}))
            for obs in revealed
        ),
    )


def state_at(
    case: ReplayCase,
    minute: int,
    *,
    truth_through: int | None = None,
    committed_omissions: Collection[str] | None = None,
) -> ResourceState:
    """Build trusted truth effective or independently announced by commit.

    For execution hindsight, pass a later truth_through. The commitment clock
    and authorized deferrals still use minute. Equal-time events follow corpus
    order, and restoration at t closes active intervals at t. Persisted
    omission statuses document what was committed. Only truth authorizes them.
    """
    _validate_minute(case, minute)
    cutoff = minute if truth_through is None else truth_through
    _validate_minute(case, cutoff)
    if cutoff < minute:
        raise ValueError("truth_through precedes commit minute")
    omissions = None if committed_omissions is None else frozenset(committed_omissions)
    if omissions:
        unknown = omissions - {op.operation_id for op in case.snapshot.operations}
        if unknown:
            raise ValueError(f"unknown committed omission: {', '.join(sorted(unknown))}")
    events = tuple(
        event for event in case.events if min(event.at, event.announcement) <= cutoff
    )
    down, absent = _availability(events, case.snapshot.horizon)
    return ResourceState(
        minute=minute,
        truth_through=cutoff,
        snapshot=case.snapshot,
        unavailable_machines=down,
        unavailable_workers=absent,
        material_events=tuple(event for event in events if event.kind in _MATERIAL_EVENTS),
        committed_omissions=omissions,
        deferred_starts=frozenset(
            event.operation_id for event in events
            if event.kind == "defer" and event.at <= minute and event.announcement <= minute
        ),
    )
