"""Sweep CoR feedback planning over synthetic overlap patterns and scan work."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import socket
from typing import Any, Mapping, Sequence
from unittest.mock import patch

from chain_of_relations.schema import Entity
from diagnostics.offline_budgeted_sparql import OfflineBudgetedQueryExecutor
from diagnostics.offline_cor_chunk_stress import (
    _FixtureStatisticsSparqlAdapter,
    _lineage_rows,
    _uri,
)
from diagnostics.offline_cor_integration import (
    OfflineConstrainedCoRAgent,
    SyntheticCoRRun,
    _SyntheticSparqlBackend,
    _SyntheticSparqlJsonTransport,
)
from diagnostics.offline_cor_iterative_feedback import (
    ATTEMPT_LIMIT,
    CASE_METHOD,
    GRAPH_ROW_LIMIT,
    PATH_CANDIDATES,
    VALUES_CHUNK_LIMIT,
    VALUES_ROW_LIMIT,
)
from diagnostics.request_budget import RequestBudget, Usage
from relational.bindings import BindingValue, ValueKind
from relational.memory_adapter import AtomStatistics, InMemoryGraphAdapter, Triple
from relational.plan import Direction, RelationAtom, Variable, relation_atom_key
from relational.sparql_adapter import RelationalSparqlAdapter


DATASET_SCOPE = "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts"
PATTERNS = {
    "feedback_gain": {"profession_in_department": 1, "nationality_in_department": 45},
    "feedback_neutral": {"profession_in_department": 45, "nationality_in_department": 1},
    "feedback_tie": {"profession_in_department": 15, "nationality_in_department": 15},
}
RELATION_ORDER_SOURCE = ("rel.profession", "rel.nationality", "rel.department")
RELATION_ORDER_PATH = ("rel.department", "rel.nationality", "rel.profession")
RELATION_ORDER_ITERATIVE_GAIN = ("rel.department", "rel.profession", "rel.nationality")


class _CountingStatisticsGraph:
    """Count full local triple passes and per-predicate comparisons."""

    def __init__(self, graph: InMemoryGraphAdapter) -> None:
        self.graph = graph
        self.statistics_calls = 0
        self.triple_visits = 0
        self.atom_predicate_checks = 0
        self.single_atom_relation_ids: list[str] = []

    def statistics_for(self, atom: RelationAtom) -> AtomStatistics:
        self.statistics_calls += 1
        self.triple_visits += len(self.graph.triples)
        self.atom_predicate_checks += len(self.graph.triples)
        self.single_atom_relation_ids.append(atom.relation_id)
        return self.graph.statistics_for(atom)


class _FeedbackSweepAdapter(_FixtureStatisticsSparqlAdapter):
    """Instrument the fixture scan and optionally inject one bad feedback profile."""

    def __init__(self, backend, *, feedback_mode: str, **options) -> None:
        if feedback_mode not in {"exact", "overestimate_profession"}:
            raise ValueError("unsupported feedback estimate mode")
        self.feedback_mode = feedback_mode
        self.statistics_batches: list[dict[str, Any]] = []
        super().__init__(backend, **options)

    def statistics_for_bound(
        self,
        atom: RelationAtom,
        *,
        binding_rows: Sequence[Mapping[str, BindingValue]],
        binding_variables: Sequence[str],
    ) -> AtomStatistics:
        observed = super().statistics_for_bound(
            atom,
            binding_rows=binding_rows,
            binding_variables=binding_variables,
        )
        unique_values = {
            row[name].identity_key
            for row in binding_rows
            for name in binding_variables
            if isinstance(row.get(name), BindingValue)
        }
        if self.feedback_mode == "overestimate_profession" and len(unique_values) == 50:
            fabricated_rows = {
                "rel.profession": 1,
                "rel.nationality": 45,
            }.get(atom.relation_id)
            if fabricated_rows is not None:
                return AtomStatistics(
                    row_count=fabricated_rows,
                    distinct_values_by_variable={
                        name: fabricated_rows for name in binding_variables
                    },
                )
        return observed

    def statistics_for_bound_many(
        self,
        atoms: Sequence[RelationAtom],
        *,
        binding_rows: Sequence[Mapping[str, BindingValue]],
        binding_variables: Sequence[str],
    ) -> dict[str, AtomStatistics]:
        """Estimate several atoms in one pass over the unique fixture triples."""
        checked_atoms = tuple(atoms)
        names = tuple(binding_variables)
        if not checked_atoms:
            raise ValueError("atoms must not be empty")
        if not names or len(set(names)) != len(names):
            raise ValueError("binding_variables must be non-empty and distinct")
        atoms_by_key = {relation_atom_key(atom): atom for atom in checked_atoms}
        if len(atoms_by_key) != len(checked_atoms):
            raise ValueError("atoms must be unique")

        unique_bindings: dict[
            tuple[tuple[str, str, str | None, str | None], ...],
            dict[str, BindingValue],
        ] = {}
        for row in binding_rows:
            if not isinstance(row, Mapping):
                raise TypeError("each binding row must be a mapping")
            values = {name: row.get(name) for name in names}
            if any(not isinstance(value, BindingValue) for value in values.values()):
                raise ValueError("each binding row must contain each typed binding variable")
            key = tuple(values[name].identity_key for name in names)
            unique_bindings.setdefault(key, values)

        per_atom_counts = {
            atom_key: {binding_key: 0 for binding_key in unique_bindings}
            for atom_key in atoms_by_key
        }
        if unique_bindings:
            triples = self._statistics_graph.graph.triples
            self._statistics_graph.statistics_calls += 1
            self._statistics_graph.triple_visits += len(triples)
            for triple in triples:
                for atom_key, atom in atoms_by_key.items():
                    self._statistics_graph.atom_predicate_checks += 1
                    if triple.relation_id != atom.relation_id:
                        continue
                    left_value, right_value = (
                        (triple.subject, triple.object)
                        if atom.direction == Direction.FORWARD
                        else (triple.object, triple.subject)
                    )
                    seen_values: dict[str, BindingValue] = {}
                    valid = True
                    for term, value in ((atom.left, left_value), (atom.right, right_value)):
                        if isinstance(term, BindingValue):
                            if term.identity_key != value.identity_key:
                                valid = False
                                break
                            continue
                        if term.expected_kind is not None and term.expected_kind != value.kind:
                            valid = False
                            break
                        prior = seen_values.get(term.name)
                        if prior is not None and prior.identity_key != value.identity_key:
                            valid = False
                            break
                        seen_values[term.name] = value
                        if term.name in names:
                            # Every requested binding variable must occur in the atom.
                            continue
                    if not valid or not set(names) <= set(seen_values):
                        continue
                    binding_key = tuple(seen_values[name].identity_key for name in names)
                    if binding_key in unique_bindings:
                        per_atom_counts[atom_key][binding_key] += 1

        results: dict[str, AtomStatistics] = {}
        unique_value_count = len({
            row[name].identity_key
            for row in unique_bindings.values()
            for name in names
        })
        for atom_key, atom in atoms_by_key.items():
            counts = per_atom_counts[atom_key]
            row_count = sum(counts.values())
            distinct_counts = {
                name: len({
                    binding_key[index]
                    for binding_key, count in counts.items()
                    if count > 0
                })
                for index, name in enumerate(names)
            }
            fabricated_rows = None
            if self.feedback_mode == "overestimate_profession" and unique_value_count == 50:
                fabricated_rows = {
                    "rel.profession": 1,
                    "rel.nationality": 45,
                }.get(atom.relation_id)
            if fabricated_rows is not None:
                results[atom_key] = AtomStatistics(
                    row_count=fabricated_rows,
                    distinct_values_by_variable={
                        name: fabricated_rows for name in names
                    },
                )
            else:
                results[atom_key] = AtomStatistics(
                    row_count=row_count,
                    distinct_values_by_variable=distinct_counts,
                )
        self.statistics_batches.append({
            "candidate_atom_count": len(atoms_by_key),
            "relation_ids": [atom.relation_id for atom in atoms_by_key.values()],
            "unique_binding_tuple_count": len(unique_bindings),
            "graph_pass_count": 1 if unique_bindings else 0,
        })
        return results


def _fixture(
    profession_in_department: int,
    nationality_in_department: int,
) -> tuple[tuple[Triple, ...], tuple[RelationAtom, ...], dict[str, str]]:
    if not 1 <= profession_in_department <= 50:
        raise ValueError("profession overlap must be within the department set")
    if not 1 <= nationality_in_department <= 50:
        raise ValueError("nationality overlap must be within the department set")
    triples = [
        Triple(_uri(f"m.seed{index:04d}"), "rel.employer", _uri("m.acme"))
        for index in range(PATH_CANDIDATES)
    ]
    profession_members = set(range(profession_in_department))
    profession_members.update(
        range(50, 50 + 100 - profession_in_department)
    )
    nationality_members = set(range(nationality_in_department))
    nationality_members.update(
        range(200, 200 + 60 - nationality_in_department)
    )
    department_members = set(range(50))
    triples.extend(
        Triple(
            _uri(f"m.seed{index:04d}"),
            "rel.profession",
            _uri("m.actor" if index in profession_members else "m.other_profession"),
        )
        for index in range(PATH_CANDIDATES)
    )
    triples.extend(
        Triple(
            _uri(f"m.seed{index:04d}"),
            "rel.nationality",
            _uri("m.us" if index in nationality_members else "m.other_nationality"),
        )
        for index in range(PATH_CANDIDATES)
    )
    triples.extend(
        Triple(
            _uri(f"m.seed{index:04d}"),
            "rel.department",
            _uri("m.research" if index in department_members else "m.other_department"),
        )
        for index in range(PATH_CANDIDATES)
    )
    answer = Variable("answer", ValueKind.URI)
    constraints = (
        RelationAtom(answer, "rel.profession", _uri("m.actor")),
        RelationAtom(answer, "rel.nationality", _uri("m.us")),
        RelationAtom(answer, "rel.department", _uri("m.research")),
    )
    names = {
        f"m.seed{index:04d}": f"Seed {index:04d}"
        for index in range(PATH_CANDIDATES)
    }
    return tuple(triples), constraints, names


def _digest(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _artifact_json(value: Any) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")


def _run_one(pattern: str, strategy: str) -> tuple[dict[str, Any], list[list[dict[str, Any]]]]:
    if pattern not in PATTERNS:
        raise ValueError(f"unsupported overlap pattern: {pattern}")
    if strategy not in {"static", "path_conditioned", "iterative_feedback", "biased_feedback"}:
        raise ValueError(f"unsupported strategy: {strategy}")
    overlaps = PATTERNS[pattern]
    triples, constraints, names = _fixture(**overlaps)
    raw_statistics_graph = InMemoryGraphAdapter(triples)
    counting_graph = _CountingStatisticsGraph(raw_statistics_graph)
    backend = _SyntheticSparqlBackend(snapshot_sha256=raw_statistics_graph.snapshot_sha256)
    budget = RequestBudget(
        total=Usage(sparql_attempts=ATTEMPT_LIMIT),
        per_case_method=Usage(sparql_attempts=ATTEMPT_LIMIT),
        case_methods=[CASE_METHOD],
        input_nusd_per_token=1,
        output_nusd_per_token=1,
        wall_seconds=120,
        clock=lambda: 0,
    )
    raw_transport = _SyntheticSparqlJsonTransport(triples)
    transport = OfflineBudgetedQueryExecutor(raw_transport, budget, CASE_METHOD)
    uses_statistics = strategy != "static"
    adapter_options: dict[str, Any] = {
        "query_executor": transport,
        "row_limit": GRAPH_ROW_LIMIT,
        "max_values_rows": VALUES_ROW_LIMIT,
        "max_values_chunks": VALUES_CHUNK_LIMIT,
    }
    if uses_statistics:
        adapter_options["statistics_graph"] = counting_graph
    adapter_type = RelationalSparqlAdapter if strategy == "static" else _FeedbackSweepAdapter
    if strategy != "static":
        adapter_options["feedback_mode"] = (
            "overestimate_profession" if strategy == "biased_feedback" else "exact"
        )
    adapter = adapter_type(backend, **adapter_options)
    iterative = strategy in {"iterative_feedback", "biased_feedback"}
    agent = OfflineConstrainedCoRAgent(
        adapter=adapter,
        entity_names=names,
        run_id=f"synthetic-cor-sweep-{pattern}-{strategy}",
        depth=1,
        binding_pushdown=True,
        use_bound_statistics=uses_statistics,
        use_iterative_bound_statistics=iterative,
    )
    with patch.object(
        socket,
        "create_connection",
        side_effect=AssertionError("network disabled"),
    ), patch.object(
        socket.socket,
        "connect",
        side_effect=AssertionError("network disabled"),
    ):
        answer = agent.answer(
            "Which synthetic employees satisfy the three typed constraints?",
            [Entity(id="m.acme", name="Example Company")],
            relational_constraints=constraints,
        )
    if agent.last_execution is None:
        raise AssertionError("CoRAgent did not execute the terminal constraints")

    run = SyntheticCoRRun(adapter, agent, answer, agent.last_execution)
    execution = run.execution
    plan_event = next(
        event for event in execution.trace.events if event["event_type"] == "plan_decision"
    )
    query_order = list(dict.fromkeys(
        relation["relation_id"]
        for event in execution.trace.events
        if event["event_type"] == "query_completed"
        for relation in event["relation_ids"]
    ))
    relation_ids = {atom.relation_id for atom in constraints}
    rows_by_relation: dict[str, int] = {}
    for call in adapter.calls:
        relation_id = str(call["relation_id"])
        if relation_id in relation_ids:
            rows_by_relation[relation_id] = (
                rows_by_relation.get(relation_id, 0)
                + int(call.get("response_row_count", "0"))
            )
    terminal_rows = sum(rows_by_relation.values())
    answers = list(execution.constrained_result.emitted_ids)
    answer_rows = [row.bindings["answer"].value for row in execution.constrained_result.rows]
    multiplicity = dict(sorted(Counter(answer_rows).items()))
    lineage = _lineage_rows(run)
    lineage_shape = [
        {
            "branch_count": len(row.get("branch_ids", [])),
            "source_query_count": row["source_query_count"],
            "source_row_count": row["source_row_count"],
            "source_path_row_count": len(row["source_path_row_ids"]),
        }
        for row in lineage
    ]
    trace_errors = [item.trace.validate() for item in agent.executions]
    if any(trace_errors):
        raise AssertionError(f"{pattern}/{strategy} trace validation failed: {trace_errors}")
    if execution.constrained_result.state.value != "complete":
        raise AssertionError(f"{pattern}/{strategy} did not complete under the five-call cap")
    if agent.direct_fallback_calls != 0 or len(agent.reasoning_candidates) != PATH_CANDIDATES:
        raise AssertionError(f"{pattern}/{strategy} violated the CoR candidate/fallback gate")
    if transport.transport_calls != ATTEMPT_LIMIT or transport.denied_calls:
        raise AssertionError(f"{pattern}/{strategy} did not stay within the shared five-call cap")

    traces = [list(item.trace.events) for item in agent.executions]
    record = {
        "scenario_id": f"{pattern}_{strategy}",
        "pattern": pattern,
        "strategy": strategy,
        "overlap_counts": dict(overlaps),
        "attempt_limit": ATTEMPT_LIMIT,
        "reserved_sparql_attempts": budget.reserved.sparql_attempts,
        "transport_dispatches": transport.transport_calls,
        "denied_before_dispatch": transport.denied_calls,
        "planner_relation_order": list(execution.decision.planned_relation_ids),
        "executed_relation_order": query_order,
        "terminal_returned_rows": terminal_rows,
        "terminal_returned_rows_by_relation": rows_by_relation,
        "answer_count": len(answers),
        "answer_ids_sha256": _digest(sorted(answers)),
        "answer_multiplicity": multiplicity,
        "answer_multiplicity_sha256": _digest(multiplicity),
        "lineage_shape_sha256": _digest(lineage_shape),
        "answer_lineage": lineage,
        "trace_event_count": sum(len(events) for events in traces),
        "trace_events_sha256": _digest(traces),
        "estimator_graph_passes": counting_graph.statistics_calls,
        "estimator_triple_visits": counting_graph.triple_visits,
        "estimator_atom_predicate_checks": counting_graph.atom_predicate_checks,
        "estimator_single_atom_relation_ids": list(counting_graph.single_atom_relation_ids),
        "estimator_batches": list(adapter.statistics_batches) if uses_statistics else [],
        "fixture_triple_count": len(raw_statistics_graph.triples),
        "adaptive_replan_by_step": plan_event.get("adaptive_replan_by_step", []),
        "trace_validation_errors": trace_errors,
        "direct_fallback_calls": agent.direct_fallback_calls,
        "external_requests": {"graph": 0, "openai": 0, "sparql": 0},
    }
    return record, traces


def run_feedback_sweep() -> tuple[dict[str, Any], dict[str, Any]]:
    scenarios: dict[str, Any] = {}
    traces: dict[str, Any] = {}
    for pattern in PATTERNS:
        for strategy in ("static", "path_conditioned", "iterative_feedback"):
            item, trace = _run_one(pattern, strategy)
            scenarios[item["scenario_id"]] = item
            traces[item["scenario_id"]] = trace
    biased, biased_trace = _run_one("feedback_neutral", "biased_feedback")
    scenarios[biased["scenario_id"]] = biased
    traces[biased["scenario_id"]] = biased_trace

    expected_rows = {
        "feedback_gain_static": 102,
        "feedback_gain_path_conditioned": 96,
        "feedback_gain_iterative_feedback": 52,
        "feedback_neutral_static": 102,
        "feedback_neutral_path_conditioned": 52,
        "feedback_neutral_iterative_feedback": 52,
        "feedback_tie_static": 130,
        "feedback_tie_path_conditioned": 80,
        "feedback_tie_iterative_feedback": 80,
        "feedback_neutral_biased_feedback": 96,
    }
    for key, expected in expected_rows.items():
        if scenarios[key]["terminal_returned_rows"] != expected:
            raise AssertionError(f"{key} returned an unexpected number of terminal rows")

    for pattern in PATTERNS:
        static = scenarios[f"{pattern}_static"]
        path = scenarios[f"{pattern}_path_conditioned"]
        iterative = scenarios[f"{pattern}_iterative_feedback"]
        for field in ("answer_ids_sha256", "answer_multiplicity_sha256", "lineage_shape_sha256"):
            if len({static[field], path[field], iterative[field]}) != 1:
                raise AssertionError(f"{pattern} complete strategies changed {field}")
    neutral_path = scenarios["feedback_neutral_path_conditioned"]
    neutral_biased = scenarios["feedback_neutral_biased_feedback"]
    for field in ("answer_ids_sha256", "answer_multiplicity_sha256", "lineage_shape_sha256"):
        if neutral_biased[field] != neutral_path[field]:
            raise AssertionError(f"biased feedback changed complete {field}")
    if not (
        scenarios["feedback_gain_iterative_feedback"]["terminal_returned_rows"]
        < scenarios["feedback_gain_path_conditioned"]["terminal_returned_rows"]
    ):
        raise AssertionError("exact feedback did not help on the gain pattern")
    if (
        scenarios["feedback_neutral_iterative_feedback"]["terminal_returned_rows"]
        != neutral_path["terminal_returned_rows"]
        or scenarios["feedback_tie_iterative_feedback"]["terminal_returned_rows"]
        != scenarios["feedback_tie_path_conditioned"]["terminal_returned_rows"]
    ):
        raise AssertionError("feedback changed rows on a neutral/tie pattern")
    if not (
        neutral_biased["terminal_returned_rows"]
        > neutral_path["terminal_returned_rows"]
    ):
        raise AssertionError("deliberately biased feedback did not expose a planning regression")

    patterns_summary = {}
    for pattern in PATTERNS:
        path = scenarios[f"{pattern}_path_conditioned"]
        iterative = scenarios[f"{pattern}_iterative_feedback"]
        patterns_summary[pattern] = {
            "path_conditioned_rows": path["terminal_returned_rows"],
            "iterative_rows": iterative["terminal_returned_rows"],
            "path_conditioned_graph_passes": path["estimator_graph_passes"],
            "iterative_graph_passes": iterative["estimator_graph_passes"],
            "path_conditioned_triple_visits": path["estimator_triple_visits"],
            "iterative_triple_visits": iterative["estimator_triple_visits"],
            "iterative_extra_triple_visits": (
                iterative["estimator_triple_visits"]
                - path["estimator_triple_visits"]
            ),
            "path_conditioned_atom_predicate_checks": path[
                "estimator_atom_predicate_checks"
            ],
            "iterative_atom_predicate_checks": iterative[
                "estimator_atom_predicate_checks"
            ],
        }
    required_comparisons = (
        all(
            scenarios[f"{pattern}_iterative_feedback"]["estimator_graph_passes"]
            == scenarios[f"{pattern}_path_conditioned"]["estimator_graph_passes"] + 1
            for pattern in PATTERNS
        ),
        all(
            item["adaptive_replan_by_step"][-1]["candidates"][0][
                "bound_match_row_estimate"
            ] is None
            for item in scenarios.values()
            if item["strategy"] in {"iterative_feedback", "biased_feedback"}
        ),
    )
    if not all(required_comparisons):
        raise AssertionError("feedback estimator did not reuse initial stats or skip singleton work")
    record = {
        "schema": "cor-iterative-feedback-sweep.v1",
        "dataset_scope": DATASET_SCOPE,
        "external_requests": {"graph": 0, "openai": 0, "sparql": 0},
        "fixture": {
            "path_candidates": PATH_CANDIDATES,
            "constraints": list(RELATION_ORDER_SOURCE),
            "fixed_global_path_matches": {
                "rel.profession": 100,
                "rel.nationality": 60,
                "rel.department": 50,
            },
            "request_cap": ATTEMPT_LIMIT,
            "values_row_limit": VALUES_ROW_LIMIT,
            "max_values_chunks": VALUES_CHUNK_LIMIT,
            "triple_count": scenarios["feedback_gain_static"]["fixture_triple_count"],
            "scan_work_definition": (
                "A statistics batch is one outer pass over all unique synthetic triples, with each "
                "candidate atom checked once per triple. Graph passes and atom-predicate checks are "
                "counted separately; estimator triple visits equal graph passes multiplied by this size."
            ),
        },
        "patterns": patterns_summary,
        "comparison": {
            "complete_answers_multiplicity_and_lineage_match": True,
            "all_complete_runs_use_five_calls": all(
                item["transport_dispatches"] == ATTEMPT_LIMIT
                for item in scenarios.values()
            ),
            "exact_feedback_helps_on_gain_pattern": True,
            "exact_feedback_ties_on_neutral_and_tie_patterns": True,
            "biased_feedback_can_regress_rows_without_changing_answers": True,
            "initial_bound_statistics_are_reused": (
                scenarios["feedback_gain_iterative_feedback"]["estimator_graph_passes"]
                == scenarios["feedback_gain_path_conditioned"]["estimator_graph_passes"] + 1
            ),
            "iterative_feedback_skips_single_candidate_estimation": all(
                item["adaptive_replan_by_step"][-1]["candidates"][0][
                    "bound_match_row_estimate"
                ] is None
                for item in scenarios.values()
                if item["strategy"] in {"iterative_feedback", "biased_feedback"}
            ),
            "iterative_feedback_uses_one_additional_batch_pass": all(
                scenarios[f"{pattern}_iterative_feedback"]["estimator_graph_passes"]
                == scenarios[f"{pattern}_path_conditioned"]["estimator_graph_passes"] + 1
                for pattern in PATTERNS
            ),
            "all_traces_validate": all(
                all(not errors for errors in item["trace_validation_errors"])
                for item in scenarios.values()
            ),
            "no_direct_fallback": all(
                item["direct_fallback_calls"] == 0 for item in scenarios.values()
            ),
        },
        "limitations": [
            "Graph passes and candidate-atom comparisons measure deterministic local synthetic estimator work, not endpoint cost or elapsed time.",
            "The regressive feedback case deliberately injects incorrect intermediate estimates; it tests estimator sensitivity, not a naturally occurring endpoint profile.",
            "No benchmark, frozen CWQ, Fresh50, gold labels, or holdout was used.",
        ],
        "scenarios": scenarios,
    }
    trace_record = {
        "schema": "cor-iterative-feedback-sweep-traces.v1",
        "dataset_scope": DATASET_SCOPE,
        "external_requests": {"graph": 0, "openai": 0, "sparql": 0},
        "scenarios": traces,
    }
    record["trace_record_sha256"] = hashlib.sha256(_artifact_json(trace_record)).hexdigest()
    return record, trace_record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--trace-output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.output.resolve() == args.trace_output.resolve():
        parser.error("--output and --trace-output must differ")
    for path in (args.output, args.trace_output):
        if path.exists():
            raise SystemExit(f"refusing to overwrite existing output: {path}")
    record, traces = run_feedback_sweep()
    for path, value in ((args.output, record), (args.trace_output, traces)):
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("xb") as stream:
                stream.write(_artifact_json(value))
        except FileExistsError as exc:
            raise SystemExit(f"refusing to overwrite existing output: {path}") from exc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
