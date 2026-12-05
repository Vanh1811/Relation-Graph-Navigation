"""Run the real CoRAgent answer loop over a deterministic synthetic graph."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import argparse
import importlib.util
import json
import sys
import types
from pathlib import Path
from unittest.mock import patch

from chain_of_relations.schema import Entity, Relation

from integrations.cor_relational import CoRRelationalExecution, execute_cor_constraints
from relational.bindings import BindingValue, ValueKind
from relational.memory_adapter import InMemoryGraphAdapter, Triple
from relational.plan import RelationAtom, Variable


class _ForbiddenExternalClient:
    def __init__(self, *args, **kwargs):
        raise AssertionError("external model and graph clients are disabled in this synthetic integration")


def _import_cor_agent():
    """Import repository CoR code while satisfying absent SDK imports inertly."""
    missing_modules: dict[str, types.ModuleType] = {}
    if importlib.util.find_spec("openai") is None:
        openai_stub = types.ModuleType("openai")
        openai_stub.OpenAI = _ForbiddenExternalClient
        missing_modules["openai"] = openai_stub
    if importlib.util.find_spec("SPARQLWrapper") is None:
        sparql_stub = types.ModuleType("SPARQLWrapper")
        sparql_stub.SPARQLWrapper = _ForbiddenExternalClient
        sparql_stub.JSON = "JSON"
        missing_modules["SPARQLWrapper"] = sparql_stub

    with patch.dict(sys.modules, missing_modules):
        from chain_of_relations.methods.cor import agent as cor_agent_module

    return cor_agent_module.CoRAgent, cor_agent_module


CoRAgent, _cor_agent_module = _import_cor_agent()


class _OfflineLLM:
    calls = 0

    def __init__(self, *args, **kwargs):
        pass

    def generate(self, *args, **kwargs):
        type(self).calls += 1
        raise AssertionError("the offline CoR fixture must not call an LLM")


@dataclass(frozen=True, slots=True)
class SyntheticCoRRun:
    adapter: InMemoryGraphAdapter
    agent: "OfflineConstrainedCoRAgent"
    answer: dict[str, object]
    execution: CoRRelationalExecution


class OfflineConstrainedCoRAgent(CoRAgent):
    """Use CoRAgent's DFS answer loop with synthetic discovery and execution."""

    def __init__(
        self,
        *,
        adapter: InMemoryGraphAdapter,
        entity_names: dict[str, str],
        run_id: str,
        depth: int = 1,
        reasoning_answer_selection: tuple[str, ...] = (),
    ) -> None:
        self.fixture_adapter = adapter
        self.entity_names = dict(entity_names)
        self.run_id = run_id
        self.reasoning_answer_selection = tuple(reasoning_answer_selection)
        self.last_execution: CoRRelationalExecution | None = None
        self.executions: list[CoRRelationalExecution] = []
        self.execution_invocation = 0
        self.relation_search_calls = 0
        self.relation_prune_calls = 0
        self.entity_search_calls = 0
        self.terminal_execution_calls = 0
        self.execution_query_counts: list[int] = []
        self.reasoning_calls = 0
        self.direct_fallback_calls = 0
        self.reasoning_candidates: list[str] = []
        self.reasoning_candidate_history: list[list[str]] = []
        _OfflineLLM.calls = 0
        with patch.object(_cor_agent_module, "LLMAPI", _OfflineLLM):
            super().__init__(
                model_name="offline-synthetic-fixture",
                relation_width=1,
                depth=depth,
                backend=object(),
                relational_executor_adapter=self._execute_relational_path,
            )

    def relation_search(self, topic_entity, relation_chain, sparql_history):
        self.relation_search_calls += 1
        if relation_chain:
            return [], []
        # CoR's tail set means candidates are reached against the subject side.
        return [], ["rel.employer"]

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
        if "rel.employer" not in tail_relations:
            return []
        return [Relation(id="rel.employer", score=1.0, left=False)]

    def _execute_relational_path(
        self,
        *,
        topic_entity,
        relation_chain,
        constraints,
        terminal=False,
        path_seed=None,
    ):
        self.entity_search_calls += 1
        self.execution_invocation += 1
        if terminal:
            self.terminal_execution_calls += 1
        calls_before = len(self.fixture_adapter.calls)
        self.last_execution = execute_cor_constraints(
            topic_entity,
            relation_chain,
            constraints if terminal else (),
            self.fixture_adapter,
            run_id=f"{self.run_id}-execution-{self.execution_invocation}",
            path_seed=path_seed,
        )
        self.execution_query_counts.append(len(self.fixture_adapter.calls) - calls_before)
        self.executions.append(self.last_execution)
        path_result = self.last_execution.path_result
        entity_ids = list(path_result.emitted_ids)
        entity_names = [self.entity_names.get(entity_id, entity_id) for entity_id in entity_ids]
        context = next(
            event for event in self.last_execution.trace.events
            if event["event_type"] == "execution_context"
        )
        result = {
            "entity_ids": entity_ids,
            "entity_names": entity_names,
            "literal_entities": [],
            "complete": path_result.state.value == "complete",
            "state": path_result.state.value,
            "trace": list(self.last_execution.trace.events),
            "path_seed": self.last_execution.path_seed,
            "path_seed_reused": context["path_seed_reused"],
            "snapshot_consistent": context["snapshot_consistent"],
            "snapshot_sha256": context["adapter_snapshot_sha256"],
            "path_seed_snapshot_sha256": context["path_seed_snapshot_sha256"],
        }
        if terminal:
            constraint_result = self.last_execution.constrained_result
            result.update(
                {
                    "constraint_entity_ids": list(constraint_result.emitted_ids),
                    "constraint_entity_names": [
                        self.entity_names.get(entity_id, entity_id)
                        for entity_id in constraint_result.emitted_ids
                    ],
                    "constraint_literal_entities": [],
                    "constraint_complete": constraint_result.state.value == "complete",
                    "constraint_state": constraint_result.state.value,
                }
            )
        return result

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
        return "Stop", "deterministic synthetic stop", list(self.reasoning_answer_selection)

    def generate_directly(self, question, prompt_history):
        self.direct_fallback_calls += 1
        return ""


