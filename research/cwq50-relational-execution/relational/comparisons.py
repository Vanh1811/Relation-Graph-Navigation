"""Strict typed numeric and calendar comparisons for relational plans."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
from enum import Enum
import re
from typing import Any

from .bindings import BindingValue, ValueKind


XSD = "http://www.w3.org/2001/XMLSchema#"


class ComparisonOperator(str, Enum):
    LT = "lt"
    LE = "le"
    EQ = "eq"
    NE = "ne"
    GE = "ge"
    GT = "gt"


class ComparisonValueError(ValueError):
    """A bound literal cannot be compared under the typed plan contract."""


_INTEGER_BOUNDS: dict[str, tuple[int | None, int | None]] = {
    "integer": (None, None),
    "long": (-(2**63), 2**63 - 1),
    "int": (-(2**31), 2**31 - 1),
    "short": (-(2**15), 2**15 - 1),
    "byte": (-128, 127),
    "nonPositiveInteger": (None, 0),
    "negativeInteger": (None, -1),
    "nonNegativeInteger": (0, None),
    "positiveInteger": (1, None),
    "unsignedLong": (0, 2**64 - 1),
    "unsignedInt": (0, 2**32 - 1),
    "unsignedShort": (0, 2**16 - 1),
    "unsignedByte": (0, 255),
}


def _parse(value: BindingValue) -> tuple[str, Any]:
    if not isinstance(value, BindingValue) or value.kind != ValueKind.LITERAL:
        raise ComparisonValueError("comparison operands must be typed literals")
    if value.language is not None:
        raise ComparisonValueError("language-tagged literals are not orderable")
    if len(value.value) > 256:
        raise ComparisonValueError("comparison literal exceeds the lexical length limit")
    datatype = value.datatype or ""
    if not datatype.startswith(XSD):
        raise ComparisonValueError("comparison literal needs a supported XML Schema datatype")
    local = datatype[len(XSD):]

    if local in _INTEGER_BOUNDS:
        if not re.fullmatch(r"[+-]?[0-9]+", value.value):
            raise ComparisonValueError("invalid integer lexical form")
        try:
            integer = int(value.value)
        except ValueError as exc:
            raise ComparisonValueError("invalid integer lexical form") from exc
        lower, upper = _INTEGER_BOUNDS[local]
        if (lower is not None and integer < lower) or (upper is not None and integer > upper):
            raise ComparisonValueError("integer value violates its XML Schema datatype bounds")
        return "numeric", Decimal(integer)

    if local == "decimal":
        if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", value.value):
            raise ComparisonValueError("invalid decimal lexical form")
        try:
            number = Decimal(value.value)
        except InvalidOperation as exc:
            raise ComparisonValueError("invalid decimal lexical form") from exc
        if not number.is_finite():
            raise ComparisonValueError("non-finite decimal values are not orderable")
        return "numeric", number

    if local == "date":
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value.value):
            raise ComparisonValueError("only timezone-free YYYY-MM-DD dates are supported")
        try:
            return "date", date.fromisoformat(value.value)
        except ValueError as exc:
            raise ComparisonValueError("invalid calendar date") from exc

    if local == "gYear":
        if not re.fullmatch(r"[0-9]{4}", value.value) or value.value == "0000":
            raise ComparisonValueError("only positive four-digit xsd:gYear values are supported")
        return "year", int(value.value)

    raise ComparisonValueError(f"unsupported comparison datatype: {local}")


def validate_comparison_constant(value: BindingValue) -> str:
    """Validate a literal constant and return its comparison family."""
    return _parse(value)[0]


def compare_values(left: BindingValue, right: BindingValue, operator: ComparisonOperator) -> bool:
    """Compare two supported typed literals, rejecting cross-family coercion."""
    if not isinstance(operator, ComparisonOperator):
        operator = ComparisonOperator(operator)
    left_family, left_value = _parse(left)
    right_family, right_value = _parse(right)
    if left_family != right_family:
        raise ComparisonValueError("comparison literal datatype families do not match")
    if operator == ComparisonOperator.LT:
        return left_value < right_value
    if operator == ComparisonOperator.LE:
        return left_value <= right_value
    if operator == ComparisonOperator.EQ:
        return left_value == right_value
    if operator == ComparisonOperator.NE:
        return left_value != right_value
    if operator == ComparisonOperator.GE:
        return left_value >= right_value
    if operator == ComparisonOperator.GT:
        return left_value > right_value
    raise ComparisonValueError(f"unsupported comparison operator: {operator}")
