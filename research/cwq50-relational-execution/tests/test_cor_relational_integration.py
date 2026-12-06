"""End-to-end offline integration checks for the repository's real CoRAgent."""

from __future__ import annotations

import socket
import json
import unittest
from unittest.mock import patch

from chain_of_relations.schema import Entity, Relation

from diagnostics.offline_cor_integration import (
    OfflineConstrainedCoRAgent,
    _OfflineLLM,
    _uri,
    _cor_agent_module,
    build_mock_sparql_cor_run,
    build_mock_sparql_three_hop_run,
    build_mock_sparql_truncated_constraint_run,
    build_mock_sparql_truncated_path_run,
    build_mock_sparql_two_hop_run,
    build_synthetic_run,
    build_synthetic_three_hop_run,
    run_synthetic_demo,
)
from integrations.cor_relational import (
    CoRIntegrationError,
    compile_cor_constraints,
    compile_cor_path,
    compile_cor_path_with_comparison,
    execute_cor_constraints,
)
from relational.comparisons import ComparisonOperator
from relational.bindings import BindingValue, ValueKind
from relational.memory_adapter import InMemoryGraphAdapter, Triple
from relational.plan import Compare, Direction, RelationAtom, Variable


def _network_forbidden():
    error = AssertionError("offline CoR integration attempted a network connection")
    return (
        patch("socket.create_connection", side_effect=error),
        patch.object(socket.socket, "connect", side_effect=error),
    )