class OfflineTwoHopCoRAgent(OfflineConstrainedCoRAgent):
    """Synthetic path that first reverses, then follows a forward relation."""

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


class OfflineThreeHopCoRAgent(OfflineConstrainedCoRAgent):
    """Synthetic reverse-forward-forward path for deeper scheduling checks."""

    def relation_search(self, topic_entity, relation_chain, sparql_history):
        self.relation_search_calls += 1
        if not relation_chain:
            return [], ["rel.employer"]
        if len(relation_chain) == 1:
            return ["rel.manager"], []
        if len(relation_chain) == 2:
            return ["rel.located_in"], []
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
        if len(relation_chain) == 2 and "rel.located_in" in head_relations:
            return [Relation(id="rel.located_in", score=1.0, left=True)]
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
        if len(relation_chain) < 3 and len(target_entity_candidates) == 2:
            return "Forward", "two synthetic candidates remain available", []
        if len(relation_chain) < 3:
            return "Stop", "prefix candidate was unexpectedly narrowed", ["City One"]
        return "Stop", "terminal synthetic city path", []


def _uri(value: str) -> BindingValue:
    return BindingValue.uri(value)


def _two_hop_fixture():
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
    constraints = (
        RelationAtom(
            Variable("answer", ValueKind.URI),
            "rel.nationality",
            _uri("m.us"),
        ),
        RelationAtom(
            Variable("answer", ValueKind.URI),
            "rel.profession",
            _uri("m.actor"),
        ),
    )
    chains = (
        (Relation(id="rel.employer", score=1.0, left=False),),
        (
            Relation(id="rel.employer", score=1.0, left=False),
            Relation(id="rel.manager", score=1.0, left=True),
        ),
    )
    names = {
        "m.alice": "Alice Example",
        "m.blair": "Blair Example",
        "m.manager1": "Manager One",
        "m.manager2": "Manager Two",
    }
    return triples, constraints, chains, names


def build_synthetic_two_hop_run(*, run_id: str = "synthetic-cor-two-hop-001") -> SyntheticCoRRun:
    triples, constraints, _, names = _two_hop_fixture()
    adapter = InMemoryGraphAdapter(triples)
    agent = OfflineTwoHopCoRAgent(
        adapter=adapter,
        entity_names=names,
        run_id=run_id,
        depth=2,
    )
    answer = agent.answer(
        "Which synthetic managers are from the US and are actors?",
        [Entity(id="m.acme", name="Example Company")],
        relational_constraints=constraints,
    )
    if agent.last_execution is None:
        raise AssertionError("CoRAgent did not reach the two-hop terminal execution")
    return SyntheticCoRRun(adapter, agent, answer, agent.last_execution)


