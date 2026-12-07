"""Capture the scripted corpus's public prompts using live Gemini, without solving."""

import argparse
from datetime import UTC, datetime
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from time import monotonic, sleep as pause


MODEL = "gemini-3.5-flash-lite"
RPM = 10
PILOT_CLOCK = 480


def capture(reports, send, *, rpm, clock=monotonic, sleep=pause):
    """Yield one row per attempted request, stopping on an explicit quota error."""
    next_start = clock()
    for report in reports:
        sleep(max(0, next_start - clock()))
        started = clock()
        next_start = started + 60 / rpm
        row = {**report, "started_at": datetime.now(UTC).isoformat()}
        try:
            row.update(status="ok", response=send(report["system"], report["user"]))
        except Exception as error:
            code = getattr(error, "code", None)
            row.update(status="rate_limited" if code == 429 else "error",
                       error_type=type(error).__name__,
                       http_status=code if isinstance(code, int) else None)
        row["service_seconds"] = clock() - started
        yield row
        if row["status"] == "rate_limited":
            break


def pilot_reports(corpus):
    from coe.agents.nodes.translate import build_translate_messages
    from coe.research.replay_policy import INCOMPLETE_PROMPT, PROMPT_ADDENDUM

    cases = [json.loads(line) for line in corpus.read_text().splitlines() if line]
    if not 1 <= len(cases) <= 12 or len({case["case_id"] for case in cases}) != len(cases):
        raise ValueError("pilot requires one to twelve unique reports")
    for case in sorted(cases, key=lambda item: item["case_id"]):
        resources = case["resources"]
        system, user = build_translate_messages(
            case["narrative"], f"paper-{case['case_id']}", PILOT_CLOCK,
            valid_ids={"machines": resources["machines"], "workers": resources["workers"],
                       "materials": resources["skus"]},
        )
        yield {"id": case["case_id"], "kind": case["kind"],
               "system": system + PROMPT_ADDENDUM + INCOMPLETE_PROMPT, "user": user}


def authored_reports(corpus):
    from coe.agents.nodes.translate import build_translate_messages
    from coe.research.cases import load_cases
    from coe.research.replay_db import _resources
    from coe.research.replay_policy import INCOMPLETE_PROMPT, PROMPT_ADDENDUM

    unique = {}
    for case in load_cases(corpus, split="evaluation"):
        resources = {kind: sorted(ids) for kind, ids in _resources(case).items()}
        observations = {obs.observation_id: obs for obs in case.public_case.observations}
        for variant in case.public_case.variants:
            observation = observations[variant.observation_id]
            system, user = build_translate_messages(
                variant.text, f"paper-{variant.variant_id}", observation.reveal_at,
                valid_ids=resources)
            system += PROMPT_ADDENDUM + INCOMPLETE_PROMPT
            key = (system, user.split("\n", 1)[1])
            if key in unique:
                unique[key]["variant_ids"].append(variant.variant_id)
            else:
                unique[key] = {"id": variant.variant_id, "kind": observation.kind,
                               "variant_ids": [variant.variant_id],
                               "system": system, "user": user}
    return list(unique.values())


def main():
    from google import genai
    from google.genai import types
    from coe.config import Settings

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--protocol", choices=("pilot", "authored"), default="pilot")
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.protocol == "authored":
        reports = list(authored_reports(args.corpus))
        manifest = args.corpus / "cases.jsonl"
        scope = "authored_evaluation"
        if not 1 <= len(reports) <= 144:
            parser.error("authored capture allows between 1 and 144 evaluations")
    else:
        reports = list(pilot_reports(args.corpus))
        manifest = args.corpus
        scope = "development_pilot"
    settings = Settings(_env_file=args.env_file)
    if not settings.google_api_key:
        parser.error("set GOOGLE_API_KEY for the Gemini Developer API")
    if settings.llm_model != MODEL or settings.llm_provider not in ("gemini", "google"):
        parser.error(f"the paper pilot is pinned to {MODEL}")
    with genai.Client(
        api_key=settings.google_api_key,
        http_options=types.HttpOptions(
            timeout=20000, retry_options=types.HttpRetryOptions(attempts=1)),
    ) as client:
        def send(system, user):
            result = client.models.generate_content(
                model=MODEL, contents=user,
                config=types.GenerateContentConfig(
                    system_instruction=system, temperature=settings.llm_temperature),
            )
            usage = result.usage_metadata
            return {"text": result.text,
                    "input_tokens": usage.prompt_token_count if usage else None,
                    "output_tokens": usage.candidates_token_count if usage else None,
                    "thinking_tokens": usage.thoughts_token_count if usage else None,
                    "model_version": result.model_version}

        with args.out.open("x") as stream:
            header = {"type": "provenance", "model": MODEL, "rpm": RPM,
                      "temperature": settings.llm_temperature, "report_count": len(reports),
                      "corpus_sha256": sha256(manifest.read_bytes()).hexdigest(),
                      "source_revision": subprocess.check_output(
                          ["git", "rev-parse", "HEAD"], text=True).strip(),
                      "public_clock": PILOT_CLOCK if args.protocol == "pilot" else None,
                      "scope": scope}
            print(json.dumps(header, sort_keys=True), file=stream, flush=True)
            for row in capture(reports, send, rpm=RPM):
                print(json.dumps(row, sort_keys=True), file=stream, flush=True)


if __name__ == "__main__":
    main()
