"""Controlled offline comparison of typed SPARQL VALUES pushdown."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from chain_of_relations.schema import Entity, Relation

from integrations.cor_relational import execute_cor_constraints
from relational.bindings import BindingValue, ValueKind
from relational.memory_adapter import InMemoryGraphAdapter, Triple
from relational.plan import RelationAtom, Variable
from relational.sparql_adapter import RelationalSparqlAdapter


FREEBASE_NS = "http://rdf.freebase.com/ns/"
BRANCHING_FACTOR = 4
UNRELATED_APPROVED_COUNT = 100
TRIPLE_PATTERN = re.compile(
    r"(?m)^\s{2}(\?[A-Za-z_][A-Za-z0-9_]*|ns:[A-Za-z0-9_.-]+)\s+"
    r"(ns:[A-Za-z0-9_.-]+)\s+"
    r"(\?[A-Za-z_][A-Za-z0-9_]*|ns:[A-Za-z0-9_.-]+)\s*\.\s*$"
)
VALUES_PATTERN = re.compile(r"\bVALUES\s+\(([^)]*)\)\s*\{(.*?)\}", re.DOTALL)


class _SyntheticBackend:
    def __init__(self, snapshot_sha256: str) -> None:
        self.snapshot_sha256 = snapshot_sha256

    def format_entity_node(self, entity_id: str) -> str:
        return entity_id if entity_id.startswith("ns:") else f"ns:{entity_id}"

    def format_relation_node(self, relation_id: str) -> str:
        return relation_id if relation_id.startswith("ns:") else f"ns:{relation_id}"

    def normalize_uri(self, value: str) -> str:
        return value.removeprefix(FREEBASE_NS)

    def execute_sparql_with_meta(self, sparql_txt: str):
        raise AssertionError("synthetic runs must use the injected offline JSON transport")


class _SyntheticValuesTransport:
    """Evaluate the rendered URI triple patterns against an in-memory graph."""

    def __init__(self, triples: tuple[Triple, ...]) -> None:
        self.triples = triples
        self.queries: list[str] = []
        self.returned_row_counts: list[int] = []

    @staticmethod
    def _id(term: str) -> str:
        if not term.startswith("ns:"):
            raise ValueError(f"synthetic fixture only accepts ns: URI terms, received {term!r}")
        return term.removeprefix("ns:")

    def __call__(self, query: str) -> dict[str, object]:
        self.queries.append(query)
        pattern = TRIPLE_PATTERN.search(query)
        if pattern is None:
            raise AssertionError("unsupported query in the synthetic SPARQL transport")
        subject_term, relation_term, object_term = pattern.groups()
        relation_id = self._id(relation_term)

        values_match = VALUES_PATTERN.search(query)
        values_rows: list[dict[str, str]] | None = None
        if values_match is not None:
            variables = [token.removeprefix("?") for token in values_match.group(1).split()]
            values_rows = []
            for raw_row in re.findall(r"\(([^()]*)\)", values_match.group(2)):
                terms = raw_row.split()
                if len(terms) != len(variables):
                    raise AssertionError("VALUES row width differs from its variable list")
                values_rows.append({name: self._id(term) for name, term in zip(variables, terms)})

        results: dict[tuple[tuple[str, str], ...], dict[str, dict[str, str]]] = {}
        for triple in self.triples:
            if triple.relation_id != relation_id:
                continue
            subject_id = triple.subject.value
            object_id = triple.object.value
            if subject_term.startswith("ns:") and self._id(subject_term) != subject_id:
                continue
            if object_term.startswith("ns:") and self._id(object_term) != object_id:
                continue

            raw: dict[str, dict[str, str]] = {}
            typed_values: dict[str, str] = {}
            if subject_term.startswith("?"):
                name = subject_term.removeprefix("?")
                typed_values[name] = subject_id
                raw[name] = {"type": "uri", "value": f"{FREEBASE_NS}{subject_id}"}
            if object_term.startswith("?"):
                name = object_term.removeprefix("?")
                typed_values[name] = object_id
                raw[name] = {"type": "uri", "value": f"{FREEBASE_NS}{object_id}"}
            if values_rows is not None and not any(
                all(typed_values.get(name) == value for name, value in values.items())
                for values in values_rows
            ):
                continue
            key = tuple(sorted((name, item["value"]) for name, item in raw.items()))
            results.setdefault(key, raw)

        rows = [results[key] for key in sorted(results)]
        self.returned_row_counts.append(len(rows))
        return {"status": "ok", "timed_out": False, "rows": rows}


def _fixture(depth: int) -> tuple[tuple[Triple, ...], tuple[Relation, ...], tuple[RelationAtom, ...]]:
    triples: list[Triple] = []
    frontier = ["m.root"]
    true_parent = "m.root"
    for hop in range(1, depth + 1):
        relation_id = f"rel.path_{hop}"
        next_frontier: list[str] = []
        true_child = "m.answer" if hop == depth else f"m.path_{hop}_true"
        for parent_index, parent_id in enumerate(frontier):
            for branch in range(BRANCHING_FACTOR):
                if parent_id == true_parent and branch == 0:
                    child_id = true_child
                else:
                    child_id = f"m.h{hop}_{parent_index}_{branch}"
                triples.append(Triple(
                    BindingValue.uri(parent_id),
                    relation_id,
                    BindingValue.uri(child_id),
                ))
                next_frontier.append(child_id)
        frontier = next_frontier
        true_parent = true_child

    for answer_id in frontier:
        approved = answer_id == "m.answer"
        triples.append(Triple(
            BindingValue.uri(answer_id),
            "rel.approved",
            BindingValue.uri("m.yes" if approved else "m.no"),
        ))
    for index in range(UNRELATED_APPROVED_COUNT):
        triples.append(Triple(
            BindingValue.uri(f"m.unrelated_{index:03d}"),
            "rel.approved",
            BindingValue.uri("m.yes"),
        ))

    relations = tuple(
        Relation(id=f"rel.path_{hop}", score=1.0, left=True)
        for hop in range(1, depth + 1)
    )
    constraint = RelationAtom(
        Variable("answer", ValueKind.URI),
        "rel.approved",
        BindingValue.uri("m.yes"),
    )
    return tuple(triples), relations, (constraint,)


def _run_case(
    depth: int,
    *,
    binding_pushdown: bool,
    include_complete_trace: bool = False,
) -> dict[str, object]:
    triples, relations, constraints = _fixture(depth)
    snapshot = InMemoryGraphAdapter(triples).snapshot_sha256
    transport = _SyntheticValuesTransport(triples)
    adapter = RelationalSparqlAdapter(
        _SyntheticBackend(snapshot),
        row_limit=1000,
        max_values_rows=256,
        query_executor=transport,
    )
    run_id = f"synthetic-values-depth-{depth}"
    topic = Entity(id="m.root", name="Synthetic root")
    prefix = execute_cor_constraints(
        topic,
        relations,
        (),
        adapter,
        run_id=f"{run_id}-path",
        binding_pushdown=binding_pushdown,
    )
    terminal = execute_cor_constraints(
        topic,
        relations,
        constraints,
        adapter,
        run_id=f"{run_id}-terminal",
        path_seed=prefix.path_seed,
        binding_pushdown=binding_pushdown,
    )

    query_records = []
    for index, (call, query, row_count) in enumerate(
        zip(adapter.calls, transport.queries, transport.returned_row_counts)
    ):
        values_match = VALUES_PATTERN.search(query)
        query_records.append({
            "index": index,
            "relation_id": call["relation_id"],
            "direction": call["direction"],
            "query_id": call["query_id"],
            "transport_executed": call.get("transport_executed") == "true",
            "binding_variables": call.get("binding_variables", "").split(",") if call.get("binding_variables") else [],
            "binding_row_count": int(call.get("binding_row_count", "0")),
            "response_row_count": row_count,
            "has_values_clause": values_match is not None,
            "values_clause": values_match.group(0) if values_match is not None else None,
            "query_text": query,
        })

    result_ids = list(terminal.constrained_result.emitted_ids)
    evidence = [item.to_dict() for item in terminal.constrained_result.emitted_answers]
    query_ids = sorted({query_id for item in terminal.constrained_result.emitted_answers for query_id in item.query_ids})
    total_response_rows = sum(transport.returned_row_counts)
    path_trace_errors = prefix.trace.validate()
    terminal_trace_errors = terminal.trace.validate()
    if path_trace_errors or terminal_trace_errors:
        raise AssertionError(f"depth-{depth} trace validation failed")

    return {
        "binding_pushdown_enabled": binding_pushdown,
        "depth": depth,
        "path_state": prefix.path_result.state.value,
        "terminal_state": terminal.constrained_result.state.value,
        "path_candidate_count": len(prefix.path_result.emitted_ids),
        "path_candidate_ids": list(prefix.path_result.emitted_ids),
        "answer_ids": result_ids,
        "answer_evidence": evidence,
        "answer_query_ids": query_ids,
        "adapter_query_count": len(adapter.calls),
        "transport_call_count": len(transport.queries),
        "synthetic_response_row_count": total_response_rows,
        "per_query_response_rows": list(transport.returned_row_counts),
        "binding_queries": [item for item in query_records if item["has_values_clause"]],
        "queries": query_records,
        "trace_event_counts": {
            "path": len(prefix.trace.events),
            "terminal": len(terminal.trace.events),
        },
        "path_trace": list(prefix.trace.events) if include_complete_trace else None,
        "terminal_trace": list(terminal.trace.events) if include_complete_trace else None,
        "trace_validation_errors": {
            "path": path_trace_errors,
            "terminal": terminal_trace_errors,
        },
    }


def run_synthetic_ablation() -> dict[str, object]:
    cases = []
    for depth in (1, 2, 3):
        reference = _run_case(
            depth,
            binding_pushdown=False,
        )
        optimized = _run_case(
            depth,
            binding_pushdown=True,
            include_complete_trace=depth == 3,
        )
        if reference["answer_ids"] != optimized["answer_ids"]:
            raise AssertionError(f"VALUES pushdown changed answer IDs at depth {depth}")
        if reference["answer_query_ids"] != optimized["answer_query_ids"]:
            raise AssertionError(f"VALUES pushdown changed answer query provenance at depth {depth}")
        if reference["path_candidate_ids"] != optimized["path_candidate_ids"]:
            raise AssertionError(f"VALUES pushdown changed path candidates at depth {depth}")
        if reference["adapter_query_count"] != optimized["adapter_query_count"]:
            raise AssertionError(f"VALUES pushdown unexpectedly changed atom query count at depth {depth}")
        if reference["terminal_state"] != "complete" or optimized["terminal_state"] != "complete":
            raise AssertionError(f"depth-{depth} fixture did not complete in both execution modes")
        if optimized["synthetic_response_row_count"] >= reference["synthetic_response_row_count"]:
            raise AssertionError(f"VALUES pushdown returned no fewer fixture rows at depth {depth}")
        if not optimized["binding_queries"]:
            raise AssertionError(f"depth-{depth} did not emit a SPARQL VALUES query")

        before = int(reference["synthetic_response_row_count"])
        after = int(optimized["synthetic_response_row_count"])
        cases.append({
            "depth": depth,
            "reference": reference,
            "values_pushdown": optimized,
            "answer_ids_equal": True,
            "answer_query_provenance_equal": True,
            "path_candidates_equal": True,
            "adapter_query_count_equal": True,
            "synthetic_response_rows_avoided": before - after,
            "synthetic_response_row_reduction_fraction": (before - after) / before,
        })

    return {
        "schema": "relational-values-pushdown.v1",
        "evidence_scope": "offline synthetic URI triples and an injected SPARQL JSON transport",
        "dataset_scope": "synthetic_only; no CWQ, Fresh50, gold labels, or holdouts",
        "external_requests": {"openai": 0, "sparql": 0, "graph": 0},
        "fixture_parameters": {
            "branching_factor_per_path_step": BRANCHING_FACTOR,
            "unrelated_positive_filter_rows": UNRELATED_APPROVED_COUNT,
            "row_limit": 1000,
            "max_values_rows": 256,
        },
        "interpretation": (
            "The bound query returns fewer synthetic SPARQL JSON rows while preserving typed answers, "
            "path candidates, and query provenance. Atom request counts remain equal. This does not "
            "measure remote scan work, latency, endpoint behavior, or benchmark accuracy."
        ),
        "cases": cases,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    record = run_synthetic_ablation()
    payload = json.dumps(record, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    if args.output is None:
        print(payload, end="")
    else:
        args.output.write_text(payload, encoding="utf-8")
        print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
