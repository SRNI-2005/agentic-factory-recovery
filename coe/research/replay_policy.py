"""Policy clients and replay-only extensions to the disruption schema."""

import hashlib
import json
import re

from coe.agents.records import parse_disruption_record

_EVENT_TYPES = {
    "machine_down": ("MACHINE", "machine_id", "FAILURE"),
    "machine_up": ("MACHINE", "machine_id", "RESTORE"),
    "worker_absent": ("WORKER", "worker_id", "WORKER_ABSENT"),
    "worker_return": ("WORKER", "worker_id", "WORKER_RETURN"),
    "material_shortage": ("MATERIAL", "material_sku", "MATERIAL_SHORTAGE"),
    "receipt": ("MATERIAL", "material_sku", "MATERIAL_RESTOCK"),
}

PROMPT_ADDENDUM = (
    "\nReplay additionally accepts MACHINE event_type RESTORE and an optional positive "
    "integer quantity for MATERIAL. occurred_at is the effective time of the loss, "
    "delivery or restoration, even if it is reported at another time. "
    "Omit an unstated duration or quantity. Return an error for unidentified resources."
)

# Scripted completions are authored for exact report texts, independently of
# both the evidence attachments and the adjudicated events.
_COMPLETIONS = {
    "Machine M2 down from minute 5 through 20": ("machine_down", "M2", 5, 20, None),
    "W1 returns at minute 10": ("worker_return", "W1", 10, None, None),
    "Resin delivery arrives at minute 5": ("receipt", "RESIN", 5, None, None),
    "M3 unavailable from 2 to 16": ("machine_down", "M3", 2, 16, None),
    "W1 absent until minute 13": ("worker_absent", "W1", 1, 13, None),
    "Three BOLT arrive at minute 6": ("receipt", "BOLT", 6, None, 3),
    "M1 outage reported from minute 4 through minute 12": ("machine_down", "M1", 4, 12, None),
    "One unit of STEEL was damaged and discarded at minute 5": (
        "material_shortage", "STEEL", 5, None, 1),
    "W2 returns at minute 18": ("worker_return", "W2", 18, None, None),
    "Three STEEL arrive at minute 10": ("receipt", "STEEL", 10, None, 3),
    "Two units of RESIN spoiled and were discarded at minute 3": (
        "material_shortage", "RESIN", 3, None, 2),
    "Two replacement units of RESIN are due at minute 12": ("receipt", "RESIN", 12, None, 2),
    "A machine fault; identity needs confirmation": ("machine_down", "M1", 0, None, None),
    "Resin restock at minute 12": ("receipt", "RESIN", 12, None, None),
    "M1 restored at minute 22": ("machine_up", "M1", 22, None, None),
}
_NUMBERS = {"one": 1, "two": 2, "three": 3}


INCOMPLETE_PROMPT = (
    '\nIf the kind is clear but you cannot identify the affected resource, '
    'output only {"missing_resource":"MACHINE"|"WORKER"|"MATERIAL"}.'
)
_RESOURCE_FIELDS = {kind: field for kind, field, _ in _EVENT_TYPES.values()}


def incomplete_record(data, state):
    if set(data) != {"missing_resource"} or not isinstance(data["missing_resource"], str):
        return None
    kind = data["missing_resource"]
    field = _RESOURCE_FIELDS.get(kind)
    if field is None:
        return None
    return {"kind": kind, field: None, "occurred_at": None, "event_type": None,
            "instance_id": state.instance_name, "severity": "HIGH",
            "narrative_excerpt": state.narrative}


def event_record(kind, resource, occurred, end, quantity, *, instance, text="replay"):
    group, field, event_type = _EVENT_TYPES[kind]
    row = {"kind": group, field: resource, "event_type": event_type,
           "instance_id": instance, "occurred_at": occurred,
           "severity": "HIGH", "narrative_excerpt": text}
    if end is not None and kind in {"machine_down", "worker_absent"}:
        duration_key = "estimated_downtime" if group == "MACHINE" else "estimated_absence"
        row[duration_key] = end - occurred
    if group == "MATERIAL" and quantity is not None:
        row["quantity"] = quantity
    return row