def build_snapshot_mismatch_run(*, run_id: str = "synthetic-cor-snapshot-change-001") -> SyntheticCoRRun:
    """Mutate the graph after reasoning and verify the terminal seed is rejected."""
    triples, constraints, _, names = _two_hop_fixture()

    class ChangingSnapshotCoRAgent(OfflineConstrainedCoRAgent):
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

    adapter = InMemoryGraphAdapter(triples)
    names["m.new"] = "New Example"
    agent = ChangingSnapshotCoRAgent(
        adapter=adapter,
        entity_names=names,
        run_id=run_id,
    )
    answer = agent.answer(
        "Which synthetic employees are from the US and are actors?",
        [Entity(id="m.acme", name="Example Company")],
        relational_constraints=constraints,
    )
    if agent.last_execution is None:
        raise AssertionError("snapshot-change fixture did not reach terminal execution")
    return SyntheticCoRRun(adapter, agent, answer, agent.last_execution)


def _three_hop_fixture():
    triples = (
        Triple(_uri("m.alice"), "rel.employer", _uri("m.acme")),
        Triple(_uri("m.blair"), "rel.employer", _uri("m.acme")),
        Triple(_uri("m.alice"), "rel.manager", _uri("m.manager1")),
        Triple(_uri("m.blair"), "rel.manager", _uri("m.manager2")),
        Triple(_uri("m.manager1"), "rel.located_in", _uri("m.city1")),
        Triple(_uri("m.manager2"), "rel.located_in", _uri("m.city2")),
        Triple(_uri("m.city1"), "rel.country", _uri("m.us")),
        Triple(_uri("m.city2"), "rel.country", _uri("m.ca")),
        Triple(_uri("m.city1"), "rel.place_type", _uri("m.metro")),
        Triple(_uri("m.city2"), "rel.place_type", _uri("m.town")),
    )
    constraints = (
        RelationAtom(Variable("answer", ValueKind.URI), "rel.country", _uri("m.us")),
        RelationAtom(Variable("answer", ValueKind.URI), "rel.place_type", _uri("m.metro")),
    )
    chain = (
        Relation(id="rel.employer", score=1.0, left=False),
        Relation(id="rel.manager", score=1.0, left=True),
        Relation(id="rel.located_in", score=1.0, left=True),
    )
    prefixes = (chain[:1], chain[:2], chain)
    names = {
        "m.alice": "Alice Example",
        "m.blair": "Blair Example",
        "m.manager1": "Manager One",
        "m.manager2": "Manager Two",
        "m.city1": "City One",
        "m.city2": "City Two",
    }
    return triples, constraints, prefixes, names


def build_synthetic_three_hop_run(*, run_id: str = "synthetic-cor-three-hop-001") -> SyntheticCoRRun:
    triples, constraints, _, names = _three_hop_fixture()
    adapter = InMemoryGraphAdapter(triples)
    agent = OfflineThreeHopCoRAgent(
        adapter=adapter,
        entity_names=names,
        run_id=run_id,
        depth=3,
    )
    answer = agent.answer(
        "Which synthetic cities are in the US and are metro areas?",
        [Entity(id="m.acme", name="Example Company")],
        relational_constraints=constraints,
    )
    if agent.last_execution is None:
        raise AssertionError("CoRAgent did not reach the three-hop terminal execution")
    return SyntheticCoRRun(adapter, agent, answer, agent.last_execution)


