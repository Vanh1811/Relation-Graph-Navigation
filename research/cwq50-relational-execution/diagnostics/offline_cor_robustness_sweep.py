"""Run bounded CoR robustness cases through the production-shaped SPARQL adapter."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import random
import re
from statistics import median
from time import perf_counter_ns
from typing import Mapping, Sequence

from chain_of_relations.schema import Entity, Relation

from diagnostics.offline_cor_integration import (
    OfflineConstrainedCoRAgent,
    _OfflineLLM,
    _SyntheticSparqlBackend,
    _SyntheticSparqlJsonTransport,
    _uri,
)
from integrations.cor_relational import CoRRelationalExecution
from relational.bindings import BindingValue, ValueKind
from relational.memory_adapter import AtomStatistics, InMemoryGraphAdapter, Triple
from relational.plan import RelationAtom, Variable, relation_atom_key
from relational.sparql_adapter import RelationalSparqlAdapter, SparqlDispatchDenied


DATASET_SCOPE = "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts"
PATH_RELATION = "rel.employer"
ROOT = Entity(id="m.acme", name="Example Company")
ANSWER = Variable("answer", ValueKind.URI)
ORGANIZATION = Variable("organization", ValueKind.URI)
OVERLAP_SIZES = (3, 4, 5, 6, 7, 9)
REPLICATES_PER_SIZE = 2
EXPECTED_TERMINAL_RELATIONS = ("rel.a", "rel.b", "rel.c", "rel.d")
EXPECTED_LINEAGE_RELATIONS = tuple(sorted((PATH_RELATION, *EXPECTED_TERMINAL_RELATIONS)))
_VALUES_ROWS = re.compile(r"\bVALUES\s+\([^)]*\)\s*\{(.*?)\}", re.DOTALL)
_COUNT_QUERY = re.compile(
    r"SELECT\s+(?:\?[A-Za-z_][A-Za-z0-9_]*\s+)?"
    r"\(COUNT\(\*\)\s+AS\s+\?[A-Za-z_][A-Za-z0-9_]*\)",
    re.IGNORECASE,
)


def _answer_id(index: int) -> str:
    return f"m.answer_{index:02d}"


def _build_fixture(overlap_size: int, seed: int) -> tuple[tuple[Triple, ...], tuple[RelationAtom, ...], dict[str, str]]:
    if overlap_size not in OVERLAP_SIZES:
        raise ValueError(f"unsupported overlap size: {overlap_size}")
    rng = random.Random(seed)
    b_members = {0, 1, *rng.sample(range(2, 10), overlap_size - 2)}
    triples: list[Triple] = [
        Triple(_uri(_answer_id(index)), PATH_RELATION, _uri(ROOT.id))
        for index in range(30)
    ]
    organizations = [_uri(f"m.org_{index:02d}") for index in range(10)]
    triples.extend(
        Triple(_uri(_answer_id(index)), "rel.a", organizations[index])
        for index in range(10)
    )
    triples.extend(
        Triple(_uri(_answer_id(index)), "rel.b", organizations[index])
        for index in sorted(b_members)
    )
    for extra_index in range(100 - overlap_size):
        answer_index = extra_index % 10
        triples.append(Triple(
            _uri(_answer_id(answer_index)),
            "rel.b",
            _uri(f"m.b_noise_{extra_index:03d}"),
        ))
    triples.extend(
        Triple(_uri(_answer_id(index)), "rel.c", organizations[index])
        for index in range(7)
    )
    triples.extend(
        Triple(_uri(_answer_id(10 + index)), "rel.c", _uri(f"m.c_org_{index:02d}"))
        for index in range(8)
    )
    triples.extend(
        Triple(_uri(_answer_id(index)), "rel.d", _uri("m.yes"))
        for index in (*range(8), *range(10, 20))
    )
    constraints = (
        RelationAtom(ANSWER, "rel.a", ORGANIZATION),
        RelationAtom(ANSWER, "rel.c", ORGANIZATION),
        RelationAtom(ANSWER, "rel.b", ORGANIZATION),
        RelationAtom(ANSWER, "rel.d", _uri("m.yes")),
    )
    names = {_answer_id(index): f"Synthetic Answer {index:02d}" for index in range(30)}
    return tuple(triples), constraints, names


class _MeasuredMockTransport:
    """Separate data-query and COUNT-query costs around the local transport."""

    def __init__(self, triples: tuple[Triple, ...], *, max_requests: int = 12) -> None:
        self.transport = _SyntheticSparqlJsonTransport(triples)
        self.max_requests = max_requests
        self.attempts: list[dict[str, object]] = []
        self.query_bytes = 0
        self.query_counts_by_kind: Counter[str] = Counter()
        self.query_bytes_by_kind: Counter[str] = Counter()
        self.values_input_rows_by_kind: Counter[str] = Counter()
        self.returned_rows_by_kind: Counter[str] = Counter()
        self.data_returned_rows: list[int] = []

    @property
    def queries(self) -> list[str]:
        return self.transport.queries

    def __call__(self, query: str) -> Mapping[str, object]:
        kind = "statistics" if _COUNT_QUERY.search(query) else "data"
        attempt = {
            "service": "sparql",
            "request_id": f"mock-sparql-{len(self.attempts) + 1:06d}",
            "attempt_no": 1,
            "kind": kind,
            "query_sha256": hashlib.sha256(query.encode("utf-8")).hexdigest(),
            "reservation_made": False,
            "outcome": "requested",
            "failure_reason": None,
        }
        self.attempts.append(attempt)
        dispatched = self.query_counts_by_kind["data"] + self.query_counts_by_kind["statistics"]
        if dispatched >= self.max_requests:
            attempt["outcome"] = "denied_before_dispatch"
            attempt["failure_reason"] = "mock_request_cap_reached"
            raise SparqlDispatchDenied("mock SPARQL request cap reached")
        query_bytes = len(query.encode("utf-8"))
        attempt["reservation_made"] = True
        self.query_counts_by_kind[kind] += 1
        self.query_bytes += query_bytes
        self.query_bytes_by_kind[kind] += query_bytes
        values_match = _VALUES_ROWS.search(query)
        self.values_input_rows_by_kind[kind] += (
            len(re.findall(r"\([^()]*\)", values_match.group(1)))
            if values_match is not None
            else 0
        )
        try:
            response = self.transport(query)
        except Exception as exc:
            attempt["outcome"] = "failed"
            attempt["failure_reason"] = type(exc).__name__
            raise
        attempt["outcome"] = "completed"
        raw_rows = response.get("rows", ())
        returned_count = len(raw_rows) if isinstance(raw_rows, list) else 0
        self.returned_rows_by_kind[kind] += returned_count
        if kind == "data":
            self.data_returned_rows.append(returned_count)
        return response


class _MockProductionSparqlAdapter(RelationalSparqlAdapter):
    """Production adapter with mock-only neutral and incorrect estimate controls."""

    def __init__(
        self,
        triples: tuple[Triple, ...],
        transport: _MeasuredMockTransport,
        *,
        statistics_policy: str | None,
        batch_statistics_queries: bool = False,
    ) -> None:
        self.statistics_graph = InMemoryGraphAdapter(triples)
        self.statistics_policy = statistics_policy
        self.statistics_passes = 0
        self.statistics_control_overrides = 0
        self.statistics_elapsed_ns = 0
        self.statistics_signatures: list[dict[str, list[str]]] = []
        backend = _SyntheticSparqlBackend(
            snapshot_sha256=self.statistics_graph.snapshot_sha256
        )
        super().__init__(
            backend,
            query_executor=transport,
            row_limit=1000,
            batch_statistics_queries=batch_statistics_queries,
        )

    def statistics_for_bound_candidates(
        self,
        atoms: Sequence[RelationAtom],
        *,
        binding_rows: Sequence[Mapping[str, BindingValue]],
        binding_variables_by_atom: Mapping[str, Sequence[str]],
    ) -> dict[str, AtomStatistics]:
        """Use SPARQL COUNT for exact runs and local controls for biased estimates."""
        started_ns = perf_counter_ns()
        self.statistics_passes += 1
        checked_atoms = tuple(atoms)
        keys = {relation_atom_key(atom): atom for atom in checked_atoms}
        names_by_key = {
            key: tuple(binding_variables_by_atom[key])
            for key in keys
        }
        self.statistics_signatures.append({
            keys[key].relation_id: list(names)
            for key, names in names_by_key.items()
        })
        try:
            if self.statistics_passes > 1 and self.statistics_policy == "neutral":
                self.statistics_control_overrides += 1
                estimates: dict[str, AtomStatistics] = {}
                for atom_key, atom in keys.items():
                    distinct = {
                        term.name: 7
                        for term in (atom.left, atom.right)
                        if isinstance(term, Variable)
                    }
                    estimates[atom_key] = AtomStatistics(
                        row_count=7,
                        distinct_values_by_variable=distinct,
                    )
                return estimates
            estimates = super().statistics_for_bound_candidates(
                checked_atoms,
                binding_rows=binding_rows,
                binding_variables_by_atom=binding_variables_by_atom,
            )
            if self.statistics_passes > 1 and self.statistics_policy == "incorrect":
                estimates = dict(estimates)
                for atom_key, atom in keys.items():
                    if atom.relation_id == "rel.d":
                        estimates[atom_key] = AtomStatistics(
                            row_count=1,
                            distinct_values_by_variable={"answer": 1},
                        )
                        self.statistics_control_overrides += 1
            return estimates
        finally:
            self.statistics_elapsed_ns += perf_counter_ns() - started_ns


def _lineage_signature(
    execution: CoRRelationalExecution,
    adapter: RelationalSparqlAdapter,
) -> list[dict[str, object]]:
    query_relations = {
        call["query_id"]: call["relation_id"]
        for call in adapter.calls
    }
    signature: list[dict[str, object]] = []
    for row in execution.constrained_result.rows:
        answer_value = row.bindings["answer"]
        value_key = [
            answer_value.kind.value,
            answer_value.value,
            answer_value.datatype,
            answer_value.language,
        ]
        source_relations = sorted({
            query_relations[query_id]
            for query_id in row.source_query_ids
            if query_id in query_relations
        })
        signature.append({
            "answer": value_key,
            "organization": [
                row.bindings["organization"].kind.value,
                row.bindings["organization"].value,
                row.bindings["organization"].datatype,
                row.bindings["organization"].language,
            ],
            "source_relations": source_relations,
            "source_query_count": len(row.source_query_ids),
            "source_row_count": len(row.source_row_ids),
        })
    return sorted(signature, key=lambda item: (item["answer"], item["organization"]))


def _run_case(
    *,
    overlap_size: int,
    seed: int,
    strategy: str,
) -> dict[str, object]:
    started_ns = perf_counter_ns()
    triples, constraints, names = _build_fixture(overlap_size, seed)
    policy = strategy if strategy in {"neutral", "incorrect"} else None
    batch_statistics_queries = strategy == "exact_batched"
    transport = _MeasuredMockTransport(triples)
    adapter = _MockProductionSparqlAdapter(
        triples,
        transport,
        statistics_policy=policy,
        batch_statistics_queries=batch_statistics_queries,
    )
    use_feedback = strategy != "baseline"
    agent = OfflineConstrainedCoRAgent(
        adapter=adapter,
        entity_names=names,
        run_id=f"robustness-{overlap_size}-{seed}-{strategy}",
        binding_pushdown=True,
        use_bound_statistics=use_feedback,
        use_iterative_bound_statistics=use_feedback,
        max_iterative_bound_statistics_batches=1 if use_feedback else None,
    )
    answer = agent.answer(
        "Which synthetic people satisfy all four typed constraints?",
        [ROOT],
        relational_constraints=constraints,
    )
    execution = agent.last_execution
    if execution is None:
        raise AssertionError("CoRAgent did not execute the mock SPARQL path")
    if answer.get("action") != "Stop":
        raise AssertionError(f"synthetic CoR answer did not stop cleanly: {answer.get('action')!r}")
    if execution.constrained_result.state.value != "complete":
        raise AssertionError("synthetic constrained execution was not complete")
    trace_errors = [item.trace.validate() for item in agent.executions]
    if any(trace_errors):
        raise AssertionError(f"mock SPARQL execution trace validation failed: {trace_errors!r}")
    traced_attempts = [
        event
        for item in agent.executions
        for event in item.trace.events
        if event["event_type"] == "request_attempt"
    ]
    if sorted(event["query_sha256"] for event in traced_attempts) != sorted(
        attempt["query_sha256"] for attempt in transport.attempts
    ):
        raise AssertionError("CoR request traces do not account for every mock SPARQL query")
    if sum(
        event["sparql_attempts"]
        for item in agent.executions
        for event in item.trace.events
        if event["event_type"] == "operational_accounting"
    ) != len(transport.queries):
        raise AssertionError("CoR usage accounting differs from mock transport dispatches")
    expected_statistics_queries = {
        "baseline": 0,
        "exact": 7,
        "exact_batched": 2,
        "neutral": 4,
        "incorrect": 7,
    }[strategy]
    if len(adapter.calls) != 5 or transport.query_counts_by_kind["data"] != 5:
        raise AssertionError("expected one path query and four terminal data queries")
    if adapter.statistics_query_count != expected_statistics_queries:
        raise AssertionError(
            f"{strategy} should issue {expected_statistics_queries} count queries, "
            f"got {adapter.statistics_query_count}"
        )
    if transport.query_counts_by_kind["statistics"] != adapter.statistics_query_count:
        raise AssertionError("adapter count-query accounting differs from transport dispatches")
    if len(transport.queries) != len(adapter.calls) + adapter.statistics_query_count:
        raise AssertionError("mock transport request count does not match adapter call accounting")
    if len(transport.attempts) != len(transport.queries) or any(
        attempt.get("outcome") != "completed" for attempt in transport.attempts
    ):
        raise AssertionError("a mock SPARQL request failed, was denied, or lost its attempt record")
    if len(transport.queries) > transport.max_requests:
        raise AssertionError("mock SPARQL request cap was exceeded")
    if _OfflineLLM.calls != 0:
        raise AssertionError("offline robustness sweep unexpectedly called the model")
    if agent.execution_query_counts != [1, 4]:
        raise AssertionError(f"unexpected CoR query counts: {agent.execution_query_counts!r}")

    calls_by_id = {call["query_id"]: call for call in adapter.calls}
    executed_order = [call["relation_id"] for call in adapter.calls[1:]]
    plan_event = next(
        event for event in execution.trace.events
        if event["event_type"] == "plan_decision"
    )
    merge_rows = [
        event["output_row_count"]
        for event in execution.trace.events
        if event["event_type"] == "branch_merge"
    ]
    adaptive_steps = plan_event.get("adaptive_replan_by_step", [])
    terminal_rows = execution.constrained_result.rows
    lineage = _lineage_signature(execution, adapter)
    if any(item["source_relations"] != list(EXPECTED_LINEAGE_RELATIONS) for item in lineage):
        raise AssertionError("a terminal binding lost or added source-query lineage")
    if any(item["source_query_count"] != 5 or item["source_row_count"] != 5 for item in lineage):
        raise AssertionError("a terminal binding does not retain all five source rows")
    if {item["id"] for item in answer.get("results", [])} != set(execution.constrained_result.emitted_ids):
        raise AssertionError("CoRAgent answer output diverged from executor-approved answers")
    if not terminal_rows:
        raise AssertionError("fixture unexpectedly produced no terminal bindings")

    signatures = adapter.statistics_signatures
    heterogeneous_feedback = bool(signatures) and (
        signatures[-1].get("rel.b") == ["answer", "organization"]
        and signatures[-1].get("rel.c") == ["answer", "organization"]
        and signatures[-1].get("rel.d") == ["answer"]
    ) if use_feedback else False
    if use_feedback and not heterogeneous_feedback:
        raise AssertionError(f"feedback did not preserve heterogeneous binding signatures: {signatures!r}")

    query_to_relation = {query_id: call["relation_id"] for query_id, call in calls_by_id.items()}
    statistics_count_calls: list[dict[str, object]] = []
    for call in adapter.statistics_calls:
        if call.get("transport_executed") != "true":
            continue
        if "candidate_estimates" in call:
            candidate_estimates = json.loads(call["candidate_estimates"])
        else:
            candidate_estimates = [{
                "relation_id": call["relation_id"],
                "binding_variables": call["binding_variables"].split(","),
                "input_row_count": int(call["input_row_count"]),
                "row_count": int(call["reported_count"]),
                "query_sha256": call["query_sha256"],
            }]
        statistics_count_calls.extend({
            "relation_id": candidate["relation_id"],
            "binding_variables": ",".join(candidate["binding_variables"]),
            "input_row_count": candidate["input_row_count"],
            "reported_count": candidate["row_count"],
            "query_sha256": candidate["query_sha256"],
        } for candidate in candidate_estimates)
    return {
        "strategy": strategy,
        "overlap_size": overlap_size,
        "seed": seed,
        "answer_ids": list(execution.constrained_result.emitted_ids),
        "answer_organization_bindings": sorted(
            [row.bindings["answer"].value, row.bindings["organization"].value]
            for row in terminal_rows
        ),
        "provenance": lineage,
        "provenance_valid": all(
            item["source_relations"] == list(EXPECTED_LINEAGE_RELATIONS)
            and item["source_query_count"] == 5
            and item["source_row_count"] == 5
            for item in lineage
        ),
        "query_relation_order": executed_order,
        "planner_initial_relation_order": list(plan_event["relation_order"]),
        "adaptive_execution_relation_order": list(plan_event.get("execution_relation_order", executed_order)),
        "adaptive_steps": adaptive_steps,
        "join_output_rows": merge_rows,
        "adapter_query_calls": len(adapter.calls),
        "transport_query_calls": len(transport.queries),
        "transport_data_query_calls": transport.query_counts_by_kind["data"],
        "transport_statistics_query_calls": adapter.statistics_query_count,
        "transport_query_call_cap": transport.max_requests,
        "transport_attempts": [
            dict(attempt)
            for attempt in transport.attempts
        ],
        "trace_request_attempt_count": len(traced_attempts),
        "transport_returned_rows": transport.returned_rows_by_kind["data"],
        "transport_statistics_result_rows": transport.returned_rows_by_kind["statistics"],
        "transport_total_returned_rows": sum(transport.returned_rows_by_kind.values()),
        "transport_returned_rows_by_query": [
            {"relation_id": call["relation_id"], "rows": count}
            for call, count in zip(adapter.calls, transport.data_returned_rows)
        ],
        "transport_values_input_rows": transport.values_input_rows_by_kind["data"],
        "transport_statistics_values_input_rows": transport.values_input_rows_by_kind["statistics"],
        "transport_query_bytes": transport.query_bytes,
        "transport_data_query_bytes": transport.query_bytes_by_kind["data"],
        "transport_statistics_query_bytes": transport.query_bytes_by_kind["statistics"],
        "statistics_batches": adapter.statistics_passes,
        "statistics_control_overrides": adapter.statistics_control_overrides,
        "statistics_count_calls": statistics_count_calls,
        "mock_evaluator_triple_visits": transport.transport.triple_visits,
        "mock_evaluator_predicate_checks": transport.transport.predicate_checks,
        "statistics_elapsed_ms": adapter.statistics_elapsed_ns / 1_000_000,
        "heterogeneous_feedback_signatures_seen": heterogeneous_feedback,
        "lineage_query_relation_map_complete": all(
            query_id in query_to_relation
            for row in terminal_rows
            for query_id in row.source_query_ids
        ),
        "end_to_end_elapsed_ms": (perf_counter_ns() - started_ns) / 1_000_000,
        "external_requests": {"model": 0, "sparql": 0, "graph": 0},
    }


def run_robustness_sweep() -> dict[str, object]:
    """Run four execution policies over twelve fixed-seed overlap fixtures."""
    strategies = ("baseline", "exact", "exact_batched", "neutral", "incorrect")
    runs: list[dict[str, object]] = []
    for overlap_size in OVERLAP_SIZES:
        for replicate in range(REPLICATES_PER_SIZE):
            seed = 20261206 + overlap_size * 100 + replicate
            for strategy in strategies:
                runs.append(_run_case(
                    overlap_size=overlap_size,
                    seed=seed,
                    strategy=strategy,
                ))

    by_fixture: dict[tuple[int, int], dict[str, dict[str, object]]] = {}
    for item in runs:
        by_fixture.setdefault((item["overlap_size"], item["seed"]), {})[item["strategy"]] = item
    for fixture, strategies_by_name in by_fixture.items():
        reference = strategies_by_name["baseline"]
        for strategy in strategies:
            candidate = strategies_by_name[strategy]
            if candidate["answer_organization_bindings"] != reference["answer_organization_bindings"]:
                raise AssertionError(f"answer bindings changed for fixture {fixture}, strategy {strategy}")
            if candidate["provenance"] != reference["provenance"]:
                raise AssertionError(f"provenance changed for fixture {fixture}, strategy {strategy}")
        exact_counts = sorted(
            (
                item["relation_id"],
                tuple(item["binding_variables"]),
                item["reported_count"],
            )
            for item in strategies_by_name["exact"]["statistics_count_calls"]
        )
        batched_counts = sorted(
            (
                item["relation_id"],
                tuple(item["binding_variables"]),
                item["reported_count"],
            )
            for item in strategies_by_name["exact_batched"]["statistics_count_calls"]
        )
        if exact_counts != batched_counts:
            raise AssertionError(f"batched COUNT estimates differ for fixture {fixture}")

    grouped = {
        strategy: [item for item in runs if item["strategy"] == strategy]
        for strategy in strategies
    }
    strategy_summary: dict[str, object] = {}
    for strategy, items in grouped.items():
        strategy_summary[strategy] = {
            "runs": len(items),
            "mean_transport_returned_rows": sum(item["transport_returned_rows"] for item in items) / len(items),
            "median_transport_returned_rows": median(item["transport_returned_rows"] for item in items),
            "mean_values_input_rows": sum(item["transport_values_input_rows"] for item in items) / len(items),
            "mean_transport_query_bytes": sum(item["transport_query_bytes"] for item in items) / len(items),
            "mean_data_query_bytes": sum(item["transport_data_query_bytes"] for item in items) / len(items),
            "mean_statistics_query_bytes": sum(
                item["transport_statistics_query_bytes"] for item in items
            ) / len(items),
            "mean_data_query_calls": sum(item["transport_data_query_calls"] for item in items) / len(items),
            "mean_statistics_query_calls": sum(
                item["transport_statistics_query_calls"] for item in items
            ) / len(items),
            "query_calls_min_max": [
                min(item["transport_query_calls"] for item in items),
                max(item["transport_query_calls"] for item in items),
            ],
            "mean_statistics_batches": sum(item["statistics_batches"] for item in items) / len(items),
            "mean_statistics_control_overrides": sum(
                item["statistics_control_overrides"] for item in items
            ) / len(items),
            "mean_mock_evaluator_triple_visits": sum(
                item["mock_evaluator_triple_visits"] for item in items
            ) / len(items),
            "mean_mock_evaluator_predicate_checks": sum(
                item["mock_evaluator_predicate_checks"] for item in items
            ) / len(items),
            "mean_statistics_elapsed_ms": sum(item["statistics_elapsed_ms"] for item in items) / len(items),
            "median_end_to_end_elapsed_ms": median(item["end_to_end_elapsed_ms"] for item in items),
            "mean_end_to_end_elapsed_ms": sum(item["end_to_end_elapsed_ms"] for item in items) / len(items),
            "mean_final_binding_count": sum(len(item["answer_organization_bindings"]) for item in items) / len(items),
            "all_provenance_valid": all(item["provenance_valid"] for item in items),
            "all_heterogeneous_feedback_signatures_seen": all(
                item["heterogeneous_feedback_signatures_seen"]
                for item in items
            ) if strategy != "baseline" else False,
        }

    return {
        "schema": "cor-mock-sparql-robustness-sweep.v3",
        "dataset_scope": DATASET_SCOPE,
        "fixture_design": {
            "overlap_sizes": list(OVERLAP_SIZES),
            "replicates_per_overlap": REPLICATES_PER_SIZE,
            "fixture_count": len(by_fixture),
            "strategy_count": len(strategies),
            "total_end_to_end_runs": len(runs),
            "path_candidates": 30,
            "constraint_count": 4,
            "initial_bound_cardinalities": {"rel.a": 10, "rel.b": 100, "rel.c": 15, "rel.d": 18},
            "post_rel_a_exact_cardinalities": {"rel.b": "overlap_size", "rel.c": 7, "rel.d": 8},
            "incorrect_estimate": {"relation_id": "rel.d", "reported_rows": 1, "actual_bound_rows": 8},
            "feedback_cap": 1,
            "mock_total_request_cap": 12,
            "statistics_query_cap_per_batch": 16,
            "statistics_branch_cap_per_query": 16,
            "statistics_values_row_cap_per_query": 1024,
            "statistics_query_byte_cap": 262144,
            "batched_statistics_query_cap_per_feedback_batch": 1,
            "mock_transport": "RelationalSparqlAdapter + injected local SPARQL JSON evaluator",
            "external_requests": {"model": 0, "sparql": 0, "graph": 0},
        },
        "strategy_summary": strategy_summary,
        "parity": {
            "same_typed_answer_organization_bindings": True,
            "same_provenance_relations_and_source_counts": True,
            "all_complete_traces_validate": True,
            "all_mock_queries_have_trace_attempts": True,
            "all_terminal_rows_keep_path_and_four_constraint_sources": True,
        },
        "fixtures": [
            {
                "overlap_size": fixture[0],
                "seed": fixture[1],
                "strategies": {
                    strategy: {
                        "query_relation_order": scenario["query_relation_order"],
                        "join_output_rows": scenario["join_output_rows"],
                        "terminal_binding_count": len(scenario["answer_organization_bindings"]),
                        "transport_returned_rows": scenario["transport_returned_rows"],
                        "transport_statistics_result_rows": scenario["transport_statistics_result_rows"],
                        "transport_values_input_rows": scenario["transport_values_input_rows"],
                        "transport_statistics_values_input_rows": scenario["transport_statistics_values_input_rows"],
                        "transport_query_bytes": scenario["transport_query_bytes"],
                        "transport_data_query_bytes": scenario["transport_data_query_bytes"],
                        "transport_statistics_query_bytes": scenario["transport_statistics_query_bytes"],
                        "transport_data_query_calls": scenario["transport_data_query_calls"],
                        "transport_statistics_query_calls": scenario["transport_statistics_query_calls"],
                        "statistics_batches": scenario["statistics_batches"],
                        "statistics_control_overrides": scenario["statistics_control_overrides"],
                        "statistics_count_calls": scenario["statistics_count_calls"],
                        "mock_evaluator_triple_visits": scenario["mock_evaluator_triple_visits"],
                        "end_to_end_elapsed_ms": scenario["end_to_end_elapsed_ms"],
                    }
                    for strategy, scenario in by_fixture[fixture].items()
                },
            }
            for fixture in sorted(by_fixture)
        ],
        "limitations": [
            "The graph and SPARQL JSON transport are synthetic and entirely local. Exact estimates use the production adapter's rendered COUNT and typed VALUES path; neutral and incorrect feedback values are local controls.",
            "Returned-row counts and query bytes describe mock SPARQL JSON exchanges; they are not Freebase latency, billing, or remote scan costs.",
            "Neutral and incorrect estimates are controlled perturbations, not estimates of real KG statistics error rates.",
            "This sweep demonstrates executor/planner invariance and architecture behavior only; it is not a CWQ accuracy or benchmark-gain result.",
            "The mock evaluator scans its local triples for each request; its visit count does not estimate remote store work.",
            "The bounded SPARQL count API requires explicit complete typed integer responses and does not establish a stable remote graph snapshot across multiple queries.",
        ],
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=str, help="write JSON to this new path; refuses overwrite")
    args = parser.parse_args(argv)
    result = run_robustness_sweep()
    payload = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    if args.output:
        from pathlib import Path

        output = Path(args.output)
        if output.exists():
            raise FileExistsError(f"refusing to overwrite existing output: {output}")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(payload, encoding="utf-8")
    else:
        print(payload, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
