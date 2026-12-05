"""Deterministic, offline query adapter over a small typed triple set."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from types import MappingProxyType
from typing import Iterable, Mapping

from .bindings import BindingValue, CompletenessState, QueryResponse, ValueKind
from .plan import Direction, RelationAtom, Variable


MAX_FREQUENCY_VALUES = 64


@dataclass(frozen=True, slots=True)
class Triple:
    """One RDF-like triple; subjects are URI values and objects remain typed."""

    subject: BindingValue
    relation_id: str
    object: BindingValue

    def __post_init__(self) -> None:
        if not isinstance(self.subject, BindingValue) or self.subject.kind != ValueKind.URI:
            raise TypeError("triple subject must be a URI binding")
        if not isinstance(self.object, BindingValue):
            raise TypeError("triple object must be a typed binding")
        if not isinstance(self.relation_id, str) or not self.relation_id.strip():
            raise ValueError("triple relation_id must be non-empty")


@dataclass(frozen=True, slots=True)
class AtomStatistics:
    """Exact scan counts and bounded complete typed frequency summaries."""

    row_count: int
    distinct_values_by_variable: Mapping[str, int]
    value_frequencies_by_variable: Mapping[str, Mapping[BindingValue, int]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.row_count, int) or isinstance(self.row_count, bool) or self.row_count < 0:
            raise ValueError("row_count must be a non-negative integer")
        frozen = dict(sorted(self.distinct_values_by_variable.items()))
        if any(
            not isinstance(name, str)
            or not name
            or not isinstance(count, int)
            or isinstance(count, bool)
            or count < 0
            for name, count in frozen.items()
        ):
            raise ValueError("distinct counts must map variable names to non-negative integers")
        object.__setattr__(self, "distinct_values_by_variable", MappingProxyType(frozen))
        frequencies: dict[str, Mapping[BindingValue, int]] = {}
        for name, counts in self.value_frequencies_by_variable.items():
            if name not in frozen:
                raise ValueError("frequency summaries must refer to variables with distinct counts")
            if not isinstance(counts, Mapping):
                raise TypeError("each variable frequency summary must be a mapping")
            copied: dict[BindingValue, int] = {}
            for value, count in counts.items():
                if not isinstance(value, BindingValue):
                    raise TypeError("frequency summary keys must be typed BindingValue objects")
                if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
                    raise ValueError("frequency counts must be positive integers")
                copied[value] = count
            if len(copied) > MAX_FREQUENCY_VALUES:
                raise ValueError(f"frequency summaries are limited to {MAX_FREQUENCY_VALUES} values per variable")
            if len(copied) != frozen[name] or sum(copied.values()) != self.row_count:
                raise ValueError("complete frequency summaries must match distinct and row counts")
            frequencies[name] = MappingProxyType(dict(sorted(
                copied.items(),
                key=lambda item: item[0].identity_key,
            )))
        object.__setattr__(self, "value_frequencies_by_variable", MappingProxyType(dict(sorted(frequencies.items()))))


def _value_order_key(value: BindingValue) -> tuple[str, str, str, str]:
    return (
        value.kind.value,
        value.value,
        value.datatype or "",
        value.language or "",
    )


class InMemoryGraphAdapter:
    """Evaluate relation atoms against fixed triples with explicit cap evidence.

    This adapter owns no network client and performs no I/O. Duplicate triples
    are collapsed using RDF-like typed identity; returned rows are sorted so
    replay output is independent of the input iterable's order.
    """

    def __init__(self, triples: Iterable[Triple], *, row_limit: int | None = None):
        if row_limit is not None and (
            not isinstance(row_limit, int)
            or isinstance(row_limit, bool)
            or row_limit < 0
        ):
            raise ValueError("row_limit must be a non-negative integer or None")
        unique: dict[tuple[object, ...], Triple] = {}
        for triple in triples:
            if not isinstance(triple, Triple):
                raise TypeError("triples must contain Triple instances")
            key = (triple.subject.identity_key, triple.relation_id, triple.object.identity_key)
            unique[key] = triple
        self.triples = tuple(sorted(
            unique.values(),
            key=lambda triple: (
                _value_order_key(triple.subject),
                triple.relation_id,
                _value_order_key(triple.object),
            ),
        ))
        counts: dict[str, int] = {}
        for triple in self.triples:
            counts[triple.relation_id] = counts.get(triple.relation_id, 0) + 1
        self.relation_row_counts: Mapping[str, int] = MappingProxyType(dict(sorted(counts.items())))
        self.row_limit = row_limit
        self.calls: list[dict[str, str]] = []

    @property
    def snapshot_sha256(self) -> str:
        """Hash the current typed graph contents, including post-init mutations."""
        canonical = [
            {
                "subject": triple.subject.to_dict(),
                "relation_id": triple.relation_id,
                "object": triple.object.to_dict(),
            }
            for triple in self.triples
        ]
        canonical.sort(key=lambda item: json.dumps(item, sort_keys=True, separators=(",", ":")))
        payload = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @staticmethod
    def _bind(term: Variable | BindingValue, value: BindingValue, bindings: dict[str, BindingValue]) -> bool:
        if isinstance(term, BindingValue):
            return term.identity_key == value.identity_key
        if term.expected_kind is not None and term.expected_kind != value.kind:
            return False
        previous = bindings.get(term.name)
        if previous is not None and previous.identity_key != value.identity_key:
            return False
        bindings[term.name] = value
        return True

    @staticmethod
    def _row_key(row: dict[str, BindingValue]) -> tuple[tuple[str, tuple[str, str, str, str]], ...]:
        return tuple(
            (name, _value_order_key(value))
            for name, value in sorted(row.items())
        )

    def _matching_rows(self, atom: RelationAtom) -> list[dict[str, BindingValue]]:
        if not isinstance(atom, RelationAtom):
            raise TypeError("atom must be a RelationAtom")
        matches: list[dict[str, BindingValue]] = []
        for triple in self.triples:
            if triple.relation_id != atom.relation_id:
                continue
            left_value, right_value = (
                (triple.subject, triple.object)
                if atom.direction == Direction.FORWARD
                else (triple.object, triple.subject)
            )
            bindings: dict[str, BindingValue] = {}
            if self._bind(atom.left, left_value, bindings) and self._bind(atom.right, right_value, bindings):
                matches.append(bindings)
        matches.sort(key=self._row_key)
        return matches

    def statistics_for(self, atom: RelationAtom) -> AtomStatistics:
        """Return exact uncapped fixture statistics without counting a query call."""
        matches = self._matching_rows(atom)
        distinct: dict[str, set[tuple[str, str, str | None, str | None]]] = {}
        frequencies: dict[str, dict[BindingValue, int]] = {}
        overflowed_variables: set[str] = set()
        for row in matches:
            for variable, value in row.items():
                distinct.setdefault(variable, set()).add(value.identity_key)
                if variable in overflowed_variables:
                    continue
                counts = frequencies.setdefault(variable, {})
                if value in counts:
                    counts[value] += 1
                elif len(counts) < MAX_FREQUENCY_VALUES:
                    counts[value] = 1
                else:
                    overflowed_variables.add(variable)
                    del frequencies[variable]
        return AtomStatistics(
            row_count=len(matches),
            distinct_values_by_variable={name: len(values) for name, values in distinct.items()},
            value_frequencies_by_variable={
                name: counts
                for name, counts in frequencies.items()
                if name not in overflowed_variables
            },
        )

    def query(self, atom: RelationAtom, *, query_id: str) -> QueryResponse:
        """Match one atom and report captured and total row counts exactly."""
        if not isinstance(atom, RelationAtom):
            raise TypeError("atom must be a RelationAtom")
        if not isinstance(query_id, str) or not query_id.strip():
            raise ValueError("query_id must be non-empty")
        self.calls.append({"query_id": query_id, "relation_id": atom.relation_id})
        matches = self._matching_rows(atom)
        total = len(matches)
        captured = matches if self.row_limit is None else matches[: self.row_limit]
        state = (
            CompletenessState.TRUNCATED
            if len(captured) < total
            else CompletenessState.COMPLETE
        )
        return QueryResponse(
            rows=tuple(captured),
            state=state,
            reported_row_count=total,
            row_limit=self.row_limit,
        )
