"""Offline tests for query evaluation against a typed synthetic graph."""

from __future__ import annotations

import socket
import unittest
from unittest.mock import patch

from relational.bindings import BindingValue, CompletenessState, ValueKind
from relational.executor import RelationalExecutor
from relational.memory_adapter import InMemoryGraphAdapter, Triple
from relational.plan import And, Direction, Or, RelationAtom, RelationalPlan, Variable


def uri(value: str) -> BindingValue:
    return BindingValue.uri(value)


class InMemoryGraphAdapterTests(unittest.TestCase):
    def test_snapshot_hash_is_order_independent_and_tracks_mutations(self):
        triples = (
            Triple(uri("m.a"), "rel.edge", uri("m.b")),
            Triple(uri("m.b"), "rel.edge", uri("m.c")),
        )
        first = InMemoryGraphAdapter(triples)
        reordered = InMemoryGraphAdapter(reversed(triples))

        self.assertEqual(first.snapshot_sha256, reordered.snapshot_sha256)
        original = first.snapshot_sha256
        first.triples = (*first.triples, Triple(uri("m.c"), "rel.edge", uri("m.d")))
        self.assertNotEqual(first.snapshot_sha256, original)

    def test_forward_reverse_constants_and_literal_types_are_matched(self):
        integer = BindingValue.literal("7", datatype="http://www.w3.org/2001/XMLSchema#integer")
        string = BindingValue.literal("7", datatype="http://www.w3.org/2001/XMLSchema#string")
        adapter = InMemoryGraphAdapter((
            Triple(uri("m.a"), "rel.count", integer),
            Triple(uri("m.b"), "rel.count", string),
        ))

        forward = adapter.query(
            RelationAtom(Variable("entity", ValueKind.URI), "rel.count", Variable("count", ValueKind.LITERAL)),
            query_id="q-forward",
        )
        fixed = adapter.query(
            RelationAtom(uri("m.a"), "rel.count", integer),
            query_id="q-fixed",
        )
        reverse = adapter.query(
            RelationAtom(
                Variable("count", ValueKind.LITERAL), "rel.count", Variable("entity", ValueKind.URI),
                Direction.REVERSE,
            ),
            query_id="q-reverse",
        )

        self.assertEqual(forward.state, CompletenessState.COMPLETE)
        self.assertEqual([row["entity"].value for row in forward.rows], ["m.a", "m.b"])
        self.assertEqual([row["count"].datatype for row in forward.rows], [integer.datatype, string.datatype])
        self.assertEqual(len(fixed.rows), 1)
        self.assertEqual(dict(fixed.rows[0]), {})
        self.assertEqual([row["entity"].value for row in reverse.rows], ["m.a", "m.b"])
        self.assertEqual([row["count"].value for row in reverse.rows], ["7", "7"])

    def test_repeated_variable_requires_typed_self_loop(self):
        adapter = InMemoryGraphAdapter((
            Triple(uri("m.a"), "rel.edge", uri("m.a")),
            Triple(uri("m.a"), "rel.edge", uri("m.b")),
        ))
        response = adapter.query(
            RelationAtom(Variable("node", ValueKind.URI), "rel.edge", Variable("node", ValueKind.URI)),
            query_id="q-self-loop",
        )
        self.assertEqual(len(response.rows), 1)
        self.assertEqual(response.rows[0]["node"], uri("m.a"))

    def test_caps_return_deterministic_rows_and_exact_total_count(self):
        triples = [
            Triple(uri("m.c"), "rel.edge", uri("m.out")),
            Triple(uri("m.a"), "rel.edge", uri("m.out")),
            Triple(uri("m.b"), "rel.edge", uri("m.out")),
            Triple(uri("m.a"), "rel.edge", uri("m.out")),
        ]
        atom = RelationAtom(Variable("source", ValueKind.URI), "rel.edge", Variable("target", ValueKind.URI))

        first = InMemoryGraphAdapter(triples, row_limit=2).query(atom, query_id="q-cap")
        second = InMemoryGraphAdapter(reversed(triples), row_limit=2).query(atom, query_id="q-cap")

        self.assertEqual(first.state, CompletenessState.TRUNCATED)
        self.assertEqual(first.reported_row_count, 3)
        self.assertEqual(first.row_limit, 2)
        self.assertEqual(dict(InMemoryGraphAdapter(triples, row_limit=2).relation_row_counts), {"rel.edge": 3})
        self.assertEqual([row["source"].value for row in first.rows], ["m.a", "m.b"])
        self.assertEqual(first.rows, second.rows)

    def test_statistics_report_exact_uncapped_rows_and_typed_distinct_values(self):
        integer = BindingValue.literal("7", datatype="http://www.w3.org/2001/XMLSchema#integer")
        string = BindingValue.literal("7", datatype="http://www.w3.org/2001/XMLSchema#string")
        adapter = InMemoryGraphAdapter((
            Triple(uri("m.a"), "rel.value", integer),
            Triple(uri("m.b"), "rel.value", integer),
            Triple(uri("m.c"), "rel.value", string),
            Triple(uri("m.a"), "rel.value", integer),
        ), row_limit=1)
        atom = RelationAtom(
            Variable("entity", ValueKind.URI),
            "rel.value",
            Variable("value", ValueKind.LITERAL),
        )

        stats = adapter.statistics_for(atom)

        self.assertEqual(stats.row_count, 3)
        self.assertEqual(dict(stats.distinct_values_by_variable), {"entity": 3, "value": 2})
        self.assertEqual(dict(stats.value_frequencies_by_variable["entity"]), {
            uri("m.a"): 1,
            uri("m.b"): 1,
            uri("m.c"): 1,
        })
        self.assertEqual(dict(stats.value_frequencies_by_variable["value"]), {
            integer: 2,
            string: 1,
        })
        self.assertEqual(adapter.calls, [])
        with self.assertRaises(TypeError):
            stats.distinct_values_by_variable["entity"] = 0
        with self.assertRaises(TypeError):
            stats.value_frequencies_by_variable["value"][integer] = 4

    def test_large_value_domain_omits_frequency_histogram_without_truncating_ndv(self):
        triples = tuple(
            Triple(uri(f"m.freq-{index}"), "rel.frequency", uri(f"m.value-{index}"))
            for index in range(65)
        )
        atom = RelationAtom(
            Variable("source", ValueKind.URI),
            "rel.frequency",
            Variable("target", ValueKind.URI),
        )

        stats = InMemoryGraphAdapter(triples).statistics_for(atom)

        self.assertEqual(stats.row_count, 65)
        self.assertEqual(dict(stats.distinct_values_by_variable), {"source": 65, "target": 65})
        self.assertEqual(dict(stats.value_frequencies_by_variable), {})

    def test_complete_synthetic_graph_executes_and_and_trace_without_network(self):
        person = Variable("person", ValueKind.URI)
        occupation = Variable("occupation", ValueKind.URI)
        country = Variable("country", ValueKind.URI)
        plan = RelationalPlan(
            And(
                RelationAtom(person, "rel.profession", occupation),
                RelationAtom(person, "rel.nationality", country),
            ),
            person,
        )
        adapter = InMemoryGraphAdapter((
            Triple(uri("m.p1"), "rel.profession", uri("m.actor")),
            Triple(uri("m.p2"), "rel.profession", uri("m.actor")),
            Triple(uri("m.p1"), "rel.nationality", uri("m.us")),
            Triple(uri("m.p3"), "rel.nationality", uri("m.us")),
        ))

        with patch.object(socket.socket, "connect", side_effect=AssertionError("network access attempted")):
            result = RelationalExecutor(adapter, execution_id="memory-graph").execute(plan)

        self.assertEqual(result.state, CompletenessState.COMPLETE)
        self.assertEqual(result.emitted_ids, ("m.p1",))
        self.assertEqual(len(adapter.calls), 2)
        self.assertEqual(len(result.rows[0].source_row_ids), 2)

    def test_or_union_deduplicates_bindings_and_keeps_both_arm_lineages(self):
        answer = Variable("answer", ValueKind.URI)
        source = Variable("source", ValueKind.URI)
        plan = RelationalPlan(
            Or((
                RelationAtom(answer, "rel.primary", source),
                RelationAtom(answer, "rel.alias", source),
            )),
            answer,
        )
        adapter = InMemoryGraphAdapter((
            Triple(uri("m.a"), "rel.primary", uri("m.source")),
            Triple(uri("m.a"), "rel.alias", uri("m.source")),
        ))

        result = RelationalExecutor(adapter, execution_id="memory-or").execute(plan)

        self.assertEqual(result.emitted_ids, ("m.a",))
        self.assertEqual(len(result.rows), 1)
        self.assertEqual(len(result.rows[0].source_query_ids), 2)
        self.assertEqual(len(result.rows[0].source_row_ids), 2)

    def test_constructor_rejects_bad_triples_and_row_limits(self):
        with self.assertRaisesRegex(TypeError, "subject must be a URI"):
            Triple(BindingValue.literal("subject"), "rel.edge", uri("m.object"))
        with self.assertRaisesRegex(ValueError, "row_limit"):
            InMemoryGraphAdapter((), row_limit=-1)
        with self.assertRaisesRegex(TypeError, "Triple instances"):
            InMemoryGraphAdapter((object(),))


if __name__ == "__main__":
    unittest.main()
