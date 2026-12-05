"""Test CoR answer safety and path-bound recovery for stale planner statistics."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from diagnostics.offline_cor_planner_ablation import (
    SOURCE_ORDER,
    STATISTICS_ORDER,
    _run_one,
)


CANDIDATE_COUNT = 512
DECOYS_PER_PREDICATE = 512
DATASET_SCOPE = "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts"


def _scenario_trace(item: dict[str, Any]) -> dict[str, Any]:
    summary = item["summary"]
    scenario = item["scenario"]
    return {
        "scenario_id": summary["scenario_id"],
        "statistics_profile": (
            "path_bound_fixture"
            if summary.get("use_bound_statistics")
            else "misleading_predicate_swapped"
            if summary["misleading_fixture_statistics"]
            else "exact_fixture"
        ),
        "attempt_limit": summary["attempt_limit"],
        "planner_relation_order": summary["planner_relation_order"],
        "estimated_rows_by_relation": summary["estimated_rows_by_relation"],
        "transport_dispatches": summary["transport_dispatches"],
        "answer_ids_sha256": summary["answer_ids_sha256"],
        "terminal_action": summary["terminal_action"],
        "constraint_state": summary["constraint_state"],
        "trace_validation_errors": scenario["trace_validation_errors"],
        "execution_traces": scenario["execution_traces"],
        "request_attempts": scenario["request_attempts"],
    }


def run_statistics_robustness() -> tuple[dict[str, Any], dict[str, Any]]:
    """Compare exact and predicate-swapped stats with five- and four-call caps."""
    common = {
        "candidate_count": CANDIDATE_COUNT,
        "decoys": DECOYS_PER_PREDICATE,
        "binding_pushdown": True,
    }
    exact_cap5 = _run_one(
        **common,
        use_fixture_statistics=True,
        strategy_name="robustness-exact-cap5",
        attempt_limit=5,
    )
    stale_cap5 = _run_one(
        **common,
        use_fixture_statistics=True,
        misleading_fixture_statistics=True,
        strategy_name="robustness-stale-cap5",
        attempt_limit=5,
    )
    exact_cap4 = _run_one(
        **common,
        use_fixture_statistics=True,
        strategy_name="robustness-exact-cap4",
        attempt_limit=4,
    )
    stale_cap4 = _run_one(
        **common,
        use_fixture_statistics=True,
        misleading_fixture_statistics=True,
        strategy_name="robustness-stale-cap4",
        attempt_limit=4,
        require_complete=False,
    )
    bound_statistics_cap4 = _run_one(
        **common,
        use_fixture_statistics=True,
        misleading_fixture_statistics=True,
        use_bound_statistics=True,
        strategy_name="robustness-stale-with-path-bound-statistics-cap4",
        attempt_limit=4,
    )

    for item in (exact_cap5, exact_cap4):
        item["summary"]["misleading_fixture_statistics"] = False
    for item in (stale_cap5, stale_cap4):
        item["summary"]["misleading_fixture_statistics"] = True
    bound_statistics_cap4["summary"]["misleading_fixture_statistics"] = True
    for item in (exact_cap5, stale_cap5, exact_cap4, stale_cap4, bound_statistics_cap4):
        item["summary"]["use_bound_statistics"] = item is bound_statistics_cap4

    exact5 = exact_cap5["summary"]
    stale5 = stale_cap5["summary"]
    exact4 = exact_cap4["summary"]
    stale4 = stale_cap4["summary"]
    bound4 = bound_statistics_cap4["summary"]
    if exact5["planner_relation_order"] != STATISTICS_ORDER:
        raise AssertionError("exact fixture statistics did not select the expected order")
    if stale5["planner_relation_order"] != SOURCE_ORDER:
        raise AssertionError("predicate-swapped stale statistics did not reverse the selected order")
    if bound4["planner_relation_order"] != STATISTICS_ORDER:
        raise AssertionError("path-bound statistics did not recover the selective constraint order")
    for field in (
        "answer_ids_sha256",
        "answer_multiplicity_sha256",
        "lineage_shape_sha256",
    ):
        if exact5[field] != stale5[field]:
            raise AssertionError(f"complete stale-statistics run changed {field}")
        if exact5[field] != exact4[field]:
            raise AssertionError(f"four-call exact-statistics run changed {field}")
        if exact5[field] != bound4[field]:
            raise AssertionError(f"path-bound statistics changed complete {field}")
    if exact4["constraint_state"] != "complete" or exact4["transport_dispatches"] != 4:
        raise AssertionError("exact statistics failed to complete within the four-call cap")
    if (
        bound4["constraint_state"] != "complete"
        or bound4["transport_dispatches"] != 4
        or bound4["answer_count"] != 256
        or bound4["denied_before_dispatch"]
        or bound4["terminal_returned_rows"] != exact4["terminal_returned_rows"]
        or "statistics_for_bound" not in bound4["planner_hint_source"]
    ):
        raise AssertionError("path-bound statistics did not recover within the four-call cap")
    if (
        stale4["constraint_state"] != "failed"
        or stale4["terminal_action"] != "INCOMPLETE_EXECUTION"
        or stale4["answer_count"] != 0
        or stale4["denied_before_dispatch"] != 1
        or stale4["transport_dispatches"] != 4
        or stale4["direct_fallback_calls"] != 0
    ):
        raise AssertionError("stale statistics did not fail closed at the four-call cap")
    if any(
        errors
        for item in (exact_cap5, stale_cap5, exact_cap4, stale_cap4, bound_statistics_cap4)
        for errors in item["scenario"]["trace_validation_errors"]
    ):
        raise AssertionError("a stale-statistics execution trace failed validation")

    record = {
        "schema": "cor-relational-statistics-robustness.v1",
        "dataset_scope": DATASET_SCOPE,
        "external_requests": {"graph": 0, "openai": 0, "sparql": 0},
        "fixture": {
            "candidate_count": CANDIDATE_COUNT,
            "decoys_per_terminal_predicate": DECOYS_PER_PREDICATE,
            "terminal_constraints": list(SOURCE_ORDER),
            "exact_statistics_order": list(STATISTICS_ORDER),
            "request_caps": [4, 5],
            "path_bound_statistics_extra_transport_calls": 0,
        },
        "statistics_perturbation": (
            "Each terminal predicate receives the other predicate's exact synthetic "
            "AtomStatistics. Counts and typed frequencies remain internally valid, "
            "but their predicate association is deliberately stale."
        ),
        "path_bound_statistics_source": (
            "Opt-in fixture adapter counts each atom against distinct typed answer values "
            "already observed in the CoR path rows; this exact local scan makes no transport call."
        ),
        "scenarios": {
            "exact_cap5": exact5,
            "stale_cap5": stale5,
            "exact_cap4": exact4,
            "stale_cap4": stale4,
            "path_bound_statistics_cap4": bound4,
        },
        "comparison": {
            "complete_stale_run_preserves_answer_ids": exact5["answer_ids_sha256"] == stale5["answer_ids_sha256"],
            "complete_stale_run_preserves_multiplicity": exact5["answer_multiplicity_sha256"] == stale5["answer_multiplicity_sha256"],
            "complete_stale_run_preserves_lineage_shape": exact5["lineage_shape_sha256"] == stale5["lineage_shape_sha256"],
            "exact_statistics_finish_at_cap4": exact4["constraint_state"] == "complete",
            "stale_statistics_fail_closed_at_cap4": stale4["constraint_state"] == "failed" and stale4["answer_count"] == 0,
            "stale_estimates_selected_source_order": stale5["planner_relation_order"] == SOURCE_ORDER,
            "path_bound_statistics_recover_complete_answers_at_cap4": (
                bound4["constraint_state"] == "complete"
                and bound4["answer_ids_sha256"] == exact4["answer_ids_sha256"]
            ),
            "path_bound_statistics_match_exact_terminal_row_count": (
                bound4["terminal_returned_rows"] == exact4["terminal_returned_rows"]
            ),
        },
        "interpretation": (
            "Complete relational execution remains semantically invariant to the tested "
            "statistics perturbation. Under a cap that the stale order cannot meet, CoR "
            "returns no partial answers; the optional path-bound fixture estimator restores "
            "the selective order. This does not measure live estimator freshness, scan work, "
            "or endpoint cost."
        ),
    }
    trace = {
        "schema": "cor-relational-statistics-robustness-traces.v1",
        "dataset_scope": DATASET_SCOPE,
        "external_requests": {"graph": 0, "openai": 0, "sparql": 0},
        "fixture": {"candidate_count": CANDIDATE_COUNT, "decoys_per_terminal_predicate": DECOYS_PER_PREDICATE},
        "scenarios": [
            _scenario_trace(exact_cap4),
            _scenario_trace(stale_cap4),
            _scenario_trace(bound_statistics_cap4),
        ],
    }
    return record, trace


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
    record, trace = run_statistics_robustness()
    for path, value in ((args.output, record), (args.trace_output, trace)):
        try:
            with path.open("x", encoding="utf-8") as stream:
                stream.write(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        except FileExistsError as exc:
            raise SystemExit(f"refusing to overwrite existing output: {path}") from exc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
