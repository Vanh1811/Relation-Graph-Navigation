"""Exercise multiple observed-binding CoR replans on a fixed synthetic graph."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import socket
from typing import Any
from unittest.mock import patch

from chain_of_relations.schema import Entity
from diagnostics.offline_budgeted_sparql import OfflineBudgetedQueryExecutor
from diagnostics.offline_cor_chunk_stress import _lineage_rows
from diagnostics.offline_cor_feedback_sweep import (
    _CountingStatisticsGraph,
    _FeedbackSweepAdapter,
    _artifact_json,
    _digest,
    _uri,
)
from diagnostics.offline_cor_integration import (
    OfflineConstrainedCoRAgent,
    SyntheticCoRRun,
    _SyntheticSparqlBackend,
    _SyntheticSparqlJsonTransport,
)
from diagnostics.request_budget import RequestBudget, Usage
from relational.bindings import BindingValue, ValueKind
from relational.memory_adapter import AtomStatistics, InMemoryGraphAdapter, Triple
from relational.plan import RelationAtom, Variable, relation_atom_key
from relational.sparql_adapter import RelationalSparqlAdapter


DATASET_SCOPE = "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts"
CASE_METHOD = ("synthetic-cor-four-constraint-feedback", "cor")
PATH_CANDIDATES = 512
GRAPH_ROW_LIMIT = 20_000
VALUES_ROW_LIMIT = 256
VALUES_CHUNK_LIMIT = 2
COMPLETE_CALL_CAP = 6
SOURCE_RELATION_ORDER = (
    "rel.profession",
    "rel.nationality",
    "rel.region",
    "rel.department",
)
PATH_CONDITIONED_ORDER = (
    "rel.department",
    "rel.nationality",
    "rel.region",
    "rel.profession",
)
PATTERNS = ("feedback_gain", "feedback_neutral", "feedback_tie")


def _member_sets(profile: str) -> dict[str, set[int]]:
    if profile == "feedback_gain":
        return {
            "rel.department": set(range(50)),
            "rel.profession": set(range(20)) | set(range(70, 150)),
            "rel.nationality": set(range(40)) | set(range(50, 70)),
            "rel.region": {0} | set(range(20, 49)) | set(range(50, 90)),
        }
    if profile == "feedback_neutral":
        return {
            "rel.department": set(range(50)),
            "rel.profession": set(range(35)) | set(range(50, 115)),
            "rel.nationality": set(range(10)) | set(range(50, 100)),
            "rel.region": {0, 1} | set(range(10, 28)) | set(range(50, 100)),
        }
    if profile == "feedback_tie":
        return {
            "rel.department": set(range(50)),
            "rel.profession": set(range(15)) | set(range(50, 135)),
            "rel.nationality": set(range(15)) | set(range(50, 95)),
            "rel.region": set(range(15)) | set(range(50, 105)),
        }
    raise ValueError(f"unsupported overlap profile: {profile}")


def _fixture(profile: str) -> tuple[
    tuple[Triple, ...], tuple[RelationAtom, ...], dict[str, str], dict[str, set[int]],
]:
    return _fixture_with_members(profile, _member_sets(profile))


def _fixture_with_members(
    profile: str,
    member_sets: dict[str, set[int]],
) -> tuple[
    tuple[Triple, ...], tuple[RelationAtom, ...], dict[str, str], dict[str, set[int]],
]:
    members = {relation_id: set(values) for relation_id, values in member_sets.items()}
    expected_global_counts = {
        "rel.department": 50,
        "rel.nationality": 60,
        "rel.region": 70,
        "rel.profession": 100,
    }
    if set(members) != set(expected_global_counts):
        raise AssertionError(f"{profile} has an invalid relation set")
    for relation_id, expected in expected_global_counts.items():
        if len(members[relation_id]) != expected:
            raise AssertionError(f"{profile}/{relation_id} has an invalid global match count")
        if any(type(index) is not int or not 0 <= index < PATH_CANDIDATES for index in members[relation_id]):
            raise AssertionError(f"{profile}/{relation_id} contains an invalid path candidate index")

    target_values = {
        "rel.department": "m.research",
        "rel.profession": "m.actor",
        "rel.nationality": "m.us",
        "rel.region": "m.north_america",
    }
    other_values = {
        "rel.department": "m.other_department",
        "rel.profession": "m.other_profession",
        "rel.nationality": "m.other_nationality",
        "rel.region": "m.other_region",
    }
    triples = [
        Triple(_uri(f"m.seed{index:04d}"), "rel.employer", _uri("m.acme"))
        for index in range(PATH_CANDIDATES)
    ]
    for relation_id in SOURCE_RELATION_ORDER:
        triples.extend(
            Triple(
                _uri(f"m.seed{index:04d}"),
                relation_id,
                _uri(target_values[relation_id] if index in members[relation_id] else other_values[relation_id]),
            )
            for index in range(PATH_CANDIDATES)
        )

    answer = Variable("answer", ValueKind.URI)
    constraints = (
        RelationAtom(answer, "rel.profession", _uri("m.actor")),
        RelationAtom(answer, "rel.nationality", _uri("m.us")),
        RelationAtom(answer, "rel.region", _uri("m.north_america")),
        RelationAtom(answer, "rel.department", _uri("m.research")),
    )
    names = {
        f"m.seed{index:04d}": f"Seed {index:04d}"
        for index in range(PATH_CANDIDATES)
    }
    return tuple(triples), constraints, names, members


class _BiasedSecondReplanAdapter(_FeedbackSweepAdapter):
    """Inject a wrong ranking estimate only after the 20-row intermediate."""

    def statistics_for_bound_many(self, atoms, *, binding_rows, binding_variables):
        observed = super().statistics_for_bound_many(
            atoms,
            binding_rows=binding_rows,
            binding_variables=binding_variables,
        )
        unique_keys = {
            tuple(
                row[name].identity_key
                for name in binding_variables
            )
            for row in binding_rows
        }
        if len(unique_keys) != 20:
            return observed
        biased = dict(observed)
        false_rows = {"rel.nationality": 1, "rel.region": 30}
        for atom in atoms:
            estimate = false_rows.get(atom.relation_id)
            if estimate is not None:
                biased[relation_atom_key(atom)] = AtomStatistics(
                    row_count=estimate,
                    distinct_values_by_variable={
                        variable: estimate for variable in binding_variables
                    },
                )
        return biased


def _run_one(
    profile: str,
    strategy: str,
    *,
    attempt_limit: int = COMPLETE_CALL_CAP,
    member_sets: dict[str, set[int]] | None = None,
) -> tuple[dict[str, Any], list[list[dict[str, Any]]]]:
    supported = {
        "static",
        "path_conditioned",
        "iterative_feedback",
        "biased_feedback",
        "iterative_feedback_cap0",
        "iterative_feedback_cap1",
        "iterative_feedback_cap2",
    }
    if (profile not in PATTERNS and member_sets is None) or strategy not in supported:
        raise ValueError("unsupported profile or four-constraint strategy")
    triples, constraints, names, members = (
        _fixture(profile) if member_sets is None else _fixture_with_members(profile, member_sets)
    )
    raw_graph = InMemoryGraphAdapter(triples)
    counting_graph = _CountingStatisticsGraph(raw_graph)
    backend = _SyntheticSparqlBackend(snapshot_sha256=raw_graph.snapshot_sha256)
    budget = RequestBudget(
        total=Usage(sparql_attempts=attempt_limit),
        per_case_method=Usage(sparql_attempts=attempt_limit),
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
        adapter_type = (
            _BiasedSecondReplanAdapter
            if strategy == "biased_feedback"
            else _FeedbackSweepAdapter
        )
        adapter_options["feedback_mode"] = "exact"
    else:
        adapter_type = RelationalSparqlAdapter
    adapter = adapter_type(backend, **adapter_options)
    bounded_batch_limits = {
        "iterative_feedback_cap0": 0,
        "iterative_feedback_cap1": 1,
        "iterative_feedback_cap2": 2,
    }
    iterative = strategy in {
        "iterative_feedback",
        "biased_feedback",
        *bounded_batch_limits,
    }
    agent = OfflineConstrainedCoRAgent(
        adapter=adapter,
        entity_names=names,
        run_id=f"synthetic-cor-four-{profile}-{strategy}-cap{attempt_limit}",
        depth=1,
        binding_pushdown=True,
        use_bound_statistics=uses_statistics,
        use_iterative_bound_statistics=iterative,
        max_iterative_bound_statistics_batches=bounded_batch_limits.get(strategy),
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
            "Which synthetic employees satisfy all four typed constraints?",
            [Entity(id="m.acme", name="Example Company")],
            relational_constraints=constraints,
        )
    if agent.last_execution is None:
        raise AssertionError("CoRAgent did not execute the four terminal constraints")

    run = SyntheticCoRRun(adapter, agent, answer, agent.last_execution)
    execution = run.execution
    plan_event = next(
        event for event in execution.trace.events if event["event_type"] == "plan_decision"
    )
    executed_order = list(dict.fromkeys(
        item["relation_id"]
        for event in execution.trace.events
        if event["event_type"] == "query_completed"
        for item in event["relation_ids"]
    ))
    constraint_ids = set(SOURCE_RELATION_ORDER)
    rows_by_relation: dict[str, int] = {}
    for call in adapter.calls:
        relation_id = str(call["relation_id"])
        if relation_id in constraint_ids:
            rows_by_relation[relation_id] = (
                rows_by_relation.get(relation_id, 0)
                + int(call.get("response_row_count", "0"))
            )
    answer_rows = [
        row.bindings["answer"].value
        for row in execution.constrained_result.rows
    ]
    answers = list(execution.constrained_result.emitted_ids)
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
    traces = [list(item.trace.events) for item in agent.executions]
    trace_errors = [item.trace.validate() for item in agent.executions]
    if any(trace_errors):
        raise AssertionError(f"{profile}/{strategy} trace validation failed: {trace_errors}")
    for key in ("rel.department", "rel.nationality", "rel.region", "rel.profession"):
        if not members[key]:
            raise AssertionError("the profile unexpectedly contains an empty candidate predicate")

    complete = execution.constrained_result.state.value == "complete"
    if agent.direct_fallback_calls or len(agent.reasoning_candidates) != PATH_CANDIDATES:
        raise AssertionError(f"{profile}/{strategy} violated the CoR candidate/fallback gate")
    if transport.transport_calls > attempt_limit:
        raise AssertionError("the shared transport exceeded its configured request cap")
    if complete:
        if transport.transport_calls != COMPLETE_CALL_CAP or transport.denied_calls:
            raise AssertionError(f"{profile}/{strategy} did not complete in six calls")
    elif (
        attempt_limit >= COMPLETE_CALL_CAP
        or transport.transport_calls != attempt_limit
        or transport.denied_calls != 1
        or answers
    ):
        raise AssertionError(
            f"{profile}/{strategy} cap check failed: state={execution.constrained_result.state.value}, "
            f"dispatches={transport.transport_calls}, denied={transport.denied_calls}, answers={answers}"
        )

    answer_digest = _digest(sorted(answers))
    multiplicity_digest = _digest(multiplicity)
    record = {
        "scenario_id": f"{profile}_{strategy}_cap{attempt_limit}",
        "profile": profile,
        "strategy": strategy,
        "attempt_limit": attempt_limit,
        "transport_dispatches": transport.transport_calls,
        "denied_before_dispatch": transport.denied_calls,
        "constraint_state": execution.constrained_result.state.value,
        "planner_relation_order": list(execution.decision.planned_relation_ids),
        "executed_relation_order": executed_order,
        "terminal_returned_rows": sum(rows_by_relation.values()),
        "terminal_returned_rows_by_relation": rows_by_relation,
        "answer_count": len(answers),
        "answer_ids_sha256": answer_digest,
        "answer_multiplicity": multiplicity,
        "answer_multiplicity_sha256": multiplicity_digest,
        "lineage_shape_sha256": _digest(lineage_shape),
        "trace_event_count": sum(len(events) for events in traces),
        "trace_events_sha256": _digest(traces),
        "trace_validation_errors": trace_errors,
        "adaptive_replan_by_step": plan_event.get("adaptive_replan_by_step", []),
        "adaptive_feedback_batch_limit": plan_event.get("adaptive_feedback_batch_limit"),
        "adaptive_feedback_batches_used": plan_event.get("adaptive_feedback_batches_used"),
        "adaptive_feedback_batch_step_indexes": plan_event.get("adaptive_feedback_batch_step_indexes", []),
        "estimator_graph_passes": counting_graph.statistics_calls,
        "estimator_triple_visits": counting_graph.triple_visits,
        "estimator_atom_predicate_checks": counting_graph.atom_predicate_checks,
        "estimator_single_atom_relation_ids": list(counting_graph.single_atom_relation_ids),
        "estimator_batches": list(adapter.statistics_batches) if uses_statistics else [],
        "fixture_triple_count": len(raw_graph.triples),
        "direct_fallback_calls": agent.direct_fallback_calls,
        "external_requests": {"graph": 0, "openai": 0, "sparql": 0},
    }
    return record, traces


def run_four_constraint_feedback() -> tuple[dict[str, Any], dict[str, Any]]:
    scenarios: dict[str, Any] = {}
    traces: dict[str, Any] = {}
    for profile in PATTERNS:
        for strategy in ("static", "path_conditioned", "iterative_feedback"):
            record, scenario_traces = _run_one(profile, strategy)
            scenarios[record["scenario_id"]] = record
            traces[record["scenario_id"]] = scenario_traces
    biased, biased_traces = _run_one("feedback_gain", "biased_feedback")
    scenarios[biased["scenario_id"]] = biased
    traces[biased["scenario_id"]] = biased_traces
    capped, capped_traces = _run_one(
        "feedback_gain",
        "iterative_feedback",
        attempt_limit=COMPLETE_CALL_CAP - 1,
    )
    capped["scenario_id"] = "feedback_gain_iterative_cap5"
    scenarios[capped["scenario_id"]] = capped
    traces[capped["scenario_id"]] = capped_traces

    expected_rows = {
        "feedback_gain_path_conditioned_cap6": 112,
        "feedback_gain_iterative_feedback_cap6": 72,
        "feedback_gain_biased_feedback_cap6": 91,
        "feedback_neutral_path_conditioned_cap6": 64,
        "feedback_neutral_iterative_feedback_cap6": 64,
        "feedback_tie_path_conditioned_cap6": 95,
        "feedback_tie_iterative_feedback_cap6": 95,
    }
    for key, expected in expected_rows.items():
        if scenarios[key]["terminal_returned_rows"] != expected:
            raise AssertionError(f"{key} produced {scenarios[key]['terminal_returned_rows']} rows")

    for profile in PATTERNS:
        keys = [f"{profile}_{strategy}_cap6" for strategy in (
            "static", "path_conditioned", "iterative_feedback",
        )]
        for field in ("answer_ids_sha256", "answer_multiplicity_sha256", "lineage_shape_sha256"):
            if len({scenarios[key][field] for key in keys}) != 1:
                raise AssertionError(f"{profile} strategies changed {field}")

    gain_path = scenarios["feedback_gain_path_conditioned_cap6"]
    gain_iter = scenarios["feedback_gain_iterative_feedback_cap6"]
    gain_biased = scenarios["feedback_gain_biased_feedback_cap6"]
    for field in ("answer_ids_sha256", "answer_multiplicity_sha256", "lineage_shape_sha256"):
        if gain_iter[field] != gain_biased[field]:
            raise AssertionError(f"biased feedback changed complete {field}")
    cap5 = scenarios["feedback_gain_iterative_cap5"]
    if (
        cap5["constraint_state"] == "complete"
        or cap5["answer_count"] != 0
        or cap5["transport_dispatches"] != 5
        or cap5["denied_before_dispatch"] != 1
        or cap5["direct_fallback_calls"] != 0
    ):
        raise AssertionError("the five-call run did not fail closed before its sixth dispatch")

    expected_orders = {
        "feedback_gain_path_conditioned_cap6": [
            "rel.department", "rel.nationality", "rel.region", "rel.profession",
        ],
        "feedback_gain_iterative_feedback_cap6": [
            "rel.department", "rel.profession", "rel.region", "rel.nationality",
        ],
        "feedback_neutral_iterative_feedback_cap6": list(PATH_CONDITIONED_ORDER),
        "feedback_tie_iterative_feedback_cap6": [
            "rel.department", "rel.profession", "rel.nationality", "rel.region",
        ],
        "feedback_gain_biased_feedback_cap6": [
            "rel.department", "rel.profession", "rel.nationality", "rel.region",
        ],
    }
    for key, expected in expected_orders.items():
        if scenarios[key]["executed_relation_order"] != expected:
            raise AssertionError(f"{key} executed {scenarios[key]['executed_relation_order']}")

    profile_summary: dict[str, Any] = {}
    for profile in PATTERNS:
        path = scenarios[f"{profile}_path_conditioned_cap6"]
        iterative = scenarios[f"{profile}_iterative_feedback_cap6"]
        profile_summary[profile] = {
            "profession_in_department": len(_member_sets(profile)["rel.profession"] & set(range(50))),
            "nationality_in_department": len(_member_sets(profile)["rel.nationality"] & set(range(50))),
            "region_in_department": len(_member_sets(profile)["rel.region"] & set(range(50))),
            "path_conditioned_rows": path["terminal_returned_rows"],
            "iterative_rows": iterative["terminal_returned_rows"],
            "path_conditioned_graph_passes": path["estimator_graph_passes"],
            "iterative_graph_passes": iterative["estimator_graph_passes"],
            "iterative_extra_triple_visits": (
                iterative["estimator_triple_visits"] - path["estimator_triple_visits"]
            ),
            "iterative_replan_inputs": [
                step["input_row_count"] for step in iterative["adaptive_replan_by_step"]
            ],
            "iterative_replan_orders": [
                step["selected_relation_id"] for step in iterative["adaptive_replan_by_step"]
            ],
        }

    record = {
        "schema": "cor-four-constraint-feedback.v1",
        "dataset_scope": DATASET_SCOPE,
        "external_requests": {"graph": 0, "openai": 0, "sparql": 0},
        "fixture": {
            "path_candidates": PATH_CANDIDATES,
            "constraint_count": 4,
            "source_relation_order": list(SOURCE_RELATION_ORDER),
            "path_conditioned_order": list(PATH_CONDITIONED_ORDER),
            "path_relation_global_matches": 512,
            "terminal_global_matches": {
                "rel.department": 50,
                "rel.nationality": 60,
                "rel.region": 70,
                "rel.profession": 100,
            },
            "triple_count": scenarios["feedback_gain_static_cap6"]["fixture_triple_count"],
            "complete_call_cap": COMPLETE_CALL_CAP,
            "values_row_limit": VALUES_ROW_LIMIT,
            "max_values_chunks": VALUES_CHUNK_LIMIT,
        },
        "profiles": profile_summary,
        "comparison": {
            "complete_answer_multiplicity_and_lineage_match": True,
            "iterative_replans_twice_before_singleton": all(
                len(scenarios[f"{profile}_iterative_feedback_cap6"]["adaptive_replan_by_step"]) == 4
                for profile in PATTERNS
            ),
            "feedback_gain_saves_rows": (
                gain_iter["terminal_returned_rows"] < gain_path["terminal_returned_rows"]
            ),
            "neutral_and_tie_save_no_rows": all(
                profile_summary[profile]["iterative_rows"]
                == profile_summary[profile]["path_conditioned_rows"]
                for profile in ("feedback_neutral", "feedback_tie")
            ),
            "biased_feedback_increases_rows_without_changing_answers": (
                gain_biased["terminal_returned_rows"] > gain_iter["terminal_returned_rows"]
            ),
            "cap_five_fails_closed": cap5["answer_count"] == 0,
            "all_traces_validate": all(
                all(not errors for errors in item["trace_validation_errors"])
                for item in scenarios.values()
            ),
            "all_complete_runs_use_six_calls": all(
                item["transport_dispatches"] == COMPLETE_CALL_CAP
                for key, item in scenarios.items()
                if key != "feedback_gain_iterative_cap5"
            ),
        },
        "limitations": [
            "This is a synthetic set-overlap study through the offline CoRAgent path, not a CWQ accuracy or benchmark evaluation.",
            "Estimator passes count local synthetic triple visits; they do not measure endpoint work, freshness, latency, or cost.",
            "The adverse estimate is injected deliberately and does not represent a measured live estimator error distribution.",
            "No CWQ, Fresh50, gold labels, holdouts, or external services were used.",
        ],
        "scenarios": scenarios,
    }
    trace_record = {
        "schema": "cor-four-constraint-feedback-traces.v1",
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
    record, traces = run_four_constraint_feedback()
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