class CoRRelationalIntegrationTests(unittest.TestCase):
    def test_path_compiler_adds_typed_comparison_only_for_a_bound_literal(self):
        topic = Entity(id="m.topic", name="Mock Topic")
        chain = (Relation(id="rel.answer", score=1.0, left=True),)
        constraints = (
            RelationAtom(
                Variable("answer", ValueKind.URI),
                "rel.year",
                Variable("year", ValueKind.LITERAL),
            ),
        )
        plan = compile_cor_path_with_comparison(
            topic,
            chain,
            comparison_variable=Variable("year", ValueKind.LITERAL),
            operator=ComparisonOperator.GT,
            value=BindingValue.literal(
                "1975",
                datatype="http://www.w3.org/2001/XMLSchema#gYear",
            ),
            answer_constraints=constraints,
        )
        self.assertIsInstance(plan.root, Compare)
        self.assertEqual(plan.to_dict()["schema"], "relational-plan.v2")
        with self.assertRaisesRegex(CoRIntegrationError, "not bound"):
            compile_cor_path_with_comparison(
                topic,
                chain,
                comparison_variable=Variable("missing", ValueKind.LITERAL),
                operator=ComparisonOperator.GT,
                value=BindingValue.literal(
                    "1975",
                    datatype="http://www.w3.org/2001/XMLSchema#gYear",
                ),
                answer_constraints=constraints,
            )

    def test_terminal_constraints_reuse_typed_path_rows_and_trace_lineage(self):
        root = Entity(id="m.acme", name="Example Company")
        chain = (Relation(id="rel.employer", score=1.0, left=False),)
        constraints = (
            RelationAtom(Variable("answer", ValueKind.URI), "rel.nationality", _uri("m.us")),
            RelationAtom(Variable("answer", ValueKind.URI), "rel.profession", _uri("m.actor")),
        )
        triples = (
            Triple(_uri("m.alice"), "rel.employer", _uri("m.acme")),
            Triple(_uri("m.blair"), "rel.employer", _uri("m.acme")),
            Triple(_uri("m.alice"), "rel.nationality", _uri("m.us")),
            Triple(_uri("m.blair"), "rel.nationality", _uri("m.ca")),
            Triple(_uri("m.alice"), "rel.profession", _uri("m.actor")),
            Triple(_uri("m.blair"), "rel.profession", _uri("m.actor")),
        )
        adapter = InMemoryGraphAdapter(triples)

        prefix = execute_cor_constraints(root, chain, (), adapter, run_id="seed-prefix")
        terminal = execute_cor_constraints(
            root,
            chain,
            constraints,
            adapter,
            run_id="seed-terminal",
            path_seed=prefix.path_seed,
        )
        eager = execute_cor_constraints(
            root,
            chain,
            constraints,
            InMemoryGraphAdapter(triples),
            run_id="seed-eager",
        )

        self.assertEqual(terminal.path_result, prefix.path_result)
        self.assertEqual(terminal.constrained_result.emitted_ids, eager.constrained_result.emitted_ids)
        self.assertEqual(terminal.constrained_result.emitted_ids, ("m.alice",))
        self.assertEqual(len(adapter.calls), 3)
        context = next(event for event in terminal.trace.events if event["event_type"] == "execution_context")
        self.assertTrue(context["path_seed_reused"])
        self.assertEqual(context["path_query_count_this_call"], 0)
        self.assertEqual(context["total_adapter_query_count"], 2)
        self.assertTrue(context["snapshot_consistent"])
        self.assertEqual(
            set(terminal.constrained_result.rows[0].source_query_ids),
            {query_id for row in prefix.path_result.rows for query_id in row.source_query_ids}
            | {
                event["query_id"] for event in terminal.trace.events
                if event["event_type"] == "query_completed"
            },
        )
        seed_merge = [
            event for event in terminal.trace.events
            if event["event_type"] == "branch_merge"
        ][-1]
        self.assertEqual(seed_merge["join_keys"], ["answer"])
        self.assertEqual(terminal.trace.validate(), [])

    def test_constraint_only_compiler_requires_answer_binding(self):
        plan = compile_cor_constraints((
            RelationAtom(Variable("answer", ValueKind.URI), "rel.flag", _uri("m.yes")),
        ))
        self.assertEqual(plan.answer, Variable("answer", ValueKind.URI))
        self.assertEqual(set(plan.variables), {"answer"})
        with self.assertRaisesRegex(CoRIntegrationError, "answer variable"):
            compile_cor_constraints((
                RelationAtom(Variable("other", ValueKind.URI), "rel.flag", _uri("m.yes")),
            ))

    def test_path_seed_from_a_different_compiled_path_fails_before_queries(self):
        root = Entity(id="m.acme", name="Example Company")
        chain = (Relation(id="rel.employer", score=1.0, left=False),)
        adapter = InMemoryGraphAdapter((
            Triple(_uri("m.alice"), "rel.employer", _uri("m.acme")),
            Triple(_uri("m.alice"), "rel.nationality", _uri("m.us")),
        ))
        prefix = execute_cor_constraints(root, chain, (), adapter, run_id="seed-plan-source")
        before_terminal = len(adapter.calls)

        terminal = execute_cor_constraints(
            Entity(id="m.different-root", name="Different Root"),
            chain,
            (RelationAtom(Variable("answer", ValueKind.URI), "rel.nationality", _uri("m.us")),),
            adapter,
            run_id="seed-plan-mismatch",
            path_seed=prefix.path_seed,
        )

        context = next(event for event in terminal.trace.events if event["event_type"] == "execution_context")
        self.assertFalse(context["snapshot_consistent"])
        self.assertEqual(terminal.constrained_result.state.value, "failed")
        self.assertEqual(terminal.constrained_result.emitted_ids, ())
        self.assertEqual(len(adapter.calls), before_terminal)
        self.assertEqual(terminal.trace.validate(), [])

    def test_terminal_adapter_without_seed_parameter_keeps_legacy_contract(self):
        constraints = (RelationAtom(
            Variable("answer", ValueKind.URI),
            "rel.flag",
            _uri("m.yes"),
        ),)

        def legacy_adapter(*, topic_entity, relation_chain, constraints, terminal):
            return {
                "complete": True,
                "state": "complete",
                "trace": [],
                "entity_ids": ["m.answer"],
                "entity_names": ["Answer"],
                "literal_entities": [],
                "constraint_complete": True,
                "constraint_state": "complete",
                "constraint_entity_ids": ["m.answer"],
                "constraint_entity_names": ["Answer"],
                "constraint_literal_entities": [],
            }

        with patch.object(_cor_agent_module, "LLMAPI", _OfflineLLM):
            agent = _cor_agent_module.CoRAgent(
                backend=object(),
                relational_executor_adapter=legacy_adapter,
            )
        agent._active_relational_constraints = constraints

        result = agent.entity_search(
            Entity(id="m.root", name="Root"),
            [Relation(id="rel.path", score=1.0, left=True)],
            [],
            terminal=True,
        )

        self.assertEqual(result, (["m.answer"], ["Answer"], []))
        self.assertTrue(agent._relational_terminal_result["snapshot_consistent"])

    def test_real_cor_answer_loop_uses_reverse_path_and_shared_answer_constraints(self):
        create_connection, socket_connect = _network_forbidden()
        with create_connection, socket_connect:
            run = build_synthetic_run()

        execution = run.execution
        self.assertEqual(run.answer["action"], "Stop")
        self.assertEqual(
            execution.path_result.emitted_ids,
            ("m.alice", "m.blair", "m.cara"),
        )
        self.assertEqual(execution.constrained_result.emitted_ids, ("m.alice",))
        self.assertEqual(
            run.answer["results"],
            [{"id": "m.alice", "name": "Alice Example"}],
        )
        self.assertEqual(
            run.agent.reasoning_candidates,
            ["Alice Example", "Blair Example", "Cara Example"],
        )
        self.assertEqual(
            run.answer["relational_execution"]["state"],
            "complete",
        )
        self.assertEqual(
            (
                run.agent.relation_search_calls,
                run.agent.relation_prune_calls,
                run.agent.entity_search_calls,
                run.agent.reasoning_calls,
                run.agent.direct_fallback_calls,
                _OfflineLLM.calls,
            ),
            (1, 1, 2, 1, 0, 0),
        )
        self.assertEqual(run.agent.terminal_execution_calls, 1)
        self.assertEqual(len(run.adapter.calls), 3)  # one path lookup, then two terminal predicates
        self.assertEqual(run.agent.execution_query_counts, [1, 2])
        history = run.answer["relational_execution"]["executions"]
        self.assertEqual([item["terminal_constraints_applied"] for item in history], [False, True])
        self.assertEqual([item["path_seed_reused"] for item in history], [False, True])
        self.assertEqual([item["relation_ids"] for item in history], [["rel.employer"], ["rel.employer"]])
        self.assertTrue(all(not item.trace.validate() for item in run.agent.executions))
        self.assertEqual(
            run.answer["relational_execution"]["snapshot_consistency"]["status"],
            "consistent",
        )
        baseline_trace = history[0]["trace"]
        baseline_query = next(event for event in baseline_trace if event["event_type"] == "query_completed")
        self.assertEqual(baseline_query["captured_row_count"], 3)

        query_events = [
            event for event in execution.trace.events if event["event_type"] == "query_completed"
        ]
        merge_events = [
            event for event in execution.trace.events if event["event_type"] == "branch_merge"
        ]
        terminal = [
            event for event in execution.trace.events if event["event_type"] == "terminal_selection"
        ][-1]
        self.assertEqual(len(query_events), 2)
        self.assertEqual(len(merge_events), 2)
        self.assertEqual(terminal["emitted_ids"], ["m.alice"])
        self.assertEqual(execution.trace.validate(), [])

        # The CoR path is already present in the typed seed. The terminal
        # planner therefore schedules only the two answer-side predicates.
        self.assertEqual(
            execution.decision.planned_relation_ids,
            ("rel.nationality", "rel.profession"),
        )
        self.assertEqual(
            [rows for _, rows in execution.decision.estimated_intermediate_rows_by_step],
            [2, 1],
        )
        self.assertEqual(
            run.answer["results"][0]["id"],
            execution.constrained_result.emitted_ids[0],
        )

    def test_real_cor_loop_uses_mock_sparql_json_adapter_with_snapshot_seed(self):
        create_connection, socket_connect = _network_forbidden()
        with create_connection, socket_connect:
            run = build_mock_sparql_cor_run()

        self.assertEqual(run.answer["action"], "Stop")
        self.assertEqual(
            run.agent.reasoning_candidates,
            ["Alice Example", "Blair Example", "Cara Example"],
        )
        self.assertEqual(run.execution.path_result.emitted_ids, ("m.alice", "m.blair", "m.cara"))
        self.assertEqual(run.execution.constrained_result.emitted_ids, ("m.alice",))
        self.assertEqual(run.answer["results"], [{"id": "m.alice", "name": "Alice Example"}])
        self.assertEqual(len(run.adapter.calls), 3)
        self.assertEqual(
            sorted(call["relation_id"] for call in run.adapter.calls),
            ["rel.employer", "rel.nationality", "rel.profession"],
        )
        self.assertEqual(run.agent.execution_query_counts, [1, 2])
        self.assertEqual(run.agent.direct_fallback_calls, 0)
        self.assertEqual(_OfflineLLM.calls, 0)

        terminal = run.execution
        context = next(
            event for event in terminal.trace.events
            if event["event_type"] == "execution_context"
        )
        self.assertEqual(context["execution_source"], "injected_sparql_json_transport")
        decision_event = next(
            event for event in terminal.trace.events
            if event["event_type"] == "plan_decision"
        )
        self.assertEqual(decision_event["hint_source"], "none")
        self.assertTrue(context["snapshot_consistent"])
        self.assertTrue(context["path_seed_reused"])
        self.assertEqual(context["path_query_count_this_call"], 0)
        self.assertEqual(context["total_adapter_query_count"], 2)
        self.assertEqual(
            sum(event["event_type"] == "query_completed" for event in terminal.trace.events),
            2,
        )
        self.assertEqual(terminal.trace.validate(), [])
        self.assertEqual(
            run.answer["relational_execution"]["snapshot_consistency"]["status"],
            "consistent",
        )

    def test_opt_in_terminal_conjunction_preserves_answer_and_per_atom_provenance(self):
        create_connection, socket_connect = _network_forbidden()
        with create_connection, socket_connect:
            ordinary = build_mock_sparql_cor_run(run_id="mock-terminal-ordinary")
            fused = build_mock_sparql_cor_run(
                conjunction_pushdown=True,
                run_id="mock-terminal-conjunction",
            )

        path_bindings = lambda result: [
            tuple((name, value.identity_key) for name, value in sorted(row.bindings.items()))
            for row in result.path_result.rows
        ]
        self.assertEqual(
            path_bindings(ordinary.execution),
            path_bindings(fused.execution),
        )
        self.assertEqual(
            ordinary.execution.constrained_result.emitted_ids,
            fused.execution.constrained_result.emitted_ids,
        )
        self.assertEqual(fused.execution.constrained_result.emitted_ids, ("m.alice",))
        self.assertEqual(ordinary.agent.execution_query_counts, [1, 2])
        self.assertEqual(fused.agent.execution_query_counts, [1, 1])
        self.assertEqual(len(ordinary.adapter.calls), 3)
        self.assertEqual(len(fused.adapter.calls), 2)
        self.assertEqual(fused.adapter.calls[-1]["direction"], "conjunction")
        fused_row = fused.execution.constrained_result.rows[0]
        self.assertEqual(len(fused_row.source_query_ids), 2)
        self.assertEqual(len(fused_row.source_row_ids), 2)
        query_event = next(
            event for event in fused.execution.trace.events
            if event["event_type"] == "query_completed"
        )
        self.assertEqual(
            {relation["relation_id"] for relation in query_event["relation_ids"]},
            {"rel.nationality", "rel.profession"},
        )
        self.assertEqual(len(query_event["atom_provenance_by_row"][0]["atom_sources"]), 2)
        observed_terminal_row_id = query_event["returned_row_ids"][0]
        self.assertIn(observed_terminal_row_id, fused_row.source_row_ids)
        self.assertTrue(all(
            source["physical_triple_observed"] is False
            for source in query_event["atom_provenance_by_row"][0]["atom_sources"]
        ))
        self.assertEqual(fused.execution.trace.validate(), [])

    def test_mock_sparql_seed_without_snapshot_token_fails_closed_before_terminal_queries(self):
        create_connection, socket_connect = _network_forbidden()
        with create_connection, socket_connect:
            run = build_mock_sparql_cor_run(
                include_snapshot_token=False,
                run_id="synthetic-cor-mock-sparql-no-snapshot-001",
            )

        self.assertEqual(run.answer["action"], "INCOMPLETE_EXECUTION")
        self.assertEqual(run.answer["results"], [])
        self.assertEqual(
            run.agent.reasoning_candidates,
            ["Alice Example", "Blair Example", "Cara Example"],
        )
        self.assertEqual(run.execution.path_result.emitted_ids, ("m.alice", "m.blair", "m.cara"))
        self.assertEqual(run.execution.constrained_result.state.value, "failed")
        self.assertEqual(run.execution.constrained_result.emitted_ids, ())
        self.assertEqual(len(run.adapter.calls), 1)
        self.assertEqual(run.agent.execution_query_counts, [1, 0])
        self.assertEqual(run.agent.direct_fallback_calls, 0)
        self.assertEqual(_OfflineLLM.calls, 0)

        context = next(
            event for event in run.execution.trace.events
            if event["event_type"] == "execution_context"
        )
        self.assertIsNone(context["adapter_snapshot_sha256"])
        self.assertFalse(context["snapshot_consistent"])
        self.assertFalse(context["path_seed_reused"])
        self.assertEqual(context["total_adapter_query_count"], 0)
        self.assertEqual(
            sum(event["event_type"] == "query_completed" for event in run.execution.trace.events),
            0,
        )
        self.assertEqual(run.execution.trace.validate(), [])

    def test_mock_sparql_transport_executes_mixed_direction_two_and_three_hop_paths(self):
        create_connection, socket_connect = _network_forbidden()
        with create_connection, socket_connect:
            two_hop = build_mock_sparql_two_hop_run()
            three_hop = build_mock_sparql_three_hop_run()

        self.assertEqual(two_hop.answer["action"], "Stop")
        self.assertEqual(two_hop.execution.path_result.emitted_ids, ("m.manager1", "m.manager2"))
        self.assertEqual(two_hop.execution.constrained_result.emitted_ids, ("m.manager1",))
        self.assertEqual(two_hop.answer["results"], [{"id": "m.manager1", "name": "Manager One"}])
        self.assertEqual(two_hop.agent.execution_query_counts, [1, 2, 2])
        self.assertEqual(len(two_hop.adapter.calls), 5)
        self.assertIn(
            ("rel.employer", "reverse"),
            {(call["relation_id"], call["direction"]) for call in two_hop.adapter.calls},
        )
        self.assertIn(
            ("rel.manager", "forward"),
            {(call["relation_id"], call["direction"]) for call in two_hop.adapter.calls},
        )

        self.assertEqual(three_hop.answer["action"], "Stop")
        self.assertEqual(three_hop.execution.path_result.emitted_ids, ("m.city1", "m.city2"))
        self.assertEqual(three_hop.execution.constrained_result.emitted_ids, ("m.city1",))
        self.assertEqual(three_hop.answer["results"], [{"id": "m.city1", "name": "City One"}])
        self.assertEqual(three_hop.agent.execution_query_counts, [1, 2, 3, 2])
        self.assertEqual(len(three_hop.adapter.calls), 8)
        three_hop_directions = {
            (call["relation_id"], call["direction"]) for call in three_hop.adapter.calls
        }
        self.assertTrue({
            ("rel.employer", "reverse"),
            ("rel.manager", "forward"),
            ("rel.located_in", "forward"),
        }.issubset(three_hop_directions))
        self.assertEqual(_OfflineLLM.calls, 0)
        self.assertEqual(two_hop.agent.direct_fallback_calls, 0)
        self.assertEqual(three_hop.agent.direct_fallback_calls, 0)
        self.assertTrue(all(not item.trace.validate() for item in two_hop.agent.executions))
        self.assertTrue(all(not item.trace.validate() for item in three_hop.agent.executions))

    def test_mock_sparql_values_filter_removes_unrelated_rows_and_caps_fail_closed(self):
        create_connection, socket_connect = _network_forbidden()
        with create_connection, socket_connect:
            path_truncated = build_mock_sparql_truncated_path_run()
            constraint_filtered = build_mock_sparql_truncated_constraint_run()
            constraint_truncated = build_mock_sparql_truncated_constraint_run(
                binding_pushdown=False,
                run_id="synthetic-cor-mock-sparql-unbound-test-control-001",
            )

        self.assertEqual(path_truncated.answer["action"], "INCOMPLETE_EXECUTION")
        self.assertEqual(path_truncated.execution.path_result.state.value, "truncated")
        self.assertEqual(path_truncated.agent.reasoning_calls, 0)
        self.assertEqual(path_truncated.agent.execution_query_counts, [1])
        self.assertEqual(len(path_truncated.adapter.calls), 1)
        self.assertEqual(path_truncated.answer["results"], [])

        self.assertEqual(constraint_filtered.answer["action"], "Stop")
        self.assertEqual(constraint_filtered.execution.path_result.state.value, "complete")
        self.assertEqual(constraint_filtered.execution.constrained_result.state.value, "complete")
        self.assertEqual(
            constraint_filtered.answer["results"],
            [{"id": "m.alice", "name": "Alice Example"}],
        )
        self.assertEqual(constraint_filtered.agent.reasoning_calls, 1)
        self.assertEqual(constraint_filtered.agent.execution_query_counts, [1, 1])
        self.assertEqual(len(constraint_filtered.adapter.calls), 2)
        pushed_events = [
            event for event in constraint_filtered.execution.trace.events
            if event.get("event_type") == "query_completed"
            and event.get("binding_pushdown", {}).get("applied")
        ]
        self.assertEqual(len(pushed_events), 1)

        self.assertEqual(constraint_truncated.answer["action"], "INCOMPLETE_EXECUTION")
        self.assertEqual(constraint_truncated.execution.path_result.state.value, "complete")
        self.assertEqual(constraint_truncated.execution.constrained_result.state.value, "truncated")
        self.assertEqual(constraint_truncated.agent.reasoning_calls, 1)
        self.assertEqual(constraint_truncated.agent.execution_query_counts, [1, 1])
        self.assertEqual(len(constraint_truncated.adapter.calls), 2)
        self.assertEqual(constraint_truncated.answer["results"], [])
        self.assertEqual(path_truncated.agent.direct_fallback_calls, 0)
        self.assertEqual(constraint_truncated.agent.direct_fallback_calls, 0)
        self.assertEqual(constraint_filtered.agent.direct_fallback_calls, 0)
        self.assertTrue(all(not item.trace.validate() for item in path_truncated.agent.executions))
        self.assertTrue(all(not item.trace.validate() for item in constraint_truncated.agent.executions))
        self.assertTrue(all(not item.trace.validate() for item in constraint_filtered.agent.executions))

    def test_reasoner_selected_names_are_restricted_to_executor_approved_bindings(self):
        run = build_synthetic_run(
            run_id="synthetic-cor-selection-test-001",
            reasoning_answer_selection=("Cara Example", "Alice Example", "Unapproved Name"),
        )
        self.assertEqual(run.execution.path_result.emitted_ids, ("m.alice", "m.blair", "m.cara"))
        self.assertEqual(run.execution.constrained_result.emitted_ids, ("m.alice",))
        self.assertEqual(run.answer["action"], "Stop")
        self.assertEqual(run.answer["results"], [{"id": "m.alice", "name": "Alice Example"}])
        self.assertEqual(run.agent.direct_fallback_calls, 0)

    def test_complete_empty_constraint_result_returns_without_direct_generation(self):
        run = build_synthetic_run(
            run_id="synthetic-cor-empty-constraint-test-001",
            answer_constraints=(
                RelationAtom(
                    Variable("answer", ValueKind.URI),
                    "rel.profession",
                    BindingValue.uri("m.doctor"),
                ),
            ),
        )
        self.assertEqual(run.execution.path_result.state.value, "complete")
        self.assertEqual(run.execution.constrained_result.state.value, "complete")
        self.assertEqual(run.execution.constrained_result.emitted_ids, ())
        self.assertEqual(run.answer["action"], "NO_RELATIONAL_ANSWER")
        self.assertEqual(run.answer["results"], [])
        self.assertEqual(run.answer["relational_execution"]["state"], "complete")
        self.assertEqual(run.agent.direct_fallback_calls, 0)
        self.assertEqual(_OfflineLLM.calls, 0)

    def test_same_display_name_keeps_each_executor_approved_uri_binding(self):
        run = build_synthetic_run(
            run_id="synthetic-cor-duplicate-name-test-001",
            answer_constraints=(
                RelationAtom(
                    Variable("answer", ValueKind.URI),
                    "rel.nationality",
                    BindingValue.uri("m.us"),
                ),
            ),
            reasoning_answer_selection=("Shared Person",),
            entity_names={
                "m.alice": "Shared Person",
                "m.blair": "Shared Person",
                "m.cara": "Cara Example",
            },
        )
        self.assertEqual(run.execution.constrained_result.emitted_ids, ("m.alice", "m.blair"))
        self.assertEqual(
            run.answer["results"],
            [
                {"id": "m.alice", "name": "Shared Person"},
                {"id": "m.blair", "name": "Shared Person"},
            ],
        )

    def test_truncated_path_execution_suppresses_terminal_answers_in_cor_path(self):
        create_connection, socket_connect = _network_forbidden()
        with create_connection, socket_connect:
            run = build_synthetic_run(row_limit=2)

        self.assertEqual(run.execution.path_result.state.value, "truncated")
        self.assertEqual(run.execution.constrained_result.state.value, "truncated")
        self.assertEqual(run.execution.constrained_result.observed_answers[0].value.value, "m.alice")
        self.assertEqual(run.execution.constrained_result.emitted_ids, ())
        self.assertEqual(run.answer["results"], [])
        self.assertEqual(run.answer["action"], "INCOMPLETE_EXECUTION")
        self.assertEqual(run.agent.reasoning_calls, 0)
        self.assertEqual(run.agent.direct_fallback_calls, 0)
        self.assertEqual(_OfflineLLM.calls, 0)
        self.assertEqual(
            run.answer["relational_execution"]["state"],
            "truncated",
        )

        terminal = next(
            event for event in run.execution.trace.events if event["event_type"] == "terminal_selection"
        )
        self.assertEqual(terminal["input_candidate_ids"], ["m.alice", "m.blair"])
        self.assertEqual(terminal["emitted_ids"], [])
        self.assertEqual(terminal["completeness"]["state"], "truncated")
        self.assertEqual(
            terminal["transformations"][0]["status"],
            "suppressed_incomplete_execution",
        )
        self.assertEqual(run.execution.trace.validate(), [])

    def test_constraints_apply_at_terminal_path_and_preserve_mixed_direction_prefix(self):
        class TwoHopAgent(OfflineConstrainedCoRAgent):
            def relation_search(self, topic_entity, relation_chain, sparql_history):
                self.relation_search_calls += 1
                if not relation_chain:
                    return [], ["rel.employer"]
                if len(relation_chain) == 1:
                    return ["rel.manager"], []
                return [], []

            def relation_prune(
                self,
                question,
                topic_entity,
                relation_chain,
                head_relations,
                tail_relations,
                prompt_history,
            ):
                self.relation_prune_calls += 1
                if not relation_chain and "rel.employer" in tail_relations:
                    return [Relation(id="rel.employer", score=1.0, left=False)]
                if len(relation_chain) == 1 and "rel.manager" in head_relations:
                    return [Relation(id="rel.manager", score=1.0, left=True)]
                return []

            def reasoning(
                self,
                question,
                topic_entity,
                relation_chain,
                target_entity_candidates,
                prompt_history,
                candidate_maxsize=None,
            ):
                self.reasoning_calls += 1
                self.reasoning_candidates = list(target_entity_candidates)
                self.reasoning_candidate_history.append(list(target_entity_candidates))
                if len(relation_chain) == 1:
                    if len(target_entity_candidates) == 2:
                        return "Forward", "both synthetic employees remain available", []
                    return "Stop", "prefix candidate was incorrectly narrowed", ["Alice Example"]
                return "Stop", "terminal synthetic answer path", []

        triples = (
            Triple(_uri("m.alice"), "rel.employer", _uri("m.acme")),
            Triple(_uri("m.blair"), "rel.employer", _uri("m.acme")),
            Triple(_uri("m.alice"), "rel.manager", _uri("m.manager1")),
            Triple(_uri("m.blair"), "rel.manager", _uri("m.manager2")),
            Triple(_uri("m.alice"), "rel.nationality", _uri("m.us")),
            Triple(_uri("m.blair"), "rel.nationality", _uri("m.ca")),
            Triple(_uri("m.manager1"), "rel.nationality", _uri("m.us")),
            Triple(_uri("m.manager2"), "rel.nationality", _uri("m.ca")),
            Triple(_uri("m.alice"), "rel.profession", _uri("m.actor")),
            Triple(_uri("m.blair"), "rel.profession", _uri("m.musician")),
            Triple(_uri("m.manager1"), "rel.profession", _uri("m.actor")),
            Triple(_uri("m.manager2"), "rel.profession", _uri("m.musician")),
        )
        names = {
            "m.alice": "Alice Example",
            "m.blair": "Blair Example",
            "m.manager1": "Manager One",
            "m.manager2": "Manager Two",
        }
        adapter = InMemoryGraphAdapter(triples)
        agent = TwoHopAgent(
            adapter=adapter,
            entity_names=names,
            run_id="synthetic-cor-two-hop-001",
            depth=2,
        )
        constraints = (
            RelationAtom(
                Variable("answer", ValueKind.URI),
                "rel.nationality",
                BindingValue.uri("m.us"),
            ),
            RelationAtom(
                Variable("answer", ValueKind.URI),
                "rel.profession",
                BindingValue.uri("m.actor"),
            ),
        )

        create_connection, socket_connect = _network_forbidden()
        with create_connection, socket_connect:
            answer = agent.answer(
                "Which synthetic managers are from the US and are actors?",
                [Entity(id="m.acme", name="Example Company")],
                relational_constraints=constraints,
            )

        self.assertEqual(answer["action"], "Stop")
        self.assertEqual(answer["results"], [{"id": "m.manager1", "name": "Manager One"}])
        self.assertEqual(
            agent.reasoning_candidate_history,
            [["Alice Example", "Blair Example"], ["Manager One", "Manager Two"]],
        )
        self.assertEqual(len(agent.executions), 3)
        prefix, intermediate, terminal = agent.executions
        self.assertEqual(prefix.path_result.emitted_ids, ("m.alice", "m.blair"))
        self.assertEqual(prefix.constrained_result.emitted_ids, ("m.alice", "m.blair"))
        self.assertEqual(intermediate.path_result.emitted_ids, ("m.manager1", "m.manager2"))
        self.assertEqual(intermediate.constrained_result.emitted_ids, ("m.manager1", "m.manager2"))
        self.assertEqual(terminal.path_result.emitted_ids, ("m.manager1", "m.manager2"))
        self.assertEqual(terminal.constrained_result.emitted_ids, ("m.manager1",))
        self.assertEqual(terminal.trace.validate(), [])
        self.assertEqual(agent.execution_query_counts, [1, 2, 2])
        self.assertEqual(len(adapter.calls), 5)

        eager_adapter = InMemoryGraphAdapter(triples)
        eager_counts = []
        root = Entity(id="m.acme", name="Example Company")
        chains = (
            [Relation(id="rel.employer", score=1.0, left=False)],
            [
                Relation(id="rel.employer", score=1.0, left=False),
                Relation(id="rel.manager", score=1.0, left=True),
            ],
        )
        for index, chain in enumerate(chains, start=1):
            calls_before = len(eager_adapter.calls)
            execute_cor_constraints(
                root,
                chain,
                constraints,
                eager_adapter,
                run_id=f"synthetic-cor-eager-cost-{index}",
            )
            eager_counts.append(len(eager_adapter.calls) - calls_before)
        self.assertEqual(eager_counts, [4, 6])
        self.assertEqual(sum(eager_counts), 10)

    def test_three_hop_cor_path_defers_predicates_and_preserves_terminal_id(self):
        create_connection, socket_connect = _network_forbidden()
        with create_connection, socket_connect:
            run = build_synthetic_three_hop_run()

        self.assertEqual(run.answer["action"], "Stop")
        self.assertEqual(run.answer["results"], [{"id": "m.city1", "name": "City One"}])
        self.assertEqual(
            run.agent.reasoning_candidate_history,
            [
                ["Alice Example", "Blair Example"],
                ["Manager One", "Manager Two"],
                ["City One", "City Two"],
            ],
        )
        self.assertEqual(run.agent.execution_query_counts, [1, 2, 3, 2])
        self.assertEqual(len(run.agent.executions), 4)
        self.assertEqual(
            [item["terminal_constraints_applied"] for item in run.answer["relational_execution"]["executions"]],
            [False, False, False, True],
        )
        self.assertTrue(all(not item.trace.validate() for item in run.agent.executions))

    def test_incomplete_terminal_constraints_suppress_final_answers(self):
        triples = (
            Triple(_uri("m.alice"), "rel.employer", _uri("m.acme")),
            Triple(_uri("m.blair"), "rel.employer", _uri("m.acme")),
            Triple(_uri("m.alice"), "rel.nationality", _uri("m.us")),
            Triple(_uri("m.blair"), "rel.nationality", _uri("m.ca")),
            Triple(_uri("m.alice"), "rel.profession", _uri("m.actor")),
            Triple(_uri("m.other1"), "rel.profession", _uri("m.actor")),
            Triple(_uri("m.other2"), "rel.profession", _uri("m.actor")),
            Triple(_uri("m.other3"), "rel.profession", _uri("m.actor")),
        )
        agent = OfflineConstrainedCoRAgent(
            adapter=InMemoryGraphAdapter(triples, row_limit=2),
            entity_names={"m.alice": "Alice Example", "m.blair": "Blair Example"},
            run_id="synthetic-cor-constraint-truncated-001",
        )
        constraints = (
            RelationAtom(
                Variable("answer", ValueKind.URI),
                "rel.nationality",
                BindingValue.uri("m.us"),
            ),
            RelationAtom(
                Variable("answer", ValueKind.URI),
                "rel.profession",
                BindingValue.uri("m.actor"),
            ),
        )

        create_connection, socket_connect = _network_forbidden()
        with create_connection, socket_connect:
            answer = agent.answer(
                "Which synthetic employees are from the US and are actors?",
                [Entity(id="m.acme", name="Example Company")],
                relational_constraints=constraints,
            )

        self.assertEqual(agent.last_execution.path_result.state.value, "complete")
        self.assertEqual(agent.last_execution.constrained_result.state.value, "truncated")
        self.assertEqual(answer["action"], "INCOMPLETE_EXECUTION")
        self.assertEqual(answer["results"], [])
        self.assertEqual(agent.reasoning_calls, 1)
        self.assertEqual(agent.direct_fallback_calls, 0)
        self.assertEqual(answer["relational_execution"]["state"], "truncated")
        self.assertEqual(agent.last_execution.trace.validate(), [])

    def test_path_binding_change_before_terminal_recheck_fails_closed(self):
        class ChangingSnapshotAgent(OfflineConstrainedCoRAgent):
            def reasoning(
                self,
                question,
                topic_entity,
                relation_chain,
                target_entity_candidates,
                prompt_history,
                candidate_maxsize=None,
            ):
                self.reasoning_calls += 1
                self.fixture_adapter.triples = (
                    *self.fixture_adapter.triples,
                    Triple(_uri("m.new"), "rel.employer", _uri("m.acme")),
                )
                return "Stop", "synthetic graph changed between executions", []

        adapter = InMemoryGraphAdapter(
            (
                Triple(_uri("m.alice"), "rel.employer", _uri("m.acme")),
                Triple(_uri("m.blair"), "rel.employer", _uri("m.acme")),
                Triple(_uri("m.alice"), "rel.nationality", _uri("m.us")),
                Triple(_uri("m.blair"), "rel.nationality", _uri("m.us")),
                Triple(_uri("m.alice"), "rel.profession", _uri("m.actor")),
                Triple(_uri("m.blair"), "rel.profession", _uri("m.actor")),
            )
        )
        agent = ChangingSnapshotAgent(
            adapter=adapter,
            entity_names={
                "m.alice": "Alice Example",
                "m.blair": "Blair Example",
                "m.new": "New Example",
            },
            run_id="synthetic-cor-snapshot-change-001",
        )
        create_connection, socket_connect = _network_forbidden()
        with create_connection, socket_connect:
            answer = agent.answer(
                "Which synthetic employees are from the US and are actors?",
                [Entity(id="m.acme", name="Example Company")],
                relational_constraints=(
                    RelationAtom(Variable("answer", ValueKind.URI), "rel.nationality", _uri("m.us")),
                    RelationAtom(Variable("answer", ValueKind.URI), "rel.profession", _uri("m.actor")),
                ),
            )

        self.assertEqual(answer["action"], "INCOMPLETE_EXECUTION")
        self.assertEqual(answer["results"], [])
        self.assertEqual(answer["relational_execution"]["state"], "inconsistent_snapshot")
        consistency = answer["relational_execution"]["snapshot_consistency"]
        self.assertEqual(consistency["status"], "mismatch")
        self.assertEqual(consistency["reasoner_path_ids"], ["m.alice", "m.blair"])
        self.assertEqual(consistency["terminal_path_ids"], ["m.alice", "m.blair"])
        self.assertNotEqual(
            consistency["path_seed_snapshot_sha256"],
            consistency["terminal_snapshot_sha256"],
        )
        self.assertEqual(
            [call["relation_id"] for call in adapter.calls],
            ["rel.employer"],
            "a changed snapshot must be rejected before terminal constraint queries",
        )
        self.assertEqual(agent.direct_fallback_calls, 0)
        self.assertEqual(len(answer["relational_execution"]["executions"]), 2)
        self.assertFalse(answer["relational_execution"]["executions"][1]["path_seed_reused"])
        self.assertEqual(agent.last_execution.trace.validate(), [])

    def test_path_compiler_preserves_each_cor_direction_and_answer_binding(self):
        plan = compile_cor_path(
            Entity(id="m.root", name="Root"),
            [
                Relation(id="rel.incoming", left=False),
                Relation(id="rel.outgoing", left=True),
            ],
        )
        self.assertEqual(plan.answer, Variable("answer", ValueKind.URI))
        self.assertEqual(
            plan.to_dict()["root"],
            {
                "node": "and",
                "left": {
                    "node": "relation",
                    "left": {
                        "kind": "constant",
                        **BindingValue.uri("m.root").to_dict(),
                    },
                    "relation_id": "rel.incoming",
                    "right": {"kind": "variable", "name": "path_1", "expected_kind": "uri"},
                    "direction": Direction.REVERSE.value,
                },
                "right": {
                    "node": "relation",
                    "left": {"kind": "variable", "name": "path_1", "expected_kind": "uri"},
                    "relation_id": "rel.outgoing",
                    "right": {"kind": "variable", "name": "answer", "expected_kind": "uri"},
                    "direction": Direction.FORWARD.value,
                },
            },
        )

    def test_constraint_must_join_on_the_compiled_answer_variable(self):
        with self.assertRaisesRegex(CoRIntegrationError, "answer variable"):
            compile_cor_path(
                Entity(id="m.root", name="Root"),
                [Relation(id="rel.path")],
                answer_constraints=(
                    RelationAtom(
                        Variable("other", ValueKind.URI),
                        "rel.constraint",
                        BindingValue.uri("m.value"),
                    ),
                ),
            )

    def test_reproducible_report_is_json_safe_and_separates_synthetic_evidence(self):
        record = run_synthetic_demo()
        self.assertEqual(record["schema"], "cor-relational-integration.v2")
        self.assertIn("not benchmark", record["evidence_scope"])
        self.assertEqual(
            record["candidate_reduction"],
            {
                "baseline_path_count": 3,
                "constrained_answer_count": 1,
                "removed_by_constraints": 2,
                "fraction_removed": 2 / 3,
                "interpreted_as": "synthetic candidate-set reduction only; not accuracy or benchmark gain",
            },
        )
        self.assertEqual(record["external_request_counts"], {"openai": 0, "graph": 0, "sparql": 0})
        self.assertEqual(record["trace_validation_errors"], [])
        self.assertEqual(record["incomplete_control"]["execution_state"], "truncated")
        self.assertEqual(record["incomplete_control"]["observed_candidate_ids"], ["m.alice", "m.blair"])
        self.assertEqual(record["incomplete_control"]["emitted_ids"], [])
        self.assertEqual(record["incomplete_control"]["cor_answer_results"], [])
        self.assertEqual(record["incomplete_control"]["cor_answer_action"], "INCOMPLETE_EXECUTION")
        self.assertEqual(record["incomplete_control"]["direct_generation_fallback_calls"], 0)
        self.assertEqual(record["incomplete_control"]["trace_validation_errors"], [])
        terminal_constraint_control = record["terminal_constraint_incomplete_control"]
        self.assertEqual(terminal_constraint_control["path_state"], "complete")
        self.assertEqual(terminal_constraint_control["execution_state"], "truncated")
        self.assertEqual(terminal_constraint_control["cor_answer_action"], "INCOMPLETE_EXECUTION")
        self.assertEqual(terminal_constraint_control["cor_answer_results"], [])
        self.assertGreaterEqual(terminal_constraint_control["reasoning_calls"], 1)
        self.assertEqual(terminal_constraint_control["direct_generation_fallback_calls"], 0)
        self.assertEqual(terminal_constraint_control["trace_validation_errors"], [])
        selection_control = record["reasoner_selection_control"]
        self.assertEqual(selection_control["cor_answer_action"], "Stop")
        self.assertEqual(selection_control["constraint_approved_ids"], ["m.alice"])
        self.assertEqual(
            selection_control["cor_answer_results"],
            [{"id": "m.alice", "name": "Alice Example"}],
        )
        self.assertEqual(selection_control["trace_validation_errors"], [])
        empty_control = record["empty_constraint_control"]
        self.assertEqual(empty_control["path_state"], "complete")
        self.assertEqual(empty_control["execution_state"], "complete")
        self.assertEqual(empty_control["emitted_ids"], [])
        self.assertEqual(empty_control["cor_answer_action"], "NO_RELATIONAL_ANSWER")
        self.assertEqual(empty_control["direct_generation_fallback_calls"], 0)
        self.assertEqual(empty_control["trace_validation_errors"], [])
        duplicate_name_control = record["duplicate_name_control"]
        self.assertEqual(duplicate_name_control["constraint_approved_ids"], ["m.alice", "m.blair"])
        self.assertEqual(
            [item["id"] for item in duplicate_name_control["cor_answer_results"]],
            ["m.alice", "m.blair"],
        )
        self.assertEqual(duplicate_name_control["trace_validation_errors"], [])
        query_comparison = record["two_hop_query_cost_comparison"]
        self.assertEqual(query_comparison["single_hop"]["terminal_only_query_calls_total"], 3)
        self.assertEqual(query_comparison["single_hop"]["eager_query_calls_total"], 4)
        self.assertEqual(query_comparison["single_hop"]["query_calls_avoided"], 1)
        self.assertEqual(query_comparison["deferred_terminal_only"]["query_calls_by_cor_execution"], [1, 2, 2])
        self.assertEqual(query_comparison["deferred_terminal_only"]["query_calls_total"], 5)
        self.assertEqual(query_comparison["eager_constraints_on_each_prefix"]["query_calls_by_prefix"], [4, 6])
        self.assertEqual(query_comparison["eager_constraints_on_each_prefix"]["query_calls_total"], 10)
        self.assertEqual(query_comparison["query_calls_avoided"], 5)
        self.assertEqual(record["coR_control_flow_calls"]["terminal_constraint_execution"], 1)
        three_hop = record["three_hop_query_cost_comparison"]
        self.assertEqual(three_hop["terminal_only"]["query_calls_by_cor_execution"], [1, 2, 3, 2])
        self.assertEqual(three_hop["terminal_only"]["query_calls_total"], 8)
        self.assertEqual(three_hop["eager_constraints_at_each_prefix"]["query_calls_by_prefix"], [4, 6, 8])
        self.assertEqual(three_hop["eager_constraints_at_each_prefix"]["query_calls_total"], 18)
        self.assertEqual(three_hop["query_calls_avoided"], 10)
        self.assertEqual(three_hop["terminal_only"]["answer_ids"], ["m.city1"])
        self.assertTrue(all(not item["trace_validation_errors"] for item in three_hop["execution_history"]))
        self.assertEqual(
            [event["event_type"] for event in record["trace"]],
            [
                "case_start",
                "execution_context",
                "plan_decision",
                "query_completed",
                "query_completed",
                "branch_merge",
                "branch_merge",
                "terminal_selection",
                "operational_accounting",
                "case_end",
            ],
        )
        # The review artifact can be serialized without a custom encoder.
        self.assertIn('"emitted_ids"', json.dumps(record, sort_keys=True))

    def test_constraints_without_executor_fail_closed_before_dfs(self):
        with patch.object(_cor_agent_module, "LLMAPI", _OfflineLLM):
            agent = _cor_agent_module.CoRAgent(backend=object())
        answer = agent.answer(
            "synthetic constrained question",
            [Entity(id="m.root", name="Root")],
            relational_constraints=(
                RelationAtom(
                    Variable("answer", ValueKind.URI),
                    "rel.required",
                    BindingValue.uri("m.value"),
                ),
            ),
        )
        self.assertEqual(answer["action"], "ERROR")
        self.assertEqual(answer["results"], [])
        self.assertIn("require a relational_executor_adapter", answer["reasoning_chains"])

    def test_default_cor_path_without_adapter_keeps_direct_generation_fallback(self):
        with patch.object(_cor_agent_module, "LLMAPI", _OfflineLLM):
            agent = _cor_agent_module.CoRAgent(backend=object())
        agent.relation_search = lambda **kwargs: ([], [])
        fallback_calls = []

        def direct_generation(*, question, prompt_history):
            fallback_calls.append(question)
            return "legacy fallback answer"

        agent.generate_directly = direct_generation
        answer = agent.answer(
            "unconstrained default-path question",
            [Entity(id="m.root", name="Root")],
        )
        self.assertEqual(answer["action"], "generate_directly")
        self.assertEqual(answer["results"], ["legacy fallback answer"])
        self.assertEqual(fallback_calls, ["unconstrained default-path question"])


if __name__ == "__main__":
    unittest.main()
