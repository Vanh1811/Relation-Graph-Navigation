"""Correctness gates for fused SPARQL mappings and provenance identities."""

from __future__ import annotations

import unittest

from diagnostics.trace_contract import TraceRecorder
from relational.bindings import BindingValue, CompletenessState, QueryResponse, ValueKind
from relational.executor import RelationalExecutor
from relational.plan import And, Direction, RelationAtom, RelationalPlan, Variable
from relational.sparql_adapter import RelationalSparqlAdapter
from relational.trace_adapter import append_execution_events


FREEBASE_NS = "http://rdf.freebase.com/ns/"
XSD_INTEGER = "http://www.w3.org/2001/XMLSchema#integer"
XSD_STRING = "http://www.w3.org/2001/XMLSchema#string"
ANSWER = Variable("answer", ValueKind.URI)
WITNESS = Variable("witness", ValueKind.URI)
SCORE = Variable("score", ValueKind.LITERAL)


def uri(value: str) -> dict[str, str]:
    return {"type": "uri", "value": FREEBASE_NS + value}


def literal(value: str, datatype: str) -> dict[str, str]:
    return {"type": "literal", "datatype": datatype, "value": value}


class _Backend:
    snapshot_sha256 = "a" * 64

    def format_entity_node(self, value: str) -> str:
        return value if value.startswith("ns:") else f"ns:{value}"

    def format_relation_node(self, value: str) -> str:
        return value if value.startswith("ns:") else f"ns:{value}"

    def normalize_uri(self, value: str) -> str:
        return value.removeprefix(FREEBASE_NS)


class _QueueTransport:
    def __init__(self, response: dict[str, object]) -> None:
        self.response = response
        self.queries: list[str] = []

    def __call__(self, query: str) -> dict[str, object]:
        self.queries.append(query)
        return self.response


class _DuplicateMappingAdapter:
    def __init__(self, row: dict[str, BindingValue]) -> None:
        self.row = row

    def query(self, atom, *, query_id):
        raise AssertionError("the conjunction path should be selected")

    def query_conjunction(self, atoms, *, query_id, binding_rows=None, binding_variables=()):
        return QueryResponse(
            rows=(self.row, self.row),
            state=CompletenessState.COMPLETE,
            reported_row_count=2,
        )


def _atoms() -> tuple[RelationAtom, ...]:
    return (
        RelationAtom(ANSWER, "rel.edge", WITNESS),
        RelationAtom(ANSWER, "rel.edge", WITNESS),
        RelationAtom(
            # Reverse direction means the physical triple is answer rel.owner topic.
            BindingValue.uri("m.topic"),
            "rel.owner",
            ANSWER,
            direction=Direction.REVERSE,
        ),
        RelationAtom(WITNESS, "rel.score", SCORE),
    )


def _plan(atoms: tuple[RelationAtom, ...]) -> RelationalPlan:
    node = atoms[0]
    for atom in atoms[1:]:
        node = And(node, atom)
    return RelationalPlan(node, ANSWER)


def _answer_row(witness: str, score: dict[str, str]) -> dict[str, object]:
    return {
        "answer": uri("m.alice"),
        "witness": uri(witness),
        "score": score,
    }


def _run(response: dict[str, object], *, row_limit: int = 100) -> tuple[object, RelationalSparqlAdapter, _QueueTransport]:
    transport = _QueueTransport(response)
    adapter = RelationalSparqlAdapter(_Backend(), query_executor=transport, row_limit=row_limit)
    result = RelationalExecutor(
        adapter,
        execution_id="conjunction-edge-audit",
        conjunction_pushdown=True,
    ).execute(_plan(_atoms()))
    return result, adapter, transport


def _validated_trace(result: object) -> TraceRecorder:
    trace = TraceRecorder(
        dataset="synthetic_conjunction_edge_fixture",
        question_id="conjunction-edge-audit-001",
        cohort_hash="synthetic-fixtures-v1",
        method="typed_relational_executor",
        run_id="conjunction-edge-audit-trace",
        config_hash="b" * 64,
    )
    append_execution_events(result, trace)
    trace.record_accounting(
        llm_requests=0,
        sparql_attempts=sum(event.get("event_type") == "query_completed" for event in result.events),
        retries=0,
        input_tokens=0,
        output_tokens=0,
        latency_ms=0,
        cost_usd=None,
        cost_source=None,
    )
    trace.finish(terminal_status=result.state.value)
    return trace


