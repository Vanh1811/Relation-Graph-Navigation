"""Project relational-executor evidence into the phase-local trace envelope."""

from __future__ import annotations

from typing import Any

from diagnostics.trace_contract import TraceContractError, TraceRecorder

from .bindings import CompletenessState, ValueKind
from .executor import ExecutionResult


_TRACE_STATES = {
    CompletenessState.COMPLETE: "complete",
    CompletenessState.TRUNCATED: "truncated",
    CompletenessState.PARTIAL: "partial",
    CompletenessState.TIMEOUT: "partial",
    CompletenessState.FAILED: "partial",
    CompletenessState.MISSING: "unknown",
    CompletenessState.UNKNOWN: "unknown",
}
_DIRECTIONS = {"forward": "head_to_tail", "reverse": "tail_to_head"}


def trace_state(state: CompletenessState) -> str:
    """Map executor states onto the trace contract's case-level vocabulary."""
    return _TRACE_STATES[state]


def _query_outcome(state: CompletenessState) -> str:
    if state in {
        CompletenessState.COMPLETE,
        CompletenessState.TRUNCATED,
        CompletenessState.PARTIAL,
    }:
        return "completed"
    if state in {CompletenessState.TIMEOUT, CompletenessState.FAILED}:
        return "failed"
    return "unknown"


def _candidate_provenance(event: dict[str, Any]) -> list[dict[str, Any]]:
    query_id = event["query_id"]
    branch_id = event["branch_id"]
    candidates: dict[tuple[str, str], dict[str, Any]] = {}
    for row in event["returned_rows"]:
        for variable, value in row["bindings"].items():
            if value.get("kind") != ValueKind.URI.value or not value.get("value"):
                continue
            entity_id = value["value"]
            key = (variable, entity_id)
            candidate = candidates.setdefault(
                key,
                {
                    "entity_id": entity_id,
                    "label": None,
                    "entity_type": None,
                    "branch_id": branch_id,
                    "binding_variable": variable,
                    "producing_query_ids": [],
                    "binding_row_ids": [],
                },
            )
            if query_id not in candidate["producing_query_ids"]:
                candidate["producing_query_ids"].append(query_id)
            if row["row_id"] not in candidate["binding_row_ids"]:
                candidate["binding_row_ids"].append(row["row_id"])
    return list(candidates.values())


