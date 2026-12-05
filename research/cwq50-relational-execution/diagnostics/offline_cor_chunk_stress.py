"""Stress the real CoR answer loop beyond one VALUES batch, fully offline."""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import json
from pathlib import Path
import socket
from typing import Any
from unittest.mock import patch

from chain_of_relations.schema import Entity
from diagnostics.offline_budgeted_sparql import OfflineBudgetedQueryExecutor
from diagnostics.offline_cor_integration import (
    OfflineConstrainedCoRAgent,
    SyntheticCoRRun,
    _SyntheticSparqlBackend,
    _SyntheticSparqlJsonTransport,
    _uri,
)
from diagnostics.request_budget import RequestBudget, Usage
from relational.bindings import BindingValue, ValueKind
from relational.memory_adapter import AtomStatistics, InMemoryGraphAdapter, Triple
from relational.plan import RelationAtom, Variable
from relational.sparql_adapter import RelationalSparqlAdapter


CASE_METHOD = ("synthetic-cor-chunk-stress", "cor")
PATH_CANDIDATE_COUNT = 257
VALUES_ROW_LIMIT = 256
VALUES_CHUNK_LIMIT = 2
DECOY_COUNT_PER_PREDICATE = 512
GRAPH_ROW_LIMIT = 20_000
_QUESTION = "Which synthetic employees satisfy both answer constraints?"
_TERMINAL_RELATIONS = ("rel.nationality", "rel.profession")


@dataclass(frozen=True, slots=True)
class CoRChunkStressRun:
    run: SyntheticCoRRun
    budget: RequestBudget
    transport: OfflineBudgetedQueryExecutor
    raw_transport: _SyntheticSparqlJsonTransport
    binding_pushdown: bool
    attempt_limit: int


class _FixtureStatisticsSparqlAdapter(RelationalSparqlAdapter):
    """Add exact in-fixture planner statistics to the SPARQL mock adapter."""

    def __init__(
        self,
        backend,
        *,
        statistics_graph: InMemoryGraphAdapter,
        statistics_overrides: Mapping[str, AtomStatistics] | None = None,
        **options,
    ):
        super().__init__(backend, **options)
        self._statistics_graph = statistics_graph
        self._statistics_overrides = dict(statistics_overrides or {})

    def statistics_for(self, atom: RelationAtom):
        override = self._statistics_overrides.get(atom.relation_id)
        if override is not None:
            return override
        return self._statistics_graph.statistics_for(atom)

    def statistics_for_bound(
        self,
        atom: RelationAtom,
        *,
        binding_rows: Sequence[Mapping[str, BindingValue]],
        binding_variables: Sequence[str],
    ) -> AtomStatistics:
        """Count exact fixture matches for the observed typed binding set."""
        if not isinstance(atom, RelationAtom):
            raise TypeError("atom must be a RelationAtom")
        if isinstance(binding_rows, (str, bytes)) or not isinstance(binding_rows, Sequence):
            raise TypeError("binding_rows must be a sequence of typed mappings")
        if isinstance(binding_variables, (str, bytes)) or not isinstance(binding_variables, Sequence):
            raise TypeError("binding_variables must be a sequence of names")
        names = tuple(binding_variables)
        atom_variable_names = {
            term.name for term in (atom.left, atom.right) if isinstance(term, Variable)
        }
        if not names or len(set(names)) != len(names) or not set(names) <= atom_variable_names:
            raise ValueError("binding_variables must be distinct variables bound by the atom")

        unique_bindings: dict[
            tuple[tuple[str, tuple[str, str, str | None, str | None]], ...],
            dict[str, BindingValue],
        ] = {}
        for row in binding_rows:
            if not isinstance(row, Mapping):
                raise TypeError("each binding row must be a mapping")
            values = {name: row.get(name) for name in names}
            if any(not isinstance(value, BindingValue) for value in values.values()):
                raise ValueError("each binding row must contain every typed binding variable")
            key = tuple((name, values[name].identity_key) for name in names)
            unique_bindings.setdefault(key, values)

        row_count = 0
        matched_values: dict[str, set[tuple[str, str, str | None, str | None]]] = {
            name: set() for name in names
        }
        for values in unique_bindings.values():
            def bind(term):
                if isinstance(term, Variable) and term.name in values:
                    return values[term.name]
                return term

            bounded_atom = RelationAtom(
                bind(atom.left),
                atom.relation_id,
                bind(atom.right),
                atom.direction,
            )
            matched_count = self._statistics_graph.statistics_for(bounded_atom).row_count
            row_count += matched_count
            if matched_count:
                for name in names:
                    matched_values[name].add(values[name].identity_key)
        return AtomStatistics(
            row_count=row_count,
            distinct_values_by_variable={
                name: len(values) for name, values in matched_values.items()
            },
        )


