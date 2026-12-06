"""Reproduce a shared-auxiliary-variable CoR feedback planning fixture."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Mapping, Sequence

from chain_of_relations.schema import Entity, Relation
from diagnostics.trace_contract import _validate_adaptive_replans
from integrations.cor_relational import CoRPathSeed, compile_cor_path, execute_cor_constraints
from relational.bindings import BindingValue, ValueKind
from relational.executor import RelationalExecutor
from relational.memory_adapter import AtomStatistics, InMemoryGraphAdapter, Triple
from relational.plan import Direction, RelationAtom, Variable, relation_atom_key


DATASET_SCOPE = "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts"
TOPIC = Entity(id="m.topic", name="Synthetic topic")
PATH = (Relation(id="rel.path", score=1.0, left=True),)
ANSWER = Variable("answer", ValueKind.URI)
ORGANIZATION = Variable("organization", ValueKind.URI)


class _AuxiliaryFeedbackAdapter(InMemoryGraphAdapter):
    """Exact synthetic estimator with counters and an answer-only ablation."""

    def __init__(self, triples: Sequence[Triple], *, ignore_auxiliary_bindings: bool):
        super().__init__(triples)
        self.ignore_auxiliary_bindings = ignore_auxiliary_bindings
        self.statistics_inputs: list[dict[str, object]] = []
        self.statistics_batch_count = 0
        self.statistics_triple_visits = 0
        self.statistics_atom_predicate_checks = 0

    def statistics_for_bound_candidates(
        self,
        atoms: Sequence[RelationAtom],
        *,
        binding_rows: Sequence[Mapping[str, BindingValue]],
        binding_variables_by_atom: Mapping[str, Sequence[str]],
    ) -> dict[str, AtomStatistics]:
        self.statistics_batch_count += 1
        candidates = tuple(atoms)
        atom_keys = {relation_atom_key(atom): atom for atom in candidates}
        variables_by_key = {
            key: tuple(binding_variables_by_atom[key])
            for key in atom_keys
        }
        effective_by_key = {
            key: (
                tuple(name for name in names if name == ANSWER.name)
                if self.ignore_auxiliary_bindings
                else names
            )
            for key, names in variables_by_key.items()
        }
        grouped_inputs = set(variables_by_key.values())
        grouped_effective = set(effective_by_key.values())
        self.statistics_inputs.append({
            "binding_variables": list(next(iter(grouped_inputs))) if len(grouped_inputs) == 1 else None,
            "effective_binding_variables": list(next(iter(grouped_effective))) if len(grouped_effective) == 1 else None,
            "binding_variables_by_relation": {
                atom_keys[key].relation_id: list(names)
                for key, names in variables_by_key.items()
            },
            "effective_binding_variables_by_relation": {
                atom_keys[key].relation_id: list(names)
                for key, names in effective_by_key.items()
            },
            "candidate_relation_ids": [atom.relation_id for atom in candidates],
        })
        unique_bindings_by_key = {
            key: {
                tuple(row[name].identity_key for name in effective_by_key[key]): row
                for row in binding_rows
            }
            for key in atom_keys
        }
        matched_counts = {key: 0 for key in atom_keys}
        distinct_values: dict[str, dict[str, set[BindingValue]]] = {key: {} for key in atom_keys}
        self.statistics_triple_visits += len(self.triples)
        for triple in self.triples:
            for atom_key, atom in atom_keys.items():
                self.statistics_atom_predicate_checks += 1
                if triple.relation_id != atom.relation_id:
                    continue
                left_value, right_value = (
                    (triple.subject, triple.object)
                    if atom.direction == Direction.FORWARD
                    else (triple.object, triple.subject)
                )
                row: dict[str, BindingValue] = {}
                if not (
                    self._bind(atom.left, left_value, row)
                    and self._bind(atom.right, right_value, row)
                ):
                    continue
                effective_names = effective_by_key[atom_key]
                if not any(
                    all(row.get(name) == binding.get(name) for name in effective_names)
                    for binding in unique_bindings_by_key[atom_key].values()
                ):
                    continue
                matched_counts[atom_key] += 1
                for name, value in row.items():
                    distinct_values[atom_key].setdefault(name, set()).add(value)

        return {
            atom_key: AtomStatistics(
                row_count=matched_counts[atom_key],
                distinct_values_by_variable={
                    name: len(values)
                    for name, values in distinct_values[atom_key].items()
                },
            )
            for atom_key in atom_keys
        }


def _fixture_adapter(*, ignore_auxiliary_bindings: bool) -> _AuxiliaryFeedbackAdapter:
    answer = BindingValue.uri("m.answer")
    triples = [Triple(BindingValue.uri(TOPIC.id), "rel.path", answer)]
    organizations = [BindingValue.uri(f"m.a_org_{index:02d}") for index in range(20)]
    triples.extend(Triple(answer, "rel.a", value) for value in organizations)
    triples.extend(
        Triple(answer, "rel.b", value)
        for value in [
            *organizations[:5],
            *(BindingValue.uri(f"m.b_extra_{index:03d}") for index in range(95)),
        ]
    )
    triples.extend(
        Triple(answer, "rel.c", value)
        for value in [
            *organizations[:10],
            *(BindingValue.uri(f"m.c_extra_{index:03d}") for index in range(40)),
        ]
    )
    return _AuxiliaryFeedbackAdapter(
        triples,
        ignore_auxiliary_bindings=ignore_auxiliary_bindings,
    )


def _constraints() -> tuple[RelationAtom, ...]:
    return tuple(
        RelationAtom(ANSWER, relation_id, ORGANIZATION, Direction.FORWARD)
        for relation_id in ("rel.a", "rel.b", "rel.c")
    )


def _run_strategy(*, ignore_auxiliary_bindings: bool) -> tuple[dict[str, object], list[dict[str, object]]]:
    adapter = _fixture_adapter(ignore_auxiliary_bindings=ignore_auxiliary_bindings)
    path_plan = compile_cor_path(TOPIC, PATH)
    path_result = RelationalExecutor(adapter, execution_id="auxiliary-path").execute(path_plan)
    path_seed = CoRPathSeed(
        path_result=path_result,
        source_plan_sha256=path_plan.sha256,
        relation_ids=tuple(relation.id for relation in PATH),
        snapshot_sha256=adapter.snapshot_sha256,
    )
    execution = execute_cor_constraints(
        TOPIC,
        PATH,
        _constraints(),
        adapter,
        run_id=("auxiliary-answer-only" if ignore_auxiliary_bindings else "auxiliary-shared-binding"),
        path_seed=path_seed,
        use_bound_statistics=True,
        use_iterative_bound_statistics=True,
        max_iterative_bound_statistics_batches=1,
    )
    plan_event = next(
        event for event in execution.trace.events
        if event["event_type"] == "plan_decision"
    )
    _validate_adaptive_replans(plan_event)
    steps = plan_event["adaptive_replan_by_step"]
    all_rows = execution.constrained_result.rows
    answer_counts: dict[str, int] = {}
    for value in execution.constrained_result.emitted_answers:
        answer_counts[value.value.value] = answer_counts.get(value.value.value, 0) + 1
    summary = {
        "planner_relation_order": list(plan_event["relation_order"]),
        "executed_relation_order": [step["selected_relation_id"] for step in steps],
        "initial_estimates": {
            item["relation_id"]: item["bound_match_row_estimate"]
            for item in steps[0]["candidates"]
        },
        "feedback_estimates": {
            item["relation_id"]: item["bound_match_row_estimate"]
            for item in steps[1]["candidates"]
        },
        "feedback_input_variables_by_relation": {
            item["relation_id"]: item["bound_statistics_input_variables"]
            for item in steps[1]["candidates"]
        },
        "intermediate_rows_after_each_join": [step["output_row_count"] for step in steps],
        "input_rows_at_each_decision": [step["input_row_count"] for step in steps],
        "terminal_row_count": len(all_rows),
        "terminal_organization_ids": sorted({row.bindings["organization"].value for row in all_rows}),
        "emitted_answer_multiplicity": answer_counts,
        "complete_lineage_query_counts": sorted({len(row.source_query_ids) for row in all_rows}),
        "complete_lineage_row_counts": sorted({len(row.source_row_ids) for row in all_rows}),
        "adapter_query_calls": len(adapter.calls),
        "statistics_batches": adapter.statistics_batch_count,
        "statistics_triple_visits": adapter.statistics_triple_visits,
        "statistics_atom_predicate_checks": adapter.statistics_atom_predicate_checks,
        "statistics_inputs": adapter.statistics_inputs,
        "trace_event_count": len(execution.trace.events),
        "trace_validation": "passed",
    }
    trace = [dict(event) for event in execution.trace.events]
    return summary, trace


def run_auxiliary_binding_feedback() -> tuple[dict[str, object], dict[str, object]]:
    answer_only, answer_only_trace = _run_strategy(ignore_auxiliary_bindings=True)
    shared, shared_trace = _run_strategy(ignore_auxiliary_bindings=False)
    if answer_only["terminal_organization_ids"] != shared["terminal_organization_ids"]:
        raise AssertionError("binding-aware feedback changed the exact terminal organizations")
    if answer_only["emitted_answer_multiplicity"] != shared["emitted_answer_multiplicity"]:
        raise AssertionError("binding-aware feedback changed the emitted answer multiplicity")
    if answer_only["adapter_query_calls"] != shared["adapter_query_calls"]:
        raise AssertionError("binding-aware feedback changed the number of adapter query calls")
    if shared["intermediate_rows_after_each_join"][1] >= answer_only["intermediate_rows_after_each_join"][1]:
        raise AssertionError("shared-variable feedback did not reduce the second join output")

    trace_record: dict[str, object] = {
        "schema": "cor-auxiliary-binding-feedback-traces.v1",
        "dataset_scope": DATASET_SCOPE,
        "scenarios": {
            "answer_only_estimates": answer_only_trace,
            "shared_variable_estimates": shared_trace,
        },
    }
    serialized_trace = (
        json.dumps(
            trace_record,
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")
    summary: dict[str, object] = {
        "schema": "cor-auxiliary-binding-feedback.v1",
        "dataset_scope": DATASET_SCOPE,
        "fixture": {
            "triples": 171,
            "path_candidates": 1,
            "constraint_count": 3,
            "shared_auxiliary_variable": "organization",
            "external_requests": {"graph": 0, "openai": 0, "sparql": 0},
        },
        "strategies": {
            "answer_only_estimates": answer_only,
            "shared_variable_estimates": shared,
        },
        "comparison": {
            "answer_only_second_feedback_estimates": answer_only["feedback_estimates"],
            "shared_variable_second_feedback_estimates": shared["feedback_estimates"],
            "answer_only_second_join_rows": answer_only["intermediate_rows_after_each_join"][1],
            "shared_variable_second_join_rows": shared["intermediate_rows_after_each_join"][1],
            "second_join_rows_saved": (
                answer_only["intermediate_rows_after_each_join"][1]
                - shared["intermediate_rows_after_each_join"][1]
            ),
            "terminal_rows_equal": answer_only["terminal_row_count"] == shared["terminal_row_count"],
            "terminal_answers_and_multiplicity_equal": (
                answer_only["emitted_answer_multiplicity"] == shared["emitted_answer_multiplicity"]
            ),
            "terminal_bindings_equal": (
                answer_only["terminal_organization_ids"] == shared["terminal_organization_ids"]
            ),
            "adapter_query_calls_equal": answer_only["adapter_query_calls"] == shared["adapter_query_calls"],
            "statistics_work_equal": (
                answer_only["statistics_triple_visits"] == shared["statistics_triple_visits"]
                and answer_only["statistics_atom_predicate_checks"]
                == shared["statistics_atom_predicate_checks"]
            ),
        },
        "trace_record_sha256": hashlib.sha256(serialized_trace).hexdigest(),
        "trace_record_bytes": len(serialized_trace),
        "limitations": [
            "This is one deliberately constructed synthetic overlap fixture, not a sample of CWQ question behavior.",
            "The graph and estimator are in-memory; visit counts are local loop counts, not endpoint cost or latency.",
            "The answer-only strategy is an ablation that deliberately ignores a bound variable already present in typed rows.",
            "No frozen-CWQ score, Fresh50 result, production endpoint behavior, or general benchmark gain is established.",
        ],
    }
    return summary, trace_record


def _write_json(path: Path, value: object) -> None:
    if path.exists():
        raise FileExistsError(f"refusing to overwrite existing output: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--trace-output", type=Path)
    args = parser.parse_args(argv)
    summary, traces = run_auxiliary_binding_feedback()
    if args.output:
        _write_json(args.output, summary)
    if args.trace_output:
        _write_json(args.trace_output, traces)
    if not args.output and not args.trace_output:
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
