"""Run real CoRAgent control flow under bounded mock SPARQL budgets."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import socket
from unittest.mock import patch
from pathlib import Path
from typing import Any

from chain_of_relations.schema import Entity
from diagnostics.offline_budgeted_sparql import OfflineBudgetedQueryExecutor
from diagnostics.offline_cor_integration import (
    OfflineConstrainedCoRAgent,
    SyntheticCoRRun,
    _SyntheticSparqlBackend,
    _SyntheticSparqlJsonTransport,
    _uri,
    build_mock_sparql_cor_run,
)
from diagnostics.request_budget import RequestBudget, Usage
from relational.bindings import ValueKind
from relational.memory_adapter import InMemoryGraphAdapter, Triple
from relational.plan import RelationAtom, Variable
from relational.sparql_adapter import RelationalSparqlAdapter


CASE_METHOD = ("synthetic-cor-budget-case", "cor")
_QUESTION = "Which synthetic employees satisfy both answer constraints?"


@dataclass(frozen=True, slots=True)
class BudgetedCoRRun:
    run: SyntheticCoRRun
    budget: RequestBudget
    budgeted_transport: OfflineBudgetedQueryExecutor


def build_budgeted_cor_run(attempt_limit: int) -> BudgetedCoRRun:
    """Exercise one-hop CoR path seeding and chunked terminal constraints."""
    if type(attempt_limit) is not int or attempt_limit < 0:
        raise ValueError("attempt_limit must be a nonnegative integer")
    triples = (
        Triple(_uri("m.alice"), "rel.employer", _uri("m.acme")),
        Triple(_uri("m.blair"), "rel.employer", _uri("m.acme")),
        Triple(_uri("m.cara"), "rel.employer", _uri("m.acme")),
        Triple(_uri("m.alice"), "rel.nationality", _uri("m.us")),
        Triple(_uri("m.blair"), "rel.nationality", _uri("m.us")),
        Triple(_uri("m.cara"), "rel.nationality", _uri("m.ca")),
        Triple(_uri("m.alice"), "rel.profession", _uri("m.actor")),
        Triple(_uri("m.blair"), "rel.profession", _uri("m.musician")),
        Triple(_uri("m.cara"), "rel.profession", _uri("m.actor")),
    )
    constraints = (
        RelationAtom(Variable("answer", ValueKind.URI), "rel.nationality", _uri("m.us")),
        RelationAtom(Variable("answer", ValueKind.URI), "rel.profession", _uri("m.actor")),
    )
    names = {
        "m.alice": "Alice Example",
        "m.blair": "Blair Example",
        "m.cara": "Cara Example",
    }
    usage = Usage(sparql_attempts=attempt_limit)
    budget = RequestBudget(
        total=usage,
        per_case_method=usage,
        case_methods=[CASE_METHOD],
        input_nusd_per_token=1,
        output_nusd_per_token=1,
        wall_seconds=60,
        clock=lambda: 0,
    )
    backend = _SyntheticSparqlBackend(
        snapshot_sha256=InMemoryGraphAdapter(triples).snapshot_sha256,
    )
    raw_transport = _SyntheticSparqlJsonTransport(triples)
    budgeted_transport = OfflineBudgetedQueryExecutor(raw_transport, budget, CASE_METHOD)
    adapter = RelationalSparqlAdapter(
        backend,
        query_executor=budgeted_transport,
        row_limit=1000,
        max_values_rows=1,
        max_values_chunks=3,
    )
    agent = OfflineConstrainedCoRAgent(
        adapter=adapter,
        entity_names=names,
        run_id=f"synthetic-cor-budget-{attempt_limit}",
        depth=1,
        binding_pushdown=True,
    )
    with patch.object(socket, "create_connection", side_effect=AssertionError("network disabled")), patch.object(
        socket.socket, "connect", side_effect=AssertionError("network disabled"),
    ):
        answer = agent.answer(
            _QUESTION,
            [Entity(id="m.acme", name="Example Company")],
            relational_constraints=constraints,
        )
    if agent.last_execution is None:
        raise AssertionError("CoRAgent did not reach terminal relational constraints")
    run = SyntheticCoRRun(adapter, agent, answer, agent.last_execution)
    return BudgetedCoRRun(run, budget, budgeted_transport)


def _scenario(scenario_id: str, run: SyntheticCoRRun, *, limit: int | None, budgeted=None) -> dict[str, Any]:
    traces = [list(execution.trace.events) for execution in run.agent.executions]
    trace_errors = [execution.trace.validate() for execution in run.agent.executions]
    if limit is None:
        reserved = None
        dispatches = len(run.adapter.calls)
        denied = 0
        attempts = []
    else:
        assert budgeted is not None
        reserved = budgeted.budget.reserved.sparql_attempts
        dispatches = budgeted.budgeted_transport.transport_calls
        denied = budgeted.budgeted_transport.denied_calls
        attempts = list(budgeted.budgeted_transport.attempts)
    return {
        "scenario_id": scenario_id,
        "attempt_limit": limit,
        "request_budget_enabled": limit is not None,
        "reserved_sparql_attempts": reserved,
        "transport_dispatches": dispatches,
        "denied_dispatches": denied,
        "terminal_action": run.answer.get("action"),
        "answer_ids": [item.get("id") for item in run.answer.get("results", [])],
        "path_candidate_ids": list(run.execution.path_result.emitted_ids),
        "reasoning_candidates": list(run.agent.reasoning_candidates),
        "approved_constraint_ids": list(run.execution.constrained_result.emitted_ids),
        "path_state": run.execution.path_result.state.value,
        "constraint_state": run.execution.constrained_result.state.value,
        "terminal_execution_calls": run.agent.terminal_execution_calls,
        "execution_query_counts": list(run.agent.execution_query_counts),
        "direct_fallback_calls": run.agent.direct_fallback_calls,
        "request_attempts": attempts,
        "execution_traces": traces,
        "trace_validation_errors": trace_errors,
    }


def run_cor_budget_comparison() -> dict[str, Any]:
    """Compare the existing unlimited mock run with caps 2 and 6."""
    with patch.object(socket, "create_connection", side_effect=AssertionError("network disabled")), patch.object(
        socket.socket, "connect", side_effect=AssertionError("network disabled"),
    ):
        unlimited = build_mock_sparql_cor_run(run_id="synthetic-cor-budget-unlimited")
    capped = build_budgeted_cor_run(2)
    sufficient = build_budgeted_cor_run(6)
    scenarios = [
        _scenario("unlimited_reference", unlimited, limit=None),
        _scenario("denied_during_terminal_chunking", capped.run, limit=2, budgeted=capped),
        _scenario("budget_covers_path_and_terminal_chunks", sufficient.run, limit=6, budgeted=sufficient),
    ]
    return {
        "schema": "cor-relational-request-budget.v1",
        "dataset_scope": "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts",
        "external_requests": {"graph": 0, "openai": 0, "sparql": 0},
        "fixture": {
            "path_candidates": 3,
            "terminal_constraints": ["rel.nationality", "rel.profession"],
            "max_values_rows_per_chunk": 1,
            "planned_chunks_for_first_terminal_atom": 3,
        },
        "scenarios": scenarios,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    payload = json.dumps(run_cor_budget_comparison(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    try:
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(payload)
    except FileExistsError as exc:
        raise SystemExit(f"refusing to overwrite existing output: {args.output}") from exc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
