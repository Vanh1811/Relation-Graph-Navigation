"""Compile CoR relation paths and constraints into typed relational execution."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from typing import Sequence

from chain_of_relations.schema import Entity, Relation

from diagnostics.trace_contract import TraceContractError, TraceRecorder
from relational.bindings import BindingRow, BindingValue, CompletenessState, ValueKind
from relational.comparisons import ComparisonOperator
from relational.executor import ExecutionResult, QueryAdapter, RelationalExecutor
from relational.memory_adapter import AtomStatistics, InMemoryGraphAdapter
from relational.plan import (
    And,
    Compare,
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
class CoRPathSeed:
    """Typed path rows plus the plan and graph snapshot that produced them."""

    path_result: ExecutionResult
    source_plan_sha256: str
    relation_ids: tuple[str, ...]
    snapshot_sha256: str | None

    def __post_init__(self) -> None:
        if not isinstance(self.path_result, ExecutionResult):
            raise TypeError("path_result must be an ExecutionResult")
        for name, value in (("source_plan_sha256", self.source_plan_sha256),):
            if not isinstance(value, str) or len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
                raise ValueError(f"{name} must be a lowercase SHA-256 digest")
        if self.snapshot_sha256 is not None and (
            not isinstance(self.snapshot_sha256, str)
            or len(self.snapshot_sha256) != 64
            or any(char not in "0123456789abcdef" for char in self.snapshot_sha256)
        ):
            raise ValueError("snapshot_sha256 must be a lowercase SHA-256 digest or None")
        if isinstance(self.relation_ids, str):
            raise TypeError("relation_ids must be a sequence of relation IDs, not a string")
        relation_ids = tuple(self.relation_ids)
        if not relation_ids or any(not isinstance(value, str) or not value.strip() for value in relation_ids):
            raise ValueError("relation_ids must contain non-empty relation IDs")
        object.__setattr__(self, "relation_ids", relation_ids)


@dataclass(frozen=True, slots=True)
class CoRRelationalExecution:
    """Evidence returned by one offline CoR-path plus constraint execution."""

    source_plan: RelationalPlan
    decision: JoinOrderDecision
    path_result: ExecutionResult
    constrained_result: ExecutionResult
    trace: TraceRecorder
    path_seed: CoRPathSeed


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


def compile_cor_path_with_comparison(
    topic_entity: Entity,
    relation_chain: Sequence[Relation],
    *,
    comparison_variable: Variable,
    operator: ComparisonOperator,
    value: BindingValue,
    answer_constraints: Sequence[RelationAtom] = (),
) -> RelationalPlan:
    """Compile a CoR path and a typed comparison over one bound variable.

    The variable must be produced by the grounded path or its relation
    constraints. This compiler never invents or selects relation predicates.
    """
    if not isinstance(comparison_variable, Variable):
        raise CoRIntegrationError("comparison_variable must be a Variable")
    base = compile_cor_path(
        topic_entity,
        relation_chain,
        answer_constraints=answer_constraints,
    )
    if comparison_variable.name not in base.variables:
        raise CoRIntegrationError("comparison variable is not bound by the CoR path constraints")
    try:
        root = Compare(
            input=base.root,
            variable=comparison_variable,
            operator=operator,
            value=value,
        )
        return RelationalPlan(root=root, answer=base.answer)
    except (TypeError, ValueError) as exc:
        raise CoRIntegrationError("comparison does not match the typed CoR path") from exc


def compile_cor_constraints(answer_constraints: Sequence[RelationAtom]) -> RelationalPlan:
    """Compile terminal filters alone; runtime path rows provide ``answer``."""
    checked_constraints = tuple(answer_constraints)
    if not checked_constraints:
        raise CoRIntegrationError("at least one answer constraint is required")
    for atom in checked_constraints:
        if not isinstance(atom, RelationAtom):
            raise CoRIntegrationError("answer_constraints must contain RelationAtom objects")
        if ANSWER_VARIABLE.name not in variables_in(atom):
            raise CoRIntegrationError("every answer constraint must bind the CoR answer variable")
    return RelationalPlan(root=_and_all(checked_constraints), answer=ANSWER_VARIABLE)


def _decision_event(
    decision: JoinOrderDecision,
    source_plan: RelationalPlan,
    *,
    hint_source: str,
) -> dict[str, object]:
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
        "hint_source": hint_source,
    }


def _row_set_sha256(rows: Sequence[BindingRow]) -> str:
    payload = [row.to_trace_dict() for row in rows]
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _bound_statistics_for_atoms(
    adapter: QueryAdapter,
    atoms: Sequence[RelationAtom],
    *,
    binding_rows: Sequence[Mapping[str, BindingValue]],
    binding_variables: Sequence[str],
) -> dict[str, AtomStatistics]:
    """Estimate candidate atoms in one batch when the adapter supports it.

    The optional batch hook returns a mapping keyed by ``relation_atom_key``.
    Adapters without that capability retain the established per-atom hook.
    """
    atoms_by_key = {relation_atom_key(atom): atom for atom in atoms}
    hook_name, hook = _preferred_bound_statistics_hook(
        adapter,
        ("statistics_for_bound_many", "statistics_for_bound"),
    )
    if hook_name == "statistics_for_bound_many":
        batch_hook = hook
        result = batch_hook(
            tuple(atoms_by_key.values()),
            binding_rows=binding_rows,
            binding_variables=binding_variables,
        )
        if not isinstance(result, Mapping):
            raise CoRIntegrationError("statistics_for_bound_many must return an atom-keyed mapping")
        if set(result) != set(atoms_by_key):
            raise CoRIntegrationError("statistics_for_bound_many returned an incomplete or unknown atom set")
        statistics_by_atom = dict(result)
        if any(not isinstance(stats, AtomStatistics) for stats in statistics_by_atom.values()):
            raise CoRIntegrationError("statistics_for_bound_many values must be AtomStatistics")
        return statistics_by_atom

    if hook_name != "statistics_for_bound" or not callable(hook):
        raise CoRIntegrationError("adapter does not provide statistics_for_bound")
    statistics_by_atom = {
        atom_key: hook(
            atom,
            binding_rows=binding_rows,
            binding_variables=binding_variables,
        )
        for atom_key, atom in atoms_by_key.items()
    }
    if any(not isinstance(stats, AtomStatistics) for stats in statistics_by_atom.values()):
        raise CoRIntegrationError("statistics_for_bound values must be AtomStatistics")
    return statistics_by_atom


def _preferred_bound_statistics_hook(
    adapter: QueryAdapter,
    names: Sequence[str] = (
        "statistics_for_bound_candidates",
        "statistics_for_bound_many",
        "statistics_for_bound",
    ),
) -> tuple[str | None, object | None]:
    """Choose the most specifically implemented statistics hook.

    A subclass can inherit the production SPARQL batch hook while providing
    its own fixture or backend-specific single/batch estimator. Prefer the
    hook defined closest to the concrete adapter; ties favor the richer batch
    interface. This keeps inherited defaults from shadowing explicit adapter
    behavior.
    """
    instance_methods = getattr(adapter, "__dict__", {})
    method_mro = type(adapter).__mro__
    choices: list[tuple[int, int, str, object]] = []
    for priority, name in enumerate(names):
        hook = getattr(adapter, name, None)
        if not callable(hook):
            continue
        if name in instance_methods:
            owner_depth = -1
        else:
            owner_depth = next(
                (index for index, owner in enumerate(method_mro) if name in owner.__dict__),
                len(method_mro),
            )
        choices.append((owner_depth, priority, name, hook))
    if not choices:
        return None, None
    _, _, name, hook = min(choices)
    return name, hook


def _input_binding_variable_names(
    binding_rows: Sequence[Mapping[str, BindingValue]],
) -> set[str]:
    if not binding_rows:
        return {ANSWER_VARIABLE.name}
    schemas = {frozenset(row) for row in binding_rows}
    if len(schemas) != 1:
        raise CoRIntegrationError("bound statistics require a consistent input binding schema")
    return set(next(iter(schemas)))


def _bound_statistics_for_candidates(
    adapter: QueryAdapter,
    atoms: Sequence[RelationAtom],
    *,
    binding_rows: Sequence[Mapping[str, BindingValue]],
) -> tuple[dict[str, AtomStatistics], dict[str, tuple[str, ...]]]:
    """Estimate each atom using every variable it shares with input bindings.

    A batch hook accepts one binding-variable signature per call. Grouping by
    each candidate's actual shared-variable signature keeps a single batch for
    the common case while avoiding accidental fan-out on variables absent from
    an atom.
    """
    if not binding_rows:
        # A complete empty binding table has an exact zero match count for
        # every candidate; no adapter scan or synthetic variable input is needed.
        return (
            {
                relation_atom_key(atom): AtomStatistics(0, {})
                for atom in atoms
            },
            {relation_atom_key(atom): () for atom in atoms},
        )

    available_variables = _input_binding_variable_names(binding_rows)

    atoms_by_binding_signature: dict[tuple[str, ...], list[RelationAtom]] = {}
    for atom in atoms:
        shared_variables = tuple(sorted(set(variables_in(atom)) & available_variables))
        if not shared_variables:
            raise CoRIntegrationError(
                "bound statistics require each candidate to share an input variable"
            )
        atoms_by_binding_signature.setdefault(shared_variables, []).append(atom)

    statistics_by_atom: dict[str, AtomStatistics] = {}
    binding_variables_by_atom: dict[str, tuple[str, ...]] = {}
    hook_name, candidate_batch_hook = _preferred_bound_statistics_hook(adapter)
    if hook_name == "statistics_for_bound_candidates":
        atoms_by_key = {relation_atom_key(atom): atom for atom in atoms}
        result = candidate_batch_hook(
            tuple(atoms_by_key.values()),
            binding_rows=binding_rows,
            binding_variables_by_atom={
                relation_atom_key(atom): signature
                for signature, candidates in atoms_by_binding_signature.items()
                for atom in candidates
            },
        )
        if not isinstance(result, Mapping):
            raise CoRIntegrationError("statistics_for_bound_candidates must return an atom-keyed mapping")
        if set(result) != set(atoms_by_key):
            raise CoRIntegrationError("statistics_for_bound_candidates returned an incomplete or unknown atom set")
        statistics_by_atom = dict(result)
        if any(not isinstance(stats, AtomStatistics) for stats in statistics_by_atom.values()):
            raise CoRIntegrationError("statistics_for_bound_candidates values must be AtomStatistics")
        for signature, candidates in atoms_by_binding_signature.items():
            binding_variables_by_atom.update({
                relation_atom_key(atom): signature
                for atom in candidates
            })
        return statistics_by_atom, binding_variables_by_atom

    for binding_variables, candidates in atoms_by_binding_signature.items():
        statistics_by_atom.update(_bound_statistics_for_atoms(
            adapter,
            candidates,
            binding_rows=binding_rows,
            binding_variables=binding_variables,
        ))
        binding_variables_by_atom.update({
            relation_atom_key(atom): binding_variables
            for atom in candidates
        })
    return statistics_by_atom, binding_variables_by_atom


def _execute_iterative_bound_constraints(
    adapter: QueryAdapter,
    constraints: Sequence[RelationAtom],
    *,
    initial_rows: Sequence[BindingRow],
    initial_state: CompletenessState,
    binding_pushdown: bool,
    run_id: str,
    initial_bound_statistics: dict[str, AtomStatistics] | None = None,
    max_feedback_batches: int | None = None,
) -> tuple[ExecutionResult, list[dict[str, object]], tuple[str, ...], tuple[int, ...]]:
    """Replan remaining atoms from each completed, observed intermediate join."""
    if not any(callable(getattr(adapter, name, None)) for name in (
        "statistics_for_bound_candidates", "statistics_for_bound_many", "statistics_for_bound",
    )):
        raise CoRIntegrationError("adapter does not provide statistics_for_bound")
    if initial_state != CompletenessState.COMPLETE:
        raise CoRIntegrationError("iterative bound planning requires a complete input binding set")

    source_atoms = tuple(constraints)
    source_keys = tuple(relation_atom_key(atom) for atom in source_atoms)
    if len(set(source_keys)) != len(source_keys):
        raise CoRIntegrationError("iterative bound planning requires unique constraint atoms")
    source_indexes = {key: index for index, key in enumerate(source_keys)}
    remaining = list(source_atoms)
    current_rows = tuple(initial_rows)
    current_state = initial_state
    adaptive_steps: list[dict[str, object]] = []
    executed_atoms: list[RelationAtom] = []
    execution_events: list[dict[str, object]] = []
    feedback_batch_step_indexes: list[int] = []
    cached_ranked_keys: list[str] | None = None
    cached_ranking_source_step: int | None = None
    final_segment: ExecutionResult | None = None

    for step_index in range(len(source_atoms)):
        selection_source: str | None = None
        ranking_source_step_index: int | None = None
        if max_feedback_batches is not None:
            if len(remaining) == 1:
                selection_source = "singleton"
            elif step_index == 0:
                selection_source = "path_conditioned"
                ranking_source_step_index = step_index
            elif len(feedback_batch_step_indexes) < max_feedback_batches:
                selection_source = "fresh_feedback"
                ranking_source_step_index = step_index
            else:
                selection_source = "cached_order"
                ranking_source_step_index = cached_ranking_source_step
                if cached_ranked_keys is None or cached_ranking_source_step is None:
                    raise CoRIntegrationError("bounded feedback has no ranked order to reuse")

        binding_rows = tuple(row.bindings for row in current_rows)
        estimates: dict[str, int] = {}
        distinct: dict[str, dict[str, int]] = {}
        frequencies: dict[str, dict[str, dict[BindingValue, int]]] = {}
        statistics_by_atom = {
            atom_key: initial_bound_statistics[atom_key]
            for atom in remaining
            if step_index == 0
            and initial_bound_statistics is not None
            and (atom_key := relation_atom_key(atom)) in initial_bound_statistics
        }
        available_binding_variables = _input_binding_variable_names(binding_rows)
        bound_variables_by_atom = {
            relation_atom_key(atom): tuple(sorted(
                set(variables_in(atom)) & available_binding_variables
            ))
            for atom in remaining
            if binding_rows and relation_atom_key(atom) in statistics_by_atom
        }
        if selection_source != "cached_order":
            atoms_to_estimate = [
                atom for atom in remaining
                if relation_atom_key(atom) not in statistics_by_atom
            ]
            if atoms_to_estimate and len(remaining) > 1:
                fresh_statistics, fresh_binding_variables = _bound_statistics_for_candidates(
                    adapter,
                    atoms_to_estimate,
                    binding_rows=binding_rows,
                )
                statistics_by_atom.update(fresh_statistics)
                bound_variables_by_atom.update(fresh_binding_variables)
        for atom in remaining:
            atom_key = relation_atom_key(atom)
            statistics = statistics_by_atom.get(atom_key)
            if statistics is None:
                if len(remaining) != 1 and selection_source != "cached_order":
                    raise CoRIntegrationError("bound statistics are missing for a planner choice")
                # Cached ordering does not claim these are current-row estimates.
                estimates[atom_key] = 0
                distinct[atom_key] = {}
                frequencies[atom_key] = {}
            else:
                if not isinstance(statistics, AtomStatistics):
                    raise CoRIntegrationError("bound statistics values must be AtomStatistics")
                estimates[atom_key] = statistics.row_count
                distinct[atom_key] = dict(statistics.distinct_values_by_variable)
                frequencies[atom_key] = {
                    variable: dict(counts)
                    for variable, counts in statistics.value_frequencies_by_variable.items()
                }

        if selection_source == "cached_order":
            remaining_keys = {relation_atom_key(atom) for atom in remaining}
            ranked_keys = [key for key in cached_ranked_keys or () if key in remaining_keys]
            if len(ranked_keys) != len(remaining_keys):
                raise CoRIntegrationError("cached feedback order does not cover every remaining constraint")
            atoms_by_key = {relation_atom_key(atom): atom for atom in remaining}
            ranked_atoms = [atoms_by_key[key] for key in ranked_keys]
        else:
            remaining_plan = RelationalPlan(root=_and_all(remaining), answer=ANSWER_VARIABLE)
            decision = optimize_conjunction(
                remaining_plan,
                estimated_rows_by_atom=estimates,
                distinct_counts_by_atom=distinct,
                value_frequencies_by_atom=frequencies,
            )
            ranked_atoms = _flatten_atoms(decision.plan.root)
            ranked_keys = [relation_atom_key(atom) for atom in ranked_atoms]
            if selection_source in {"path_conditioned", "fresh_feedback"}:
                cached_ranked_keys = list(ranked_keys)
                cached_ranking_source_step = step_index
            if selection_source == "fresh_feedback":
                feedback_batch_step_indexes.append(step_index)
        selected_atom = ranked_atoms[0]
        selected_key = relation_atom_key(selected_atom)
        candidates = [
            {
                "atom_key": relation_atom_key(atom),
                "relation_id": atom.relation_id,
                "source_plan_index": source_indexes[relation_atom_key(atom)],
                "bound_match_row_estimate": (
                    estimates[relation_atom_key(atom)]
                    if relation_atom_key(atom) in statistics_by_atom
                    else None
                ),
                "bound_statistics_input_variables": list(
                    bound_variables_by_atom.get(relation_atom_key(atom), ())
                ),
                "selected": relation_atom_key(atom) == selected_key,
            }
            for atom in sorted(remaining, key=lambda item: source_indexes[relation_atom_key(item)])
        ]
        segment_plan = RelationalPlan(root=selected_atom, answer=ANSWER_VARIABLE)
        segment = RelationalExecutor(
            adapter,
            execution_id=f"{run_id}-adaptive-step-{step_index + 1}",
            binding_pushdown=binding_pushdown,
        ).execute(
            segment_plan,
            initial_rows=current_rows,
            initial_variable=ANSWER_VARIABLE.name,
            initial_state=current_state,
        )
        adaptive_step: dict[str, object] = {
                "step_index": step_index,
                "input_row_count": len(current_rows),
                "input_rows_sha256": _row_set_sha256(current_rows),
                "candidates": candidates,
                "selected_atom_key": selected_key,
                "selected_relation_id": selected_atom.relation_id,
                "output_row_count": len(segment.rows),
                "output_rows_sha256": _row_set_sha256(segment.rows),
                "state": segment.state.value,
            }
        if max_feedback_batches is not None:
            adaptive_step.update(
                selection_source=selection_source,
                ranked_remaining_atom_keys=ranked_keys,
                ranking_source_step_index=ranking_source_step_index,
            )
        adaptive_steps.append(adaptive_step)
        executed_atoms.append(selected_atom)
        execution_events.extend(
            event for event in segment.events if event.get("event_type") != "terminal_selection"
        )
        final_segment = segment
        current_rows = segment.rows
        current_state = segment.state
        remaining = [atom for atom in remaining if relation_atom_key(atom) != selected_key]
        if current_state != CompletenessState.COMPLETE:
            break

    if final_segment is None or not executed_atoms:
        raise CoRIntegrationError("iterative bound planner did not execute a constraint")
    final_terminal = next(
        (event for event in final_segment.events if event.get("event_type") == "terminal_selection"),
        None,
    )
    if final_terminal is None:
        raise CoRIntegrationError("iterative constraint execution omitted terminal evidence")
    execution_events.append(final_terminal)
    execution_plan = RelationalPlan(root=_and_all(executed_atoms), answer=ANSWER_VARIABLE)
    combined_result = ExecutionResult(
        plan_sha256=execution_plan.sha256,
        state=final_segment.state,
        rows=final_segment.rows,
        observed_answers=final_segment.observed_answers,
        emitted_answers=final_segment.emitted_answers,
        events=tuple(execution_events),
    )
    return (
        combined_result,
        adaptive_steps,
        tuple(atom.relation_id for atom in executed_atoms),
        tuple(feedback_batch_step_indexes),
    )


def execute_cor_constraints(
    topic_entity: Entity,
    relation_chain: Sequence[Relation],
    answer_constraints: Sequence[RelationAtom],
    adapter: QueryAdapter,
    *,
    run_id: str = "synthetic-cor-run-001",
    path_seed: CoRPathSeed | None = None,
    binding_pushdown: bool = True,
    conjunction_pushdown: bool = False,
    use_bound_statistics: bool = False,
    use_iterative_bound_statistics: bool = False,
    max_iterative_bound_statistics_batches: int | None = None,
) -> CoRRelationalExecution:
    """Execute a CoR path and its answer constraints, with a complete trace.

    Any adapter satisfying the typed query contract can execute the plan. Exact
    fixture statistics are used when the adapter provides ``statistics_for``;
    otherwise the planner receives no selectivity hints. Seed reuse requires
    the adapter to expose a stable SHA-256 snapshot token. The opt-in
    ``use_bound_statistics`` path asks a capable adapter to estimate each
    constraint against the already observed complete CoR path bindings. An
    optional ``statistics_for_bound_candidates`` hook receives a per-atom map
    of shared binding variables in one batch. The older
    ``statistics_for_bound_many`` hook handles candidates with a common
    signature; heterogeneous signatures are grouped, with the per-atom hook
    retained as fallback.
    ``use_iterative_bound_statistics`` replans remaining atoms from each
    completed join's actual typed rows. An explicit
    ``max_iterative_bound_statistics_batches`` caps post-join estimator passes;
    cached ranked atoms execute in order after the cap is reached. ``None``
    retains the established unlimited opt-in behavior.
    """
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("run_id must be a non-empty string")
    if type(use_bound_statistics) is not bool:
        raise ValueError("use_bound_statistics must be a boolean")
    if type(conjunction_pushdown) is not bool:
        raise ValueError("conjunction_pushdown must be a boolean")
    if type(use_iterative_bound_statistics) is not bool:
        raise ValueError("use_iterative_bound_statistics must be a boolean")
    if max_iterative_bound_statistics_batches is not None and (
        not isinstance(max_iterative_bound_statistics_batches, int)
        or isinstance(max_iterative_bound_statistics_batches, bool)
        or max_iterative_bound_statistics_batches < 0
    ):
        raise ValueError("max_iterative_bound_statistics_batches must be a non-negative integer or None")
    if max_iterative_bound_statistics_batches is not None and (
        not use_bound_statistics or not use_iterative_bound_statistics
    ):
        raise ValueError("an explicit feedback-batch limit requires bound and iterative statistics")
    if conjunction_pushdown and (use_bound_statistics or use_iterative_bound_statistics):
        raise ValueError("conjunction pushdown cannot be combined with per-atom bound statistics")

    checked_constraints = tuple(answer_constraints)
    source_plan = compile_cor_path(topic_entity, relation_chain)
    if use_iterative_bound_statistics and checked_constraints:
        if not any(callable(getattr(adapter, name, None)) for name in (
            "statistics_for_bound_candidates", "statistics_for_bound_many", "statistics_for_bound",
        )):
            raise CoRIntegrationError("adapter does not provide statistics_for_bound")
        constraint_keys = tuple(relation_atom_key(atom) for atom in checked_constraints)
        if len(set(constraint_keys)) != len(constraint_keys):
            raise CoRIntegrationError("iterative bound planning requires unique constraint atoms")
    adapter_calls = getattr(adapter, "calls", None)
    calls_before = len(adapter_calls) if adapter_calls is not None else None
    request_attempts = getattr(adapter, "request_attempts", ())
    attempts_before = len(request_attempts) if isinstance(request_attempts, Sequence) else 0
    seed_provided = path_seed is not None
    terminal_plan = compile_cor_constraints(checked_constraints) if checked_constraints else None

    if path_seed is not None and not checked_constraints:
        raise CoRIntegrationError("a path seed can only be reused for terminal answer constraints")

    if path_seed is None:
        path_result = None
        if checked_constraints:
            path_result = RelationalExecutor(
                adapter,
                execution_id=f"{run_id}-path",
                binding_pushdown=binding_pushdown,
            ).execute(source_plan)
        constrained_plan = compile_cor_path(
            topic_entity,
            relation_chain,
            answer_constraints=checked_constraints,
        )
        planning_plan = constrained_plan
    else:
        path_result = path_seed.path_result
        constrained_plan = terminal_plan
        planning_plan = terminal_plan

    assert constrained_plan is not None and planning_plan is not None

    row_estimates: dict[str, int] = {}
    distinct_estimates: dict[str, dict[str, int]] = {}
    frequency_estimates = {}
    bound_statistics_by_atom: dict[str, AtomStatistics] = {}
    statistics_for = getattr(adapter, "statistics_for", None)
    hint_source = "none"
    statistics_hook_name, _ = _preferred_bound_statistics_hook(adapter)
    statistics_for_bound_candidates = (
        getattr(adapter, "statistics_for_bound_candidates", None)
        if statistics_hook_name == "statistics_for_bound_candidates"
        else None
    )
    bound_statistics_used = False
    bound_statistics_skipped = False
    if use_bound_statistics and checked_constraints:
        observed_path_result = path_seed.path_result if path_seed is not None else path_result
        if observed_path_result is None or observed_path_result.state != CompletenessState.COMPLETE:
            bound_statistics_skipped = True
        else:
            if statistics_hook_name is None:
                raise CoRIntegrationError("adapter does not provide statistics_for_bound")
            hint_source = f"{type(adapter).__name__}.{statistics_hook_name}"
            binding_rows = tuple(row.bindings for row in observed_path_result.rows)
            candidate_atoms = _flatten_atoms(planning_plan.root)
            bound_statistics_by_atom, _ = _bound_statistics_for_candidates(
                adapter,
                candidate_atoms,
                binding_rows=binding_rows,
            )
            for atom in candidate_atoms:
                atom_key = relation_atom_key(atom)
                stats = bound_statistics_by_atom[atom_key]
                row_estimates[atom_key] = stats.row_count
                distinct_estimates[atom_key] = dict(stats.distinct_values_by_variable)
                frequency_estimates[atom_key] = {
                    variable: dict(counts)
                    for variable, counts in stats.value_frequencies_by_variable.items()
                }
            bound_statistics_used = True
    if not bound_statistics_used and callable(statistics_for):
        hint_source = f"{type(adapter).__name__}.statistics_for"
        if bound_statistics_skipped:
            hint_source += " (bound statistics skipped for incomplete path)"
        for atom in _flatten_atoms(planning_plan.root):
            atom_key = relation_atom_key(atom)
            stats = statistics_for(atom)
            row_estimates[atom_key] = stats.row_count
            distinct_estimates[atom_key] = dict(stats.distinct_values_by_variable)
            frequency_estimates[atom_key] = {
                variable: dict(counts)
                for variable, counts in stats.value_frequencies_by_variable.items()
            }
    elif bound_statistics_skipped:
        hint_source = "bound_statistics_skipped_for_incomplete_path"

    decision = optimize_conjunction(
        planning_plan,
        estimated_rows_by_atom=row_estimates,
        distinct_counts_by_atom=distinct_estimates,
        value_frequencies_by_atom=frequency_estimates,
    )
    snapshot_sha256 = getattr(adapter, "snapshot_sha256", None)
    if callable(snapshot_sha256):
        snapshot_sha256 = snapshot_sha256()
    if not isinstance(snapshot_sha256, str) or len(snapshot_sha256) != 64 or any(
        character not in "0123456789abcdef" for character in snapshot_sha256
    ):
        snapshot_sha256 = None
    snapshot_consistent: bool | None = None
    adaptive_replan_steps: list[dict[str, object]] = []
    executed_relation_order: tuple[str, ...] = ()
    adaptive_feedback_batch_step_indexes: tuple[int, ...] = ()
    iterative_replan_used = False
    if path_seed is not None:
        expected_relation_ids = tuple(relation.id for relation in relation_chain)
        snapshot_consistent = (
            path_seed.source_plan_sha256 == source_plan.sha256
            and path_seed.relation_ids == expected_relation_ids
            and path_seed.snapshot_sha256 is not None
            and snapshot_sha256 is not None
            and path_seed.snapshot_sha256 == snapshot_sha256
        )
        initial_state = path_seed.path_result.state
        if not snapshot_consistent:
            initial_state = CompletenessState.FAILED
        if (
            use_iterative_bound_statistics
            and max_iterative_bound_statistics_batches != 0
            and checked_constraints
            and initial_state == CompletenessState.COMPLETE
        ):
            constrained_result, adaptive_replan_steps, executed_relation_order, adaptive_feedback_batch_step_indexes = (
                _execute_iterative_bound_constraints(
                    adapter,
                    checked_constraints,
                    initial_rows=path_seed.path_result.rows,
                    initial_state=initial_state,
                    binding_pushdown=binding_pushdown,
                    run_id=run_id,
                    initial_bound_statistics=(
                        bound_statistics_by_atom if bound_statistics_used else None
                    ),
                    max_feedback_batches=max_iterative_bound_statistics_batches,
                )
            )
            iterative_replan_used = True
        else:
            constrained_result = RelationalExecutor(
                adapter,
                execution_id=f"{run_id}-constrained",
                binding_pushdown=binding_pushdown,
                conjunction_pushdown=conjunction_pushdown and bool(checked_constraints),
            ).execute(
                decision.plan,
                initial_rows=path_seed.path_result.rows,
                initial_variable=ANSWER_VARIABLE.name,
                initial_state=initial_state,
            )
    else:
        if (
            use_iterative_bound_statistics
            and max_iterative_bound_statistics_batches != 0
            and checked_constraints
            and path_result is not None
            and path_result.state == CompletenessState.COMPLETE
        ):
            constrained_result, adaptive_replan_steps, executed_relation_order, adaptive_feedback_batch_step_indexes = (
                _execute_iterative_bound_constraints(
                    adapter,
                    checked_constraints,
                    initial_rows=path_result.rows,
                    initial_state=path_result.state,
                    binding_pushdown=binding_pushdown,
                    run_id=run_id,
                    initial_bound_statistics=(
                        bound_statistics_by_atom if bound_statistics_used else None
                    ),
                    max_feedback_batches=max_iterative_bound_statistics_batches,
                )
            )
            iterative_replan_used = True
        else:
            constrained_result = RelationalExecutor(
                adapter,
                execution_id=f"{run_id}-constrained",
                binding_pushdown=binding_pushdown,
                conjunction_pushdown=conjunction_pushdown and bool(checked_constraints),
            ).execute(decision.plan)
        if path_result is None:
            # A path-only prefix lookup needs one execution; do not repeat the same
            # relation chain merely to manufacture a second empty-constraint result.
            path_result = constrained_result

    assert path_result is not None
    if path_seed is None:
        path_seed = CoRPathSeed(
            path_result=path_result,
            source_plan_sha256=source_plan.sha256,
            relation_ids=tuple(relation.id for relation in relation_chain),
            snapshot_sha256=snapshot_sha256,
        )
    path_seed_reused = bool(
        seed_provided
        and snapshot_consistent
        and path_seed.path_result.state == CompletenessState.COMPLETE
        and path_seed.path_result.rows
    )

    if (
        path_result.state.value == "complete"
        and constrained_result.state.value == "complete"
        and not set(constrained_result.emitted_ids).issubset(path_result.emitted_ids)
    ):
        raise CoRIntegrationError("constraint execution emitted an answer outside the complete CoR path result")

    config_payload = {
        "source_plan_sha256": source_plan.sha256,
        "selected_plan_sha256": decision.plan.sha256,
        "use_bound_statistics": use_bound_statistics,
        "use_iterative_bound_statistics": use_iterative_bound_statistics,
        "conjunction_pushdown": conjunction_pushdown and bool(checked_constraints),
    }
    if max_iterative_bound_statistics_batches is not None:
        config_payload["max_iterative_bound_statistics_batches"] = max_iterative_bound_statistics_batches
    config_hash = hashlib.sha256(
        json.dumps(config_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    source_path_query_count = sum(event["event_type"] == "query_completed" for event in path_result.events)
    path_query_count_this_call = 0 if seed_provided else source_path_query_count
    constrained_query_count = sum(
        event["event_type"] == "query_completed" for event in constrained_result.events
    )
    current_calls = getattr(adapter, "calls", None)
    if calls_before is not None and current_calls is not None:
        total_adapter_query_count = len(current_calls) - calls_before
    elif seed_provided:
        total_adapter_query_count = constrained_query_count
    elif path_result is constrained_result:
        total_adapter_query_count = constrained_query_count
    else:
        total_adapter_query_count = source_path_query_count + constrained_query_count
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
        execution_source=getattr(
            adapter,
            "execution_source",
            "fixed_in_memory_synthetic_triples"
            if isinstance(adapter, InMemoryGraphAdapter)
            else "typed_query_adapter",
        ),
        baseline_path_candidate_ids=list(path_result.emitted_ids),
        baseline_path_state=path_result.state.value,
        baseline_path_query_count=source_path_query_count,
        path_query_count_this_call=path_query_count_this_call,
        path_seed_provided=seed_provided,
        path_seed_reused=path_seed_reused,
        path_seed_row_count=len(path_seed.path_result.rows),
        path_seed_rows_sha256=_row_set_sha256(path_seed.path_result.rows),
        path_seed_state=path_seed.path_result.state.value,
        path_seed_source_plan_sha256=path_seed.source_plan_sha256,
        path_seed_execution_plan_sha256=path_seed.path_result.plan_sha256,
        path_seed_snapshot_sha256=path_seed.snapshot_sha256,
        adapter_snapshot_sha256=snapshot_sha256,
        snapshot_consistent=snapshot_consistent,
        path_seed_source_query_ids=list(dict.fromkeys(
            query_id for row in path_seed.path_result.rows for query_id in row.source_query_ids
        )),
        path_seed_source_row_ids=list(dict.fromkeys(
            row_id for row in path_seed.path_result.rows for row_id in row.source_row_ids
        )),
        constrained_query_count=constrained_query_count,
        total_adapter_query_count=total_adapter_query_count,
        terminal_constraints_applied=bool(checked_constraints),
        answer_constraint_count=len(checked_constraints),
        iterative_bound_statistics_requested=use_iterative_bound_statistics,
        iterative_bound_statistics_used=iterative_replan_used,
        conjunction_pushdown_requested=conjunction_pushdown and bool(checked_constraints),
        external_model_requests=0,
        external_graph_requests=0,
        benchmark_evaluation=False,
    )
    if not seed_provided and path_result is not constrained_result:
        append_execution_events(path_result, trace)
    plan_event = _decision_event(decision, planning_plan, hint_source=hint_source)
    if iterative_replan_used:
        adaptive_statistics_method = (
            statistics_hook_name or "statistics_for_bound"
        )
        plan_event.update(
            adaptive_replan_source=f"{type(adapter).__name__}.{adaptive_statistics_method}",
            adaptive_replan_by_step=adaptive_replan_steps,
            execution_relation_order=list(executed_relation_order),
            adaptive_execution_plan_sha256=constrained_result.plan_sha256,
        )
    if max_iterative_bound_statistics_batches is not None:
        plan_event.update(
            adaptive_feedback_batch_limit=max_iterative_bound_statistics_batches,
            adaptive_feedback_batches_used=len(adaptive_feedback_batch_step_indexes),
            adaptive_feedback_batch_step_indexes=list(adaptive_feedback_batch_step_indexes),
        )
        if not iterative_replan_used:
            plan_event.update(
                execution_relation_order=list(decision.planned_relation_ids),
                adaptive_execution_plan_sha256=constrained_result.plan_sha256,
            )
    trace.emit("plan_decision", **plan_event)
    append_execution_events(constrained_result, trace)
    current_request_attempts = getattr(adapter, "request_attempts", ())
    if not isinstance(current_request_attempts, Sequence):
        current_request_attempts = ()
    new_request_attempts = current_request_attempts[attempts_before:]
    for attempt in new_request_attempts:
        trace.record_request_attempt(
            service=str(attempt["service"]),
            request_id=str(attempt["request_id"]),
            attempt_no=int(attempt["attempt_no"]),
            outcome=str(attempt["outcome"]),
            query_sha256=attempt.get("query_sha256"),
            failure_reason=attempt.get("failure_reason"),
        )
    trace.record_accounting(
        llm_requests=0,
        sparql_attempts=sum(
            attempt.get("reservation_made") is True
            for attempt in new_request_attempts
        ),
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
        path_seed=path_seed,
    )
