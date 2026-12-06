"""Offline tests for KGBackend atom-query rendering and result parsing."""

from __future__ import annotations

import unittest

from relational.bindings import BindingValue, CompletenessState, ValueKind
from relational.executor import RelationalExecutor
from relational.plan import And, Direction, RelationAtom, RelationalPlan, Variable, relation_atom_key
from relational.sparql_adapter import (
    RelationalSparqlAdapter,
    SparqlDispatchDenied,
    SparqlStatisticsUnavailable,
)


FREEBASE_NS = "http://rdf.freebase.com/ns/"
XSD_INTEGER = "http://www.w3.org/2001/XMLSchema#integer"
XSD_STRING = "http://www.w3.org/2001/XMLSchema#string"


class FakeFreebaseBackend:
    """Structural KGBackend fake with no client or network implementation."""

    def __init__(self):
        self.metadata_responses = []
        self.executed_queries: list[str] = []

    def format_entity_node(self, entity_id: str) -> str:
        if entity_id.startswith("ns:"):
            return entity_id
        return f"ns:{entity_id}"

    def format_relation_node(self, relation_id: str) -> str:
        if relation_id.startswith("ns:"):
            return relation_id
        return f"ns:{relation_id}"

    def normalize_uri(self, value: str) -> str:
        return value.removeprefix(FREEBASE_NS)

    def execute_sparql_with_meta(self, sparql_txt: str):
        self.executed_queries.append(sparql_txt)
        response = self.metadata_responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class QueueTransport:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.queries: list[str] = []

    def __call__(self, query: str):
        self.queries.append(query)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def uri_binding(value: str) -> dict[str, str]:
    return {"type": "uri", "value": f"{FREEBASE_NS}{value}"}


def literal_binding(
    value: str,
    *,
    datatype: str | None = None,
    language: str | None = None,
) -> dict[str, str]:
    binding = {"type": "literal", "value": value}
    if datatype is not None:
        binding["datatype"] = datatype
    if language is not None:
        binding["xml:lang"] = language
    return binding


