"""Offline differential checks for explicitly bounded VALUES batching."""

from __future__ import annotations

from datetime import datetime, timezone
import io
import json
import re
import unittest

from diagnostics.trace_contract import TraceRecorder
from relational.bindings import BindingValue, CompletenessState
from relational.executor import RelationalExecutor
from relational.plan import And, RelationAtom, RelationalPlan, Variable
from relational.sparql_adapter import RelationalSparqlAdapter
from relational.trace_adapter import append_execution_events


FREEBASE_NS = "http://rdf.freebase.com/ns/"
_VALUES = re.compile(r"\bVALUES\s+\(([^)]*)\)\s*\{(.*?)\n\s*\}", re.DOTALL)


class FixtureBackend:
    def format_entity_node(self, value: str) -> str:
        return value if value.startswith("ns:") else f"ns:{value}"

    def format_relation_node(self, value: str) -> str:
        return value if value.startswith("ns:") else f"ns:{value}"

    def normalize_uri(self, value: str) -> str:
        return value.removeprefix(FREEBASE_NS)


def _uri_json(value: str) -> dict[str, str]:
    return {"type": "uri", "value": f"{FREEBASE_NS}{value}"}


class LargeFixtureTransport:
    """Evaluate candidate and terminal atoms over local synthetic rows."""

    def __init__(
        self,
        *,
        partial_batch_index: int | None = None,
        fanout_last_candidate: int = 0,
    ) -> None:
        self.partial_batch_index = partial_batch_index
        self.queries: list[str] = []
        self.terminal_response_counts: list[int] = []
        self.values_batches: list[tuple[str, ...]] = []
        self.bound_batch_index = 0
        candidates = [f"m.seed{index:04d}" for index in range(257)]
        terminal_rows = []
        for index, answer in enumerate(candidates):
            item_count = (
                fanout_last_candidate
                if fanout_last_candidate > 0 and index == len(candidates) - 1
                else 1
            )
            for item_index in range(item_count):
                terminal_rows.append({
                    "answer": _uri_json(answer),
                    "item": _uri_json(f"m.item{item_index:03d}"),
                })
        terminal_rows.extend(
            {
                "answer": _uri_json(f"m.decoy{index:05d}"),
                "item": _uri_json("m.decoy-item"),
            }
            for index in range(10_000)
        )
        self.rows = {
            "rel.candidate": tuple(
                {"answer": _uri_json(answer), "path": _uri_json(f"m.path{index:04d}")}
                for index, answer in enumerate(candidates)
            ) + (
                {"answer": _uri_json(candidates[0]), "path": _uri_json("m.path-duplicate")},
            ),
            "rel.approved": tuple(terminal_rows),
        }

    def __call__(self, query: str) -> dict[str, object]:
        self.queries.append(query)
        relation = next((name for name in self.rows if f"ns:{name}" in query), None)
        if relation is None:
            raise AssertionError("fixture transport received an unknown relation")
        rows = list(self.rows[relation])
        values_match = _VALUES.search(query)
        if values_match is not None:
            variables = tuple(token.removeprefix("?") for token in values_match.group(1).split())
            if variables != ("answer",):
                raise AssertionError("large fixture expects a single answer binding")
            values = tuple(
                token.removeprefix("ns:")
                for token in re.findall(r"\((ns:[^\s)]+)\)", values_match.group(2))
            )
            if len(values) != len(set(values)):
                raise AssertionError("duplicate typed seeds must be removed before chunking")
            self.values_batches.append(values)
            allowed = set(values)
            rows = [
                row for row in rows
                if row["answer"]["value"].removeprefix(FREEBASE_NS) in allowed
            ]
            self.bound_batch_index += 1
        if relation == "rel.approved":
            self.terminal_response_counts.append(len(rows))
            if self.bound_batch_index == self.partial_batch_index:
                return {"status": "partial", "rows": rows[:1]}
        return {"status": "ok", "rows": rows}


def _plan(*, include_item: bool = False) -> RelationalPlan:
    answer = Variable("answer")
    path = Variable("path")
    terminal = Variable("item") if include_item else BindingValue.uri("m.yes")
    return RelationalPlan(
        And(
            RelationAtom(answer, "rel.candidate", path),
            RelationAtom(answer, "rel.approved", terminal),
        ),
        answer,
    )


def _signature(row):
    return tuple((name, value.identity_key) for name, value in row.bindings.items())


def _provenance(result):
    return {
        _signature(row): (row.source_query_ids, row.source_row_ids)
        for row in result.rows
    }


def _execute(
    *,
    chunked: bool,
    max_values_chunks: int = 1,
    partial_batch_index=None,
    row_limit: int = 20_000,
    fanout_last_candidate: int = 0,
    include_item: bool = False,
):
    transport = LargeFixtureTransport(
        partial_batch_index=partial_batch_index,
        fanout_last_candidate=fanout_last_candidate,
    )
    adapter = RelationalSparqlAdapter(
        FixtureBackend(),
        query_executor=transport,
        row_limit=row_limit,
        max_values_rows=256,
        max_values_chunks=max_values_chunks,
    )
    result = RelationalExecutor(
        adapter,
        execution_id="bounded-chunked-values",
        binding_pushdown=chunked,
    ).execute(_plan(include_item=include_item))
    return result, adapter, transport


