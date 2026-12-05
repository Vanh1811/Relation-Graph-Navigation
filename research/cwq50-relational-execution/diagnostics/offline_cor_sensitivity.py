"""Sweep synthetic CoR candidate and decoy counts around the VALUES chunk bound."""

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
DECOY_COUNTS = (0, 128, 512)
REQUEST_CAP = 5
DATASET_SCOPE = "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts"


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


def _strategy_summary(scenario: dict[str, Any], lineage: list[tuple[str, int, int, int]]) -> dict[str, Any]:
    attempts = scenario["request_attempts"]
    return {
        "transport_dispatches": scenario["transport_dispatches"],
        "reserved_sparql_attempts": scenario["reserved_sparql_attempts"],
        "denied_before_dispatch": scenario["denied_before_dispatch"],
        "terminal_returned_rows": scenario["terminal_returned_rows"],
        "answer_count": len(scenario["answer_ids"]),
        "answer_row_count": scenario["answer_row_count"],
        "answer_ids_sha256": _sha256("\n".join(scenario["answer_ids"]).encode("utf-8")),
        "lineage_row_count": len(scenario["answer_lineage"]),
        "lineage_shape_sha256": _sha256(
            json.dumps(lineage, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ),
        "path_candidate_count": scenario["path_candidate_count"],
        "reasoner_candidate_count": scenario["reasoner_candidate_count"],
        "constraint_state": scenario["constraint_state"],
        "terminal_action": scenario["terminal_action"],
        "direct_fallback_calls": scenario["direct_fallback_calls"],
        "trace_event_counts": [len(events) for events in scenario["execution_traces"]],
        "trace_validation_error_count": sum(
            len(errors) for errors in scenario["trace_validation_errors"]
        ),
        "all_requests_completed": bool(attempts)
        and all(
            attempt["outcome"] == "completed" and attempt["reservation_made"]
            for attempt in attempts
        ),
        "all_answer_rows_retain_path_lineage": len(scenario["answer_lineage"])
        == scenario["answer_row_count"]
        and all(row["source_path_row_ids"] for row in scenario["answer_lineage"]),
    }


def _run_one(candidate_count: int, decoys: int, binding_pushdown: bool) -> dict[str, Any]:
    strategy = "chunked" if binding_pushdown else "unbound"
    run_id = f"synthetic-cor-sensitivity-c{candidate_count}-d{decoys}-{strategy}"
    stress = build_cor_chunk_stress_run(
        binding_pushdown=binding_pushdown,
        attempt_limit=REQUEST_CAP,
        run_id=run_id,
        candidate_count=candidate_count,
        decoy_count_per_predicate=decoys,
    )
    scenario = _scenario(run_id, stress)
    lineage = _lineage_shape(scenario)
    summary = _strategy_summary(scenario, lineage)
    if summary["path_candidate_count"] != candidate_count:
        raise AssertionError(f"CoR path exposed the wrong candidate count for {run_id}")
    if summary["reasoner_candidate_count"] != candidate_count:
        raise AssertionError(f"CoR reasoner did not receive every path candidate for {run_id}")
    if summary["constraint_state"] != "complete" or scenario["terminal_action"] != "Stop":
        raise AssertionError(f"complete sensitivity run failed for {run_id}")
    if summary["direct_fallback_calls"]:
        raise AssertionError(f"complete relational run unexpectedly used direct fallback for {run_id}")
    if summary["trace_validation_error_count"]:
        raise AssertionError(f"execution trace validation failed for {run_id}")
    if summary["denied_before_dispatch"] or not summary["all_requests_completed"]:
        raise AssertionError(f"request cap interrupted sensitivity run {run_id}")
    if not summary["all_answer_rows_retain_path_lineage"]:
        raise AssertionError(f"answer rows lost path provenance for {run_id}")
    return {"scenario": scenario, "lineage": lineage, "summary": summary}


def run_cor_chunk_sensitivity() -> dict[str, Any]:
    """Run the full parameter grid through the real CoR loop and local JSON adapter."""
    grid: list[dict[str, Any]] = []
    for candidate_count in CANDIDATE_COUNTS:
        for decoys in DECOY_COUNTS:
            unbound = _run_one(candidate_count, decoys, binding_pushdown=False)
            chunked = _run_one(candidate_count, decoys, binding_pushdown=True)
            unbound_run = unbound["scenario"]
            chunked_run = chunked["scenario"]
            if unbound_run["answer_ids"] != chunked_run["answer_ids"]:
                raise AssertionError(
                    f"answer IDs differ at candidates={candidate_count}, decoys={decoys}"
                )
            if unbound_run["answer_multiplicity_by_id"] != chunked_run["answer_multiplicity_by_id"]:
                raise AssertionError(
                    f"answer multiplicity differs at candidates={candidate_count}, decoys={decoys}"
                )
            if unbound["lineage"] != chunked["lineage"]:
                raise AssertionError(
                    f"answer lineage shape differs at candidates={candidate_count}, decoys={decoys}"
                )
            base_rows = unbound["summary"]["terminal_returned_rows"]
            chunk_rows = chunked["summary"]["terminal_returned_rows"]
            base_calls = unbound["summary"]["transport_dispatches"]
            chunk_calls = chunked["summary"]["transport_dispatches"]
            grid.append({
                "candidate_count": candidate_count,
                "decoy_rows_per_predicate": decoys,
                "unbound": unbound["summary"],
                "chunked_values": chunked["summary"],
                "comparison": {
                    "same_answer_ids": True,
                    "same_answer_row_multiplicity": True,
                    "same_lineage_shape": True,
                    "row_reduction": base_rows - chunk_rows,
                    "row_reduction_fraction": round((base_rows - chunk_rows) / base_rows, 6),
                    "additional_dispatches": chunk_calls - base_calls,
                    "dispatch_increase_fraction": round((chunk_calls - base_calls) / base_calls, 6),
                    "dispatches_per_row_removed": (
                        round((chunk_calls - base_calls) / (base_rows - chunk_rows), 6)
                        if base_rows > chunk_rows
                        else None
                    ),
                },
            })

    return {
        "schema": "cor-relational-chunk-sensitivity.v1",
        "dataset_scope": DATASET_SCOPE,
        "external_requests": {"graph": 0, "openai": 0, "sparql": 0},
        "fixture": {
            "candidate_counts": list(CANDIDATE_COUNTS),
            "decoy_rows_per_predicate": list(DECOY_COUNTS),
            "values_row_limit": VALUES_ROW_LIMIT,
            "values_chunk_limit": VALUES_CHUNK_LIMIT,
            "shared_request_cap": REQUEST_CAP,
            "terminal_constraints": ["rel.nationality", "rel.profession"],
        },
        "measurement": (
            "Counts are rows returned by the in-process synthetic JSON transport and physical local calls. "
            "They do not measure endpoint scans, remote transfer, latency, billing, or answer accuracy."
        ),
        "grid": grid,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    payload = json.dumps(run_cor_chunk_sensitivity(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    try:
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(payload)
    except FileExistsError as exc:
        raise SystemExit(f"refusing to overwrite existing output: {args.output}") from exc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
