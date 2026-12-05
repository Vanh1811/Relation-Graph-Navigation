"""Offline tests for deterministic cardinality-hint join ordering."""

from __future__ import annotations

import socket
import unittest
from unittest.mock import patch

from relational.bindings import BindingValue, ValueKind
from relational.executor import RelationalExecutor
from relational.memory_adapter import InMemoryGraphAdapter, Triple
from relational.plan import And, Direction, Or, PlanValidationError, RelationAtom, RelationalPlan, Variable, relation_atom_key
from relational.planner import optimize_conjunction


def uri(value: str) -> BindingValue:
    return BindingValue.uri(value)


def three_relation_plan() -> RelationalPlan:
    person = Variable("person", ValueKind.URI)
    return RelationalPlan(
        And(
            And(
                RelationAtom(person, "rel.alpha", Variable("alpha_value", ValueKind.URI)),
                RelationAtom(person, "rel.beta", Variable("beta_value", ValueKind.URI)),
            ),
            RelationAtom(person, "rel.gamma", Variable("gamma_value", ValueKind.URI)),
        ),
        person,
    )


def relation_order(node) -> list[str]:
    if isinstance(node, RelationAtom):
        return [node.relation_id]
    return relation_order(node.left) + relation_order(node.right)


def synthetic_graph() -> tuple[Triple, ...]:
    triples: list[Triple] = []
    for index in range(1, 9):
        person_id = f"m.synthetic_p{index}"
        triples.extend((
            Triple(uri(person_id), "rel.alpha", uri(f"m.alpha{index}")),
            Triple(uri(person_id), "rel.beta", uri(f"m.beta{index}")),
        ))
    triples.append(Triple(uri("m.synthetic_p1"), "rel.gamma", uri("m.gamma1")))
    return tuple(triples)


def triangle_plan_and_graph():
    x = Variable("x", ValueKind.URI)
    y = Variable("y", ValueKind.URI)
    z = Variable("z", ValueKind.URI)
    alpha = RelationAtom(x, "rel.alpha", y)
    beta = RelationAtom(x, "rel.beta", z)
    gamma = RelationAtom(y, "rel.gamma", z)
    plan = RelationalPlan(And(And(alpha, beta), gamma), x)
    triples: list[Triple] = []
    for index in range(1, 5):
        triples.extend((
            Triple(uri("m.x1"), "rel.alpha", uri(f"m.y{index}")),
            Triple(uri("m.x1"), "rel.beta", uri(f"m.z{index}")),
            Triple(uri(f"m.y{index}"), "rel.gamma", uri(f"m.z{index}")),
        ))
    return plan, tuple(triples), (alpha, beta, gamma)


def peak_merge_rows(result) -> int:
    counts = [
        event["output_row_count"]
        for event in result.events
        if event["event_type"] == "branch_merge"
    ]
    return max(counts, default=0)


def binding_rows(result) -> list[tuple[tuple[str, tuple[str, str, str | None, str | None]], ...]]:
    return sorted(
        tuple((name, value.identity_key) for name, value in sorted(row.bindings.items()))
        for row in result.rows
    )


