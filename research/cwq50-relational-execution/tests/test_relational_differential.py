"""Deterministic differential checks for planned typed graph execution."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import random
import unittest

from diagnostics.trace_contract import TraceRecorder
from relational.bindings import BindingValue, CompletenessState, ValueKind
from relational.executor import RelationalExecutor
from relational.memory_adapter import InMemoryGraphAdapter, Triple
from relational.plan import And, Direction, PlanNode, RelationAtom, RelationalPlan, Variable
from relational.planner import optimize_conjunction
from relational.trace_adapter import append_execution_events


XSD_INTEGER = "http://www.w3.org/2001/XMLSchema#integer"
XSD_STRING = "http://www.w3.org/2001/XMLSchema#string"
ENTITIES = tuple(f"m.entity-{index}" for index in range(6))


def uri(value: str) -> BindingValue:
    return BindingValue.uri(value)


def _atoms(node: PlanNode) -> list[RelationAtom]:
    if isinstance(node, RelationAtom):
        return [node]
    if isinstance(node, And):
        return _atoms(node.left) + _atoms(node.right)
    raise AssertionError(f"oracle only accepts conjunctions, got {type(node).__name__}")


def _left_deep(atoms: list[RelationAtom]) -> PlanNode:
    node: PlanNode = atoms[0]
    for atom in atoms[1:]:
        node = And(node, atom)
    return node


def _fixture(shape: str, width: int, seed: int) -> tuple[RelationalPlan, tuple[Triple, ...]]:
    rng = random.Random(seed)
    triples: list[Triple] = []
    atoms: list[RelationAtom] = []

    if shape == "star":
        center = Variable("center", ValueKind.URI)
        for index in range(width):
            kind = ValueKind.LITERAL if (index + seed) % 2 else ValueKind.URI
            leaf = Variable(f"leaf{index}", kind)
            relation = f"rel.star-{index}"
            atoms.append(RelationAtom(center, relation, leaf))
            for entity in ENTITIES:
                if rng.random() < 0.72:
                    fanout = 1 + int(rng.random() < 0.32)
                    for _ in range(fanout):
                        if kind == ValueKind.URI:
                            value = uri(rng.choice(ENTITIES))
                        else:
                            if rng.random() < 0.5:
                                value = BindingValue.literal(
                                    str(rng.randrange(1, 5)), datatype=XSD_INTEGER
                                )
                            else:
                                value = BindingValue.literal(
                                    f"tag-{rng.randrange(3)}", datatype=XSD_STRING
                                )
                        triples.append(Triple(uri(entity), relation, value))
        if seed % 2 == 0:
            atoms.append(RelationAtom(center, "rel.anchor", uri("m.anchor")))
            for entity in ENTITIES:
                if rng.random() < 0.55:
                    triples.append(Triple(uri(entity), "rel.anchor", uri("m.anchor")))
        answer = center

    elif shape in {"chain", "triangle"}:
        if shape == "chain":
            variables = [Variable(f"node{index}", ValueKind.URI) for index in range(width + 1)]
            edges = [(variables[index], variables[index + 1]) for index in range(width)]
        else:
            variables = [Variable(name, ValueKind.URI) for name in ("a", "b", "c")]
            edges = [(variables[0], variables[1]), (variables[1], variables[2]), (variables[2], variables[0])]
        for index, (left, right) in enumerate(edges):
            relation = f"rel.{shape}-{index}"
            direction = Direction.REVERSE if (seed + index) % 3 == 0 else Direction.FORWARD
            atoms.append(RelationAtom(left, relation, right, direction))
            for left_id in ENTITIES:
                for right_id in ENTITIES:
                    if rng.random() < 0.34:
                        subject, object_value = (
                            (right_id, left_id) if direction == Direction.REVERSE else (left_id, right_id)
                        )
                        triples.append(Triple(uri(subject), relation, uri(object_value)))
        if seed % 2 == 0:
            atoms.append(RelationAtom(variables[0], "rel.anchor", uri("m.anchor")))
            for entity in ENTITIES:
                if rng.random() < 0.55:
                    triples.append(Triple(uri(entity), "rel.anchor", uri("m.anchor")))
        answer = variables[0]

    elif shape == "typed_bridge":
        person = Variable("person", ValueKind.URI)
        source = Variable("source", ValueKind.URI)
        label = Variable("label", ValueKind.LITERAL)
        atoms.extend((
            RelationAtom(person, "rel.label_a", label),
            RelationAtom(source, "rel.label_b", label),
        ))
        typed_labels = (
            BindingValue.literal("7", datatype=XSD_INTEGER),
            BindingValue.literal("7", datatype=XSD_STRING),
            BindingValue.literal("north", language="en"),
            BindingValue.literal("north", language="fr"),
        )
        for index, entity in enumerate(ENTITIES):
            if rng.random() < 0.8:
                triples.append(Triple(uri(entity), "rel.label_a", typed_labels[(index + seed) % 4]))
            if rng.random() < 0.8:
                triples.append(Triple(uri(f"m.source-{index}"), "rel.label_b", typed_labels[(index + seed // 2) % 4]))
        answer = person

    else:
        raise AssertionError(f"unknown fixture shape: {shape}")

    if triples and seed % 3 == 0:
        triples.append(triples[-1])  # the in-memory graph must collapse duplicate triples
    return RelationalPlan(_left_deep(atoms), answer), tuple(triples)


def _value_identity(value: BindingValue) -> tuple[str, str, str | None, str | None]:
    return (value.kind.value, value.value, value.datatype, value.language)


def _row_signature(row: dict[str, BindingValue]) -> tuple[tuple[str, tuple[str, str, str | None, str | None]], ...]:
    return tuple((name, _value_identity(value)) for name, value in sorted(row.items()))


def _exhaustive_rows(plan: RelationalPlan, triples: tuple[Triple, ...]) -> list[dict[str, BindingValue]]:
    """Reference evaluator: scan atoms then enumerate all compatible row tuples."""
    adapter = InMemoryGraphAdapter(triples)
    intermediate: list[dict[str, BindingValue]] = [{}]
    for index, atom in enumerate(_atoms(plan.root)):
        response = adapter.query(atom, query_id=f"oracle-{index}")
        if response.state != CompletenessState.COMPLETE:
            raise AssertionError("unbounded in-memory oracle query must be complete")
        joined: list[dict[str, BindingValue]] = []
        for prefix in intermediate:
            for suffix in response.rows:
                shared = set(prefix) & set(suffix)
                if all(prefix[name].identity_key == suffix[name].identity_key for name in shared):
                    joined.append({**prefix, **suffix})
        intermediate = joined
    return intermediate


def _typed_trace(plan: RelationalPlan, result, run_id: str) -> TraceRecorder:
    trace = TraceRecorder(
        dataset="synthetic_generated_fixture",
        question_id=f"fixture-{run_id}",
        cohort_hash="synthetic-generated-fixtures-v1",
        method="relational_executor",
        run_id=run_id,
        config_hash=plan.sha256,
        clock=lambda: datetime(2026, 12, 5, tzinfo=timezone.utc),
    )
    append_execution_events(result, trace)
    trace.record_accounting(
        llm_requests=0,
        sparql_attempts=0,
        retries=0,
        input_tokens=0,
        output_tokens=0,
        latency_ms=0.0,
        cost_usd=0.0,
        cost_source="synthetic_no_external_calls",
    )
    trace.finish(terminal_status="completed")
    return trace


class RelationalDifferentialTests(unittest.TestCase):
    def test_generated_graphs_match_exhaustive_oracle_before_and_after_planning(self):
        shapes = ("star", "chain", "triangle", "typed_bridge")
        for shape_index, shape in enumerate(shapes):
            for trial in range(4):
                seed = 1700 + shape_index * 100 + trial
                width = 2 + trial % 3
                with self.subTest(shape=shape, seed=seed):
                    plan, triples = _fixture(shape, width, seed)
                    stats_adapter = InMemoryGraphAdapter(triples)
                    atoms = _atoms(plan.root)
                    row_estimates = {}
                    distinct_counts = {}
                    for atom in atoms:
                        stats = stats_adapter.statistics_for(atom)
                        row_estimates[atom.relation_id] = stats.row_count
                        distinct_counts[atom.relation_id] = dict(stats.distinct_values_by_variable)
                    decision = optimize_conjunction(
                        plan,
                        row_estimates,
                        distinct_counts_by_relation_variable=distinct_counts,
                    )

                    oracle_rows = _exhaustive_rows(plan, triples)
                    oracle = Counter(_row_signature(row) for row in oracle_rows)
                    original = RelationalExecutor(InMemoryGraphAdapter(triples)).execute(plan)
                    optimized = RelationalExecutor(InMemoryGraphAdapter(triples)).execute(decision.plan)

                    self.assertEqual(original.state, CompletenessState.COMPLETE)
                    self.assertEqual(optimized.state, CompletenessState.COMPLETE)
                    self.assertEqual(Counter(_row_signature(row.bindings) for row in original.rows), oracle)
                    self.assertEqual(Counter(_row_signature(row.bindings) for row in optimized.rows), oracle)
                    expected_answers = {
                        row[plan.answer.name].value
                        for row in oracle_rows
                        if row[plan.answer.name].kind == ValueKind.URI
                    }
                    self.assertEqual(set(original.emitted_ids), expected_answers)
                    self.assertEqual(set(optimized.emitted_ids), expected_answers)
                    self.assertTrue(all(
                        len(row.source_query_ids) == len(atoms)
                        for row in optimized.rows
                    ))

                    for result, result_plan, suffix in (
                        (original, plan, "original"),
                        (optimized, decision.plan, "planned"),
                    ):
                        trace = _typed_trace(result_plan, result, f"{shape}-{seed}-{suffix}")
                        self.assertEqual(trace.validate(), [])
                        merge_events = [event for event in trace.events if event["event_type"] == "branch_merge"]
                        self.assertEqual(len(merge_events), len(atoms) - 1)
                        self.assertTrue(all(
                            event.get("elimination_evidence", {}).get("schema") == "relational-join-evidence.v1"
                            for event in merge_events
                        ))


if __name__ == "__main__":
    unittest.main()