def three_hop_query_cost_comparison() -> dict[str, object]:
    """Compare terminal-only and eager predicate schedules at depth three."""
    triples, constraints, prefixes, _ = _three_hop_fixture()
    deferred = build_synthetic_three_hop_run()
    eager_adapter = InMemoryGraphAdapter(triples)
    eager_counts = []
    eager_answer_ids: list[str] = []
    for index, chain in enumerate(prefixes, start=1):
        calls_before = len(eager_adapter.calls)
        eager_execution = execute_cor_constraints(
            Entity(id="m.acme", name="Example Company"),
            chain,
            constraints,
            eager_adapter,
            run_id=f"synthetic-cor-three-hop-eager-{index}",
        )
        eager_counts.append(len(eager_adapter.calls) - calls_before)
        eager_answer_ids = list(eager_execution.constrained_result.emitted_ids)

    deferred_total = sum(deferred.agent.execution_query_counts)
    eager_total = sum(eager_counts)
    deferred_ids = [item["id"] for item in deferred.answer.get("results", []) if isinstance(item, dict)]
    if deferred_ids != ["m.city1"] or eager_answer_ids != deferred_ids:
        raise AssertionError("three-hop query schedules must preserve the same synthetic answer ID")
    if deferred.agent.execution_query_counts != [1, 2, 3, 2] or eager_counts != [4, 6, 8]:
        raise AssertionError("three-hop adapter query counts differ from the measured fixture execution")
    history = [
        {
            **item,
            "trace_validation_errors": deferred.agent.executions[index].trace.validate(),
        }
        for index, item in enumerate(deferred.answer["relational_execution"]["executions"])
    ]
    if len(history) != 4 or [item["terminal_constraints_applied"] for item in history] != [False, False, False, True]:
        raise AssertionError("three-hop CoR history must defer constraints to the fourth execution")
    if any(item["trace_validation_errors"] for item in history):
        raise AssertionError("every three-hop CoR execution trace must validate")
    return {
        "evidence_scope": "same fixed synthetic graph; adapter atom calls; no benchmark or remote cost claim",
        "terminal_only": {
            "query_calls_by_cor_execution": list(deferred.agent.execution_query_counts),
            "query_calls_total": deferred_total,
            "answer_ids": deferred_ids,
        },
        "eager_constraints_at_each_prefix": {
            "query_calls_by_prefix": eager_counts,
            "query_calls_total": eager_total,
            "answer_ids": eager_answer_ids,
        },
        "query_calls_avoided": eager_total - deferred_total,
        "query_call_reduction_fraction": (eager_total - deferred_total) / eager_total,
        "execution_history": history,
    }


def two_hop_query_cost_comparison() -> dict[str, object]:
    """Measure terminal-only versus eager predicates on the same graph."""
    triples, constraints, chains, _ = _two_hop_fixture()
    root = Entity(id="m.acme", name="Example Company")
    single_deferred_adapter = InMemoryGraphAdapter(triples)
    single_prefix = execute_cor_constraints(
        root,
        chains[0],
        (),
        single_deferred_adapter,
        run_id="synthetic-cor-single-prefix",
    )
    single_prefix_count = len(single_deferred_adapter.calls)
    single_terminal = execute_cor_constraints(
        root,
        chains[0],
        constraints,
        single_deferred_adapter,
        run_id="synthetic-cor-single-terminal",
        path_seed=single_prefix.path_seed,
    )
    single_terminal_count = len(single_deferred_adapter.calls) - single_prefix_count
    single_eager_adapter = InMemoryGraphAdapter(triples)
    single_eager = execute_cor_constraints(
        root,
        chains[0],
        constraints,
        single_eager_adapter,
        run_id="synthetic-cor-single-eager",
    )
    single_eager_count = len(single_eager_adapter.calls)
    if single_prefix.path_result.emitted_ids != single_terminal.path_result.emitted_ids:
        raise AssertionError("single-hop terminal rerun changed the synthetic path bindings")
    if single_terminal.constrained_result.emitted_ids != single_eager.constrained_result.emitted_ids:
        raise AssertionError("single-hop deferred and eager executions disagree")

    deferred = build_synthetic_two_hop_run()
    eager_adapter = InMemoryGraphAdapter(triples)
    eager_counts = []
    eager_answer_ids: list[str] = []
    for index, chain in enumerate(chains, start=1):
        calls_before = len(eager_adapter.calls)
        eager_execution = execute_cor_constraints(
            Entity(id="m.acme", name="Example Company"),
            chain,
            constraints,
            eager_adapter,
            run_id=f"synthetic-cor-eager-prefix-{index}",
        )
        eager_counts.append(len(eager_adapter.calls) - calls_before)
        eager_answer_ids = list(eager_execution.constrained_result.emitted_ids)

    deferred_total = sum(deferred.agent.execution_query_counts)
    eager_total = sum(eager_counts)
    deferred_ids = [item["id"] for item in deferred.answer.get("results", []) if isinstance(item, dict)]
    if deferred_ids != ["m.manager1"] or eager_answer_ids != deferred_ids:
        raise AssertionError("deferred two-hop execution returned an unexpected synthetic answer")
    if deferred_total >= eager_total:
        raise AssertionError("terminal-only predicates did not reduce two-hop synthetic adapter queries")
    return {
        "evidence_scope": "same fixed synthetic graph; adapter calls only; no benchmark or remote cost claim",
        "single_hop": {
            "terminal_only_query_calls_by_execution": [single_prefix_count, single_terminal_count],
            "terminal_only_query_calls_total": single_prefix_count + single_terminal_count,
            "eager_query_calls_total": single_eager_count,
            "query_calls_avoided": single_eager_count - single_prefix_count - single_terminal_count,
            "answer_ids": list(single_terminal.constrained_result.emitted_ids),
        },
        "deferred_terminal_only": {
            "query_calls_by_cor_execution": list(deferred.agent.execution_query_counts),
            "query_calls_total": deferred_total,
            "terminal_constraint_executions": deferred.agent.terminal_execution_calls,
            "answer_ids": deferred_ids,
        },
        "eager_constraints_on_each_prefix": {
            "query_calls_by_prefix": eager_counts,
            "query_calls_total": eager_total,
            "answer_ids": eager_answer_ids,
        },
        "query_calls_avoided": eager_total - deferred_total,
        "query_call_reduction_fraction": (eager_total - deferred_total) / eager_total,
    }


