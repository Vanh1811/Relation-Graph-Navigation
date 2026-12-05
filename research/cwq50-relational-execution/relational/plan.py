"""Small immutable plan IR for the offline relational executor."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import hashlib
import json
import re
from typing import TypeAlias

from .bindings import BindingValue, ValueKind


class PlanValidationError(ValueError):
    pass


class Direction(str, Enum):
    """Direction from the atom's left term to its right term."""

    FORWARD = "forward"  # graph subject = left, object = right
    REVERSE = "reverse"  # graph subject = right, object = left


@dataclass(frozen=True, slots=True)
class Variable:
    name: str
    expected_kind: ValueKind | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", self.name):
            raise PlanValidationError(f"invalid variable name: {self.name!r}")
        if self.expected_kind is not None and not isinstance(self.expected_kind, ValueKind):
            object.__setattr__(self, "expected_kind", ValueKind(self.expected_kind))


Term: TypeAlias = Variable | BindingValue


@dataclass(frozen=True, slots=True)
class RelationAtom:
    left: Term
    relation_id: str
    right: Term
    direction: Direction = Direction.FORWARD

    def __post_init__(self) -> None:
        if not isinstance(self.relation_id, str) or not self.relation_id.strip():
            raise PlanValidationError("relation_id must be non-empty")
        if not isinstance(self.left, (Variable, BindingValue)) or not isinstance(
            self.right, (Variable, BindingValue)
        ):
            raise PlanValidationError("relation terms must be variables or typed constants")
        if not isinstance(self.direction, Direction):
            object.__setattr__(self, "direction", Direction(self.direction))


@dataclass(frozen=True, slots=True)
class And:
    left: "PlanNode"
    right: "PlanNode"


@dataclass(frozen=True, slots=True)
class Or:
    arms: tuple["PlanNode", ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "arms", tuple(self.arms))
        if len(self.arms) < 2:
            raise PlanValidationError("OR requires at least two arms")


PlanNode: TypeAlias = RelationAtom | And | Or


def _node_variables(node: PlanNode) -> dict[str, Variable]:
    found: dict[str, Variable] = {}

    def visit(item: PlanNode) -> None:
        if isinstance(item, RelationAtom):
            terms = (item.left, item.right)
            for term in terms:
                if not isinstance(term, Variable):
                    continue
                prior = found.get(term.name)
                if prior is None:
                    found[term.name] = term
                elif (
                    prior.expected_kind is not None
                    and term.expected_kind is not None
                    and prior.expected_kind != term.expected_kind
                ):
                    raise PlanValidationError(
                        f"variable {term.name!r} has incompatible expected types"
                    )
                elif prior.expected_kind is None and term.expected_kind is not None:
                    found[term.name] = term
            return
        if isinstance(item, And):
            visit(item.left)
            visit(item.right)
            return
        if isinstance(item, Or):
            for arm in item.arms:
                visit(arm)
            return
        raise PlanValidationError(f"unsupported plan node: {type(item).__name__}")

    visit(node)
    return found


def variables_in(node: PlanNode) -> dict[str, Variable]:
    return _node_variables(node)


def _term_dict(term: Term) -> dict[str, object]:
    if isinstance(term, Variable):
        return {"kind": "variable", "name": term.name, "expected_kind": term.expected_kind.value if term.expected_kind else None}
    return {"kind": "constant", **term.to_dict()}


def node_to_dict(node: PlanNode) -> dict[str, object]:
    if isinstance(node, RelationAtom):
        return {
            "node": "relation",
            "left": _term_dict(node.left),
            "relation_id": node.relation_id,
            "right": _term_dict(node.right),
            "direction": node.direction.value,
        }
    if isinstance(node, And):
        return {"node": "and", "left": node_to_dict(node.left), "right": node_to_dict(node.right)}
    if isinstance(node, Or):
        return {"node": "or", "arms": [node_to_dict(arm) for arm in node.arms]}
    raise PlanValidationError(f"unsupported plan node: {type(node).__name__}")


@dataclass(frozen=True, slots=True)
class RelationalPlan:
    root: PlanNode
    answer: Variable

    def __post_init__(self) -> None:
        if not isinstance(self.answer, Variable):
            raise PlanValidationError("answer must be a declared variable")
        variables = _node_variables(self.root)
        if self.answer.name not in variables:
            raise PlanValidationError(f"answer variable {self.answer.name!r} is unbound")
        actual = variables[self.answer.name]
        if (
            actual.expected_kind is not None
            and self.answer.expected_kind is not None
            and actual.expected_kind != self.answer.expected_kind
        ):
            raise PlanValidationError("answer variable has an incompatible expected type")
        self._validate_unions(self.root)

    @property
    def variables(self) -> dict[str, Variable]:
        return _node_variables(self.root)

    def expected_kind(self, variable_name: str) -> ValueKind | None:
        if variable_name == self.answer.name and self.answer.expected_kind is not None:
            return self.answer.expected_kind
        variable = self.variables[variable_name]
        return variable.expected_kind

    def to_dict(self) -> dict[str, object]:
        return {
            "schema": "relational-plan.v1",
            "root": node_to_dict(self.root),
            "answer": _term_dict(self.answer),
        }

    @property
    def canonical_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.canonical_json.encode("utf-8")).hexdigest()

    @classmethod
    def _validate_unions(cls, node: PlanNode) -> None:
        if isinstance(node, RelationAtom):
            return
        if isinstance(node, And):
            cls._validate_unions(node.left)
            cls._validate_unions(node.right)
            return
        if isinstance(node, Or):
            schemas = [_node_variables(arm) for arm in node.arms]
            names = set(schemas[0])
            if any(set(schema) != names for schema in schemas[1:]):
                raise PlanValidationError("OR arms must bind the same variables")
            for name in names:
                declared = {schema[name].expected_kind for schema in schemas if schema[name].expected_kind is not None}
                if len(declared) > 1:
                    raise PlanValidationError(f"OR arms bind {name!r} with incompatible types")
            for arm in node.arms:
                cls._validate_unions(arm)
            return
        raise PlanValidationError(f"unsupported plan node: {type(node).__name__}")
