"""Translate + ingest node bodies (AI Role 1, spec §4.1).

The ONLY LLM usage here is narrative -> DisruptionRecord. Every candidate
output passes the pydantic union + DB validators before entering state;
validator errors feed back into the prompt for up to llm_max_retries
retries (§3.3), then the run aborts TRANSLATION_FAILED with zero DB
mutation. Ingestion is a SEPARATE graph node (run_ingest): it writes the
validated record through the Phase 1 ingestion function under the wire
message_id (MQTT) or a content-derived cli- id (CLI), so identical
narratives are idempotent (§4.1 tail, criterion 13).
"""
import hashlib
import json

from pydantic import ValidationError
from sqlalchemy.orm import Session

from coe.agents.evidence import EvidenceHold, bind_report, linked_event
from coe.agents.records import (
    _RESOURCE_FIELD,
    RecordValidationError,
    check_narrative_ids,
    parse_disruption_record,
    validate_record_fields,
)
from coe.agents.state import RecoveryState
from coe.config import get_settings
from coe.db.session import make_engine
from coe.mqtt.ingest import PayloadError, ingest_telemetry_event
from coe.solver.payload_builder import resolve_reference_clock

_SYSTEM_PROMPT = """You translate factory disruption reports into ONE \
structured JSON record. Output ONLY the JSON object, no prose, no code \
fences. Schema (discriminated on "kind"):
{"kind":"MACHINE","instance_id":str,"machine_id":str,\
"event_type":"FAILURE"|"MAINTENANCE","occurred_at":int>=0,\
"severity":"LOW"|"MEDIUM"|"HIGH"|"CRITICAL",\
"estimated_downtime":int|null,"narrative_excerpt":str}
{"kind":"WORKER","instance_id":str,"worker_id":str,\
"event_type":"WORKER_ABSENT"|"WORKER_RETURN","occurred_at":int>=0,\
"severity":...,"estimated_absence":int|null,"narrative_excerpt":str}
{"kind":"MATERIAL","instance_id":str,"material_sku":str,\
"event_type":"MATERIAL_SHORTAGE"|"MATERIAL_RESTOCK","occurred_at":int>=0,\
"severity":...,"narrative_excerpt":str}   (no duration field allowed)
Rules: exactly ONE disruption per record — if the report describes \
several simultaneous disruptions, output {"error":"multiple disruptions"} \
and nothing else. Resolve relative times ("two hours ago") against the \
reference clock given in the prompt; occurred_at is an absolute minute. \
The report may use natural language names (e.g. "machine one", "press 01") \
only when no explicit identifier token appears: map those loosely to the \
matching valid identifier. If the report names an explicit identifier \
(e.g. "MC-04", "M3", "W10", "MAT-001"): use the exact valid identifier, \
ignoring case. For aliases, find the unique valid identifier of the same \
resource kind with the SAME trailing digits ("MC-04" matches machine M4; \
"MAT-1" matches MAT-001). Bind to that one and output it. If the identifier \
does not resolve, reject — output {"error":"unknown resource <id>"} \
— and NEVER substitute a different identifier for it (§4.1 layer 3)."""


class TranslationFailed(RuntimeError):
    def __init__(self, narrative: str, error: str) -> None:
        super().__init__(error)
        self.narrative = narrative
        self.error = error


def build_translate_messages(narrative: str, instance_name: str,
                             clock: int,
                             valid_ids: dict[str, list[str]] | None = None,
                             ) -> tuple[str, str]:
    user = (
        f"Target instance: {instance_name}\n"
        f"Reference clock: minute {clock}\n")
    if valid_ids:
        if valid_ids.get("machines"):
            user += f"Valid machine IDs: {', '.join(valid_ids['machines'])}\n"
        if valid_ids.get("workers"):
            user += f"Valid worker IDs: {', '.join(valid_ids['workers'])}\n"
        if valid_ids.get("materials"):
            user += f"Valid material SKUs: {', '.join(valid_ids['materials'])}\n"
    user += f"Report:\n{narrative}"
    return _SYSTEM_PROMPT, user


def _extract_json(text: str) -> dict:
    """Tolerate code fences; otherwise parse directly."""
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.strip("`")
        if stripped.startswith("json"):
            stripped = stripped[4:]
    start, end = stripped.find("{"), stripped.rfind("}")
    if start < 0 or end <= start:
        raise ValueError(f"no JSON object in LLM response: {text[:200]!r}")
    return json.loads(stripped[start:end + 1])


def cli_message_id(record: dict) -> str:
    canonical = json.dumps(record, sort_keys=True, separators=(",", ":"))
    return "cli-" + hashlib.sha256(canonical.encode()).hexdigest()[:16]


def record_to_wire_payload(record: dict, *, message_id: str) -> dict:
    payload = {
        "message_id": message_id,
        "resource_kind": record["kind"],
        "instance_id": record["instance_id"],
        "event_type": record["event_type"],
        "occurred_at": record["occurred_at"],
        "severity": record.get("severity"),
        "reason": record.get("narrative_excerpt"),
    }
    if record["kind"] == "MACHINE":
        payload["machine_id"] = record["machine_id"]
        if record.get("estimated_downtime") is not None:
            payload["estimated_downtime"] = record["estimated_downtime"]
    elif record["kind"] == "WORKER":
        payload["worker_id"] = record["worker_id"]
        if record.get("estimated_absence") is not None:
            payload["estimated_absence"] = record["estimated_absence"]
    else:
        payload["material_sku"] = record["material_sku"]
    return payload


