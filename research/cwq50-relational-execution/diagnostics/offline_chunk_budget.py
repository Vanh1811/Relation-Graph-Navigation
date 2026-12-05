"""Reproducible offline demonstration of a shared SPARQL attempt budget."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any

from diagnostics.request_budget import RequestBudget, Usage
from diagnostics.trace_contract import TraceRecorder
from relational.bindings import BindingValue, CompletenessState
from relational.executor import RelationalExecutor
from relational.plan import And, RelationAtom, RelationalPlan, Variable
from relational.sparql_adapter import RelationalSparqlAdapter
from relational.trace_adapter import append_execution_events

from .offline_budgeted_sparql import OfflineBudgetedQueryExecutor


FREEBASE_NS = "http://rdf.freebase.com/ns/"
CASE_METHOD = ("synthetic-budget-case", "cor")
_VALUES = re.compile(r"\bVALUES\s+\(([^)]*)\)\s*\{(.*?)\n\s*\}", re.DOTALL)


class FixtureBackend:
    def format_entity_node(self, value: str) -> str:
        return value if value.startswith("ns:") else f"ns:{value}"

    def format_relation_node(self, value: str) -> str:
        return value if value.startswith("ns:") else f"ns:{value}"

    def normalize_uri(self, value: str) -> str:
        return value.removeprefix(FREEBASE_NS)


def _uri(value: str) -> dict[str, str]:
    return {"type": "uri", "value": f"{FREEBASE_NS}{value}"}


class SmallFixtureTransport:
    """Serve five candidate rows and their terminal matches without I/O."""

    def __init__(self) -> None:
        self.queries: list[str] = []
        self.candidates = tuple(f"m.seed{index}" for index in range(5))

    def __call__(self, query: str) -> dict[str, object]:
        self.queries.append(query)
        if "ns:rel.candidate" in query:
            return {
                "status": "ok",
                "rows": [
                    {"answer": _uri(value), "path": _uri(f"m.path{index}")}
                    for index, value in enumerate(self.candidates)
                ],
            }
        if "ns:rel.approved" not in query:
            raise AssertionError("fixture transport received an unexpected relation")
        values_match = _VALUES.search(query)
        if values_match is None:
            raise AssertionError("the terminal atom should be bound in this fixture")
        variables = tuple(token.removeprefix("?") for token in values_match.group(1).split())
        if variables != ("answer",):
            raise AssertionError("fixture expects one shared answer variable")
        allowed = {
            token.removeprefix("ns:")
            for token in re.findall(r"\((ns:[^\s)]+)\)", values_match.group(2))
        }
        return {
            "status": "ok",
            "rows": [{"answer": _uri(value)} for value in self.candidates if value in allowed],
        }


def _plan() -> RelationalPlan:
    answer = Variable("answer")
    path = Variable("path")
    return RelationalPlan(
        And(
            RelationAtom(answer, "rel.candidate", path),
            RelationAtom(answer, "rel.approved", BindingValue.uri("m.allowed")),
        ),
        answer,
    )


def _budget(limit: int) -> RequestBudget:
    usage = Usage(sparql_attempts=limit)
    return RequestBudget(
        total=usage,
        per_case_method=usage,
        case_methods=[CASE_METHOD],
        input_nusd_per_token=1,
        output_nusd_per_token=1,
        wall_seconds=60,
        clock=lambda: 0,
    )


def run_case(limit: int) -> dict[str, Any]:
    """Run the same two-atom plan under one deterministic run-level cap."""
    if type(limit) is not int or limit < 0:
        raise ValueError("limit must be a nonnegative integer")
    budget = _budget(limit)
    transport = SmallFixtureTransport()
    budgeted_transport = OfflineBudgetedQueryExecutor(transport, budget, CASE_METHOD)
    adapter = RelationalSparqlAdapter(
        FixtureBackend(),
        query_executor=budgeted_transport,
        row_limit=100,
        max_values_rows=2,
        max_values_chunks=3,
    )
    result = RelationalExecutor(
        adapter,
        execution_id="request-budget-chunk-fixture",
        binding_pushdown=True,
    ).execute(_plan())

    trace = TraceRecorder(
        dataset="synthetic-fixture",
        question_id=CASE_METHOD[0],
        cohort_hash="synthetic-request-budget-fixture-v1",
        method=CASE_METHOD[1],
        run_id="request-budget-chunk-fixture",
        config_hash=result.plan_sha256,
        clock=lambda: datetime(2026, 12, 6, tzinfo=timezone.utc),
    )
    for attempt in budgeted_transport.attempts:
        trace.record_request_attempt(
            service=str(attempt["service"]),
            request_id=str(attempt["request_id"]),
            attempt_no=int(attempt["attempt_no"]),
            outcome=str(attempt["outcome"]),
            query_sha256=str(attempt["query_sha256"]),
            failure_reason=attempt["failure_reason"],
        )
    append_execution_events(result, trace)
    trace.record_accounting(
        llm_requests=0,
        sparql_attempts=budget.reserved.sparql_attempts,
        retries=0,
        input_tokens=0,
        output_tokens=0,
        latency_ms=0.0,
        cost_usd=0.0,
        cost_source="synthetic_no_external_requests",
    )
    trace.finish(
        terminal_status="completed"
        if result.state == CompletenessState.COMPLETE
        else "failed",
    )
    trace_errors = trace.validate()

    terminal_query = next(
        (
            event for event in result.events
            if event["event_type"] == "query_completed"
            and event["relation_id"] == "rel.approved"
        ),
        None,
    )
    terminal_trace = next(
        (
            event for event in trace.events
            if event["event_type"] == "query_completed"
            and event.get("relation_ids", [{}])[0].get("relation_id") == "rel.approved"
        ),
        None,
    )
    return {
        "attempt_limit": limit,
        "reserved_sparql_attempts": budget.reserved.sparql_attempts,
        "transport_dispatches": budgeted_transport.transport_calls,
        "denied_dispatches": budgeted_transport.denied_calls,
        "terminal_state": result.state.value,
        "answer_ids": list(result.emitted_ids),
        "request_attempts": list(budgeted_transport.attempts),
        "terminal_query": terminal_query,
        "terminal_trace_event": terminal_trace,
        "trace_events": trace.events,
        "trace_validation_errors": trace_errors,
    }


def run_synthetic_demo() -> dict[str, Any]:
    """Build a compact, fully validated record for the local research page."""
    scenarios = [
        {"scenario_id": "denied_before_first_send", **run_case(0)},
        {"scenario_id": "denied_during_chunking", **run_case(2)},
        {"scenario_id": "budget_covers_all_chunks", **run_case(4)},
    ]
    record = {
        "schema": "relational-chunk-request-budget.v1",
        "dataset_scope": "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts",
        "external_requests": {"graph": 0, "openai": 0, "sparql": 0},
        "fixture": {
            "candidate_count": 5,
            "max_values_rows_per_chunk": 2,
            "planned_chunk_count": 3,
            "relations": ["rel.candidate", "rel.approved"],
        },
        "interpretation": (
            "The shared ledger reserves each physical fixture transport attempt. "
            "Budget denial happens before the injected transport and fails the relational result closed."
        ),
        "scenarios": scenarios,
    }
    if any(scenario["trace_validation_errors"] for scenario in scenarios):
        raise RuntimeError("a generated request-budget trace failed validation")
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    payload = json.dumps(run_synthetic_demo(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    try:
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(payload)
    except FileExistsError as exc:
        raise SystemExit(f"refusing to overwrite existing output: {args.output}") from exc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