def parse_replay_record(data):
    quantity = data.get("quantity")
    base = dict(data)
    is_material = base.get("kind") == "MATERIAL"
    if is_material:
        base.pop("quantity", None)
        if quantity is not None and (type(quantity) is not int or quantity <= 0):
            raise ValueError("quantity must be a positive integer")
    restore = base.get("kind") == "MACHINE" and base.get("event_type") == "RESTORE"
    if restore:
        base["event_type"] = "FAILURE"
    result = parse_disruption_record(base).model_dump(exclude_none=True)
    if restore:
        result["event_type"] = "RESTORE"
        result.pop("estimated_downtime", None)
    if is_material:
        result["quantity"] = quantity
    return result


def text_fields(text, resources):
    """Read explicit identifiers, clock references and quantities from public text."""
    phrases = text.lower()
    matching = [(category, name) for category, names in resources.items() for name in names
                if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text, re.IGNORECASE)]
    if len(matching) != 1:
        return None
    category, resource = matching[0]
    if category == "machines":
        kind = ("machine_up" if re.search(r"restored|back online|returns", phrases)
                else "machine_down")
    elif category == "workers":
        kind = ("worker_return" if re.search(r"return|back", phrases) else "worker_absent")
    else:
        kind = ("material_shortage" if re.search(r"spoiled|discarded|short|damaged|empty|dry|out of|exhausted", phrases)
                else "receipt")

    interval = re.search(r"from (?:minute )?(\d+) (?:through|to|until) (?:minute )?(\d+)", phrases)
    time = re.search(r"(?:at|until) minute (\d+)", phrases)
    if interval:
        start, end = map(int, interval.groups())
    elif time and "until" in time[0] and kind in {"machine_down", "worker_absent"}:
        start, end = None, int(time[1])
    else:
        start, end = (int(time[1]) if time else None), None
    amount = re.search(r"^(one|two|three|\d+)\s+", phrases) if category == "materials" else None
    quantity = (_NUMBERS[amount[1]] if amount[1] in _NUMBERS else int(amount[1])) if amount else None
    return kind, resource, start, end, quantity


class PolicyClient:
    """Route only configured roles to a provider and count actual calls."""

    def __init__(self, *, role, instance, text="", minute=0, resources=None,
                 live_client=None, provider=None, strategy=()):
        self.role = role
        self.instance = instance
        self.text = text
        self.minute = minute
        self.resources = resources or {}
        self.live_client = live_client
        self.provider = provider
        self.strategy = strategy
        self.responses = []

    def complete(self, *, system, user):
        source = ("live" if self.live_client is not None else
                  "deterministic" if self.role == "deterministic" else "scripted")
        entry = {"role": self.role, "source": source}
        if self.provider is not None:
            entry["provider"] = self.provider
        self.responses.append(entry)
        if self.live_client is not None:
            response = self.live_client.complete(system=system, user=user)
        elif self.role == "deterministic":
            fields = text_fields(self.text, self.resources)
            kind = re.search(r"\b(machine|worker|material)\b", self.text, re.IGNORECASE)
            response = (json.dumps({"missing_resource": kind[1].upper()})
                        if fields is None and kind else self._translate(fields))
        elif self.role == "translation":
            response = self._translate(_COMPLETIONS.get(self.text))
        elif self.role == "strategy":
            response = json.dumps({"candidates": list(self.strategy), "final": True})
        else:
            response = "Replay recovery complete."
        canonical = response.replace(self.instance, "<instance>")
        entry["completion_sha256"] = hashlib.sha256(canonical.encode()).hexdigest()
        return response

    def _translate(self, fields):
        if fields is None:
            return '{"error":"no unambiguous translation for the report"}'
        kind, resource, start, end, quantity = fields
        occurred = self.minute if start is None else start
        return json.dumps(event_record(kind, resource, occurred, end, quantity,
                                       instance=self.instance, text=self.text))
