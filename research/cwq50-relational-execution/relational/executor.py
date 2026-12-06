"""Deterministic relational execution over an injected query adapter.

This module does not construct SPARQL or make network calls. A backend adapter
must return explicit typed rows and an explicit completeness state.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Mapping, Protocol, Sequence

from .bindings import BindingRow, BindingValue, CompletenessState, QueryResponse, ValueKind
from .comparisons import ComparisonValueError, compare_values
from .plan import And, Compare, Direction, Or, PlanNode, RelationAtom, RelationalPlan, Variable, relation_atom_key, variables_in


class ExecutionContractError(ValueError):
    pass


class QueryAdapter(Protocol):
    def query(self, atom: RelationAtom, *, query_id: str) -> QueryResponse | None:
        """Return typed bindings for an atom; return None when no response exists."""


class BoundQueryAdapter(QueryAdapter, Protocol):
    def query_bound(
        self,
        atom: RelationAtom,
        *,
        binding_rows: Sequence[Mapping[str, BindingValue]],
        binding_variables: Sequence[str],
        query_id: str,
    ) -> QueryResponse | None:
        """Query an atom with typed values for the supplied shared variables."""


class ConjunctionQueryAdapter(QueryAdapter, Protocol):
    def query_conjunction(
        self,
        atoms: Sequence[RelationAtom],
        *,
        query_id: str,
        binding_rows: Sequence[Mapping[str, BindingValue]] | None = None,
        binding_variables: Sequence[str] = (),
    ) -> QueryResponse | None:
        """Query a bounded conjunctive BGP in one adapter operation."""


@dataclass(frozen=True, slots=True)
class AnswerEvidence:
    value: BindingValue
    row_ids: tuple[str, ...]
    query_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "value": self.value.to_dict(),
            "row_ids": list(self.row_ids),
            "query_ids": list(self.query_ids),
        }


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    plan_sha256: str
    state: CompletenessState
    rows: tuple[BindingRow, ...]
    observed_answers: tuple[AnswerEvidence, ...]
    emitted_answers: tuple[AnswerEvidence, ...]
    events: tuple[dict[str, object], ...]

    @property
    def emitted_ids(self) -> tuple[str, ...]:
        return tuple(
            answer.value.value
            for answer in self.emitted_answers
            if answer.value.kind == ValueKind.URI
        )


@dataclass(frozen=True, slots=True)
class _NodeResult:
    branch_id: str
    state: CompletenessState
    rows: tuple[BindingRow, ...]
    skipped_due_to_incomplete_input: bool = False


def _canonical(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _typed_bindings(row: Mapping[str, BindingValue]) -> dict[str, dict[str, str | None]]:
    return {name: value.to_dict() for name, value in sorted(row.items())}


def _row_signature(row: BindingRow) -> tuple[tuple[str, tuple[str, str, str | None, str | None]], ...]:
    return tuple((name, value.identity_key) for name, value in row.bindings.items())


def _merge_state(states: Sequence[CompletenessState]) -> CompletenessState:
    if all(state == CompletenessState.COMPLETE for state in states):
        return CompletenessState.COMPLETE
    precedence = (
        CompletenessState.TIMEOUT,
        CompletenessState.FAILED,
        CompletenessState.MISSING,
        CompletenessState.TRUNCATED,
        CompletenessState.PARTIAL,
        CompletenessState.UNKNOWN,
    )
    return next((state for state in precedence if state in states), CompletenessState.UNKNOWN)


def _unique_extend(*groups: Sequence[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(value for group in groups for value in group))


def _unique_typed_binding_rows(
    rows: Sequence[BindingRow],
    variable_names: Sequence[str],
) -> tuple[dict[str, BindingValue], ...]:
    unique: dict[
        tuple[tuple[str, tuple[str, str, str | None, str | None]], ...],
        dict[str, BindingValue],
    ] = {}
    for row in rows:
        bindings = {name: row.bindings[name] for name in variable_names}
        key = tuple((name, bindings[name].identity_key) for name in variable_names)
        unique.setdefault(key, bindings)

    def sort_key(
        key: tuple[tuple[str, tuple[str, str, str | None, str | None]], ...],
    ) -> tuple[tuple[str, str, str, str, str], ...]:
        return tuple(
            (name, identity[0], identity[1], identity[2] or "", identity[3] or "")
            for name, identity in key
        )

    return tuple(unique[key] for key in sorted(unique, key=sort_key))


class RelationalExecutor:
    """Execute an explicit plan; incomplete evidence never emits answers."""

    def __init__(
        self,
        adapter: QueryAdapter,
        *,
        execution_id: str = "offline",
        binding_pushdown: bool = True,
        conjunction_pushdown: bool = False,
    ):
        if not execution_id or not execution_id.strip():
            raise ValueError("execution_id must be non-empty")
        if not isinstance(binding_pushdown, bool):
            raise TypeError("binding_pushdown must be a boolean")
        if not isinstance(conjunction_pushdown, bool):
            raise TypeError("conjunction_pushdown must be a boolean")
        self.adapter = adapter
        self.execution_id = execution_id
        self.binding_pushdown = binding_pushdown
        self.conjunction_pushdown = conjunction_pushdown
        self._events: list[dict[str, object]] = []
        self._plan: RelationalPlan | None = None

    def execute(
        self,
        plan: RelationalPlan,
        *,
        initial_rows: Sequence[BindingRow] | None = None,
        initial_variable: str | None = None,
        initial_state: CompletenessState = CompletenessState.COMPLETE,
    ) -> ExecutionResult:
        self._events = []
        self._plan = plan
        if not isinstance(initial_state, CompletenessState):
            try:
                initial_state = CompletenessState(initial_state)
            except (TypeError, ValueError) as exc:
                raise ExecutionContractError("initial_state must be a valid completeness state") from exc
        if initial_rows is None:
            if initial_variable is not None or initial_state != CompletenessState.COMPLETE:
                raise ExecutionContractError("initial_variable and incomplete initial_state require initial_rows")
            root = self._execute_node(plan.root, "root")
        else:
            if isinstance(initial_rows, (str, bytes)) or not isinstance(initial_rows, Sequence):
                raise TypeError("initial_rows must be a sequence of BindingRow objects")
            seed_rows = tuple(initial_rows)
            if any(not isinstance(row, BindingRow) for row in seed_rows):
                raise TypeError("initial_rows must contain BindingRow objects")
            if not isinstance(initial_variable, str) or initial_variable not in plan.variables:
                raise ExecutionContractError("initial_variable must be declared by the relational plan")
            if any(initial_variable not in row.bindings for row in seed_rows):
                raise ExecutionContractError("every initial row must bind the declared initial_variable")
            if seed_rows:
                seed_variables = set(seed_rows[0].bindings)
                if any(set(row.bindings) != seed_variables for row in seed_rows):
                    raise ExecutionContractError("initial rows must have the same variable schema")
                for row in seed_rows:
                    for name, value in row.bindings.items():
                        variable = plan.variables.get(name)
                        if variable is not None and variable.expected_kind is not None and value.kind != variable.expected_kind:
                            raise ExecutionContractError(
                                f"initial row has an incompatible type for variable {name!r}"
                            )
                join_keys = sorted(seed_variables & set(plan.variables))
                if initial_variable not in join_keys:
                    raise ExecutionContractError("initial rows do not join to the plan on initial_variable")
            else:
                join_keys = [initial_variable]

            seed_branch_id = self._stable_id(
                "b",
                "initial_bindings",
                {"variable": initial_variable, "row_ids": [row.row_id for row in seed_rows]},
            )
            seed_result = _NodeResult(
                branch_id=seed_branch_id,
                state=initial_state,
                rows=seed_rows,
            )
            if not seed_rows or initial_state != CompletenessState.COMPLETE:
                root = _NodeResult(
                    branch_id=self._stable_id("b", "initial_bindings.empty", initial_state.value),
                    state=initial_state,
                    rows=(),
                )
            else:
                plan_result = self._execute_node(
                    plan.root,
                    "root",
                    input_rows=seed_rows,
                    input_variable_names=join_keys,
                )
                root = self._execute_and(
                    None,
                    "initial_bindings",
                    self._stable_id("b", "initial_bindings.merge", "AND"),
                    seed_result,
                    plan_result,
                    join_keys_override=join_keys,
                )
        observed = self._collect_answers(root.rows, plan.answer)
        emitted = observed if root.state == CompletenessState.COMPLETE else ()
        observed_ids = [item.value.value for item in observed if item.value.kind == ValueKind.URI]
        emitted_ids = [item.value.value for item in emitted if item.value.kind == ValueKind.URI]
        self._events.append(
            {
                "event_type": "terminal_selection",
                "input_candidate_ids": observed_ids,
                "selected_ids": emitted_ids,
                "emitted_ids": emitted_ids,
                "observed_values": [item.to_dict() for item in observed],
                "emitted_values": [item.to_dict() for item in emitted],
                "completeness": {"state": root.state.value},
            }
        )
        return ExecutionResult(
            plan_sha256=plan.sha256,
            state=root.state,
            rows=root.rows,
            observed_answers=observed,
            emitted_answers=tuple(emitted),
            events=tuple(self._events),
        )

    def _stable_id(self, prefix: str, path: str, value: object) -> str:
        payload = {
            "execution_id": self.execution_id,
            "plan_sha256": self._require_plan().sha256,
            "path": path,
            "value": value,
        }
        return f"{prefix}-{_digest(payload)[:24]}"

    def _require_plan(self) -> RelationalPlan:
        if self._plan is None:
            raise RuntimeError("execute() has not initialized a plan")
        return self._plan

    def _execute_node(
        self,
        node: PlanNode,
        path: str,
        *,
        input_rows: Sequence[BindingRow] | None = None,
        input_variable_names: Sequence[str] = (),
    ) -> _NodeResult:
        branch_id = self._stable_id("b", path, "branch")
        if self.conjunction_pushdown and isinstance(node, (RelationAtom, And)):
            atoms = self._conjunctive_atoms(node)
            query_conjunction = getattr(self.adapter, "query_conjunction", None)
            if len(atoms) > 1 and callable(query_conjunction):
                return self._execute_conjunction(
                    atoms,
                    path,
                    branch_id,
                    query_conjunction,
                    input_rows=input_rows,
                    input_variable_names=input_variable_names,
                )
        if isinstance(node, RelationAtom):
            return self._execute_atom(
                node,
                path,
                branch_id,
                input_rows=input_rows,
                input_variable_names=input_variable_names,
            )
        if isinstance(node, And):
            left = self._execute_node(
                node.left,
                f"{path}.L",
                input_rows=input_rows,
                input_variable_names=input_variable_names,
            )
            shared_variables = tuple(sorted(
                set(variables_in(node.left)) & set(variables_in(node.right))
            ))
            if left.state != CompletenessState.COMPLETE:
                right = _NodeResult(
                    branch_id=self._stable_id("b", f"{path}.R", "skipped_incomplete_left"),
                    state=CompletenessState.MISSING,
                    rows=(),
                    skipped_due_to_incomplete_input=True,
                )
            else:
                right = self._execute_node(
                    node.right,
                    f"{path}.R",
                    input_rows=left.rows,
                    input_variable_names=shared_variables,
                )
            return self._execute_and(node, path, branch_id, left, right)
        if isinstance(node, Compare):
            source = self._execute_node(
                node.input,
                f"{path}.compare_input",
                input_rows=input_rows,
                input_variable_names=input_variable_names,
            )
            return self._execute_compare(node, path, branch_id, source)
        if isinstance(node, Or):
            arms = [
                self._execute_node(
                    arm,
                    f"{path}.O{index}",
                    input_rows=input_rows,
                    input_variable_names=input_variable_names,
                )
                for index, arm in enumerate(node.arms)
            ]
            return self._execute_or(node, path, branch_id, arms)
        raise ExecutionContractError(f"unsupported plan node: {type(node).__name__}")

    def _execute_compare(
        self,
        node: Compare,
        path: str,
        branch_id: str,
        source: _NodeResult,
    ) -> _NodeResult:
        """Filter complete or observed rows without changing source lineage."""
        kept: list[BindingRow] = []
        rejected: list[str] = []
        failure_code: str | None = None
        for row in source.rows:
            value = row.bindings.get(node.variable.name)
            if value is None:
                failure_code = "COMPARISON_VARIABLE_UNBOUND"
                break
            try:
                matches = compare_values(value, node.value, node.operator)
            except (ComparisonValueError, TypeError, ValueError):
                failure_code = "COMPARISON_VALUE_INVALID"
                break
            if matches:
                kept.append(row)
            else:
                rejected.append(row.row_id)

        state = CompletenessState.FAILED if failure_code else source.state
        if failure_code:
            kept = []
            rejected = []
        self._events.append({
            "event_type": "comparison_filter",
            "plan_sha256": self._require_plan().sha256,
            "branch_id": branch_id,
            "input_branch_id": source.branch_id,
            "variable": node.variable.name,
            "operator": node.operator.value,
            "comparison_constant": node.value.to_dict(),
            "input_row_ids": [row.row_id for row in source.rows],
            "matched_row_ids": [row.row_id for row in kept],
            "rejected_row_ids": rejected,
            "input_row_count": len(source.rows),
            "evaluated_row_count": len(source.rows),
            "matched_row_count": len(kept),
            "rejected_row_count": len(rejected),
            "failure_code": failure_code,
            "completeness": {
                "state": state.value,
                "input_state": source.state.value,
            },
        })
        return _NodeResult(branch_id=branch_id, state=state, rows=tuple(kept))

    @staticmethod
    def _conjunctive_atoms(node: PlanNode) -> tuple[RelationAtom, ...]:
        if isinstance(node, RelationAtom):
            return (node,)
        if isinstance(node, And):
            return (
                *RelationalExecutor._conjunctive_atoms(node.left),
                *RelationalExecutor._conjunctive_atoms(node.right),
            )
        return ()

    @staticmethod
    def _logical_atom_source(
        atom: RelationAtom,
        bindings: Mapping[str, BindingValue],
        observed_query_row_id: str,
    ) -> dict[str, object]:
        """Reconstruct the RDF triple identity while retaining its observed row."""
        subject_term, object_term = (
            (atom.left, atom.right)
            if atom.direction == Direction.FORWARD
            else (atom.right, atom.left)
        )
        subject = subject_term if isinstance(subject_term, BindingValue) else bindings[subject_term.name]
        object_value = object_term if isinstance(object_term, BindingValue) else bindings[object_term.name]
        if subject.kind != ValueKind.URI:
            raise ExecutionContractError("conjunction source triple subject must be a URI")
        logical_source_id = "logical-rdf-triple-" + _digest({
            "subject": subject.to_dict(),
            "relation_id": atom.relation_id,
            "object": object_value.to_dict(),
        })
        return {
            "atom_key": relation_atom_key(atom),
            "relation_id": atom.relation_id,
            "direction": atom.direction.value,
            "logical_source_id": logical_source_id,
            "source_id_kind": "logical_reconstructed_rdf_triple",
            "physical_triple_observed": False,
            "observed_query_row_id": observed_query_row_id,
            "physical_subject": subject.to_dict(),
            "physical_object": object_value.to_dict(),
        }

    def _execute_conjunction(
        self,
        atoms: Sequence[RelationAtom],
        path: str,
        branch_id: str,
        query_conjunction: object,
        *,
        input_rows: Sequence[BindingRow] | None,
        input_variable_names: Sequence[str],
    ) -> _NodeResult:
        if not callable(query_conjunction):
            raise ExecutionContractError("conjunction adapter method is not callable")
        query_id = self._stable_id(
            "q",
            path,
            {"conjunction_atom_keys": [relation_atom_key(atom) for atom in atoms]},
        )
        plan_variables = set().union(*(set(variables_in(atom)) for atom in atoms))
        binding_variables = tuple(sorted(
            set(input_variable_names) & plan_variables
        )) if self.binding_pushdown else ()
        bound_rows: tuple[dict[str, BindingValue], ...] | None = None
        if input_rows is not None and binding_variables:
            if any(
                any(name not in row.bindings for name in binding_variables)
                for row in input_rows
            ):
                response = QueryResponse(
                    state=CompletenessState.FAILED,
                    failure_code="BINDING_INPUT_SCHEMA_INVALID",
                )
            else:
                bound_rows = _unique_typed_binding_rows(input_rows, binding_variables)
                response = None
        else:
            response = None

        if response is None:
            try:
                response = query_conjunction(
                    tuple(atoms),
                    query_id=query_id,
                    binding_rows=bound_rows,
                    binding_variables=binding_variables if bound_rows is not None else (),
                )
            except TimeoutError:
                response = QueryResponse(state=CompletenessState.TIMEOUT, failure_code="TIMEOUT")
            except Exception as exc:
                safe_code = re.sub(r"[^A-Z0-9_]", "_", type(exc).__name__.upper())[:64] or "BACKEND_ERROR"
                response = QueryResponse(state=CompletenessState.FAILED, failure_code=safe_code)
        if response is None:
            response = QueryResponse(state=CompletenessState.MISSING)
        if not isinstance(response, QueryResponse):
            raise ExecutionContractError("query_conjunction must return QueryResponse or None")

        variable_names = set(plan_variables)
        # A BGP produces distinct solution mappings. Adapters should already
        # enforce SELECT DISTINCT, but keep the executor contract set-valued too.
        unique_mappings: dict[
            tuple[tuple[str, tuple[str, str, str | None, str | None]], ...],
            dict[str, BindingValue],
        ] = {}
        for row_index, raw in enumerate(response.rows):
            if set(raw) != variable_names:
                raise ExecutionContractError(
                    f"conjunction row {row_index} bindings do not match plan variables"
                )
            for name, value in raw.items():
                expected = self._require_plan().expected_kind(name)
                if expected is not None and value.kind != expected:
                    raise ExecutionContractError(
                        f"conjunction row {row_index} has an incompatible type for variable {name!r}"
                    )
            normalized = {name: raw[name] for name in sorted(raw)}
            signature = tuple((name, value.identity_key) for name, value in normalized.items())
            unique_mappings.setdefault(signature, normalized)

        unique_signatures = sorted(
            unique_mappings,
            key=lambda signature: tuple(
                (name, identity[0], identity[1], identity[2] or "", identity[3] or "")
                for name, identity in signature
            ),
        )
        distinct_mappings = [unique_mappings[signature] for signature in unique_signatures]
        rows: list[BindingRow] = []
        atom_provenance_by_row: list[dict[str, object]] = []
        for raw in distinct_mappings:
            row_id = self._stable_id(
                "r",
                f"{path}.conjunction_row",
                {
                    "query_id": query_id,
                    "bindings": _typed_bindings(raw),
                },
            )
            atom_sources = [
                self._logical_atom_source(atom, raw, row_id)
                for atom in atoms
            ]
            rows.append(BindingRow(
                row_id=row_id,
                bindings=raw,
                source_query_ids=(query_id,),
                # The endpoint returned this joined mapping. Per-atom RDF
                # identities above are reconstructed from its bindings.
                source_row_ids=(row_id,),
                branch_ids=(branch_id,),
            ))
            atom_provenance_by_row.append({
                "returned_query_row_id": row_id,
                "atom_sources": atom_sources,
            })

        observed_count = len(rows)
        reported_count = (
            observed_count
            if response.state == CompletenessState.COMPLETE
            else response.reported_row_count
        )
        if reported_count is None:
            reported_count = len(response.rows)
        row_digest = _digest([_typed_bindings(row.bindings) for row in rows])
        pushdown_variables = list(binding_variables)
        pushdown_evidence = {
            "applied": bound_rows is not None,
            "strategy": "typed_values_conjunction" if bound_rows is not None else "unbound_conjunction",
            "variables": pushdown_variables,
            "input_row_count": len(input_rows) if input_rows is not None else 0,
            "unique_binding_count": len(bound_rows) if bound_rows is not None else 0,
            "atom_count": len(atoms),
        }
        self._events.append({
            "event_type": "query_completed",
            "query_id": query_id,
            "branch_id": branch_id,
            "relation_id": "*",
            "relation_ids": [
                {"relation_id": atom.relation_id, "direction": atom.direction.value}
                for atom in atoms
            ],
            "direction": "conjunction",
            "binding_pushdown": pushdown_evidence,
            "returned_row_count": reported_count,
            "captured_row_count": observed_count,
            "returned_row_ids": [row.row_id for row in rows],
            "returned_rows": [row.to_trace_dict() for row in rows],
            "atom_provenance_by_row": atom_provenance_by_row,
            "completeness": {
                "state": response.state.value,
                "limit": response.row_limit,
                "failure_code": response.failure_code,
                "row_set_sha256": row_digest,
                "digest_scope": "returned_rows" if response.state == CompletenessState.COMPLETE else "captured_rows",
            },
            **(
                {
                    "dispatch_evidence": {
                        **dict(response.dispatch_evidence),
                        "adapter_response_row_count": len(response.rows),
                        "distinct_solution_row_count": len(rows),
                    }
                }
                if response.dispatch_evidence is not None
                else {
                    "dispatch_evidence": {
                        "adapter_response_row_count": len(response.rows),
                        "distinct_solution_row_count": len(rows),
                    }
                }
            ),
        })
        return _NodeResult(branch_id=branch_id, state=response.state, rows=tuple(rows))

    def _execute_atom(
        self,
        atom: RelationAtom,
        path: str,
        branch_id: str,
        *,
        input_rows: Sequence[BindingRow] | None = None,
        input_variable_names: Sequence[str] = (),
    ) -> _NodeResult:
        query_id = self._stable_id("q", path, {
            "relation_id": atom.relation_id,
            "direction": atom.direction.value,
            "left": self._term_identity(atom.left),
            "right": self._term_identity(atom.right),
        })
        variable_names = {
            term.name
            for term in (atom.left, atom.right)
            if isinstance(term, Variable)
        }
        pushdown_variables = tuple(sorted(set(input_variable_names) & variable_names))
        pushdown_evidence: dict[str, object] = {
            "applied": False,
            "strategy": "unbound_atom_query",
            "variables": list(pushdown_variables),
            "input_row_count": len(input_rows) if input_rows is not None else 0,
            "unique_binding_count": 0,
        }
        query_bound = getattr(self.adapter, "query_bound", None)
        use_bound_query = False
        bound_rows: tuple[dict[str, BindingValue], ...] = ()
        if not self.binding_pushdown:
            pushdown_evidence["reason"] = "disabled"
        elif input_rows is None:
            pushdown_evidence["reason"] = "no_complete_binding_input"
        elif not pushdown_variables:
            pushdown_evidence["reason"] = "no_shared_atom_variables"
        elif not callable(query_bound):
            pushdown_evidence["reason"] = "adapter_has_no_bound_query"
        elif any(
            any(name not in row.bindings for name in pushdown_variables)
            for row in input_rows
        ):
            pushdown_evidence["reason"] = "input_rows_missing_shared_binding"
        else:
            bound_rows = _unique_typed_binding_rows(input_rows, pushdown_variables)
            pushdown_evidence["unique_binding_count"] = len(bound_rows)
            max_values_rows = getattr(self.adapter, "max_values_rows", 256)
            max_values_chunks = getattr(self.adapter, "max_values_chunks", 1)
            if (
                not isinstance(max_values_rows, int)
                or isinstance(max_values_rows, bool)
                or max_values_rows < 1
                or not isinstance(max_values_chunks, int)
                or isinstance(max_values_chunks, bool)
                or max_values_chunks < 1
            ):
                pushdown_evidence["reason"] = "invalid_adapter_values_row_limit"
            elif len(bound_rows) > max_values_rows * max_values_chunks:
                pushdown_evidence["reason"] = (
                    "values_batch_limit_exceeded"
                    if max_values_chunks > 1
                    else "values_row_limit_exceeded"
                )
                pushdown_evidence["max_values_rows"] = max_values_rows
                pushdown_evidence["max_values_chunks"] = max_values_chunks
            else:
                planned_chunk_count = (
                    (len(bound_rows) + max_values_rows - 1) // max_values_rows
                    if bound_rows
                    else 0
                )
                use_bound_query = True
                pushdown_evidence.update({
                    "applied": True,
                    "strategy": (
                        "empty_binding_short_circuit"
                        if not bound_rows
                        else "typed_values_chunked"
                        if planned_chunk_count > 1
                        else "typed_values"
                    ),
                    "reason": None,
                    "max_values_rows": max_values_rows,
                    "max_values_chunks": max_values_chunks,
                    "planned_chunk_count": planned_chunk_count,
                })

        try:
            if use_bound_query:
                response = query_bound(
                    atom,
                    binding_rows=bound_rows,
                    binding_variables=pushdown_variables,
                    query_id=query_id,
                )
            else:
                response = self.adapter.query(atom, query_id=query_id)
        except TimeoutError:
            response = QueryResponse(state=CompletenessState.TIMEOUT, failure_code="TIMEOUT")
        except Exception as exc:
            safe_code = re.sub(r"[^A-Z0-9_]", "_", type(exc).__name__.upper())[:64] or "BACKEND_ERROR"
            response = QueryResponse(state=CompletenessState.FAILED, failure_code=safe_code)
        if response is None:
            response = QueryResponse(state=CompletenessState.MISSING)
        if not isinstance(response, QueryResponse):
            raise ExecutionContractError("query adapter must return QueryResponse or None")
        if response.subquery_evidence:
            pushdown_evidence["subqueries"] = [dict(item) for item in response.subquery_evidence]
            pushdown_evidence["attempted_chunk_count"] = len(response.subquery_evidence)
            pushdown_evidence["executed_chunk_count"] = sum(
                item.get("transport_executed") is True
                for item in response.subquery_evidence
            )

        rows: list[BindingRow] = []
        atom_provenance_by_row: list[dict[str, object]] = []
        row_occurrences: dict[
            tuple[tuple[str, tuple[str, str, str | None, str | None]], ...],
            int,
        ] = {}
        for index, raw in enumerate(response.rows):
            if set(raw) != variable_names:
                raise ExecutionContractError(
                    f"query row {index} bindings do not match atom variables"
                )
            for name, value in raw.items():
                expected = self._require_plan().expected_kind(name)
                if expected is not None and value.kind != expected:
                    raise ExecutionContractError(
                        f"query row {index} has an incompatible type for variable {name!r}"
                    )
            typed_identity = tuple(
                (name, raw[name].identity_key)
                for name in sorted(raw)
            )
            duplicate_ordinal = row_occurrences.get(typed_identity, 0)
            row_occurrences[typed_identity] = duplicate_ordinal + 1
            row_id = self._stable_id(
                "r",
                f"{path}.row",
                {
                    "query_id": query_id,
                    "bindings": _typed_bindings(raw),
                    "duplicate_ordinal": duplicate_ordinal,
                },
            )
            rows.append(
                BindingRow(
                    row_id=row_id,
                    bindings=raw,
                    source_query_ids=(query_id,),
                    source_row_ids=(row_id,),
                    branch_ids=(branch_id,),
                )
            )
            atom_provenance_by_row.append({
                "returned_query_row_id": row_id,
                "atom_sources": [self._logical_atom_source(atom, raw, row_id)],
            })

        observed_count = len(response.rows)
        returned_count = response.reported_row_count
        if returned_count is None:
            returned_count = observed_count
        row_digest = _digest([_typed_bindings(row) for row in response.rows])
        self._events.append(
            {
                "event_type": "query_completed",
                "query_id": query_id,
                "branch_id": branch_id,
                "relation_id": atom.relation_id,
                "direction": atom.direction.value,
                "request_outcome": response.state.value,
                "binding_pushdown": pushdown_evidence,
                "returned_row_count": returned_count,
                "captured_row_count": observed_count,
                "returned_row_ids": [row.row_id for row in rows],
                "returned_rows": [row.to_trace_dict() for row in rows],
                "atom_provenance_by_row": atom_provenance_by_row,
                "completeness": {
                    "state": response.state.value,
                    "limit": response.row_limit,
                    "failure_code": response.failure_code,
                    "row_set_sha256": row_digest,
                    "digest_scope": "returned_rows" if response.state == CompletenessState.COMPLETE else "captured_rows",
                },
                **(
                    {"dispatch_evidence": dict(response.dispatch_evidence)}
                    if response.dispatch_evidence is not None
                    else {}
                ),
            }
        )
        return _NodeResult(branch_id=branch_id, state=response.state, rows=tuple(rows))

    @staticmethod
    def _term_identity(term: Variable | BindingValue) -> dict[str, object]:
        if isinstance(term, Variable):
            return {"variable": term.name, "expected_kind": term.expected_kind.value if term.expected_kind else None}
        return {"constant": term.to_dict()}

    def _execute_and(
        self,
        node: And | None,
        path: str,
        branch_id: str,
        left: _NodeResult,
        right: _NodeResult,
        *,
        join_keys_override: Sequence[str] | None = None,
    ) -> _NodeResult:
        if join_keys_override is not None:
            join_keys = sorted(join_keys_override)
        elif node is not None:
            join_keys = sorted(set(variables_in(node.left)) & set(variables_in(node.right)))
        else:
            raise ExecutionContractError("a seed merge needs explicit shared-variable keys")
        outputs: list[BindingRow] = []
        output_pairs: list[dict[str, str]] = []

        def append_join(left_row: BindingRow, right_row: BindingRow) -> None:
                combined = dict(left_row.bindings)
                combined.update(right_row.bindings)
                row_id = self._stable_id(
                    "r",
                    f"{path}.join",
                    {"left_row_id": left_row.row_id, "right_row_id": right_row.row_id},
                )
                outputs.append(
                    BindingRow(
                        row_id=row_id,
                        bindings=combined,
                        source_query_ids=_unique_extend(left_row.source_query_ids, right_row.source_query_ids),
                        source_row_ids=_unique_extend(left_row.source_row_ids, right_row.source_row_ids),
                        branch_ids=_unique_extend(left_row.branch_ids, right_row.branch_ids),
                    )
                )
                output_pairs.append({
                    "left_row_id": left_row.row_id,
                    "right_row_id": right_row.row_id,
                    "output_row_id": row_id,
                })

        candidate_pair_count = len(left.rows) * len(right.rows)
        partitions: dict[
            tuple[tuple[str, str, str | None, str | None], ...],
            dict[str, list[BindingRow]],
        ] = {}
        if join_keys:
            for side, rows in (("left", left.rows), ("right", right.rows)):
                for row in rows:
                    key = tuple(row.bindings[name].identity_key for name in join_keys)
                    partitions.setdefault(key, {"left": [], "right": []})[side].append(row)

            # Probe right-side typed-key buckets in input order. Keeping each
            # bucket ordered preserves the previous left-major/right-minor row
            # order, row IDs, and downstream answer ordering.
            right_by_key = {
                key: sides["right"] for key, sides in partitions.items() if sides["right"]
            }
            for left_row in left.rows:
                key = tuple(left_row.bindings[name].identity_key for name in join_keys)
                for right_row in right_by_key.get(key, ()):
                    append_join(left_row, right_row)

            partition_evidence: list[dict[str, object]] = []
            for key, sides in partitions.items():
                representative = (sides["left"] or sides["right"])[0]
                partition_evidence.append({
                    "shared_values": [
                        {"variable": name, "value": representative.bindings[name].to_dict()}
                        for name in join_keys
                    ],
                    "left_row_ids": [row.row_id for row in sides["left"]],
                    "right_row_ids": [row.row_id for row in sides["right"]],
                })
            unmatched_left_row_ids = [
                row.row_id for row in left.rows
                if not partitions[tuple(row.bindings[name].identity_key for name in join_keys)]["right"]
            ]
            unmatched_right_row_ids = [
                row.row_id for row in right.rows
                if not partitions[tuple(row.bindings[name].identity_key for name in join_keys)]["left"]
            ]
            bucket_pair_count = len(output_pairs)
            key_probe_count: int | None = len(left.rows)
            evidence_mode = "exact_shared_key_partitions"
        else:
            for left_row in left.rows:
                for right_row in right.rows:
                    append_join(left_row, right_row)
            partition_evidence = []
            unmatched_left_row_ids = []
            unmatched_right_row_ids = []
            bucket_pair_count = candidate_pair_count
            key_probe_count = None
            evidence_mode = "cartesian_product"

        elimination_evidence = {
            "schema": "relational-join-evidence.v1",
            "mode": evidence_mode,
            "candidate_pair_count": candidate_pair_count,
            "bucket_pair_count": bucket_pair_count,
            "matched_pair_count": len(output_pairs),
            "eliminated_pair_count": candidate_pair_count - len(output_pairs),
            "key_probe_count": key_probe_count,
            "pairwise_elimination_records": False,
            "reason": "JOIN_KEY_MISMATCH" if join_keys and candidate_pair_count > len(output_pairs) else None,
            "partitions": partition_evidence,
            "unmatched_left_row_ids": unmatched_left_row_ids,
            "unmatched_right_row_ids": unmatched_right_row_ids,
            "matched_pairs": output_pairs,
        }

        state = (
            left.state
            if right.skipped_due_to_incomplete_input
            else _merge_state((left.state, right.state))
        )
        self._events.append(
            {
                "event_type": "branch_merge",
                "merge_id": self._stable_id("m", path, "AND"),
                "operator": "AND",
                "input_rows": {
                    left.branch_id: [row.to_trace_dict() for row in left.rows],
                    right.branch_id: [row.to_trace_dict() for row in right.rows],
                },
                "input_row_counts": {left.branch_id: len(left.rows), right.branch_id: len(right.rows)},
                "output_rows": [row.to_trace_dict() for row in outputs],
                "output_row_count": len(outputs),
                "join_keys": join_keys,
                # Kept as an empty legacy field; exact aggregate evidence lives
                # in elimination_evidence and avoids one trace object per
                # rejected Cartesian pair.
                "eliminations": [],
                "elimination_evidence": elimination_evidence,
                "completeness": {
                    "state": state.value,
                    "truncated": state == CompletenessState.TRUNCATED,
                    "child_states": {left.branch_id: left.state.value, right.branch_id: right.state.value},
                    **(
                        {"skipped_branch_reasons": {right.branch_id: "incomplete_left_input"}}
                        if right.skipped_due_to_incomplete_input
                        else {}
                    ),
                },
            }
        )
        return _NodeResult(branch_id=branch_id, state=state, rows=tuple(outputs))

    def _execute_or(
        self,
        node: Or,
        path: str,
        branch_id: str,
        arms: Sequence[_NodeResult],
    ) -> _NodeResult:
        grouped: dict[tuple[tuple[str, tuple[str, str, str | None, str | None]], ...], list[BindingRow]] = {}
        for arm in arms:
            for row in arm.rows:
                grouped.setdefault(_row_signature(row), []).append(row)

        outputs: list[BindingRow] = []
        for signature, members in grouped.items():
            representative = members[0]
            source_row_ids = _unique_extend(*(member.source_row_ids for member in members))
            source_query_ids = _unique_extend(*(member.source_query_ids for member in members))
            branch_ids = _unique_extend(*(member.branch_ids for member in members))
            outputs.append(
                BindingRow(
                    row_id=self._stable_id("r", f"{path}.union", {"bindings": signature, "source_rows": source_row_ids}),
                    bindings=representative.bindings,
                    source_query_ids=source_query_ids,
                    source_row_ids=source_row_ids,
                    branch_ids=branch_ids,
                )
            )

        state = _merge_state(tuple(arm.state for arm in arms))
        inputs = {
            arm.branch_id: [row.to_trace_dict() for row in arm.rows]
            for arm in arms
        }
        self._events.append(
            {
                "event_type": "branch_merge",
                "merge_id": self._stable_id("m", path, "OR"),
                "operator": "OR",
                "input_rows": inputs,
                "input_row_counts": {arm.branch_id: len(arm.rows) for arm in arms},
                "output_rows": [row.to_trace_dict() for row in outputs],
                "output_row_count": len(outputs),
                "join_keys": [],
                "eliminations": [],
                "completeness": {
                    "state": state.value,
                    "truncated": state == CompletenessState.TRUNCATED,
                    "child_states": {arm.branch_id: arm.state.value for arm in arms},
                },
            }
        )
        return _NodeResult(branch_id=branch_id, state=state, rows=tuple(outputs))

    def _collect_answers(
        self,
        rows: Sequence[BindingRow],
        answer_variable: Variable,
    ) -> tuple[AnswerEvidence, ...]:
        evidence: dict[tuple[str, str, str | None, str | None], dict[str, object]] = {}
        expected_kind = self._require_plan().expected_kind(answer_variable.name)
        for row in rows:
            value = row.bindings.get(answer_variable.name)
            if value is None:
                raise ExecutionContractError(
                    f"terminal row {row.row_id} does not bind answer variable {answer_variable.name!r}"
                )
            if expected_kind is not None and value.kind != expected_kind:
                raise ExecutionContractError("terminal answer has an incompatible type")
            item = evidence.setdefault(
                value.identity_key,
                {"value": value, "row_ids": [], "query_ids": []},
            )
            item["row_ids"].extend(row.source_row_ids)  # type: ignore[union-attr]
            item["query_ids"].extend(row.source_query_ids)  # type: ignore[union-attr]
        return tuple(
            AnswerEvidence(
                value=item["value"],  # type: ignore[arg-type]
                row_ids=tuple(dict.fromkeys(item["row_ids"])),  # type: ignore[arg-type]
                query_ids=tuple(dict.fromkeys(item["query_ids"])),  # type: ignore[arg-type]
            )
            for item in evidence.values()
        )
