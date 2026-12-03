"""Policy-visible field evidence checks for replay experiments."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass


_QUESTIONS = {
    "machine_id": "Which machine is affected?",
    "worker_id": "Which worker is affected?",
    "material_sku": "Which material is affected?",
    "occurred_at": "When did the disruption occur?",
    "start": "When does the disruption start?",
    "end": "When is the disruption expected to end?",
    "estimated_downtime": "How long is the downtime expected to last?",
    "estimated_absence": "How long is the absence expected to last?",
    "event_type": "What happened to the resource?",
    "quantity": "What quantity was lost or restocked?",
}
_REQUIRED = {
    "MACHINE": ("machine_id", "occurred_at"),
    "WORKER": ("worker_id", "occurred_at"),
    "MATERIAL": ("material_sku", "occurred_at", "quantity"),
}


@dataclass(frozen=True)
class EvidenceDecision:
    accepted: bool
    sources: dict[str, str | int]
    missing_fields: tuple[str, ...] = ()
    conflicting_fields: tuple[str, ...] = ()
    question: str | None = None
    invalid_fields: tuple[str, ...] = ()
    validation_error: str | None = None


def _valid_value(field, value):
    if field in {"occurred_at", "start", "end"}:
        return type(value) is int and value >= 0
    if field in {"quantity", "estimated_downtime", "estimated_absence"}:
        return type(value) is int and value > 0
    return isinstance(value, str) and bool(value.strip())


def check_evidence(
    draft: Mapping[str, object], observations: Sequence[Mapping[str, object]],
) -> EvidenceDecision:
    """Accept only critical draft fields supported consistently by observations.

    ``observations`` must be policy-visible inputs; adjudication metadata is
    intentionally not consumed here.
    """
    critical = tuple(dict.fromkeys((*_REQUIRED.get(str(draft.get("kind")), ()),
                                   *(key for key in _QUESTIONS if key in draft))))
    missing = []
    conflicts = []
    invalid = []
    sources = {}
    for key in critical:
        values = [(observation.get("source_id", index), observation[key])
                  for index, observation in enumerate(observations)
                  if observation.get(key) is not None]
        if not values:
            missing.append(key)
            continue
        draft_value = draft.get(key)
        if any(not _valid_value(key, value) for _, value in values) or (
                draft_value is not None and not _valid_value(key, draft_value)):
            invalid.append(key)
            continue
        distinct = {value for _, value in values}
        if len(distinct) > 1:
            conflicts.append(key)
        elif draft.get(key) is None or draft.get(key) in distinct:
            sources[key] = values[0][0]
        else:
            conflicts.append(key)
    if missing or conflicts or invalid:
        target = (invalid or conflicts or missing)[0]
        return EvidenceDecision(False, sources, tuple(missing), tuple(conflicts),
                                _QUESTIONS[target], tuple(invalid))
    return EvidenceDecision(True, sources)