class ConjunctionProvenanceEdgeTests(unittest.TestCase):
    def test_repeated_relations_reverse_direction_typed_literals_and_multiple_witnesses(self):
        rows = [
            _answer_row("m.w1", literal("007", XSD_INTEGER)),
            _answer_row("m.w2", literal("7", XSD_STRING)),
            _answer_row("m.w2", literal("7", XSD_STRING)),  # duplicate solution mapping
        ]
        result, adapter, transport = _run({"status": "ok", "rows": rows})

        self.assertEqual(result.state, CompletenessState.COMPLETE)
        self.assertEqual(result.emitted_ids, ("m.alice",))
        self.assertEqual(len(result.rows), 2)
        self.assertEqual(len(transport.queries), 1)
        self.assertEqual(adapter.calls[0]["response_row_count"], "3")
        query = transport.queries[0]
        self.assertEqual(query.count("ns:rel.edge"), 2)
        self.assertIn("?answer ns:rel.owner ns:m.topic .", query)
        self.assertIn("?witness ns:rel.score ?score .", query)
        self.assertIn("SELECT DISTINCT ?answer ?score ?witness", query)

        self.assertEqual(
            {row.bindings["score"].identity_key for row in result.rows},
            {
                ("literal", "007", XSD_INTEGER, None),
                ("literal", "7", XSD_STRING, None),
            },
        )
        for row in result.rows:
            # source_row_ids identify a returned solution mapping; atom-level RDF
            # identities are recorded separately and explicitly marked inferred.
            self.assertEqual(row.source_row_ids, (row.row_id,))

        query_event = next(event for event in result.events if event["event_type"] == "query_completed")
        self.assertEqual(query_event["captured_row_count"], 2)
        self.assertEqual(len(query_event["returned_row_ids"]), 2)
        self.assertEqual(query_event["dispatch_evidence"]["transport_response_row_count"], 3)
        self.assertEqual(query_event["dispatch_evidence"]["parsed_distinct_mapping_count"], 2)
        atom_rows = query_event["atom_provenance_by_row"]
        self.assertEqual(len(atom_rows), 2)
        self.assertEqual(len({row["returned_query_row_id"] for row in atom_rows}), 2)
        self.assertNotEqual(
            atom_rows[0]["atom_sources"][0]["logical_source_id"],
            atom_rows[1]["atom_sources"][0]["logical_source_id"],
        )
        for atom_row in atom_rows:
            sources = atom_row["atom_sources"]
            self.assertEqual(len(sources), 4)
            self.assertEqual(sources[0]["logical_source_id"], sources[1]["logical_source_id"])
            self.assertTrue(all(source["source_id_kind"] == "logical_reconstructed_rdf_triple" for source in sources))
            self.assertTrue(all(source["observed_query_row_id"] == atom_row["returned_query_row_id"] for source in sources))
            self.assertTrue(all(source["physical_triple_observed"] is False for source in sources))
        reverse_source = atom_rows[0]["atom_sources"][2]
        self.assertEqual(reverse_source["physical_subject"]["value"], "m.alice")
        self.assertEqual(reverse_source["physical_object"]["value"], "m.topic")

        trace = _validated_trace(result)
        self.assertEqual(trace.validate(), [])
        projected = next(event for event in trace.events if event["event_type"] == "query_completed")
        self.assertEqual(projected["returned_row_ids"], query_event["returned_row_ids"])
        self.assertEqual(projected["atom_provenance_by_row"], query_event["atom_provenance_by_row"])

    def test_trace_validator_rejects_claimed_physical_triple_row_ids(self):
        result, _, _ = _run({"status": "ok", "rows": [_answer_row("m.w1", literal("1", XSD_INTEGER))]})
        trace = _validated_trace(result)
        query = next(event for event in trace._events if event["event_type"] == "query_completed")
        query["atom_provenance_by_row"][0]["atom_sources"][0]["physical_triple_observed"] = True
        self.assertIn("event_2_atom_provenance_invalid", trace.validate())

    def test_executor_defensively_deduplicates_adapter_solution_mappings(self):
        row = {
            "answer": BindingValue.uri("m.alice"),
            "witness": BindingValue.uri("m.w1"),
            "score": BindingValue.literal("1", datatype=XSD_INTEGER),
        }
        result = RelationalExecutor(
            _DuplicateMappingAdapter(row),
            execution_id="duplicate-adapter-mapping",
            conjunction_pushdown=True,
        ).execute(_plan(_atoms()))
        query = next(event for event in result.events if event["event_type"] == "query_completed")
        self.assertEqual(result.state, CompletenessState.COMPLETE)
        self.assertEqual(len(result.rows), 1)
        self.assertEqual(query["returned_row_count"], 1)
        self.assertEqual(query["captured_row_count"], 1)
        self.assertEqual(query["dispatch_evidence"]["adapter_response_row_count"], 2)
        self.assertEqual(query["dispatch_evidence"]["distinct_solution_row_count"], 1)
        self.assertEqual(_validated_trace(result).validate(), [])

    def test_complete_empty_result_is_distinct_from_incomplete_or_failed(self):
        result, adapter, transport = _run({"status": "ok", "rows": []})
        self.assertEqual(result.state, CompletenessState.COMPLETE)
        self.assertEqual(result.rows, ())
        self.assertEqual(result.emitted_ids, ())
        self.assertEqual(len(transport.queries), 1)
        query_event = next(event for event in result.events if event["event_type"] == "query_completed")
        self.assertEqual(query_event["returned_row_count"], 0)
        self.assertEqual(query_event["captured_row_count"], 0)
        self.assertEqual(adapter.calls[0]["dispatch_outcome"], "response_complete")
        self.assertEqual(_validated_trace(result).validate(), [])

    def test_truncated_multi_witness_result_suppresses_partial_answers(self):
        result, adapter, transport = _run(
            {
                "status": "ok",
                "rows": [
                    _answer_row("m.w1", literal("1", XSD_INTEGER)),
                    _answer_row("m.w2", literal("2", XSD_INTEGER)),
                ],
            },
            row_limit=1,
        )
        self.assertEqual(result.state, CompletenessState.TRUNCATED)
        self.assertEqual(len(result.rows), 1)
        self.assertEqual(result.emitted_ids, ())
        self.assertEqual(len(transport.queries), 1)
        self.assertIn("LIMIT 2", transport.queries[0])
        self.assertEqual(adapter.calls[0]["dispatch_outcome"], "response_rejected")
        self.assertEqual(_validated_trace(result).validate(), [])

    def test_wrong_typed_binding_is_rejected_before_answer_emission(self):
        result, adapter, transport = _run(
            {"status": "ok", "rows": [_answer_row("m.w1", uri("m.not_a_literal"))]}
        )
        self.assertEqual(result.state, CompletenessState.FAILED)
        self.assertEqual(result.emitted_ids, ())
        self.assertEqual(adapter.calls[0]["dispatch_outcome"], "response_rejected")
        self.assertEqual(len(transport.queries), 1)


if __name__ == "__main__":
    unittest.main()
