"""Offline-first recorder for the CWQ-50 observational trace contract.

This module records evidence supplied by an executor; it does not issue queries,
merge branches, select answers, or change method outputs. Runtime call sites are
adapted for pinned I41 methods in i41_runtime.py.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Any, Callable, TextIO


TRACE_SCHEMA_VERSION = "cwq50.trace.v1"
COMPLETENESS = {"complete", "truncated", "partial", "unknown"}
REQUEST_OUTCOMES = {"requested", "reserved", "dispatched", "completed", "failed", "denied_before_dispatch", "unknown"}
RELATION_DIRECTIONS = {"head_to_tail", "tail_to_head"}
FORBIDDEN_KEY_PARTS = ("gold", "prediction", "score", "reviewer", "failure_label", "answer_label")
MAX_FREQUENCY_VALUE_COUNT = 64
FREQUENCY_ESTIMATE_FIELDS = {
    "atom_key",
    "shared_variables",
    "mode",
    "estimated_rows",
    "left_row_count",
    "candidate_row_count",
    "left_frequency_value_count",
    "candidate_frequency_value_count",
    "matching_frequency_value_count",
    "left_frequency_sha256",
    "candidate_frequency_sha256",
}
FREQUENCY_ESTIMATE_MODES = {
    "typed_value_frequency",
    "distinct_count_uniform",
    "unknown_row_estimate",
    "zero_input_rows",
    "cartesian_product",
}
SELECTION_RULES = {
    "seed_most_connected_then_smallest_atom_row_estimate",
    "connected_smallest_join_estimate_then_more_shared_variables_then_atom_row_estimate",
    "disconnected_most_connected_remaining_then_smallest_atom_row_estimate",
}
CANDIDATE_SELECTION_FIELDS = {
    "atom_key",
    "relation_id",
    "source_plan_index",
    "atom_variables",
    "shared_variables",
    "atom_row_estimate",
    "estimated_join_rows",
    "estimate_mode",
    "degree_priority",
    "selection_key",
    "selected",
    "frequency_estimate",
}
SELECTION_STEP_FIELDS = {
    "step_index",
    "selection_rule",
    "input_rows_estimate",
    "candidates",
}
ADAPTIVE_REPLAN_CANDIDATE_FIELDS = {
    "atom_key",
    "relation_id",
    "source_plan_index",
    "bound_match_row_estimate",
    "selected",
}
ADAPTIVE_REPLAN_CANDIDATE_FIELDS_WITH_BINDINGS = ADAPTIVE_REPLAN_CANDIDATE_FIELDS | {
    "bound_statistics_input_variables",
}
ADAPTIVE_REPLAN_STEP_FIELDS = {
    "step_index",
    "input_row_count",
    "input_rows_sha256",
    "candidates",
    "selected_atom_key",
    "selected_relation_id",
    "output_row_count",
    "output_rows_sha256",
    "state",
}
BOUNDED_ADAPTIVE_REPLAN_STEP_FIELDS = ADAPTIVE_REPLAN_STEP_FIELDS | {
    "selection_source",
    "ranked_remaining_atom_keys",
    "ranking_source_step_index",
}


class TraceContractError(ValueError):
    """An event cannot truthfully satisfy the declared trace contract."""


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _assert_gold_free(value: Any, path: str = "event") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            lowered = str(key).casefold()
            forbidden_parts = FORBIDDEN_KEY_PARTS
            # Variable names are user/plan data. A binding called `score` is
            # not evaluator output; score fields elsewhere remain forbidden.
            if path.endswith(".bindings"):
                forbidden_parts = tuple(part for part in forbidden_parts if part != "score")
            if any(part in lowered for part in forbidden_parts):
                raise TraceContractError(f"forbidden evidence field at {path}.{key}")
            _assert_gold_free(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _assert_gold_free(child, f"{path}[{index}]")


def _is_sha256(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _validate_frequency_estimates(event: dict[str, Any]) -> None:
    """Validate compact planner evidence without retaining raw graph values."""
    estimates = event.get("frequency_estimates_by_atom_step")
    if not isinstance(estimates, list):
        raise TraceContractError("frequency estimates must be a list")
    for estimate in estimates:
        if not isinstance(estimate, dict) or set(estimate) != FREQUENCY_ESTIMATE_FIELDS:
            raise TraceContractError("frequency estimate fields do not match the compact trace schema")
        if not _is_sha256(estimate["atom_key"]):
            raise TraceContractError("frequency estimate atom key must be a lowercase SHA-256 digest")
        variables = estimate["shared_variables"]
        if (
            not isinstance(variables, list)
            or any(not isinstance(variable, str) or not variable.strip() for variable in variables)
            or len(set(variables)) != len(variables)
            or variables != sorted(variables)
        ):
            raise TraceContractError("frequency estimate shared variables must be unique sorted names")
        mode = estimate["mode"]
        if not isinstance(mode, str) or mode not in FREQUENCY_ESTIMATE_MODES:
            raise TraceContractError("frequency estimate mode is unsupported")

        numeric_fields = (
            "estimated_rows",
            "left_row_count",
            "candidate_row_count",
            "left_frequency_value_count",
            "candidate_frequency_value_count",
            "matching_frequency_value_count",
        )
        for field in numeric_fields:
            value = estimate[field]
            if value is not None and (
                not isinstance(value, int) or isinstance(value, bool) or value < 0
            ):
                raise TraceContractError(f"frequency estimate {field} must be a non-negative integer or null")
        for count_field, digest_field in (
            ("left_frequency_value_count", "left_frequency_sha256"),
            ("candidate_frequency_value_count", "candidate_frequency_sha256"),
        ):
            count = estimate[count_field]
            digest = estimate[digest_field]
            if (count is None) != (digest is None):
                raise TraceContractError("frequency summary counts and digests must be present together")
            if count is not None and count > MAX_FREQUENCY_VALUE_COUNT:
                raise TraceContractError("frequency summary exceeds the trace value-count cap")
            if digest is not None and not _is_sha256(digest):
                raise TraceContractError("frequency summary evidence must contain lowercase SHA-256 digests")

        estimated_rows = estimate["estimated_rows"]
        left_rows = estimate["left_row_count"]
        candidate_rows = estimate["candidate_row_count"]
        if mode == "typed_value_frequency":
            left_values = estimate["left_frequency_value_count"]
            candidate_values = estimate["candidate_frequency_value_count"]
            matching_values = estimate["matching_frequency_value_count"]
            if (
                len(variables) != 1
                or estimated_rows is None
                or left_rows is None
                or candidate_rows is None
                or left_values is None
                or candidate_values is None
                or matching_values is None
            ):
                raise TraceContractError("typed frequency estimates require one shared variable and complete counts")
            if matching_values > min(left_values, candidate_values):
                raise TraceContractError("matching frequency values exceed a side's distinct-value count")
            if estimated_rows > left_rows * candidate_rows:
                raise TraceContractError("typed frequency estimate exceeds its candidate pair count")
            if (matching_values == 0) != (estimated_rows == 0):
                raise TraceContractError("typed frequency estimate disagrees with its matched-value count")
        elif mode == "unknown_row_estimate":
            if estimated_rows is not None or left_rows is not None and candidate_rows is not None:
                raise TraceContractError("unknown row estimates require a missing input row count")
        elif mode == "zero_input_rows":
            if estimated_rows != 0 or left_rows != 0 and candidate_rows != 0:
                raise TraceContractError("zero-input estimate requires an empty input and zero output")
            if left_rows == 0 and estimate["left_frequency_value_count"] not in (None, 0):
                raise TraceContractError("empty left input cannot have nonempty frequency values")
            if candidate_rows == 0 and estimate["candidate_frequency_value_count"] not in (None, 0):
                raise TraceContractError("empty candidate input cannot have nonempty frequency values")
        elif mode == "cartesian_product":
            if variables or left_rows is None or candidate_rows is None or estimated_rows != left_rows * candidate_rows:
                raise TraceContractError("cartesian estimate must equal the product of its known input rows")
        elif mode == "distinct_count_uniform":
            if not variables or left_rows is None or candidate_rows is None:
                raise TraceContractError("distinct-count estimate requires shared variables and known input rows")


def _validate_candidate_selection(event: dict[str, Any]) -> None:
    """Check complete, stable candidate ranking evidence for a planner trace."""
    steps = event.get("candidate_selection_by_step")
    if not isinstance(steps, list) or not steps:
        raise TraceContractError("candidate selection evidence must be a nonempty step list")
    atom_order = event.get("atom_order")
    relation_order = event.get("relation_order")
    if (
        not isinstance(atom_order, list)
        or len(atom_order) != len(steps)
        or any(not _is_sha256(atom_key) for atom_key in atom_order)
    ):
        raise TraceContractError("candidate evidence must be linked to an ordered atom fingerprint list")
    if (
        not isinstance(relation_order, list)
        or len(relation_order) != len(steps)
        or any(not isinstance(relation_id, str) or not relation_id.strip() for relation_id in relation_order)
    ):
        raise TraceContractError("candidate evidence must be linked to the selected relation order")

    source_atoms: dict[int, tuple[str, str, int | None, tuple[str, ...]]] = {}
    selected_source_indexes: set[int] = set()
    bound_variables: set[str] = set()
    previous_selected_rows: int | None = None
    for step_index, step in enumerate(steps):
        if not isinstance(step, dict) or set(step) != SELECTION_STEP_FIELDS:
            raise TraceContractError("candidate selection step fields do not match the trace schema")
        if (
            not isinstance(step["step_index"], int)
            or isinstance(step["step_index"], bool)
            or step["step_index"] != step_index
        ):
            raise TraceContractError("candidate selection step indexes must be consecutive")
        rule = step["selection_rule"]
        if not isinstance(rule, str) or rule not in SELECTION_RULES:
            raise TraceContractError("candidate selection rule is unsupported")
        if (step_index == 0) != (rule == "seed_most_connected_then_smallest_atom_row_estimate"):
            raise TraceContractError("only the first candidate selection step can choose the seed")
        if step_index == 0:
            expected_source_indexes = list(range(len(steps)))
        else:
            remaining_indexes = set(source_atoms) - selected_source_indexes
            if not remaining_indexes:
                raise TraceContractError("candidate selection has more steps than source atoms")
            connected_variables = {
                source_index: set(source_atoms[source_index][3]) & bound_variables
                for source_index in remaining_indexes
            }
            connected_indexes = {
                source_index
                for source_index, shared_variables in connected_variables.items()
                if shared_variables
            }
            if connected_indexes:
                expected_rule = "connected_smallest_join_estimate_then_more_shared_variables_then_atom_row_estimate"
                expected_source_indexes = sorted(connected_indexes)
            else:
                expected_rule = "disconnected_most_connected_remaining_then_smallest_atom_row_estimate"
                expected_source_indexes = sorted(remaining_indexes)
            if rule != expected_rule:
                raise TraceContractError("candidate selection rule does not match source atom connectivity")

        input_rows = step["input_rows_estimate"]
        if input_rows is not None and (
            not isinstance(input_rows, int) or isinstance(input_rows, bool) or input_rows < 0
        ):
            raise TraceContractError("candidate selection input row estimate must be non-negative or null")
        if input_rows != previous_selected_rows:
            raise TraceContractError("candidate selection input estimate must follow the prior selected estimate")
        candidates = step["candidates"]
        if not isinstance(candidates, list) or not candidates:
            raise TraceContractError("candidate selection step needs at least one candidate")
        source_indexes: list[int] = []
        selection_keys: list[tuple[int, ...]] = []
        selected_candidates = 0

        for candidate in candidates:
            if not isinstance(candidate, dict) or set(candidate) != CANDIDATE_SELECTION_FIELDS:
                raise TraceContractError("candidate selection fields do not match the trace schema")
            if not _is_sha256(candidate["atom_key"]):
                raise TraceContractError("candidate atom keys must be SHA-256 fingerprints")
            if not isinstance(candidate["relation_id"], str) or not candidate["relation_id"].strip():
                raise TraceContractError("candidate relation IDs must be non-empty strings")
            atom_variables = candidate["atom_variables"]
            if (
                not isinstance(atom_variables, list)
                or any(not isinstance(variable, str) or not variable.strip() for variable in atom_variables)
                or len(set(atom_variables)) != len(atom_variables)
                or atom_variables != sorted(atom_variables)
            ):
                raise TraceContractError("candidate atom variables must be unique sorted names")
            source_index = candidate["source_plan_index"]
            if not isinstance(source_index, int) or isinstance(source_index, bool) or source_index < 0:
                raise TraceContractError("candidate source indexes must be non-negative integers")
            source_indexes.append(source_index)
            if step_index == 0:
                source_atoms[source_index] = (
                    candidate["atom_key"],
                    candidate["relation_id"],
                    candidate["atom_row_estimate"],
                    tuple(atom_variables),
                )
            else:
                source_atom = source_atoms.get(source_index)
                if source_atom != (
                    candidate["atom_key"],
                    candidate["relation_id"],
                    candidate["atom_row_estimate"],
                    tuple(atom_variables),
                ):
                    raise TraceContractError("candidate identity, variables, or base row estimate changed across steps")
                if source_index in selected_source_indexes:
                    raise TraceContractError("a previously selected atom cannot be reconsidered")

            shared = candidate["shared_variables"]
            if (
                not isinstance(shared, list)
                or any(not isinstance(variable, str) or not variable.strip() for variable in shared)
                or len(set(shared)) != len(shared)
                or shared != sorted(shared)
            ):
                raise TraceContractError("candidate shared variables must be unique sorted names")
            if step_index > 0:
                expected_shared = (
                    sorted(set(atom_variables) & bound_variables)
                    if rule == "connected_smallest_join_estimate_then_more_shared_variables_then_atom_row_estimate"
                    else []
                )
                if shared != expected_shared:
                    raise TraceContractError("candidate shared variables do not match source atom connectivity")
            for field in ("atom_row_estimate", "estimated_join_rows"):
                value = candidate[field]
                if value is not None and (
                    not isinstance(value, int) or isinstance(value, bool) or value < 0
                ):
                    raise TraceContractError(f"candidate {field} must be non-negative or null")
            degree = candidate["degree_priority"]
            if not isinstance(degree, int) or isinstance(degree, bool) or degree < 0:
                raise TraceContractError("candidate degree priorities must be non-negative integers")
            if step_index > 0:
                degree_indexes = (
                    set(source_atoms) - {source_index}
                    if rule == "connected_smallest_join_estimate_then_more_shared_variables_then_atom_row_estimate"
                    else remaining_indexes - {source_index}
                )
                expected_degree = sum(
                    bool(set(atom_variables) & set(source_atoms[other_index][3]))
                    for other_index in degree_indexes
                )
                if degree != expected_degree:
                    raise TraceContractError("candidate degree priority does not match source atom variables")
            mode = candidate["estimate_mode"]
            if mode is not None and (not isinstance(mode, str) or mode not in FREQUENCY_ESTIMATE_MODES):
                raise TraceContractError("candidate estimate mode is unsupported")
            selected = candidate["selected"]
            if not isinstance(selected, bool):
                raise TraceContractError("candidate selected flags must be booleans")
            selected_candidates += int(selected)

            frequency = candidate["frequency_estimate"]
            if step_index == 0:
                if frequency is not None or mode is not None or shared:
                    raise TraceContractError("seed candidates cannot claim a join estimate")
                if candidate["estimated_join_rows"] != candidate["atom_row_estimate"]:
                    raise TraceContractError("seed estimate must equal its atom row estimate")
                expected_key = (
                    -degree,
                    int(candidate["atom_row_estimate"] is None),
                    candidate["atom_row_estimate"] or 0,
                    source_index,
                )
            else:
                if not isinstance(frequency, dict):
                    raise TraceContractError("join candidates need frequency estimate evidence")
                _validate_frequency_estimates({"frequency_estimates_by_atom_step": [frequency]})
                if (
                    frequency["atom_key"] != candidate["atom_key"]
                    or frequency["shared_variables"] != shared
                    or frequency["mode"] != mode
                    or frequency["estimated_rows"] != candidate["estimated_join_rows"]
                    or frequency["left_row_count"] != input_rows
                    or frequency["candidate_row_count"] != candidate["atom_row_estimate"]
                ):
                    raise TraceContractError("candidate summary does not match its frequency estimate")
                if rule == "connected_smallest_join_estimate_then_more_shared_variables_then_atom_row_estimate":
                    if not shared:
                        raise TraceContractError("connected candidate must share at least one variable")
                    estimated = candidate["estimated_join_rows"]
                    atom_rows = candidate["atom_row_estimate"]
                    expected_key = (
                        int(estimated is None),
                        estimated if estimated is not None else 0,
                        -len(shared),
                        int(atom_rows is None),
                        atom_rows if atom_rows is not None else 0,
                        source_index,
                    )
                else:
                    if shared:
                        raise TraceContractError("disconnected candidate cannot share a bound variable")
                    atom_rows = candidate["atom_row_estimate"]
                    expected_key = (
                        -degree,
                        int(atom_rows is None),
                        atom_rows if atom_rows is not None else 0,
                        source_index,
                    )

            selection_key = candidate["selection_key"]
            if (
                not isinstance(selection_key, list)
                or any(not isinstance(value, int) or isinstance(value, bool) for value in selection_key)
                or tuple(selection_key) != expected_key
            ):
                raise TraceContractError("candidate selection key does not match the declared ranking rule")
            selection_keys.append(tuple(selection_key))

        if source_indexes != sorted(source_indexes) or len(set(source_indexes)) != len(source_indexes):
            raise TraceContractError("candidate records must retain source-plan order")
        if source_indexes != expected_source_indexes:
            raise TraceContractError("candidate list does not contain every eligible source atom")
        if step_index == 0:
            if set(source_atoms) != set(range(len(steps))):
                raise TraceContractError("seed step must enumerate every source atom exactly once")
            for source_index, candidate in zip(source_indexes, candidates):
                expected_degree = sum(
                    bool(set(source_atoms[source_index][3]) & set(source_atoms[other_index][3]))
                    for other_index in set(source_atoms)
                    if other_index != source_index
                )
                if candidate["degree_priority"] != expected_degree:
                    raise TraceContractError("seed degree priority does not match source atom variables")
        if selected_candidates != 1:
            raise TraceContractError("each candidate selection step must mark exactly one selected atom")
        if selection_keys.count(min(selection_keys)) != 1:
            raise TraceContractError("candidate ranking keys must identify one deterministic winner")
        selected_index = next(index for index, candidate in enumerate(candidates) if candidate["selected"])
        if selection_keys[selected_index] != min(selection_keys):
            raise TraceContractError("selected atom is not the minimum-ranked candidate")
        selected_candidate = candidates[selected_index]
        if (
            selected_candidate["atom_key"] != atom_order[step_index]
            or selected_candidate["relation_id"] != relation_order[step_index]
        ):
            raise TraceContractError("selected candidate order does not match the planned atom order")
        selected_source_indexes.add(selected_candidate["source_plan_index"])
        bound_variables.update(source_atoms[selected_candidate["source_plan_index"]][3])
        previous_selected_rows = selected_candidate["estimated_join_rows"]

    if selected_source_indexes != set(source_atoms):
        raise TraceContractError("selected atom order must cover every source atom exactly once")


def _validate_adaptive_replans(event: dict[str, Any]) -> None:
    """Validate each replan against the original typed constraint identities."""
    bounded = "adaptive_feedback_batch_limit" in event
    steps = event.get("adaptive_replan_by_step")
    if not isinstance(steps, list) or not steps:
        raise TraceContractError("adaptive replan evidence must be a nonempty step list")
    source_steps = event.get("candidate_selection_by_step")
    if not isinstance(source_steps, list) or not source_steps or not isinstance(source_steps[0], dict):
        raise TraceContractError("adaptive replans need the original candidate identity evidence")
    source_candidates = source_steps[0].get("candidates")
    if not isinstance(source_candidates, list):
        raise TraceContractError("adaptive replans need source candidate records")
    source_atoms: dict[str, tuple[str, int]] = {}
    for candidate in source_candidates:
        if not isinstance(candidate, dict):
            raise TraceContractError("source candidate record must be an object")
        atom_key = candidate.get("atom_key")
        relation_id = candidate.get("relation_id")
        source_index = candidate.get("source_plan_index")
        if (
            not _is_sha256(atom_key)
            or not isinstance(relation_id, str)
            or not relation_id.strip()
            or not isinstance(source_index, int)
            or isinstance(source_index, bool)
            or source_index < 0
        ):
            raise TraceContractError("source candidate identity is invalid for adaptive replanning")
        if atom_key in source_atoms:
            raise TraceContractError("adaptive replanning requires unique atom fingerprints")
        source_atoms[atom_key] = (relation_id, source_index)

    remaining = set(source_atoms)
    prior_output_count: int | None = None
    prior_output_digest: str | None = None
    selected_keys: list[str] = []
    selected_relations: list[str] = []
    feedback_batch_step_indexes: list[int] = []
    for step_index, step in enumerate(steps):
        expected_step_fields = (
            BOUNDED_ADAPTIVE_REPLAN_STEP_FIELDS if bounded else ADAPTIVE_REPLAN_STEP_FIELDS
        )
        if not isinstance(step, dict) or set(step) != expected_step_fields:
            raise TraceContractError("adaptive replan step fields do not match the trace schema")
        if (
            not isinstance(step["step_index"], int)
            or isinstance(step["step_index"], bool)
            or step["step_index"] != step_index
        ):
            raise TraceContractError("adaptive replan step indexes must be consecutive")
        for field in ("input_row_count", "output_row_count"):
            value = step[field]
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise TraceContractError(f"adaptive replan {field} must be a non-negative integer")
        if not _is_sha256(step["input_rows_sha256"]) or not _is_sha256(step["output_rows_sha256"]):
            raise TraceContractError("adaptive replan row evidence must use SHA-256 digests")
        if step_index > 0 and (
            step["input_row_count"] != prior_output_count
            or step["input_rows_sha256"] != prior_output_digest
        ):
            raise TraceContractError("adaptive replan input does not match the prior observed intermediate rows")
        candidates = step["candidates"]
        if not isinstance(candidates, list) or not candidates:
            raise TraceContractError("adaptive replan step needs remaining candidate estimates")
        candidate_keys: list[str] = []
        ranking: list[tuple[int, int, str]] = []
        selected_in_candidates: list[dict[str, Any]] = []
        selection_source = step.get("selection_source") if bounded else None
        ranked_remaining_keys = step.get("ranked_remaining_atom_keys") if bounded else None
        ranking_source_step_index = step.get("ranking_source_step_index") if bounded else None
        if bounded:
            if selection_source not in {"path_conditioned", "fresh_feedback", "cached_order", "singleton"}:
                raise TraceContractError("bounded adaptive selection source is unsupported")
            if (
                not isinstance(ranked_remaining_keys, list)
                or any(not _is_sha256(key) for key in ranked_remaining_keys)
                or len(ranked_remaining_keys) != len(candidates)
            ):
                raise TraceContractError("bounded adaptive ranking must list every remaining atom")
        for candidate in candidates:
            if not isinstance(candidate, dict) or frozenset(candidate) not in {
                frozenset(ADAPTIVE_REPLAN_CANDIDATE_FIELDS),
                frozenset(ADAPTIVE_REPLAN_CANDIDATE_FIELDS_WITH_BINDINGS),
            }:
                raise TraceContractError("adaptive replan candidate fields do not match the trace schema")
            atom_key = candidate["atom_key"]
            relation_id = candidate["relation_id"]
            source_index = candidate["source_plan_index"]
            estimate = candidate["bound_match_row_estimate"]
            bound_variables = candidate.get("bound_statistics_input_variables")
            if bound_variables is not None and (
                not isinstance(bound_variables, list)
                or any(not isinstance(name, str) or not name for name in bound_variables)
                or len(set(bound_variables)) != len(bound_variables)
                or bound_variables != sorted(bound_variables)
            ):
                raise TraceContractError("bound statistics input variables must be unique, sorted names")
            if not _is_sha256(atom_key) or atom_key not in source_atoms:
                raise TraceContractError("adaptive replan candidate is absent from the source conjunction")
            if source_atoms[atom_key] != (relation_id, source_index):
                raise TraceContractError("adaptive replan candidate identity changed from the source conjunction")
            if atom_key not in remaining:
                raise TraceContractError("adaptive replan reconsidered an already executed atom")
            if estimate is None:
                if not bounded and len(candidates) != 1:
                    raise TraceContractError(
                        "a missing bound estimate is allowed only when one candidate remains"
                    )
                if bound_variables not in (None, []):
                    raise TraceContractError("an omitted estimate cannot claim bound statistics variables")
                ranking.append((0, source_index, atom_key))
            else:
                if not isinstance(estimate, int) or isinstance(estimate, bool) or estimate < 0:
                    raise TraceContractError("bound match estimates must be non-negative integers")
                if bound_variables is not None:
                    if step["input_row_count"] == 0 and bound_variables:
                        raise TraceContractError("empty-input estimates must not claim estimator variables")
                    if step["input_row_count"] > 0 and (
                        not bound_variables or "answer" not in bound_variables
                    ):
                        raise TraceContractError("bound estimates must include the CoR answer binding")
                ranking.append((estimate, source_index, atom_key))
            if not isinstance(candidate["selected"], bool):
                raise TraceContractError("adaptive selected flags must be booleans")
            candidate_keys.append(atom_key)
            if candidate["selected"]:
                selected_in_candidates.append(candidate)
        expected_keys = sorted(remaining, key=lambda key: source_atoms[key][1])
        if candidate_keys != expected_keys:
            raise TraceContractError("adaptive replan must estimate every remaining atom in source order")
        if bounded and set(ranked_remaining_keys) != set(candidate_keys):
            raise TraceContractError("bounded adaptive ranking differs from its candidate set")
        if len(selected_in_candidates) != 1:
            raise TraceContractError("adaptive replan must select exactly one remaining atom")
        selected = selected_in_candidates[0]
        if bounded:
            estimates = [candidate["bound_match_row_estimate"] for candidate in candidates]
            if selection_source == "cached_order":
                if any(estimate is not None for estimate in estimates):
                    raise TraceContractError("cached ordering must not imply current-row estimates")
                if not isinstance(ranking_source_step_index, int) or isinstance(ranking_source_step_index, bool):
                    raise TraceContractError("cached ordering must identify its earlier ranking step")
                if not 0 <= ranking_source_step_index < step_index:
                    raise TraceContractError("cached ordering source must precede its execution step")
                source_step = steps[ranking_source_step_index]
                if source_step.get("selection_source") not in {"path_conditioned", "fresh_feedback"}:
                    raise TraceContractError("cached order must refer to an observed ranking batch")
                source_rank = source_step.get("ranked_remaining_atom_keys")
                expected_cached_rank = [key for key in source_rank if key in remaining]
                if ranked_remaining_keys != expected_cached_rank:
                    raise TraceContractError("cached order diverges from its source ranking")
                if len(feedback_batch_step_indexes) < event["adaptive_feedback_batch_limit"]:
                    raise TraceContractError("cached order began before the feedback-batch limit was reached")
            elif selection_source == "singleton":
                if len(candidates) != 1 or estimates != [None]:
                    raise TraceContractError("singleton selection must omit a pointless estimate")
                if ranked_remaining_keys != candidate_keys or ranking_source_step_index is not None:
                    raise TraceContractError("singleton ranking evidence is malformed")
            else:
                if any(estimate is None for estimate in estimates):
                    raise TraceContractError("fresh ranked choices require complete candidate estimates")
                if ranking_source_step_index != step_index:
                    raise TraceContractError("fresh ranking must identify its current observed input")
                if selection_source == "path_conditioned":
                    if step_index != 0:
                        raise TraceContractError("path-conditioned ranking is only valid at the first step")
                elif selection_source == "fresh_feedback":
                    if step_index == 0:
                        raise TraceContractError("post-join feedback cannot occur before a constraint join")
                    feedback_batch_step_indexes.append(step_index)
                if ranked_remaining_keys[0] != min(ranking)[2]:
                    raise TraceContractError("fresh ranking does not put the minimum estimated atom first")
            expected_key = ranked_remaining_keys[0]
        else:
            expected_key = min(ranking)[2]
        if selected["atom_key"] != expected_key:
            raise TraceContractError("adaptive selected atom does not match its evidenced ranking")
        if (
            step["selected_atom_key"] != selected["atom_key"]
            or step["selected_relation_id"] != selected["relation_id"]
        ):
            raise TraceContractError("adaptive selected atom does not match its step record")
        state = step["state"]
        if not isinstance(state, str) or state not in {
            "complete", "truncated", "partial", "timeout", "failed", "missing", "unknown",
        }:
            raise TraceContractError("adaptive replan completeness state is unsupported")
        selected_keys.append(selected["atom_key"])
        selected_relations.append(selected["relation_id"])
        remaining.remove(selected["atom_key"])
        prior_output_count = step["output_row_count"]
        prior_output_digest = step["output_rows_sha256"]
        if state != "complete" and step_index != len(steps) - 1:
            raise TraceContractError("adaptive execution continued after incomplete evidence")

    if steps[-1]["state"] == "complete" and remaining:
        raise TraceContractError("complete adaptive execution omitted source constraints")
    if event.get("execution_relation_order") != selected_relations:
        raise TraceContractError("adaptive relation order does not match selected step evidence")
    if not _is_sha256(event.get("adaptive_execution_plan_sha256")):
        raise TraceContractError("adaptive execution plan must have a SHA-256 fingerprint")
    if bounded:
        if len(feedback_batch_step_indexes) != event.get("adaptive_feedback_batches_used"):
            raise TraceContractError("feedback batch count differs from its observed feedback steps")
        if feedback_batch_step_indexes != event.get("adaptive_feedback_batch_step_indexes"):
            raise TraceContractError("feedback batch indexes differ from the observed feedback steps")
        if len(feedback_batch_step_indexes) > event.get("adaptive_feedback_batch_limit"):
            raise TraceContractError("adaptive execution exceeded its feedback-batch limit")


def _validate_feedback_batch_budget(event: dict[str, Any]) -> None:
    """Validate an explicit CoR feedback-batch cap, including zero-batch plans."""
    limit = event.get("adaptive_feedback_batch_limit")
    used = event.get("adaptive_feedback_batches_used")
    indexes = event.get("adaptive_feedback_batch_step_indexes")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
        raise TraceContractError("feedback batch limit must be a non-negative integer")
    if not isinstance(used, int) or isinstance(used, bool) or not 0 <= used <= limit:
        raise TraceContractError("feedback batch count exceeds or conflicts with its limit")
    if (
        not isinstance(indexes, list)
        or any(not isinstance(index, int) or isinstance(index, bool) or index < 1 for index in indexes)
        or indexes != sorted(set(indexes))
        or len(indexes) != used
    ):
        raise TraceContractError("feedback batch step indexes must be unique, sorted, and match the count")
    if not _is_sha256(event.get("adaptive_execution_plan_sha256")):
        raise TraceContractError("bounded execution plan must have a SHA-256 fingerprint")
    if "adaptive_replan_by_step" not in event:
        if used != 0 or indexes:
            raise TraceContractError("feedback batches require adaptive step evidence")
        if event.get("execution_relation_order") != event.get("relation_order"):
            raise TraceContractError("zero-feedback execution order must match the selected plan")
        if event.get("adaptive_execution_plan_sha256") != event.get("selected_plan_sha256"):
            raise TraceContractError("zero-feedback execution plan differs from the selected plan")
    elif limit == 0:
        raise TraceContractError("zero-feedback execution must not contain adaptive replan steps")


def _validate_relational_join_evidence(
    *,
    inputs: dict[str, list[dict[str, Any]]],
    outputs: list[dict[str, Any]],
    join_keys: list[str],
    evidence: dict[str, Any],
) -> None:
    """Check compact join evidence against the retained rows and pair lineage."""
    if evidence.get("schema") != "relational-join-evidence.v1":
        raise TraceContractError("unsupported relational join evidence schema")
    if evidence.get("pairwise_elimination_records") is not False:
        raise TraceContractError("partitioned join evidence must declare pairwise records omitted")
    if len(inputs) != 2:
        raise TraceContractError("AND join evidence requires exactly two input branches")
    left_rows, right_rows = inputs.values()

    def row_id(row: dict[str, Any]) -> str:
        value = row.get("row_id")
        if not isinstance(value, str) or not value:
            raise TraceContractError("join input and output rows need stable row IDs")
        return value

    def row_key(row: dict[str, Any]) -> tuple[tuple[str, str, str | None, str | None], ...]:
        bindings = row.get("bindings")
        if not isinstance(bindings, dict):
            raise TraceContractError("join input rows need typed bindings")
        key: list[tuple[str, str, str | None, str | None]] = []
        for name in join_keys:
            value = bindings.get(name)
            if not isinstance(value, dict) or not isinstance(value.get("kind"), str) or not isinstance(value.get("value"), str):
                raise TraceContractError("join keys need typed values in every input row")
            if any(value.get(field) is not None and not isinstance(value.get(field), str) for field in ("datatype", "language")):
                raise TraceContractError("join key datatype and language metadata must be strings")
            key.append((value["kind"], value["value"], value.get("datatype"), value.get("language")))
        return tuple(key)

    left_ids = [row_id(row) for row in left_rows]
    right_ids = [row_id(row) for row in right_rows]
    output_ids = [row_id(row) for row in outputs]
    if len(set(left_ids)) != len(left_ids) or len(set(right_ids)) != len(right_ids):
        raise TraceContractError("join input row IDs must be unique within each branch")
    if len(set(output_ids)) != len(output_ids):
        raise TraceContractError("join output row IDs must be unique")

    candidate_pairs = len(left_rows) * len(right_rows)
    if evidence.get("candidate_pair_count") != candidate_pairs:
        raise TraceContractError("join candidate count does not match retained inputs")

    expected_pairs: list[tuple[str, str]] = []
    expected_partitions: dict[
        tuple[tuple[str, str, str | None, str | None], ...],
        dict[str, list[str]],
    ] = {}
    if join_keys:
        for side, rows in (("left", left_rows), ("right", right_rows)):
            for row in rows:
                key = row_key(row)
                expected_partitions.setdefault(key, {"left": [], "right": []})[side].append(row_id(row))

        actual_partitions: dict[
            tuple[tuple[str, str, str | None, str | None], ...],
            dict[str, Any],
        ] = {}
        partitions = evidence.get("partitions")
        if not isinstance(partitions, list):
            raise TraceContractError("shared-key join evidence needs a partition list")
        for partition in partitions:
            values = partition.get("shared_values") if isinstance(partition, dict) else None
            if (
                not isinstance(values, list)
                or any(not isinstance(item, dict) for item in values)
                or [item.get("variable") for item in values] != join_keys
            ):
                raise TraceContractError("join partition values must name every shared variable in order")
            key_values = []
            for item in values:
                value = item.get("value")
                if not isinstance(value, dict) or not isinstance(value.get("kind"), str) or not isinstance(value.get("value"), str):
                    raise TraceContractError("join partition values must retain typed values")
                if any(value.get(field) is not None and not isinstance(value.get(field), str) for field in ("datatype", "language")):
                    raise TraceContractError("partition datatype and language metadata must be strings")
                key_values.append((value["kind"], value["value"], value.get("datatype"), value.get("language")))
            key = tuple(key_values)
            if key in actual_partitions:
                raise TraceContractError("join evidence contains duplicate key partitions")
            actual_partitions[key] = partition
        if list(actual_partitions) != list(expected_partitions):
            raise TraceContractError("join evidence partitions do not cover input keys in stable order")
        for key, expected in expected_partitions.items():
            actual = actual_partitions[key]
            if actual.get("left_row_ids") != expected["left"] or actual.get("right_row_ids") != expected["right"]:
                raise TraceContractError("join partition row IDs do not match retained inputs")

        right_by_key: dict[tuple[tuple[str, str, str | None, str | None], ...], list[dict[str, Any]]] = {}
        for row in right_rows:
            right_by_key.setdefault(row_key(row), []).append(row)
        for left_row in left_rows:
            for right_row in right_by_key.get(row_key(left_row), []):
                expected_pairs.append((row_id(left_row), row_id(right_row)))
        unmatched_left = [
            row_id(row) for row in left_rows
            if not expected_partitions[row_key(row)]["right"]
        ]
        unmatched_right = [
            row_id(row) for row in right_rows
            if not expected_partitions[row_key(row)]["left"]
        ]
        expected_bucket_pairs = len(expected_pairs)
        if evidence.get("mode") != "exact_shared_key_partitions":
            raise TraceContractError("shared-variable join must use exact key partitions")
        if evidence.get("key_probe_count") != len(left_rows):
            raise TraceContractError("hash join key probe count does not match left inputs")
        if evidence.get("unmatched_left_row_ids") != unmatched_left or evidence.get("unmatched_right_row_ids") != unmatched_right:
            raise TraceContractError("join unmatched-row evidence does not match key partitions")
    else:
        if evidence.get("mode") != "cartesian_product" or evidence.get("partitions") != []:
            raise TraceContractError("join without shared variables must declare a cartesian product")
        if evidence.get("key_probe_count") is not None:
            raise TraceContractError("cartesian product cannot claim hash-key probes")
        if evidence.get("unmatched_left_row_ids") != [] or evidence.get("unmatched_right_row_ids") != []:
            raise TraceContractError("cartesian product cannot have unmatched input rows")
        expected_pairs = [(row_id(left), row_id(right)) for left in left_rows for right in right_rows]
        expected_bucket_pairs = candidate_pairs

    if evidence.get("bucket_pair_count") != expected_bucket_pairs:
        raise TraceContractError("join bucket-pair count does not match exact key groups")
    if evidence.get("matched_pair_count") != len(outputs) or evidence.get("matched_pair_count") != expected_bucket_pairs:
        raise TraceContractError("join match count does not match exact input/output pairs")
    if evidence.get("eliminated_pair_count") != candidate_pairs - expected_bucket_pairs:
        raise TraceContractError("join elimination count does not match exact key partitions")
    expected_reason = "JOIN_KEY_MISMATCH" if join_keys and candidate_pairs > expected_bucket_pairs else None
    if evidence.get("reason") != expected_reason:
        raise TraceContractError("join elimination reason does not match exact partitions")

    pairs = evidence.get("matched_pairs")
    if not isinstance(pairs, list):
        raise TraceContractError("join evidence needs matched pair lineage")
    actual_pairs = [(pair.get("left_row_id"), pair.get("right_row_id")) for pair in pairs if isinstance(pair, dict)]
    if actual_pairs != expected_pairs or len(pairs) != len(expected_pairs):
        raise TraceContractError("matched pair lineage does not match typed input rows")
    if [pair.get("output_row_id") for pair in pairs] != output_ids:
        raise TraceContractError("matched pair output IDs do not match retained merge outputs")
    left_by_id = {row_id(row): row for row in left_rows}
    right_by_id = {row_id(row): row for row in right_rows}

    def unique_lineage(left_values: Any, right_values: Any) -> list[str]:
        if not isinstance(left_values, list) or not isinstance(right_values, list):
            raise TraceContractError("join input rows need explicit provenance lists")
        return list(dict.fromkeys([*left_values, *right_values]))

    for (left_id, right_id), output_row in zip(expected_pairs, outputs):
        left_row = left_by_id[left_id]
        right_row = right_by_id[right_id]
        expected_bindings = dict(left_row["bindings"])
        expected_bindings.update(right_row["bindings"])
        if output_row.get("bindings") != expected_bindings:
            raise TraceContractError("merge output bindings do not match their input pair")
        for field in ("source_query_ids", "source_row_ids", "branch_ids"):
            expected_lineage = unique_lineage(left_row.get(field), right_row.get(field))
            if output_row.get(field) != expected_lineage:
                raise TraceContractError(f"merge output {field} do not match input provenance")


def _row_id(query_id: str, index: int) -> str:
    return f"{query_id}:row:{index + 1:06d}"


def _entity_id(value: Any) -> str | None:
    if isinstance(value, dict):
        direct = value.get("entity_id", value.get("id"))
        if direct is not None:
            return str(direct)
        if value.get("type") == "uri" and value.get("value"):
            return str(value["value"])
        return None
    if isinstance(value, str) and value:
        return value
    return None


def _candidate_metadata(value: Any) -> tuple[str | None, str | None, Any]:
    entity_id = _entity_id(value)
    if isinstance(value, dict):
        label = value.get("label")
        entity_type = value.get("entity_type", value.get("types"))
        return entity_id, str(label) if label is not None else None, entity_type
    return entity_id, None, None


def _validate_atom_provenance(event: dict[str, Any]) -> None:
    records = event.get("atom_provenance_by_row")
    rows = event.get("returned_rows")
    row_ids = event.get("returned_row_ids")
    relations = event.get("relation_ids")
    if not isinstance(records, list) or not isinstance(rows, list) or not isinstance(row_ids, list):
        raise TraceContractError("atom provenance needs explicit rows and row IDs")
    if not isinstance(relations, list) or not relations:
        raise TraceContractError("atom provenance needs ordered relation identities")
    if len(rows) != len(row_ids) or len(records) != len(rows):
        raise TraceContractError("atom provenance must cover each returned solution mapping")
    if any(not isinstance(row_id, str) or not row_id for row_id in row_ids) or len(set(row_ids)) != len(row_ids):
        raise TraceContractError("returned solution mapping IDs must be unique non-empty strings")
    if [row.get("row_id") if isinstance(row, dict) else None for row in rows] != row_ids:
        raise TraceContractError("returned solution mapping IDs must match returned rows")

    record_fields = {"returned_query_row_id", "atom_sources"}
    source_fields = {
        "atom_key",
        "relation_id",
        "direction",
        "logical_source_id",
        "source_id_kind",
        "physical_triple_observed",
        "observed_query_row_id",
        "physical_subject",
        "physical_object",
    }

    def valid_term(value: Any, *, subject: bool = False) -> bool:
        if not isinstance(value, dict) or set(value) != {"kind", "value", "datatype", "language"}:
            return False
        if value.get("kind") not in {"uri", "literal"}:
            return False
        if not isinstance(value.get("value"), str) or not value["value"].strip():
            return False
        datatype = value.get("datatype")
        language = value.get("language")
        if datatype is not None and (not isinstance(datatype, str) or not datatype.strip()):
            return False
        if language is not None and (not isinstance(language, str) or not language.strip()):
            return False
        if value["kind"] == "uri" and (datatype is not None or language is not None):
            return False
        if datatype is not None and language is not None:
            return False
        return not subject or value["kind"] == "uri"

    for record, row, row_id in zip(records, rows, row_ids):
        if not isinstance(record, dict) or set(record) != record_fields:
            raise TraceContractError("atom provenance record fields do not match the trace schema")
        if record["returned_query_row_id"] != row_id:
            raise TraceContractError("atom provenance points to a different observed query row")
        source_row_ids = row.get("source_row_ids") if isinstance(row, dict) else None
        if source_row_ids != [row_id]:
            raise TraceContractError("a fused result row must identify its observed query row only")
        sources = record["atom_sources"]
        if not isinstance(sources, list) or len(sources) != len(relations):
            raise TraceContractError("atom provenance must contain one source per query atom")
        for source, relation in zip(sources, relations):
            if not isinstance(source, dict) or set(source) != source_fields:
                raise TraceContractError("atom source fields do not match the reconstructed provenance schema")
            if not isinstance(relation, dict) or not isinstance(relation.get("relation_id"), str):
                raise TraceContractError("query relation identities must be explicit")
            if source["relation_id"] != relation["relation_id"]:
                raise TraceContractError("atom source relation differs from the fused query pattern")
            if source["direction"] not in {"forward", "reverse"}:
                raise TraceContractError("atom source direction is invalid")
            expected_direction = "head_to_tail" if source["direction"] == "forward" else "tail_to_head"
            if relation.get("direction") != expected_direction:
                raise TraceContractError("atom source direction differs from the fused query pattern")
            if not _is_sha256(source["atom_key"]):
                raise TraceContractError("atom source key must be a SHA-256 fingerprint")
            logical_id = source["logical_source_id"]
            if (
                not isinstance(logical_id, str)
                or not logical_id.startswith("logical-rdf-triple-")
                or not _is_sha256(logical_id.removeprefix("logical-rdf-triple-"))
            ):
                raise TraceContractError("logical RDF triple identity is malformed")
            if source["source_id_kind"] != "logical_reconstructed_rdf_triple":
                raise TraceContractError("atom identity must be labeled as logically reconstructed")
            if source["physical_triple_observed"] is not False:
                raise TraceContractError("a fused result mapping does not physically expose per-triple row IDs")
            if source["observed_query_row_id"] != row_id:
                raise TraceContractError("reconstructed atom identity must link to its observed query row")
            if not valid_term(source["physical_subject"], subject=True) or not valid_term(source["physical_object"]):
                raise TraceContractError("reconstructed atom identity needs typed physical RDF terms")


class TraceRecorder:
    """Append-only event collector with immutable case/run identity."""

    def __init__(
        self,
        *,
        dataset: str,
        question_id: str,
        cohort_hash: str,
        method: str,
        run_id: str,
        config_hash: str,
        clock: Callable[[], datetime] | None = None,
        max_events: int = 100_000,
    ) -> None:
        required = {
            "dataset": dataset,
            "question_id": question_id,
            "cohort_hash": cohort_hash,
            "method": method,
            "run_id": run_id,
            "config_hash": config_hash,
        }
        empty = [key for key, value in required.items() if not str(value).strip()]
        if empty:
            raise TraceContractError(f"missing trace identity fields: {', '.join(empty)}")
        if max_events < 2:
            raise TraceContractError("max_events must leave room for case start and end")
        self.identity = MappingProxyType(required)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.max_events = int(max_events)
        self._events: list[dict[str, Any]] = []
        self.closed = False
        self.dropped_event_count = 0
        self.observation_error: str | None = None
        self.emit("case_start", source_component="trace_recorder")

    @property
    def events(self) -> tuple[dict[str, Any], ...]:
        """Return detached snapshots so callers cannot rewrite stored evidence."""
        return tuple(json.loads(_canonical(event)) for event in self._events)

    def emit(self, event_type: str, **fields: Any) -> dict[str, Any]:
        if self.closed:
            raise TraceContractError("cannot append after case_end")
        reserved = set(self.identity) | {
            "trace_schema_version", "event_id", "sequence_no", "timestamp_utc", "event_type",
        }
        if reserved.intersection(fields):
            raise TraceContractError("event payload cannot replace trace identity or envelope fields")
        if len(self._events) >= self.max_events or (event_type != "case_end" and len(self._events) >= self.max_events - 1):
            self.dropped_event_count += 1
            raise TraceContractError("trace event limit reached")
        event = {
            "trace_schema_version": TRACE_SCHEMA_VERSION,
            **self.identity,
            "event_id": f"{self.identity['run_id']}:{self.identity['question_id']}:{len(self._events) + 1:06d}",
            "sequence_no": len(self._events) + 1,
            "timestamp_utc": self.clock().astimezone(timezone.utc).isoformat(),
            "event_type": event_type,
            **fields,
        }
        _assert_gold_free(event)
        # Freeze caller-owned nested rows at emission time. Keep the stored event
        # detached from both the input objects and the event returned to callers.
        encoded = _canonical(event)
        stored_event = json.loads(encoded)
        self._events.append(stored_event)
        if event_type == "case_end":
            self.closed = True
        return json.loads(encoded)

    def record_query(
        self,
        *,
        query_id: str,
        relation_ids: list[dict[str, str]],
        rows: list[dict[str, Any]],
        request_outcome: str = "completed",
        parent_query_id: str | None = None,
        branch_id: str | None = None,
        candidate_variable: str | None = None,
        row_limit: int | None = None,
        timed_out: bool = False,
        failure_reason: str | None = None,
        retry_count: int = 0,
        latency_ms: float | None = None,
    ) -> dict[str, Any]:
        if request_outcome not in REQUEST_OUTCOMES:
            raise TraceContractError(f"unknown request outcome: {request_outcome}")
        if retry_count < 0 or (latency_ms is not None and latency_ms < 0):
            raise TraceContractError("retry count and latency must be non-negative")
        if row_limit is not None and row_limit < 0:
            raise TraceContractError("row_limit must be non-negative")
        for relation in relation_ids:
            if not {"relation_id", "direction"}.issubset(relation):
                raise TraceContractError("each relation edge needs relation_id and direction")
            if relation["direction"] not in RELATION_DIRECTIONS:
                raise TraceContractError(f"invalid relation direction: {relation['direction']}")
        for row in rows:
            if not isinstance(row, dict):
                raise TraceContractError("query rows must be binding maps")

        limit = len(rows) if row_limit is None else max(0, int(row_limit))
        captured = rows[:limit]
        row_records = [
            {"row_id": _row_id(query_id, index), "bindings": row}
            for index, row in enumerate(captured)
        ]
        state = "complete"
        if timed_out or request_outcome in {"failed", "unknown"}:
            state = "partial"
        elif len(captured) < len(rows):
            state = "truncated"
        elif request_outcome != "completed":
            state = "unknown"

        candidate_map: dict[str, dict[str, Any]] = {}
        if candidate_variable is not None:
            for record in row_records:
                entity_id, label, entity_type = _candidate_metadata(record["bindings"].get(candidate_variable))
                if entity_id is None:
                    continue
                candidate = candidate_map.setdefault(entity_id, {
                    "entity_id": entity_id,
                    "label": label,
                    "entity_type": entity_type,
                    "branch_id": branch_id,
                    "producing_query_ids": [],
                    "binding_row_ids": [],
                })
                if label is not None:
                    candidate["label"] = label
                if entity_type is not None:
                    candidate["entity_type"] = entity_type
                if query_id not in candidate["producing_query_ids"]:
                    candidate["producing_query_ids"].append(query_id)
                candidate["binding_row_ids"].append(record["row_id"])

        return self.emit(
            "query_completed",
            query_id=query_id,
            parent_query_id=parent_query_id,
            branch_id=branch_id,
            relation_ids=relation_ids,
            request_outcome=request_outcome,
            returned_row_count=len(rows),
            captured_row_count=len(row_records),
            returned_rows=row_records,
            returned_row_ids=[item["row_id"] for item in row_records],
            candidate_provenance=list(candidate_map.values()),
            completeness={
                "state": state,
                "limit": row_limit,
                "timed_out": bool(timed_out),
                "failure_reason": failure_reason,
                "retry_count": retry_count,
                "row_set_sha256": _digest(rows),
            },
            latency_ms=latency_ms,
        )

    def record_request_attempt(
        self,
        *,
        service: str,
        request_id: str,
        attempt_no: int,
        outcome: str,
        parent_operation_id: str | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        latency_ms: float | None = None,
        cost_usd: float | None = None,
        cost_source: str | None = None,
        failure_reason: str | None = None,
        query_sha256: str | None = None,
    ) -> dict[str, Any]:
        if service not in {"llm", "sparql"}:
            raise TraceContractError("service must be llm or sparql")
        if outcome not in REQUEST_OUTCOMES:
            raise TraceContractError(f"unknown request outcome: {outcome}")
        if attempt_no < 1:
            raise TraceContractError("attempt_no starts at 1")
        optional_counts = [value for value in (input_tokens, output_tokens) if value is not None]
        if any(value < 0 for value in optional_counts):
            raise TraceContractError("token counts must be non-negative")
        if latency_ms is not None and latency_ms < 0:
            raise TraceContractError("latency must be non-negative")
        if cost_usd is not None and cost_usd < 0:
            raise TraceContractError("cost must be non-negative")
        return self.emit(
            "request_attempt",
            service=service,
            request_id=request_id,
            attempt_no=attempt_no,
            outcome=outcome,
            parent_operation_id=parent_operation_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=latency_ms,
            cost_usd=cost_usd,
            cost_source=cost_source,
            failure_reason=failure_reason,
            query_sha256=query_sha256,
        )

    def record_branch_merge(
        self,
        *,
        merge_id: str,
        operator: str,
        inputs: dict[str, list[dict[str, Any]]],
        outputs: list[dict[str, Any]],
        join_keys: list[str],
        eliminations: list[dict[str, Any]],
        completeness: dict[str, Any],
        elimination_evidence: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        operator = operator.upper()
        if operator not in {"AND", "OR"}:
            raise TraceContractError(f"unsupported merge operator: {operator}")
        state = completeness.get("state")
        if state not in COMPLETENESS:
            raise TraceContractError("merge completeness must be explicit")
        if state == "complete" and completeness.get("truncated") is True:
            raise TraceContractError("a truncated merge cannot be marked complete")
        if elimination_evidence is not None:
            counts = (
                elimination_evidence.get("candidate_pair_count"),
                elimination_evidence.get("matched_pair_count"),
                elimination_evidence.get("eliminated_pair_count"),
            )
            if any(not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in counts):
                raise TraceContractError("join evidence counts must be non-negative integers")
            if counts[0] != counts[1] + counts[2]:
                raise TraceContractError("join evidence candidate count must equal matched plus eliminated pairs")
            if elimination_evidence.get("schema") != "relational-join-evidence.v1":
                raise TraceContractError("unsupported relational join evidence schema")
            _validate_relational_join_evidence(
                inputs=inputs,
                outputs=outputs,
                join_keys=sorted(join_keys),
                evidence=elimination_evidence,
            )

        event = self.emit(
            "branch_merge",
            merge_id=merge_id,
            operator=operator,
            input_rows=inputs,
            input_row_counts={key: len(value) for key, value in inputs.items()},
            output_rows=outputs,
            output_row_count=len(outputs),
            join_keys=sorted(join_keys),
            eliminations=eliminations,
            completeness=completeness,
            **({"elimination_evidence": elimination_evidence} if elimination_evidence is not None else {}),
        )
        return event

    def record_terminal(
        self,
        *,
        input_candidate_ids: list[str],
        selected_ids: list[str],
        emitted_ids: list[str],
        transformations: list[dict[str, Any]] | None = None,
        serialization_error: str | None = None,
    ) -> dict[str, Any]:
        return self.emit(
            "terminal_selection",
            input_candidate_ids=input_candidate_ids,
            selected_ids=selected_ids,
            emitted_ids=emitted_ids,
            transformations=transformations or [],
            serialization_error=serialization_error,
        )

    def record_accounting(
        self,
        *,
        llm_requests: int,
        sparql_attempts: int,
        retries: int,
        input_tokens: int,
        output_tokens: int,
        latency_ms: float,
        cost_usd: float | None,
        cost_source: str | None,
    ) -> dict[str, Any]:
        numeric = [llm_requests, sparql_attempts, retries, input_tokens, output_tokens]
        if any(value < 0 for value in numeric) or latency_ms < 0 or (cost_usd is not None and cost_usd < 0):
            raise TraceContractError("accounting values must be non-negative")
        return self.emit(
            "operational_accounting",
            llm_requests=llm_requests,
            sparql_attempts=sparql_attempts,
            retries=retries,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=latency_ms,
            cost_usd=cost_usd,
            cost_source=cost_source,
        )

    def finish(self, *, terminal_status: str) -> dict[str, Any]:
        return self.emit(
            "case_end",
            terminal_status=terminal_status,
            dropped_event_count=self.dropped_event_count,
            observation_error=self.observation_error,
        )

    def validate(self) -> list[str]:
        errors = []
        if not self._events or self._events[0]["event_type"] != "case_start":
            errors.append("case_start_missing")
        if not self.closed or self._events[-1]["event_type"] != "case_end":
            errors.append("case_end_missing")
        if self.dropped_event_count:
            errors.append("trace_events_dropped")
        if self.observation_error:
            errors.append("runtime_observation_failed")
        for index, event in enumerate(self._events, start=1):
            if event["sequence_no"] != index:
                errors.append(f"event_{index}_sequence_invalid")
            if any(event.get(key) != value for key, value in self.identity.items()):
                errors.append(f"event_{index}_identity_mismatch")
            if event.get("trace_schema_version") != TRACE_SCHEMA_VERSION:
                errors.append(f"event_{index}_schema_mismatch")
            if event["event_type"] == "query_completed":
                complete = event["completeness"]["state"] == "complete"
                if event["captured_row_count"] != len(event["returned_rows"]):
                    errors.append(f"event_{index}_query_row_count_mismatch")
                if complete and event["returned_row_count"] != event["captured_row_count"]:
                    errors.append(f"event_{index}_query_false_complete")
                if "atom_provenance_by_row" in event:
                    try:
                        _validate_atom_provenance(event)
                    except TraceContractError:
                        errors.append(f"event_{index}_atom_provenance_invalid")
            if event["event_type"] == "branch_merge":
                if event["output_rows"] is not None and event["output_row_count"] != len(event["output_rows"]):
                    errors.append(f"event_{index}_merge_output_count_mismatch")
                if event["completeness"]["state"] == "complete":
                    if any(count != len(event["input_rows"][branch]) for branch, count in event["input_row_counts"].items()):
                        errors.append(f"event_{index}_merge_input_count_mismatch")
            if event["event_type"] == "plan_decision" and "frequency_estimates_by_atom_step" in event:
                try:
                    _validate_frequency_estimates(event)
                except TraceContractError:
                    errors.append(f"event_{index}_plan_frequency_evidence_invalid")
            if event["event_type"] == "plan_decision" and "candidate_selection_by_step" in event:
                try:
                    _validate_candidate_selection(event)
                except TraceContractError:
                    errors.append(f"event_{index}_candidate_selection_evidence_invalid")
            if event["event_type"] == "plan_decision" and (
                "adaptive_replan_by_step" in event or "adaptive_feedback_batch_limit" in event
            ):
                try:
                    if "adaptive_feedback_batch_limit" in event:
                        _validate_feedback_batch_budget(event)
                    if "adaptive_replan_by_step" in event:
                        _validate_adaptive_replans(event)
                        context = next(
                            (item for item in self._events if item["event_type"] == "execution_context"),
                            None,
                        )
                        first_step = event["adaptive_replan_by_step"][0]
                        if (
                            context is None
                            or context.get("iterative_bound_statistics_used") is not True
                            or context.get("path_seed_row_count") != first_step["input_row_count"]
                            or context.get("path_seed_rows_sha256") != first_step["input_rows_sha256"]
                            or context.get("path_seed_state") != "complete"
                        ):
                            raise TraceContractError("adaptive input does not match complete path evidence")
                except (TraceContractError, IndexError, KeyError, TypeError):
                    errors.append(f"event_{index}_adaptive_replan_evidence_invalid")
        return errors

    def write_jsonl(self, stream: TextIO) -> None:
        """Write events to a caller-owned stream; construction performs no I/O."""
        if not self.closed:
            raise TraceContractError("finish the case before writing the trace")
        for event in self._events:
            stream.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")


def validate_trace_events(events: Any) -> list[str]:
    """Validate a detached, serialized trace event list with the local contract."""
    if not isinstance(events, list) or len(events) < 2 or any(not isinstance(event, dict) for event in events):
        return ["trace_event_list_invalid"]
    first = events[0]
    identity_fields = ("dataset", "question_id", "cohort_hash", "method", "run_id", "config_hash")
    if any(not isinstance(first.get(field), str) or not first[field].strip() for field in identity_fields):
        return ["trace_identity_missing"]
    try:
        recorder = TraceRecorder(**{field: first[field] for field in identity_fields})
        detached = json.loads(_canonical(events))
        recorder._events = detached
        recorder.closed = bool(detached and detached[-1].get("event_type") == "case_end")
        ending = detached[-1] if detached else {}
        recorder.dropped_event_count = ending.get("dropped_event_count", 0)
        recorder.observation_error = ending.get("observation_error")
        for event in detached:
            _assert_gold_free(event)
        return recorder.validate()
    except (TraceContractError, KeyError, TypeError, ValueError):
        return ["trace_event_schema_invalid"]


def observed_call(
    call: Callable[..., Any],
    *args: Any,
    observer: Callable[[Any, BaseException | None], None] | None = None,
    **kwargs: Any,
) -> Any:
    """Call a deterministic operation unchanged, optionally observing its outcome."""
    try:
        result = call(*args, **kwargs)
    except BaseException as exc:
        if observer is not None:
            try:
                observer(None, exc)
            except Exception:
                pass
        raise
    if observer is not None:
        try:
            observer(result, None)
        except Exception:
            pass
    return result