class JoinPlannerTests(unittest.TestCase):
    def test_estimates_order_smallest_first_and_ties_are_stable(self):
        plan = three_relation_plan()
        decision = optimize_conjunction(plan, {"rel.alpha": 8, "rel.beta": 8, "rel.gamma": 1})

        self.assertEqual(decision.original_relation_ids, ("rel.alpha", "rel.beta", "rel.gamma"))
        self.assertEqual(decision.planned_relation_ids, ("rel.gamma", "rel.alpha", "rel.beta"))
        self.assertEqual(relation_order(decision.plan.root), list(decision.planned_relation_ids))
        self.assertNotEqual(plan.sha256, decision.plan.sha256)

        ties = optimize_conjunction(plan, {"rel.alpha": 8, "rel.beta": 8})
        self.assertEqual(ties.planned_relation_ids, ("rel.alpha", "rel.beta", "rel.gamma"))
        self.assertEqual(ties.estimate_by_relation, (("rel.alpha", 8), ("rel.beta", 8), ("rel.gamma", None)))

    def test_rejects_invalid_estimates_and_non_conjunctive_plans(self):
        plan = three_relation_plan()
        for invalid in (-1, 1.5, True):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(PlanValidationError, "non-negative integers"):
                optimize_conjunction(plan, {"rel.alpha": invalid})
        with self.assertRaisesRegex(PlanValidationError, "non-empty strings"):
            optimize_conjunction(plan, {"": 2})

        answer = Variable("answer", ValueKind.URI)
        source = Variable("source", ValueKind.URI)
        union_plan = RelationalPlan(
            Or((
                RelationAtom(answer, "rel.left", source),
                RelationAtom(answer, "rel.right", source),
            )),
            answer,
        )
        with self.assertRaisesRegex(PlanValidationError, "conjunctions of relation atoms"):
            optimize_conjunction(union_plan, {"rel.left": 1, "rel.right": 2})
        with self.assertRaisesRegex(PlanValidationError, "distinct counts must be non-negative integers"):
            optimize_conjunction(
                plan,
                {"rel.alpha": 2},
                distinct_counts_by_relation_variable={"rel.alpha": {"person": -1}},
            )

    def test_binding_connectivity_prevents_tiny_disconnected_atom_from_seeding_plan(self):
        person = Variable("person", ValueKind.URI)
        isolated = Variable("isolated", ValueKind.URI)
        plan = RelationalPlan(
            And(
                And(
                    RelationAtom(isolated, "rel.isolated", Variable("isolated_value", ValueKind.URI)),
                    RelationAtom(person, "rel.alpha", Variable("alpha_value", ValueKind.URI)),
                ),
                RelationAtom(person, "rel.beta", Variable("beta_value", ValueKind.URI)),
            ),
            person,
        )

        decision = optimize_conjunction(plan, {"rel.isolated": 1, "rel.alpha": 8, "rel.beta": 9})

        self.assertEqual(decision.planned_relation_ids, ("rel.alpha", "rel.beta", "rel.isolated"))
        self.assertEqual(decision.shared_variables_by_step, (
            ("rel.alpha", ()),
            ("rel.beta", ("person",)),
            ("rel.isolated", ()),
        ))

    def test_order_ablation_preserves_full_results_and_reduces_synthetic_intermediate_rows(self):
        plan = three_relation_plan()
        decision = optimize_conjunction(plan, {"rel.alpha": 8, "rel.beta": 8, "rel.gamma": 1})
        triples = synthetic_graph()

        with patch.object(socket.socket, "connect", side_effect=AssertionError("network access attempted")):
            fixed = RelationalExecutor(InMemoryGraphAdapter(triples), execution_id="fixed-order").execute(plan)
            reordered = RelationalExecutor(InMemoryGraphAdapter(triples), execution_id="reordered").execute(decision.plan)

        fixed_rows = [
            {name: value.to_dict() for name, value in row.bindings.items()}
            for row in fixed.rows
        ]
        reordered_rows = [
            {name: value.to_dict() for name, value in row.bindings.items()}
            for row in reordered.rows
        ]
        self.assertEqual(fixed_rows, reordered_rows)
        self.assertEqual(fixed.emitted_ids, reordered.emitted_ids)
        self.assertEqual(fixed.emitted_ids, ("m.synthetic_p1",))
        self.assertEqual(peak_merge_rows(fixed), 8)
        self.assertEqual(peak_merge_rows(reordered), 1)
        self.assertEqual(sum(event["event_type"] == "query_completed" for event in fixed.events), 3)
        self.assertEqual(sum(event["event_type"] == "query_completed" for event in reordered.events), 3)

    def test_perturbed_row_hints_remove_intermediate_row_reduction_without_changing_results(self):
        plan = three_relation_plan()
        decision = optimize_conjunction(plan, {"rel.alpha": 8, "rel.beta": 8, "rel.gamma": 99})
        triples = synthetic_graph()

        fixed = RelationalExecutor(InMemoryGraphAdapter(triples), execution_id="fixed-noisy").execute(plan)
        perturbed = RelationalExecutor(InMemoryGraphAdapter(triples), execution_id="perturbed-noisy").execute(decision.plan)

        self.assertEqual(decision.planned_relation_ids, ("rel.alpha", "rel.beta", "rel.gamma"))
        self.assertEqual(fixed.emitted_ids, perturbed.emitted_ids)
        self.assertEqual(peak_merge_rows(fixed), 8)
        self.assertEqual(peak_merge_rows(perturbed), 8)
        self.assertEqual(sum(event["event_type"] == "query_completed" for event in perturbed.events), 3)

    def test_distinct_value_hints_choose_selective_overlap_for_triangle_shape(self):
        plan, triples, atoms = triangle_plan_and_graph()
        stats_adapter = InMemoryGraphAdapter(triples)
        statistics = {
            atom.relation_id: stats_adapter.statistics_for(atom)
            for atom in atoms
        }
        row_counts = {relation: stats.row_count for relation, stats in statistics.items()}
        distinct_counts = {
            relation: dict(stats.distinct_values_by_variable)
            for relation, stats in statistics.items()
        }
        decision = optimize_conjunction(
            plan,
            row_counts,
            distinct_counts_by_relation_variable=distinct_counts,
        )

        fixed = RelationalExecutor(InMemoryGraphAdapter(triples), execution_id="triangle-fixed").execute(plan)
        reordered = RelationalExecutor(
            InMemoryGraphAdapter(triples), execution_id="triangle-distinct"
        ).execute(decision.plan)

        self.assertEqual(row_counts, {"rel.alpha": 4, "rel.beta": 4, "rel.gamma": 4})
        self.assertEqual(decision.planned_relation_ids, ("rel.alpha", "rel.gamma", "rel.beta"))
        self.assertEqual(decision.estimated_intermediate_rows_by_step, (
            ("rel.alpha", 4),
            ("rel.gamma", 4),
            ("rel.beta", 4),
        ))
        self.assertEqual(peak_merge_rows(fixed), 16)
        self.assertEqual(peak_merge_rows(reordered), 4)
        self.assertEqual(fixed.emitted_ids, reordered.emitted_ids)
        self.assertEqual(fixed.emitted_ids, ("m.x1",))
        self.assertEqual(len(fixed.rows), len(reordered.rows))

    def test_candidate_selection_evidence_records_all_ranks_and_stable_winner(self):
        plan, triples, atoms = triangle_plan_and_graph()
        adapter = InMemoryGraphAdapter(triples)
        row_hints = {}
        distinct_hints = {}
        for atom in atoms:
            stats = adapter.statistics_for(atom)
            row_hints[atom.relation_id] = stats.row_count
            distinct_hints[atom.relation_id] = dict(stats.distinct_values_by_variable)

        decision = optimize_conjunction(
            plan,
            row_hints,
            distinct_counts_by_relation_variable=distinct_hints,
        )
        steps = decision.candidate_selection_by_step

        self.assertEqual(len(steps), 3)
        self.assertEqual(steps[0].selection_rule, "seed_most_connected_then_smallest_atom_row_estimate")
        self.assertEqual([candidate.relation_id for candidate in steps[0].candidates], [
            "rel.alpha", "rel.beta", "rel.gamma",
        ])
        self.assertEqual(
            [candidate.relation_id for candidate in steps[0].candidates if candidate.selected],
            ["rel.alpha"],
        )
        connected = steps[1]
        self.assertEqual(
            connected.selection_rule,
            "connected_smallest_join_estimate_then_more_shared_variables_then_atom_row_estimate",
        )
        estimates = {candidate.relation_id: candidate for candidate in connected.candidates}
        self.assertEqual(estimates["rel.beta"].estimated_join_rows, 16)
        self.assertEqual(estimates["rel.gamma"].estimated_join_rows, 4)
        self.assertFalse(estimates["rel.beta"].selected)
        self.assertTrue(estimates["rel.gamma"].selected)
        self.assertLess(estimates["rel.gamma"].selection_key, estimates["rel.beta"].selection_key)

    def test_atom_specific_statistics_disambiguate_repeated_predicate_constants_and_direction(self):
        person = Variable("person", ValueKind.URI)
        role = Variable("role", ValueKind.URI)
        broad = RelationAtom(person, "rel.edge", role)
        selective = RelationAtom(person, "rel.edge", uri("m.anchor"), Direction.REVERSE)
        plan = RelationalPlan(And(broad, selective), person)
        triples = tuple(
            [
                Triple(uri(f"m.person-{index}"), "rel.edge", uri(f"m.role-{index}"))
                for index in range(8)
            ]
            + [Triple(uri("m.anchor"), "rel.edge", uri("m.person-0"))]
        )
        adapter = InMemoryGraphAdapter(triples)
        broad_stats = adapter.statistics_for(broad)
        selective_stats = adapter.statistics_for(selective)
        broad_key = relation_atom_key(broad)
        selective_key = relation_atom_key(selective)
        broad_frequencies = dict(broad_stats.value_frequencies_by_variable)
        selective_frequencies = dict(selective_stats.value_frequencies_by_variable)

        relation_only = optimize_conjunction(
            plan,
            {"rel.edge": broad_stats.row_count},
        )
        atom_specific = optimize_conjunction(
            plan,
            {"rel.edge": broad_stats.row_count},
            estimated_rows_by_atom={
                broad_key: broad_stats.row_count,
                selective_key: selective_stats.row_count,
            },
            distinct_counts_by_atom={
                broad_key: dict(broad_stats.distinct_values_by_variable),
                selective_key: dict(selective_stats.distinct_values_by_variable),
            },
            value_frequencies_by_atom={
                broad_key: broad_frequencies,
                selective_key: selective_frequencies,
            },
        )

        self.assertNotEqual(broad_key, selective_key)
        self.assertEqual(broad_stats.row_count, 9)
        self.assertEqual(selective_stats.row_count, 1)
        self.assertEqual(relation_only.planned_atom_keys, (broad_key, selective_key))
        self.assertEqual(atom_specific.planned_atom_keys, (selective_key, broad_key))
        self.assertEqual(atom_specific.estimate_by_atom, ((selective_key, 1), (broad_key, 9)))
        self.assertEqual(
            atom_specific.estimated_intermediate_rows_by_atom,
            ((selective_key, 1), (broad_key, 1)),
        )
        self.assertEqual(
            atom_specific.distinct_counts_by_atom,
            (
                (selective_key, (("person", 1),)),
                (broad_key, (("person", 9), ("role", 9))),
            ),
        )
        frequency_evidence = atom_specific.frequency_estimates_by_atom_step[-1]
        self.assertEqual(frequency_evidence.mode, "typed_value_frequency")
        self.assertEqual(frequency_evidence.estimated_rows, 1)
        self.assertEqual(frequency_evidence.left_frequency_value_count, 1)
        self.assertEqual(frequency_evidence.candidate_frequency_value_count, 9)
        self.assertEqual(frequency_evidence.matching_frequency_value_count, 1)

        with self.assertRaisesRegex(PlanValidationError, "sum to the atom row estimate"):
            optimize_conjunction(
                plan,
                estimated_rows_by_atom={broad_key: 9, selective_key: 1},
                value_frequencies_by_atom={
                    broad_key: selective_frequencies,
                    selective_key: broad_frequencies,
                },
            )

        original = RelationalExecutor(InMemoryGraphAdapter(triples)).execute(plan)
        reordered = RelationalExecutor(InMemoryGraphAdapter(triples)).execute(atom_specific.plan)
        self.assertEqual(original.emitted_ids, ("m.person-0",))
        self.assertEqual(reordered.emitted_ids, original.emitted_ids)
        self.assertEqual(
            [row.to_trace_dict()["bindings"] for row in reordered.rows],
            [row.to_trace_dict()["bindings"] for row in original.rows],
        )

        with self.assertRaisesRegex(PlanValidationError, "not in the plan"):
            optimize_conjunction(plan, estimated_rows_by_atom={"unknown-atom": 1})

    def test_distinct_estimates_remain_bounded_by_join_row_estimates(self):
        x = Variable("x", ValueKind.URI)
        y = Variable("y", ValueKind.URI)
        z = Variable("z", ValueKind.URI)
        w = Variable("w", ValueKind.URI)
        q = Variable("q", ValueKind.URI)
        atoms = (
            RelationAtom(x, "rel.cap_a", y),
            RelationAtom(y, "rel.cap_b", z),
            RelationAtom(x, "rel.cap_c", w),
            RelationAtom(x, "rel.cap_d", q),
        )
        plan = RelationalPlan(And(And(atoms[0], atoms[1]), And(atoms[2], atoms[3])), x)
        triples = tuple(
            [
                Triple(uri(f"m.cap_x{index}"), "rel.cap_a", uri(f"m.cap_y{index}"))
                for index in range(8)
            ]
            + [Triple(uri("m.cap_y0"), "rel.cap_b", uri("m.cap_z0"))]
            + [
                Triple(uri(f"m.cap_x{index}"), "rel.cap_c", uri(f"m.cap_w{index}"))
                for index in range(4)
            ]
            + [
                Triple(uri("m.cap_x0"), "rel.cap_d", uri(f"m.cap_q{index}"))
                for index in range(3)
            ]
        )
        statistics_adapter = InMemoryGraphAdapter(triples)
        row_counts = {}
        distinct_counts = {}
        for atom in atoms:
            atom_key = relation_atom_key(atom)
            statistics = statistics_adapter.statistics_for(atom)
            row_counts[atom_key] = statistics.row_count
            distinct_counts[atom_key] = dict(statistics.distinct_values_by_variable)

        decision = optimize_conjunction(
            plan,
            estimated_rows_by_atom=row_counts,
            distinct_counts_by_atom=distinct_counts,
        )

        expected_atom_order = tuple(relation_atom_key(atom) for atom in atoms)
        self.assertEqual(
            decision.planned_relation_ids,
            ("rel.cap_a", "rel.cap_b", "rel.cap_c", "rel.cap_d"),
        )
        self.assertEqual(
            decision.estimated_intermediate_rows_by_atom,
            tuple(zip(expected_atom_order, (8, 1, 1, 3))),
        )
        estimate_by_key = dict(decision.estimated_intermediate_rows_by_atom)
        for atom_key, variable_counts in decision.estimated_distinct_counts_by_atom_step:
            estimated_rows = estimate_by_key[atom_key]
            self.assertIsNotNone(estimated_rows)
            self.assertTrue(all(count <= estimated_rows for _, count in variable_counts))
        distinct_after_b = dict(
            dict(decision.estimated_distinct_counts_by_atom_step)[relation_atom_key(atoms[1])]
        )
        self.assertEqual(distinct_after_b["x"], 1)

        fixed = RelationalExecutor(InMemoryGraphAdapter(triples), execution_id="distinct-cap-fixed").execute(plan)
        reordered = RelationalExecutor(
            InMemoryGraphAdapter(triples), execution_id="distinct-cap-planned"
        ).execute(decision.plan)
        bindings = lambda result: sorted(
            tuple((name, value.identity_key) for name, value in sorted(row.bindings.items()))
            for row in result.rows
        )
        self.assertEqual(fixed.state.value, "complete")
        self.assertEqual(reordered.state, fixed.state)
        self.assertEqual(bindings(reordered), bindings(fixed))
        self.assertEqual(reordered.emitted_ids, fixed.emitted_ids)

    def test_candidate_distinct_hint_is_capped_to_its_atom_row_estimate(self):
        x = Variable("x", ValueKind.URI)
        y = Variable("y", ValueKind.URI)
        z = Variable("z", ValueKind.URI)
        w = Variable("w", ValueKind.URI)
        t = Variable("t", ValueKind.URI)
        atoms = (
            RelationAtom(x, "rel.hint_a", y),
            RelationAtom(x, "rel.hint_b", z),
            RelationAtom(x, "rel.hint_c", w),
            RelationAtom(y, "rel.hint_d", t),
        )
        plan = RelationalPlan(And(And(atoms[0], atoms[1]), And(atoms[2], atoms[3])), x)
        triples = tuple(
            [
                Triple(uri(f"m.hint_x{index}"), "rel.hint_a", uri(f"m.hint_y{index}"))
                for index in range(100)
            ]
            + [
                Triple(uri(f"m.hint_x{index}"), "rel.hint_b", uri(f"m.hint_z{index}"))
                for index in range(4)
            ]
            + [
                Triple(uri(f"m.hint_x{index}"), "rel.hint_c", uri(f"m.hint_w{index}"))
                for index in range(2)
            ]
            + [
                Triple(uri(f"m.hint_y{index}"), "rel.hint_d", uri(f"m.hint_t{index}"))
                for index in range(20)
            ]
        )
        row_counts = {
            relation_atom_key(atoms[0]): 100,
            relation_atom_key(atoms[1]): 4,
            relation_atom_key(atoms[2]): 2,
            relation_atom_key(atoms[3]): 20,
        }
        distinct_counts = {
            relation_atom_key(atoms[0]): {"x": 100, "y": 100},
            relation_atom_key(atoms[1]): {"x": 400, "z": 4},
            relation_atom_key(atoms[2]): {"x": 1, "w": 2},
            relation_atom_key(atoms[3]): {"y": 20, "t": 20},
        }

        decision = optimize_conjunction(
            plan,
            estimated_rows_by_atom=row_counts,
            distinct_counts_by_atom=distinct_counts,
        )

        self.assertEqual(
            decision.planned_relation_ids,
            ("rel.hint_a", "rel.hint_c", "rel.hint_b", "rel.hint_d"),
        )
        self.assertEqual(
            dict(decision.distinct_counts_by_atom)[relation_atom_key(atoms[1])],
            (("x", 400), ("z", 4)),
        )
        # Without the candidate cap, B predicts one row (100*4/max(100,400));
        # with the coherent cap x=4, it predicts four, so C's two rows go first.
        self.assertEqual((100 * 4 + 400 - 1) // 400, 1)
        self.assertEqual((100 * 4 + 100 - 1) // 100, 4)
        estimated_rows = dict(decision.estimated_intermediate_rows_by_atom)
        for atom_key, variable_counts in decision.estimated_distinct_counts_by_atom_step:
            self.assertTrue(all(count <= estimated_rows[atom_key] for _, count in variable_counts))
        fixed = RelationalExecutor(InMemoryGraphAdapter(triples), execution_id="hint-cap-fixed").execute(plan)
        reordered = RelationalExecutor(
            InMemoryGraphAdapter(triples), execution_id="hint-cap-planned"
        ).execute(decision.plan)
        bindings = lambda result: sorted(
            tuple((name, value.identity_key) for name, value in sorted(row.bindings.items()))
            for row in result.rows
        )
        self.assertEqual(reordered.state, fixed.state)
        self.assertEqual(bindings(reordered), bindings(fixed))
        self.assertEqual(reordered.emitted_ids, fixed.emitted_ids)

    def test_distinct_counts_do_not_capture_shared_key_frequency_skew(self):
        x = Variable("x", ValueKind.URI)
        y = Variable("y", ValueKind.URI)
        z = Variable("z", ValueKind.URI)
        left = RelationAtom(x, "rel.skew_left", y)
        right = RelationAtom(y, "rel.skew_right", z)
        plan = RelationalPlan(And(left, right), x)
        left_key = relation_atom_key(left)
        right_key = relation_atom_key(right)
        cases = (
            ("balanced", ("y0", "y0", "y1", "y1"), ("y0", "y0", "y1", "y1"), 8),
            ("aligned_skew", ("y0", "y0", "y0", "y1"), ("y0", "y0", "y0", "y1"), 10),
            ("opposed_skew", ("y0", "y0", "y0", "y1"), ("y0", "y1", "y1", "y1"), 6),
        )
        observed = {}
        scan_summaries = []

        for label, left_keys, right_keys, expected_rows in cases:
            triples = tuple(
                [
                    Triple(uri(f"m.skew_x{index}"), "rel.skew_left", uri(f"m.skew_{key}"))
                    for index, key in enumerate(left_keys)
                ]
                + [
                    Triple(uri(f"m.skew_{key}"), "rel.skew_right", uri(f"m.skew_z{index}"))
                    for index, key in enumerate(right_keys)
                ]
            )
            adapter = InMemoryGraphAdapter(triples)
            left_stats = adapter.statistics_for(left)
            right_stats = adapter.statistics_for(right)
            row_counts = {left_key: left_stats.row_count, right_key: right_stats.row_count}
            distinct_counts = {
                left_key: dict(left_stats.distinct_values_by_variable),
                right_key: dict(right_stats.distinct_values_by_variable),
            }
            frequency_counts = {
                left_key: dict(left_stats.value_frequencies_by_variable),
                right_key: dict(right_stats.value_frequencies_by_variable),
            }
            ndv_only_decision = optimize_conjunction(
                plan,
                estimated_rows_by_atom=row_counts,
                distinct_counts_by_atom=distinct_counts,
            )
            frequency_decision = optimize_conjunction(
                plan,
                estimated_rows_by_atom=row_counts,
                distinct_counts_by_atom=distinct_counts,
                value_frequencies_by_atom=frequency_counts,
            )
            result = RelationalExecutor(adapter, execution_id=f"skew-{label}").execute(frequency_decision.plan)
            merge = next(event for event in result.events if event["event_type"] == "branch_merge")

            self.assertEqual(row_counts, {left_key: 4, right_key: 4})
            self.assertEqual(distinct_counts[left_key], {"x": 4, "y": 2})
            self.assertEqual(distinct_counts[right_key], {"y": 2, "z": 4})
            self.assertEqual(ndv_only_decision.estimated_intermediate_rows_by_atom[-1][1], 8)
            self.assertEqual(frequency_decision.estimated_intermediate_rows_by_atom[-1][1], expected_rows)
            self.assertEqual(merge["output_row_count"], expected_rows)
            self.assertEqual(result.state.value, "complete")
            evidence = frequency_decision.frequency_estimates_by_atom_step[-1]
            self.assertEqual(evidence.mode, "typed_value_frequency")
            self.assertEqual(evidence.matching_frequency_value_count, 2)
            self.assertEqual(len(evidence.left_frequency_sha256), 64)
            self.assertEqual(len(evidence.candidate_frequency_sha256), 64)
            observed[label] = merge["output_row_count"]
            scan_summaries.append((row_counts, distinct_counts))

        self.assertEqual(observed, {"balanced": 8, "aligned_skew": 10, "opposed_skew": 6})
        self.assertEqual(scan_summaries[0], scan_summaries[1])
        self.assertEqual(scan_summaries[1], scan_summaries[2])

    def test_frequency_summaries_require_complete_matching_atom_statistics(self):
        x = Variable("x", ValueKind.URI)
        y = Variable("y", ValueKind.URI)
        z = Variable("z", ValueKind.URI)
        left = RelationAtom(x, "rel.freq_left", y)
        right = RelationAtom(y, "rel.freq_right", z)
        plan = RelationalPlan(And(left, right), x)
        left_key = relation_atom_key(left)
        right_key = relation_atom_key(right)
        frequency_counts = {
            left_key: {"y": {uri("m.y0"): 2}},
            right_key: {"y": {uri("m.y0"): 2}},
        }

        with self.assertRaisesRegex(PlanValidationError, "atom-specific row estimate"):
            optimize_conjunction(plan, value_frequencies_by_atom=frequency_counts)
        with self.assertRaisesRegex(PlanValidationError, "sum to the atom row estimate"):
            optimize_conjunction(
                plan,
                estimated_rows_by_atom={left_key: 3, right_key: 2},
                value_frequencies_by_atom=frequency_counts,
            )
        with self.assertRaisesRegex(PlanValidationError, "does not bind"):
            optimize_conjunction(
                plan,
                estimated_rows_by_atom={left_key: 2, right_key: 2},
                value_frequencies_by_atom={
                    left_key: {"unbound": {uri("m.y0"): 2}},
                    right_key: frequency_counts[right_key],
                },
            )

        too_many_values = {uri(f"m.v{index}"): 1 for index in range(65)}
        with self.assertRaisesRegex(PlanValidationError, "limited to 64 values"):
            optimize_conjunction(
                plan,
                estimated_rows_by_atom={left_key: 65, right_key: 2},
                value_frequencies_by_atom={
                    left_key: {"y": too_many_values},
                    right_key: frequency_counts[right_key],
                },
            )
        with self.assertRaisesRegex(PlanValidationError, "expected type"):
            optimize_conjunction(
                plan,
                estimated_rows_by_atom={left_key: 2, right_key: 2},
                value_frequencies_by_atom={
                    left_key: {"y": {BindingValue.literal("m.y0"): 2}},
                    right_key: frequency_counts[right_key],
                },
            )

    def test_frequency_estimates_propagate_for_repeated_single_variable_joins(self):
        entity = Variable("entity", ValueKind.URI)
        key = Variable("key", ValueKind.URI)
        a = RelationAtom(entity, "rel.freq_a", key)
        b = RelationAtom(key, "rel.freq_b", Variable("b_value", ValueKind.URI))
        c = RelationAtom(key, "rel.freq_c", Variable("c_value", ValueKind.URI))
        plan = RelationalPlan(And(And(a, b), c), entity)
        triples = tuple(
            [
                Triple(uri(f"m.freq_entity{index}"), "rel.freq_a", uri(f"m.freq_{value}"))
                for index, value in enumerate(("y0", "y0", "y0", "y1"))
            ]
            + [
                Triple(uri(f"m.freq_{value}"), "rel.freq_b", uri(f"m.freq_b{index}"))
                for index, value in enumerate(("y0", "y0", "y1", "y1"))
            ]
            + [
                Triple(uri(f"m.freq_{value}"), "rel.freq_c", uri(f"m.freq_c{index}"))
                for index, value in enumerate(("y0", "y1", "y1", "y1"))
            ]
        )
        adapter = InMemoryGraphAdapter(triples)
        atoms = (a, b, c)
        row_hints = {}
        distinct_hints = {}
        frequency_hints = {}
        for atom in atoms:
            atom_key = relation_atom_key(atom)
            stats = adapter.statistics_for(atom)
            row_hints[atom_key] = stats.row_count
            distinct_hints[atom_key] = dict(stats.distinct_values_by_variable)
            frequency_hints[atom_key] = dict(stats.value_frequencies_by_variable)

        decision = optimize_conjunction(
            plan,
            estimated_rows_by_atom=row_hints,
            distinct_counts_by_atom=distinct_hints,
            value_frequencies_by_atom=frequency_hints,
        )
        result = RelationalExecutor(adapter, execution_id="frequency-propagation").execute(decision.plan)

        self.assertEqual(decision.planned_relation_ids, ("rel.freq_a", "rel.freq_c", "rel.freq_b"))
        self.assertEqual(
            [item.estimated_rows for item in decision.frequency_estimates_by_atom_step],
            [6, 12],
        )
        self.assertEqual(
            [item.mode for item in decision.frequency_estimates_by_atom_step],
            ["typed_value_frequency", "typed_value_frequency"],
        )
        self.assertEqual(len(result.rows), 12)
        self.assertEqual(result.state.value, "complete")

    def test_frequency_estimates_use_typed_identity_and_find_no_lexical_only_match(self):
        entity = Variable("entity", ValueKind.URI)
        key = Variable("key")
        answer = Variable("answer", ValueKind.URI)
        left = RelationAtom(entity, "rel.typed_freq_left", key)
        right = RelationAtom(key, "rel.typed_freq_right", answer)
        plan = RelationalPlan(And(left, right), entity)
        literal_key = BindingValue.literal("m.shared")
        triples = (
            Triple(uri("m.entity"), "rel.typed_freq_left", literal_key),
            Triple(uri("m.shared"), "rel.typed_freq_right", uri("m.answer")),
        )
        adapter = InMemoryGraphAdapter(triples)
        atoms = (left, right)
        rows = {}
        distinct = {}
        frequencies = {}
        for atom in atoms:
            atom_key = relation_atom_key(atom)
            stats = adapter.statistics_for(atom)
            rows[atom_key] = stats.row_count
            distinct[atom_key] = dict(stats.distinct_values_by_variable)
            frequencies[atom_key] = dict(stats.value_frequencies_by_variable)

        decision = optimize_conjunction(
            plan,
            estimated_rows_by_atom=rows,
            distinct_counts_by_atom=distinct,
            value_frequencies_by_atom=frequencies,
        )
        result = RelationalExecutor(adapter, execution_id="typed-frequency-identity").execute(decision.plan)

        evidence = decision.frequency_estimates_by_atom_step[-1]
        self.assertEqual(evidence.mode, "typed_value_frequency")
        self.assertEqual(evidence.estimated_rows, 0)
        self.assertEqual(evidence.matching_frequency_value_count, 0)
        self.assertEqual(result.rows, ())
        self.assertEqual(result.emitted_ids, ())
        self.assertEqual(result.state.value, "complete")

    def test_over_cap_histograms_fall_back_to_ndv_without_truncating_scan_statistics(self):
        x = Variable("x", ValueKind.URI)
        y = Variable("y", ValueKind.URI)
        z = Variable("z", ValueKind.URI)
        left = RelationAtom(x, "rel.frequency_cap_left", y)
        right = RelationAtom(y, "rel.frequency_cap_right", z)
        plan = RelationalPlan(And(left, right), x)
        values = [f"m.cap_y{index}" for index in range(65)]
        left_values = [values[0], values[0], *values[1:]]
        right_values = [values[1], values[1], values[0], *values[2:]]
        triples = tuple(
            [
                Triple(uri(f"m.cap_x{index}"), "rel.frequency_cap_left", uri(value))
                for index, value in enumerate(left_values)
            ]
            + [
                Triple(uri(value), "rel.frequency_cap_right", uri(f"m.cap_z{index}"))
                for index, value in enumerate(right_values)
            ]
        )
        adapter = InMemoryGraphAdapter(triples)
        row_hints = {}
        distinct_hints = {}
        frequency_hints = {}
        for atom in (left, right):
            key = relation_atom_key(atom)
            stats = adapter.statistics_for(atom)
            row_hints[key] = stats.row_count
            distinct_hints[key] = dict(stats.distinct_values_by_variable)
            frequency_hints[key] = dict(stats.value_frequencies_by_variable)

        decision = optimize_conjunction(
            plan,
            estimated_rows_by_atom=row_hints,
            distinct_counts_by_atom=distinct_hints,
            value_frequencies_by_atom=frequency_hints,
        )
        original = RelationalExecutor(adapter, execution_id="frequency-cap-original").execute(plan)
        result = RelationalExecutor(adapter, execution_id="frequency-cap-fallback").execute(decision.plan)
        evidence = decision.frequency_estimates_by_atom_step[-1]
        merge = next(event for event in result.events if event["event_type"] == "branch_merge")

        self.assertEqual(row_hints, {relation_atom_key(left): 66, relation_atom_key(right): 66})
        self.assertEqual(distinct_hints[relation_atom_key(left)]["y"], 65)
        self.assertEqual(distinct_hints[relation_atom_key(right)]["y"], 65)
        self.assertNotIn("y", frequency_hints[relation_atom_key(left)])
        self.assertNotIn("y", frequency_hints[relation_atom_key(right)])
        self.assertEqual(evidence.mode, "distinct_count_uniform")
        self.assertEqual(evidence.estimated_rows, 68)
        self.assertIsNone(evidence.left_frequency_sha256)
        self.assertEqual(merge["output_row_count"], 67)
        self.assertEqual(result.state.value, "complete")
        self.assertEqual(binding_rows(result), binding_rows(original))

    def test_marginal_frequencies_fall_back_for_correlated_multi_variable_join_keys(self):
        x = Variable("x", ValueKind.URI)
        y = Variable("y", ValueKind.URI)
        left = RelationAtom(x, "rel.joint_frequency_left", y)
        right = RelationAtom(y, "rel.joint_frequency_right", x)
        plan = RelationalPlan(And(left, right), x)
        triples = (
            Triple(uri("m.joint_x0"), "rel.joint_frequency_left", uri("m.joint_y0")),
            Triple(uri("m.joint_x1"), "rel.joint_frequency_left", uri("m.joint_y1")),
            Triple(uri("m.joint_y0"), "rel.joint_frequency_right", uri("m.joint_x1")),
            Triple(uri("m.joint_y1"), "rel.joint_frequency_right", uri("m.joint_x0")),
        )
        adapter = InMemoryGraphAdapter(triples)
        row_hints = {}
        distinct_hints = {}
        frequency_hints = {}
        for atom in (left, right):
            key = relation_atom_key(atom)
            stats = adapter.statistics_for(atom)
            row_hints[key] = stats.row_count
            distinct_hints[key] = dict(stats.distinct_values_by_variable)
            frequency_hints[key] = dict(stats.value_frequencies_by_variable)

        decision = optimize_conjunction(
            plan,
            estimated_rows_by_atom=row_hints,
            distinct_counts_by_atom=distinct_hints,
            value_frequencies_by_atom=frequency_hints,
        )
        original = RelationalExecutor(adapter, execution_id="multi-key-frequency-original").execute(plan)
        result = RelationalExecutor(adapter, execution_id="multi-key-frequency-fallback").execute(decision.plan)
        evidence = decision.frequency_estimates_by_atom_step[-1]

        self.assertEqual(row_hints, {relation_atom_key(left): 2, relation_atom_key(right): 2})
        self.assertTrue(all(frequency_hints[key] for key in frequency_hints))
        self.assertEqual(evidence.shared_variables, ("x", "y"))
        self.assertEqual(evidence.mode, "distinct_count_uniform")
        self.assertEqual(evidence.estimated_rows, 1)
        self.assertIsNone(evidence.left_frequency_value_count)
        self.assertIsNone(evidence.left_frequency_sha256)
        self.assertEqual(result.rows, ())
        self.assertEqual(result.state.value, "complete")
        self.assertEqual(binding_rows(result), binding_rows(original))

    def test_frequency_histograms_propagate_across_cartesian_step_between_components(self):
        root = Variable("root", ValueKind.URI)
        root_value = Variable("root_value", ValueKind.URI)
        key = Variable("key", ValueKind.URI)
        a = RelationAtom(root, "rel.cartesian_a", root_value)
        b = RelationAtom(root, "rel.cartesian_b", Variable("b_value", ValueKind.URI))
        c = RelationAtom(key, "rel.cartesian_c", Variable("c_value", ValueKind.URI))
        d = RelationAtom(key, "rel.cartesian_d", Variable("d_value", ValueKind.URI))
        plan = RelationalPlan(And(And(a, b), And(c, d)), root)
        triples = (
            Triple(uri("m.cart_root0"), "rel.cartesian_a", uri("m.cart_a0")),
            Triple(uri("m.cart_root1"), "rel.cartesian_a", uri("m.cart_a1")),
            Triple(uri("m.cart_root0"), "rel.cartesian_b", uri("m.cart_b0")),
            Triple(uri("m.cart_root1"), "rel.cartesian_b", uri("m.cart_b1")),
            Triple(uri("m.cart_key0"), "rel.cartesian_c", uri("m.cart_c0")),
            Triple(uri("m.cart_key0"), "rel.cartesian_c", uri("m.cart_c1")),
            Triple(uri("m.cart_key1"), "rel.cartesian_c", uri("m.cart_c2")),
            Triple(uri("m.cart_key0"), "rel.cartesian_d", uri("m.cart_d0")),
            Triple(uri("m.cart_key1"), "rel.cartesian_d", uri("m.cart_d1")),
            Triple(uri("m.cart_key1"), "rel.cartesian_d", uri("m.cart_d2")),
        )
        adapter = InMemoryGraphAdapter(triples)
        row_hints = {}
        distinct_hints = {}
        frequency_hints = {}
        for atom in (a, b, c, d):
            atom_key = relation_atom_key(atom)
            stats = adapter.statistics_for(atom)
            row_hints[atom_key] = stats.row_count
            distinct_hints[atom_key] = dict(stats.distinct_values_by_variable)
            frequency_hints[atom_key] = dict(stats.value_frequencies_by_variable)

        decision = optimize_conjunction(
            plan,
            estimated_rows_by_atom=row_hints,
            distinct_counts_by_atom=distinct_hints,
            value_frequencies_by_atom=frequency_hints,
        )
        original = RelationalExecutor(adapter, execution_id="cartesian-frequency-original").execute(plan)
        result = RelationalExecutor(adapter, execution_id="cartesian-frequency-planned").execute(decision.plan)

        self.assertEqual(decision.planned_relation_ids, (
            "rel.cartesian_a",
            "rel.cartesian_b",
            "rel.cartesian_c",
            "rel.cartesian_d",
        ))
        self.assertEqual(
            [step.selection_rule for step in decision.candidate_selection_by_step],
            [
                "seed_most_connected_then_smallest_atom_row_estimate",
                "connected_smallest_join_estimate_then_more_shared_variables_then_atom_row_estimate",
                "disconnected_most_connected_remaining_then_smallest_atom_row_estimate",
                "connected_smallest_join_estimate_then_more_shared_variables_then_atom_row_estimate",
            ],
        )
        disconnected_candidates = decision.candidate_selection_by_step[2].candidates
        self.assertEqual(
            [candidate.relation_id for candidate in disconnected_candidates],
            ["rel.cartesian_c", "rel.cartesian_d"],
        )
        self.assertEqual(
            [candidate.relation_id for candidate in disconnected_candidates if candidate.selected],
            ["rel.cartesian_c"],
        )
        self.assertEqual(
            [item.mode for item in decision.frequency_estimates_by_atom_step],
            ["typed_value_frequency", "cartesian_product", "typed_value_frequency"],
        )
        self.assertEqual(
            [item.estimated_rows for item in decision.frequency_estimates_by_atom_step],
            [2, 6, 8],
        )
        self.assertEqual(len(result.rows), 8)
        self.assertEqual(result.state.value, "complete")
        self.assertEqual(binding_rows(result), binding_rows(original))

    def test_zero_row_cartesian_component_clears_stale_frequency_values(self):
        root = Variable("root", ValueKind.URI)
        key = Variable("key", ValueKind.URI)
        a = RelationAtom(root, "rel.empty_a", Variable("a_value", ValueKind.URI))
        b = RelationAtom(root, "rel.empty_b", Variable("b_value", ValueKind.URI))
        c = RelationAtom(key, "rel.empty_c", Variable("c_value", ValueKind.URI))
        d = RelationAtom(key, "rel.empty_d", Variable("d_value", ValueKind.URI))
        plan = RelationalPlan(And(And(a, b), And(c, d)), root)
        triples = (
            Triple(uri("m.empty_a"), "rel.empty_a", uri("m.a_value")),
            Triple(uri("m.empty_b"), "rel.empty_b", uri("m.b_value")),
            Triple(uri("m.empty_key"), "rel.empty_c", uri("m.c_value")),
            Triple(uri("m.empty_key"), "rel.empty_d", uri("m.d_value")),
        )
        adapter = InMemoryGraphAdapter(triples)
        row_hints = {}
        distinct_hints = {}
        frequency_hints = {}
        for atom in (a, b, c, d):
            atom_key = relation_atom_key(atom)
            stats = adapter.statistics_for(atom)
            row_hints[atom_key] = stats.row_count
            distinct_hints[atom_key] = dict(stats.distinct_values_by_variable)
            frequency_hints[atom_key] = dict(stats.value_frequencies_by_variable)

        decision = optimize_conjunction(
            plan,
            estimated_rows_by_atom=row_hints,
            distinct_counts_by_atom=distinct_hints,
            value_frequencies_by_atom=frequency_hints,
        )
        original = RelationalExecutor(adapter, execution_id="empty-frequency-original").execute(plan)
        result = RelationalExecutor(adapter, execution_id="empty-frequency-planned").execute(decision.plan)
        estimates = decision.frequency_estimates_by_atom_step

        self.assertEqual(decision.planned_relation_ids, (
            "rel.empty_a",
            "rel.empty_b",
            "rel.empty_c",
            "rel.empty_d",
        ))
        self.assertEqual([item.mode for item in estimates], [
            "typed_value_frequency",
            "zero_input_rows",
            "zero_input_rows",
        ])
        self.assertEqual([item.estimated_rows for item in estimates], [0, 0, 0])
        self.assertIsNone(estimates[-1].left_frequency_sha256)
        self.assertEqual(result.rows, ())
        self.assertEqual(result.state.value, "complete")
        self.assertEqual(binding_rows(result), binding_rows(original))


if __name__ == "__main__":
    unittest.main()
