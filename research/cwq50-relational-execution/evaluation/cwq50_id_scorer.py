"""Exact Freebase answer-ID scoring for frozen CWQ paired executions.

This module is intentionally downstream of plan generation and execution. It
reads gold IDs only when producing evaluator output; no generation API accepts
or receives gold-bearing manifest rows.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
from pathlib import Path
from statistics import mean
from typing import Any, Mapping, Sequence

from evaluation import cwq50_harness as harness


SCORER_CONFIG_SCHEMA = "cwq50.exact-answer-id-scoring.v1"
SCORER_CONFIG = {
    "schema": SCORER_CONFIG_SCHEMA,
    "normalization": "trim; accept canonical m./g. IDs, /m/ or /g/ paths, ns: QNames, and rdf.freebase.com/ns IRIs; preserve case; reject labels and unknown forms",
    "prediction_semantics": "deduplicated set of exact entity IDs",
    "exact_match": "normalized prediction set equals normalized gold set",
    "precision_recall_f1": "set micro-counts per question; macro-average question scores",
    "empty_sets": "both empty => exact=1 and P/R/F1=1; exactly one empty => exact=0 and P/R/F1=0",
    "hits_at_1": "first item of an explicitly supplied ranked list is in nonempty gold; null when ranking is absent or gold is empty",
    "historical_scorer_compatibility": False,
}
_CANONICAL_ID = re.compile(r"[mg]\.[a-z0-9_]+\Z")
_PATH_ID = re.compile(r"/([mg])/([a-z0-9_]+)\Z")
_RDF_ID = re.compile(r"https?://rdf\.freebase\.com/ns/([mg]\.[a-z0-9_]+)\Z")


class ExactAnswerIdError(ValueError):
    """An answer value is not an unambiguous Freebase entity ID."""


def normalize_entity_id(value: Any) -> str:
    if not isinstance(value, str):
        raise ExactAnswerIdError("entity ID must be a string")
    candidate = value.strip()
    if candidate.startswith("ns:"):
        candidate = candidate[3:]
    else:
        rdf_match = _RDF_ID.fullmatch(candidate)
        if rdf_match:
            candidate = rdf_match.group(1)
        else:
            path_match = _PATH_ID.fullmatch(candidate)
            if path_match:
                candidate = f"{path_match.group(1)}.{path_match.group(2)}"
    if not _CANONICAL_ID.fullmatch(candidate):
        raise ExactAnswerIdError("entity ID is not in a supported Freebase ID form")
    return candidate


def score_answer_ids(
    gold_answer_ids: Sequence[str],
    predicted_answer_ids: Sequence[str],
    *,
    ranked_answer_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    gold = {normalize_entity_id(value) for value in gold_answer_ids}
    predicted = {normalize_entity_id(value) for value in predicted_answer_ids}
    intersection = len(gold & predicted)
    exact = gold == predicted
    if not gold and not predicted:
        precision = recall = f1 = 1.0
    elif not gold or not predicted:
        precision = recall = f1 = 0.0
    else:
        precision = intersection / len(predicted)
        recall = intersection / len(gold)
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    if ranked_answer_ids is None or not gold:
        hits_at_1 = None
    else:
        ranking = list(dict.fromkeys(normalize_entity_id(value) for value in ranked_answer_ids))
        hits_at_1 = float(bool(ranking) and ranking[0] in gold)
    return {
        "exact_match": exact,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "hits_at_1": hits_at_1,
    }


def _read_gold_manifest(
    path: str | Path,
    *,
    expected_sha256: str = harness.FROZEN_CWQ50_MANIFEST_SHA256,
) -> tuple[tuple[str, ...], dict[str, set[str]], str]:
    manifest_path = Path(path)
    raw = manifest_path.read_bytes()
    manifest_hash = hashlib.sha256(raw).hexdigest()
    if manifest_hash != expected_sha256:
        raise harness.FrozenCohortError("manifest SHA-256 differs from the pinned scoring cohort")
    try:
        text = raw.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text, newline=""))
        rows = list(reader)
    except (UnicodeDecodeError, csv.Error) as exc:
        raise harness.FrozenCohortError("gold manifest is not valid UTF-8 CSV") from exc
    if (
        not rows
        or reader.fieldnames is None
        or len(reader.fieldnames) != len(set(reader.fieldnames))
        or "ordinal" not in reader.fieldnames
        or "question_id" not in reader.fieldnames
        or "gold_answer_ids" not in reader.fieldnames
    ):
        raise harness.FrozenCohortError("gold scoring manifest requires ordinal, question_id, and gold_answer_ids")
    ids: list[str] = []
    gold_by_id: dict[str, set[str]] = {}
    for ordinal, row in enumerate(rows, start=1):
        if row.get("ordinal") != str(ordinal):
            raise harness.FrozenCohortError("gold manifest order differs from the frozen ordinal order")
        question_id = row.get("question_id", "")
        if not question_id or question_id in gold_by_id:
            raise harness.FrozenCohortError("gold manifest question IDs must be nonempty and unique")
        try:
            raw_answers = json.loads(row["gold_answer_ids"])
        except (json.JSONDecodeError, TypeError) as exc:
            raise harness.FrozenCohortError(f"gold answer IDs for ordinal {ordinal} must be a JSON array") from exc
        if not isinstance(raw_answers, list) or any(not isinstance(value, str) for value in raw_answers):
            raise harness.FrozenCohortError(f"gold answer IDs for ordinal {ordinal} must be a string array")
        ids.append(question_id)
        gold_by_id[question_id] = {normalize_entity_id(value) for value in raw_answers}
    if len(ids) != 50:
        raise harness.FrozenCohortError("exact-ID scoring requires the frozen 50-question cohort")
    return tuple(ids), gold_by_id, manifest_hash


def _read_records(path: str | Path, question_ids: Sequence[str]) -> tuple[list[dict[str, Any]], str]:
    records, digest = harness._read_jsonl(Path(path), "paired execution records for exact-ID scoring")
    if len(records) != len(question_ids):
        raise harness.FrozenCohortError("exact-ID scoring needs one execution record per frozen question")
    for record, question_id in zip(records, question_ids):
        if record.get("question_id") != question_id or record.get("completeness") != "complete":
            raise harness.FrozenCohortError(f"exact-ID scoring requires complete records in frozen ID order; blocked at {question_id}")
        ranked = record.get("ranked_answer_ids")
        if ranked is not None and (
            not isinstance(ranked, list)
            or any(not isinstance(value, str) or not value.strip() for value in ranked)
        ):
            raise harness.FrozenCohortError(f"{question_id} ranking must be null or an ordered list of IDs")
    return records, digest


def build_score_bundle(
    *,
    manifest_path: str | Path,
    plan_set_path: str | Path,
    control_path: str | Path,
    treatment_path: str | Path,
    scorer_config_path: str | Path,
    expected_manifest_sha256: str = harness.FROZEN_CWQ50_MANIFEST_SHA256,
) -> dict[str, Any]:
    question_ids, gold_by_id, manifest_hash = _read_gold_manifest(
        manifest_path,
        expected_sha256=expected_manifest_sha256,
    )
    plans, _ = harness.validate_plan_set(plan_set_path, question_ids)
    control, control_hash = _read_records(control_path, question_ids)
    treatment, treatment_hash = _read_records(treatment_path, question_ids)
    for method_records in (control, treatment):
        for record, question_id in zip(method_records, question_ids):
            if (
                record.get("schema") != harness.EXECUTION_RECORD_SCHEMA
                or record.get("plan_sha256") != plans[question_id].sha256
                or "typed_result_rows" not in record
                or "ranked_answer_ids" not in record
            ):
                raise harness.FrozenCohortError(f"{question_id} {record.get('run_id', 'run')} is not a pinned execution record v2")
    scorer_hash = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    config_bytes = Path(scorer_config_path).read_bytes()
    config_value = json.loads(config_bytes)
    if config_value != SCORER_CONFIG:
        raise harness.FrozenCohortError("scorer config does not match the pinned exact-ID contract")
    config_hash = hashlib.sha256(config_bytes).hexdigest()

    def answer_ids(record: Mapping[str, Any], answer_name: str) -> list[str]:
        values: list[str] = []
        for index, result_row in enumerate(record.get("typed_result_rows", []), start=1):
            bindings = result_row.get("bindings")
            if not isinstance(bindings, dict) or answer_name not in bindings:
                raise harness.FrozenCohortError("execution row omits the plan answer variable")
            answer = harness._parse_binding(bindings[answer_name], f"scored answer {index}")
            if answer.kind != harness.ValueKind.URI:
                raise harness.FrozenCohortError("exact entity-ID scoring accepts URI answer bindings only")
            values.append(normalize_entity_id(answer.value))
        return list(dict.fromkeys(values))

    rows = []
    for index, question_id in enumerate(question_ids):
        answer_name = plans[question_id].answer.name
        left = answer_ids(control[index], answer_name)
        right = answer_ids(treatment[index], answer_name)
        left_ranked = control[index].get("ranked_answer_ids")
        right_ranked = treatment[index].get("ranked_answer_ids")
        if left_ranked is not None and not {
            normalize_entity_id(value) for value in left_ranked
        } <= set(left):
            raise harness.FrozenCohortError(f"{question_id} control ranking contains an answer outside the typed result set")
        if right_ranked is not None and not {
            normalize_entity_id(value) for value in right_ranked
        } <= set(right):
            raise harness.FrozenCohortError(f"{question_id} treatment ranking contains an answer outside the typed result set")
        rows.append({
            "question_id": question_id,
            "control": score_answer_ids(
                sorted(gold_by_id[question_id]),
                left,
                ranked_answer_ids=left_ranked,
            ),
            "treatment": score_answer_ids(
                sorted(gold_by_id[question_id]),
                right,
                ranked_answer_ids=right_ranked,
            ),
        })
    return {
        "schema": harness.SCORE_BUNDLE_SCHEMA,
        "manifest_sha256": manifest_hash,
        "scorer_sha256": scorer_hash,
        "config_sha256": config_hash,
        "control_records_sha256": control_hash,
        "treatment_records_sha256": treatment_hash,
        "rows": rows,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--plans", required=True)
    parser.add_argument("--control", required=True)
    parser.add_argument("--treatment", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    output_path = Path(args.output)
    if output_path.exists():
        raise SystemExit(f"refusing to overwrite existing score output: {output_path}")
    bundle = build_score_bundle(
        manifest_path=args.manifest,
        plan_set_path=args.plans,
        control_path=args.control,
        treatment_path=args.treatment,
        scorer_config_path=args.config,
    )
    output_path.write_text(
        json.dumps(bundle, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
