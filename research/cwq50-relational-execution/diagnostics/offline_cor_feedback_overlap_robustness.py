"""Measure exact CoR feedback sensitivity over seeded four-filter overlaps."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import statistics
from typing import Any

from diagnostics.offline_cor_four_constraint_feedback import (
    COMPLETE_CALL_CAP,
    PATH_CANDIDATES,
    SOURCE_RELATION_ORDER,
    _artifact_json,
    _digest,
    _run_one,
)


DATASET_SCOPE = "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts"
MODES = ("independent", "nested", "mixed")
STRATEGIES = ("static", "path_conditioned", "iterative_feedback")
REPLICATIONS_PER_MODE = 20
RELATION_MATCH_COUNTS = {
    "rel.profession": 100,
    "rel.nationality": 60,
    "rel.region": 70,
    "rel.department": 50,
}
FIXTURE_TRIPLE_COUNT = PATH_CANDIDATES * 5
PATH_CONDITIONED_ORDER = tuple(sorted(
    SOURCE_RELATION_ORDER,
    key=lambda relation_id: RELATION_MATCH_COUNTS[relation_id],
))
MIXED_ORIENTATIONS = (
    (1, 1, -1, -1),
    (1, -1, 1, -1),
    (-1, 1, 1, -1),
    (-1, 1, -1, 1),
)


def _rank_key(*parts: object) -> bytes:
    payload = "|".join(str(part) for part in parts).encode("utf-8")
    return hashlib.sha256(payload).digest()


def member_sets_for(mode: str, seed: int) -> dict[str, set[int]]:
    """Build reproducible fixed-margin subsets with a shared known answer."""
    if mode not in MODES or not isinstance(seed, int) or isinstance(seed, bool) or seed < 0:
        raise ValueError("mode or seed is invalid")
    pool = range(1, PATH_CANDIDATES)
    shared_order = sorted(pool, key=lambda value: _rank_key("cor-overlap.v1", mode, seed, "shared", value))
    orientation = MIXED_ORIENTATIONS[seed % len(MIXED_ORIENTATIONS)]
    result: dict[str, set[int]] = {}
    for index, relation_id in enumerate(SOURCE_RELATION_ORDER):
        required = RELATION_MATCH_COUNTS[relation_id] - 1
        if mode == "independent":
            order = sorted(
                pool,
                key=lambda value: _rank_key("cor-overlap.v1", mode, seed, relation_id, value),
            )
            selected = order[:required]
        elif mode == "nested":
            selected = shared_order[:required]
        else:
            ordered = shared_order if orientation[index] > 0 else list(reversed(shared_order))
            selected = ordered[:required]
        result[relation_id] = {0, *selected}
    return result


def _percentile(values: list[int], fraction: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return round(ordered[lower] * (1 - weight) + ordered[upper] * weight, 3)


def _summary_delta(values: list[int]) -> dict[str, int | float]:
    return {
        "wins": sum(value > 0 for value in values),
        "ties": sum(value == 0 for value in values),
        "regressions": sum(value < 0 for value in values),
        "mean_rows_saved": round(statistics.mean(values), 3),
        "median_rows_saved": statistics.median(values),
        "p10_rows_saved": _percentile(values, 0.10),
        "p90_rows_saved": _percentile(values, 0.90),
        "min_rows_saved": min(values),
        "max_rows_saved": max(values),
    }


def run_overlap_robustness_sweep() -> tuple[dict[str, Any], dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    representative_traces: dict[str, list[list[dict[str, Any]]]] = {}
    by_mode: dict[str, list[int]] = {mode: [] for mode in MODES}
    for mode in MODES:
        for seed in range(REPLICATIONS_PER_MODE):
            profile = f"overlap_{mode}_{seed:02d}"
            member_sets = member_sets_for(mode, seed)
            runs: dict[str, dict[str, Any]] = {}
            for strategy in STRATEGIES:
                run, traces = _run_one(
                    profile,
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
                ):
                    raise AssertionError(f"{profile}/{strategy} did not complete offline")
                runs[strategy] = {
                    "terminal_returned_rows": run["terminal_returned_rows"],
                    "executed_relation_order": run["executed_relation_order"],
                    "transport_dispatches": run["transport_dispatches"],
                    "answer_count": run["answer_count"],
                    "answer_ids_sha256": run["answer_ids_sha256"],
                    "answer_multiplicity_sha256": run["answer_multiplicity_sha256"],
                    "lineage_shape_sha256": run["lineage_shape_sha256"],
                    "trace_event_count": run["trace_event_count"],
                    "trace_events_sha256": run["trace_events_sha256"],
                    "estimator_graph_passes": run["estimator_graph_passes"],
                    "estimator_triple_visits": run["estimator_triple_visits"],
                    "estimator_atom_predicate_checks": run["estimator_atom_predicate_checks"],
                    "trace_validation_errors": run["trace_validation_errors"],
                }
                if seed == 0:
                    representative_traces[f"{profile}_{strategy}"] = traces

            parity_fields = (
                "answer_count",
                "answer_ids_sha256",
                "answer_multiplicity_sha256",
                "lineage_shape_sha256",
            )
            for field in parity_fields:
                if len({runs[strategy][field] for strategy in STRATEGIES}) != 1:
                    raise AssertionError(f"{profile} strategies disagree on {field}")
            if runs["iterative_feedback"]["answer_count"] < 1:
                raise AssertionError(f"{profile} lost its shared synthetic answer")
            path_rows = runs["path_conditioned"]["terminal_returned_rows"]
            adaptive_rows = runs["iterative_feedback"]["terminal_returned_rows"]
            saved = path_rows - adaptive_rows
            by_mode[mode].append(saved)
            cases.append({
                "case_id": profile,
                "overlap_mode": mode,
                "seed": seed,
                "fixed_relation_match_counts": dict(RELATION_MATCH_COUNTS),
                "strategy_runs": runs,
                "path_conditioned_minus_iterative_rows": saved,
            })

    mode_summaries = {
        mode: {
            "replications": REPLICATIONS_PER_MODE,
            "path_conditioned_minus_iterative_rows": _summary_delta(by_mode[mode]),
            "path_conditioned_graph_passes": 2,
            "iterative_graph_passes": 4,
            "additional_estimator_triple_visits_per_run": 2 * FIXTURE_TRIPLE_COUNT,
            "additional_estimator_atom_checks_per_run": 5 * FIXTURE_TRIPLE_COUNT,
        }
        for mode in MODES
    }
    all_deltas = [delta for values in by_mode.values() for delta in values]
    trace_record = {
        "schema": "cor-correlated-overlap-sweep-traces.v1",
        "dataset_scope": DATASET_SCOPE,
        "external_requests": {"graph": 0, "openai": 0, "sparql": 0},
        "representative_case_policy": "seed 00 from each overlap mode; all three strategies; each full path/terminal pair validated during generation",
        "scenarios": representative_traces,
    }
    summary = {
        "schema": "cor-correlated-overlap-sweep.v1",
        "dataset_scope": DATASET_SCOPE,
        "external_requests": {"graph": 0, "openai": 0, "sparql": 0},
        "fixture": {
            "path_candidates": PATH_CANDIDATES,
            "constraint_count": len(SOURCE_RELATION_ORDER),
            "candidate_triple_count": FIXTURE_TRIPLE_COUNT,
            "complete_call_cap": COMPLETE_CALL_CAP,
            "values_row_limit": 256,
            "max_values_chunks": 2,
            "replications_per_mode": REPLICATIONS_PER_MODE,
            "total_overlap_fixtures": len(cases),
            "fixed_relation_match_counts": dict(RELATION_MATCH_COUNTS),
            "path_conditioned_order": list(PATH_CONDITIONED_ORDER),
            "shared_answer_policy": "candidate index 0 satisfies all four constraints in every fixture",
            "generation": "SHA-256-ranked fixed-margin candidate subsets; no language-model or gold-derived values",
        },
        "overlap_modes": {
            "independent": "Each relation uses an independent deterministic SHA-256 rank order.",
            "nested": "All relation sets use prefixes of one deterministic rank order, creating nested positive overlap.",
            "mixed": "A balanced four-pattern schedule takes low or high rank tails per relation to create mixed overlap.",
        },
        "comparison": {
            "static_path_iterative_answer_and_lineage_parity": True,
            "all_runs_complete_under_shared_call_cap": True,
            "all_traces_validate": True,
            "all_candidate_seeds_are_deterministic": True,
            "path_conditioned_minus_iterative_rows_over_all_fixtures": _summary_delta(all_deltas),
            "by_overlap_mode": mode_summaries,
        },
        "limitations": [
            "These 60 fixtures are controlled synthetic overlap distributions, not a probability model of Freebase or CWQ.",
            "Returned rows and local estimator passes do not measure endpoint scans, freshness, latency, transfer, or billing.",
            "No CWQ, Fresh50, gold answers, holdouts, OpenAI, or live SPARQL were used.",
        ],
        "cases": cases,
    }
    summary["representative_trace_record_sha256"] = hashlib.sha256(_artifact_json(trace_record)).hexdigest()
    validate_overlap_robustness_sweep(summary, trace_record)
    return summary, trace_record


def validate_overlap_robustness_sweep(
    summary: dict[str, Any],
    trace_record: dict[str, Any],
) -> None:
    if (
        summary.get("schema") != "cor-correlated-overlap-sweep.v1"
        or summary.get("dataset_scope") != DATASET_SCOPE
        or summary.get("external_requests") != {"graph": 0, "openai": 0, "sparql": 0}
        or trace_record.get("schema") != "cor-correlated-overlap-sweep-traces.v1"
        or trace_record.get("dataset_scope") != DATASET_SCOPE
        or trace_record.get("external_requests") != {"graph": 0, "openai": 0, "sparql": 0}
    ):
        raise AssertionError("overlap sweep evidence must remain synthetic and offline")
    if (
        summary.get("fixture", {}).get("path_candidates") != PATH_CANDIDATES
        or summary.get("fixture", {}).get("constraint_count") != 4
        or summary.get("fixture", {}).get("candidate_triple_count") != FIXTURE_TRIPLE_COUNT
        or summary.get("fixture", {}).get("complete_call_cap") != COMPLETE_CALL_CAP
        or summary.get("fixture", {}).get("total_overlap_fixtures") != REPLICATIONS_PER_MODE * len(MODES)
        or summary.get("fixture", {}).get("replications_per_mode") != REPLICATIONS_PER_MODE
        or summary.get("fixture", {}).get("fixed_relation_match_counts") != RELATION_MATCH_COUNTS
        or summary.get("comparison", {}).get("all_runs_complete_under_shared_call_cap") is not True
        or summary.get("comparison", {}).get("static_path_iterative_answer_and_lineage_parity") is not True
        or summary.get("comparison", {}).get("all_traces_validate") is not True
    ):
        raise AssertionError("overlap sweep fixture or comparison contract is incomplete")

    cases = summary.get("cases")
    expected_ids = {
        f"overlap_{mode}_{seed:02d}"
        for mode in MODES
        for seed in range(REPLICATIONS_PER_MODE)
    }
    if not isinstance(cases, list) or {case.get("case_id") for case in cases} != expected_ids:
        raise AssertionError("overlap sweep case set is incomplete or duplicated")

    deltas_by_mode: dict[str, list[int]] = {mode: [] for mode in MODES}
    cases_by_id: dict[str, dict[str, Any]] = {}
    for case in cases:
        case_id = case["case_id"]
        if case_id in cases_by_id or case.get("overlap_mode") not in MODES:
            raise AssertionError("overlap sweep contains a duplicate or unsupported case")
        cases_by_id[case_id] = case
        runs = case.get("strategy_runs", {})
        if set(runs) != set(STRATEGIES):
            raise AssertionError(f"{case_id} lacks a strategy result")
        for strategy, run in runs.items():
            expected_passes = {
                "static": 0,
                "path_conditioned": 2,
                "iterative_feedback": 4,
            }[strategy]
            if (
                run.get("transport_dispatches") != COMPLETE_CALL_CAP
                or run.get("estimator_graph_passes") != expected_passes
                or run.get("trace_validation_errors") != [[], []]
                or run.get("answer_count", 0) < 1
                or not all(
                    isinstance(run.get(field), str) and len(run[field]) == 64
                    for field in (
                        "answer_ids_sha256",
                        "answer_multiplicity_sha256",
                        "lineage_shape_sha256",
                        "trace_events_sha256",
                    )
                )
            ):
                raise AssertionError(f"{case_id}/{strategy} is incomplete")
        for field in (
            "answer_count",
            "answer_ids_sha256",
            "answer_multiplicity_sha256",
            "lineage_shape_sha256",
        ):
            if len({runs[strategy][field] for strategy in STRATEGIES}) != 1:
                raise AssertionError(f"{case_id} strategies differ in {field}")
        delta = runs["path_conditioned"]["terminal_returned_rows"] - runs["iterative_feedback"]["terminal_returned_rows"]
        if case.get("path_conditioned_minus_iterative_rows") != delta:
            raise AssertionError(f"{case_id} row delta does not match its runs")
        deltas_by_mode[case["overlap_mode"]].append(delta)

    comparison = summary["comparison"]
    if comparison.get("path_conditioned_minus_iterative_rows_over_all_fixtures") != _summary_delta(
        [delta for values in deltas_by_mode.values() for delta in values]
    ):
        raise AssertionError("overall overlap distribution summary is inconsistent")
    for mode in MODES:
        observed = comparison.get("by_overlap_mode", {}).get(mode, {})
        if (
            observed.get("replications") != REPLICATIONS_PER_MODE
            or observed.get("path_conditioned_minus_iterative_rows") != _summary_delta(deltas_by_mode[mode])
            or observed.get("path_conditioned_graph_passes") != 2
            or observed.get("iterative_graph_passes") != 4
            or observed.get("additional_estimator_triple_visits_per_run") != 2 * FIXTURE_TRIPLE_COUNT
            or observed.get("additional_estimator_atom_checks_per_run") != 5 * FIXTURE_TRIPLE_COUNT
        ):
            raise AssertionError(f"{mode} distribution or estimator-work summary is inconsistent")

    representative_keys = {
        f"overlap_{mode}_00_{strategy}"
        for mode in MODES
        for strategy in STRATEGIES
    }
    if set(trace_record.get("scenarios", {})) != representative_keys:
        raise AssertionError("representative complete trace pairs are missing")
    for key, executions in trace_record["scenarios"].items():
        strategy = next((item for item in STRATEGIES if key.endswith(f"_{item}")), None)
        if strategy is None:
            raise AssertionError(f"{key} has an invalid representative trace name")
        case_id = key[: -(len(strategy) + 1)]
        run = cases_by_id[case_id]["strategy_runs"][strategy]
        if (
            len(executions) != 2
            or sum(len(events) for events in executions) != run["trace_event_count"]
            or _digest(executions) != run["trace_events_sha256"]
            or any(not any(event.get("event_type") == "case_end" for event in events) for events in executions)
            or not any(event.get("event_type") == "terminal_selection" for event in executions[1])
        ):
            raise AssertionError(f"{key} representative full trace does not match its summary")
    expected_trace_digest = hashlib.sha256(_artifact_json(trace_record)).hexdigest()
    if summary.get("representative_trace_record_sha256") != expected_trace_digest:
        raise AssertionError("representative trace record digest does not match summary")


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
    summary, traces = run_overlap_robustness_sweep()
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