class ChunkedValuesPushdownTests(unittest.TestCase):
    def test_two_bounded_batches_reduce_rows_and_preserve_answers_and_lineage(self):
        chunked, chunked_adapter, chunked_transport = _execute(
            chunked=True,
            max_values_chunks=2,
        )
        unbound, unbound_adapter, unbound_transport = _execute(chunked=False)

        self.assertEqual(chunked.state, CompletenessState.COMPLETE)
        self.assertEqual(chunked.emitted_ids, unbound.emitted_ids)
        self.assertEqual(len(chunked.emitted_ids), 257)
        self.assertEqual(len(chunked.rows), 258)
        self.assertEqual([_signature(row) for row in chunked.rows], [_signature(row) for row in unbound.rows])
        self.assertEqual(_provenance(chunked), _provenance(unbound))
        self.assertEqual(len(chunked_transport.values_batches[0]), 256)
        self.assertEqual(len(chunked_transport.values_batches[1]), 1)
        self.assertEqual(len(set(sum((list(batch) for batch in chunked_transport.values_batches), []))), 257)
        self.assertEqual(chunked_transport.terminal_response_counts, [256, 1])
        self.assertEqual(unbound_transport.terminal_response_counts, [10_257])
        self.assertEqual(len(chunked_adapter.calls), 3)
        self.assertEqual(len(unbound_adapter.calls), 2)

        terminal_event = next(
            event for event in chunked.events
            if event["event_type"] == "query_completed" and event["relation_id"] == "rel.approved"
        )
        evidence = terminal_event["binding_pushdown"]
        self.assertEqual(evidence["strategy"], "typed_values_chunked")
        self.assertEqual(evidence["input_row_count"], 258)
        self.assertEqual(evidence["unique_binding_count"], 257)
        self.assertEqual(evidence["planned_chunk_count"], 2)
        self.assertEqual(evidence["executed_chunk_count"], 2)
        self.assertEqual([item["state"] for item in evidence["subqueries"]], ["complete", "complete"])
        self.assertEqual([item["captured_row_count"] for item in evidence["subqueries"]], [256, 1])

        trace = TraceRecorder(
            dataset="synthetic-fixture",
            question_id="fixture-chunked-values",
            cohort_hash="synthetic-fixtures-v1",
            method="relational_executor",
            run_id="chunked-values-trace",
            config_hash=chunked.plan_sha256,
            clock=lambda: datetime(2026, 12, 6, tzinfo=timezone.utc),
        )
        append_execution_events(chunked, trace)
        trace.record_accounting(
            llm_requests=0,
            sparql_attempts=len(chunked_adapter.calls),
            retries=0,
            input_tokens=0,
            output_tokens=0,
            latency_ms=0.0,
            cost_usd=0.0,
            cost_source="synthetic_no_external_requests",
        )
        trace.finish(terminal_status="completed")
        self.assertEqual(trace.validate(), [])
        projected = next(
            event for event in trace.events
            if event["event_type"] == "query_completed" and event.get("relation_ids", [{}])[0].get("relation_id") == "rel.approved"
        )
        self.assertEqual(projected["binding_pushdown"]["subqueries"], evidence["subqueries"])
        stream = io.StringIO()
        trace.write_jsonl(stream)
        self.assertEqual(len([json.loads(line) for line in stream.getvalue().splitlines()]), len(trace.events))

    def test_incomplete_chunk_stops_later_dispatch_and_suppresses_answers(self):
        for failing_batch, expected_states, expected_calls in (
            (1, ["partial"], 2),
            (2, ["complete", "partial"], 3),
        ):
            with self.subTest(failing_batch=failing_batch):
                result, adapter, transport = _execute(
                    chunked=True,
                    max_values_chunks=2,
                    partial_batch_index=failing_batch,
                )

                self.assertEqual(result.state, CompletenessState.PARTIAL)
                self.assertEqual(result.emitted_answers, ())
                self.assertEqual(len(adapter.calls), expected_calls)
                self.assertEqual(len(transport.values_batches), failing_batch)
                terminal_event = next(
                    event for event in result.events
                    if event["event_type"] == "query_completed" and event["relation_id"] == "rel.approved"
                )
                evidence = terminal_event["binding_pushdown"]
                self.assertEqual(evidence["planned_chunk_count"], 2)
                self.assertEqual(evidence["executed_chunk_count"], failing_batch)
                self.assertEqual([item["state"] for item in evidence["subqueries"]], expected_states)

    def test_complete_chunks_that_exceed_global_row_cap_still_fail_closed(self):
        result, adapter, transport = _execute(
            chunked=True,
            max_values_chunks=2,
            row_limit=300,
            fanout_last_candidate=100,
            include_item=True,
        )

        self.assertEqual(result.state, CompletenessState.TRUNCATED)
        self.assertEqual(result.emitted_answers, ())
        self.assertEqual(transport.terminal_response_counts, [256, 100])
        self.assertEqual(len(adapter.calls), 3)
        terminal_event = next(
            event for event in result.events
            if event["event_type"] == "query_completed" and event["relation_id"] == "rel.approved"
        )
        self.assertEqual(terminal_event["completeness"]["state"], "truncated")
        self.assertEqual(terminal_event["returned_row_count"], 356)
        self.assertEqual(
            [item["state"] for item in terminal_event["binding_pushdown"]["subqueries"]],
            ["complete", "complete"],
        )

    def test_chunk_budget_overflow_uses_unbound_fallback(self):
        result, adapter, transport = _execute(chunked=True, max_values_chunks=1)

        self.assertEqual(result.state, CompletenessState.COMPLETE)
        self.assertEqual(len(result.emitted_ids), 257)
        self.assertEqual(len(adapter.calls), 2)
        self.assertEqual(transport.values_batches, [])
        terminal_event = next(
            event for event in result.events
            if event["event_type"] == "query_completed" and event["relation_id"] == "rel.approved"
        )
        evidence = terminal_event["binding_pushdown"]
        self.assertFalse(evidence["applied"])
        self.assertEqual(evidence["reason"], "values_row_limit_exceeded")


if __name__ == "__main__":
    unittest.main()
