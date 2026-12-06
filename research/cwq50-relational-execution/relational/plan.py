"""Small immutable plan IR for the offline relational executor."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import hashlib
import json
import re
from typing import Mapping, TypeAlias

from .bindings import BindingValue, ValueKind
from .comparisons import ComparisonOperator, validate_comparison_constant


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


@dataclass(frozen=True, slots=True)
class Compare:
    """Filter the rows from ``input`` using one typed literal comparison."""

    input: "PlanNode"
    variable: Variable
    operator: ComparisonOperator
    value: BindingValue

    def __post_init__(self) -> None:
        if not isinstance(self.variable, Variable):
            raise PlanValidationError("comparison variable must be a Variable")
        if not isinstance(self.operator, ComparisonOperator):
            try:
                object.__setattr__(self, "operator", ComparisonOperator(self.operator))
            except (TypeError, ValueError) as exc:
                raise PlanValidationError("comparison operator is unsupported") from exc
        if not isinstance(self.value, BindingValue) or self.value.kind != ValueKind.LITERAL:
            raise PlanValidationError("comparison value must be a typed literal constant")
        try:
            validate_comparison_constant(self.value)
        except ValueError as exc:
            raise PlanValidationError(str(exc)) from exc
        if self.variable.expected_kind != ValueKind.LITERAL:
            raise PlanValidationError("comparison variable must have literal value kind")


PlanNode: TypeAlias = RelationAtom | And | Or | Compare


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
        if isinstance(item, Compare):
            visit(item.input)
            prior = found.get(item.variable.name)
            if prior is None:
                raise PlanValidationError(
                    f"comparison variable {item.variable.name!r} is not bound by its input"
                )
            if prior.expected_kind not in (None, ValueKind.LITERAL):
                raise PlanValidationError("comparison variable input is not a literal")
            if item.variable.expected_kind != ValueKind.LITERAL:
                raise PlanValidationError("comparison variable must have literal value kind")
            found[item.variable.name] = Variable(item.variable.name, ValueKind.LITERAL)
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
    if isinstance(node, Compare):
        return {
            "node": "compare",
            "input": node_to_dict(node.input),
            "variable": _term_dict(node.variable),
            "operator": node.operator.value,
            "value": _term_dict(node.value),
        }
    raise PlanValidationError(f"unsupported plan node: {type(node).__name__}")


def relation_atom_key(atom: RelationAtom) -> str:
    """Return a stable key for estimates tied to one full relation atom."""
    if not isinstance(atom, RelationAtom):
        raise TypeError("atom must be a RelationAtom")
    canonical = json.dumps(
        node_to_dict(atom),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _require_keys(value: object, expected: set[str], context: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise PlanValidationError(f"{context} must be an object")
    actual = set(value.keys())
    if actual != expected:
        missing = sorted(expected - actual)
        extra = sorted(str(key) for key in actual - expected)
        details = []
        if missing:
            details.append(f"missing keys: {', '.join(missing)}")
        if extra:
            details.append(f"unknown keys: {', '.join(extra)}")
        raise PlanValidationError(f"invalid {context} ({'; '.join(details)})")
    return value


def _term_from_dict(value: object) -> Term:
    if not isinstance(value, Mapping):
        raise PlanValidationError("plan term must be an object")
    term_kind = value.get("kind")
    if term_kind == "variable":
        raw = _require_keys(value, {"kind", "name", "expected_kind"}, "variable term")
        expected_raw = raw["expected_kind"]
        if expected_raw is not None and not isinstance(expected_raw, str):
            raise PlanValidationError("variable expected_kind must be a string or null")
        try:
            expected = ValueKind(expected_raw) if expected_raw is not None else None
        except ValueError as exc:
            raise PlanValidationError(f"unknown variable value kind: {expected_raw!r}") from exc
        return Variable(raw["name"], expected)

    try:
        kind = ValueKind(term_kind)
    except (TypeError, ValueError) as exc:
        raise PlanValidationError(f"unknown plan term kind: {term_kind!r}") from exc
    raw = _require_keys(value, {"kind", "value", "datatype", "language"}, "constant term")
    for field in ("datatype", "language"):
        if raw[field] is not None and not isinstance(raw[field], str):
            raise PlanValidationError(f"constant {field} must be a string or null")
    return BindingValue(
        value=raw["value"],
        kind=kind,
        datatype=raw["datatype"],
        language=raw["language"],
    )


def _node_from_dict(value: object, *, allow_comparison: bool = False) -> PlanNode:
    if not isinstance(value, Mapping):
        raise PlanValidationError("plan node must be an object")
    node_kind = value.get("node")
    if node_kind == "relation":
        raw = _require_keys(
            value,
            {"node", "left", "relation_id", "right", "direction"},
            "relation node",
        )
        if not isinstance(raw["direction"], str):
            raise PlanValidationError("relation direction must be a string")
        try:
            direction = Direction(raw["direction"])
        except ValueError as exc:
            raise PlanValidationError(f"unknown relation direction: {raw['direction']!r}") from exc
        return RelationAtom(
            left=_term_from_dict(raw["left"]),
            relation_id=raw["relation_id"],
            right=_term_from_dict(raw["right"]),
            direction=direction,
        )
    if node_kind == "and":
        raw = _require_keys(value, {"node", "left", "right"}, "AND node")
        return And(
            _node_from_dict(raw["left"], allow_comparison=allow_comparison),
            _node_from_dict(raw["right"], allow_comparison=allow_comparison),
        )
    if node_kind == "or":
        raw = _require_keys(value, {"node", "arms"}, "OR node")
        if not isinstance(raw["arms"], list):
            raise PlanValidationError("OR arms must be an array")
        return Or(tuple(_node_from_dict(arm, allow_comparison=allow_comparison) for arm in raw["arms"]))
    if node_kind == "compare":
        if not allow_comparison:
            raise PlanValidationError("comparison nodes require relational-plan.v2")
        raw = _require_keys(value, {"node", "input", "variable", "operator", "value"}, "comparison node")
        variable = _term_from_dict(raw["variable"])
        constant = _term_from_dict(raw["value"])
        if not isinstance(variable, Variable) or not isinstance(constant, BindingValue):
            raise PlanValidationError("comparison needs a variable and typed literal constant")
        try:
            operator = ComparisonOperator(raw["operator"])
        except (TypeError, ValueError) as exc:
            raise PlanValidationError("comparison operator is unsupported") from exc
        return Compare(
            input=_node_from_dict(raw["input"], allow_comparison=allow_comparison),
            variable=variable,
            operator=operator,
            value=constant,
        )
    raise PlanValidationError(f"unknown plan node kind: {node_kind!r}")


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
            "schema": "relational-plan.v2" if _contains_comparison(self.root) else "relational-plan.v1",
            "root": node_to_dict(self.root),
            "answer": _term_dict(self.answer),
        }

    @classmethod
    def from_dict(cls, value: object) -> "RelationalPlan":
        """Validate and reconstruct a plan encoded with a supported versioned schema."""
        raw = _require_keys(value, {"schema", "root", "answer"}, "relational plan")
        if raw["schema"] not in {"relational-plan.v1", "relational-plan.v2"}:
            raise PlanValidationError(f"unsupported plan schema: {raw['schema']!r}")
        allow_comparison = raw["schema"] == "relational-plan.v2"
        try:
            answer = _term_from_dict(raw["answer"])
            if not isinstance(answer, Variable):
                raise PlanValidationError("plan answer must be a variable term")
            return cls(
                root=_node_from_dict(raw["root"], allow_comparison=allow_comparison),
                answer=answer,
            )
        except PlanValidationError:
            raise
        except (TypeError, ValueError) as exc:
            raise PlanValidationError(str(exc)) from exc

    @classmethod
    def from_json(cls, value: str) -> "RelationalPlan":
        """Parse strict JSON, rejecting duplicate keys and non-finite numbers."""
        if not isinstance(value, str):
            raise PlanValidationError("plan JSON must be a string")

        def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
            result: dict[str, object] = {}
            for key, item in pairs:
                if key in result:
                    raise PlanValidationError(f"duplicate JSON key: {key!r}")
                result[key] = item
            return result

        def reject_constant(constant: str) -> object:
            raise PlanValidationError(f"non-finite JSON number is not allowed: {constant}")

        try:
            decoded = json.loads(
                value,
                object_pairs_hook=unique_object,
                parse_constant=reject_constant,
            )
        except PlanValidationError:
            raise
        except (json.JSONDecodeError, TypeError) as exc:
            raise PlanValidationError(f"invalid plan JSON: {exc}") from exc
        return cls.from_dict(decoded)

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
        if isinstance(node, Compare):
            cls._validate_unions(node.input)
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


def _contains_comparison(node: PlanNode) -> bool:
    if isinstance(node, Compare):
        return True
    if isinstance(node, And):
        return _contains_comparison(node.left) or _contains_comparison(node.right)
    if isinstance(node, Or):
        return any(_contains_comparison(arm) for arm in node.arms)
    return False