def append_execution_events(result: ExecutionResult, trace: TraceRecorder) -> None:
    """Append query, merge and terminal evidence without closing ``trace``.

    The caller owns request accounting and case closure so adapter-specific
    network, retry and token counters can be recorded from their real source.
    Executor row IDs are preserved verbatim in query and merge records.
    """
    if trace.closed:
        raise TraceContractError("cannot project execution into a closed trace")

    for event in result.events:
        event_type = event.get("event_type")
        if event_type == "query_completed":
            source_state = CompletenessState(event["completeness"]["state"])
            dispatch_evidence = event.get("dispatch_evidence")
            physical_attempts = (
                dispatch_evidence.get("physical_attempts", [])
                if isinstance(dispatch_evidence, dict)
                else []
            )
            retry_count = sum(
                bool(attempt.get("retry"))
                for attempt in physical_attempts
                if isinstance(attempt, dict)
            ) if isinstance(physical_attempts, (list, tuple)) else 0
            source_relations = event.get("relation_ids")
            if source_relations is None:
                source_relations = [{
                    "relation_id": event["relation_id"],
                    "direction": event["direction"],
                }]
            trace.emit(
                "query_completed",
                source_component="relational_executor",
                plan_sha256=result.plan_sha256,
                query_id=event["query_id"],
                parent_query_id=None,
                branch_id=event["branch_id"],
                relation_ids=[
                    {
                        "relation_id": relation["relation_id"],
                        "direction": _DIRECTIONS[relation["direction"]],
                    }
                    for relation in source_relations
                ],
                request_outcome=_query_outcome(source_state),
                dispatch_evidence=dispatch_evidence,
                returned_row_count=event["returned_row_count"],
                captured_row_count=event["captured_row_count"],
                returned_rows=event["returned_rows"],
                returned_row_ids=event["returned_row_ids"],
                candidate_provenance=_candidate_provenance(event),
                atom_provenance_by_row=event.get("atom_provenance_by_row"),
                binding_pushdown=event.get("binding_pushdown"),
                completeness={
                    "state": trace_state(source_state),
                    "source_state": source_state.value,
                    "limit": event["completeness"]["limit"],
                    "timed_out": source_state == CompletenessState.TIMEOUT,
                    "failure_reason": event["completeness"]["failure_code"],
                    "retry_count": retry_count,
                    "row_set_sha256": event["completeness"]["row_set_sha256"],
                    "digest_scope": event["completeness"]["digest_scope"],
                },
            )
        elif event_type == "branch_merge":
            source_state = CompletenessState(event["completeness"]["state"])
            child_states = event["completeness"].get("child_states", {})
            trace.record_branch_merge(
                merge_id=event["merge_id"],
                operator=event["operator"],
                inputs=event["input_rows"],
                outputs=event["output_rows"],
                join_keys=event["join_keys"],
                eliminations=event["eliminations"],
                elimination_evidence=event.get("elimination_evidence"),
                completeness={
                    "state": trace_state(source_state),
                    "source_state": source_state.value,
                    "truncated": source_state == CompletenessState.TRUNCATED,
                    "input_rows_scope": "complete" if source_state == CompletenessState.COMPLETE else "captured",
                    "child_states": {
                        branch: trace_state(CompletenessState(state))
                        for branch, state in child_states.items()
                    },
                    "skipped_branch_reasons": event["completeness"].get("skipped_branch_reasons", {}),
                },
            )
        elif event_type == "comparison_filter":
            source_state = CompletenessState(event["completeness"]["state"])
            input_state = CompletenessState(event["completeness"]["input_state"])
            trace.emit(
                "comparison_filter",
                source_component="relational_executor",
                plan_sha256=result.plan_sha256,
                branch_id=event["branch_id"],
                input_branch_id=event["input_branch_id"],
                variable=event["variable"],
                operator=event["operator"],
                comparison_constant=event["comparison_constant"],
                input_row_ids=event["input_row_ids"],
                matched_row_ids=event["matched_row_ids"],
                rejected_row_ids=event["rejected_row_ids"],
                input_row_count=event["input_row_count"],
                evaluated_row_count=event["evaluated_row_count"],
                matched_row_count=event["matched_row_count"],
                rejected_row_count=event["rejected_row_count"],
                failure_code=event["failure_code"],
                completeness={
                    "state": trace_state(source_state),
                    "source_state": source_state.value,
                    "input_state": trace_state(input_state),
                },
            )
        elif event_type == "terminal_selection":
            source_state = CompletenessState(event["completeness"]["state"])
            observed_ids = list(dict.fromkeys(
                answer.value.value
                for answer in result.observed_answers
                if answer.value.kind == ValueKind.URI
            ))
            emitted_ids = list(result.emitted_ids)
            trace.emit(
                "terminal_selection",
                input_candidate_ids=observed_ids,
                selected_ids=emitted_ids,
                emitted_ids=emitted_ids,
                transformations=[{"operation": "typed_answer_emission", "status": "complete" if source_state == CompletenessState.COMPLETE else "suppressed_incomplete_execution"}],
                serialization_error=None,
                observed_values=[answer.to_dict() for answer in result.observed_answers],
                emitted_values=[answer.to_dict() for answer in result.emitted_answers],
                completeness={
                    "state": trace_state(source_state),
                    "source_state": source_state.value,
                },
                plan_sha256=result.plan_sha256,
            )
        else:
            raise TraceContractError(f"unsupported relational event type: {event_type!r}")
