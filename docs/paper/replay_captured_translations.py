"""Evaluate saved single-call translations on the authored Phase 5 replay."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from coe.agents.nodes.translate import _extract_json
from coe.config import get_settings
from coe.research.cases import load_cases
from coe.research.replay import run_replay
from coe.research.replay_db import DatabaseReplayAdapter


def prompt_key(system, user):
    heading, separator, body = user.partition("\n")
    prefix = "Target instance: "
    if not separator or not heading.startswith(prefix):
        raise ValueError("Translation prompt has no target instance")
    return (system, body), heading.removeprefix(prefix)


class CapturedCompletions:
    def __init__(self, rows):
        self.completions = {}
        for row in rows:
            key, target = prompt_key(row["system"], row["user"])
            if key in self.completions:
                raise ValueError("Capture contains a duplicate normalized prompt")
            self.completions[key] = (target, row)

    def complete(self, *, system, user):
        key, target = prompt_key(system, user)
        if key not in self.completions:
            raise ValueError("No saved completion for this translation prompt")
        source, row = self.completions[key]
        if row["status"] != "ok":
            raise ValueError(f"Capture ended with status {row['status']}")
        raw = row["response"]["text"]
        if not raw:
            return ""
        try:
            response = _extract_json(raw)
        except ValueError:
            return raw
        if isinstance(response, dict) and response.get("instance_id") == source:
            response["instance_id"] = target
            return json.dumps(response, ensure_ascii=False)
        return raw


class CachedTranslationReplay(DatabaseReplayAdapter):
    def __init__(self, completions):
        super().__init__()
        self.completions = completions

    def _provider(self, client_mode, policy):
        if policy == "llm_translation":
            return self.completions, {"provider": "paper_capture"}
        return None, None

    def run_trajectory(self, case, **kwargs):
        rows = super().run_trajectory(case, **kwargs)
        for row in rows:
            for response in row.get("responses", ()):
                if response["source"] == "live":
                    response["source"] = "cached"
        return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if get_settings().llm_max_retries != 0:
        parser.error("set LLM_MAX_RETRIES=0 to match the single-call protocol")
    capture_bytes = args.capture.read_bytes()
    header, *rows = map(json.loads, capture_bytes.splitlines())
    cases = load_cases(args.corpus, split="evaluation")
    expected_ids = {variant.variant_id for case in cases for variant in case.public_case.variants}
    corpus_digest = sha256((args.corpus / "cases.jsonl").read_bytes()).hexdigest()
    if header["scope"] != "authored_evaluation" or header["corpus_sha256"] != corpus_digest:
        parser.error("capture must match the authored evaluation corpus")
    captured_ids = [variant_id for row in rows for variant_id in row["variant_ids"]]
    if len(captured_ids) != len(expected_ids) or set(captured_ids) != expected_ids:
        parser.error("capture must cover each evaluation variant exactly once")
    if args.out.exists():
        parser.error("output already exists")
    provenance = {"corpus_path": str(args.corpus), "cases_sha256": corpus_digest,
                  "split": "evaluation", "provider_calls": 0,
                  "capture_sha256": sha256(capture_bytes).hexdigest(),
                  "capture_model": header["model"], "revision": header["source_revision"],
                  "translation_source": "cached"}
    run_replay(cases, repeats=1, seed=17, client_mode="scripted",
               evidence_modes=(False, True), policies=("structured", "deterministic_text",
                                                       "llm_translation"),
               adapter=CachedTranslationReplay(CapturedCompletions(rows)),
               provenance=provenance, output=args.out)


if __name__ == "__main__":
    main()
