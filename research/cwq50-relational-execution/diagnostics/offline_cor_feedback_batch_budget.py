"""Compare zero, one, and two post-join CoR feedback batches offline."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from diagnostics.offline_cor_feedback_overlap_robustness import (
    MODES,
    REPLICATIONS_PER_MODE,
    member_sets_for,
)
from diagnostics.offline_cor_four_constraint_feedback import (
    COMPLETE_CALL_CAP,
    PATH_CANDIDATES,
    SOURCE_RELATION_ORDER,
    _artifact_json,
    _digest,
    _run_one,
)


DATASET_SCOPE = "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts"
BATCH_LIMITS = (0, 1, 2)
STRATEGIES = tuple(f"iterative_feedback_cap{limit}" for limit in BATCH_LIMITS)
EXPECTED_ESTIMATOR_PASSES = {0: 2, 1: 3, 2: 4}
FIXTURE_TRIPLE_COUNT = PATH_CANDIDATES * 5


def _distribution(values: list[int]) -> dict[str, int | float]:
    if not values:
        raise ValueError("a batch comparison needs at least one fixture")
    ordered = sorted(values)
    middle = ordered[len(ordered) // 2] if len(ordered) % 2 else (
        ordered[len(ordered) // 2 - 1] + ordered[len(ordered) // 2]
    ) / 2
    return {
        "wins": sum(value > 0 for value in values),
        "ties": sum(value == 0 for value in values),
        "regressions": sum(value < 0 for value in values),
        "mean_rows_saved": round(sum(values) / len(values), 3),
        "median_rows_saved": middle,
        "min_rows_saved": min(values),
        "max_rows_saved": max(values),
    }


def run_feedback_batch_budget_sweep() -> tuple[dict[str, Any], dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    representative_traces: dict[str, list[list[dict[str, Any]]]] = {}
    deltas_by_mode = {
        mode: {"cap0_minus_cap1": [], "cap0_minus_cap2": [], "cap1_minus_cap2": []}
        for mode in MODES
    }

    for mode in MODES:
        for seed in range(REPLICATIONS_PER_MODE):
            case_id = f"batch_{mode}_{seed:02d}"
            member_sets = member_sets_for(mode, seed)
            full_runs: dict[str, dict[str, Any]] = {}
            summary_runs: dict[str, dict[str, Any]] = {}
            for limit, strategy in zip(BATCH_LIMITS, STRATEGIES, strict=True):
                run, traces = _run_one(
                    case_id,
                    strategy,
                    member_sets=member_sets,
                )
                if (
                    run["constraint_state"] != "complete"
                    or run["transport_dispatches"] != COMPLETE_CALL_CAP
                    or run["denied_before_dispatch"] != 0
                    or run["direct_fallback_calls"] != 0
                    or run["trace_validation_errors"] != [[], []]
                    or run["external_requests"] != {"graph": 0, "openai": 0, "sparql": 0}
                    or run["adaptive_feedback_batch_limit"] != limit
                    or run["adaptive_feedback_batches_used"] != limit
                    or run["estimator_graph_passes"] != EXPECTED_ESTIMATOR_PASSES[limit]
                ):
                    raise AssertionError(f"{case_id}/{strategy} violated its batch/call/trace contract")
                full_runs[strategy] = run
                summary_runs[strategy] = {
                    key: run[key]
                    for key in (
                        "terminal_returned_rows",
                        "executed_relation_order",
                        "transport_dispatches",
                        "answer_count",
                        "answer_ids_sha256",
                        "answer_multiplicity_sha256",
                        "lineage_shape_sha256",
                        "trace_event_count",
                        "trace_events_sha256",
                        "estimator_graph_passes",
                        "estimator_triple_visits",
                        "estimator_atom_predicate_checks",
                        "adaptive_feedback_batch_limit",
                        "adaptive_feedback_batches_used",
                        "adaptive_feedback_batch_step_indexes",
                        "trace_validation_errors",
                    )
                }
                if seed == 0:
                    representative_traces[f"{case_id}_{strategy}"] = traces

            for field in (
                "answer_count",
                "answer_ids_sha256",
                "answer_multiplicity_sha256",
                "lineage_shape_sha256",
            ):
                if len({full_runs[strategy][field] for strategy in STRATEGIES}) != 1:
                    raise AssertionError(f"{case_id} batch limits disagree on {field}")
            rows = [full_runs[strategy]["terminal_returned_rows"] for strategy in STRATEGIES]
            cap0_minus_cap1 = rows[0] - rows[1]
            cap0_minus_cap2 = rows[0] - rows[2]
            cap1_minus_cap2 = rows[1] - rows[2]
            deltas_by_mode[mode]["cap0_minus_cap1"].append(cap0_minus_cap1)
            deltas_by_mode[mode]["cap0_minus_cap2"].append(cap0_minus_cap2)
            deltas_by_mode[mode]["cap1_minus_cap2"].append(cap1_minus_cap2)
            cases.append({
                "case_id": case_id,
                "overlap_mode": mode,
                "seed": seed,
                "strategy_runs": summary_runs,
                "rows_saved_by_feedback": {
                    "cap0_vs_cap1": cap0_minus_cap1,
                    "cap0_vs_cap2": cap0_minus_cap2,
                    "cap1_vs_cap2": cap1_minus_cap2,
                },
                "answers_multiplicity_and_lineage_match": True,
            })

    mode_summary: dict[str, Any] = {}
    all_deltas = {key: [] for key in ("cap0_minus_cap1", "cap0_minus_cap2", "cap1_minus_cap2")}
    for mode in MODES:
        deltas = deltas_by_mode[mode]
        for key, values in deltas.items():
            all_deltas[key].extend(values)
        mode_summary[mode] = {
            "fixtures": REPLICATIONS_PER_MODE,
            "rows_saved_cap0_vs_cap1": _distribution(deltas["cap0_minus_cap1"]),
            "rows_saved_cap0_vs_cap2": _distribution(deltas["cap0_minus_cap2"]),
            "incremental_rows_saved_by_second_batch": _distribution(deltas["cap1_minus_cap2"]),
            "estimator_passes_by_limit": {str(limit): EXPECTED_ESTIMATOR_PASSES[limit] for limit in BATCH_LIMITS},
            "extra_triple_visits_vs_cap0": {
                "cap1": FIXTURE_TRIPLE_COUNT,
                "cap2": 2 * FIXTURE_TRIPLE_COUNT,
            },
        }

    trace_record = {
        "schema": "cor-feedback-batch-budget-traces.v1",
        "dataset_scope": DATASET_SCOPE,
        "external_requests": {"graph": 0, "openai": 0, "sparql": 0},
        "representative_policy": "seed 00 from each overlap mode; caps 0, 1, and 2; full path and terminal traces",
        "scenarios": representative_traces,
    }
    summary = {
        "schema": "cor-feedback-batch-budget.v1",
        "dataset_scope": DATASET_SCOPE,
        "external_requests": {"graph": 0, "openai": 0, "sparql": 0},
        "fixture": {
            "path_candidates": PATH_CANDIDATES,
            "constraint_count": len(SOURCE_RELATION_ORDER),
            "candidate_triple_count": FIXTURE_TRIPLE_COUNT,
            "complete_call_cap": COMPLETE_CALL_CAP,
            "replications_per_mode": REPLICATIONS_PER_MODE,
            "total_fixtures": REPLICATIONS_PER_MODE * len(MODES),
            "feedback_batch_limits": list(BATCH_LIMITS),
            "strategy_names": list(STRATEGIES),
            "generation": "same SHA-256 fixed-margin overlap fixtures as the prior 60-case sweep",
        },
        "comparison": {
            "all_limits_preserve_answers_multiplicity_and_lineage": True,
            "all_runs_complete_under_shared_call_cap": True,
            "all_traces_validate": True,
            "rows_saved_cap0_vs_cap1_overall": _distribution(all_deltas["cap0_minus_cap1"]),
            "rows_saved_cap0_vs_cap2_overall": _distribution(all_deltas["cap0_minus_cap2"]),
            "incremental_rows_saved_by_second_batch_overall": _distribution(all_deltas["cap1_minus_cap2"]),
            "by_overlap_mode": mode_summary,
        },
        "limitations": [
            "All 60 cases are synthetic fixed-margin overlap fixtures, not a Freebase/CWQ distribution or accuracy evaluation.",
            "Estimator passes and triple visits count local fixture scans; they do not measure remote endpoint work, latency, freshness, or billing.",
            "A cached order reuses a ranking computed at an earlier observed binding set and makes no claim that its estimates remain current.",
            "No CWQ, Fresh50, gold labels, holdouts, OpenAI, or live SPARQL were used.",
        ],
        "cases": cases,
    }
    summary["representative_trace_record_sha256"] = hashlib.sha256(_artifact_json(trace_record)).hexdigest()
    validate_feedback_batch_budget_sweep(summary, trace_record)
    return summary, trace_record


def validate_feedback_batch_budget_sweep(summary: dict[str, Any], trace_record: dict[str, Any]) -> None:
    if (
        summary.get("schema") != "cor-feedback-batch-budget.v1"
        or summary.get("dataset_scope") != DATASET_SCOPE
        or summary.get("external_requests") != {"graph": 0, "openai": 0, "sparql": 0}
        or trace_record.get("schema") != "cor-feedback-batch-budget-traces.v1"
        or trace_record.get("dataset_scope") != DATASET_SCOPE
        or trace_record.get("external_requests") != {"graph": 0, "openai": 0, "sparql": 0}
    ):
        raise AssertionError("feedback batch evidence must remain synthetic and offline")
    fixture = summary.get("fixture", {})
    if (
        fixture.get("feedback_batch_limits") != list(BATCH_LIMITS)
        or fixture.get("total_fixtures") != REPLICATIONS_PER_MODE * len(MODES)
        or fixture.get("complete_call_cap") != COMPLETE_CALL_CAP
    ):
        raise AssertionError("feedback batch fixture contract is incomplete")
    cases = summary.get("cases")
    expected_ids = {f"batch_{mode}_{seed:02d}" for mode in MODES for seed in range(REPLICATIONS_PER_MODE)}
    if not isinstance(cases, list) or {case.get("case_id") for case in cases} != expected_ids:
        raise AssertionError("feedback batch fixture set is incomplete or duplicated")

    by_mode = {mode: {key: [] for key in ("cap0_minus_cap1", "cap0_minus_cap2", "cap1_minus_cap2")} for mode in MODES}
    for case in cases:
        runs = case.get("strategy_runs", {})
        if set(runs) != set(STRATEGIES):
            raise AssertionError(f"{case.get('case_id')} lacks one of the three batch budgets")
        for limit, strategy in zip(BATCH_LIMITS, STRATEGIES, strict=True):
            run = runs[strategy]
            if (
                run.get("transport_dispatches") != COMPLETE_CALL_CAP
                or run.get("estimator_graph_passes") != EXPECTED_ESTIMATOR_PASSES[limit]
                or run.get("adaptive_feedback_batch_limit") != limit
                or run.get("adaptive_feedback_batches_used") != limit
                or run.get("trace_validation_errors") != [[], []]
                or run.get("answer_count", 0) < 1
            ):
                raise AssertionError(f"{case.get('case_id')}/{strategy} did not satisfy its run contract")
            for digest_field in (
                "answer_ids_sha256",
                "answer_multiplicity_sha256",
                "lineage_shape_sha256",
                "trace_events_sha256",
            ):
                if not isinstance(run.get(digest_field), str) or len(run[digest_field]) != 64:
                    raise AssertionError(f"{case.get('case_id')}/{strategy} lacks {digest_field}")
        for field in ("answer_count", "answer_ids_sha256", "answer_multiplicity_sha256", "lineage_shape_sha256"):
            if len({runs[strategy][field] for strategy in STRATEGIES}) != 1:
                raise AssertionError(f"{case.get('case_id')} batch limits differ in {field}")
        rows = [runs[strategy]["terminal_returned_rows"] for strategy in STRATEGIES]
        expected_deltas = {"cap0_vs_cap1": rows[0] - rows[1], "cap0_vs_cap2": rows[0] - rows[2], "cap1_vs_cap2": rows[1] - rows[2]}
        if case.get("rows_saved_by_feedback") != expected_deltas:
            raise AssertionError(f"{case.get('case_id')} row delta does not match its runs")
        for key, delta_key in (("cap0_minus_cap1", "cap0_vs_cap1"), ("cap0_minus_cap2", "cap0_vs_cap2"), ("cap1_minus_cap2", "cap1_vs_cap2")):
            by_mode[case["overlap_mode"]][key].append(expected_deltas[delta_key])

    comparison = summary.get("comparison", {})
    overall_map = {
        "rows_saved_cap0_vs_cap1_overall": "cap0_minus_cap1",
        "rows_saved_cap0_vs_cap2_overall": "cap0_minus_cap2",
        "incremental_rows_saved_by_second_batch_overall": "cap1_minus_cap2",
    }
    for field, delta_key in overall_map.items():
        values = [value for mode in MODES for value in by_mode[mode][delta_key]]
        if comparison.get(field) != _distribution(values):
            raise AssertionError(f"{field} does not match the fixture outcomes")
    reported_modes = comparison.get("by_overlap_mode", {})
    for mode in MODES:
        values = by_mode[mode]
        observed = reported_modes.get(mode, {})
        if (
            observed.get("fixtures") != REPLICATIONS_PER_MODE
            or observed.get("rows_saved_cap0_vs_cap1") != _distribution(values["cap0_minus_cap1"])
            or observed.get("rows_saved_cap0_vs_cap2") != _distribution(values["cap0_minus_cap2"])
            or observed.get("incremental_rows_saved_by_second_batch") != _distribution(values["cap1_minus_cap2"])
        ):
            raise AssertionError(f"{mode} feedback batch distribution is inconsistent")

    expected_trace_keys = {f"batch_{mode}_00_{strategy}" for mode in MODES for strategy in STRATEGIES}
    if set(trace_record.get("scenarios", {})) != expected_trace_keys:
        raise AssertionError("representative capped feedback traces are incomplete")
    cases_by_id = {case["case_id"]: case for case in cases}
    for trace_key, executions in trace_record["scenarios"].items():
        strategy = next(item for item in STRATEGIES if trace_key.endswith(f"_{item}"))
        case_id = trace_key[: -(len(strategy) + 1)]
        run = cases_by_id[case_id]["strategy_runs"][strategy]
        if (
            len(executions) != 2
            or sum(map(len, executions)) != run["trace_event_count"]
            or _digest(executions) != run["trace_events_sha256"]
        ):
            raise AssertionError(f"{trace_key} trace pair does not match its per-run digest")
        plan_event = next(event for event in executions[1] if event.get("event_type") == "plan_decision")
        if (
            plan_event.get("adaptive_feedback_batch_limit") != int(strategy[-1])
            or plan_event.get("adaptive_feedback_batches_used") != int(strategy[-1])
        ):
            raise AssertionError(f"{trace_key} does not expose its batch limit and actual batches")
    if summary.get("representative_trace_record_sha256") != hashlib.sha256(_artifact_json(trace_record)).hexdigest():
        raise AssertionError("representative trace archive digest differs from summary")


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
    summary, traces = run_feedback_batch_budget_sweep()
    for path, value in ((args.output, summary), (args.trace_output, traces)):
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("xb") as stream:
                stream.write(_artifact_json(value))
        except FileExistsError as exc:
            raise SystemExit(f"refusing to overwrite existing output: {path}") from exc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