class RelationalSparqlAdapterTests(unittest.TestCase):
    def setUp(self):
        self.backend = FakeFreebaseBackend()

    def test_renders_forward_reverse_and_typed_constant_atoms(self):
        transport = QueueTransport({"status": "ok", "rows": []})
        adapter = RelationalSparqlAdapter(self.backend, query_executor=transport, row_limit=10)

        forward = adapter.render_query(RelationAtom(
            BindingValue.uri("m.root"), "people.person.parents", Variable("answer", ValueKind.URI),
        ))
        reverse = adapter.render_query(RelationAtom(
            BindingValue.uri("m.root"), "people.person.parents", Variable("answer"),
            direction=Direction.REVERSE,
        ))
        typed = adapter.render_query(RelationAtom(
            Variable("answer"), "people.person.rank",
            BindingValue.literal("7\"\n", datatype=XSD_INTEGER),
        ))

        self.assertIn("ns:m.root ns:people.person.parents ?answer .", forward)
        self.assertIn("?answer ns:people.person.parents ns:m.root .", reverse)
        prefixed = adapter.render_query(RelationAtom(
            BindingValue.uri("m.root"), "ns:people.person.parents", Variable("answer"),
        ))
        self.assertIn("ns:m.root ns:people.person.parents ?answer .", prefixed)
        self.assertIn('"7\\\"\\n"^^<http://www.w3.org/2001/XMLSchema#integer>', typed)
        self.assertIn("SELECT DISTINCT ?answer", forward)
        self.assertIn("ORDER BY ?answer", forward)
        self.assertTrue(forward.endswith("LIMIT 11"))

    def test_conjunction_query_preserves_shared_typed_variables_and_direction(self):
        transport = QueueTransport({
            "status": "ok",
            "rows": [{
                "answer": uri_binding("m.alice"),
                "organization": uri_binding("m.acme"),
                "score": literal_binding("7", datatype=XSD_INTEGER),
            }],
        })
        adapter = RelationalSparqlAdapter(self.backend, query_executor=transport)
        atoms = (
            RelationAtom(
                Variable("answer", ValueKind.URI),
                "people.person.employer",
                Variable("organization", ValueKind.URI),
            ),
            RelationAtom(
                Variable("answer", ValueKind.URI),
                "people.person.score",
                Variable("score", ValueKind.LITERAL),
            ),
            RelationAtom(
                BindingValue.uri("m.us"),
                "people.person.nationality",
                Variable("answer", ValueKind.URI),
                direction=Direction.REVERSE,
            ),
        )

        query = adapter.render_conjunction_query(
            atoms,
            binding_rows=({
                "answer": BindingValue.uri("m.alice"),
                "organization": BindingValue.uri("m.acme"),
            },),
            binding_variables=("answer", "organization"),
        )
        self.assertIn("VALUES (?answer ?organization)", query)
        self.assertIn("?answer ns:people.person.employer ?organization .", query)
        self.assertIn("?answer ns:people.person.score ?score .", query)
        self.assertIn("?answer ns:people.person.nationality ns:m.us .", query)
        self.assertIn("SELECT DISTINCT ?answer ?organization ?score", query)

        response = adapter.query_conjunction(
            atoms,
            query_id="q-conjunction",
            binding_rows=({
                "answer": BindingValue.uri("m.alice"),
                "organization": BindingValue.uri("m.acme"),
            },),
            binding_variables=("answer", "organization"),
        )
        self.assertEqual(response.state, CompletenessState.COMPLETE)
        self.assertEqual(response.rows[0]["score"], BindingValue.literal("7", datatype=XSD_INTEGER))
        self.assertEqual(len(transport.queries), 1)
        self.assertEqual(adapter.calls[0]["atom_count"], "3")
        self.assertEqual(adapter.calls[0]["direction"], "conjunction")

    def test_conjunction_limits_and_incomplete_responses_fail_closed(self):
        first = RelationAtom(Variable("answer"), "people.person.flag", BindingValue.uri("m.yes"))
        second = RelationAtom(Variable("answer"), "people.person.profession", BindingValue.uri("m.actor"))
        rows = (
            {"answer": BindingValue.uri("m.a")},
            {"answer": BindingValue.uri("m.b")},
        )
        limited_cases = (
            ({"max_conjunction_atoms": 1}, (first, second), rows, "CONJUNCTION_ATOM_LIMIT_EXCEEDED"),
            ({"max_conjunction_input_rows": 1}, (first, second), rows, "CONJUNCTION_VALUES_LIMIT_EXCEEDED"),
            ({"max_conjunction_query_bytes": 1}, (first, second), rows[:1], "CONJUNCTION_QUERY_BYTES_LIMIT_EXCEEDED"),
        )
        for options, atoms, binding_rows, failure_code in limited_cases:
            with self.subTest(failure_code=failure_code):
                transport = QueueTransport()
                adapter = RelationalSparqlAdapter(
                    self.backend,
                    query_executor=transport,
                    **options,
                )
                response = adapter.query_conjunction(
                    atoms,
                    query_id="q-conjunction-limited",
                    binding_rows=binding_rows,
                    binding_variables=("answer",),
                )
                self.assertEqual(response.state, CompletenessState.FAILED)
                self.assertEqual(response.failure_code, failure_code)
                self.assertEqual(transport.queries, [])
                self.assertEqual(adapter.calls[-1]["transport_executed"], "false")

        partial = RelationalSparqlAdapter(
            self.backend,
            query_executor=QueueTransport({"status": "partial", "rows": []}),
        )
        response = partial.query_conjunction((first, second), query_id="q-conjunction-partial")
        self.assertEqual(response.state, CompletenessState.PARTIAL)
        self.assertEqual(partial.calls[-1]["dispatch_outcome"], "response_rejected")

    def test_parses_typed_rows_deduplicates_and_sorts_stably(self):
        transport = QueueTransport({
            "status": "ok",
            "timed_out": False,
            "rows": [
                {"answer": uri_binding("m.z")},
                {"answer": literal_binding("7", datatype=XSD_STRING)},
                {"answer": uri_binding("m.a")},
                {"answer": {"type": "typed-literal", "value": "7", "datatype": XSD_INTEGER}},
                {"answer": literal_binding("Seven", language="en")},
                {"answer": uri_binding("m.a")},
            ],
        })
        adapter = RelationalSparqlAdapter(self.backend, query_executor=transport, row_limit=6)
        result = adapter.query(
            RelationAtom(Variable("answer"), "people.person.value", BindingValue.uri("m.target")),
            query_id="q-typed",
        )

        self.assertEqual(result.state, CompletenessState.COMPLETE)
        self.assertEqual(result.reported_row_count, 5)
        values = [row["answer"] for row in result.rows]
        self.assertEqual(len(values), 5)
        self.assertEqual([value.kind for value in values].count(ValueKind.URI), 2)
        self.assertIn(BindingValue.literal("7", datatype=XSD_INTEGER), values)
        self.assertIn(BindingValue.literal("7", datatype=XSD_STRING), values)
        self.assertIn(BindingValue.literal("Seven", language="en"), values)
        self.assertEqual(result.dispatch_evidence["transport_response_row_count"], 6)
        self.assertEqual(result.dispatch_evidence["parsed_distinct_mapping_count"], 5)
        self.assertEqual(result.dispatch_evidence["query_bytes"], len(transport.queries[0].encode("utf-8")))
        self.assertEqual(
            [value.value for value in values if value.kind == ValueKind.URI],
            ["m.a", "m.z"],
        )

    def test_one_row_lookahead_marks_capped_result_truncated(self):
        transport = QueueTransport({
            "status": "ok",
            "rows": [{"answer": uri_binding(f"m.{letter}")} for letter in "abc"],
        })
        adapter = RelationalSparqlAdapter(self.backend, query_executor=transport, row_limit=2)
        result = adapter.query(
            RelationAtom(Variable("answer"), "people.person.child", BindingValue.uri("m.root")),
            query_id="q-capped",
        )

        self.assertEqual(result.state, CompletenessState.TRUNCATED)
        self.assertEqual(result.row_limit, 2)
        self.assertEqual(result.reported_row_count, 3)
        self.assertEqual(len(result.rows), 2)
        self.assertTrue(transport.queries[0].endswith("LIMIT 3"))

    def test_lookahead_row_still_marks_truncated_when_normalization_deduplicates_it(self):
        transport = QueueTransport({
            "status": "ok",
            "rows": [
                {"answer": uri_binding("m.a")},
                {"answer": uri_binding("m.b")},
                {"answer": uri_binding("m.b")},
            ],
        })
        adapter = RelationalSparqlAdapter(self.backend, query_executor=transport, row_limit=2)
        result = adapter.query(
            RelationAtom(Variable("answer"), "people.person.child", BindingValue.uri("m.root")),
            query_id="q-duplicate-lookahead",
        )

        self.assertEqual(result.state, CompletenessState.TRUNCATED)
        self.assertEqual(result.reported_row_count, 3)
        self.assertEqual(len(result.rows), 2)

    def test_complete_page_at_cap_is_complete_when_lookahead_is_empty(self):
        transport = QueueTransport({
            "status": "ok",
            "rows": [{"answer": uri_binding("m.a")}, {"answer": uri_binding("m.b")}],
        })
        adapter = RelationalSparqlAdapter(self.backend, query_executor=transport, row_limit=2)
        result = adapter.query(
            RelationAtom(Variable("answer"), "people.person.child", BindingValue.uri("m.root")),
            query_id="q-exact-cap",
        )

        self.assertEqual(result.state, CompletenessState.COMPLETE)
        self.assertEqual(result.reported_row_count, 2)
        self.assertEqual(len(result.rows), 2)

    def test_constant_only_atom_returns_one_empty_binding_row(self):
        transport = QueueTransport({
            "status": "ok",
            "rows": [
                {"__match": literal_binding("1", datatype=XSD_INTEGER)},
                {"__match": literal_binding("1", datatype=XSD_INTEGER)},
            ],
        })
        adapter = RelationalSparqlAdapter(self.backend, query_executor=transport, row_limit=5)
        result = adapter.query(
            RelationAtom(BindingValue.uri("m.subject"), "people.person.parent", BindingValue.uri("m.object")),
            query_id="q-boolean",
        )

        self.assertIn("SELECT DISTINCT (1 AS ?__match)", transport.queries[0])
        self.assertEqual(result.state, CompletenessState.COMPLETE)
        self.assertEqual(result.reported_row_count, 1)
        self.assertEqual(result.rows, ({},))

    def test_timeout_failure_unknown_missing_and_malformed_metadata_are_incomplete(self):
        atom = RelationAtom(Variable("answer"), "people.person.child", BindingValue.uri("m.root"))
        responses = (
            ({"status": "ok", "timed_out": True, "rows": []}, CompletenessState.TIMEOUT),
            ({"status": "partial", "rows": []}, CompletenessState.PARTIAL),
            ({"status": "error", "rows": []}, CompletenessState.FAILED),
            ({"status": "new-status", "rows": []}, CompletenessState.UNKNOWN),
            (None, CompletenessState.MISSING),
            ({"status": "ok"}, CompletenessState.FAILED),
            ({"status": "timeout"}, CompletenessState.TIMEOUT),
            ({"status": "error"}, CompletenessState.FAILED),
        )
        for index, (response, expected) in enumerate(responses):
            with self.subTest(index=index):
                adapter = RelationalSparqlAdapter(
                    self.backend,
                    query_executor=QueueTransport(response),
                )
                result = adapter.query(atom, query_id=f"q-status-{index}")
                self.assertEqual(result.state, expected)

        timeout_adapter = RelationalSparqlAdapter(self.backend, query_executor=QueueTransport(TimeoutError()))
        self.assertEqual(timeout_adapter.query(atom, query_id="q-timeout").state, CompletenessState.TIMEOUT)
        failed_adapter = RelationalSparqlAdapter(self.backend, query_executor=QueueTransport(RuntimeError("offline")))
        self.assertEqual(failed_adapter.query(atom, query_id="q-failed").state, CompletenessState.FAILED)

    def test_malformed_binding_and_wrong_expected_kind_fail_closed(self):
        atom = RelationAtom(Variable("answer", ValueKind.URI), "people.person.child", BindingValue.uri("m.root"))
        malformed = RelationalSparqlAdapter(
            self.backend,
            query_executor=QueueTransport({"status": "ok", "rows": [{"answer": {"type": "bnode", "value": "b1"}}]}),
        ).query(atom, query_id="q-bnode")
        wrong_kind = RelationalSparqlAdapter(
            self.backend,
            query_executor=QueueTransport({"status": "ok", "rows": [{"answer": literal_binding("x")}]}),
        ).query(atom, query_id="q-wrong-kind")

        self.assertEqual(malformed.state, CompletenessState.FAILED)
        self.assertEqual(wrong_kind.state, CompletenessState.FAILED)
        self.assertEqual(malformed.failure_code, "SPARQLRESULTERROR")

    def test_executor_suppresses_answers_from_a_truncated_sparql_page(self):
        transport = QueueTransport({
            "status": "ok",
            "rows": [{"answer": uri_binding("m.a")}, {"answer": uri_binding("m.b")}],
        })
        adapter = RelationalSparqlAdapter(self.backend, query_executor=transport, row_limit=1)
        answer = Variable("answer", ValueKind.URI)
        plan = RelationalPlan(
            RelationAtom(BindingValue.uri("m.root"), "people.person.child", answer),
            answer,
        )

        result = RelationalExecutor(adapter, execution_id="mock-sparql-capped").execute(plan)

        self.assertEqual(result.state, CompletenessState.TRUNCATED)
        self.assertEqual(result.observed_answers[0].value, BindingValue.uri("m.a"))
        self.assertEqual(result.emitted_answers, ())

    def test_invalid_relation_rendering_fails_without_calling_transport(self):
        transport = QueueTransport({"status": "ok", "rows": []})
        adapter = RelationalSparqlAdapter(self.backend, query_executor=transport)
        result = adapter.query(
            RelationAtom(Variable("answer"), "rel} SERVICE <http://evil>", BindingValue.uri("m.root")),
            query_id="q-injection",
        )

        self.assertEqual(result.state, CompletenessState.FAILED)
        self.assertEqual(transport.queries, [])

    def test_executor_runs_end_to_end_through_mock_sparql_transport(self):
        def transport(query: str):
            if "ns:people.person.child" in query:
                rows = [
                    {"answer": uri_binding("m.alice")},
                    {"answer": uri_binding("m.bob")},
                ]
            elif "ns:people.person.rank" in query:
                rows = [{"answer": uri_binding("m.alice")}]
            else:
                self.fail(f"unexpected relation in query: {query}")
            return {"status": "ok", "timed_out": False, "rows": rows}

        adapter = RelationalSparqlAdapter(self.backend, query_executor=transport)
        answer = Variable("answer", ValueKind.URI)
        plan = RelationalPlan(
            And(
                RelationAtom(BindingValue.uri("m.root"), "people.person.child", answer),
                RelationAtom(answer, "people.person.rank", BindingValue.uri("m.approved")),
            ),
            answer,
        )
        result = RelationalExecutor(adapter, execution_id="mock-sparql-e2e").execute(plan)

        self.assertEqual(result.state, CompletenessState.COMPLETE)
        self.assertEqual(result.emitted_ids, ("m.alice",))
        query_events = [event for event in result.events if event["event_type"] == "query_completed"]
        self.assertEqual(len(query_events), 2)
        self.assertTrue(all(event["completeness"]["state"] == "complete" for event in query_events))
        self.assertEqual(
            set(result.rows[0].source_query_ids),
            {event["query_id"] for event in query_events},
        )

    def test_default_transport_delegates_to_backend_metadata_contract(self):
        self.backend.metadata_responses.append({"status": "ok", "rows": [{"answer": uri_binding("m.a")} ]})
        adapter = RelationalSparqlAdapter(self.backend, row_limit=5)
        result = adapter.query(
            RelationAtom(Variable("answer", ValueKind.URI), "people.person.child", BindingValue.uri("m.root")),
            query_id="q-backend-contract",
        )

        self.assertEqual(result.state, CompletenessState.COMPLETE)
        self.assertEqual(result.rows[0]["answer"], BindingValue.uri("m.a"))
        self.assertEqual(len(self.backend.executed_queries), 1)

    def test_custom_prefixes_are_declared_and_rendered_as_qnames(self):
        class ExampleBackend(FakeFreebaseBackend):
            def format_entity_node(self, entity_id: str) -> str:
                return f"ex:{entity_id}"

            def format_relation_node(self, relation_id: str) -> str:
                return f"ex:{relation_id}"

        adapter = RelationalSparqlAdapter(
            ExampleBackend(),
            query_executor=QueueTransport({"status": "ok", "rows": []}),
            prefixes={"ex": "https://example.org/"},
        )
        query = adapter.render_query(RelationAtom(
            BindingValue.uri("root"), "relatedTo", Variable("answer"),
        ))

        self.assertIn("PREFIX ex: <https://example.org/>", query)
        self.assertIn("ex:root ex:relatedTo ?answer .", query)

    def test_wikidata_qnames_use_declared_backend_prefixes(self):
        class FakeWikidataBackend:
            def format_entity_node(self, entity_id: str) -> str:
                return entity_id if entity_id.startswith("wd:") else f"wd:{entity_id}"

            def format_relation_node(self, relation_id: str) -> str:
                return relation_id if relation_id.startswith("wdt:") else f"wdt:{relation_id}"

            def normalize_uri(self, value: str) -> str:
                return value.removeprefix("http://www.wikidata.org/entity/")

            def execute_sparql_with_meta(self, sparql_txt: str):
                raise AssertionError("the test must inject its transport")

        adapter = RelationalSparqlAdapter(
            FakeWikidataBackend(),
            query_executor=QueueTransport({"status": "ok", "rows": []}),
        )
        query = adapter.render_query(RelationAtom(
            BindingValue.uri("Q42"), "P31", Variable("answer", ValueKind.URI),
        ))

        self.assertIn("PREFIX wd: <http://www.wikidata.org/entity/>", query)
        self.assertIn("PREFIX wdt: <http://www.wikidata.org/prop/direct/>", query)
        self.assertIn("wd:Q42 wdt:P31 ?answer .", query)

    def test_typed_values_query_preserves_uri_and_literal_identity(self):
        transport = QueueTransport({
            "status": "ok",
            "rows": [
                {
                    "answer": uri_binding("m.a"),
                    "score": literal_binding("7", datatype=XSD_INTEGER),
                },
                {
                    "answer": uri_binding("m.b"),
                    "score": literal_binding("7", datatype=XSD_STRING),
                },
            ],
        })
        adapter = RelationalSparqlAdapter(self.backend, query_executor=transport)
        atom = RelationAtom(
            Variable("answer", ValueKind.URI),
            "people.person.score",
            Variable("score", ValueKind.LITERAL),
        )
        binding_rows = (
            {
                "answer": BindingValue.uri("m.b"),
                "score": BindingValue.literal("7", datatype=XSD_STRING),
            },
            {
                "answer": BindingValue.uri("m.a"),
                "score": BindingValue.literal("7", datatype=XSD_INTEGER),
            },
            {
                "answer": BindingValue.uri("m.a"),
                "score": BindingValue.literal("7", datatype=XSD_INTEGER),
            },
        )

        query = adapter.render_query(
            atom,
            binding_rows=binding_rows,
            binding_variables=("score", "answer"),
        )
        self.assertIn("VALUES (?answer ?score)", query)
        self.assertIn('(ns:m.a "7"^^<http://www.w3.org/2001/XMLSchema#integer>)', query)
        self.assertIn('(ns:m.b "7"^^<http://www.w3.org/2001/XMLSchema#string>)', query)

        result = adapter.query_bound(
            atom,
            binding_rows=binding_rows,
            binding_variables=("score", "answer"),
            query_id="q-values-typed",
        )
        self.assertEqual(result.state, CompletenessState.COMPLETE)
        self.assertEqual(len(result.rows), 2)
        self.assertIn(BindingValue.literal("7", datatype=XSD_INTEGER), [row["score"] for row in result.rows])
        self.assertIn(BindingValue.literal("7", datatype=XSD_STRING), [row["score"] for row in result.rows])
        self.assertEqual(adapter.calls[0]["binding_row_count"], "2")
        self.assertEqual(len(transport.queries), 1)

    def test_empty_values_short_circuits_without_transport_and_oversized_values_fail_closed(self):
        transport = QueueTransport({"status": "ok", "rows": []})
        atom = RelationAtom(
            Variable("answer", ValueKind.URI),
            "people.person.child",
            BindingValue.uri("m.root"),
        )
        adapter = RelationalSparqlAdapter(self.backend, query_executor=transport, max_values_rows=1)
        empty = adapter.query_bound(
            atom,
            binding_rows=(),
            binding_variables=("answer",),
            query_id="q-values-empty",
        )
        oversized = adapter.query_bound(
            atom,
            binding_rows=({"answer": BindingValue.uri("m.a")}, {"answer": BindingValue.uri("m.b")}),
            binding_variables=("answer",),
            query_id="q-values-oversized",
        )

        self.assertEqual(empty.state, CompletenessState.COMPLETE)
        self.assertEqual(empty.reported_row_count, 0)
        self.assertEqual(oversized.state, CompletenessState.FAILED)
        self.assertEqual(oversized.failure_code, "VALUES_LIMIT_EXCEEDED")
        self.assertEqual(transport.queries, [])

    def test_values_batch_limit_is_validated(self):
        with self.assertRaisesRegex(ValueError, "max_values_chunks"):
            RelationalSparqlAdapter(
                self.backend,
                query_executor=QueueTransport({"status": "ok", "rows": []}),
                max_values_chunks=17,
            )

    def test_bound_values_reject_undeclared_variables_and_wrong_expected_kind(self):
        transport = QueueTransport({"status": "ok", "rows": []})
        adapter = RelationalSparqlAdapter(self.backend, query_executor=transport)
        atom = RelationAtom(
            Variable("answer", ValueKind.URI),
            "people.person.child",
            BindingValue.uri("m.root"),
        )
        undeclared = adapter.query_bound(
            atom,
            binding_rows=({"other": BindingValue.uri("m.a")},),
            binding_variables=("other",),
            query_id="q-values-undeclared",
        )
        wrong_kind = adapter.query_bound(
            atom,
            binding_rows=({"answer": BindingValue.literal("m.a")},),
            binding_variables=("answer",),
            query_id="q-values-wrong-kind",
        )

        self.assertEqual(undeclared.state, CompletenessState.FAILED)
        self.assertEqual(wrong_kind.state, CompletenessState.FAILED)
        self.assertEqual(transport.queries, [])

    def test_bound_statistics_uses_typed_heterogeneous_values_and_counts_requests(self):
        transport = QueueTransport(
            {"status": "ok", "rows": [{"__count": literal_binding("2", datatype=XSD_INTEGER)}]},
            {"status": "success", "rows": [{"__count": literal_binding("1", datatype=XSD_INTEGER)}]},
        )
        adapter = RelationalSparqlAdapter(self.backend, query_executor=transport)
        score_atom = RelationAtom(
            Variable("answer", ValueKind.URI),
            "people.person.score",
            Variable("score", ValueKind.LITERAL),
        )
        flag_atom = RelationAtom(
            Variable("answer", ValueKind.URI),
            "people.person.flag",
            BindingValue.uri("m.yes"),
        )
        rows = (
            {
                "answer": BindingValue.uri("m.a"),
                "score": BindingValue.literal("7", datatype=XSD_INTEGER),
            },
            {
                "answer": BindingValue.uri("m.b"),
                "score": BindingValue.literal("8", datatype=XSD_INTEGER),
            },
        )

        result = adapter.statistics_for_bound_candidates(
            (score_atom, flag_atom),
            binding_rows=rows,
            binding_variables_by_atom={
                relation_atom_key(score_atom): ("answer", "score"),
                relation_atom_key(flag_atom): ("answer",),
            },
        )

        self.assertEqual(result[relation_atom_key(score_atom)].row_count, 2)
        self.assertEqual(result[relation_atom_key(flag_atom)].row_count, 1)
        self.assertIn("SELECT (COUNT(*) AS ?__count)", transport.queries[0])
        self.assertIn("SELECT DISTINCT ?answer ?score", transport.queries[0])
        self.assertIn("VALUES (?answer ?score)", transport.queries[0])
        self.assertIn('(ns:m.a "7"^^<http://www.w3.org/2001/XMLSchema#integer>)', transport.queries[0])
        self.assertIn("VALUES (?answer)", transport.queries[1])
        self.assertEqual(adapter.statistics_query_count, 2)
        self.assertEqual(len(adapter.statistics_calls), 2)
        self.assertEqual(adapter.calls, [])

    def test_bound_statistics_chunks_within_limits_and_sums_complete_counts(self):
        transport = QueueTransport(
            {"status": "ok", "rows": [{"__count": literal_binding("2", datatype=XSD_INTEGER)}]},
            {"status": "ok", "rows": [{"__count": literal_binding("3", datatype=XSD_INTEGER)}]},
        )
        adapter = RelationalSparqlAdapter(
            self.backend,
            query_executor=transport,
            max_values_rows=1,
            max_values_chunks=2,
            max_statistics_queries_per_batch=2,
        )
        atom = RelationAtom(
            Variable("answer", ValueKind.URI),
            "people.person.flag",
            BindingValue.uri("m.yes"),
        )
        result = adapter.statistics_for_bound_candidates(
            (atom,),
            binding_rows=({"answer": BindingValue.uri("m.a")}, {"answer": BindingValue.uri("m.b")}),
            binding_variables_by_atom={relation_atom_key(atom): ("answer",)},
        )

        self.assertEqual(result[relation_atom_key(atom)].row_count, 5)
        self.assertEqual(len(transport.queries), 2)
        self.assertTrue(all(query.count("VALUES") == 1 for query in transport.queries))
        self.assertEqual(adapter.statistics_query_count, 2)

    def test_batched_bound_statistics_combines_heterogeneous_candidates(self):
        transport = QueueTransport({
            "status": "ok",
            "rows": [
                {
                    "__cor_statistics_atom": literal_binding(
                        "0", datatype=XSD_STRING,
                    ),
                    "__cor_statistics_count": literal_binding("2", datatype=XSD_INTEGER),
                },
                {
                    "__cor_statistics_atom": literal_binding(
                        "1", datatype=XSD_STRING,
                    ),
                    "__cor_statistics_count": literal_binding("1", datatype=XSD_INTEGER),
                },
            ],
        })
        adapter = RelationalSparqlAdapter(
            self.backend,
            query_executor=transport,
            batch_statistics_queries=True,
        )
        score_atom = RelationAtom(
            Variable("answer", ValueKind.URI),
            "people.person.score",
            Variable("score", ValueKind.LITERAL),
        )
        flag_atom = RelationAtom(
            Variable("answer", ValueKind.URI),
            "people.person.flag",
            BindingValue.uri("m.yes"),
        )
        rows = (
            {
                "answer": BindingValue.uri("m.a"),
                "score": BindingValue.literal("7", datatype=XSD_INTEGER),
            },
            {
                "answer": BindingValue.uri("m.b"),
                "score": BindingValue.literal("8", datatype=XSD_INTEGER),
            },
        )

        result = adapter.statistics_for_bound_candidates(
            (score_atom, flag_atom),
            binding_rows=rows,
            binding_variables_by_atom={
                relation_atom_key(score_atom): ("answer", "score"),
                relation_atom_key(flag_atom): ("answer",),
            },
        )

        self.assertEqual(result[relation_atom_key(score_atom)].row_count, 2)
        self.assertEqual(result[relation_atom_key(flag_atom)].row_count, 1)
        self.assertEqual(len(transport.queries), 1)
        self.assertIn("UNION", transport.queries[0])
        self.assertIn("VALUES (?answer ?score)", transport.queries[0])
        self.assertIn("VALUES (?answer)", transport.queries[0])
        self.assertIn('BIND("0" AS ?__cor_statistics_atom)', transport.queries[0])
        self.assertIn('(ns:m.a "7"^^<http://www.w3.org/2001/XMLSchema#integer>)', transport.queries[0])
        self.assertEqual(adapter.statistics_query_count, 1)
        self.assertEqual(adapter.statistics_calls[0]["candidate_count"], "2")
        self.assertEqual(adapter.statistics_calls[0]["branch_count"], "2")

    def test_complete_batched_count_omits_zero_groups_as_exact_zero(self):
        transport = QueueTransport({
            "status": "ok",
            "rows": [{
                "__cor_statistics_atom": literal_binding("0", datatype=XSD_STRING),
                "__cor_statistics_count": literal_binding("1", datatype=XSD_INTEGER),
            }],
        })
        adapter = RelationalSparqlAdapter(
            self.backend,
            query_executor=transport,
            batch_statistics_queries=True,
        )
        first = RelationAtom(Variable("answer"), "people.person.flag", BindingValue.uri("m.yes"))
        second = RelationAtom(Variable("answer"), "people.person.profession", BindingValue.uri("m.actor"))
        result = adapter.statistics_for_bound_candidates(
            (first, second),
            binding_rows=({"answer": BindingValue.uri("m.a")},),
            binding_variables_by_atom={
                relation_atom_key(first): ("answer",),
                relation_atom_key(second): ("answer",),
            },
        )

        self.assertEqual(result[relation_atom_key(first)].row_count, 1)
        self.assertEqual(result[relation_atom_key(second)].row_count, 0)
        self.assertEqual(adapter.statistics_query_count, 1)

    def test_batched_statistics_are_bounded_and_fail_closed(self):
        first = RelationAtom(Variable("answer"), "people.person.flag", BindingValue.uri("m.yes"))
        second = RelationAtom(Variable("answer"), "people.person.profession", BindingValue.uri("m.actor"))
        args = {
            "atoms": (first, second),
            "binding_rows": ({"answer": BindingValue.uri("m.a")},),
            "binding_variables_by_atom": {
                relation_atom_key(first): ("answer",),
                relation_atom_key(second): ("answer",),
            },
        }
        limited = RelationalSparqlAdapter(
            self.backend,
            query_executor=QueueTransport(),
            batch_statistics_queries=True,
            max_statistics_branches_per_query=1,
        )
        with self.assertRaisesRegex(SparqlStatisticsUnavailable, "STATISTICS_BRANCH_LIMIT_EXCEEDED"):
            limited.statistics_for_bound_candidates(**args)
        self.assertEqual(limited.statistics_query_count, 0)

        values_limited = RelationalSparqlAdapter(
            self.backend,
            query_executor=QueueTransport(),
            batch_statistics_queries=True,
            max_statistics_values_rows_per_query=1,
        )
        with self.assertRaisesRegex(SparqlStatisticsUnavailable, "STATISTICS_VALUES_LIMIT_EXCEEDED"):
            values_limited.statistics_for_bound_candidates(**args)
        self.assertEqual(values_limited.statistics_query_count, 0)

        oversized = RelationalSparqlAdapter(
            self.backend,
            query_executor=QueueTransport(),
            batch_statistics_queries=True,
            max_statistics_query_bytes=1,
        )
        with self.assertRaisesRegex(
            SparqlStatisticsUnavailable,
            "STATISTICS_QUERY_BYTES_LIMIT_EXCEEDED",
        ):
            oversized.statistics_for_bound_candidates(**args)
        self.assertEqual(oversized.statistics_query_count, 0)

        partial = RelationalSparqlAdapter(
            self.backend,
            query_executor=QueueTransport({"status": "partial", "rows": []}),
            batch_statistics_queries=True,
        )
        with self.assertRaisesRegex(SparqlStatisticsUnavailable, "PARTIAL_RESPONSE"):
            partial.statistics_for_bound_candidates(**args)
        self.assertEqual(partial.statistics_query_count, 1)
        self.assertEqual(partial.statistics_calls[-1]["dispatch_outcome"], "response_rejected")

    def test_batched_statistics_rendering_errors_fail_closed_before_transport(self):
        transport = QueueTransport()
        adapter = RelationalSparqlAdapter(
            self.backend,
            query_executor=transport,
            batch_statistics_queries=True,
        )
        atom = RelationAtom(
            Variable("answer"),
            "rel} SERVICE <http://example.invalid>",
            BindingValue.uri("m.target"),
        )

        with self.assertRaisesRegex(SparqlStatisticsUnavailable, "SPARQLRENDERINGERROR"):
            adapter.statistics_for_bound_candidates(
                (atom,),
                binding_rows=({"answer": BindingValue.uri("m.a")},),
                binding_variables_by_atom={relation_atom_key(atom): ("answer",)},
            )

        self.assertEqual(transport.queries, [])
        self.assertEqual(adapter.statistics_query_count, 0)
        self.assertEqual(adapter.statistics_calls[-1]["failure_code"], "SPARQLRENDERINGERROR")
        self.assertEqual(adapter.statistics_calls[-1]["dispatch_outcome"], "denied_before_dispatch")

    def test_statistics_query_cap_and_empty_inputs_do_not_dispatch(self):
        transport = QueueTransport()
        adapter = RelationalSparqlAdapter(
            self.backend,
            query_executor=transport,
            max_statistics_queries_per_batch=1,
        )
        first = RelationAtom(Variable("answer"), "people.person.flag", BindingValue.uri("m.yes"))
        second = RelationAtom(Variable("answer"), "people.person.profession", BindingValue.uri("m.actor"))
        rows = ({"answer": BindingValue.uri("m.a")},)

        with self.assertRaisesRegex(SparqlStatisticsUnavailable, "STATISTICS_QUERY_LIMIT_EXCEEDED"):
            adapter.statistics_for_bound_candidates(
                (first, second),
                binding_rows=rows,
                binding_variables_by_atom={
                    relation_atom_key(first): ("answer",),
                    relation_atom_key(second): ("answer",),
                },
            )
        self.assertEqual(transport.queries, [])
        self.assertEqual(adapter.statistics_query_count, 0)
        self.assertEqual(adapter.statistics_calls[-1]["failure_code"], "STATISTICS_QUERY_LIMIT_EXCEEDED")

        empty = adapter.statistics_for_bound_candidates(
            (first,),
            binding_rows=(),
            binding_variables_by_atom={relation_atom_key(first): ("answer",)},
        )
        self.assertEqual(empty[relation_atom_key(first)].row_count, 0)
        self.assertEqual(transport.queries, [])

    def test_incomplete_or_malformed_count_response_never_becomes_an_estimate(self):
        atom = RelationAtom(Variable("answer", ValueKind.URI), "people.person.flag", BindingValue.uri("m.yes"))
        count_args = {
            "atoms": (atom,),
            "binding_rows": ({"answer": BindingValue.uri("m.a")},),
            "binding_variables_by_atom": {relation_atom_key(atom): ("answer",)},
        }
        cases = (
            ({"status": "partial", "rows": [{"__count": literal_binding("1", datatype=XSD_INTEGER)}]}, "PARTIAL_RESPONSE"),
            ({"status": "ok", "rows": [{"__count": literal_binding("1", datatype=XSD_STRING)}]}, "MALFORMED_COUNT_BINDING"),
        )
        for response, expected_code in cases:
            with self.subTest(expected_code=expected_code):
                transport = QueueTransport(response)
                adapter = RelationalSparqlAdapter(self.backend, query_executor=transport)
                with self.assertRaisesRegex(SparqlStatisticsUnavailable, expected_code):
                    adapter.statistics_for_bound_candidates(**count_args)
                self.assertEqual(adapter.statistics_calls[-1]["failure_code"], expected_code)
                self.assertEqual(adapter.statistics_calls[-1]["dispatch_outcome"], "response_rejected")
                self.assertEqual(adapter.statistics_query_count, 1)

    def test_count_dispatch_denial_never_returns_an_estimate(self):
        class DeniedTransport:
            def __call__(self, query):
                raise SparqlDispatchDenied("statistics request budget exhausted")

        atom = RelationAtom(
            Variable("answer", ValueKind.URI),
            "people.person.flag",
            BindingValue.uri("m.yes"),
        )
        adapter = RelationalSparqlAdapter(self.backend, query_executor=DeniedTransport())

        with self.assertRaisesRegex(SparqlStatisticsUnavailable, "REQUEST_BUDGET_DENIED"):
            adapter.statistics_for_bound_candidates(
                (atom,),
                binding_rows=({"answer": BindingValue.uri("m.a")},),
                binding_variables_by_atom={relation_atom_key(atom): ("answer",)},
            )

        self.assertEqual(adapter.statistics_query_count, 0)
        self.assertEqual(adapter.statistics_calls[-1]["transport_executed"], "false")
        self.assertEqual(adapter.statistics_calls[-1]["dispatch_outcome"], "denied_before_dispatch")


if __name__ == "__main__":
    unittest.main()