def _fixture(
    *,
    candidate_count: int = PATH_CANDIDATE_COUNT,
    decoy_count_per_predicate: int = DECOY_COUNT_PER_PREDICATE,
) -> tuple[tuple[Triple, ...], tuple[RelationAtom, ...], dict[str, str]]:
    if type(candidate_count) is not int or not 1 <= candidate_count <= VALUES_ROW_LIMIT * VALUES_CHUNK_LIMIT:
        raise ValueError("candidate_count must fit the configured one-to-two VALUES chunks")
    if type(decoy_count_per_predicate) is not int or decoy_count_per_predicate < 0:
        raise ValueError("decoy_count_per_predicate must be a nonnegative integer")
    us_candidate_count = (candidate_count * 200 + PATH_CANDIDATE_COUNT - 1) // PATH_CANDIDATE_COUNT
    actor_candidate_count = (candidate_count * 128 + PATH_CANDIDATE_COUNT - 1) // PATH_CANDIDATE_COUNT
    triples = [
        Triple(_uri(f"m.seed{index:04d}"), "rel.employer", _uri("m.acme"))
        for index in range(candidate_count)
    ]
    # The transport returns this identical edge twice; answer candidates stay unique.
    triples.append(Triple(_uri("m.seed0000"), "rel.employer", _uri("m.acme")))
    triples.extend(
        Triple(
            _uri(f"m.seed{index:04d}"),
            "rel.nationality",
            _uri("m.us" if index < us_candidate_count else "m.ca"),
        )
        for index in range(candidate_count)
    )
    triples.extend(
        Triple(_uri(f"m.nat_decoy{index:05d}"), "rel.nationality", _uri("m.us"))
        for index in range(decoy_count_per_predicate)
    )
    triples.extend(
        Triple(
            _uri(f"m.seed{index:04d}"),
            "rel.profession",
            _uri("m.actor" if index < actor_candidate_count else "m.musician"),
        )
        for index in range(candidate_count)
    )
    triples.extend(
        Triple(_uri(f"m.prof_decoy{index:05d}"), "rel.profession", _uri("m.actor"))
        for index in range(decoy_count_per_predicate)
    )
    answer = Variable("answer", ValueKind.URI)
    constraints = (
        RelationAtom(answer, "rel.nationality", _uri("m.us")),
        RelationAtom(answer, "rel.profession", _uri("m.actor")),
    )
    names = {
        f"m.seed{index:04d}": f"Seed {index:04d}"
        for index in range(candidate_count)
    }
    return tuple(triples), constraints, names