def _fetch_valid_ids(session, instance_id: int) -> dict[str, list[str]]:
    from sqlalchemy import text
    rows = session.execute(text(
        "SELECT name FROM machines WHERE instance_id = :iid ORDER BY name"
    ), {"iid": instance_id}).mappings().all()
    ids: dict[str, list[str]] = {"machines": [r["name"] for r in rows]}
    rows = session.execute(text(
        "SELECT name FROM workers WHERE instance_id = :iid ORDER BY name"
    ), {"iid": instance_id}).mappings().all()
    ids["workers"] = [r["name"] for r in rows]
    rows = session.execute(text(
        "SELECT sku FROM materials WHERE instance_id = :iid ORDER BY sku"
    ), {"iid": instance_id}).mappings().all()
    ids["materials"] = [r["sku"] for r in rows]
    return ids


def _instance_row(session, name):
    from coe.db.models.provenance import Instance

    row = (session.query(Instance)
           .filter(Instance.name == name).one_or_none())
    if row is None:
        raise ValueError(f"unknown instance {name!r}")
    return row


def run_translate(state: RecoveryState, *, client,
                  max_retries: int | None = None,
                  record_parser=None, incomplete_parser=None, prompt_addendum: str = "",
                  ground_resource: bool = False) -> RecoveryState:
    settings = get_settings()
    retries = (settings.llm_max_retries if max_retries is None
               else max_retries)
    with Session(make_engine()) as session:
        inst_row = _instance_row(session, state.instance_name)
        clock = resolve_reference_clock(session, inst_row.id,
                                        state.reference_clock)
        valid_ids = _fetch_valid_ids(session, inst_row.id)
        binding = None
        linked = None
        if ground_resource:
            try:
                linked_binding = None
                if state.evidence_message_id:
                    linked = linked_event(session, inst_row.id, state.evidence_message_id)
                    kind = linked.get("resource_kind") or "MACHINE"
                    linked_binding = (kind, linked[_RESOURCE_FIELD[kind]])
                binding = bind_report(
                    state.narrative, valid_ids,
                    aliases=settings.recovery_resource_aliases.get(state.instance_name),
                    linked=linked_binding)
            except EvidenceHold as exc:
                return state.model_copy(update={"ingest_allowed": False,
                                                "clarification_question": str(exc),
                                                "reference_clock": clock})
            except RecordValidationError as exc:
                raise TranslationFailed(state.narrative, str(exc)) from exc
        feedback = ""
        for attempt in range(1 + retries):
            system, user = build_translate_messages(
                state.narrative, state.instance_name, clock,
                valid_ids=valid_ids)
            if binding:
                user = f"Confirmed resource: {binding[0]} {binding[1]}\n" + user
            if linked:
                fields = ("event_type", "occurred_at", "estimated_downtime", "estimated_absence", "quantity")
                facts = {field: linked[field] for field in fields if field in linked}
                system += ("\nUse these linked telemetry fields when the report does not "
                           f"specify them explicitly: {json.dumps(facts, sort_keys=True)}.")
            try:
                raw = client.complete(system=system + prompt_addendum, user=user + feedback)
            except Exception as exc:      # client transport failure
                feedback = (f"\n\nDelivery to the model failed: {exc}. "
                            f"Try again.")
                continue
            try:
                data = _extract_json(raw)
                incomplete = incomplete_parser(data, state) if incomplete_parser is not None else None
                if incomplete is not None:
                    record = incomplete
                    break
                if len(data) == 1 and ("error" in data or
                        (record_parser is not None and "missing_resource" in data)):
                    raise RecordValidationError(
                        f"translator refused: {next(iter(data.values()))}")
                record = (record_parser(data) if record_parser is not None
                          else parse_disruption_record(data).model_dump())
                record = validate_record_fields(
                    record, session=session,
                    instance_name=state.instance_name)
                check_narrative_ids(
                    record, narrative=state.narrative, valid_ids=valid_ids)
                if binding:
                    bound_kind, bound_id = binding
                    if (record["kind"], record.get(_RESOURCE_FIELD[bound_kind])) != binding:
                        raise RecordValidationError(
                            f"the evidence identifies {bound_id} as the affected resource")
                if linked and any(record.get(field) != linked.get(field)
                                  for field in fields):
                    return state.model_copy(update={
                        "ingest_allowed": False, "reference_clock": clock,
                        "clarification_question": (
                            "The report disagrees with linked telemetry about the time, "
                            "duration, or event type. Confirm the incident details."),
                    })
            except (ValueError, ValidationError, RecordValidationError) \
                    as exc:
                feedback = (f"\n\nYour previous output was rejected: "
                            f"{exc}. Fix it and respond again.")
                continue
            break
        else:
            raise TranslationFailed(state.narrative,
                                    feedback.strip() or "unknown error")

    # No writes here — ingestion belongs to the `ingest` node (§3.1).
    updates = {
        "disruption_record": record,
        "reference_clock": clock,
    }
    if linked:
        updates["source_message_id"] = state.evidence_message_id
    return state.model_copy(update=updates)


def run_ingest(state: RecoveryState) -> RecoveryState:
    """`ingest` node body for BOTH entry points (§3.1, §4.1 tail).

    MQTT runs carry the wire message_id; CLI runs derive cli-{hash} from
    the validated record so identical narratives are idempotent
    (criterion 13). Duplicate deliveries are suppressed inside the shared
    Phase 1 ingestion function.
    """
    mid = state.source_message_id or cli_message_id(
        state.disruption_record)
    wire = record_to_wire_payload(state.disruption_record, message_id=mid)
    try:
        ingest_telemetry_event(wire)
    except PayloadError as exc:   # defensive: pre-validated, but be loud
        raise TranslationFailed(state.narrative, f"ingest rejected: {exc}") \
            from exc
    return state
