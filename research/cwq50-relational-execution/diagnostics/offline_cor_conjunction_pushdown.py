"""Compare terminal SPARQL atom queries with bounded conjunction pushdown."""

from __future__ import annotations

from collections import defaultdict
import hashlib
from statistics import median
from time import perf_counter_ns
from typing import Sequence
import argparse
import json

from diagnostics.offline_cor_integration import OfflineConstrainedCoRAgent
from diagnostics.offline_cor_robustness_sweep import (
    ROOT,
    _MockProductionSparqlAdapter,
    _MeasuredMockTransport,
    _build_fixture,
)
from relational.plan import relation_atom_key


OVERLAP_SIZES = (3, 4, 5, 6, 7, 9)
REPLICATES_PER_SIZE = 2
BUDGETS = (5, 2)
DATASET_SCOPE = "seeded_synthetic_overlap_fixtures_only"
REPRESENTATIVE_FIXTURE = (3, 20261506)


def _serialized_json(value: object) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    ).encode("utf-8")


def _run_case(
    *,
    overlap_size: int,
    seed: int,
    conjunction: bool,
    budget: int,
    include_trace: bool = False,
) -> dict[str, object]:
    started_ns = perf_counter_ns()
    triples, constraints, names = _build_fixture(overlap_size, seed)
    transport = _MeasuredMockTransport(triples, max_requests=budget)
    adapter = _MockProductionSparqlAdapter(
        triples,
        transport,
        statistics_policy=None,
    )
    agent = OfflineConstrainedCoRAgent(
        adapter=adapter,
        entity_names=names,
        run_id=f"cor-conjunction-{overlap_size}-{seed}-{conjunction}-{budget}",
        binding_pushdown=True,
        conjunction_pushdown=conjunction,
    )
    answer = agent.answer(
        "Which synthetic people satisfy all four typed constraints?",
        [ROOT],
        relational_constraints=constraints,
    )
    execution = agent.last_execution
    if execution is None:
        raise AssertionError("CoRAgent did not execute the conjunction-pushdown fixture")

    trace_errors = [run.trace.validate() for run in agent.executions]
    if any(trace_errors):
        raise AssertionError(f"conjunction execution trace validation failed: {trace_errors!r}")
    trace_attempts = [
        event
        for run in agent.executions
        for event in run.trace.events
        if event["event_type"] == "request_attempt"
    ]
    if len(trace_attempts) != len(transport.attempts):
        raise AssertionError("trace request-attempt count differs from the local transport")
    if sum(
        event["sparql_attempts"]
        for run in agent.executions
        for event in run.trace.events
        if event["event_type"] == "operational_accounting"
    ) != len(transport.queries):
        raise AssertionError("trace dispatched-query accounting differs from the local transport")
    if len(transport.queries) > budget:
        raise AssertionError("mock SPARQL request budget was exceeded")
    if _OfflineLLM_calls(agent):
        raise AssertionError("offline conjunction sweep unexpectedly called the model")

    query_relations: dict[str, list[str]] = {}
    for call in adapter.calls:
        raw_relations = call.get("relation_ids")
        if raw_relations is not None:
            query_relations[call["query_id"]] = [
                item["relation_id"] for item in json.loads(raw_relations)
            ]
        else:
            query_relations[call["query_id"]] = [call["relation_id"]]
    terminal_atom_keys = {relation_atom_key(atom) for atom in constraints}
    query_events = [
        event
        for event in execution.trace.events
        if event["event_type"] == "query_completed"
    ]
    lineage = []
    for row in execution.constrained_result.rows:
        source_relations = sorted({
            relation_id
            for query_id in row.source_query_ids
            for relation_id in query_relations.get(query_id, ())
        })
        logical_atom_sources = []
        for event in query_events:
            if event["query_id"] not in row.source_query_ids:
                continue
            for provenance in event.get("atom_provenance_by_row", ()):
                if provenance["returned_query_row_id"] not in row.source_row_ids:
                    continue
                logical_atom_sources.extend(
                    {
                        field: source[field]
                        for field in (
                            "atom_key",
                            "relation_id",
                            "direction",
                            "logical_source_id",
                            "source_id_kind",
                            "physical_triple_observed",
                            "physical_subject",
                            "physical_object",
                        )
                    }
                    for source in provenance["atom_sources"]
                    if source["atom_key"] in terminal_atom_keys
                )
        logical_atom_sources.sort(
            key=lambda source: (source["atom_key"], source["logical_source_id"])
        )
        if len(logical_atom_sources) != len(constraints):
            raise AssertionError("a complete result lacks one reconstructed source identity per terminal atom")
        lineage.append({
            "answer": row.bindings["answer"].to_dict(),
            "organization": row.bindings["organization"].to_dict(),
            "source_relations": source_relations,
            "source_query_count": len(row.source_query_ids),
            "observed_query_row_ids": list(row.source_row_ids),
            "observed_query_row_count": len(row.source_row_ids),
            "logical_atom_source_count": len(logical_atom_sources),
            "logical_atom_sources": logical_atom_sources,
        })
    lineage.sort(key=lambda row: (row["answer"]["value"], row["organization"]["value"]))

    expected_relations = sorted({"rel.employer", *(atom.relation_id for atom in constraints)})
    complete = execution.constrained_result.state.value == "complete"
    expected_complete = conjunction or budget >= 5
    if complete != expected_complete:
        raise AssertionError(
            f"unexpected completeness for conjunction={conjunction}, budget={budget}: "
            f"{execution.constrained_result.state.value}"
        )
    if not complete and execution.constrained_result.emitted_ids:
        raise AssertionError("incomplete conjunction execution emitted partial answers")
    if complete:
        if answer.get("action") != "Stop":
            raise AssertionError("complete conjunction execution did not reach CoR Stop")
        if any(row["source_relations"] != expected_relations for row in lineage):
            raise AssertionError("a complete answer lost a path or terminal atom source")
        expected_observed_rows = 2 if conjunction else 5
        if any(row["observed_query_row_count"] != expected_observed_rows for row in lineage):
            raise AssertionError("observed query-row lineage does not match the execution strategy")
        if any(row["logical_atom_source_count"] != 4 for row in lineage):
            raise AssertionError("each complete answer must retain four reconstructed terminal atom identities")
        terminal_query_count = sum(
            event["event_type"] == "query_completed"
            for event in execution.trace.events
        )
        if terminal_query_count != (1 if conjunction else 4):
            raise AssertionError("terminal query trace does not match the execution strategy")
    else:
        if answer.get("action") != "INCOMPLETE_EXECUTION":
            raise AssertionError("budget-stopped baseline did not expose incomplete execution")

    if conjunction and budget == 2:
        conjunction_query = next(
            (call for call in adapter.calls if call.get("direction") == "conjunction"),
            None,
        )
        if conjunction_query is None or conjunction_query.get("transport_executed") != "true":
            raise AssertionError("two-request cap did not dispatch the fused terminal query")

    result = {
        "overlap_size": overlap_size,
        "seed": seed,
        "strategy": "conjunction" if conjunction else "per_atom",
        "request_budget": budget,
        "state": execution.constrained_result.state.value,
        "answer_ids": list(execution.constrained_result.emitted_ids),
        "answer_organization_bindings": [
            [row.bindings["answer"].value, row.bindings["organization"].value]
            for row in execution.constrained_result.rows
        ],
        "lineage": lineage,
        "adapter_query_calls": len(adapter.calls),
        "dispatched_transport_calls": len(transport.queries),
        "transport_attempts": len(transport.attempts),
        "terminal_data_query_calls": transport.query_counts_by_kind["data"] - 1,
        "returned_data_rows": sum(transport.data_returned_rows),
        "returned_rows_by_query": list(transport.data_returned_rows),
        "query_bytes": transport.query_bytes,
        "triple_visits": transport.transport.triple_visits,
        "predicate_checks": transport.transport.predicate_checks,
        "trace_request_attempt_count": len(trace_attempts),
        "trace_errors": sum(len(errors) for errors in trace_errors),
        "external_requests": {"model": 0, "graph": 0, "sparql": 0},
        "elapsed_ms": (perf_counter_ns() - started_ns) / 1_000_000,
    }
    if include_trace:
        result["trace_events"] = [
            [dict(event) for event in run.trace.events]
            for run in agent.executions
        ]
    return result