def build_cor_chunk_stress_run(
    *,
    binding_pushdown: bool,
    attempt_limit: int,
    run_id: str,
    candidate_count: int = PATH_CANDIDATE_COUNT,
    decoy_count_per_predicate: int = DECOY_COUNT_PER_PREDICATE,
    use_fixture_statistics: bool = False,
    misleading_fixture_statistics: bool = False,
    use_bound_statistics: bool = False,
) -> CoRChunkStressRun:
    """Run one CoRAgent answer with a shared cap and a deterministic large graph."""
    if type(binding_pushdown) is not bool:
        raise ValueError("binding_pushdown must be a boolean")
    if type(attempt_limit) is not int or attempt_limit < 0:
        raise ValueError("attempt_limit must be a nonnegative integer")
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("run_id must be non-empty")
    if type(use_fixture_statistics) is not bool:
        raise ValueError("use_fixture_statistics must be a boolean")
    if type(misleading_fixture_statistics) is not bool:
        raise ValueError("misleading_fixture_statistics must be a boolean")
    if type(use_bound_statistics) is not bool:
        raise ValueError("use_bound_statistics must be a boolean")
    if misleading_fixture_statistics and not use_fixture_statistics:
        raise ValueError("misleading_fixture_statistics requires use_fixture_statistics")
    if use_bound_statistics and not use_fixture_statistics:
        raise ValueError("use_bound_statistics requires use_fixture_statistics")

    triples, constraints, names = _fixture(
        candidate_count=candidate_count,
        decoy_count_per_predicate=decoy_count_per_predicate,
    )
    usage = Usage(sparql_attempts=attempt_limit)
    budget = RequestBudget(
        total=usage,
        per_case_method=usage,
        case_methods=[CASE_METHOD],
        input_nusd_per_token=1,
        output_nusd_per_token=1,
        wall_seconds=120,
        clock=lambda: 0,
    )
    statistics_graph = InMemoryGraphAdapter(triples)
    backend = _SyntheticSparqlBackend(snapshot_sha256=statistics_graph.snapshot_sha256)
    raw_transport = _SyntheticSparqlJsonTransport(triples)
    transport = OfflineBudgetedQueryExecutor(raw_transport, budget, CASE_METHOD)
    adapter_type = _FixtureStatisticsSparqlAdapter if use_fixture_statistics else RelationalSparqlAdapter
    adapter_options = {
        "query_executor": transport,
        "row_limit": GRAPH_ROW_LIMIT,
        "max_values_rows": VALUES_ROW_LIMIT,
        "max_values_chunks": VALUES_CHUNK_LIMIT,
    }
    if use_fixture_statistics:
        adapter_options["statistics_graph"] = statistics_graph
        if misleading_fixture_statistics:
            if len(constraints) != 2 or len({atom.relation_id for atom in constraints}) != 2:
                raise ValueError(
                    "misleading fixture profile requires two distinct terminal relations"
                )
            exact_statistics = {
                atom.relation_id: statistics_graph.statistics_for(atom)
                for atom in constraints
            }
            first, second = constraints
            # Keep each summary internally consistent and URI-typed while
            # deliberately associating it with the other terminal predicate.
            adapter_options["statistics_overrides"] = {
                first.relation_id: exact_statistics[second.relation_id],
                second.relation_id: exact_statistics[first.relation_id],
            }
    adapter = adapter_type(
        backend,
        **adapter_options,
    )
    agent = OfflineConstrainedCoRAgent(
        adapter=adapter,
        entity_names=names,
        run_id=run_id,
        depth=1,
        binding_pushdown=binding_pushdown,
        use_bound_statistics=use_bound_statistics,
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
            _QUESTION,
            [Entity(id="m.acme", name="Example Company")],
            relational_constraints=constraints,
        )
    if agent.last_execution is None:
        raise AssertionError("CoRAgent did not reach terminal relational constraints")
    run = SyntheticCoRRun(adapter, agent, answer, agent.last_execution)
    return CoRChunkStressRun(run, budget, transport, raw_transport, binding_pushdown, attempt_limit)


def _lineage_rows(run: SyntheticCoRRun) -> list[dict[str, Any]]:
    path_row_ids = {
        row_id
        for row in run.execution.path_result.rows
        for row_id in row.source_row_ids
    }
    rows = []
    for row in run.execution.constrained_result.rows:
        answer_id = row.bindings["answer"].value
        source_path_row_ids = sorted(set(row.source_row_ids) & path_row_ids)
        if not source_path_row_ids:
            raise AssertionError(f"constraint row {answer_id} lost its CoR path-row provenance")
        rows.append({
            "answer_id": answer_id,
            "source_path_row_ids": source_path_row_ids,
            "source_query_count": len(row.source_query_ids),
            "source_row_count": len(row.source_row_ids),
        })
    return rows


