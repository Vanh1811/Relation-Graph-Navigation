"""Validate gold-free frozen-CWQ plans and compare paired saved executions.

This module is deliberately an offline artifact reader. It never calls a model,
Freebase, SPARQL, or a scorer. For scoring, it hashes but does not execute the
pinned scorer files, then consumes their bundle only after the gold-free inputs
and paired execution artifacts validate.
"""

from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import re
from statistics import mean, median
from typing import Any, Mapping, Sequence

from relational.bindings import BindingValue, ValueKind
from relational.plan import And, Compare, Direction, PlanNode, RelationAtom, RelationalPlan, Variable, relation_atom_key
from diagnostics.trace_contract import validate_trace_events


FROZEN_CWQ50_MANIFEST_SHA256 = "82f9ecac5450357e55962cf2c8e65c3e86c9d64f2021e065f713b8db623e869f"
PLAN_INPUT_SCHEMA = "cwq50.gold-free-plan-input.v1"
PAIRED_CONFIG_SCHEMA = "cwq50.paired-execution-config.v1"
EXECUTION_RECORD_SCHEMA = "cwq50.paired-execution-record.v2"
SCORE_BUNDLE_SCHEMA = "cwq50.paired-score-bundle.v2"
COMPLETENESS_STATES = {"complete", "truncated", "partial", "timeout", "failed", "missing", "unknown"}
HASH_RE = re.compile(r"[0-9a-f]{64}\Z")
COMMIT_RE = re.compile(r"[0-9a-f]{40,64}\Z")


class FrozenCohortError(ValueError):
    """A supplied artifact cannot be paired to the frozen CWQ-50 contract."""


def canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _file_sha256(path: str | Path, context: str) -> str:
    try:
        return _sha256(Path(path).read_bytes())
    except OSError as exc:
        raise FrozenCohortError(f"cannot read {context}") from exc


def _require_sha(value: Any, field: str) -> str:
    if not isinstance(value, str) or not HASH_RE.fullmatch(value):
        raise FrozenCohortError(f"{field} must be a lowercase SHA-256 digest")
    return value


def _require_commit(value: Any, field: str) -> str:
    if not isinstance(value, str) or not COMMIT_RE.fullmatch(value):
        raise FrozenCohortError(f"{field} must be a full Git commit hash")
    return value


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise FrozenCohortError(f"duplicate JSON object key: {key}")
        result[key] = value
    return result


def _json_loads(raw: str, context: str) -> Any:
    try:
        return json.loads(
            raw,
            object_pairs_hook=_unique_object,
            parse_constant=lambda value: (_ for _ in ()).throw(
                FrozenCohortError(f"non-finite JSON number in {context}: {value}")
            ),
        )
    except (json.JSONDecodeError, UnicodeError) as exc:
        raise FrozenCohortError(f"invalid JSON in {context}") from exc


def _read_json(path: Path, context: str) -> Any:
    try:
        return _json_loads(path.read_text(encoding="utf-8"), context)
    except OSError as exc:
        raise FrozenCohortError(f"cannot read {context}") from exc


def _read_jsonl(path: Path, context: str) -> tuple[list[dict[str, Any]], str]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise FrozenCohortError(f"cannot read {context}") from exc
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise FrozenCohortError(f"{context} must be UTF-8") from exc
    records: list[dict[str, Any]] = []
    for index, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            raise FrozenCohortError(f"{context} contains a blank line at {index}")
        value = _json_loads(line, f"{context} line {index}")
        if not isinstance(value, dict):
            raise FrozenCohortError(f"{context} line {index} must be a JSON object")
        records.append(value)
    return records, _sha256(raw)


def load_frozen_manifest(
    path: str | Path,
    *,
    expected_sha256: str = FROZEN_CWQ50_MANIFEST_SHA256,
) -> tuple[str, ...]:
    """Verify exact manifest bytes and extract only ordinal and question ID.

    The manifest may carry additional cohort fields. They are ignored and never
    returned to the plan-input or plan validator.
    """
    manifest_path = Path(path)
    try:
        raw = manifest_path.read_bytes()
    except OSError as exc:
        raise FrozenCohortError("cannot read frozen cohort manifest") from exc
    actual_hash = _sha256(raw)
    if actual_hash != expected_sha256:
        raise FrozenCohortError("manifest SHA-256 differs from the frozen CWQ-50 fingerprint")
    try:
        stream = io.StringIO(raw.decode("utf-8"), newline="")
        reader = csv.reader(stream)
        header = next(reader)
    except (UnicodeDecodeError, StopIteration, csv.Error) as exc:
        raise FrozenCohortError("manifest is not a readable UTF-8 CSV") from exc
    if len(header) != len(set(header)) or "ordinal" not in header or "question_id" not in header:
        raise FrozenCohortError("manifest must contain unique ordinal and question_id columns")
    ordinal_index = header.index("ordinal")
    question_id_index = header.index("question_id")
    question_ids: list[str] = []
    try:
        for ordinal, row in enumerate(reader, start=1):
            if len(row) != len(header):
                raise FrozenCohortError("manifest row width differs from its header")
            if row[ordinal_index] != str(ordinal):
                raise FrozenCohortError("manifest ordinals must remain in frozen 1–50 order")
            question_id = row[question_id_index]
            if not question_id.strip():
                raise FrozenCohortError("manifest question IDs must be non-empty")
            question_ids.append(question_id)
    except csv.Error as exc:
        raise FrozenCohortError("manifest CSV is malformed") from exc
    if len(question_ids) != 50 or len(set(question_ids)) != 50:
        raise FrozenCohortError("frozen CWQ manifest must contain exactly 50 unique ordered IDs")
    return tuple(question_ids)


def _require_exact_keys(value: Mapping[str, Any], expected: set[str], context: str) -> None:
    if set(value) != expected:
        missing = sorted(expected - set(value))
        extra = sorted(set(value) - expected)
        raise FrozenCohortError(f"{context} fields mismatch; missing={missing}, extra={extra}")


def validate_plan_inputs(path: str | Path, question_ids: Sequence[str]) -> str:
    """Validate ordered question/topic inputs without accepting gold-bearing fields."""
    records, file_hash = _read_jsonl(Path(path), "gold-free plan inputs")
    if len(records) != len(question_ids):
        raise FrozenCohortError("gold-free plan inputs must contain one row per frozen question")
    for index, (record, expected_id) in enumerate(zip(records, question_ids), start=1):
        _require_exact_keys(
            record,
            {"schema", "question_id", "question_text", "topic_entity_ids"},
            f"gold-free plan input {index}",
        )
        if record["schema"] != PLAN_INPUT_SCHEMA:
            raise FrozenCohortError(f"gold-free plan input {index} has an unsupported schema")
        if record["question_id"] != expected_id:
            raise FrozenCohortError("gold-free plan input IDs differ from manifest order")
        if not isinstance(record["question_text"], str) or not record["question_text"].strip():
            raise FrozenCohortError(f"gold-free plan input {index} needs question text")
        topics = record["topic_entity_ids"]
        if (
            not isinstance(topics, list)
            or any(not isinstance(topic, str) or not topic.strip() for topic in topics)
        ):
            raise FrozenCohortError(f"gold-free plan input {index} has invalid topic entity IDs")
    return file_hash


