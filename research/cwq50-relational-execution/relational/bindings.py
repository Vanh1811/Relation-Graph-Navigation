"""Typed immutable bindings and explicit query-completeness contracts."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
import re
from types import MappingProxyType
from typing import Mapping


class ValueKind(str, Enum):
    URI = "uri"
    LITERAL = "literal"


class CompletenessState(str, Enum):
    COMPLETE = "complete"
    TRUNCATED = "truncated"
    PARTIAL = "partial"
    TIMEOUT = "timeout"
    FAILED = "failed"
    MISSING = "missing"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class BindingValue:
    """An RDF-like value; lexical labels are deliberately not identity."""

    value: str
    kind: ValueKind
    datatype: str | None = None
    language: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or not self.value.strip():
            raise ValueError("binding value must be a non-empty string")
        if not isinstance(self.kind, ValueKind):
            object.__setattr__(self, "kind", ValueKind(self.kind))
        if self.datatype is not None and not isinstance(self.datatype, str):
            raise TypeError("datatype must be a string when supplied")
        if self.language is not None and not isinstance(self.language, str):
            raise TypeError("language must be a string when supplied")
        if self.datatype is not None and not self.datatype.strip():
            raise ValueError("datatype must be non-empty when supplied")
        if self.language is not None and not self.language.strip():
            raise ValueError("language must be non-empty when supplied")
        if self.kind == ValueKind.URI and (self.datatype is not None or self.language is not None):
            raise ValueError("URI bindings cannot carry literal datatype or language metadata")

    @classmethod
    def uri(cls, value: str) -> "BindingValue":
        return cls(value=value, kind=ValueKind.URI)

    @classmethod
    def literal(
        cls,
        value: str,
        *,
        datatype: str | None = None,
        language: str | None = None,
    ) -> "BindingValue":
        return cls(value=value, kind=ValueKind.LITERAL, datatype=datatype, language=language)

    @property
    def identity_key(self) -> tuple[str, str, str | None, str | None]:
        return (self.kind.value, self.value, self.datatype, self.language)

    def to_dict(self) -> dict[str, str | None]:
        return {
            "kind": self.kind.value,
            "value": self.value,
            "datatype": self.datatype,
            "language": self.language,
        }


@dataclass(frozen=True, slots=True)
class BindingRow:
    """One result row with lineage to source queries and physical rows."""

    row_id: str
    bindings: Mapping[str, BindingValue]
    source_query_ids: tuple[str, ...]
    source_row_ids: tuple[str, ...]
    branch_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.row_id, str) or not self.row_id.strip():
            raise ValueError("row_id must be non-empty")
        copied: dict[str, BindingValue] = {}
        for name, value in self.bindings.items():
            if not isinstance(name, str) or not name:
                raise ValueError("binding names must be non-empty strings")
            if not isinstance(value, BindingValue):
                raise TypeError("binding rows must contain BindingValue objects")
            copied[name] = value
        object.__setattr__(self, "bindings", MappingProxyType(dict(sorted(copied.items()))))
        object.__setattr__(self, "source_query_ids", self._freeze_ids(self.source_query_ids, "source_query_ids"))
        object.__setattr__(self, "source_row_ids", self._freeze_ids(self.source_row_ids, "source_row_ids"))
        object.__setattr__(self, "branch_ids", self._freeze_ids(self.branch_ids, "branch_ids"))

    @staticmethod
    def _freeze_ids(values: tuple[str, ...], field: str) -> tuple[str, ...]:
        if isinstance(values, str):
            raise TypeError(f"{field} must be a sequence of strings, not a string")
        frozen = tuple(values)
        if any(not isinstance(value, str) or not value.strip() for value in frozen):
            raise ValueError(f"{field} must contain non-empty strings")
        return tuple(dict.fromkeys(frozen))

    def to_trace_dict(self) -> dict[str, object]:
        return {
            "row_id": self.row_id,
            "bindings": {name: value.to_dict() for name, value in self.bindings.items()},
            "source_query_ids": list(self.source_query_ids),
            "source_row_ids": list(self.source_row_ids),
            "branch_ids": list(self.branch_ids),
        }


@dataclass(frozen=True, slots=True)
class QueryResponse:
    """Adapter result. COMPLETE is accepted only with evidence against a cap."""

    rows: tuple[Mapping[str, BindingValue], ...] = ()
    state: CompletenessState = CompletenessState.COMPLETE
    reported_row_count: int | None = None
    row_limit: int | None = None
    failure_code: str | None = None
    subquery_evidence: tuple[Mapping[str, object], ...] = ()
    dispatch_evidence: Mapping[str, object] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.state, CompletenessState):
            object.__setattr__(self, "state", CompletenessState(self.state))
        if self.reported_row_count is not None and (
            not isinstance(self.reported_row_count, int)
            or isinstance(self.reported_row_count, bool)
            or self.reported_row_count < 0
        ):
            raise ValueError("reported_row_count must be non-negative")
        if self.row_limit is not None and (
            not isinstance(self.row_limit, int)
            or isinstance(self.row_limit, bool)
            or self.row_limit < 0
        ):
            raise ValueError("row_limit must be non-negative")
        if self.row_limit is not None and len(self.rows) > self.row_limit:
            raise ValueError("captured rows cannot exceed row_limit")

        frozen_rows: list[Mapping[str, BindingValue]] = []
        for row in self.rows:
            copied: dict[str, BindingValue] = {}
            for name, value in row.items():
                if not isinstance(name, str) or not name:
                    raise ValueError("query binding names must be non-empty strings")
                if not isinstance(value, BindingValue):
                    raise TypeError("query rows must contain BindingValue objects")
                copied[name] = value
            frozen_rows.append(MappingProxyType(dict(sorted(copied.items()))))
        object.__setattr__(self, "rows", tuple(frozen_rows))

        observed = len(frozen_rows)
        if self.reported_row_count is not None and self.reported_row_count < observed:
            raise ValueError("reported_row_count cannot be smaller than captured rows")
        if self.state == CompletenessState.COMPLETE:
            if self.reported_row_count is not None and self.reported_row_count != observed:
                raise ValueError("complete response count must equal captured row count")
            if (
                self.row_limit is not None
                and observed >= self.row_limit
                and self.reported_row_count is None
            ):
                raise ValueError("a response at its row limit needs a total count to claim completeness")
        if self.state == CompletenessState.MISSING and observed:
            raise ValueError("missing response cannot contain rows")
        if self.failure_code is not None and not re.fullmatch(r"[A-Z0-9_]{1,64}", self.failure_code):
            raise ValueError("failure_code must be a short uppercase code")

        if isinstance(self.subquery_evidence, (str, bytes, bytearray)):
            raise TypeError("subquery_evidence must be a sequence of evidence mappings")
        frozen_evidence: list[Mapping[str, object]] = []
        for index, evidence in enumerate(self.subquery_evidence):
            if not isinstance(evidence, Mapping):
                raise TypeError(f"subquery_evidence[{index}] must be a mapping")
            if any(not isinstance(key, str) or not key for key in evidence):
                raise ValueError("subquery evidence keys must be non-empty strings")
            if any(
                value is not None and type(value) not in {str, int, bool}
                for value in evidence.values()
            ):
                raise TypeError("subquery evidence values must be JSON primitive values")
            frozen_evidence.append(MappingProxyType(dict(evidence)))
        object.__setattr__(self, "subquery_evidence", tuple(frozen_evidence))

        if self.dispatch_evidence is not None:
            if not isinstance(self.dispatch_evidence, Mapping):
                raise TypeError("dispatch_evidence must be a mapping")
            if any(not isinstance(key, str) or not key for key in self.dispatch_evidence):
                raise ValueError("dispatch evidence keys must be non-empty strings")
            copied_dispatch: dict[str, object] = {}
            for key, value in self.dispatch_evidence.items():
                if key == "physical_attempts":
                    if not isinstance(value, (list, tuple)):
                        raise TypeError("physical_attempts must be a sequence")
                    attempts = []
                    for attempt in value:
                        if not isinstance(attempt, Mapping) or any(
                            not isinstance(attempt_key, str)
                            or attempt_value is not None and (
                                type(attempt_value) not in {str, int, bool, float}
                                or isinstance(attempt_value, float) and not math.isfinite(attempt_value)
                            )
                            for attempt_key, attempt_value in attempt.items()
                        ):
                            raise TypeError("physical attempt evidence must contain JSON primitive fields")
                        attempts.append(dict(attempt))
                    copied_dispatch[key] = attempts
                elif value is None or type(value) in {str, int, bool} or (
                    type(value) is float and math.isfinite(value)
                ):
                    copied_dispatch[key] = value
                else:
                    raise TypeError("dispatch evidence values must be JSON primitives or physical_attempts")
            object.__setattr__(self, "dispatch_evidence", MappingProxyType(copied_dispatch))