def build_synthetic_run(
    *,
    row_limit: int | None = None,
    run_id: str = "synthetic-cor-run-001",
    answer_constraints: tuple[RelationAtom, ...] | None = None,
    reasoning_answer_selection: tuple[str, ...] = (),
    entity_names: dict[str, str] | None = None,
) -> SyntheticCoRRun:
    """Execute a company-to-employee path with two answer-side constraints."""
    triples = (
        Triple(_uri("m.alice"), "rel.employer", _uri("m.acme")),
        Triple(_uri("m.blair"), "rel.employer", _uri("m.acme")),
        Triple(_uri("m.cara"), "rel.employer", _uri("m.acme")),
        Triple(_uri("m.alice"), "rel.nationality", _uri("m.us")),
        Triple(_uri("m.blair"), "rel.nationality", _uri("m.us")),
        Triple(_uri("m.cara"), "rel.nationality", _uri("m.ca")),
        Triple(_uri("m.alice"), "rel.profession", _uri("m.actor")),
        Triple(_uri("m.blair"), "rel.profession", _uri("m.musician")),
        Triple(_uri("m.cara"), "rel.profession", _uri("m.actor")),
    )
    adapter = InMemoryGraphAdapter(triples, row_limit=row_limit)
    answer = Variable("answer", ValueKind.URI)
    constraints = (
        RelationAtom(answer, "rel.nationality", _uri("m.us")),
        RelationAtom(answer, "rel.profession", _uri("m.actor")),
    )
    if answer_constraints is not None:
        constraints = tuple(answer_constraints)
    names = {
        "m.alice": "Alice Example",
        "m.blair": "Blair Example",
        "m.cara": "Cara Example",
    }
    if entity_names is not None:
        names = dict(entity_names)
    agent = OfflineConstrainedCoRAgent(
        adapter=adapter,
        entity_names=names,
        run_id=run_id,
        reasoning_answer_selection=reasoning_answer_selection,
    )
    answer_result = agent.answer(
        "Which synthetic employees are from the US and are actors?",
        [Entity(id="m.acme", name="Example Company")],
        relational_constraints=constraints,
    )
    if agent.last_execution is None:
        raise AssertionError("CoRAgent did not reach its entity_search integration seam")
    return SyntheticCoRRun(
        adapter=adapter,
        agent=agent,
        answer=answer_result,
        execution=agent.last_execution,
    )


def build_terminal_constraint_truncated_run(
    *,
    run_id: str = "synthetic-cor-terminal-constraint-truncated-001",
) -> SyntheticCoRRun:
    """Keep the path complete while truncating a terminal constraint scan."""
    triples = (
        Triple(_uri("m.alice"), "rel.employer", _uri("m.acme")),
        Triple(_uri("m.blair"), "rel.employer", _uri("m.acme")),
        Triple(_uri("m.alice"), "rel.nationality", _uri("m.us")),
        Triple(_uri("m.blair"), "rel.nationality", _uri("m.ca")),
        Triple(_uri("m.alice"), "rel.profession", _uri("m.actor")),
        Triple(_uri("m.blair"), "rel.profession", _uri("m.musician")),
        Triple(_uri("m.other1"), "rel.profession", _uri("m.actor")),
        Triple(_uri("m.other2"), "rel.profession", _uri("m.actor")),
        Triple(_uri("m.other3"), "rel.profession", _uri("m.actor")),
    )
    adapter = InMemoryGraphAdapter(triples, row_limit=2)
    constraints = (
        RelationAtom(
            Variable("answer", ValueKind.URI),
            "rel.nationality",
            _uri("m.us"),
        ),
        RelationAtom(
            Variable("answer", ValueKind.URI),
            "rel.profession",
            _uri("m.actor"),
        ),
    )
    agent = OfflineConstrainedCoRAgent(
        adapter=adapter,
        entity_names={"m.alice": "Alice Example", "m.blair": "Blair Example"},
        run_id=run_id,
    )
    answer = agent.answer(
        "Which synthetic employees are from the US and are actors?",
        [Entity(id="m.acme", name="Example Company")],
        relational_constraints=constraints,
    )
    if agent.last_execution is None:
        raise AssertionError("CoRAgent did not reach the terminal constraint execution seam")
    return SyntheticCoRRun(
        adapter=adapter,
        agent=agent,
        answer=answer,
        execution=agent.last_execution,
    )