def _scenario(scenario_id: str, stress: CoRChunkStressRun) -> dict[str, Any]:
    run = stress.run
    counts: dict[str, dict[str, int]] = {}
    for call in run.adapter.calls:
        relation_id = str(call["relation_id"])
        relation = counts.setdefault(
            relation_id,
            {"attempted_adapter_calls": 0, "transport_dispatches": 0, "returned_rows": 0},
        )
        relation["attempted_adapter_calls"] += 1
        relation["transport_dispatches"] += call.get("transport_executed") == "true"
        relation["returned_rows"] += int(call.get("response_row_count", "0"))
    terminal_rows = sum(counts.get(relation, {}).get("returned_rows", 0) for relation in _TERMINAL_RELATIONS)
    traces = [list(execution.trace.events) for execution in run.agent.executions]
    trace_errors = [execution.trace.validate() for execution in run.agent.executions]
    answer_ids = list(run.execution.constrained_result.emitted_ids)
    answer_row_ids = [row.bindings["answer"].value for row in run.execution.constrained_result.rows]
    return {
        "scenario_id": scenario_id,
        "binding_pushdown": stress.binding_pushdown,
        "request_budget_enabled": True,
        "attempt_limit": stress.attempt_limit,
        "reserved_sparql_attempts": stress.budget.reserved.sparql_attempts,
        "transport_dispatches": stress.transport.transport_calls,
        "denied_before_dispatch": stress.transport.denied_calls,
        "terminal_action": run.answer.get("action"),
        "path_state": run.execution.path_result.state.value,
        "constraint_state": run.execution.constrained_result.state.value,
        "path_candidate_count": len(run.execution.path_result.emitted_ids),
        "reasoner_candidate_count": len(run.agent.reasoning_candidates),
        "path_row_count": len(run.execution.path_result.rows),
        "answer_ids": answer_ids,
        "answer_row_count": len(answer_row_ids),
        "answer_multiplicity_by_id": dict(sorted(Counter(answer_row_ids).items())),
        "answer_lineage": _lineage_rows(run),
        "execution_query_counts": list(run.agent.execution_query_counts),
        "terminal_returned_rows": terminal_rows,
        "returned_rows_by_relation": counts,
        "direct_fallback_calls": run.agent.direct_fallback_calls,
        "request_attempts": list(stress.transport.attempts),
        "execution_traces": traces,
        "trace_validation_errors": trace_errors,
    }


def run_cor_chunk_stress_comparison() -> dict[str, Any]:
    """Compare bounded VALUES and unbound execution under the same run cap."""
    unbound = build_cor_chunk_stress_run(
        binding_pushdown=False,
        attempt_limit=5,
        run_id="synthetic-cor-stress-unbound",
    )
    chunked = build_cor_chunk_stress_run(
        binding_pushdown=True,
        attempt_limit=5,
        run_id="synthetic-cor-stress-chunked",
    )
    denied = build_cor_chunk_stress_run(
        binding_pushdown=True,
        attempt_limit=3,
        run_id="synthetic-cor-stress-denied",
    )
    scenarios = [
        _scenario("unbound_reference_cap5", unbound),
        _scenario("chunked_values_cap5", chunked),
        _scenario("chunked_values_denied_at_cap3", denied),
    ]
    baseline = scenarios[0]
    bounded = scenarios[1]
    failed = scenarios[2]
    if baseline["answer_ids"] != bounded["answer_ids"]:
        raise AssertionError("chunked VALUES changed the complete CoR answer ID set")
    if baseline["answer_multiplicity_by_id"] != bounded["answer_multiplicity_by_id"]:
        raise AssertionError("chunked VALUES changed answer-row multiplicity")
    if (
        baseline["path_candidate_count"] != PATH_CANDIDATE_COUNT
        or bounded["reasoner_candidate_count"] != PATH_CANDIDATE_COUNT
        or baseline["reasoner_candidate_count"] != PATH_CANDIDATE_COUNT
    ):
        raise AssertionError("CoR did not expose every complete path candidate to reasoning")
    if (
        baseline["constraint_state"] != "complete"
        or bounded["constraint_state"] != "complete"
        or failed["terminal_action"] != "INCOMPLETE_EXECUTION"
        or failed["answer_ids"]
        or failed["direct_fallback_calls"] != 0
    ):
        raise AssertionError("incomplete chunk execution failed to suppress terminal answers")
    if any(errors for scenario in scenarios for errors in scenario["trace_validation_errors"]):
        raise AssertionError("CoR chunk stress trace validation failed")

    unbound_rows = baseline["terminal_returned_rows"]
    chunked_rows = bounded["terminal_returned_rows"]
    row_reduction = (unbound_rows - chunked_rows) / unbound_rows
    call_increase = (
        bounded["transport_dispatches"] - baseline["transport_dispatches"]
    ) / baseline["transport_dispatches"]
    return {
        "schema": "cor-relational-chunk-stress.v1",
        "dataset_scope": "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts",
        "external_requests": {"graph": 0, "openai": 0, "sparql": 0},
        "fixture": {
            "path_candidates": PATH_CANDIDATE_COUNT,
            "duplicate_path_edges": 1,
            "decoy_rows_per_terminal_predicate": DECOY_COUNT_PER_PREDICATE,
            "terminal_constraints": list(_TERMINAL_RELATIONS),
            "values_row_limit": VALUES_ROW_LIMIT,
            "values_chunk_limit": VALUES_CHUNK_LIMIT,
            "graph_row_limit": GRAPH_ROW_LIMIT,
            "shared_budget_for_complete_comparison": 5,
        },
        "comparison": {
            "same_request_cap": 5,
            "unbound_terminal_returned_rows": unbound_rows,
            "chunked_terminal_returned_rows": chunked_rows,
            "terminal_returned_row_reduction_fraction": round(row_reduction, 6),
            "unbound_transport_dispatches": baseline["transport_dispatches"],
            "chunked_transport_dispatches": bounded["transport_dispatches"],
            "transport_dispatch_increase_fraction": round(call_increase, 6),
            "interpretation": "Synthetic JSON rows returned to the local adapter; this does not measure endpoint graph scans, remote transfer, latency, or cost.",
        },
        "scenarios": scenarios,
    }


