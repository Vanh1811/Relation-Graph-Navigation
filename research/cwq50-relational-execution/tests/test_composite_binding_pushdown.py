"""Differential multi-atom tests for composite typed SPARQL bindings."""

from __future__ import annotations

import json
import re
import unittest

from relational.bindings import BindingValue, CompletenessState, QueryResponse, ValueKind
from relational.executor import RelationalExecutor
from relational.plan import And, RelationAtom, RelationalPlan, Variable
from relational.sparql_adapter import RelationalSparqlAdapter


FREEBASE_NS = "http://rdf.freebase.com/ns/"
XSD_INTEGER = "http://www.w3.org/2001/XMLSchema#integer"
XSD_STRING = "http://www.w3.org/2001/XMLSchema#string"
_VALUES = re.compile(r"\bVALUES\s+\(([^)]*)\)\s*\{(.*?)\n\s*\}", re.DOTALL)
_VALUE_TERM = re.compile(
    r'ns:[^\s]+|"(?:\\.|[^"\\])*"(?:\^\^<[^>]+>|@[A-Za-z0-9-]+)?'
)
_LITERAL_TERM = re.compile(r'("(?:\\.|[^"\\])*")(?:\^\^<([^>]+)>|@([A-Za-z0-9-]+))?\Z')


class FixtureBackend:
    def format_entity_node(self, value: str) -> str:
        return value if value.startswith("ns:") else f"ns:{value}"

    def format_relation_node(self, value: str) -> str:
        return value if value.startswith("ns:") else f"ns:{value}"

    def normalize_uri(self, value: str) -> str:
        return value.removeprefix(FREEBASE_NS)


def _uri(value: str) -> BindingValue:
    return BindingValue.uri(value)


def _literal(value: str, datatype: str) -> BindingValue:
    return BindingValue.literal(value, datatype=datatype)


def _uri_json(value: str) -> dict[str, str]:
    return {"type": "uri", "value": f"{FREEBASE_NS}{value}"}


def _literal_json(value: str, datatype: str) -> dict[str, str]:
    return {"type": "literal", "value": value, "datatype": datatype}


def _binding_identity(binding: dict[str, str]) -> tuple[str, str, str | None, str | None]:
    if binding["type"] == "uri":
        return ("uri", binding["value"].removeprefix(FREEBASE_NS), None, None)
    return (
        "literal",
        binding["value"],
        binding.get("datatype"),
        binding.get("xml:lang"),
    )


def _value_identity(term: str) -> tuple[str, str, str | None, str | None]:
    if term.startswith("ns:"):
        return ("uri", term.removeprefix("ns:"), None, None)
    match = _LITERAL_TERM.fullmatch(term)
    if match is None:
        raise AssertionError(f"unsupported VALUES term in fixture: {term!r}")
    lexical = json.loads(match.group(1))
    return ("literal", lexical, match.group(2), match.group(3))


