"""Build a deterministic synthetic demonstration of typed relational execution."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from diagnostics.trace_contract import TRACE_SCHEMA_VERSION, TraceRecorder
from relational.bindings import BindingValue, ValueKind
from relational.executor import ExecutionResult, RelationalExecutor
from relational.memory_adapter import InMemoryGraphAdapter, Triple
from relational.plan import And, Direction, Or, RelationAtom, RelationalPlan, Variable, relation_atom_key
from relational.planner import JoinOrderDecision, optimize_conjunction
from relational.trace_adapter import append_execution_events


_DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "web" / "relational-demo.json"
_FIXTURE_COHORT = "synthetic-relational-demo-v1"


def _uri(value: str) -> BindingValue:
    return BindingValue.uri(value)


def _literal(value: str, datatype: str) -> BindingValue:
    return BindingValue.literal(value, datatype=datatype)


def _person_plan() -> RelationalPlan:
    person = Variable("person", ValueKind.URI)
    profession = Variable("profession", ValueKind.URI)
    country = Variable("country", ValueKind.URI)
    return RelationalPlan(
        root=And(
            RelationAtom(person, "rel.profession", profession),
            RelationAtom(person, "rel.nationality", country),
        ),
        answer=person,
    )


def _typed_identity_plan() -> RelationalPlan:
    candidate = Variable("candidate", ValueKind.URI)
    count = Variable("count", ValueKind.LITERAL)
    return RelationalPlan(
        root=And(
            RelationAtom(candidate, "rel.measured_count", count),
            RelationAtom(candidate, "rel.declared_count", count),
        ),
        answer=candidate,
    )


def _or_plan() -> RelationalPlan:
    answer = Variable("answer", ValueKind.URI)
    source = Variable("source", ValueKind.URI)
    return RelationalPlan(
        Or((
            RelationAtom(answer, "rel.primary", source),
            RelationAtom(answer, "rel.alias", source),
        )),
        answer,
    )


def _join_order_fixture() -> tuple[RelationalPlan, tuple[Triple, ...], tuple[RelationAtom, ...]]:
    person = Variable("person", ValueKind.URI)
    alpha = RelationAtom(person, "rel.alpha", Variable("alpha_value", ValueKind.URI))
    beta = RelationAtom(person, "rel.beta", Variable("beta_value", ValueKind.URI))
    gamma = RelationAtom(person, "rel.gamma", Variable("gamma_value", ValueKind.URI))
    plan = RelationalPlan(
        And(
            And(
                alpha,
                beta,
            ),
            gamma,
        ),
        person,
    )
    triples: list[Triple] = []
    for index in range(1, 9):
        entity = _uri(f"m.synthetic_p{index}")
        triples.append(Triple(entity, "rel.alpha", _uri(f"m.synthetic_alpha{index}")))
        triples.append(Triple(entity, "rel.beta", _uri(f"m.synthetic_beta{index}")))
    triples.append(Triple(_uri("m.synthetic_p1"), "rel.gamma", _uri("m.synthetic_gamma1")))
    return plan, tuple(triples), (alpha, beta, gamma)


def _triangle_fixture() -> tuple[RelationalPlan, tuple[Triple, ...], tuple[RelationAtom, ...]]:
    x = Variable("x", ValueKind.URI)
    y = Variable("y", ValueKind.URI)
    z = Variable("z", ValueKind.URI)
    alpha = RelationAtom(x, "rel.triangle_alpha", y)
    beta = RelationAtom(x, "rel.triangle_beta", z)
    gamma = RelationAtom(y, "rel.triangle_gamma", z)
    plan = RelationalPlan(And(And(alpha, beta), gamma), x)
    triples: list[Triple] = []
    for index in range(1, 5):
        triples.extend((
            Triple(_uri("m.synthetic_x1"), "rel.triangle_alpha", _uri(f"m.synthetic_y{index}")),
            Triple(_uri("m.synthetic_x1"), "rel.triangle_beta", _uri(f"m.synthetic_z{index}")),
            Triple(_uri(f"m.synthetic_y{index}"), "rel.triangle_gamma", _uri(f"m.synthetic_z{index}")),
        ))
    return plan, tuple(triples), (alpha, beta, gamma)


def _distinct_count_propagation_fixture() -> tuple[RelationalPlan, tuple[Triple, ...], tuple[RelationAtom, ...]]:
    x = Variable("x", ValueKind.URI)
    y = Variable("y", ValueKind.URI)
    a = RelationAtom(x, "rel.cap_a", y)
    b = RelationAtom(y, "rel.cap_b", Variable("z", ValueKind.URI))
    c = RelationAtom(x, "rel.cap_c", Variable("w", ValueKind.URI))
    d = RelationAtom(x, "rel.cap_d", Variable("q", ValueKind.URI))
    plan = RelationalPlan(And(And(a, b), And(c, d)), x)
    triples = tuple(
        [
            Triple(_uri(f"m.cap_x{index}"), "rel.cap_a", _uri(f"m.cap_y{index}"))
            for index in range(8)
        ]
        + [Triple(_uri("m.cap_y0"), "rel.cap_b", _uri("m.cap_z0"))]
        + [
            Triple(_uri(f"m.cap_x{index}"), "rel.cap_c", _uri(f"m.cap_w{index}"))
            for index in range(4)
        ]
        + [
            Triple(_uri("m.cap_x0"), "rel.cap_d", _uri(f"m.cap_q{index}"))
            for index in range(3)
        ]
    )
    return plan, triples, (a, b, c, d)


def _skew_frequency_fixture(
    left_keys: tuple[str, ...],
    right_keys: tuple[str, ...],
) -> tuple[RelationalPlan, tuple[Triple, ...], tuple[RelationAtom, RelationAtom]]:
    x = Variable("x", ValueKind.URI)
    y = Variable("y", ValueKind.URI)
    z = Variable("z", ValueKind.URI)
    left = RelationAtom(x, "rel.skew_left", y)
    right = RelationAtom(y, "rel.skew_right", z)
    plan = RelationalPlan(And(left, right), x)
    triples = tuple(
        [
            Triple(_uri(f"m.skew_x{index}"), "rel.skew_left", _uri(f"m.skew_{key}"))
            for index, key in enumerate(left_keys)
        ]
        + [
            Triple(_uri(f"m.skew_{key}"), "rel.skew_right", _uri(f"m.skew_z{index}"))
            for index, key in enumerate(right_keys)
        ]
    )
    return plan, triples, (left, right)


def _disjoint_domain_fixture() -> tuple[RelationalPlan, tuple[Triple, ...], tuple[RelationAtom, ...]]:
    person = Variable("person", ValueKind.URI)
    left = RelationAtom(person, "rel.disjoint_left", Variable("left_value", ValueKind.URI))
    right = RelationAtom(person, "rel.disjoint_right", Variable("right_value", ValueKind.URI))
    plan = RelationalPlan(And(left, right), person)
    triples = (
        Triple(_uri("m.left1"), "rel.disjoint_left", _uri("m.role1")),
        Triple(_uri("m.left2"), "rel.disjoint_left", _uri("m.role2")),
        Triple(_uri("m.right1"), "rel.disjoint_right", _uri("m.place1")),
        Triple(_uri("m.right2"), "rel.disjoint_right", _uri("m.place2")),
    )
    return plan, triples, (left, right)


def _over_cap_frequency_fixture() -> tuple[RelationalPlan, tuple[Triple, ...], tuple[RelationAtom, RelationAtom]]:
    x = Variable("x", ValueKind.URI)
    y = Variable("y", ValueKind.URI)
    z = Variable("z", ValueKind.URI)
    left = RelationAtom(x, "rel.frequency_cap_left", y)
    right = RelationAtom(y, "rel.frequency_cap_right", z)
    plan = RelationalPlan(And(left, right), x)
    values = [f"m.cap_y{index}" for index in range(65)]
    left_values = [values[0], values[0], *values[1:]]
    right_values = [values[1], values[1], values[0], *values[2:]]
    triples = tuple(
        [
            Triple(_uri(f"m.cap_x{index}"), "rel.frequency_cap_left", _uri(value))
            for index, value in enumerate(left_values)
        ]
        + [
            Triple(_uri(value), "rel.frequency_cap_right", _uri(f"m.cap_z{index}"))
            for index, value in enumerate(right_values)
        ]
    )
    return plan, triples, (left, right)


def _multi_variable_frequency_fixture() -> tuple[
    RelationalPlan,
    tuple[Triple, ...],
    tuple[RelationAtom, RelationAtom],
]:
    x = Variable("x", ValueKind.URI)
    y = Variable("y", ValueKind.URI)
    left = RelationAtom(x, "rel.joint_frequency_left", y)
    right = RelationAtom(y, "rel.joint_frequency_right", x)
    plan = RelationalPlan(And(left, right), x)
    triples = (
        Triple(_uri("m.joint_x0"), "rel.joint_frequency_left", _uri("m.joint_y0")),
        Triple(_uri("m.joint_x1"), "rel.joint_frequency_left", _uri("m.joint_y1")),
        Triple(_uri("m.joint_y0"), "rel.joint_frequency_right", _uri("m.joint_x1")),
        Triple(_uri("m.joint_y1"), "rel.joint_frequency_right", _uri("m.joint_x0")),
    )
    return plan, triples, (left, right)


def _cartesian_frequency_fixture() -> tuple[
    RelationalPlan,
    tuple[Triple, ...],
    tuple[RelationAtom, RelationAtom, RelationAtom, RelationAtom],
]:
    root = Variable("root", ValueKind.URI)
    key = Variable("key", ValueKind.URI)
    a = RelationAtom(root, "rel.cartesian_a", Variable("root_value", ValueKind.URI))
    b = RelationAtom(root, "rel.cartesian_b", Variable("b_value", ValueKind.URI))
    c = RelationAtom(key, "rel.cartesian_c", Variable("c_value", ValueKind.URI))
    d = RelationAtom(key, "rel.cartesian_d", Variable("d_value", ValueKind.URI))
    plan = RelationalPlan(And(And(a, b), And(c, d)), root)
    triples = (
        Triple(_uri("m.cart_root0"), "rel.cartesian_a", _uri("m.cart_a0")),
        Triple(_uri("m.cart_root1"), "rel.cartesian_a", _uri("m.cart_a1")),
        Triple(_uri("m.cart_root0"), "rel.cartesian_b", _uri("m.cart_b0")),
        Triple(_uri("m.cart_root1"), "rel.cartesian_b", _uri("m.cart_b1")),
        Triple(_uri("m.cart_key0"), "rel.cartesian_c", _uri("m.cart_c0")),
        Triple(_uri("m.cart_key0"), "rel.cartesian_c", _uri("m.cart_c1")),
        Triple(_uri("m.cart_key1"), "rel.cartesian_c", _uri("m.cart_c2")),
        Triple(_uri("m.cart_key0"), "rel.cartesian_d", _uri("m.cart_d0")),
        Triple(_uri("m.cart_key1"), "rel.cartesian_d", _uri("m.cart_d1")),
        Triple(_uri("m.cart_key1"), "rel.cartesian_d", _uri("m.cart_d2")),
    )
    return plan, triples, (a, b, c, d)


def _empty_cartesian_frequency_fixture() -> tuple[
    RelationalPlan,
    tuple[Triple, ...],
    tuple[RelationAtom, RelationAtom, RelationAtom, RelationAtom],
]:
    root = Variable("root", ValueKind.URI)
    key = Variable("key", ValueKind.URI)
    a = RelationAtom(root, "rel.empty_a", Variable("a_value", ValueKind.URI))
    b = RelationAtom(root, "rel.empty_b", Variable("b_value", ValueKind.URI))
    c = RelationAtom(key, "rel.empty_c", Variable("c_value", ValueKind.URI))
    d = RelationAtom(key, "rel.empty_d", Variable("d_value", ValueKind.URI))
    plan = RelationalPlan(And(And(a, b), And(c, d)), root)
    triples = (
        Triple(_uri("m.empty_a"), "rel.empty_a", _uri("m.a_value")),
        Triple(_uri("m.empty_b"), "rel.empty_b", _uri("m.b_value")),
        Triple(_uri("m.empty_key"), "rel.empty_c", _uri("m.c_value")),
        Triple(_uri("m.empty_key"), "rel.empty_d", _uri("m.d_value")),
    )
    return plan, triples, (a, b, c, d)


def _repeated_predicate_fixture() -> tuple[RelationalPlan, tuple[Triple, ...], RelationAtom, RelationAtom]:
    person = Variable("person", ValueKind.URI)
    role = Variable("role", ValueKind.URI)
    broad = RelationAtom(person, "rel.edge", role)
    selective = RelationAtom(person, "rel.edge", _uri("m.anchor"), Direction.REVERSE)
    plan = RelationalPlan(And(broad, selective), person)
    triples = tuple(
        [
            Triple(_uri(f"m.person-{index}"), "rel.edge", _uri(f"m.role-{index}"))
            for index in range(8)
        ]
        + [Triple(_uri("m.anchor"), "rel.edge", _uri("m.person-0"))]
    )
    return plan, triples, broad, selective


def _atom_statistics(
    triples: tuple[Triple, ...],
    atoms: tuple[RelationAtom, ...],
) -> tuple[dict[str, int], dict[str, dict[str, int]]]:
    adapter = InMemoryGraphAdapter(triples)
    statistics = {atom.relation_id: adapter.statistics_for(atom) for atom in atoms}
    rows = {relation: value.row_count for relation, value in statistics.items()}
    distinct = {
        relation: dict(value.distinct_values_by_variable)
        for relation, value in statistics.items()
    }
    return rows, distinct


def _peak_intermediate_rows(result: ExecutionResult) -> int:
    return max(
        (
            int(event["output_row_count"])
            for event in result.events
            if event["event_type"] == "branch_merge"
        ),
        default=0,
    )


def _typed_rows(result: ExecutionResult) -> list[str]:
    return sorted(json.dumps(
        {name: value.to_dict() for name, value in row.bindings.items()},
        sort_keys=True,
        separators=(",", ":"),
    ) for row in result.rows)


def _join_order_report(
    decision: JoinOrderDecision,
    fixed: ExecutionResult,
    planned: ExecutionResult,
    perturbed_decision: JoinOrderDecision,
    perturbed: ExecutionResult,
) -> dict[str, Any]:
    def metrics(result: ExecutionResult) -> dict[str, Any]:
        return {
            "peak_intermediate_rows": _peak_intermediate_rows(result),
            "final_row_count": len(result.rows),
            "emitted_ids": list(result.emitted_ids),
            "adapter_query_count": sum(event["event_type"] == "query_completed" for event in result.events),
        }

    return {
        "evidence_scope": "one synthetic graph with exact in-memory counts for unfiltered relation scans",
        "estimate_source": "InMemoryGraphAdapter.statistics_for",
        "estimates_are_exact_for_synthetic_unfiltered_scans": True,
        "fixed_relation_order": list(decision.original_relation_ids),
        "estimated_relation_order": list(decision.planned_relation_ids),
        "estimated_rows_by_relation": dict(decision.estimate_by_relation),
        "distinct_counts_by_relation_variable": {
            relation: dict(counts)
            for relation, counts in decision.distinct_counts_by_relation_variable
        },
        "estimated_intermediate_rows_by_step": [
            {"relation_id": relation, "estimated_rows": rows}
            for relation, rows in decision.estimated_intermediate_rows_by_step
        ],
        "shared_variables_by_step": [
            {"relation_id": relation_id, "shared_variables": list(shared)}
            for relation_id, shared in decision.shared_variables_by_step
        ],
        "fixed_order": metrics(fixed),
        "estimated_order": metrics(planned),
        "perturbed_relation_order": list(perturbed_decision.planned_relation_ids),
        "perturbed_rows_by_relation": dict(perturbed_decision.estimate_by_relation),
        "perturbed_order": metrics(perturbed),
        "same_typed_result_rows": _typed_rows(fixed) == _typed_rows(planned),
        "perturbed_typed_result_rows_match": _typed_rows(fixed) == _typed_rows(perturbed),
        "interpretation": (
            "The estimate order reduces peak intermediate rows in this fixture while preserving typed results. "
            "Deliberately inflating the gamma hint removes that reduction while preserving results. All plans make "
            "three adapter queries; this does not establish lower network cost or runtime on Freebase."
        ),
    }


def _fanout_report(
    cardinality_only: JoinOrderDecision,
    distinct_count: JoinOrderDecision,
    cardinality_result: ExecutionResult,
    distinct_result: ExecutionResult,
    disjoint_ndv_decision: JoinOrderDecision,
    disjoint_frequency_decision: JoinOrderDecision,
    disjoint_result: ExecutionResult,
) -> dict[str, Any]:
    def metrics(result: ExecutionResult) -> dict[str, Any]:
        return {
            "peak_intermediate_rows": _peak_intermediate_rows(result),
            "final_row_count": len(result.rows),
            "emitted_ids": list(result.emitted_ids),
            "adapter_query_count": sum(event["event_type"] == "query_completed" for event in result.events),
        }

    disjoint_merge = next(
        event for event in disjoint_result.events if event["event_type"] == "branch_merge"
    )
    return {
        "evidence_scope": "synthetic triangle join with equal relation sizes and different shared-variable fan-out",
        "cardinality_only_order": list(cardinality_only.planned_relation_ids),
        "distinct_count_order": list(distinct_count.planned_relation_ids),
        "row_counts": dict(cardinality_only.estimate_by_relation),
        "distinct_counts_by_relation_variable": {
            relation: dict(counts)
            for relation, counts in distinct_count.distinct_counts_by_relation_variable
        },
        "distinct_count_estimated_intermediate_rows": [
            {"relation_id": relation, "estimated_rows": rows}
            for relation, rows in distinct_count.estimated_intermediate_rows_by_step
        ],
        "cardinality_only": metrics(cardinality_result),
        "distinct_count": metrics(distinct_result),
        "same_typed_result_rows": _typed_rows(cardinality_result) == _typed_rows(distinct_result),
        "estimation_assumption": "the NDV-only baseline assumes uniform independent values and has no domain-overlap evidence",
        "disjoint_domain_check": {
            "estimated_join_rows": disjoint_ndv_decision.estimated_intermediate_rows_by_step[-1][1],
            "ndv_only_estimated_join_rows": disjoint_ndv_decision.estimated_intermediate_rows_by_step[-1][1],
            "frequency_estimated_join_rows": disjoint_frequency_decision.estimated_intermediate_rows_by_atom[-1][1],
            "observed_join_rows": disjoint_merge["output_row_count"],
            "execution_state": disjoint_result.state.value,
            "emitted_ids": list(disjoint_result.emitted_ids),
            "trace_merge_completeness": disjoint_merge["completeness"]["state"],
        },
    }


def _distinct_count_consistency_report(
    decision: JoinOrderDecision,
    fixed: ExecutionResult,
    planned: ExecutionResult,
) -> dict[str, Any]:
    relation_by_key = dict(zip(decision.original_atom_keys, decision.original_relation_ids))
    row_estimates = dict(decision.estimated_intermediate_rows_by_atom)
    distinct_steps = [
        {
            "atom_key": atom_key,
            "relation_id": relation_by_key[atom_key],
            "estimated_rows": row_estimates[atom_key],
            "distinct_counts": dict(counts),
        }
        for atom_key, counts in decision.estimated_distinct_counts_by_atom_step
    ]
    invariant_holds = all(
        rows is None or all(count <= rows for count in dict(counts).values())
        for atom_key, counts in decision.estimated_distinct_counts_by_atom_step
        for rows in (row_estimates[atom_key],)
    )
    return {
        "evidence_scope": "one synthetic four-atom graph with exact per-atom scan statistics",
        "relation_order": list(decision.planned_relation_ids),
        "estimated_steps": distinct_steps,
        "distinct_counts_never_exceed_estimated_rows": invariant_holds,
        "after_cap_b_x_distinct_count": dict(
            dict(decision.estimated_distinct_counts_by_atom_step)[decision.original_atom_keys[1]]
        ).get("x"),
        "fixed_plan": {
            "peak_merge_rows": _peak_intermediate_rows(fixed),
            "final_row_count": len(fixed.rows),
            "adapter_query_count": sum(event["event_type"] == "query_completed" for event in fixed.events),
        },
        "planned": {
            "peak_merge_rows": _peak_intermediate_rows(planned),
            "final_row_count": len(planned.rows),
            "adapter_query_count": sum(event["event_type"] == "query_completed" for event in planned.events),
        },
        "same_typed_result_rows": _typed_rows(fixed) == _typed_rows(planned),
        "claim_boundary": (
            "estimate-coherence guard only; this fixture shows no reduction in peak merge rows or adapter calls"
        ),
    }


def _skew_estimate_report(cases: list[dict[str, Any]]) -> dict[str, Any]:
    input_statistics = [
        (case["scan_row_counts"], case["scan_distinct_counts"])
        for case in cases
    ]
    encoded_inputs = {json.dumps(item, sort_keys=True) for item in input_statistics}
    return {
        "evidence_scope": "three two-atom synthetic graphs with identical per-atom row and distinct counts",
        "same_scan_statistics": len(encoded_inputs) == 1,
        "cases": cases,
        "claim_boundary": (
            "single-variable distinct counts cannot represent key-frequency skew; no backend or benchmark conclusion"
        ),
    }


def _trace_for(
    *,
    scenario_id: str,
    plan: RelationalPlan,
    result: ExecutionResult,
    fixture_call_count: int,
    planning_evidence: dict[str, Any] | None = None,
) -> TraceRecorder:
    trace = TraceRecorder(
        dataset="synthetic_relational_fixture",
        question_id=f"synthetic-{scenario_id}",
        cohort_hash=_FIXTURE_COHORT,
        method="typed_relational_executor",
        run_id=f"demo-{scenario_id}",
        config_hash=plan.sha256,
        clock=lambda: datetime(2026, 12, 5, tzinfo=timezone.utc),
    )
    trace.emit(
        "execution_context",
        execution_source="local_in_memory_graph_fixture",
        fixture_adapter_calls=fixture_call_count,
        external_model_requests=0,
        external_graph_requests=0,
        benchmark_evaluation=False,
    )
    if planning_evidence is not None:
        evidence = dict(planning_evidence)
        if "candidate_selection_by_step" in evidence:
            def ordered_atom_keys(node: Any) -> list[str]:
                if isinstance(node, RelationAtom):
                    return [relation_atom_key(node)]
                if isinstance(node, And):
                    return ordered_atom_keys(node.left) + ordered_atom_keys(node.right)
                if isinstance(node, Or):
                    return [key for arm in node.arms for key in ordered_atom_keys(arm)]
                raise TypeError(f"unsupported plan node in candidate trace: {type(node).__name__}")

            evidence["atom_order"] = ordered_atom_keys(plan.root)
        trace.emit("plan_decision", source_component="relational_planner", **evidence)
    append_execution_events(result, trace)
    trace.record_accounting(
        llm_requests=0,
        sparql_attempts=0,
        retries=0,
        input_tokens=0,
        output_tokens=0,
        latency_ms=0.0,
        cost_usd=0.0,
        cost_source="no_external_requests",
    )
    trace.finish(terminal_status=result.state.value)
    errors = trace.validate()
    if errors:
        raise RuntimeError(f"synthetic trace {scenario_id!r} failed validation: {errors}")
    return trace


def _run_scenario(
    scenario_id: str,
    description: str,
    plan: RelationalPlan,
    triples: tuple[Triple, ...],
    *,
    row_limit: int | None = None,
    planning_evidence: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], ExecutionResult]:
    original_plan = plan
    plan_json = plan.canonical_json
    plan = RelationalPlan.from_json(plan_json)
    if plan != original_plan or plan.canonical_json != plan_json:
        raise RuntimeError(f"plan JSON round trip changed scenario {scenario_id!r}")

    adapter = InMemoryGraphAdapter(triples, row_limit=row_limit)
    result = RelationalExecutor(adapter, execution_id=f"demo-{scenario_id}").execute(plan)
    trace = _trace_for(
        scenario_id=scenario_id,
        plan=plan,
        result=result,
        fixture_call_count=len(adapter.calls),
        planning_evidence=planning_evidence,
    )
    observed_ids = list(dict.fromkeys(
        item.value.value for item in result.observed_answers if item.value.kind == ValueKind.URI
    ))
    record = {
        "id": scenario_id,
        "description": description,
        "plan_json": json.loads(plan_json),
        "plan_sha256": plan.sha256,
        "plan_round_trip_verified": True,
        "state": result.state.value,
        "binding_row_count": len(result.rows),
        "observed_ids": observed_ids,
        "emitted_ids": list(result.emitted_ids),
        "fixture_adapter_calls": len(adapter.calls),
        "trace_validation_errors": trace.validate(),
        "trace": list(trace.events),
    }
    return record, result


def _typed_identity_comparison(result: ExecutionResult) -> dict[str, Any]:
    integer = _literal("7", "http://www.w3.org/2001/XMLSchema#integer")
    string = _literal("7", "http://www.w3.org/2001/XMLSchema#string")
    left = {"candidate": _uri("m.synthetic_person"), "count": integer}
    right = {"candidate": _uri("m.synthetic_person"), "count": string}
    shared_variables = ("candidate", "count")
    lexical_pairs = [
        (left_row, right_row)
        for left_row in (left,)
        for right_row in (right,)
        if all(left_row[name].value == right_row[name].value for name in shared_variables)
    ]
    lexical_candidate_ids = list(dict.fromkeys(
        left_row["candidate"].value for left_row, _ in lexical_pairs
    ))
    merge = next(event for event in result.events if event["event_type"] == "branch_merge")
    return {
        "id": "typed_literal_identity",
        "evidence_scope": "one controlled synthetic fixture; not a benchmark result",
        "fixture": {
            "candidate_id": "m.synthetic_person",
            "left_value": integer.to_dict(),
            "right_value": string.to_dict(),
        },
        "typed_executor": {
            "matching_binding_rows": len(result.rows),
            "emitted_ids": list(result.emitted_ids),
            "join_keys": merge["join_keys"],
            "eliminated_pairs": len(merge["eliminations"]),
        },
        "lexical_only_comparison": {
            "identity_rule": "compare lexical value strings and ignore RDF datatype, language, and kind",
            "matching_row_pairs": len(lexical_pairs),
            "candidate_ids": lexical_candidate_ids,
        },
        "interpretation": (
            "Both literals display as 7, but their datatypes differ. Typed equality rejects the join; "
            "this fixture illustrates a correctness distinction and does not measure answer accuracy."
        ),
    }


def build_demo() -> dict[str, Any]:
    """Execute all examples against fixed in-memory triples and return JSON data."""
    person = _person_plan()
    complete, _ = _run_scenario(
        "complete_and",
        "Two complete relation results join on the shared person variable and retain both bindings.",
        person,
        (
            Triple(_uri("m.synthetic_p1"), "rel.profession", _uri("m.synthetic_actor")),
            Triple(_uri("m.synthetic_p2"), "rel.profession", _uri("m.synthetic_actor")),
            Triple(_uri("m.synthetic_p1"), "rel.nationality", _uri("m.synthetic_us")),
            Triple(_uri("m.synthetic_p3"), "rel.nationality", _uri("m.synthetic_us")),
        ),
    )
    truncated, _ = _run_scenario(
        "truncated_and",
        "One branch is capped, so observed rows remain traceable but terminal answers are suppressed.",
        person,
        (
            Triple(_uri("m.synthetic_p1"), "rel.profession", _uri("m.synthetic_actor")),
            Triple(_uri("m.synthetic_p1"), "rel.nationality", _uri("m.synthetic_us")),
            Triple(_uri("m.synthetic_p3"), "rel.nationality", _uri("m.synthetic_us")),
        ),
        row_limit=1,
    )
    typed_plan = _typed_identity_plan()
    typed, typed_result = _run_scenario(
        "typed_literal_identity",
        "The lexical form 7 appears with two datatypes; typed identity prevents a false shared-variable join.",
        typed_plan,
        (
            Triple(
                _uri("m.synthetic_person"),
                "rel.measured_count",
                _literal("7", "http://www.w3.org/2001/XMLSchema#integer"),
            ),
            Triple(
                _uri("m.synthetic_person"),
                "rel.declared_count",
                _literal("7", "http://www.w3.org/2001/XMLSchema#string"),
            ),
        ),
    )
    or_union, _ = _run_scenario(
        "or_union",
        "Two complete OR arms return the same binding; the union keeps one row with both source lineages.",
        _or_plan(),
        (
            Triple(_uri("m.synthetic_answer"), "rel.primary", _uri("m.synthetic_source")),
            Triple(_uri("m.synthetic_answer"), "rel.alias", _uri("m.synthetic_source")),
        ),
    )
    join_plan, join_triples, join_atoms = _join_order_fixture()
    row_estimates, distinct_counts = _atom_statistics(join_triples, join_atoms)
    join_decision = optimize_conjunction(
        join_plan,
        row_estimates,
        distinct_counts_by_relation_variable=distinct_counts,
    )
    fixed_join, fixed_result = _run_scenario(
        "join_order_fixed",
        "The original left-deep order joins two broad synthetic relations before a selective one.",
        join_plan,
        join_triples,
        planning_evidence={
            "planner": "authored_fixture_order",
            "source_plan_sha256": join_plan.sha256,
            "selected_plan_sha256": join_plan.sha256,
            "relation_order": ["rel.alpha", "rel.beta", "rel.gamma"],
        },
    )
    estimated_join, estimated_result = _run_scenario(
        "join_order_estimated",
        "The planner places the smallest estimated relation first, using synthetic row-count hints.",
        join_decision.plan,
        join_triples,
        planning_evidence={
            "planner": "connectivity_cardinality_v1",
            "source_plan_sha256": join_plan.sha256,
            "selected_plan_sha256": join_decision.plan.sha256,
            "candidate_selection_by_step": [
                step.to_dict() for step in join_decision.candidate_selection_by_step
            ],
            "relation_order": list(join_decision.planned_relation_ids),
            "row_count_hints": dict(join_decision.estimate_by_relation),
            "distinct_count_hints": {
                relation: dict(counts)
                for relation, counts in join_decision.distinct_counts_by_relation_variable
            },
            "estimated_intermediate_rows_by_step": [
                {"relation_id": relation, "estimated_rows": rows}
                for relation, rows in join_decision.estimated_intermediate_rows_by_step
            ],
            "hint_source": "InMemoryGraphAdapter.statistics_for",
            "shared_variables_by_step": [
                {"relation_id": relation_id, "shared_variables": list(shared)}
                for relation_id, shared in join_decision.shared_variables_by_step
            ],
        },
    )
    perturbed_estimates = {"rel.alpha": 8, "rel.beta": 8, "rel.gamma": 99}
    perturbed_decision = optimize_conjunction(
        join_plan,
        perturbed_estimates,
        distinct_counts_by_relation_variable=distinct_counts,
    )
    perturbed_join, perturbed_result = _run_scenario(
        "join_order_perturbed",
        "A deliberately inflated gamma row-count hint demonstrates sensitivity to estimate quality.",
        perturbed_decision.plan,
        join_triples,
        planning_evidence={
            "planner": "connectivity_cardinality_v1",
            "source_plan_sha256": join_plan.sha256,
            "selected_plan_sha256": perturbed_decision.plan.sha256,
            "candidate_selection_by_step": [
                step.to_dict() for step in perturbed_decision.candidate_selection_by_step
            ],
            "relation_order": list(perturbed_decision.planned_relation_ids),
            "row_count_hints": dict(perturbed_decision.estimate_by_relation),
            "distinct_count_hints": {
                relation: dict(counts)
                for relation, counts in perturbed_decision.distinct_counts_by_relation_variable
            },
            "estimated_intermediate_rows_by_step": [
                {"relation_id": relation, "estimated_rows": rows}
                for relation, rows in perturbed_decision.estimated_intermediate_rows_by_step
            ],
            "hint_source": "deliberately_perturbed_synthetic_hints",
            "shared_variables_by_step": [
                {"relation_id": relation_id, "shared_variables": list(shared)}
                for relation_id, shared in perturbed_decision.shared_variables_by_step
            ],
        },
    )
    triangle_plan, triangle_triples, triangle_atoms = _triangle_fixture()
    triangle_rows, triangle_distinct = _atom_statistics(triangle_triples, triangle_atoms)
    cardinality_only_decision = optimize_conjunction(triangle_plan, triangle_rows)
    distinct_count_decision = optimize_conjunction(
        triangle_plan,
        triangle_rows,
        distinct_counts_by_relation_variable=triangle_distinct,
    )
    cardinality_only_join, cardinality_only_result = _run_scenario(
        "fanout_cardinality_only",
        "Equal relation row counts leave the original triangle join order unchanged.",
        cardinality_only_decision.plan,
        triangle_triples,
        planning_evidence={
            "planner": "connectivity_cardinality_v1",
            "source_plan_sha256": triangle_plan.sha256,
            "selected_plan_sha256": cardinality_only_decision.plan.sha256,
            "candidate_selection_by_step": [
                step.to_dict() for step in cardinality_only_decision.candidate_selection_by_step
            ],
            "relation_order": list(cardinality_only_decision.planned_relation_ids),
            "row_count_hints": dict(cardinality_only_decision.estimate_by_relation),
            "hint_source": "InMemoryGraphAdapter.statistics_for",
        },
    )
    distinct_count_join, distinct_count_result = _run_scenario(
        "fanout_distinct_counts",
        "Per-variable distinct counts estimate a smaller alpha–gamma overlap before joining beta.",
        distinct_count_decision.plan,
        triangle_triples,
        planning_evidence={
            "planner": "connectivity_distinct_count_v1",
            "source_plan_sha256": triangle_plan.sha256,
            "selected_plan_sha256": distinct_count_decision.plan.sha256,
            "candidate_selection_by_step": [
                step.to_dict() for step in distinct_count_decision.candidate_selection_by_step
            ],
            "relation_order": list(distinct_count_decision.planned_relation_ids),
            "row_count_hints": dict(distinct_count_decision.estimate_by_relation),
            "distinct_count_hints": {
                relation: dict(counts)
                for relation, counts in distinct_count_decision.distinct_counts_by_relation_variable
            },
            "estimated_intermediate_rows_by_step": [
                {"relation_id": relation, "estimated_rows": rows}
                for relation, rows in distinct_count_decision.estimated_intermediate_rows_by_step
            ],
            "estimation_assumption": "uniform independent values for shared variables",
            "hint_source": "InMemoryGraphAdapter.statistics_for",
        },
    )
    propagation_plan, propagation_triples, propagation_atoms = _distinct_count_propagation_fixture()
    propagation_adapter = InMemoryGraphAdapter(propagation_triples)
    propagation_rows: dict[str, int] = {}
    propagation_distinct: dict[str, dict[str, int]] = {}
    for atom in propagation_atoms:
        key = relation_atom_key(atom)
        stats = propagation_adapter.statistics_for(atom)
        propagation_rows[key] = stats.row_count
        propagation_distinct[key] = dict(stats.distinct_values_by_variable)
    propagation_decision = optimize_conjunction(
        propagation_plan,
        estimated_rows_by_atom=propagation_rows,
        distinct_counts_by_atom=propagation_distinct,
    )
    propagation_fixed_join, propagation_fixed_result = _run_scenario(
        "distinct_count_cap_fixed",
        "The original four-atom grouping executes against the synthetic propagation fixture.",
        propagation_plan,
        propagation_triples,
    )
    propagation_planned_join, propagation_planned_result = _run_scenario(
        "distinct_count_cap_planned",
        "Per-step distinct estimates are capped at the estimated joined-row count.",
        propagation_decision.plan,
        propagation_triples,
        planning_evidence={
            "planner": "connectivity_distinct_count_v1",
            "source_plan_sha256": propagation_plan.sha256,
            "selected_plan_sha256": propagation_decision.plan.sha256,
            "candidate_selection_by_step": [
                step.to_dict() for step in propagation_decision.candidate_selection_by_step
            ],
            "relation_order": list(propagation_decision.planned_relation_ids),
            "row_count_hints_by_atom": dict(propagation_decision.estimate_by_atom),
            "distinct_count_hints_by_atom": {
                key: dict(counts)
                for key, counts in propagation_decision.distinct_counts_by_atom
            },
            "estimated_intermediate_rows_by_atom": [
                {"atom_key": key, "estimated_rows": rows}
                for key, rows in propagation_decision.estimated_intermediate_rows_by_atom
            ],
            "estimated_distinct_counts_by_atom_step": [
                {"atom_key": key, "distinct_counts": dict(counts)}
                for key, counts in propagation_decision.estimated_distinct_counts_by_atom_step
            ],
            "distinct_count_propagation_rule": "cap known variable counts at estimated intermediate rows",
            "hint_source": "InMemoryGraphAdapter.statistics_for",
        },
    )
    propagation_consistency = _distinct_count_consistency_report(
        propagation_decision,
        propagation_fixed_result,
        propagation_planned_result,
    )
    skew_scenarios: list[dict[str, Any]] = []
    skew_case_reports: list[dict[str, Any]] = []
    skew_inputs = (
        ("balanced", ("y0", "y0", "y1", "y1"), ("y0", "y0", "y1", "y1")),
        ("aligned_skew", ("y0", "y0", "y0", "y1"), ("y0", "y0", "y0", "y1")),
        ("opposed_skew", ("y0", "y0", "y0", "y1"), ("y0", "y1", "y1", "y1")),
    )
    for label, left_keys, right_keys in skew_inputs:
        skew_plan, skew_triples, skew_atoms = _skew_frequency_fixture(left_keys, right_keys)
        skew_adapter = InMemoryGraphAdapter(skew_triples)
        skew_row_hints: dict[str, int] = {}
        skew_distinct_hints: dict[str, dict[str, int]] = {}
        skew_frequency_hints = {}
        scan_rows_by_relation: dict[str, int] = {}
        scan_distinct_by_relation: dict[str, dict[str, int]] = {}
        for atom in skew_atoms:
            key = relation_atom_key(atom)
            stats = skew_adapter.statistics_for(atom)
            skew_row_hints[key] = stats.row_count
            skew_distinct_hints[key] = dict(stats.distinct_values_by_variable)
            skew_frequency_hints[key] = dict(stats.value_frequencies_by_variable)
            scan_rows_by_relation[atom.relation_id] = stats.row_count
            scan_distinct_by_relation[atom.relation_id] = dict(stats.distinct_values_by_variable)
        ndv_only_decision = optimize_conjunction(
            skew_plan,
            estimated_rows_by_atom=skew_row_hints,
            distinct_counts_by_atom=skew_distinct_hints,
        )
        skew_decision = optimize_conjunction(
            skew_plan,
            estimated_rows_by_atom=skew_row_hints,
            distinct_counts_by_atom=skew_distinct_hints,
            value_frequencies_by_atom=skew_frequency_hints,
        )
        skew_scenario, skew_result = _run_scenario(
            f"skew_{label}",
            f"A {label.replace('_', ' ')} frequency pattern with the same scan sizes and distinct counts.",
            skew_decision.plan,
            skew_triples,
            planning_evidence={
                "planner": "connectivity_typed_frequency_v1",
                "source_plan_sha256": skew_plan.sha256,
                "selected_plan_sha256": skew_decision.plan.sha256,
                "candidate_selection_by_step": [
                    step.to_dict() for step in skew_decision.candidate_selection_by_step
                ],
                "relation_order": list(skew_decision.planned_relation_ids),
                "row_count_hints_by_atom": dict(skew_decision.estimate_by_atom),
                "distinct_count_hints_by_atom": {
                    key: dict(counts)
                    for key, counts in skew_decision.distinct_counts_by_atom
                },
                "frequency_estimates_by_atom_step": [
                    evidence.to_dict()
                    for evidence in skew_decision.frequency_estimates_by_atom_step
                ],
                "estimated_intermediate_rows_by_atom": [
                    {"atom_key": key, "estimated_rows": rows}
                    for key, rows in skew_decision.estimated_intermediate_rows_by_atom
                ],
                "hint_source": "InMemoryGraphAdapter.statistics_for",
            },
        )
        merge = next(event for event in skew_result.events if event["event_type"] == "branch_merge")
        skew_scenarios.append(skew_scenario)
        skew_case_reports.append({
            "id": label,
            "scan_row_counts": scan_rows_by_relation,
            "scan_distinct_counts": scan_distinct_by_relation,
            "ndv_only_estimated_join_rows": ndv_only_decision.estimated_intermediate_rows_by_atom[-1][1],
            "frequency_estimated_join_rows": skew_decision.estimated_intermediate_rows_by_atom[-1][1],
            "estimated_join_rows": skew_decision.estimated_intermediate_rows_by_atom[-1][1],
            "observed_join_rows": merge["output_row_count"],
            "execution_state": skew_result.state.value,
            "adapter_query_count": skew_scenario["fixture_adapter_calls"],
            "trace_validation_errors": skew_scenario["trace_validation_errors"],
        })
    skew_estimate_comparison = _skew_estimate_report(skew_case_reports)
    disjoint_plan, disjoint_triples, disjoint_atoms = _disjoint_domain_fixture()
    disjoint_adapter = InMemoryGraphAdapter(disjoint_triples)
    disjoint_row_hints: dict[str, int] = {}
    disjoint_distinct_hints: dict[str, dict[str, int]] = {}
    disjoint_frequency_hints = {}
    for atom in disjoint_atoms:
        key = relation_atom_key(atom)
        stats = disjoint_adapter.statistics_for(atom)
        disjoint_row_hints[key] = stats.row_count
        disjoint_distinct_hints[key] = dict(stats.distinct_values_by_variable)
        disjoint_frequency_hints[key] = dict(stats.value_frequencies_by_variable)
    disjoint_ndv_decision = optimize_conjunction(
        disjoint_plan,
        estimated_rows_by_atom=disjoint_row_hints,
        distinct_counts_by_atom=disjoint_distinct_hints,
    )
    disjoint_frequency_decision = optimize_conjunction(
        disjoint_plan,
        estimated_rows_by_atom=disjoint_row_hints,
        distinct_counts_by_atom=disjoint_distinct_hints,
        value_frequencies_by_atom=disjoint_frequency_hints,
    )
    disjoint_join, disjoint_result = _run_scenario(
        "domain_overlap_mismatch",
        "NDV alone predicts two rows, while complete typed frequencies expose that the person domains do not overlap.",
        disjoint_frequency_decision.plan,
        disjoint_triples,
        planning_evidence={
            "planner": "connectivity_typed_frequency_v1",
            "source_plan_sha256": disjoint_plan.sha256,
            "selected_plan_sha256": disjoint_frequency_decision.plan.sha256,
            "candidate_selection_by_step": [
                step.to_dict() for step in disjoint_frequency_decision.candidate_selection_by_step
            ],
            "relation_order": list(disjoint_frequency_decision.planned_relation_ids),
            "row_count_hints_by_atom": dict(disjoint_frequency_decision.estimate_by_atom),
            "distinct_count_hints_by_atom": {
                key: dict(counts)
                for key, counts in disjoint_frequency_decision.distinct_counts_by_atom
            },
            "ndv_only_estimated_join_rows": disjoint_ndv_decision.estimated_intermediate_rows_by_atom[-1][1],
            "frequency_estimates_by_atom_step": [
                evidence.to_dict()
                for evidence in disjoint_frequency_decision.frequency_estimates_by_atom_step
            ],
            "estimated_intermediate_rows_by_atom": [
                {"atom_key": key, "estimated_rows": rows}
                for key, rows in disjoint_frequency_decision.estimated_intermediate_rows_by_atom
            ],
            "hint_source": "InMemoryGraphAdapter.statistics_for",
            "summary_limit_values_per_variable": 64,
        },
    )
    frequency_fallback_scenarios: list[dict[str, Any]] = []
    frequency_fallback_cases: list[dict[str, Any]] = []
    fallback_fixtures = (
        (
            "over_cap_skew",
            "Both shared-key domains have 65 values, so their complete summaries exceed the 64-value cap and the planner uses NDV.",
            *_over_cap_frequency_fixture(),
            "complete summaries omitted above 64 distinct values",
        ),
        (
            "multi_variable_correlation",
            "Complete per-variable marginals are available, but the join shares two correlated variables and falls back without joint frequencies.",
            *_multi_variable_frequency_fixture(),
            "marginal summaries available; joint distribution unavailable",
        ),
    )
    for label, description, fallback_plan, fallback_triples, fallback_atoms, summary_boundary in fallback_fixtures:
        fallback_adapter = InMemoryGraphAdapter(fallback_triples)
        fallback_rows: dict[str, int] = {}
        fallback_distinct: dict[str, dict[str, int]] = {}
        fallback_frequencies = {}
        for atom in fallback_atoms:
            key = relation_atom_key(atom)
            stats = fallback_adapter.statistics_for(atom)
            fallback_rows[key] = stats.row_count
            fallback_distinct[key] = dict(stats.distinct_values_by_variable)
            fallback_frequencies[key] = dict(stats.value_frequencies_by_variable)
        fallback_ndv_decision = optimize_conjunction(
            fallback_plan,
            estimated_rows_by_atom=fallback_rows,
            distinct_counts_by_atom=fallback_distinct,
        )
        fallback_decision = optimize_conjunction(
            fallback_plan,
            estimated_rows_by_atom=fallback_rows,
            distinct_counts_by_atom=fallback_distinct,
            value_frequencies_by_atom=fallback_frequencies,
        )
        fallback_scenario, fallback_result = _run_scenario(
            f"frequency_fallback_{label}",
            description,
            fallback_decision.plan,
            fallback_triples,
            planning_evidence={
                "planner": "connectivity_typed_frequency_v1",
                "source_plan_sha256": fallback_plan.sha256,
                "selected_plan_sha256": fallback_decision.plan.sha256,
                "candidate_selection_by_step": [
                    step.to_dict() for step in fallback_decision.candidate_selection_by_step
                ],
                "relation_order": list(fallback_decision.planned_relation_ids),
                "row_count_hints_by_atom": dict(fallback_decision.estimate_by_atom),
                "distinct_count_hints_by_atom": {
                    key: dict(counts)
                    for key, counts in fallback_decision.distinct_counts_by_atom
                },
                "ndv_only_estimated_join_rows": fallback_ndv_decision.estimated_intermediate_rows_by_atom[-1][1],
                "frequency_estimates_by_atom_step": [
                    evidence.to_dict()
                    for evidence in fallback_decision.frequency_estimates_by_atom_step
                ],
                "hint_source": "InMemoryGraphAdapter.statistics_for",
                "summary_boundary": summary_boundary,
                "summary_limit_values_per_variable": 64,
            },
        )
        fallback_merge = next(
            event for event in fallback_result.events if event["event_type"] == "branch_merge"
        )
        fallback_evidence = fallback_decision.frequency_estimates_by_atom_step[-1]
        frequency_fallback_scenarios.append(fallback_scenario)
        frequency_fallback_cases.append({
            "id": label,
            "summary_boundary": summary_boundary,
            "scan_row_counts": dict(fallback_rows),
            "scan_distinct_counts_by_atom": {
                key: dict(counts) for key, counts in fallback_distinct.items()
            },
            "estimate_mode": fallback_evidence.mode,
            "ndv_only_estimated_join_rows": fallback_ndv_decision.estimated_intermediate_rows_by_atom[-1][1],
            "frequency_estimated_join_rows": fallback_evidence.estimated_rows,
            "observed_join_rows": fallback_merge["output_row_count"],
            "execution_state": fallback_result.state.value,
            "trace_validation_errors": fallback_scenario["trace_validation_errors"],
        })
    frequency_fallback_comparison = {
        "evidence_scope": "two synthetic fallback-boundary fixtures",
        "cases": frequency_fallback_cases,
        "claim_boundary": "demonstrates explicit fallback modes and their limits; not a production accuracy estimate",
    }
    cartesian_frequency_scenarios: list[dict[str, Any]] = []
    cartesian_frequency_cases: list[dict[str, Any]] = []
    cartesian_fixtures = (
        (
            "positive_component",
            "A complete key histogram survives a cartesian product and supports a later exact single-key estimate.",
            _cartesian_frequency_fixture(),
        ),
        (
            "empty_component",
            "An empty intermediate is cartesian-combined with a nonempty component; later steps stay in zero-input mode.",
            _empty_cartesian_frequency_fixture(),
        ),
    )
    for label, description, (cartesian_plan, cartesian_triples, cartesian_atoms) in cartesian_fixtures:
        cartesian_adapter = InMemoryGraphAdapter(cartesian_triples)
        cartesian_rows: dict[str, int] = {}
        cartesian_distinct: dict[str, dict[str, int]] = {}
        cartesian_frequencies = {}
        for atom in cartesian_atoms:
            key = relation_atom_key(atom)
            stats = cartesian_adapter.statistics_for(atom)
            cartesian_rows[key] = stats.row_count
            cartesian_distinct[key] = dict(stats.distinct_values_by_variable)
            cartesian_frequencies[key] = dict(stats.value_frequencies_by_variable)
        cartesian_decision = optimize_conjunction(
            cartesian_plan,
            estimated_rows_by_atom=cartesian_rows,
            distinct_counts_by_atom=cartesian_distinct,
            value_frequencies_by_atom=cartesian_frequencies,
        )
        cartesian_scenario, cartesian_result = _run_scenario(
            f"frequency_cartesian_{label}",
            description,
            cartesian_decision.plan,
            cartesian_triples,
            planning_evidence={
                "planner": "connectivity_typed_frequency_v1",
                "source_plan_sha256": cartesian_plan.sha256,
                "selected_plan_sha256": cartesian_decision.plan.sha256,
                "candidate_selection_by_step": [
                    step.to_dict() for step in cartesian_decision.candidate_selection_by_step
                ],
                "relation_order": list(cartesian_decision.planned_relation_ids),
                "row_count_hints_by_atom": dict(cartesian_decision.estimate_by_atom),
                "distinct_count_hints_by_atom": {
                    key: dict(counts)
                    for key, counts in cartesian_decision.distinct_counts_by_atom
                },
                "frequency_estimates_by_atom_step": [
                    evidence.to_dict()
                    for evidence in cartesian_decision.frequency_estimates_by_atom_step
                ],
                "hint_source": "InMemoryGraphAdapter.statistics_for",
            },
        )
        original_result = RelationalExecutor(
            InMemoryGraphAdapter(cartesian_triples),
            execution_id=f"frequency-cartesian-{label}-original",
        ).execute(cartesian_plan)
        cartesian_frequency_scenarios.append(cartesian_scenario)
        cartesian_frequency_cases.append({
            "id": label,
            "relation_order": list(cartesian_decision.planned_relation_ids),
            "estimate_modes": [
                item.mode for item in cartesian_decision.frequency_estimates_by_atom_step
            ],
            "estimated_rows_by_step": [
                item.estimated_rows for item in cartesian_decision.frequency_estimates_by_atom_step
            ],
            "observed_final_rows": len(cartesian_result.rows),
            "execution_state": cartesian_result.state.value,
            "typed_binding_rows_match_original": (
                _typed_rows(original_result) == _typed_rows(cartesian_result)
            ),
            "trace_validation_errors": cartesian_scenario["trace_validation_errors"],
        })
    cartesian_frequency_comparison = {
        "evidence_scope": "two disconnected four-atom synthetic plans",
        "cases": cartesian_frequency_cases,
        "claim_boundary": "frequency propagation is exact for these synthetic marginals and row estimates; no runtime or backend gain is claimed",
    }
    hash_join_size = 128
    join_key = Variable("join_key", ValueKind.URI)
    left_value = Variable("left_value", ValueKind.URI)
    right_value = Variable("right_value", ValueKind.URI)
    hash_join_plan = RelationalPlan(
        And(
            RelationAtom(join_key, "rel.hash_left", left_value),
            RelationAtom(join_key, "rel.hash_right", right_value),
        ),
        left_value,
    )
    hash_join_triples = tuple(
        [
            Triple(_uri(f"m.hash-left-key-{index}"), "rel.hash_left", _uri(f"m.hash-left-value-{index}"))
            for index in range(hash_join_size)
        ]
        + [
            Triple(_uri(f"m.hash-right-key-{index}"), "rel.hash_right", _uri(f"m.hash-right-value-{index}"))
            for index in range(hash_join_size)
        ]
    )
    hash_join_scenario, hash_join_result = _run_scenario(
        "join_hash_disjoint",
        "A disjoint-key fixture compares the indexed executor with an exact nested-loop reference.",
        hash_join_plan,
        hash_join_triples,
    )
    hash_join_merge = next(
        event for event in hash_join_result.events if event["event_type"] == "branch_merge"
    )
    hash_evidence = hash_join_merge["elimination_evidence"]
    left_input_rows, right_input_rows = hash_join_merge["input_rows"].values()

    def typed_identity(row: dict[str, Any], variable: str) -> tuple[Any, ...]:
        value = row["bindings"][variable]
        return (value["kind"], value["value"], value["datatype"], value["language"])

    reference_pairs = [
        (left_row["row_id"], right_row["row_id"])
        for left_row in left_input_rows
        for right_row in right_input_rows
        if typed_identity(left_row, "join_key") == typed_identity(right_row, "join_key")
    ]
    indexed_pairs = [
        (pair["left_row_id"], pair["right_row_id"])
        for pair in hash_evidence["matched_pairs"]
    ]
    join_algorithm_comparison = {
        "evidence_scope": "one deterministic synthetic graph with 128 rows per side and disjoint typed join keys",
        "left_input_rows": len(left_input_rows),
        "right_input_rows": len(right_input_rows),
        "reference_nested_loop_candidate_checks": len(left_input_rows) * len(right_input_rows),
        "reference_nested_loop_matches": len(reference_pairs),
        "hash_left_key_probes": hash_evidence["key_probe_count"],
        "hash_bucket_pairs": hash_evidence["bucket_pair_count"],
        "hash_matches": len(indexed_pairs),
        "same_pair_sequence": reference_pairs == indexed_pairs,
        "candidate_pairs_eliminated": hash_evidence["eliminated_pair_count"],
        "partition_count": len(hash_evidence["partitions"]),
        "pairwise_rejection_records": len(hash_join_merge["eliminations"]),
        "evidence_schema": hash_evidence["schema"],
        "trace_validation_errors": hash_join_scenario["trace_validation_errors"],
        "wall_clock_benchmark": False,
    }
    repeated_plan, repeated_triples, broad_atom, selective_atom = _repeated_predicate_fixture()
    repeated_stats_adapter = InMemoryGraphAdapter(repeated_triples)
    broad_stats = repeated_stats_adapter.statistics_for(broad_atom)
    selective_stats = repeated_stats_adapter.statistics_for(selective_atom)
    broad_key = relation_atom_key(broad_atom)
    selective_key = relation_atom_key(selective_atom)
    relation_only_decision = optimize_conjunction(
        repeated_plan,
        {"rel.edge": broad_stats.row_count},
    )
    atom_specific_decision = optimize_conjunction(
        repeated_plan,
        {"rel.edge": broad_stats.row_count},
        estimated_rows_by_atom={
            broad_key: broad_stats.row_count,
            selective_key: selective_stats.row_count,
        },
        distinct_counts_by_atom={
            broad_key: dict(broad_stats.distinct_values_by_variable),
            selective_key: dict(selective_stats.distinct_values_by_variable),
        },
        value_frequencies_by_atom={
            broad_key: dict(broad_stats.value_frequencies_by_variable),
            selective_key: dict(selective_stats.value_frequencies_by_variable),
        },
    )
    relation_only_scenario, relation_only_result = _run_scenario(
        "repeated_predicate_relation_hints",
        "One relation-level estimate cannot distinguish the broad forward scan from the selective reverse constant filter.",
        relation_only_decision.plan,
        repeated_triples,
        planning_evidence={
            "planner": "relation_id_cardinality_v1",
            "source_plan_sha256": repeated_plan.sha256,
            "selected_plan_sha256": relation_only_decision.plan.sha256,
            "candidate_selection_by_step": [
                step.to_dict() for step in relation_only_decision.candidate_selection_by_step
            ],
            "relation_order": list(relation_only_decision.planned_relation_ids),
            "atom_order": list(relation_only_decision.planned_atom_keys),
            "relation_row_hints": {"rel.edge": broad_stats.row_count},
            "hint_source": "InMemoryGraphAdapter.statistics_for",
        },
    )
    atom_specific_scenario, atom_specific_result = _run_scenario(
        "repeated_predicate_atom_hints",
        "Full atom fingerprints assign separate counts to repeated relation IDs and place the one-row reverse filter first.",
        atom_specific_decision.plan,
        repeated_triples,
        planning_evidence={
            "planner": "atom_fingerprint_typed_frequency_v1",
            "source_plan_sha256": repeated_plan.sha256,
            "selected_plan_sha256": atom_specific_decision.plan.sha256,
            "candidate_selection_by_step": [
                step.to_dict() for step in atom_specific_decision.candidate_selection_by_step
            ],
            "relation_order": list(atom_specific_decision.planned_relation_ids),
            "atom_order": list(atom_specific_decision.planned_atom_keys),
            "row_count_hints_by_atom": dict(atom_specific_decision.estimate_by_atom),
            "distinct_counts_by_atom": {
                key: dict(counts)
                for key, counts in atom_specific_decision.distinct_counts_by_atom
            },
            "estimated_intermediate_rows_by_atom": [
                {"atom_key": key, "estimated_rows": rows}
                for key, rows in atom_specific_decision.estimated_intermediate_rows_by_atom
            ],
            "frequency_estimates_by_atom_step": [
                evidence.to_dict()
                for evidence in atom_specific_decision.frequency_estimates_by_atom_step
            ],
            "hint_source": "InMemoryGraphAdapter.statistics_for",
        },
    )

    def query_row_counts(result: ExecutionResult) -> list[int]:
        return [
            event["returned_row_count"]
            for event in result.events
            if event["event_type"] == "query_completed"
        ]

    relation_only_merge = next(
        event for event in relation_only_result.events if event["event_type"] == "branch_merge"
    )
    atom_specific_merge = next(
        event for event in atom_specific_result.events if event["event_type"] == "branch_merge"
    )
    repeated_frequency_evidence = atom_specific_decision.frequency_estimates_by_atom_step[-1]
    repeated_predicate_comparison = {
        "evidence_scope": "one repeated-predicate fixture with a forward variable scan and reverse typed-constant filter",
        "relation_id": "rel.edge",
        "broad_atom_key": broad_key,
        "selective_atom_key": selective_key,
        "atom_labels": {
            broad_key: "broad forward scan",
            selective_key: "selective reverse constant filter",
        },
        "relation_only_atom_order": list(relation_only_decision.planned_atom_keys),
        "atom_specific_atom_order": list(atom_specific_decision.planned_atom_keys),
        "row_count_hints_by_atom": {
            broad_key: broad_stats.row_count,
            selective_key: selective_stats.row_count,
        },
        "frequency_value_counts_by_atom": {
            broad_key: len(broad_stats.value_frequencies_by_variable["person"]),
            selective_key: len(selective_stats.value_frequencies_by_variable["person"]),
        },
        "frequency_estimate_mode": repeated_frequency_evidence.mode,
        "frequency_estimated_join_rows": repeated_frequency_evidence.estimated_rows,
        "frequency_summary_sha256_by_atom": {
            selective_key: repeated_frequency_evidence.left_frequency_sha256,
            broad_key: repeated_frequency_evidence.candidate_frequency_sha256,
        },
        "relation_only_query_row_counts": query_row_counts(relation_only_result),
        "atom_specific_query_row_counts": query_row_counts(atom_specific_result),
        "relation_only_hash_key_probes": relation_only_merge["elimination_evidence"]["key_probe_count"],
        "atom_specific_hash_key_probes": atom_specific_merge["elimination_evidence"]["key_probe_count"],
        "same_typed_result_rows": _typed_rows(relation_only_result) == _typed_rows(atom_specific_result),
        "same_emitted_ids": relation_only_result.emitted_ids == atom_specific_result.emitted_ids,
        "relation_only_adapter_queries": relation_only_scenario["fixture_adapter_calls"],
        "atom_specific_adapter_queries": atom_specific_scenario["fixture_adapter_calls"],
        "claim_boundary": "order and probe-count evidence only; no backend scan, wall-clock, or latency savings claimed",
    }
    return {
        "schema": "relational-demo.v1",
        "title": "Typed relational execution: synthetic offline demonstration",
        "synthetic": True,
        "evidence_boundary": {
            "source": "hand-authored synthetic triples evaluated by InMemoryGraphAdapter",
            "frozen_cohort_used": False,
            "historical_fresh50_used": False,
            "external_model_requests": 0,
            "external_graph_requests": 0,
            "benchmark_result": False,
            "statement": (
                "These examples demonstrate typed joins, provenance, and fail-closed completeness only. "
                "They do not establish CWQ or Fresh50 accuracy, production integration, or live graph behavior."
            ),
        },
        "scenarios": [
            complete,
            truncated,
            typed,
            or_union,
            fixed_join,
            estimated_join,
            perturbed_join,
            cardinality_only_join,
            distinct_count_join,
            propagation_fixed_join,
            propagation_planned_join,
            *skew_scenarios,
            disjoint_join,
            *frequency_fallback_scenarios,
            *cartesian_frequency_scenarios,
            hash_join_scenario,
            relation_only_scenario,
            atom_specific_scenario,
        ],
        "controlled_comparison": _typed_identity_comparison(typed_result),
        "join_order_comparison": _join_order_report(
            join_decision,
            fixed_result,
            estimated_result,
            perturbed_decision,
            perturbed_result,
        ),
        "fanout_comparison": _fanout_report(
            cardinality_only_decision,
            distinct_count_decision,
            cardinality_only_result,
            distinct_count_result,
            disjoint_ndv_decision,
            disjoint_frequency_decision,
            disjoint_result,
        ),
        "distinct_count_consistency": propagation_consistency,
        "skew_estimate_comparison": skew_estimate_comparison,
        "frequency_fallback_comparison": frequency_fallback_comparison,
        "cartesian_frequency_comparison": cartesian_frequency_comparison,
        "join_algorithm_comparison": join_algorithm_comparison,
        "repeated_predicate_comparison": repeated_predicate_comparison,
        "trace_schema_version": TRACE_SCHEMA_VERSION,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=_DEFAULT_OUTPUT,
        help=f"write deterministic JSON here (default: {_DEFAULT_OUTPUT})",
    )
    parser.add_argument("--stdout", action="store_true", help="write JSON to standard output instead of a file")
    args = parser.parse_args()
    encoded = json.dumps(build_demo(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.stdout:
        print(encoded, end="")
        return
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(encoded, encoding="utf-8")
    print(f"Wrote synthetic relational demo to {args.output}")


if __name__ == "__main__":
    main()