def _plan_atoms(node: PlanNode) -> tuple[RelationAtom, ...]:
    if isinstance(node, RelationAtom):
        return (node,)
    if isinstance(node, And):
        return (*_plan_atoms(node.left), *_plan_atoms(node.right))
    if isinstance(node, Compare):
        return _plan_atoms(node.input)
    raise FrozenCohortError("paired conjunction comparison accepts only relation atoms joined by AND")


def validate_plan_set(path: str | Path, question_ids: Sequence[str]) -> tuple[dict[str, RelationalPlan], str]:
    records, file_hash = _read_jsonl(Path(path), "typed plan set")
    if len(records) != len(question_ids):
        raise FrozenCohortError("typed plan set must contain exactly one plan per frozen question")
    plans: dict[str, RelationalPlan] = {}
    for index, (record, expected_id) in enumerate(zip(records, question_ids), start=1):
        _require_exact_keys(record, {"question_id", "plan", "plan_sha256"}, f"typed plan {index}")
        question_id = record["question_id"]
        if question_id != expected_id or question_id in plans:
            raise FrozenCohortError("typed plan IDs must match the frozen manifest exactly and in order")
        plan_hash = _require_sha(record["plan_sha256"], f"typed plan {index} plan_sha256")
        try:
            plan = RelationalPlan.from_dict(record["plan"])
        except (TypeError, ValueError) as exc:
            raise FrozenCohortError(f"typed plan {index} fails relational schema validation") from exc
        if plan.sha256 != plan_hash:
            raise FrozenCohortError(f"typed plan {index} hash does not match its canonical plan")
        if not isinstance(plan.answer, Variable) or plan.answer.name not in plan.variables:
            raise FrozenCohortError(f"typed plan {index} must answer a declared variable")
        _plan_atoms(plan.root)
        plans[question_id] = plan
    return plans, file_hash


