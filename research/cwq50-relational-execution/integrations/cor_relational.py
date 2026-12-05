"""Compile CoR relation paths and constraints into typed relational execution."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from typing import Sequence

from chain_of_relations.schema import Entity, Relation

from diagnostics.trace_contract import TraceContractError, TraceRecorder
from relational.bindings import BindingValue, ValueKind
from relational.executor import ExecutionResult, RelationalExecutor
from relational.memory_adapter import InMemoryGraphAdapter
from relational.plan import (
    And,
    Direction,
    PlanNode,
    RelationAtom,
    RelationalPlan,
    Variable,
    relation_atom_key,
    variables_in,
)
from relational.planner import JoinOrderDecision, optimize_conjunction
from relational.trace_adapter import append_execution_events


ANSWER_VARIABLE = Variable("answer", ValueKind.URI)


class CoRIntegrationError(ValueError):
    """Raised when a CoR path or its answer constraints cannot be compiled."""


@dataclass(frozen=True, slots=True)
class CoRRelationalExecution:
    """Evidence returned by one offline CoR-path plus constraint execution."""

    source_plan: RelationalPlan
    decision: JoinOrderDecision
    path_result: ExecutionResult
    constrained_result: ExecutionResult
    trace: TraceRecorder


def _flatten_atoms(node: PlanNode) -> list[RelationAtom]:
    if isinstance(node, RelationAtom):
        return [node]
    if isinstance(node, And):
        return [*_flatten_atoms(node.left), *_flatten_atoms(node.right)]
    raise CoRIntegrationError("CoR path integration accepts conjunctive relation constraints only")


def _and_all(atoms: Sequence[RelationAtom]) -> PlanNode:
    if not atoms:
        raise CoRIntegrationError("a CoR path must contain at least one relation")
    node: PlanNode = atoms[0]
    for atom in atoms[1:]:
        node = And(node, atom)
    return node


def compile_cor_path(
    topic_entity: Entity,
    relation_chain: Sequence[Relation],
    *,
    answer_constraints: Sequence[RelationAtom] = (),
) -> RelationalPlan:
    """Translate CoR's directed path and constraints on its terminal binding.

    CoR's ``Relation.left`` means the next path variable is the graph object
    (forward); ``False`` means it is the graph subject (reverse). The topic
    entity becomes a typed URI constant, and the final path variable is named
    ``answer`` so constraint atoms join on the exact answer binding.
    """
    if not isinstance(topic_entity, Entity) or not isinstance(topic_entity.id, str) or not topic_entity.id.strip():
        raise CoRIntegrationError("topic_entity must have a non-empty entity ID")
    chain = tuple(relation_chain)
    if not chain:
        raise CoRIntegrationError("CoR relation chain must not be empty")

    root = BindingValue.uri(topic_entity.id)
    previous: BindingValue | Variable = root
    path_atoms: list[RelationAtom] = []
    for index, relation in enumerate(chain, start=1):
        if not isinstance(relation, Relation):
            raise CoRIntegrationError("relation_chain must contain CoR Relation objects")
        if not isinstance(relation.left, bool):
            raise CoRIntegrationError("CoR relation direction must be a boolean left flag")
        following = ANSWER_VARIABLE if index == len(chain) else Variable(f"path_{index}", ValueKind.URI)
        path_atoms.append(
            RelationAtom(
                left=previous,
                relation_id=relation.id,
                right=following,
                direction=Direction.FORWARD if relation.left else Direction.REVERSE,
            )
        )
        previous = following

    checked_constraints = tuple(answer_constraints)
    for atom in checked_constraints:
        if not isinstance(atom, RelationAtom):
            raise CoRIntegrationError("answer_constraints must contain RelationAtom objects")
        if ANSWER_VARIABLE.name not in variables_in(atom):
            raise CoRIntegrationError("every answer constraint must bind the CoR answer variable")

    return RelationalPlan(root=_and_all((*path_atoms, *checked_constraints)), answer=ANSWER_VARIABLE)


def _decision_event(decision: JoinOrderDecision, source_plan: RelationalPlan) -> dict[str, object]:
    selected_atoms = _flatten_atoms(decision.plan.root)
    return {
        "source_component": "cor_relational_bridge",
        "planner": "connectivity_cardinality_frequency_v1",
        "source_plan_sha256": source_plan.sha256,
        "selected_plan_sha256": decision.plan.sha256,
        "candidate_selection_by_step": [step.to_dict() for step in decision.candidate_selection_by_step],
        "atom_order": [relation_atom_key(atom) for atom in selected_atoms],
        "relation_order": [atom.relation_id for atom in selected_atoms],
        "row_count_hints_by_atom": dict(decision.estimate_by_atom),
        "distinct_count_hints_by_atom": {
            atom_key: dict(counts) for atom_key, counts in decision.distinct_counts_by_atom
        },
        "estimated_intermediate_rows_by_atom": [
            {"atom_key": atom_key, "estimated_rows": rows}
            for atom_key, rows in decision.estimated_intermediate_rows_by_atom
        ],
        "estimated_distinct_counts_by_atom_step": [
            {"atom_key": atom_key, "distinct_counts": dict(counts)}
            for atom_key, counts in decision.estimated_distinct_counts_by_atom_step
        ],
        "frequency_estimates_by_atom_step": [
            item.to_dict() for item in decision.frequency_estimates_by_atom_step
        ],
        "hint_source": "InMemoryGraphAdapter.statistics_for",
    }


def execute_cor_constraints(
    topic_entity: Entity,
    relation_chain: Sequence[Relation],
    answer_constraints: Sequence[RelationAtom],
    adapter: InMemoryGraphAdapter,
    *,
    run_id: str = "synthetic-cor-run-001",
) -> CoRRelationalExecution:
    """Execute a CoR path and its answer constraints, with a complete trace.

    The adapter is explicitly in-memory for this prototype. Statistics come
    from the same fixed graph and are exact for that fixture; no external
    backend, model, or cohort data is consulted.
    """
    if not isinstance(adapter, InMemoryGraphAdapter):
        raise TypeError("offline CoR integration requires an InMemoryGraphAdapter")
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("run_id must be a non-empty string")

    checked_constraints = tuple(answer_constraints)
    source_plan = compile_cor_path(topic_entity, relation_chain)
    path_result = None
    if checked_constraints:
        path_result = RelationalExecutor(adapter, execution_id=f"{run_id}-path").execute(source_plan)
    constrained_plan = compile_cor_path(
        topic_entity,
        relation_chain,
        answer_constraints=checked_constraints,
    )

    row_estimates: dict[str, int] = {}
    distinct_estimates: dict[str, dict[str, int]] = {}
    frequency_estimates = {}
    for atom in _flatten_atoms(constrained_plan.root):
        atom_key = relation_atom_key(atom)
        stats = adapter.statistics_for(atom)
        row_estimates[atom_key] = stats.row_count
        distinct_estimates[atom_key] = dict(stats.distinct_values_by_variable)
        frequency_estimates[atom_key] = {
            variable: dict(counts)
            for variable, counts in stats.value_frequencies_by_variable.items()
        }

    decision = optimize_conjunction(
        constrained_plan,
        estimated_rows_by_atom=row_estimates,
        distinct_counts_by_atom=distinct_estimates,
        value_frequencies_by_atom=frequency_estimates,
    )
    constrained_result = RelationalExecutor(
        adapter,
        execution_id=f"{run_id}-constrained",
    ).execute(decision.plan)
    if path_result is None:
        # A path-only prefix lookup needs one execution; do not repeat the same
        # relation chain merely to manufacture a second empty-constraint result.
        path_result = constrained_result

    if (
        path_result.state.value == "complete"
        and constrained_result.state.value == "complete"
        and not set(constrained_result.emitted_ids).issubset(path_result.emitted_ids)
    ):
        raise CoRIntegrationError("constraint execution emitted an answer outside the complete CoR path result")

    config_payload = {
        "source_plan_sha256": source_plan.sha256,
        "selected_plan_sha256": decision.plan.sha256,
    }
    config_hash = hashlib.sha256(
        json.dumps(config_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    path_query_count = sum(event["event_type"] == "query_completed" for event in path_result.events)
    constrained_query_count = sum(
        event["event_type"] == "query_completed" for event in constrained_result.events
    )
    total_adapter_query_count = (
        constrained_query_count
        if path_result is constrained_result
        else path_query_count + constrained_query_count
    )
    trace = TraceRecorder(
        dataset="synthetic_cor_relational_fixture",
        question_id="synthetic-cor-constraint-case-001",
        cohort_hash="synthetic-fixtures-v1",
        method="cor_with_typed_relational_executor",
        run_id=run_id,
        config_hash=config_hash,
        clock=lambda: datetime(2026, 12, 6, tzinfo=timezone.utc),
    )
    trace.emit(
        "execution_context",
        integration_point="CoRAgent.answer.entity_search",
        execution_source="fixed_in_memory_synthetic_triples",
        baseline_path_candidate_ids=list(path_result.emitted_ids),
        baseline_path_state=path_result.state.value,
        baseline_path_query_count=path_query_count,
        constrained_query_count=constrained_query_count,
        total_adapter_query_count=total_adapter_query_count,
        terminal_constraints_applied=bool(checked_constraints),
        answer_constraint_count=len(checked_constraints),
        external_model_requests=0,
        external_graph_requests=0,
        benchmark_evaluation=False,
    )
    if path_result is not constrained_result:
        append_execution_events(path_result, trace)
    trace.emit("plan_decision", **_decision_event(decision, constrained_plan))
    append_execution_events(constrained_result, trace)
    trace.record_accounting(
        llm_requests=0,
        sparql_attempts=0,
        retries=0,
        input_tokens=0,
        output_tokens=0,
        latency_ms=0.0,
        cost_usd=0.0,
        cost_source="synthetic_no_external_requests",
    )
    trace.finish(terminal_status=constrained_result.state.value)
    errors = trace.validate()
    if errors:
        raise TraceContractError(f"CoR relational integration trace failed validation: {errors}")

    return CoRRelationalExecution(
        source_plan=source_plan,
        decision=decision,
        path_result=path_result,
        constrained_result=constrained_result,
        trace=trace,
    )
