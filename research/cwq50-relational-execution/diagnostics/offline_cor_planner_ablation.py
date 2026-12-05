"""Compare CoR terminal constraint order with and without fixture statistics."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from diagnostics.offline_cor_chunk_stress import (
    VALUES_CHUNK_LIMIT,
    VALUES_ROW_LIMIT,
    _scenario,
    build_cor_chunk_stress_run,
)


CANDIDATE_COUNTS = (128, 256, 257, 384, 512)
DECOY_COUNTS = (0, 512)
REQUEST_CAP = 5
DATASET_SCOPE = "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts"
SOURCE_ORDER = ["rel.nationality", "rel.profession"]
STATISTICS_ORDER = ["rel.profession", "rel.nationality"]
_FULL_TRACE_POINT = (512, 512)


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _lineage_shape(scenario: dict[str, Any]) -> list[tuple[str, int, int, int]]:
    return sorted(
        (
            row["answer_id"],
            len(row["source_path_row_ids"]),
            row["source_query_count"],
            row["source_row_count"],
        )
        for row in scenario["answer_lineage"]
    )


def _run_one(
    candidate_count: int,
    decoys: int,
    *,
    binding_pushdown: bool,
    use_fixture_statistics: bool,
    strategy_name: str,
    misleading_fixture_statistics: bool = False,
    use_bound_statistics: bool = False,
    attempt_limit: int = REQUEST_CAP,
    require_complete: bool = True,
) -> dict[str, Any]:
    run_id = f"synthetic-cor-planner-c{candidate_count}-d{decoys}-{strategy_name}"
    stress = build_cor_chunk_stress_run(
        binding_pushdown=binding_pushdown,
        attempt_limit=attempt_limit,
        run_id=run_id,
        candidate_count=candidate_count,
        decoy_count_per_predicate=decoys,
        use_fixture_statistics=use_fixture_statistics,
        misleading_fixture_statistics=misleading_fixture_statistics,
        use_bound_statistics=use_bound_statistics,
    )
    scenario = _scenario(run_id, stress)
    execution = stress.run.execution
    planner_events = [
        event
        for event in scenario["execution_traces"][-1]
        if event.get("event_type") == "plan_decision"
    ]
    if len(planner_events) != 1:
        raise AssertionError(f"terminal CoR trace has no unique planner decision: {run_id}")
    planner_event = planner_events[0]
    lineage = _lineage_shape(scenario)
    summary = {
        "scenario_id": run_id,
        "binding_pushdown": binding_pushdown,
        "use_fixture_statistics": use_fixture_statistics,
        "attempt_limit": attempt_limit,
        "planner_relation_order": list(execution.decision.planned_relation_ids),
        "planner_hint_source": planner_event["hint_source"],
        "estimated_rows_by_relation": dict(execution.decision.estimate_by_relation),
        "transport_dispatches": scenario["transport_dispatches"],
        "reserved_sparql_attempts": scenario["reserved_sparql_attempts"],
        "denied_before_dispatch": scenario["denied_before_dispatch"],
        "terminal_returned_rows": scenario["terminal_returned_rows"],
        "path_candidate_count": scenario["path_candidate_count"],
        "reasoner_candidate_count": scenario["reasoner_candidate_count"],
        "constraint_state": scenario["constraint_state"],
        "terminal_action": scenario["terminal_action"],
        "direct_fallback_calls": scenario["direct_fallback_calls"],
        "answer_count": len(scenario["answer_ids"]),
        "answer_row_count": scenario["answer_row_count"],
        "answer_ids_sha256": _sha256("\n".join(scenario["answer_ids"]).encode("utf-8")),
        "answer_multiplicity_sha256": _sha256(
            json.dumps(
                scenario["answer_multiplicity_by_id"],
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ),
        "lineage_shape_sha256": _sha256(
            json.dumps(lineage, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ),
        "lineage_row_count": len(scenario["answer_lineage"]),
        "all_answer_rows_retain_path_lineage": len(scenario["answer_lineage"])
        == scenario["answer_row_count"]
        and all(row["source_path_row_ids"] for row in scenario["answer_lineage"]),
        "trace_event_counts": [len(events) for events in scenario["execution_traces"]],
        "trace_validation_error_count": sum(
            len(errors) for errors in scenario["trace_validation_errors"]
        ),
        "all_requests_completed": bool(scenario["request_attempts"])
        and all(
            attempt["outcome"] == "completed" and attempt["reservation_made"]
            for attempt in scenario["request_attempts"]
        ),
    }
    if summary["path_candidate_count"] != candidate_count or summary["reasoner_candidate_count"] != candidate_count:
        raise AssertionError(f"CoR did not pass all path candidates to reasoning for {run_id}")
    if summary["direct_fallback_calls"] or not summary["all_answer_rows_retain_path_lineage"]:
        raise AssertionError(f"fallback or provenance contract failed for {run_id}")
    if summary["trace_validation_error_count"]:
        raise AssertionError(f"trace validation failed for {run_id}")
    if summary["transport_dispatches"] > attempt_limit:
        raise AssertionError(f"request cap exceeded for {run_id}")
    if require_complete:
        if summary["constraint_state"] != "complete" or summary["terminal_action"] != "Stop":
            raise AssertionError(f"terminal constraints did not complete for {run_id}")
        if summary["denied_before_dispatch"] or not summary["all_requests_completed"]:
            raise AssertionError(f"complete run has incomplete request accounting for {run_id}")
    elif (
        summary["constraint_state"] != "failed"
        or summary["terminal_action"] != "INCOMPLETE_EXECUTION"
        or summary["answer_count"] != 0
        or summary["denied_before_dispatch"] != 1
        or summary["all_requests_completed"]
        or not scenario["request_attempts"]
        or scenario["request_attempts"][-1]["outcome"] != "denied_before_dispatch"
        or scenario["request_attempts"][-1]["reservation_made"]
    ):
        raise AssertionError(f"budget-exhausted run did not fail closed for {run_id}")
    expected_order = (
        STATISTICS_ORDER
        if use_bound_statistics or (use_fixture_statistics and not misleading_fixture_statistics)
        else SOURCE_ORDER
    )
    if summary["planner_relation_order"] != expected_order:
        raise AssertionError(
            f"unexpected constraint order for {run_id}: {summary['planner_relation_order']}"
        )
    if use_fixture_statistics != (summary["planner_hint_source"] != "none"):
        raise AssertionError(f"planner hint source does not match the configured fixture for {run_id}")
    return {"summary": summary, "scenario": scenario}


def run_cor_planner_order_ablation() -> tuple[dict[str, Any], dict[str, Any]]:
    """Compare unbound, source-order pushdown, and exact-statistics pushdown."""
    grid: list[dict[str, Any]] = []
    trace_scenarios: list[dict[str, Any]] = []
    for candidate_count in CANDIDATE_COUNTS:
        for decoys in DECOY_COUNTS:
            unbound = _run_one(
                candidate_count, decoys, binding_pushdown=False,
                use_fixture_statistics=False, strategy_name="unbound",
            )
            source_order = _run_one(
                candidate_count, decoys, binding_pushdown=True,
                use_fixture_statistics=False, strategy_name="chunked-source-order",
            )
            planned = _run_one(
                candidate_count, decoys, binding_pushdown=True,
                use_fixture_statistics=True, strategy_name="chunked-statistics-order",
            )
            scenarios = [unbound, source_order, planned]
            reference_ids = unbound["summary"]["answer_ids_sha256"]
            reference_multiplicity = unbound["summary"]["answer_multiplicity_sha256"]
            reference_lineage = unbound["summary"]["lineage_shape_sha256"]
            if any(
                item["summary"]["answer_ids_sha256"] != reference_ids
                or item["summary"]["answer_multiplicity_sha256"] != reference_multiplicity
                or item["summary"]["lineage_shape_sha256"] != reference_lineage
                for item in scenarios[1:]
            ):
                raise AssertionError(
                    f"plan order changed answers or provenance at candidates={candidate_count}, decoys={decoys}"
                )

            unbound_summary = unbound["summary"]
            source_summary = source_order["summary"]
            planned_summary = planned["summary"]
            grid.append({
                "candidate_count": candidate_count,
                "decoy_rows_per_predicate": decoys,
                "unbound_reference": unbound_summary,
                "chunked_source_order": source_summary,
                "chunked_statistics_order": planned_summary,
                "comparison": {
                    "same_answer_ids": True,
                    "same_answer_row_multiplicity": True,
                    "same_lineage_shape": True,
                    "statistics_order_rows_saved_vs_source_order": (
                        source_summary["terminal_returned_rows"]
                        - planned_summary["terminal_returned_rows"]
                    ),
                    "statistics_order_calls_saved_vs_source_order": (
                        source_summary["transport_dispatches"]
                        - planned_summary["transport_dispatches"]
                    ),
                },
            })


    limited_source_order = _run_one(
        *_FULL_TRACE_POINT,
        binding_pushdown=True,
        use_fixture_statistics=False,
        strategy_name="chunked-source-order-cap4",
        attempt_limit=4,
        require_complete=False,
    )
    limited_statistics_order = _run_one(
        *_FULL_TRACE_POINT,
        binding_pushdown=True,
        use_fixture_statistics=True,
        strategy_name="chunked-statistics-order-cap4",
        attempt_limit=4,
    )
    full_point = next(
        point for point in grid
        if (point["candidate_count"], point["decoy_rows_per_predicate"]) == _FULL_TRACE_POINT
    )
    if (
        limited_statistics_order["summary"]["answer_ids_sha256"]
        != full_point["chunked_statistics_order"]["answer_ids_sha256"]
    ):
        raise AssertionError("four-call statistics order changed the complete reference answers")
    limited_scenario = limited_statistics_order["scenario"]
    limited_summary = limited_statistics_order["summary"]
    trace_scenarios.append({
        "scenario_id": limited_summary["scenario_id"],
        "planner_relation_order": limited_summary["planner_relation_order"],
        "planner_hint_source": limited_summary["planner_hint_source"],
        "transport_dispatches": limited_summary["transport_dispatches"],
        "answer_ids_sha256": limited_summary["answer_ids_sha256"],
        "trace_validation_errors": limited_scenario["trace_validation_errors"],
        "execution_traces": limited_scenario["execution_traces"],
        "request_attempts": limited_scenario["request_attempts"],
    })

    record = {
        "schema": "cor-relational-planner-order-ablation.v1",
        "dataset_scope": DATASET_SCOPE,
        "external_requests": {"graph": 0, "openai": 0, "sparql": 0},
        "fixture": {
            "candidate_counts": list(CANDIDATE_COUNTS),
            "decoy_rows_per_predicate": list(DECOY_COUNTS),
            "values_row_limit": VALUES_ROW_LIMIT,
            "values_chunk_limit": VALUES_CHUNK_LIMIT,
            "shared_request_cap": REQUEST_CAP,
            "source_constraint_order": SOURCE_ORDER,
            "statistics_selected_order": STATISTICS_ORDER,
            "statistics_source": "exact counts/frequencies from the same synthetic fixture triples",
        },
        "measurement": (
            "Returned JSON rows and dispatches from an in-process mock transport. "
            "The exact-statistics adapter sees the entire synthetic fixture and is not a live endpoint estimator."
        ),
        "trace_artifact": "cor-planner-order-traces.v1.json",
        "budget_control": {
            "candidate_count": _FULL_TRACE_POINT[0],
            "decoy_rows_per_predicate": _FULL_TRACE_POINT[1],
            "attempt_limit": 4,
            "source_order": limited_source_order["summary"],
            "statistics_order": limited_statistics_order["summary"],
            "source_order_final_attempt": limited_source_order["scenario"]["request_attempts"][-1],
            "statistics_answers_match_five_call_reference": True,
        },
        "grid": grid,
    }
    full_trace = {
        "schema": "cor-relational-planner-order-traces.v1",
        "dataset_scope": DATASET_SCOPE,
        "external_requests": {"graph": 0, "openai": 0, "sparql": 0},
        "fixture_point": {"candidate_count": _FULL_TRACE_POINT[0], "decoy_rows_per_predicate": _FULL_TRACE_POINT[1]},
        "scenarios": trace_scenarios,
    }
    if len(grid) != len(CANDIDATE_COUNTS) * len(DECOY_COUNTS) or len(trace_scenarios) != 1:
        raise AssertionError("planner ablation result matrix or trace example is incomplete")
    return record, full_trace


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--trace-output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.resolve() == args.trace_output.resolve():
        parser.error("--output and --trace-output must differ")
    for path in (args.output, args.trace_output):
        if path.exists():
            raise SystemExit(f"refusing to overwrite existing output: {path}")
    record, full_trace = run_cor_planner_order_ablation()
    payloads = (
        (args.output, record),
        (args.trace_output, full_trace),
    )
    for path, value in payloads:
        encoded = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        try:
            with path.open("x", encoding="utf-8") as stream:
                stream.write(encoded)
        except FileExistsError as exc:
            raise SystemExit(f"refusing to overwrite existing output: {path}") from exc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