def _OfflineLLM_calls(agent: OfflineConstrainedCoRAgent) -> int:
    # The fixture's model stub is reset for each agent construction.
    from diagnostics.offline_cor_integration import _OfflineLLM

    return _OfflineLLM.calls


def run_conjunction_comparison() -> tuple[dict[str, object], dict[str, object]]:
    """Run two strategies at cap five and cap two across 12 overlap fixtures."""
    runs: list[dict[str, object]] = []
    representative_traces: dict[str, object] = {}
    for overlap_size in OVERLAP_SIZES:
        for replicate in range(REPLICATES_PER_SIZE):
            seed = 20261206 + overlap_size * 100 + replicate
            for budget in BUDGETS:
                for conjunction in (False, True):
                    is_representative = (
                        (overlap_size, seed) == REPRESENTATIVE_FIXTURE
                    )
                    run = _run_case(
                        overlap_size=overlap_size,
                        seed=seed,
                        conjunction=conjunction,
                        budget=budget,
                        include_trace=is_representative,
                    )
                    if is_representative:
                        representative_traces[
                            f"{'conjunction' if conjunction else 'per_atom'}_cap_{budget}"
                        ] = run.pop("trace_events")
                    runs.append(run)

    by_fixture: dict[tuple[int, int], dict[tuple[str, int], dict[str, object]]] = defaultdict(dict)
    for run in runs:
        by_fixture[(run["overlap_size"], run["seed"])][
            (run["strategy"], run["request_budget"])
        ] = run

    cap_five_parity = True
    cap_two_gate = True
    for fixture, conditions in by_fixture.items():
        control = conditions[("per_atom", 5)]
        fused = conditions[("conjunction", 5)]
        cap_five_parity &= (
            control["answer_organization_bindings"] == fused["answer_organization_bindings"]
            and control["answer_ids"] == fused["answer_ids"]
            and [
                (row["answer"], row["organization"], row["source_relations"], row["logical_atom_sources"])
                for row in control["lineage"]
            ]
            == [
                (row["answer"], row["organization"], row["source_relations"], row["logical_atom_sources"])
                for row in fused["lineage"]
            ]
        )
        cap_two_gate &= (
            conditions[("per_atom", 2)]["state"] != "complete"
            and conditions[("per_atom", 2)]["answer_ids"] == []
            and conditions[("conjunction", 2)]["state"] == "complete"
            and conditions[("conjunction", 2)]["answer_ids"] == fused["answer_ids"]
        )
    if not cap_five_parity:
        raise AssertionError("conjunction pushdown changed complete answer or per-atom provenance")
    if not cap_two_gate:
        raise AssertionError("two-request cap did not distinguish fused from per-atom execution")

    grouped: dict[str, list[dict[str, object]]] = defaultdict(list)
    for run in runs:
        grouped[f"{run['strategy']}_cap_{run['request_budget']}"].append(run)
    summary = {
        name: {
            "runs": len(items),
            "complete_runs": sum(item["state"] == "complete" for item in items),
            "mean_dispatched_calls": sum(item["dispatched_transport_calls"] for item in items) / len(items),
            "mean_returned_data_rows": sum(item["returned_data_rows"] for item in items) / len(items),
            "mean_query_bytes": sum(item["query_bytes"] for item in items) / len(items),
            "mean_triple_visits": sum(item["triple_visits"] for item in items) / len(items),
            "median_elapsed_ms": median(item["elapsed_ms"] for item in items),
            "all_traces_validate": all(item["trace_errors"] == 0 for item in items),
        }
        for name, items in sorted(grouped.items())
    }
    trace_record: dict[str, object] = {
        "schema": "cor-terminal-conjunction-pushdown-traces.v1",
        "dataset_scope": DATASET_SCOPE,
        "representative_fixture": {
            "overlap_size": REPRESENTATIVE_FIXTURE[0],
            "seed": REPRESENTATIVE_FIXTURE[1],
        },
        "external_requests": {"model": 0, "graph": 0, "sparql": 0},
        "scenarios": representative_traces,
    }
    summary = {
        "schema": "cor-terminal-conjunction-pushdown.v1",
        "dataset_scope": DATASET_SCOPE,
        "fixture_design": {
            "fixture_count": len(by_fixture),
            "overlap_sizes": list(OVERLAP_SIZES),
            "replicates_per_overlap": REPLICATES_PER_SIZE,
            "terminal_constraint_count": 4,
            "path_candidate_count": 30,
            "request_budgets": list(BUDGETS),
            "strategy_count": 2,
            "total_end_to_end_runs": len(runs),
            "conjunction_atom_cap": 16,
            "conjunction_values_cap": 1024,
            "conjunction_query_bytes_cap": 262144,
            "mock_transport": "RelationalSparqlAdapter + injected local SPARQL JSON BGP evaluator",
            "external_requests": {"model": 0, "graph": 0, "sparql": 0},
        },
        "strategy_summary": summary,
        "parity": {
            "same_answers_and_reconstructed_atom_provenance_at_cap_five": cap_five_parity,
            "fused_plan_completes_at_two_while_atom_control_fails_closed": cap_two_gate,
            "all_complete_traces_validate": all(item["trace_errors"] == 0 for item in runs),
            "no_external_requests": all(not any(item["external_requests"].values()) for item in runs),
        },
        "representative_trace_record_sha256": hashlib.sha256(
            _serialized_json(trace_record)
        ).hexdigest(),
        "fixtures": [
            {
                "overlap_size": fixture[0],
                "seed": fixture[1],
                "conditions": {
                    f"{strategy}_cap_{budget}": run
                    for (strategy, budget), run in sorted(conditions.items())
                },
            }
            for fixture, conditions in sorted(by_fixture.items())
        ],
        "limitations": [
            "The 30 path candidates, graph triples, and SPARQL JSON evaluator are synthetic and local.",
            "Request count, returned rows, query bytes, and mock triple visits do not measure remote endpoint plans, scans, latency, or billing.",
            "A SPARQL endpoint may reject or plan a large conjunctive query differently; the feature is opt-in and fails closed on configured caps or incomplete results.",
            "This architecture experiment makes no CWQ accuracy or benchmark-gain claim.",
        ],
    }
    return summary, trace_record


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=str, help="write JSON to a new path; refuses overwrite")
    parser.add_argument("--trace-output", type=str, help="write representative traces to a new path; refuses overwrite")
    args = parser.parse_args(argv)
    from pathlib import Path

    output = Path(args.output) if args.output else None
    trace_output = Path(args.trace_output) if args.trace_output else None
    destinations = [path for path in (output, trace_output) if path is not None]
    if len(set(destinations)) != len(destinations):
        raise ValueError("summary and trace outputs must use different paths")
    for destination in destinations:
        if destination.exists():
            raise FileExistsError(f"refusing to overwrite existing output: {destination}")

    summary, trace_record = run_conjunction_comparison()
    summary_payload = _serialized_json(summary)
    trace_payload = _serialized_json(trace_record)
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(summary_payload)
    if trace_output is not None:
        trace_output.parent.mkdir(parents=True, exist_ok=True)
        trace_output.write_bytes(trace_payload)
    if output is None:
        print(summary_payload.decode("utf-8"), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