class CompositeFixtureTransport:
    """Evaluate the generated atom and VALUES clauses against fixed triples."""

    def __init__(self, *, malformed_approval: bool = False) -> None:
        self.malformed_approval = malformed_approval
        self.queries: list[str] = []
        self.returned_rows_by_relation: dict[str, int] = {}
        self.values_schemas: list[tuple[str, ...]] = []
        self.values_rows: list[
            tuple[
                tuple[str, ...],
                tuple[tuple[tuple[str, str, str | None, str | None], ...], ...],
            ]
        ] = []
        self.rows: dict[str, tuple[dict[str, dict[str, str]], ...]] = {
            "rel.path": (
                {"answer": _uri_json("m.a"), "path": _uri_json("m.p1")},
                {"answer": _uri_json("m.a"), "path": _uri_json("m.p2")},
                {"answer": _uri_json("m.b"), "path": _uri_json("m.p3")},
                {"answer": _uri_json("m.c"), "path": _uri_json("m.p4")},
            ),
            "rel.score": (
                {"answer": _uri_json("m.a"), "score": _literal_json("7", XSD_INTEGER)},
                {"answer": _uri_json("m.a"), "score": _literal_json("7", XSD_STRING)},
                {"answer": _uri_json("m.b"), "score": _literal_json("7", XSD_INTEGER)},
                {"answer": _uri_json("m.c"), "score": _literal_json("9", XSD_INTEGER)},
            ),
            "rel.approved_score": (
                {"answer": _uri_json("m.a"), "score": _literal_json("7", XSD_INTEGER)},
                # Same lexical value, different RDF datatype: must not join to m.b's score.
                {"answer": _uri_json("m.b"), "score": _literal_json("7", XSD_STRING)},
                {"answer": _uri_json("m.c"), "score": _literal_json("9", XSD_INTEGER)},
                # Unrelated positive match: present only in the unbound response.
                {"answer": _uri_json("m.no_path"), "score": _literal_json("7", XSD_INTEGER)},
            ),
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
            allowed = set()
            for raw_row in re.findall(r"\(([^()]*)\)", values_match.group(2)):
                terms = _VALUE_TERM.findall(raw_row)
                if len(terms) != len(variables):
                    raise AssertionError("fixture VALUES row schema mismatch")
                identities = tuple(_value_identity(term) for term in terms)
                allowed.add(identities)
            self.values_schemas.append(variables)
            self.values_rows.append((variables, tuple(sorted(allowed, key=repr))))
            rows = [
                row for row in rows
                if tuple(_binding_identity(row[name]) for name in variables) in allowed
            ]
        self.returned_rows_by_relation[relation] = len(rows)
        if relation == "rel.approved_score" and self.malformed_approval:
            malformed = dict(rows[0])
            malformed["answer"] = {"type": "bnode", "value": "b1"}
            return {"status": "ok", "rows": [malformed]}
        return {"status": "ok", "rows": rows}


def _plan() -> RelationalPlan:
    answer = Variable("answer", ValueKind.URI)
    path = Variable("path", ValueKind.URI)
    score = Variable("score", ValueKind.LITERAL)
    return RelationalPlan(
        And(
            And(
                RelationAtom(answer, "rel.path", path),
                RelationAtom(answer, "rel.score", score),
            ),
            RelationAtom(answer, "rel.approved_score", score),
        ),
        answer,
    )


def _row_signature(row) -> tuple[tuple[str, tuple[str, str, str | None, str | None]], ...]:
    return tuple((name, value.identity_key) for name, value in row.bindings.items())


def _provenance_by_row(result):
    return {
        _row_signature(row): (row.source_query_ids, row.source_row_ids)
        for row in result.rows
    }


class CompositeBindingPushdownTests(unittest.TestCase):
    def _execute(
        self,
        *,
        pushdown: bool,
        row_limit: int = 10,
        max_values_rows: int = 256,
        malformed: bool = False,
        truncate_terminal_bound: bool = False,
    ):
        transport = CompositeFixtureTransport(malformed_approval=malformed)
        adapter = RelationalSparqlAdapter(
            FixtureBackend(),
            query_executor=transport,
            row_limit=row_limit,
            max_values_rows=max_values_rows,
        )
        if truncate_terminal_bound:
            original_query_bound = adapter.query_bound

            def truncated_terminal(atom, **kwargs):
                response = original_query_bound(atom, **kwargs)
                if atom.relation_id == "rel.approved_score":
                    return QueryResponse(
                        rows=response.rows[:1],
                        state=CompletenessState.TRUNCATED,
                        reported_row_count=max(len(response.rows), 2),
                        row_limit=1,
                    )
                return response

            adapter.query_bound = truncated_terminal
        result = RelationalExecutor(
            adapter,
            execution_id="composite-typed-fixture",
            binding_pushdown=pushdown,
        ).execute(_plan())
        return result, adapter, transport

    def test_composite_literal_pushdown_matches_rows_and_preserves_multiplicity(self):
        pushed, _, pushed_transport = self._execute(pushdown=True)
        reference, _, reference_transport = self._execute(pushdown=False)

        self.assertEqual(pushed.state, CompletenessState.COMPLETE)
        self.assertEqual(pushed.emitted_ids, ("m.a", "m.c"))
        self.assertEqual(pushed.emitted_ids, reference.emitted_ids)
        self.assertEqual(len(pushed.rows), 3)
        self.assertEqual(
            [_row_signature(row) for row in pushed.rows],
            [_row_signature(row) for row in reference.rows],
        )
        self.assertEqual(_provenance_by_row(pushed), _provenance_by_row(reference))
        self.assertEqual(
            sorted((row.bindings["answer"].value, row.bindings["path"].value) for row in pushed.rows),
            [("m.a", "m.p1"), ("m.a", "m.p2"), ("m.c", "m.p4")],
        )
        self.assertEqual(pushed_transport.values_schemas, [("answer",), ("answer", "score")])
        composite_values = pushed_transport.values_rows[1][1]
        self.assertEqual(len(composite_values), 4)
        self.assertIn(("literal", "7", XSD_INTEGER, None), [row[1] for row in composite_values])
        self.assertIn(("literal", "7", XSD_STRING, None), [row[1] for row in composite_values])
        terminal_event = next(
            event for event in pushed.events
            if event["event_type"] == "query_completed" and event["relation_id"] == "rel.approved_score"
        )
        self.assertEqual(terminal_event["binding_pushdown"]["input_row_count"], 6)
        self.assertEqual(terminal_event["binding_pushdown"]["unique_binding_count"], 4)
        self.assertEqual(pushed_transport.returned_rows_by_relation["rel.approved_score"], 2)
        self.assertEqual(reference_transport.returned_rows_by_relation["rel.approved_score"], 4)
        self.assertEqual(len(pushed_transport.queries), 3)
        self.assertEqual(len(pushed_transport.queries), len(reference_transport.queries))

    def test_bound_cap_and_malformed_typed_result_fail_closed(self):
        capped, _, _ = self._execute(pushdown=True, truncate_terminal_bound=True)
        malformed, _, _ = self._execute(pushdown=True, malformed=True)

        self.assertEqual(capped.state, CompletenessState.TRUNCATED)
        self.assertEqual(capped.emitted_answers, ())
        cap_event = next(
            event for event in capped.events
            if event["event_type"] == "query_completed" and event["relation_id"] == "rel.approved_score"
        )
        self.assertTrue(cap_event["binding_pushdown"]["applied"])
        self.assertEqual(cap_event["completeness"]["state"], "truncated")
        self.assertEqual(malformed.state, CompletenessState.FAILED)
        self.assertEqual(malformed.emitted_answers, ())

    def test_composite_table_over_bound_uses_unbound_fallback_and_keeps_parity(self):
        result, _, transport = self._execute(pushdown=True, max_values_rows=3)

        self.assertEqual(result.state, CompletenessState.COMPLETE)
        self.assertEqual(result.emitted_ids, ("m.a", "m.c"))
        self.assertEqual(transport.values_schemas, [("answer",)])
        query_events = [event for event in result.events if event["event_type"] == "query_completed"]
        terminal = next(event for event in query_events if event["relation_id"] == "rel.approved_score")
        self.assertFalse(terminal["binding_pushdown"]["applied"])
        self.assertEqual(terminal["binding_pushdown"]["reason"], "values_row_limit_exceeded")
        self.assertEqual(transport.returned_rows_by_relation["rel.approved_score"], 4)


if __name__ == "__main__":
    unittest.main()
