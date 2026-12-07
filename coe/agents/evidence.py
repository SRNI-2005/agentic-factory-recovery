"""Ground live recovery in resource IDs, configured aliases, or linked telemetry."""

import re

from coe.agents.records import _KIND_IDS, resolve_narrative_resource


class EvidenceHold(ValueError):
    """An operator must resolve missing or conflicting incident evidence."""


def bind_report(narrative, valid_ids, *, aliases=None, linked=None):
    """Return the unique (kind, identifier) supported by available evidence."""
    explicit = resolve_narrative_resource(narrative, valid_ids)
    resources = {explicit} if explicit else set()
    for alias, (kind, name) in (aliases or {}).items():
        if alias.strip() and re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", narrative, re.I):
            resources.add((kind, name))
    if linked is not None:
        resources.add(linked)
    if not resources:
        raise EvidenceHold("Which resource is affected? Include its resource ID.")
    if len(resources) > 1:
        names = ", ".join(f"{name} ({kind.lower()})" for kind, name in sorted(resources))
        raise EvidenceHold(f"Evidence points to {names}. Which resource is affected?")
    kind, name = resources.pop()
    if name not in valid_ids.get(_KIND_IDS.get(kind, ""), ()):
        raise EvidenceHold(f"{name} is unavailable as a resource ID in this instance. Confirm the resource ID.")
    return kind, name


def linked_event(session, instance_id, message_id):
    """Load an explicitly linked wire event from the same factory instance."""
    from sqlalchemy import select

    from coe.db.models.downtime import TelemetryEvent

    events = session.scalars(select(TelemetryEvent).where(
        TelemetryEvent.instance_id == instance_id, TelemetryEvent.message_id == message_id,
    ).limit(2)).all()
    if len(events) != 1:
        raise EvidenceHold("The linked telemetry is missing or ambiguous. Check its message ID.")
    return events[0].payload_json
