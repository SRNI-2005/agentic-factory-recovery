"""DegradedLLMClient — deterministic stand-in behind the LLMClient protocol.

Simulate-page "LLM narration" toggle, OFF (default): the recovery graph's
three LLM touchpoints (translate §4.1, strategy §3.3/§4.3, explain §4.5)
are answered locally instead of by a provider, so a scripted day runs the
REAL pipeline — translate → ingest → investigate → strategy → compile →
solve → gate → commit → verify → explain — with zero network calls. The
solver alone re-plans ("auto-fix").

Node detection keys off stable substrings of each node's system prompt
(coe/agents/nodes/translate.py::_SYSTEM_PROMPT, strategy.py, explain.py);
an unknown ask raises loudly rather than guessing. Both translation paths
use the resource binding rules in coe/agents/records.py: exact IDs and
unambiguous aliases (MC-04 → M4) bind within their resource kind.
An unknown token emits
{"error": "unknown resource <token>"} so the run terminates
TRANSLATION_FAILED exactly as the live model's refusal would (§3.3 retry
then fail; zero DB mutation). Reports without an explicit identifier must
name one before deterministic recovery can proceed.
"""
import json
import re

from coe.agents.records import RecordValidationError, resolve_narrative_resource

# Stable substrings of the three node system prompts (§3.3 narrow LLM
# boundary: exactly these three nodes ever call complete()).
_TRANSLATE_MARK = "You translate factory disruption reports"
_STRATEGY_MARK = "You are a factory recovery strategist"
_EXPLAIN_MARK = "You explain factory schedule changes"

_EXPLAIN_TEXT = ("Auto-recovery committed. (LLM disabled for this run — "
                 "deterministic re-plan only.)")

_SEVERITY_KEYWORDS = [
    ("CRITICAL", ("critical", "catastrophic", "total shutdown",
                  "completely down")),
    ("HIGH", ("seized", "major", "fire", "urgent", "serious")),
    ("LOW", ("minor", "slight", "small", "brief")),
]

_WORKER_RETURN_KEYWORDS = ("back", "returns", "returned",
                           "available again", "recovered")
_WORKER_ABSENT_KEYWORDS = ("absent", "sick", "call", "out sick",
                           "unavailable", "no-show", "off")
_SHORTAGE_KEYWORDS = ("empty", "shortage", "shortfall", "short", "stuck",
                      "out of", "depleted", "exhausted")
_RESTOCK_KEYWORDS = ("restock", "restocked", "arrived", "refill", "refilled", "received")
_DURATION = re.compile(
    r"\b(?:for\s+(?:(?:about|around|approximately)\s+)?"
    r"|(?:about|around|approximately)\s+)(-?\d+)\s*(minutes?|mins?|hours?|hrs?)\b"
)


def _duration_minutes(report: str) -> int | None:
    match = _DURATION.search(report)
    if match is None:
        return None
    value, unit = match.groups()
    return int(value) * (60 if unit.startswith("h") else 1)


def _extract_section(user: str, header: str) -> list[str]:
    for line in user.splitlines():
        if line.startswith(header):
            return [x.strip() for x in
                    line[len(header):].split(",") if x.strip()]
    return []


def _report_text(user: str) -> str:
    idx = user.find("Report:")
    return user[idx + len("Report:"):].strip() if idx >= 0 else ""


def _parse_clock(user: str) -> int:
    m = re.search(r"Reference clock: minute (\d+)", user)
    return int(m.group(1)) if m else 0


def _parse_instance(user: str) -> str:
    m = re.search(r"Target instance: (.+)", user)
    return m.group(1).strip() if m else ""


def _severity(report: str) -> str:
    low = report.lower()
    for level, words in _SEVERITY_KEYWORDS:
        if any(w in low for w in words):
            return level
    return "MEDIUM"


def _mentions(report: str, keywords: tuple[str, ...]) -> bool:
    return any(re.search(rf"\b{re.escape(keyword)}\b", report) for keyword in keywords)


def _classify(kind: str, report: str) -> str | None:
    if kind == "MACHINE":
        return "MAINTENANCE" if _mentions(report, ("maintenance",)) else "FAILURE"
    if kind == "WORKER":
        if _mentions(report, _WORKER_RETURN_KEYWORDS):
            return "WORKER_RETURN"
        if _mentions(report, _WORKER_ABSENT_KEYWORDS):
            return "WORKER_ABSENT"
    if kind == "MATERIAL":
        if _mentions(report, _RESTOCK_KEYWORDS):
            return "MATERIAL_RESTOCK"
        if _mentions(report, _SHORTAGE_KEYWORDS):
            return "MATERIAL_SHORTAGE"
    return None


class DegradedLLMClient:
    """Pure, network-free LLMClient (spec §9 boundary preserved)."""

    def complete(self, *, system: str, user: str) -> str:
        if _TRANSLATE_MARK in system:
            return self._translate(user)
        if _STRATEGY_MARK in system:
            # §3.3 sanctioned no-strategy degradation.
            return json.dumps({"candidates": [], "final": True})
        if _EXPLAIN_MARK in system:
            return _EXPLAIN_TEXT
        raise RuntimeError("degraded client cannot answer unknown node")

    def _translate(self, user: str) -> str:
        report = _report_text(user)
        instance = _parse_instance(user)
        clock = _parse_clock(user)
        ids = {
            "machines": _extract_section(user, "Valid machine IDs: "),
            "workers": _extract_section(user, "Valid worker IDs: "),
            "materials": _extract_section(user, "Valid material SKUs: "),
        }
        try:
            resource = resolve_narrative_resource(report, ids)
        except RecordValidationError as exc:
            return json.dumps({"error": str(exc)})
        if resource is None and user.startswith("Confirmed resource: "):
            kind, name = user.splitlines()[0].removeprefix("Confirmed resource: ").split(" ", 1)
            resource = kind, name
        if resource is None:
            return json.dumps({"error": "include a resource ID such as M3, W3, or MAT-001"})

        kind, chosen = resource
        low = report.lower()
        event_type = _classify(kind, low)
        if event_type is None:
            return json.dumps({"error": f"could not identify the disruption for {chosen}"})
        record: dict = {
            "kind": kind, "event_type": event_type, "instance_id": instance,
            "occurred_at": clock, "severity": _severity(report),
            "narrative_excerpt": report,
        }
        if kind == "MACHINE":
            record["machine_id"] = chosen
            record["estimated_downtime"] = _duration_minutes(low)
        elif kind == "WORKER":
            record["worker_id"] = chosen
            if event_type == "WORKER_ABSENT":
                record["estimated_absence"] = _duration_minutes(low)
        else:
            record["material_sku"] = chosen
        return json.dumps(record)