def _validate_config(value: Any, *, manifest_sha256: str, plan_inputs_sha256: str, plan_set_sha256: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise FrozenCohortError("paired execution config must be a JSON object")
    _require_exact_keys(
        value,
        {
            "schema",
            "manifest_sha256",
            "plan_inputs_sha256",
            "plan_set_sha256",
            "plan_generation",
            "shared_execution_config_sha256",
            "conditions",
            "scorer",
        },
        "paired execution config",
    )
    if value["schema"] != PAIRED_CONFIG_SCHEMA:
        raise FrozenCohortError("paired execution config schema is unsupported")
    for key, expected in (
        ("manifest_sha256", manifest_sha256),
        ("plan_inputs_sha256", plan_inputs_sha256),
        ("plan_set_sha256", plan_set_sha256),
    ):
        if _require_sha(value[key], key) != expected:
            raise FrozenCohortError(f"paired execution config {key} does not match the supplied artifact")
    generation = value["plan_generation"]
    if not isinstance(generation, dict):
        raise FrozenCohortError("plan_generation must be an object")
    _require_exact_keys(generation, {"commit_sha", "config_sha256"}, "plan_generation")
    _require_commit(generation["commit_sha"], "plan_generation.commit_sha")
    _require_sha(generation["config_sha256"], "plan_generation.config_sha256")
    _require_sha(value["shared_execution_config_sha256"], "shared_execution_config_sha256")
    conditions = value["conditions"]
    if not isinstance(conditions, dict):
        raise FrozenCohortError("conditions must be an object")
    _require_exact_keys(conditions, {"control", "treatment"}, "conditions")
    for name, strategy in (("control", "per_atom"), ("treatment", "conjunction")):
        condition = conditions[name]
        if not isinstance(condition, dict):
            raise FrozenCohortError(f"{name} condition must be an object")
        _require_exact_keys(condition, {"strategy", "commit_sha", "config_sha256"}, f"{name} condition")
        if condition["strategy"] != strategy:
            raise FrozenCohortError(f"{name} must use the frozen {strategy} execution strategy")
        _require_commit(condition["commit_sha"], f"{name}.commit_sha")
        _require_sha(condition["config_sha256"], f"{name}.config_sha256")
    scorer = value["scorer"]
    if not isinstance(scorer, dict):
        raise FrozenCohortError("scorer must be an object")
    _require_exact_keys(scorer, {"scorer_sha256", "config_sha256"}, "scorer")
    _require_sha(scorer["scorer_sha256"], "scorer.scorer_sha256")
    _require_sha(scorer["config_sha256"], "scorer.config_sha256")
    return value


def _parse_binding(value: Any, context: str) -> BindingValue:
    if not isinstance(value, dict):
        raise FrozenCohortError(f"{context} must be a typed RDF value")
    _require_exact_keys(value, {"kind", "value", "datatype", "language"}, context)
    try:
        return BindingValue(
            value=value["value"],
            kind=ValueKind(value["kind"]),
            datatype=value["datatype"],
            language=value["language"],
        )
    except (TypeError, ValueError) as exc:
        raise FrozenCohortError(f"{context} is not a valid typed RDF value") from exc


def _resolve_term(term: Variable | BindingValue, bindings: Mapping[str, BindingValue]) -> BindingValue:
    if isinstance(term, Variable):
        try:
            return bindings[term.name]
        except KeyError as exc:
            raise FrozenCohortError(f"result binding is missing plan variable {term.name!r}") from exc
    return term


def _expected_atom_sources(
    atoms: Sequence[RelationAtom],
    bindings: Mapping[str, BindingValue],
) -> list[dict[str, Any]]:
    sources: list[dict[str, Any]] = []
    for atom in atoms:
        subject_term, object_term = (
            (atom.left, atom.right)
            if atom.direction == Direction.FORWARD
            else (atom.right, atom.left)
        )
        subject = _resolve_term(subject_term, bindings)
        object_value = _resolve_term(object_term, bindings)
        if subject.kind != ValueKind.URI:
            raise FrozenCohortError("plan reconstructs a non-URI RDF triple subject")
        logical_id = "logical-rdf-triple-" + _sha256(canonical_json({
            "subject": subject.to_dict(),
            "relation_id": atom.relation_id,
            "object": object_value.to_dict(),
        }))
        sources.append({
            "atom_key": relation_atom_key(atom),
            "relation_id": atom.relation_id,
            "direction": atom.direction.value,
            "logical_source_id": logical_id,
            "source_id_kind": "logical_reconstructed_rdf_triple",
            "physical_triple_observed": False,
            "physical_subject": subject.to_dict(),
            "physical_object": object_value.to_dict(),
        })
    return sources


def _artifact_path(base_dir: Path, relative_path: Any, context: str) -> Path:
    if not isinstance(relative_path, str) or not relative_path.strip():
        raise FrozenCohortError(f"{context} path must be a non-empty relative path")
    supplied = Path(relative_path)
    if supplied.is_absolute() or ".." in supplied.parts:
        raise FrozenCohortError(f"{context} path must stay inside its artifact directory")
    resolved_base = base_dir.resolve()
    resolved_path = (resolved_base / supplied).resolve()
    if not resolved_path.is_relative_to(resolved_base):
        raise FrozenCohortError(f"{context} path escapes its artifact directory")
    return resolved_path


def _read_hashed_json(path: Path, expected_hash: str, context: str) -> Any:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise FrozenCohortError(f"cannot read {context}") from exc
    if _sha256(raw) != expected_hash:
        raise FrozenCohortError(f"{context} bytes do not match the recorded SHA-256")
    try:
        return _json_loads(raw.decode("utf-8"), context)
    except UnicodeDecodeError as exc:
        raise FrozenCohortError(f"{context} must be UTF-8 JSON") from exc


def _validate_request_ledger(
    ledger: Any,
    *,
    question_id: str,
    run_id: str,
) -> dict[str, Any]:
    if not isinstance(ledger, dict):
        raise FrozenCohortError(f"{question_id} request ledger must be an object")
    _require_exact_keys(ledger, {"schema", "question_id", "run_id", "attempts"}, f"{question_id} request ledger")
    if ledger["schema"] != "cwq50.request-ledger.v1" or ledger["question_id"] != question_id or ledger["run_id"] != run_id:
        raise FrozenCohortError(f"{question_id} request ledger identity does not match its execution")
    attempts = ledger["attempts"]
    if not isinstance(attempts, list):
        raise FrozenCohortError(f"{question_id} request ledger attempts must be a list")
    attempt_ids: set[str] = set()
    totals = {
        "llm_requests": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "sparql_attempts": 0,
        "sparql_dispatched": 0,
        "retries": 0,
        "query_bytes": 0,
        "physical_response_rows": 0,
    }
    costs: list[float | None] = []
    normalized_attempts: list[dict[str, Any]] = []
    for index, attempt in enumerate(attempts, start=1):
        if not isinstance(attempt, dict):
            raise FrozenCohortError(f"{question_id} request attempt {index} must be an object")
        _require_exact_keys(
            attempt,
            {
                "request_id", "attempt_no", "service", "outcome", "request_sha256",
                "dispatched", "retry", "input_tokens", "output_tokens", "query_bytes",
                "response_rows", "cost_usd",
            },
            f"{question_id} request attempt {index}",
        )
        request_id = attempt["request_id"]
        if not isinstance(request_id, str) or not request_id.strip() or request_id in attempt_ids:
            raise FrozenCohortError(f"{question_id} request IDs must be unique and non-empty")
        attempt_ids.add(request_id)
        if not isinstance(attempt["attempt_no"], int) or isinstance(attempt["attempt_no"], bool) or attempt["attempt_no"] < 1:
            raise FrozenCohortError(f"{question_id} request attempt number must be positive")
        service = attempt["service"]
        if service not in {"model", "sparql"}:
            raise FrozenCohortError(f"{question_id} request service must be model or sparql")
        outcome = attempt["outcome"]
        if outcome not in {"completed", "failed", "denied_before_dispatch"}:
            raise FrozenCohortError(f"{question_id} request outcome is unsupported")
        dispatched = attempt["dispatched"]
        if not isinstance(dispatched, bool) or dispatched != (outcome != "denied_before_dispatch"):
            raise FrozenCohortError(f"{question_id} request dispatch flag conflicts with its outcome")
        if not isinstance(attempt["retry"], bool):
            raise FrozenCohortError(f"{question_id} retry marker must be boolean")
        _require_sha(attempt["request_sha256"], f"{question_id} request_sha256")
        for field in ("input_tokens", "output_tokens", "query_bytes", "response_rows"):
            value = attempt[field]
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise FrozenCohortError(f"{question_id} request {field} must be a non-negative integer")
        if attempt["cost_usd"] is not None and (
            not isinstance(attempt["cost_usd"], (int, float))
            or isinstance(attempt["cost_usd"], bool)
            or not math.isfinite(attempt["cost_usd"])
            or attempt["cost_usd"] < 0
        ):
            raise FrozenCohortError(f"{question_id} request cost_usd must be finite and non-negative or null")
        if not dispatched and (attempt["response_rows"] or attempt["cost_usd"] not in (None, 0)):
            raise FrozenCohortError(f"{question_id} denied request cannot report a response or spend")
        if service == "sparql":
            if attempt["input_tokens"] or attempt["output_tokens"]:
                raise FrozenCohortError(f"{question_id} SPARQL attempts cannot report model tokens")
            totals["sparql_attempts"] += 1
            totals["sparql_dispatched"] += int(dispatched)
            totals["query_bytes"] += attempt["query_bytes"]
            totals["physical_response_rows"] += attempt["response_rows"]
        else:
            if attempt["query_bytes"] or attempt["response_rows"]:
                raise FrozenCohortError(f"{question_id} model attempts cannot report SPARQL rows or bytes")
            totals["llm_requests"] += int(dispatched)
            totals["input_tokens"] += attempt["input_tokens"]
            totals["output_tokens"] += attempt["output_tokens"]
        totals["retries"] += int(attempt["retry"])
        costs.append(float(attempt["cost_usd"]) if attempt["cost_usd"] is not None else None)
        normalized_attempts.append(attempt)
    costs_complete = all(value is not None for value in costs)
    totals["cost_usd"] = sum(value for value in costs if value is not None) if costs_complete else None
    totals["cost_complete"] = costs_complete
    totals["attempts"] = normalized_attempts
    return totals


def _validate_execution_record(
    record: dict[str, Any],
    *,
    question_id: str,
    plan: RelationalPlan,
    condition: Mapping[str, Any],
    base_dir: Path,
    manifest_sha256: str,
    paired_config_sha256: str,
    shared_execution_config_sha256: str,
) -> dict[str, Any]:
    _require_exact_keys(
        record,
        {
            "schema",
            "question_id",
            "run_id",
            "plan_sha256",
            "commit_sha",
            "config_sha256",
            "paired_config_sha256",
            "shared_execution_config_sha256",
            "completeness",
            "typed_result_rows",
            "ranked_answer_ids",
            "accounting",
            "trace_path",
            "trace_sha256",
        },
        f"execution record {question_id}",
    )
    if record["schema"] != EXECUTION_RECORD_SCHEMA or record["question_id"] != question_id:
        raise FrozenCohortError(f"execution record does not match frozen question {question_id}")
    if not isinstance(record["run_id"], str) or not record["run_id"].strip():
        raise FrozenCohortError(f"execution record {question_id} needs a run ID")
    if _require_sha(record["plan_sha256"], f"{question_id}.plan_sha256") != plan.sha256:
        raise FrozenCohortError(f"execution record {question_id} did not use its frozen typed plan")
    if _require_commit(record["commit_sha"], f"{question_id}.commit_sha") != condition["commit_sha"]:
        raise FrozenCohortError(f"execution record {question_id} commit differs from the pinned condition")
    if _require_sha(record["config_sha256"], f"{question_id}.config_sha256") != condition["config_sha256"]:
        raise FrozenCohortError(f"execution record {question_id} config differs from the pinned condition")
    if _require_sha(record["paired_config_sha256"], f"{question_id}.paired_config_sha256") != paired_config_sha256:
        raise FrozenCohortError(f"execution record {question_id} paired config differs from the supplied comparison config")
    if _require_sha(record["shared_execution_config_sha256"], f"{question_id}.shared_execution_config_sha256") != shared_execution_config_sha256:
        raise FrozenCohortError(f"execution record {question_id} shared execution config differs between arms")
    if record["completeness"] not in COMPLETENESS_STATES:
        raise FrozenCohortError(f"execution record {question_id} has an unknown completeness state")
    ranked_answer_ids = record["ranked_answer_ids"]
    if ranked_answer_ids is not None and (
        not isinstance(ranked_answer_ids, list)
        or any(not isinstance(value, str) or not value.strip() for value in ranked_answer_ids)
    ):
        raise FrozenCohortError(f"execution record {question_id} ranked_answer_ids must be null or an ordered string list")
    _require_sha(record["trace_sha256"], f"{question_id}.trace_sha256")

    atoms = _plan_atoms(plan.root)
    expected_variables = set(plan.variables)
    rows = record["typed_result_rows"]
    if not isinstance(rows, list):
        raise FrozenCohortError(f"execution record {question_id} typed_result_rows must be a list")
    validated_rows: list[dict[str, Any]] = []
    for row_index, result_row in enumerate(rows, start=1):
        row_context = f"{question_id} result row {row_index}"
        if not isinstance(result_row, dict):
            raise FrozenCohortError(f"{row_context} must be an object")
        _require_exact_keys(result_row, {"bindings", "observed_query_row_ids", "logical_atom_sources"}, row_context)
        raw_bindings = result_row["bindings"]
        if not isinstance(raw_bindings, dict) or set(raw_bindings) != expected_variables:
            raise FrozenCohortError(f"{row_context} bindings do not match the typed plan variables")
        bindings = {name: _parse_binding(value, f"{row_context}.{name}") for name, value in raw_bindings.items()}
        for name, value in bindings.items():
            expected_kind = plan.variables[name].expected_kind
            if expected_kind is not None and value.kind != expected_kind:
                raise FrozenCohortError(f"{row_context} has the wrong RDF kind for variable {name!r}")
        observed_ids = result_row["observed_query_row_ids"]
        if (
            not isinstance(observed_ids, list)
            or not observed_ids
            or any(not isinstance(value, str) or not value.strip() for value in observed_ids)
            or len(set(observed_ids)) != len(observed_ids)
        ):
            raise FrozenCohortError(f"{row_context} needs unique observed query-row IDs")
        sources = result_row["logical_atom_sources"]
        if not isinstance(sources, list) or len(sources) != len(atoms):
            raise FrozenCohortError(f"{row_context} needs one provenance source for each plan atom")
        expected_sources = _expected_atom_sources(atoms, bindings)
        source_fields = set(expected_sources[0]) | {"observed_query_row_id"}
        for atom_index, (source, expected_source) in enumerate(zip(sources, expected_sources), start=1):
            if not isinstance(source, dict):
                raise FrozenCohortError(f"{row_context} atom source {atom_index} must be an object")
            _require_exact_keys(source, source_fields, f"{row_context} atom source {atom_index}")
            observed_id = source["observed_query_row_id"]
            if observed_id not in observed_ids:
                raise FrozenCohortError(f"{row_context} reconstructed atom source is detached from observed query rows")
            comparable = {key: source[key] for key in expected_source}
            if comparable != expected_source:
                raise FrozenCohortError(f"{row_context} atom provenance does not match its typed plan bindings")
        validated_rows.append({
            "bindings": {name: value.to_dict() for name, value in sorted(bindings.items())},
            "observed_query_row_ids": list(observed_ids),
            "logical_atom_sources": sources,
        })

    trace_path = _artifact_path(base_dir, record["trace_path"], f"{question_id} trace")
    trace_events = _read_hashed_json(trace_path, _require_sha(record["trace_sha256"], f"{question_id}.trace_sha256"), f"{question_id} trace")
    trace_errors = validate_trace_events(trace_events)
    if trace_errors:
        raise FrozenCohortError(f"{question_id} trace fails the trace contract: {','.join(trace_errors)}")
    trace_start = trace_events[0]
    if (
        trace_start.get("question_id") != question_id
        or trace_start.get("run_id") != record["run_id"]
        or trace_start.get("cohort_hash") != manifest_sha256
        or trace_start.get("config_hash") != record["config_sha256"]
    ):
        raise FrozenCohortError(f"{question_id} trace identity does not match its pinned execution")
    trace_terminal_states = {
        "complete": "complete",
        "truncated": "truncated",
        "partial": "partial",
        "timeout": "partial",
        "failed": "partial",
        "missing": "unknown",
        "unknown": "unknown",
    }
    if trace_events[-1].get("terminal_status") != trace_terminal_states[record["completeness"]]:
        raise FrozenCohortError(f"{question_id} trace terminal state differs from its execution record")
    terminal_events = [event for event in trace_events if event.get("event_type") == "terminal_selection"]
    if len(terminal_events) != 1 or terminal_events[0].get("completeness", {}).get("source_state") != record["completeness"]:
        raise FrozenCohortError(f"{question_id} trace needs one matching terminal selection")
    answer_name = plan.answer.name
    expected_emitted = {
        canonical_json(row["bindings"][answer_name])
        for row in validated_rows
    } if record["completeness"] == "complete" else set()
    emitted_values = terminal_events[0].get("emitted_values")
    if not isinstance(emitted_values, list):
        raise FrozenCohortError(f"{question_id} terminal trace lacks emitted typed answers")
    actual_emitted = {
        canonical_json(value.get("value"))
        for value in emitted_values
        if isinstance(value, dict) and isinstance(value.get("value"), dict)
    }
    if actual_emitted != expected_emitted or len(actual_emitted) != len(emitted_values):
        raise FrozenCohortError(f"{question_id} typed results differ from the trace terminal selection")

    observed_trace_rows = {
        row_id
        for event in trace_events
        if event.get("event_type") == "query_completed"
        for row_id in event.get("returned_row_ids", ())
    }
    trace_atom_sources = Counter(
        canonical_json(source)
        for event in trace_events
        if event.get("event_type") == "query_completed"
        for provenance in event.get("atom_provenance_by_row", ())
        for source in provenance.get("atom_sources", ())
    )
    for result_row in validated_rows:
        if not set(result_row["observed_query_row_ids"]).issubset(observed_trace_rows):
            raise FrozenCohortError(f"{question_id} result lineage references an unobserved query-row ID")
        required_sources = Counter(canonical_json(source) for source in result_row["logical_atom_sources"])
        if any(count > trace_atom_sources.get(source, 0) for source, count in required_sources.items()):
            raise FrozenCohortError(f"{question_id} result provenance is not present in the complete trace")

    accounting = record["accounting"]
    if not isinstance(accounting, dict):
        raise FrozenCohortError(f"execution record {question_id} needs request accounting")
    accounting_fields = {
        "llm_requests",
        "input_tokens",
        "output_tokens",
        "sparql_attempts",
        "sparql_dispatched",
        "retries",
        "query_bytes",
        "physical_response_rows",
        "captured_result_rows",
        "elapsed_ms",
        "cost_usd",
        "request_ledger_path",
        "request_ledger_sha256",
    }
    _require_exact_keys(accounting, accounting_fields, f"{question_id} accounting")
    _require_sha(accounting["request_ledger_sha256"], f"{question_id}.request_ledger_sha256")
    for field in (
        "llm_requests", "input_tokens", "output_tokens", "sparql_attempts",
        "sparql_dispatched", "retries", "query_bytes", "physical_response_rows",
        "captured_result_rows",
    ):
        value = accounting[field]
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise FrozenCohortError(f"{question_id} accounting {field} must be a non-negative integer")
    for field in ("elapsed_ms", "cost_usd"):
        value = accounting[field]
        if value is None and field == "cost_usd":
            continue
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or value < 0:
            raise FrozenCohortError(f"{question_id} accounting {field} must be finite and non-negative")
    if accounting["sparql_dispatched"] > accounting["sparql_attempts"]:
        raise FrozenCohortError(f"{question_id} dispatched SPARQL calls exceed recorded attempts")
    if accounting["retries"] > accounting["sparql_attempts"]:
        raise FrozenCohortError(f"{question_id} retries exceed recorded SPARQL attempts")
    if accounting["captured_result_rows"] != len(validated_rows):
        raise FrozenCohortError(f"{question_id} captured row accounting differs from typed result rows")
    if accounting["llm_requests"] == 0 and (accounting["input_tokens"] or accounting["output_tokens"]):
        raise FrozenCohortError(f"{question_id} token accounting exists without model requests")
    ledger_path = _artifact_path(base_dir, accounting["request_ledger_path"], f"{question_id} request ledger")
    ledger = _read_hashed_json(
        ledger_path,
        _require_sha(accounting["request_ledger_sha256"], f"{question_id}.request_ledger_sha256"),
        f"{question_id} request ledger",
    )
    ledger_totals = _validate_request_ledger(ledger, question_id=question_id, run_id=record["run_id"])
    ledger_fields = (
        "llm_requests", "input_tokens", "output_tokens", "sparql_attempts",
        "sparql_dispatched", "retries", "query_bytes", "physical_response_rows",
    )
    if any(accounting[field] != ledger_totals[field] for field in ledger_fields):
        raise FrozenCohortError(f"{question_id} aggregate request accounting differs from its attempt ledger")
    expected_cost = ledger_totals["cost_usd"]
    recorded_cost = accounting["cost_usd"]
    if expected_cost is None:
        if recorded_cost is not None:
            raise FrozenCohortError(f"{question_id} cost is reported despite an incomplete attempt ledger")
    elif recorded_cost is None or not math.isclose(float(recorded_cost), expected_cost, rel_tol=1e-12, abs_tol=1e-12):
        raise FrozenCohortError(f"{question_id} cost total differs from its attempt ledger")
    ledger_attempts = ledger_totals["attempts"]
    trace_attempts = [event for event in trace_events if event.get("event_type") == "request_attempt"]
    if len(trace_attempts) != len(ledger_attempts):
        raise FrozenCohortError(f"{question_id} trace and request-ledger attempt counts differ")
    attempts_by_id = {attempt["request_id"]: attempt for attempt in ledger_attempts}
    for trace_attempt in trace_attempts:
        ledger_attempt = attempts_by_id.get(trace_attempt.get("request_id"))
        if ledger_attempt is None:
            raise FrozenCohortError(f"{question_id} trace request attempt is missing from its ledger")
        expected_service = "llm" if ledger_attempt["service"] == "model" else "sparql"
        if (
            trace_attempt.get("service") != expected_service
            or trace_attempt.get("attempt_no") != ledger_attempt["attempt_no"]
            or trace_attempt.get("outcome") != ledger_attempt["outcome"]
            or trace_attempt.get("query_sha256") != ledger_attempt["request_sha256"]
        ):
            raise FrozenCohortError(f"{question_id} trace request details differ from its attempt ledger")
        if ledger_attempt["service"] == "model" and (
            trace_attempt.get("input_tokens") != ledger_attempt["input_tokens"]
            or trace_attempt.get("output_tokens") != ledger_attempt["output_tokens"]
        ):
            raise FrozenCohortError(f"{question_id} model token trace differs from its attempt ledger")

    pending_sparql = [attempt for attempt in ledger_attempts if attempt["service"] == "sparql"]
    traced_physical_queries = 0
    for event in trace_events:
        if event.get("event_type") != "query_completed":
            continue
        evidence = event.get("dispatch_evidence")
        if not isinstance(evidence, dict) or "query_sha256" not in evidence:
            continue
        physical_attempts = evidence.get("physical_attempts")
        if physical_attempts is None:
            physical_attempts = [{
                "request_sha256": evidence.get("query_sha256"),
                "query_bytes": evidence.get("query_bytes"),
                "response_rows": evidence.get("transport_response_row_count"),
                "dispatched": evidence.get("outcome") != "denied_before_dispatch",
            }]
        if not isinstance(physical_attempts, list) or not physical_attempts:
            raise FrozenCohortError(f"{question_id} traced physical query needs at least one attempt")
        event_retry_count = 0
        for physical in physical_attempts:
            if not isinstance(physical, dict):
                raise FrozenCohortError(f"{question_id} traced physical attempt must be an object")
            query_hash = _require_sha(
                physical.get("request_sha256", physical.get("query_sha256")),
                f"{question_id} traced query hash",
            )
            query_bytes = physical.get("query_bytes")
            response_rows = physical.get("response_rows", physical.get("transport_response_row_count"))
            dispatched = physical.get("dispatched")
            request_id = physical.get("request_id")
            attempt_no = physical.get("attempt_no")
            retry = physical.get("retry")
            physical_outcome = physical.get("outcome")
            if (
                not isinstance(query_bytes, int)
                or isinstance(query_bytes, bool)
                or query_bytes < 0
                or not isinstance(response_rows, int)
                or isinstance(response_rows, bool)
                or response_rows < 0
                or not isinstance(dispatched, bool)
                or attempt_no is not None and (
                    not isinstance(attempt_no, int) or isinstance(attempt_no, bool) or attempt_no < 1
                )
                or retry is not None and not isinstance(retry, bool)
            ):
                raise FrozenCohortError(f"{question_id} traced physical query evidence is incomplete")
            match_index = next((
                index for index, attempt in enumerate(pending_sparql)
                if attempt["request_sha256"] == query_hash
                and attempt["query_bytes"] == query_bytes
                and attempt["response_rows"] == response_rows
                and attempt["dispatched"] == dispatched
                and (request_id is None or attempt["request_id"] == request_id)
                and (attempt_no is None or attempt["attempt_no"] == attempt_no)
                and (physical_outcome is None or attempt["outcome"] == physical_outcome)
                and (retry is None or attempt["retry"] == retry)
            ), None)
            if match_index is None:
                raise FrozenCohortError(f"{question_id} traced physical query differs from its SPARQL attempt ledger")
            pending_sparql.pop(match_index)
            traced_physical_queries += 1
            event_retry_count += int(bool(retry))
        trace_retry_count = event.get("completeness", {}).get("retry_count", 0)
        if (
            not isinstance(trace_retry_count, int)
            or isinstance(trace_retry_count, bool)
            or trace_retry_count != event_retry_count
        ):
            raise FrozenCohortError(f"{question_id} query retry count differs from its physical attempt trace")
    if ledger_totals["sparql_dispatched"] and not traced_physical_queries:
        raise FrozenCohortError(f"{question_id} dispatched SPARQL calls lack query-level trace evidence")
    if pending_sparql:
        raise FrozenCohortError(f"{question_id} SPARQL attempt ledger contains untraced physical calls")
    return {**record, "typed_result_rows": validated_rows}


def _load_execution_records(
    path: str | Path,
    *,
    question_ids: Sequence[str],
    plans: Mapping[str, RelationalPlan],
    condition: Mapping[str, Any],
    name: str,
    paired_config_sha256: str,
    shared_execution_config_sha256: str,
) -> tuple[dict[str, dict[str, Any]], str]:
    record_path = Path(path)
    records, file_hash = _read_jsonl(record_path, f"{name} execution records")
    if len(records) != len(question_ids):
        raise FrozenCohortError(f"{name} must contain exactly one execution record per frozen question")
    result: dict[str, dict[str, Any]] = {}
    for record, question_id in zip(records, question_ids):
        if record.get("question_id") != question_id or question_id in result:
            raise FrozenCohortError(f"{name} execution IDs must match the manifest exactly and in order")
        result[question_id] = _validate_execution_record(
            record,
            question_id=question_id,
            plan=plans[question_id],
            condition=condition,
            base_dir=record_path.resolve().parent,
            manifest_sha256=FROZEN_CWQ50_MANIFEST_SHA256,
            paired_config_sha256=paired_config_sha256,
            shared_execution_config_sha256=shared_execution_config_sha256,
        )
    return result, file_hash


def _typed_binding_rows(record: Mapping[str, Any]) -> list[Any]:
    return sorted(
        [row["bindings"] for row in record["typed_result_rows"]],
        key=canonical_json,
    )


def _logical_provenance_rows(record: Mapping[str, Any]) -> list[Any]:
    rows = []
    for row in record["typed_result_rows"]:
        sources = [
            {key: value for key, value in source.items() if key != "observed_query_row_id"}
            for source in row["logical_atom_sources"]
        ]
        rows.append({"bindings": row["bindings"], "logical_atom_sources": sources})
    return sorted(rows, key=canonical_json)


def _score_summary(
    path: str | Path,
    question_ids: Sequence[str],
    config: Mapping[str, Any],
    *,
    control_records_sha256: str,
    treatment_records_sha256: str,
    scorer_artifact_path: str | Path | None,
    scorer_config_path: str | Path | None,
) -> dict[str, Any]:
    if scorer_artifact_path is None or scorer_config_path is None:
        raise FrozenCohortError("scoring requires the pinned scorer artifact and scorer configuration files")
    scorer_hash = _file_sha256(scorer_artifact_path, "pinned scorer artifact")
    scorer_config_hash = _file_sha256(scorer_config_path, "pinned scorer configuration")
    if scorer_hash != config["scorer"]["scorer_sha256"]:
        raise FrozenCohortError("scorer artifact hash differs from the paired config")
    if scorer_config_hash != config["scorer"]["config_sha256"]:
        raise FrozenCohortError("scorer configuration hash differs from the paired config")
    score_path = Path(path)
    score_bundle = _read_json(score_path, "pinned scorer output")
    try:
        score_bundle_hash = _sha256(score_path.read_bytes())
    except OSError as exc:
        raise FrozenCohortError("cannot hash pinned scorer output") from exc
    if not isinstance(score_bundle, dict):
        raise FrozenCohortError("pinned scorer output must be a JSON object")
    _require_exact_keys(
        score_bundle,
        {
            "schema", "manifest_sha256", "scorer_sha256", "config_sha256",
            "control_records_sha256", "treatment_records_sha256", "rows",
        },
        "pinned scorer output",
    )
    if score_bundle["schema"] != SCORE_BUNDLE_SCHEMA:
        raise FrozenCohortError("pinned scorer output schema is unsupported")
    if score_bundle["manifest_sha256"] != config["manifest_sha256"]:
        raise FrozenCohortError("scorer output manifest differs from the frozen cohort")
    if score_bundle["scorer_sha256"] != config["scorer"]["scorer_sha256"]:
        raise FrozenCohortError("scorer implementation hash differs from the pinned config")
    if score_bundle["config_sha256"] != config["scorer"]["config_sha256"]:
        raise FrozenCohortError("scorer configuration hash differs from the pinned config")
    if score_bundle["control_records_sha256"] != control_records_sha256:
        raise FrozenCohortError("scorer output control inputs differ from the supplied paired runs")
    if score_bundle["treatment_records_sha256"] != treatment_records_sha256:
        raise FrozenCohortError("scorer output treatment inputs differ from the supplied paired runs")
    rows = score_bundle["rows"]
    if not isinstance(rows, list) or len(rows) != len(question_ids):
        raise FrozenCohortError("scorer output must include exactly one paired score row per question")
    metrics_by_condition: dict[str, dict[str, list[float]]] = {
        name: {metric: [] for metric in ("precision", "recall", "f1")} for name in ("control", "treatment")
    }
    ranked_hits: dict[str, list[float]] = {name: [] for name in ("control", "treatment")}
    paired_ranked_hits: dict[str, list[float]] = {name: [] for name in ("control", "treatment")}
    exact: dict[str, list[bool]] = {name: [] for name in ("control", "treatment")}
    f1_outcomes = {"control_wins": 0, "treatment_wins": 0, "ties": 0}
    for row, question_id in zip(rows, question_ids):
        if not isinstance(row, dict):
            raise FrozenCohortError("scorer row must be an object")
        _require_exact_keys(row, {"question_id", "control", "treatment"}, f"scorer row {question_id}")
        if row["question_id"] != question_id:
            raise FrozenCohortError("scorer question IDs differ from manifest order")
        for condition_name in ("control", "treatment"):
            score = row[condition_name]
            if not isinstance(score, dict):
                raise FrozenCohortError(f"scorer row {question_id} {condition_name} score must be an object")
            _require_exact_keys(score, {"exact_match", "precision", "recall", "f1", "hits_at_1"}, f"{question_id} {condition_name} score")
            if not isinstance(score["exact_match"], bool):
                raise FrozenCohortError(f"{question_id} {condition_name} exact_match must be boolean")
            exact[condition_name].append(score["exact_match"])
            for metric in ("precision", "recall", "f1"):
                value = score[metric]
                if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or not 0 <= value <= 1:
                    raise FrozenCohortError(f"{question_id} {condition_name} {metric} must be between zero and one")
                metrics_by_condition[condition_name][metric].append(float(value))
            hits = score["hits_at_1"]
            if hits is not None:
                if not isinstance(hits, (int, float)) or isinstance(hits, bool) or not math.isfinite(hits) or not 0 <= hits <= 1:
                    raise FrozenCohortError(f"{question_id} {condition_name} hits_at_1 must be between zero and one or null")
                ranked_hits[condition_name].append(float(hits))
        control_f1 = float(row["control"]["f1"])
        treatment_f1 = float(row["treatment"]["f1"])
        if treatment_f1 > control_f1:
            f1_outcomes["treatment_wins"] += 1
        elif treatment_f1 < control_f1:
            f1_outcomes["control_wins"] += 1
        else:
            f1_outcomes["ties"] += 1
        if row["control"]["hits_at_1"] is not None and row["treatment"]["hits_at_1"] is not None:
            paired_ranked_hits["control"].append(float(row["control"]["hits_at_1"]))
            paired_ranked_hits["treatment"].append(float(row["treatment"]["hits_at_1"]))
    aggregates = {
        condition_name: {
            "exact_match_rate": sum(exact[condition_name]) / len(question_ids),
            **{
                f"macro_{metric}": mean(values)
                for metric, values in metrics_by_condition[condition_name].items()
            },
            "ranking_denominator": len(ranked_hits[condition_name]),
            "macro_hits_at_1": mean(ranked_hits[condition_name]) if ranked_hits[condition_name] else None,
        }
        for condition_name in ("control", "treatment")
    }
    deltas = {
        metric: aggregates["treatment"][metric] - aggregates["control"][metric]
        for metric in ("exact_match_rate", "macro_precision", "macro_recall", "macro_f1")
    }
    deltas["macro_hits_at_1"] = (
        mean(paired_ranked_hits["treatment"]) - mean(paired_ranked_hits["control"])
        if paired_ranked_hits["control"]
        else None
    )
    return {
        "status": "scored_50_pairs",
        "score_bundle_sha256": score_bundle_hash,
        "scorer_sha256": score_bundle["scorer_sha256"],
        "scorer_config_sha256": score_bundle["config_sha256"],
        "control_records_sha256": control_records_sha256,
        "treatment_records_sha256": treatment_records_sha256,
        "paired_denominator": len(question_ids),
        "paired_ranking_denominator": len(paired_ranked_hits["control"]),
        "aggregates": aggregates,
        "treatment_minus_control": deltas,
        "macro_f1_outcomes": f1_outcomes,
    }


def run_paired_harness(
    *,
    manifest_path: str | Path,
    plan_inputs_path: str | Path,
    plan_set_path: str | Path,
    config_path: str | Path,
    control_path: str | Path,
    treatment_path: str | Path,
    scores_path: str | Path | None = None,
    scorer_artifact_path: str | Path | None = None,
    scorer_config_path: str | Path | None = None,
) -> dict[str, Any]:
    question_ids = load_frozen_manifest(
        manifest_path,
        expected_sha256=FROZEN_CWQ50_MANIFEST_SHA256,
    )
    manifest_hash = FROZEN_CWQ50_MANIFEST_SHA256
    plan_inputs_hash = validate_plan_inputs(plan_inputs_path, question_ids)
    plans, plan_set_hash = validate_plan_set(plan_set_path, question_ids)
    config_file = Path(config_path)
    config = _validate_config(
        _read_json(config_file, "paired execution config"),
        manifest_sha256=manifest_hash,
        plan_inputs_sha256=plan_inputs_hash,
        plan_set_sha256=plan_set_hash,
    )
    try:
        paired_config_hash = _sha256(config_file.read_bytes())
    except OSError as exc:
        raise FrozenCohortError("cannot hash paired execution config") from exc
    control, control_records_hash = _load_execution_records(
        control_path,
        question_ids=question_ids,
        plans=plans,
        condition=config["conditions"]["control"],
        name="control",
        paired_config_sha256=paired_config_hash,
        shared_execution_config_sha256=config["shared_execution_config_sha256"],
    )
    treatment, treatment_records_hash = _load_execution_records(
        treatment_path,
        question_ids=question_ids,
        plans=plans,
        condition=config["conditions"]["treatment"],
        name="treatment",
        paired_config_sha256=paired_config_hash,
        shared_execution_config_sha256=config["shared_execution_config_sha256"],
    )

    cases: list[dict[str, Any]] = []
    complete_pairs = 0
    typed_parity = 0
    provenance_parity = 0
    for question_id in question_ids:
        left = control[question_id]
        right = treatment[question_id]
        left_complete = left["completeness"] == "complete"
        right_complete = right["completeness"] == "complete"
        pair_complete = left_complete and right_complete
        answers_equal = _typed_binding_rows(left) == _typed_binding_rows(right)
        # Semantic provenance excludes query-row IDs because each execution
        # strategy observes different physical result rows. Both arms validate
        # each reconstructed atom against their own observed row IDs above.
        semantic_provenance_equal = _logical_provenance_rows(left) == _logical_provenance_rows(right)
        if pair_complete:
            complete_pairs += 1
            typed_parity += int(answers_equal)
            provenance_parity += int(semantic_provenance_equal)
        cases.append({
            "question_id": question_id,
            "control_state": left["completeness"],
            "treatment_state": right["completeness"],
            "both_complete": pair_complete,
            "typed_binding_parity": answers_equal if pair_complete else None,
            "logical_provenance_parity": semantic_provenance_equal if pair_complete else None,
            "control_sparql_attempts": left["accounting"]["sparql_attempts"],
            "control_sparql_dispatched": left["accounting"]["sparql_dispatched"],
            "treatment_sparql_attempts": right["accounting"]["sparql_attempts"],
            "treatment_sparql_dispatched": right["accounting"]["sparql_dispatched"],
            "control_observed_query_row_count": sum(
                len(row["observed_query_row_ids"]) for row in left["typed_result_rows"]
            ),
            "treatment_observed_query_row_count": sum(
                len(row["observed_query_row_ids"]) for row in right["typed_result_rows"]
            ),
            "control_trace_sha256": left["trace_sha256"],
            "treatment_trace_sha256": right["trace_sha256"],
            "control_request_ledger_sha256": left["accounting"]["request_ledger_sha256"],
            "treatment_request_ledger_sha256": right["accounting"]["request_ledger_sha256"],
        })

    def aggregate(records: Mapping[str, dict[str, Any]]) -> dict[str, Any]:
        accounting_rows = [record["accounting"] for record in records.values()]
        cost_known = all(row["cost_usd"] is not None for row in accounting_rows)
        return {
            "sparql_attempts": sum(row["sparql_attempts"] for row in accounting_rows),
            "sparql_dispatched": sum(row["sparql_dispatched"] for row in accounting_rows),
            "retries": sum(row["retries"] for row in accounting_rows),
            "llm_requests": sum(row["llm_requests"] for row in accounting_rows),
            "input_tokens": sum(row["input_tokens"] for row in accounting_rows),
            "output_tokens": sum(row["output_tokens"] for row in accounting_rows),
            "query_bytes": sum(row["query_bytes"] for row in accounting_rows),
            "physical_response_rows": sum(row["physical_response_rows"] for row in accounting_rows),
            "captured_result_rows": sum(row["captured_result_rows"] for row in accounting_rows),
            "cost_usd": sum(row["cost_usd"] for row in accounting_rows) if cost_known else None,
            "cost_complete": cost_known,
            "median_elapsed_ms_per_question": median(row["elapsed_ms"] for row in accounting_rows),
        }

    if scores_path is None:
        score_summary = {
            "status": "not_supplied",
            "paired_denominator": 0,
            "reason": "pinned scorer output is still required for an answer-quality comparison",
        }
    elif complete_pairs != len(question_ids):
        score_summary = {
            "status": "blocked_incomplete_pairs",
            "paired_denominator": 0,
            "complete_pair_count": complete_pairs,
            "reason": "a 50-pair score is accepted only when every control and treatment run is complete",
        }
    else:
        score_summary = _score_summary(
            scores_path,
            question_ids,
            config,
            control_records_sha256=control_records_hash,
            treatment_records_sha256=treatment_records_hash,
            scorer_artifact_path=scorer_artifact_path,
            scorer_config_path=scorer_config_path,
        )
    return {
        "schema": "cwq50.paired-harness-report.v1",
        "manifest_sha256": manifest_hash,
        "paired_config_sha256": paired_config_hash,
        "plan_inputs_sha256": plan_inputs_hash,
        "plan_set_sha256": plan_set_hash,
        "paired_run_artifacts": {
            "control_records_sha256": control_records_hash,
            "treatment_records_sha256": treatment_records_hash,
        },
        "question_count": len(question_ids),
        "condition_configs": config["conditions"],
        "gates": {
            "manifest_exact_frozen_hash": True,
            "gold_free_plan_input_schema_and_order": True,
            "typed_plan_schema_hashes_and_order": True,
            "same_plan_per_question": True,
            "physical_request_ledgers_present": True,
            "all_logical_sources_link_to_observed_query_rows": True,
            "complete_pair_count": complete_pairs,
            "typed_binding_equal_complete_pairs": typed_parity,
            "logical_provenance_equal_complete_pairs": provenance_parity,
            "all_50_complete_and_equivalent": (
                complete_pairs == 50 and typed_parity == 50 and provenance_parity == 50
            ),
        },
        "accounting": {
            "control": aggregate(control),
            "treatment": aggregate(treatment),
        },
        "scoring": score_summary,
        "cases": cases,
        "interpretation": (
            "This report compares saved paired executions. It does not establish a CWQ accuracy improvement "
            "without the separately pinned scorer output, and this harness issues no external requests."
        ),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--plan-inputs", required=True)
    parser.add_argument("--plans", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--control", required=True)
    parser.add_argument("--treatment", required=True)
    parser.add_argument("--scores")
    parser.add_argument("--scorer-artifact")
    parser.add_argument("--scorer-config")
    parser.add_argument("--output", help="write report to a new path; refuses overwrite")
    args = parser.parse_args(argv)
    try:
        report = run_paired_harness(
            manifest_path=args.manifest,
            plan_inputs_path=args.plan_inputs,
            plan_set_path=args.plans,
            config_path=args.config,
            control_path=args.control,
            treatment_path=args.treatment,
            scores_path=args.scores,
            scorer_artifact_path=args.scorer_artifact,
            scorer_config_path=args.scorer_config,
        )
    except (FrozenCohortError, OSError) as exc:
        parser.error(str(exc))
    serialized = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    if args.output:
        destination = Path(args.output)
        if destination.exists():
            parser.error("output path already exists; choose a fresh path")
        try:
            destination.write_text(serialized, encoding="utf-8")
        except OSError as exc:
            parser.error("cannot write output report")
    else:
        print(serialized, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