def run_synthetic_demo() -> dict[str, object]:
    """Return a stable, JSON-serializable integration record and full trace."""
    run = build_synthetic_run()
    execution = run.execution
    answer_ids = [
        str(item["id"])
        for item in run.answer.get("results", [])
        if isinstance(item, dict) and item.get("id")
    ]
    executor_ids = list(execution.constrained_result.emitted_ids)
    if answer_ids != executor_ids:
        raise AssertionError("CoRAgent's final IDs differ from complete relational executor IDs")

    baseline_count = len(execution.path_result.emitted_ids)
    constrained_count = len(executor_ids)
    candidate_reduction = None
    if baseline_count:
        candidate_reduction = (baseline_count - constrained_count) / baseline_count

    trace_errors = execution.trace.validate()
    if trace_errors:
        raise AssertionError(f"integration trace did not validate: {trace_errors}")
    execution_history = [
        {
            **item,
            "trace_validation_errors": run.agent.executions[index].trace.validate(),
        }
        for index, item in enumerate(run.answer["relational_execution"]["executions"])
    ]
    if len(execution_history) != 2 or [
        item["terminal_constraints_applied"] for item in execution_history
    ] != [False, True] or any(item["trace_validation_errors"] for item in execution_history):
        raise AssertionError("CoR must execute path discovery first and constraints only after Stop")
    complete_control_flow_calls = {
        "relation_search": run.agent.relation_search_calls,
        "relation_prune": run.agent.relation_prune_calls,
        "entity_search": run.agent.entity_search_calls,
        "terminal_constraint_execution": run.agent.terminal_execution_calls,
        "reasoning": run.agent.reasoning_calls,
        "llm_generate": _OfflineLLM.calls,
        "direct_generation_fallback": run.agent.direct_fallback_calls,
    }
    truncated = build_synthetic_run(
        row_limit=2,
        run_id="synthetic-cor-truncated-001",
    )
    truncated_terminal = next(
        event for event in truncated.execution.trace.events if event["event_type"] == "terminal_selection"
    )
    truncated_trace_errors = truncated.execution.trace.validate()
    if truncated_trace_errors or truncated.execution.constrained_result.emitted_ids:
        raise AssertionError("truncated CoR integration must validate and emit no terminal IDs")
    constraint_truncated = build_terminal_constraint_truncated_run()
    constraint_terminal = [
        event
        for event in constraint_truncated.execution.trace.events
        if event["event_type"] == "terminal_selection"
    ][-1]
    constraint_trace_errors = constraint_truncated.execution.trace.validate()
    if (
        constraint_truncated.execution.path_result.state.value != "complete"
        or constraint_truncated.execution.constrained_result.state.value != "truncated"
        or constraint_truncated.answer.get("action") != "INCOMPLETE_EXECUTION"
        or constraint_truncated.answer.get("results")
        or constraint_trace_errors
    ):
        raise AssertionError("incomplete terminal constraints must suppress CoR answers")
    selected = build_synthetic_run(
        run_id="synthetic-cor-selection-001",
        reasoning_answer_selection=("Cara Example", "Alice Example", "Unapproved Name"),
    )
    if selected.answer.get("results") != [{"id": "m.alice", "name": "Alice Example"}]:
        raise AssertionError("CoR selections must be restricted to typed constraint-approved answer IDs")
    empty = build_synthetic_run(
        run_id="synthetic-cor-empty-constraint-001",
        answer_constraints=(
            RelationAtom(
                Variable("answer", ValueKind.URI),
                "rel.profession",
                _uri("m.doctor"),
            ),
        ),
    )
    empty_trace_errors = empty.execution.trace.validate()
    if (
        empty.execution.path_result.state.value != "complete"
        or empty.execution.constrained_result.state.value != "complete"
        or empty.execution.constrained_result.emitted_ids
        or empty.answer.get("action") != "NO_RELATIONAL_ANSWER"
        or empty.answer.get("results")
        or empty.agent.direct_fallback_calls
        or empty_trace_errors
    ):
        raise AssertionError("complete empty constraints must return no answer without generation fallback")
    duplicate_name = build_synthetic_run(
        run_id="synthetic-cor-duplicate-name-001",
        answer_constraints=(
            RelationAtom(
                Variable("answer", ValueKind.URI),
                "rel.nationality",
                _uri("m.us"),
            ),
        ),
        reasoning_answer_selection=("Shared Person",),
        entity_names={
            "m.alice": "Shared Person",
            "m.blair": "Shared Person",
            "m.cara": "Cara Example",
        },
    )
    duplicate_ids = [item["id"] for item in duplicate_name.answer.get("results", [])]
    if duplicate_ids != ["m.alice", "m.blair"]:
        raise AssertionError("same-name executor bindings must retain their distinct URI IDs")
    query_cost_comparison = two_hop_query_cost_comparison()
    three_hop_cost_comparison = three_hop_query_cost_comparison()
    snapshot_mismatch = build_snapshot_mismatch_run()
    snapshot_mismatch_errors = [execution.trace.validate() for execution in snapshot_mismatch.agent.executions]
    if (
        snapshot_mismatch.answer.get("action") != "INCOMPLETE_EXECUTION"
        or snapshot_mismatch.answer.get("results")
        or snapshot_mismatch.answer.get("relational_execution", {}).get("state") != "inconsistent_snapshot"
        or snapshot_mismatch_errors != [[], []]
    ):
        raise AssertionError("a changed path between reasoning and terminal execution must fail closed")
    return {
        "schema": "cor-relational-integration.v2",
        "evidence_scope": "deterministic synthetic graph; not benchmark or accuracy evidence",
        "integration_point": "repository CoRAgent.answer -> entity_search -> typed relational executor",
        "question": run.answer.get("question"),
        "relation_chain": [
            {
                "relation_id": "rel.employer",
                "cor_left": False,
                "compiled_direction": "reverse",
            }
        ],
        "constraints": [
            {"variable": "answer", "relation_id": "rel.nationality", "constant": "m.us"},
            {"variable": "answer", "relation_id": "rel.profession", "constant": "m.actor"},
        ],
        "path_candidates": {
            "ids": list(execution.path_result.emitted_ids),
            "count": len(execution.path_result.emitted_ids),
            "state": execution.path_result.state.value,
        },
        "constrained_execution": {
            "ids": executor_ids,
            "count": len(executor_ids),
            "state": execution.constrained_result.state.value,
            "planned_relation_order": list(execution.decision.planned_relation_ids),
            "estimated_intermediate_rows": [
                {"relation_id": relation, "rows": rows}
                for relation, rows in execution.decision.estimated_intermediate_rows_by_step
            ],
            "synthetic_adapter_query_count": sum(
                event["event_type"] == "query_completed"
                for event in execution.constrained_result.events
            ),
            "terminal_adapter_query_count": run.agent.execution_query_counts[-1],
        },
        "adapter_query_count": len(run.adapter.calls),
        "execution_history": execution_history,
        "two_hop_query_cost_comparison": query_cost_comparison,
        "three_hop_query_cost_comparison": three_hop_cost_comparison,
        "snapshot_consistency": run.answer["relational_execution"]["snapshot_consistency"],
        "snapshot_mismatch_control": {
            "reasoner_path_ids": list(snapshot_mismatch.agent.executions[0].path_result.emitted_ids),
            "terminal_seed_path_ids": list(snapshot_mismatch.execution.path_result.emitted_ids),
            "terminal_query_calls_by_execution": list(snapshot_mismatch.agent.execution_query_counts),
            "path_seed_reused_by_execution": [
                item["path_seed_reused"]
                for item in snapshot_mismatch.answer["relational_execution"]["executions"]
            ],
            "execution_state": snapshot_mismatch.answer["relational_execution"]["state"],
            "snapshot_consistency": snapshot_mismatch.answer["relational_execution"]["snapshot_consistency"],
            "cor_answer_action": snapshot_mismatch.answer.get("action"),
            "cor_answer_results": snapshot_mismatch.answer.get("results", []),
            "direct_generation_fallback_calls": snapshot_mismatch.agent.direct_fallback_calls,
            "trace_validation_errors": snapshot_mismatch_errors,
        },
        "candidate_reduction": {
            "baseline_path_count": baseline_count,
            "constrained_answer_count": constrained_count,
            "removed_by_constraints": baseline_count - constrained_count,
            "fraction_removed": candidate_reduction,
            "interpreted_as": "synthetic candidate-set reduction only; not accuracy or benchmark gain",
        },
        "cor_answer": {
            "action": run.answer.get("action"),
            "results": run.answer.get("results", []),
            "reasoning_chain": run.answer.get("reasoning_chains"),
        },
        "reasoner_selection_control": {
            "selected_names": list(selected.agent.reasoning_answer_selection),
            "path_candidate_ids": list(selected.execution.path_result.emitted_ids),
            "constraint_approved_ids": list(selected.execution.constrained_result.emitted_ids),
            "cor_answer_action": selected.answer.get("action"),
            "cor_answer_results": selected.answer.get("results", []),
            "trace_validation_errors": selected.execution.trace.validate(),
        },
        "empty_constraint_control": {
            "path_state": empty.execution.path_result.state.value,
            "execution_state": empty.execution.constrained_result.state.value,
            "path_candidate_ids": list(empty.execution.path_result.emitted_ids),
            "emitted_ids": list(empty.execution.constrained_result.emitted_ids),
            "cor_answer_action": empty.answer.get("action"),
            "cor_answer_results": empty.answer.get("results", []),
            "direct_generation_fallback_calls": empty.agent.direct_fallback_calls,
            "trace_validation_errors": empty_trace_errors,
        },
        "duplicate_name_control": {
            "selected_names": list(duplicate_name.agent.reasoning_answer_selection),
            "constraint_approved_ids": list(duplicate_name.execution.constrained_result.emitted_ids),
            "cor_answer_action": duplicate_name.answer.get("action"),
            "cor_answer_results": duplicate_name.answer.get("results", []),
            "trace_validation_errors": duplicate_name.execution.trace.validate(),
        },
        "coR_control_flow_calls": complete_control_flow_calls,
        "external_request_counts": {"openai": 0, "graph": 0, "sparql": 0},
        "trace": list(execution.trace.events),
        "trace_validation_errors": trace_errors,
        "incomplete_control": {
            "path_state": truncated.execution.path_result.state.value,
            "execution_state": truncated.execution.constrained_result.state.value,
            "cor_answer_action": truncated.answer.get("action"),
            "observed_candidate_ids": truncated_terminal["input_candidate_ids"],
            "emitted_ids": truncated_terminal["emitted_ids"],
            "cor_answer_results": truncated.answer.get("results", []),
            "direct_generation_fallback_calls": truncated.agent.direct_fallback_calls,
            "llm_generate_calls": _OfflineLLM.calls,
            "trace": list(truncated.execution.trace.events),
            "trace_validation_errors": truncated_trace_errors,
        },
        "terminal_constraint_incomplete_control": {
            "path_state": constraint_truncated.execution.path_result.state.value,
            "execution_state": constraint_truncated.execution.constrained_result.state.value,
            "observed_candidate_ids": constraint_terminal["input_candidate_ids"],
            "emitted_ids": constraint_terminal["emitted_ids"],
            "cor_answer_action": constraint_truncated.answer.get("action"),
            "cor_answer_results": constraint_truncated.answer.get("results", []),
            "reasoning_calls": constraint_truncated.agent.reasoning_calls,
            "direct_generation_fallback_calls": constraint_truncated.agent.direct_fallback_calls,
            "trace": list(constraint_truncated.execution.trace.events),
            "trace_validation_errors": constraint_trace_errors,
        },
        "limitations": [
            "The graph and exact planner statistics are synthetic and hand-authored.",
            "Candidate reduction demonstrates constraint semantics, not benchmark accuracy.",
            "The live CoR source still uses its existing service interfaces outside this offline adapter.",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        help="write the deterministic review JSON to a new file (existing files are never overwritten)",
    )
    args = parser.parse_args()
    output = json.dumps(run_synthetic_demo(), ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    if args.output is None:
        print(output, end="")
        return
    with args.output.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(output)
    print(f"wrote {args.output}")


if __name__ == "__main__":
    main()
