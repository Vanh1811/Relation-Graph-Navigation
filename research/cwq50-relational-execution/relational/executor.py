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
from .plan import And, PlanNode, RelationAtom, RelationalPlan, Variable, Or, variables_in


class ExecutionContractError(ValueError):
    pass


class QueryAdapter(Protocol):
    def query(self, atom: RelationAtom, *, query_id: str) -> QueryResponse | None:
        """Return typed bindings for an atom; return None when no response exists."""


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


class RelationalExecutor:
    """Execute an explicit plan; incomplete evidence never emits answers."""

    def __init__(self, adapter: QueryAdapter, *, execution_id: str = "offline"):
        if not execution_id or not execution_id.strip():
            raise ValueError("execution_id must be non-empty")
        self.adapter = adapter
        self.execution_id = execution_id
        self._events: list[dict[str, object]] = []
        self._plan: RelationalPlan | None = None

    def execute(self, plan: RelationalPlan) -> ExecutionResult:
        self._events = []
        self._plan = plan
        root = self._execute_node(plan.root, "root")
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

    def _execute_node(self, node: PlanNode, path: str) -> _NodeResult:
        branch_id = self._stable_id("b", path, "branch")
        if isinstance(node, RelationAtom):
            return self._execute_atom(node, path, branch_id)
        if isinstance(node, And):
            left = self._execute_node(node.left, f"{path}.L")
            right = self._execute_node(node.right, f"{path}.R")
            return self._execute_and(node, path, branch_id, left, right)
        if isinstance(node, Or):
            arms = [self._execute_node(arm, f"{path}.O{index}") for index, arm in enumerate(node.arms)]
            return self._execute_or(node, path, branch_id, arms)
        raise ExecutionContractError(f"unsupported plan node: {type(node).__name__}")

    def _execute_atom(self, atom: RelationAtom, path: str, branch_id: str) -> _NodeResult:
        query_id = self._stable_id("q", path, {
            "relation_id": atom.relation_id,
            "direction": atom.direction.value,
            "left": self._term_identity(atom.left),
            "right": self._term_identity(atom.right),
        })
        try:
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

        variable_names = {
            term.name
            for term in (atom.left, atom.right)
            if isinstance(term, Variable)
        }
        rows: list[BindingRow] = []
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
            row_id = self._stable_id(
                "r",
                f"{path}.row.{index}",
                {"query_id": query_id, "bindings": _typed_bindings(raw)},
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
                "returned_row_count": returned_count,
                "captured_row_count": observed_count,
                "returned_row_ids": [row.row_id for row in rows],
                "returned_rows": [row.to_trace_dict() for row in rows],
                "completeness": {
                    "state": response.state.value,
                    "limit": response.row_limit,
                    "failure_code": response.failure_code,
                    "row_set_sha256": row_digest,
                    "digest_scope": "returned_rows" if response.state == CompletenessState.COMPLETE else "captured_rows",
                },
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
        node: And,
        path: str,
        branch_id: str,
        left: _NodeResult,
        right: _NodeResult,
    ) -> _NodeResult:
        join_keys = sorted(set(variables_in(node.left)) & set(variables_in(node.right)))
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

        state = _merge_state((left.state, right.state))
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