def summarize_cor_chunk_stress(record: dict[str, Any], *, trace_artifact: str) -> dict[str, Any]:
    """Create a small page payload; complete traces remain in a lazy-loaded record."""
    if record.get("schema") != "cor-relational-chunk-stress.v1":
        raise ValueError("unsupported CoR chunk-stress record")
    summary_fields = (
        "scenario_id",
        "binding_pushdown",
        "request_budget_enabled",
        "attempt_limit",
        "reserved_sparql_attempts",
        "transport_dispatches",
        "denied_before_dispatch",
        "terminal_action",
        "path_state",
        "constraint_state",
        "path_candidate_count",
        "reasoner_candidate_count",
        "path_row_count",
        "answer_ids",
        "answer_row_count",
        "answer_multiplicity_by_id",
        "execution_query_counts",
        "terminal_returned_rows",
        "returned_rows_by_relation",
        "direct_fallback_calls",
        "request_attempts",
        "trace_validation_errors",
    )
    compact_scenarios = []
    for scenario in record["scenarios"]:
        compact = {key: scenario[key] for key in summary_fields}
        compact["answer_rows_with_path_provenance"] = len(scenario["answer_lineage"])
        compact["trace_event_counts"] = [len(events) for events in scenario["execution_traces"]]
        compact_scenarios.append(compact)
    return {
        "schema": "cor-relational-chunk-stress-summary.v1",
        "source_schema": record["schema"],
        "dataset_scope": record["dataset_scope"],
        "external_requests": record["external_requests"],
        "fixture": record["fixture"],
        "comparison": record["comparison"],
        "trace_artifact": trace_artifact,
        "scenarios": compact_scenarios,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--summary-output", type=Path)
    args = parser.parse_args(argv)
    record = run_cor_chunk_stress_comparison()
    full_payload = json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    summary_payload = None
    if args.summary_output is not None:
        if args.summary_output.resolve() == args.output.resolve():
            parser.error("--summary-output must differ from --output")
        summary = summarize_cor_chunk_stress(record, trace_artifact=args.output.name)
        summary_payload = json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        if args.summary_output.exists():
            raise SystemExit(f"refusing to overwrite existing output: {args.summary_output}")
    if args.output.exists():
        raise SystemExit(f"refusing to overwrite existing output: {args.output}")
    try:
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(full_payload)
    except FileExistsError as exc:
        raise SystemExit(f"refusing to overwrite existing output: {args.output}") from exc
    if args.summary_output is not None and summary_payload is not None:
        try:
            with args.summary_output.open("x", encoding="utf-8") as stream:
                stream.write(summary_payload)
        except FileExistsError as exc:
            raise SystemExit(f"refusing to overwrite existing output: {args.summary_output}") from exc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
