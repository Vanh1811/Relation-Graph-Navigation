"""Compare static and adaptive CoR constraint planning on an offline fixture."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import socket
from typing import Any
from unittest.mock import patch

from chain_of_relations.schema import Entity
from diagnostics.offline_budgeted_sparql import OfflineBudgetedQueryExecutor
from diagnostics.offline_cor_chunk_stress import (
    _FixtureStatisticsSparqlAdapter,
    _lineage_rows,
    _uri,
)
from diagnostics.offline_cor_integration import (
    OfflineConstrainedCoRAgent,
    SyntheticCoRRun,
    _SyntheticSparqlBackend,
    _SyntheticSparqlJsonTransport,
)
from diagnostics.request_budget import RequestBudget, Usage
from relational.memory_adapter import InMemoryGraphAdapter, Triple
from relational.plan import RelationAtom, Variable
from relational.bindings import ValueKind
from relational.sparql_adapter import RelationalSparqlAdapter


DATASET_SCOPE = "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts"
EXTERNAL_REQUESTS = {"graph": 0, "openai": 0, "sparql": 0}
CASE_METHOD = ("synthetic-cor-iterative-feedback", "cor")
PATH_CANDIDATES = 512
ATTEMPT_LIMIT = 5
VALUES_ROW_LIMIT = 256
VALUES_CHUNK_LIMIT = 2
GRAPH_ROW_LIMIT = 20_000
RELATION_ORDER_SOURCE = ("rel.profession", "rel.nationality", "rel.department")


def _fixture() -> tuple[tuple[Triple, ...], tuple[RelationAtom, ...], dict[str, str]]:
    triples = [
        Triple(_uri(f"m.seed{index:04d}"), "rel.employer", _uri("m.acme"))
        for index in range(PATH_CANDIDATES)
    ]
    triples.extend(
        Triple(
            _uri(f"m.seed{index:04d}"),
            "rel.profession",
            _uri("m.actor" if index == 0 or 50 <= index <= 148 else "m.other_profession"),
        )
        for index in range(PATH_CANDIDATES)
    )
    triples.extend(
        Triple(
            _uri(f"m.seed{index:04d}"),
            "rel.nationality",
            _uri("m.us" if index <= 44 or 149 <= index <= 163 else "m.other_nationality"),
        )
        for index in range(PATH_CANDIDATES)
    )
    triples.extend(
        Triple(
            _uri(f"m.seed{index:04d}"),
            "rel.department",
            _uri("m.research" if index < 50 else "m.other_department"),
        )
        for index in range(PATH_CANDIDATES)
    )
    answer = Variable("answer", ValueKind.URI)
    constraints = (
        RelationAtom(answer, "rel.profession", _uri("m.actor")),
        RelationAtom(answer, "rel.nationality", _uri("m.us")),
        RelationAtom(answer, "rel.department", _uri("m.research")),
    )
    names = {
        f"m.seed{index:04d}": f"Seed {index:04d}"
        for index in range(PATH_CANDIDATES)
    }
    return tuple(triples), constraints, names


def _canonical_sha256(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


def _run_one(
    strategy: str,
    *,
    attempt_limit: int = ATTEMPT_LIMIT,
) -> tuple[dict[str, Any], list[list[dict[str, Any]]]]:
    if strategy not in {"static", "stale_global", "path_conditioned", "iterative_feedback"}:
        raise ValueError(f"unsupported planning strategy: {strategy}")
    triples, constraints, names = _fixture()
    statistics_graph = InMemoryGraphAdapter(triples)
    exact_statistics = {
        atom.relation_id: statistics_graph.statistics_for(atom)
        for atom in constraints
    }
    stale_statistics = {
        "rel.profession": exact_statistics["rel.department"],
        "rel.nationality": exact_statistics["rel.profession"],
        "rel.department": exact_statistics["rel.nationality"],
    }
    backend = _SyntheticSparqlBackend(snapshot_sha256=statistics_graph.snapshot_sha256)
    budget = RequestBudget(
        total=Usage(sparql_attempts=attempt_limit),
        per_case_method=Usage(sparql_attempts=attempt_limit),
        case_methods=[CASE_METHOD],
        input_nusd_per_token=1,
        output_nusd_per_token=1,
        wall_seconds=120,
        clock=lambda: 0,
    )
    raw_transport = _SyntheticSparqlJsonTransport(triples)
    transport = OfflineBudgetedQueryExecutor(raw_transport, budget, CASE_METHOD)
    adapter_options: dict[str, Any] = {
        "query_executor": transport,
        "row_limit": GRAPH_ROW_LIMIT,
        "max_values_rows": VALUES_ROW_LIMIT,
        "max_values_chunks": VALUES_CHUNK_LIMIT,
    }
    if strategy != "static":
        adapter_options["statistics_graph"] = statistics_graph
    if strategy == "stale_global":
        adapter_options["statistics_overrides"] = stale_statistics
    adapter_type = RelationalSparqlAdapter if strategy == "static" else _FixtureStatisticsSparqlAdapter
    adapter = adapter_type(backend, **adapter_options)
    use_bound_statistics = strategy in {"path_conditioned", "iterative_feedback"}
    agent = OfflineConstrainedCoRAgent(
        adapter=adapter,
        entity_names=names,
        run_id=f"synthetic-cor-iterative-{strategy}-cap{attempt_limit}",
        depth=1,
        binding_pushdown=True,
        use_bound_statistics=use_bound_statistics,
        use_iterative_bound_statistics=(strategy == "iterative_feedback"),
    )
    with patch.object(
        socket,
        "create_connection",
        side_effect=AssertionError("network disabled"),
    ), patch.object(
        socket.socket,
        "connect",
        side_effect=AssertionError("network disabled"),
    ):
        answer = agent.answer(
            "Which synthetic employees satisfy all three typed constraints?",
            [Entity(id="m.acme", name="Example Company")],
            relational_constraints=constraints,
        )
    if agent.last_execution is None:
        raise AssertionError("CoRAgent did not reach terminal relational execution")
    run = SyntheticCoRRun(adapter, agent, answer, agent.last_execution)
    execution = run.execution
    plan_event = next(
        event for event in execution.trace.events if event["event_type"] == "plan_decision"
    )
    query_relations = [
        relation["relation_id"]
        for event in execution.trace.events
        if event["event_type"] == "query_completed"
        for relation in event["relation_ids"]
    ]
    terminal_rows_by_relation: dict[str, int] = {}
    for call in adapter.calls:
        relation = str(call["relation_id"])
        if relation in {atom.relation_id for atom in constraints}:
            terminal_rows_by_relation[relation] = (
                terminal_rows_by_relation.get(relation, 0)
                + int(call.get("response_row_count", "0"))
            )
    terminal_rows = sum(terminal_rows_by_relation.values())
    answer_ids = list(execution.constrained_result.emitted_ids)
    answer_rows = [row.bindings["answer"].value for row in execution.constrained_result.rows]
    multiplicity = dict(sorted(Counter(answer_rows).items()))
    lineage = _lineage_rows(run)
    lineage_shape = [
        {
            "branch_count": len(row.get("branch_ids", [])),
            "source_query_count": row["source_query_count"],
            "source_row_count": row["source_row_count"],
            "source_path_row_count": len(row["source_path_row_ids"]),
        }
        for row in lineage
    ]
    traces = [list(item.trace.events) for item in agent.executions]
    trace_errors = [item.trace.validate() for item in agent.executions]
    if any(trace_errors):
        raise AssertionError(f"{strategy} produced an invalid trace: {trace_errors}")
    expected_complete = attempt_limit == ATTEMPT_LIMIT
    if (execution.constrained_result.state.value == "complete") != expected_complete:
        raise AssertionError(f"{strategy} had unexpected completeness under cap {attempt_limit}")
    if expected_complete and execution.constrained_result.emitted_ids != ("m.seed0000",):
        raise AssertionError(f"{strategy} changed the synthetic exact answer ID")
    if expected_complete and Counter(answer_rows) != Counter({"m.seed0000": 1}):
        raise AssertionError(
            f"{strategy} changed duplicate path answer multiplicity: {Counter(answer_rows)}"
        )
    if len(agent.reasoning_candidates) != PATH_CANDIDATES:
        raise AssertionError(f"{strategy} did not expose every CoR path candidate to reasoning")
    if agent.direct_fallback_calls != 0:
        raise AssertionError(f"{strategy} unexpectedly used direct-generation fallback")

    summary = {
        "scenario_id": f"{strategy}_cap{attempt_limit}",
        "statistics_mode": strategy,
        "attempt_limit": attempt_limit,
        "reserved_sparql_attempts": budget.reserved.sparql_attempts,
        "transport_dispatches": transport.transport_calls,
        "denied_before_dispatch": transport.denied_calls,
        "path_candidate_count": len(execution.path_result.emitted_ids),
        "path_row_count": len(execution.path_result.rows),
        "reasoner_candidate_count": len(agent.reasoning_candidates),
        "constraint_state": execution.constrained_result.state.value,
        "terminal_action": answer.get("action"),
        "planner_relation_order": list(execution.decision.planned_relation_ids),
        "executed_relation_order": list(dict.fromkeys(query_relations)),
        "terminal_returned_rows": terminal_rows,
        "terminal_returned_rows_by_relation": terminal_rows_by_relation,
        "answer_count": len(answer_ids),
        "answer_ids_sha256": _canonical_sha256(sorted(answer_ids)),
        "answer_multiplicity": multiplicity,
        "answer_multiplicity_sha256": _canonical_sha256(multiplicity),
        "lineage_shape_sha256": _canonical_sha256(lineage_shape),
        "answer_lineage": lineage,
        "adaptive_replan_by_step": plan_event.get("adaptive_replan_by_step", []),
        "planner_hint_source": plan_event["hint_source"],
        "adaptive_replan_source": plan_event.get("adaptive_replan_source"),
        "request_attempts": list(transport.attempts),
        "execution_query_counts": list(agent.execution_query_counts),
        "trace_validation_errors": trace_errors,
        "direct_fallback_calls": agent.direct_fallback_calls,
    }
    return summary, traces


def run_iterative_feedback_comparison() -> tuple[dict[str, Any], dict[str, Any]]:
    """Run four fixed-budget strategies and check exact answer/provenance parity."""
    scenarios: dict[str, Any] = {}
    traces: dict[str, Any] = {}
    for strategy in ("static", "stale_global", "path_conditioned", "iterative_feedback"):
        scenarios[strategy], traces[strategy] = _run_one(strategy)
    scenarios["iterative_feedback_cap4"], traces["iterative_feedback_cap4"] = _run_one(
        "iterative_feedback",
        attempt_limit=4,
    )

    static = scenarios["static"]
    stale = scenarios["stale_global"]
    path_conditioned = scenarios["path_conditioned"]
    iterative = scenarios["iterative_feedback"]
    reference = path_conditioned
    for scenario in (static, stale, path_conditioned, iterative):
        for key in ("answer_ids_sha256", "answer_multiplicity_sha256", "lineage_shape_sha256"):
            if scenario[key] != reference[key]:
                raise AssertionError(f"{scenario['scenario_id']} changed {key}")
        if scenario["transport_dispatches"] != ATTEMPT_LIMIT:
            raise AssertionError(f"{scenario['scenario_id']} did not use the expected five calls")
        if scenario["denied_before_dispatch"] != 0:
            raise AssertionError(f"{scenario['scenario_id']} was denied by the shared cap")
    denied = scenarios["iterative_feedback_cap4"]
    if (
        denied["constraint_state"] == "complete"
        or denied["terminal_action"] != "INCOMPLETE_EXECUTION"
        or denied["answer_count"] != 0
        or denied["transport_dispatches"] != 4
        or denied["denied_before_dispatch"] != 1
        or denied["direct_fallback_calls"] != 0
        or denied["request_attempts"][-1]["outcome"] != "denied_before_dispatch"
        or denied["request_attempts"][-1]["reservation_made"]
    ):
        raise AssertionError("the cap-four feedback run did not fail closed before its fifth dispatch")
    if static["executed_relation_order"] != list(RELATION_ORDER_SOURCE):
        raise AssertionError("static execution did not preserve source constraint order")
    if path_conditioned["executed_relation_order"] != [
        "rel.department", "rel.nationality", "rel.profession",
    ]:
        raise AssertionError("one-shot path-bound planner did not produce its expected order")
    if iterative["executed_relation_order"] != [
        "rel.department", "rel.profession", "rel.nationality",
    ]:
        raise AssertionError("iterative feedback did not reorder constraints after the first join")
    if stale["planner_relation_order"] == path_conditioned["planner_relation_order"]:
        raise AssertionError("predicate-swapped global statistics did not perturb the plan")
    if not (iterative["terminal_returned_rows"] < path_conditioned["terminal_returned_rows"]):
        raise AssertionError("iterative replanning did not reduce local terminal rows")
    if not (iterative["terminal_returned_rows"] < static["terminal_returned_rows"]):
        raise AssertionError("iterative replanning did not reduce rows relative to static source order")

    reduction = (
        path_conditioned["terminal_returned_rows"] - iterative["terminal_returned_rows"]
    ) / path_conditioned["terminal_returned_rows"]
    record = {
        "schema": "cor-iterative-feedback.v1",
        "dataset_scope": DATASET_SCOPE,
        "external_requests": dict(EXTERNAL_REQUESTS),
        "fixture": {
            "path_candidates": PATH_CANDIDATES,
            "duplicate_path_edges": 0,
            "answer_constraints": list(RELATION_ORDER_SOURCE),
            "path_conditioned_match_counts": {
                "rel.department": 50,
                "rel.nationality": 60,
                "rel.profession": 100,
            },
            "after_department_match_counts": {
                "rel.department": 50,
                "rel.nationality": 45,
                "rel.profession": 1,
            },
            "shared_request_cap": ATTEMPT_LIMIT,
            "values_rows_per_call": VALUES_ROW_LIMIT,
            "max_values_chunks": VALUES_CHUNK_LIMIT,
        },
        "comparison": {
            "same_five_call_cap_for_complete_scenarios": all(
                scenario["attempt_limit"] == ATTEMPT_LIMIT
                for scenario in (static, stale, path_conditioned, iterative)
            ),
            "all_complete_answer_ids_match": len({
                scenario["answer_ids_sha256"]
                for scenario in (static, stale, path_conditioned, iterative)
            }) == 1,
            "all_complete_answer_multiplicities_match": len({
                scenario["answer_multiplicity_sha256"]
                for scenario in (static, stale, path_conditioned, iterative)
            }) == 1,
            "all_complete_lineage_shapes_match": len({
                scenario["lineage_shape_sha256"]
                for scenario in (static, stale, path_conditioned, iterative)
            }) == 1,
            "iterative_order_differs_after_first_join": (
                iterative["executed_relation_order"] != path_conditioned["executed_relation_order"]
            ),
            "iterative_terminal_row_reduction_vs_path_conditioned": round(reduction, 6),
            "iterative_terminal_rows_vs_static": (
                iterative["terminal_returned_rows"], static["terminal_returned_rows"]
            ),
            "all_traces_validate": all(not scenario["trace_validation_errors"] for scenario in scenarios.values()),
            "no_direct_fallback": all(scenario["direct_fallback_calls"] == 0 for scenario in scenarios.values()),
            "cap_four_fails_closed": (
                denied["terminal_action"] == "INCOMPLETE_EXECUTION"
                and denied["answer_count"] == 0
                and denied["denied_before_dispatch"] == 1
            ),
        },
        "limitations": [
            "All cardinalities and rows come from a deterministic local synthetic graph.",
            "The fixture statistics provider scans its in-memory graph; its work and latency are not measured.",
            "Returned-row reduction does not measure endpoint-side graph scans, remote transfer, latency, or cost.",
            "No frozen CWQ-50 questions, Fresh50 records, gold labels, or holdouts were used.",
            "The result does not establish an accuracy or benchmark gain.",
        ],
        "scenarios": scenarios,
    }
    trace_record = {
        "schema": "cor-iterative-feedback-traces.v1",
        "dataset_scope": DATASET_SCOPE,
        "external_requests": dict(EXTERNAL_REQUESTS),
        "scenarios": traces,
    }
    return record, trace_record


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
    record, traces = run_iterative_feedback_comparison()
    for path, value in ((args.output, record), (args.trace_output, traces)):
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("x", encoding="utf-8") as stream:
                json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
                stream.write("\n")
        except FileExistsError as exc:
            raise SystemExit(f"refusing to overwrite existing output: {path}") from exc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
