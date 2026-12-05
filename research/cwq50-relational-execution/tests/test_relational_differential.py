"""Deterministic differential checks for planned typed graph execution."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import random
import unittest

from chain_of_relations.schema import Entity, Relation
from diagnostics.trace_contract import TraceRecorder
from integrations.cor_relational import compile_cor_path, execute_cor_constraints
from relational.bindings import BindingRow, BindingValue, CompletenessState, QueryResponse, ValueKind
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


def _seeded_path_case(
    directions: tuple[bool, ...], seed: int,
) -> tuple[Entity, tuple[Relation, ...], tuple[RelationAtom, ...], tuple[Triple, ...]]:
    """Build a mixed-direction CoR path plus URI and typed-literal filters."""
    rng = random.Random(seed)
    root = Entity(id="m.root", name="Root")
    nodes = (root.id, *ENTITIES)
    path_nodes = [root.id, *(rng.choice(ENTITIES) for _ in directions)]
    relation_chain = tuple(
        Relation(id=f"rel.seed-path-{index}", score=1.0, left=forward)
        for index, forward in enumerate(directions)
    )
    triples: list[Triple] = []
    for index, relation in enumerate(relation_chain):
        previous, following = path_nodes[index:index + 2]
        subject, object_id = (previous, following) if relation.left else (following, previous)
        triples.append(Triple(uri(subject), relation.id, uri(object_id)))
        for _ in range(9):
            if rng.random() < 0.34:
                triples.append(Triple(
                    uri(rng.choice(nodes)),
                    relation.id,
                    uri(rng.choice(ENTITIES)),
                ))

    answer = Variable("answer", ValueKind.URI)
    rank_seven = BindingValue.literal("7", datatype=XSD_INTEGER)
    ranks = (
        rank_seven,
        BindingValue.literal("7", datatype=XSD_STRING),
        BindingValue.literal("8", datatype=XSD_INTEGER),
    )
    for entity in ENTITIES:
        category = "m.allowed" if rng.random() < 0.55 else "m.rejected"
        triples.append(Triple(uri(entity), "rel.seed-category", uri(category)))
        triples.append(Triple(uri(entity), "rel.seed-rank", rng.choice(ranks)))
    terminal_id = path_nodes[-1]
    triples.extend((
        Triple(uri(terminal_id), "rel.seed-category", uri("m.allowed")),
        Triple(uri(terminal_id), "rel.seed-rank", rank_seven),
        triples[0],  # input duplicates must not create duplicate graph rows
    ))
    constraints = (
        RelationAtom(answer, "rel.seed-category", uri("m.allowed")),
        RelationAtom(answer, "rel.seed-rank", rank_seven),
    )
    return root, relation_chain, constraints, tuple(triples)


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

    def test_seeded_cor_execution_matches_full_path_oracle_for_every_direction_pattern(self):
        case_count = 0
        for depth in (1, 2, 3):
            for mask in range(1 << depth):
                directions = tuple(bool(mask & (1 << index)) for index in range(depth))
                seed = 8400 + depth * 100 + mask
                with self.subTest(depth=depth, directions=directions, seed=seed):
                    root, chain, constraints, triples = _seeded_path_case(directions, seed)
                    adapter = InMemoryGraphAdapter(triples)
                    path_execution = execute_cor_constraints(
                        root,
                        chain,
                        (),
                        adapter,
                        run_id=f"seed-oracle-prefix-{seed}",
                    )
                    seeded = execute_cor_constraints(
                        root,
                        chain,
                        constraints,
                        adapter,
                        run_id=f"seed-oracle-terminal-{seed}",
                        path_seed=path_execution.path_seed,
                    )
                    full_plan = compile_cor_path(root, chain, answer_constraints=constraints)
                    full_execution = RelationalExecutor(
                        InMemoryGraphAdapter(triples),
                        execution_id=f"seed-oracle-full-{seed}",
                    ).execute(full_plan)
                    oracle_rows = _exhaustive_rows(full_plan, triples)
                    expected = Counter(_row_signature(row) for row in oracle_rows)

                    self.assertEqual(path_execution.path_result.state, CompletenessState.COMPLETE)
                    self.assertEqual(seeded.constrained_result.state, CompletenessState.COMPLETE)
                    self.assertEqual(full_execution.state, CompletenessState.COMPLETE)
                    self.assertGreater(len(path_execution.path_result.rows), 0)
                    self.assertEqual(
                        Counter(_row_signature(row.bindings) for row in seeded.constrained_result.rows),
                        expected,
                    )
                    self.assertEqual(
                        Counter(_row_signature(row.bindings) for row in full_execution.rows),
                        expected,
                    )
                    self.assertEqual(
                        Counter(seeded.constrained_result.emitted_ids),
                        Counter(full_execution.emitted_ids),
                    )
                    self.assertEqual(len(adapter.calls), depth + len(constraints))
                    context = next(
                        event for event in seeded.trace.events
                        if event["event_type"] == "execution_context"
                    )
                    self.assertTrue(context["path_seed_reused"])
                    self.assertEqual(context["total_adapter_query_count"], len(constraints))

                    path_variables = set(compile_cor_path(root, chain).variables)
                    seed_by_bindings = {
                        _row_signature({name: value for name, value in row.bindings.items() if name in path_variables}): row
                        for row in path_execution.path_result.rows
                    }
                    for row in seeded.constrained_result.rows:
                        path_signature = _row_signature({
                            name: value for name, value in row.bindings.items() if name in path_variables
                        })
                        source = seed_by_bindings[path_signature]
                        self.assertTrue(set(source.source_query_ids).issubset(row.source_query_ids))
                        self.assertTrue(set(source.source_row_ids).issubset(row.source_row_ids))

                    seed_merge = [
                        event for event in seeded.constrained_result.events
                        if event["event_type"] == "branch_merge"
                    ][-1]
                    self.assertEqual(seed_merge["join_keys"], ["answer"])
                    merge_input_row_ids = {
                        row["row_id"]
                        for rows in seed_merge["input_rows"].values()
                        for row in rows
                    }
                    self.assertTrue({row.row_id for row in path_execution.path_result.rows}.issubset(merge_input_row_ids))
                    self.assertEqual(path_execution.trace.validate(), [])
                    self.assertEqual(seeded.trace.validate(), [])
                    case_count += 1

        self.assertEqual(case_count, 14)

    def test_seeded_complete_empty_and_truncated_results_remain_distinct(self):
        answer = Variable("answer", ValueKind.URI)
        path_plan = RelationalPlan(
            RelationAtom(uri("m.root"), "rel.seed-path", answer),
            answer,
        )
        constraint_plan = RelationalPlan(
            RelationAtom(answer, "rel.seed-approved", uri("m.yes")),
            answer,
        )
        triples = (
            Triple(uri("m.root"), "rel.seed-path", uri("m.a-path-answer")),
            Triple(uri("m.other"), "rel.seed-approved", uri("m.yes")),
        )
        complete_graph = InMemoryGraphAdapter(triples)
        path_result = RelationalExecutor(complete_graph, execution_id="seed-empty-path").execute(path_plan)
        complete_empty = RelationalExecutor(complete_graph, execution_id="seed-complete-empty").execute(
            constraint_plan,
            initial_rows=path_result.rows,
            initial_variable="answer",
        )

        class TruncatedConstraintAdapter:
            def __init__(self):
                self.graph = InMemoryGraphAdapter((
                    triples[0],
                    Triple(uri("m.a-path-answer"), "rel.seed-approved", uri("m.yes")),
                    Triple(uri("m.other"), "rel.seed-approved", uri("m.yes")),
                ))
                self.calls: list[str] = []

            def query(self, atom, *, query_id):
                self.calls.append(atom.relation_id)
                response = self.graph.query(atom, query_id=query_id)
                if atom.relation_id == "rel.seed-approved":
                    return QueryResponse(
                        rows=response.rows[:1],
                        state=CompletenessState.TRUNCATED,
                        reported_row_count=response.reported_row_count,
                        row_limit=1,
                    )
                return response

        capped = TruncatedConstraintAdapter()
        capped_path = RelationalExecutor(capped, execution_id="seed-capped-path").execute(path_plan)
        truncated = RelationalExecutor(capped, execution_id="seed-capped-terminal").execute(
            constraint_plan,
            initial_rows=capped_path.rows,
            initial_variable="answer",
        )

        self.assertEqual(complete_empty.state, CompletenessState.COMPLETE)
        self.assertEqual(complete_empty.observed_answers, ())
        self.assertEqual(complete_empty.emitted_ids, ())
        self.assertEqual(truncated.state, CompletenessState.TRUNCATED)
        self.assertEqual(truncated.observed_answers[0].value, uri("m.a-path-answer"))
        self.assertEqual(truncated.emitted_ids, ())
        self.assertEqual(capped.calls, ["rel.seed-path", "rel.seed-approved"])


if __name__ == "__main__":
    unittest.main()
