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
        self.relation_search_calls = 0
        self.relation_prune_calls = 0
        self.entity_search_calls = 0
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

    def _execute_relational_path(self, *, topic_entity, relation_chain, constraints):
        self.entity_search_calls += 1
        self.last_execution = execute_cor_constraints(
            topic_entity,
            relation_chain,
            constraints,
            self.fixture_adapter,
            run_id=self.run_id,
        )
        self.executions.append(self.last_execution)
        path_result = self.last_execution.path_result
        constraint_result = self.last_execution.constrained_result
        entity_ids = list(path_result.emitted_ids)
        entity_names = [self.entity_names.get(entity_id, entity_id) for entity_id in entity_ids]
        constraint_ids = list(constraint_result.emitted_ids)
        constraint_names = [self.entity_names.get(entity_id, entity_id) for entity_id in constraint_ids]
        return {
            "entity_ids": entity_ids,
            "entity_names": entity_names,
            "literal_entities": [],
            "complete": path_result.state.value == "complete",
            "state": path_result.state.value,
            "constraint_entity_ids": constraint_ids,
            "constraint_entity_names": constraint_names,
            "constraint_literal_entities": [],
            "constraint_complete": constraint_result.state.value == "complete",
            "constraint_state": constraint_result.state.value,
            "trace": list(self.last_execution.trace.events),
        }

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


def _uri(value: str) -> BindingValue:
    return BindingValue.uri(value)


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
    complete_control_flow_calls = {
        "relation_search": run.agent.relation_search_calls,
        "relation_prune": run.agent.relation_prune_calls,
        "entity_search": run.agent.entity_search_calls,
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
    constraint_terminal = next(
        event
        for event in constraint_truncated.execution.trace.events
        if event["event_type"] == "terminal_selection"
    )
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
    return {
        "schema": "cor-relational-integration.v1",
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
