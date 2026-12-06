"""Typed relational atom queries over the repository's KGBackend contract.

The adapter only formats and parses SPARQL. It does not create a client. The
backend's ``execute_sparql_with_meta`` method is used by default; tests and
offline runs should inject ``query_executor`` so no endpoint is contacted.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import hashlib
import json
import re
from typing import Any, Protocol

from .bindings import BindingValue, CompletenessState, QueryResponse, ValueKind
from .memory_adapter import AtomStatistics
from .plan import Direction, RelationAtom, Variable, relation_atom_key


class SparqlBackend(Protocol):
    """The rendering and execution subset of the repository's KGBackend."""

    def format_entity_node(self, entity_id: str) -> str: ...

    def format_relation_node(self, relation_id: str) -> str: ...

    def normalize_uri(self, value: str) -> str: ...

    def execute_sparql_with_meta(self, sparql_txt: str) -> Mapping[str, Any] | None: ...


QueryExecutor = Callable[[str], Mapping[str, Any] | None]

DEFAULT_PREFIXES: Mapping[str, str] = {
    "ns": "http://rdf.freebase.com/ns/",
    "wd": "http://www.wikidata.org/entity/",
    "wdt": "http://www.wikidata.org/prop/direct/",
    "xsd": "http://www.w3.org/2001/XMLSchema#",
}
DEFAULT_MAX_VALUES_ROWS = 256
DEFAULT_MAX_VALUES_CHUNKS = 1
DEFAULT_MAX_STATISTICS_QUERIES_PER_BATCH = 16
DEFAULT_MAX_STATISTICS_BRANCHES_PER_QUERY = 16
DEFAULT_MAX_STATISTICS_VALUES_ROWS_PER_QUERY = 1024
DEFAULT_MAX_STATISTICS_QUERY_BYTES = 262144
DEFAULT_MAX_CONJUNCTION_ATOMS = 16
DEFAULT_MAX_CONJUNCTION_INPUT_ROWS = 1024
DEFAULT_MAX_CONJUNCTION_QUERY_BYTES = 262144
MAX_VALUES_CHUNKS = 16
_XSD_INTEGER = "http://www.w3.org/2001/XMLSchema#integer"

_PREFIX_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]*\Z")
_LOCAL_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*\Z")
_IRI_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")
_LANGUAGE_TAG = re.compile(r"[A-Za-z]+(?:-[A-Za-z0-9]+)*\Z")
_BAD_FAILURE_CODE = re.compile(r"[^A-Z0-9_]")


class SparqlRenderingError(ValueError):
    """The typed atom cannot be represented safely as a SPARQL triple."""


class SparqlResultError(ValueError):
    """The endpoint returned a malformed or unsupported SPARQL JSON binding."""


class SparqlDispatchDenied(RuntimeError):
    """An injected request gate denied a query before transport dispatch."""

    def __init__(self, reason: str) -> None:
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 256:
            raise ValueError("dispatch denial reason must be a non-empty string of at most 256 characters")
        self.reason = reason.strip()
        super().__init__(self.reason)


class SparqlStatisticsUnavailable(RuntimeError):
    """A bounded count request could not provide a complete typed estimate."""

    def __init__(self, failure_code: str) -> None:
        if not isinstance(failure_code, str) or not re.fullmatch(r"[A-Z0-9_]{1,64}", failure_code):
            raise ValueError("statistics failure code must be a short uppercase identifier")
        self.failure_code = failure_code
        super().__init__(failure_code)


def _dispatch_evidence(
    call: Mapping[str, object],
    *,
    outcome: str,
    transport_response_row_count: int = 0,
    parsed_distinct_mapping_count: int | None = None,
) -> dict[str, object]:
    evidence: dict[str, object] = {
        "outcome": outcome,
        "transport_response_row_count": transport_response_row_count,
        "parsed_distinct_mapping_count": parsed_distinct_mapping_count,
    }
    query_hash = call.get("query_sha256")
    query_bytes = call.get("query_bytes")
    if isinstance(query_hash, str):
        evidence["query_sha256"] = query_hash
    if isinstance(query_bytes, str) and query_bytes.isdigit():
        evidence["query_bytes"] = int(query_bytes)
    physical_attempts = call.get("physical_attempts")
    if isinstance(physical_attempts, list):
        evidence["physical_attempts"] = physical_attempts
    return evidence


def _validate_iri(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise SparqlRenderingError("IRI must be a non-empty string")
    if any(ord(char) <= 0x20 or char in '<>"{}|^`\\' for char in value):
        raise SparqlRenderingError("IRI contains a character forbidden in SPARQL IRIREF")
    if not _IRI_SCHEME.match(value):
        raise SparqlRenderingError("IRI must use an absolute scheme")
    return f"<{value}>"


def _stable_value_key(value: BindingValue) -> tuple[str, str, str, str]:
    return (
        value.kind.value,
        value.value,
        value.datatype or "",
        value.language or "",
    )


class RelationalSparqlAdapter:
    """Execute one typed relation atom through an injected or KGBackend transport.

    ``row_limit`` is the maximum number of rows retained. Queries request one
    additional distinct row so a full page at the configured cap can be
    distinguished from an actually truncated result.
    """

    def __init__(
        self,
        backend: SparqlBackend,
        *,
        row_limit: int = 1000,
        max_values_rows: int = DEFAULT_MAX_VALUES_ROWS,
        max_values_chunks: int = DEFAULT_MAX_VALUES_CHUNKS,
        max_statistics_queries_per_batch: int = DEFAULT_MAX_STATISTICS_QUERIES_PER_BATCH,
        batch_statistics_queries: bool = False,
        max_statistics_branches_per_query: int = DEFAULT_MAX_STATISTICS_BRANCHES_PER_QUERY,
        max_statistics_values_rows_per_query: int = DEFAULT_MAX_STATISTICS_VALUES_ROWS_PER_QUERY,
        max_statistics_query_bytes: int = DEFAULT_MAX_STATISTICS_QUERY_BYTES,
        max_conjunction_atoms: int = DEFAULT_MAX_CONJUNCTION_ATOMS,
        max_conjunction_input_rows: int = DEFAULT_MAX_CONJUNCTION_INPUT_ROWS,
        max_conjunction_query_bytes: int = DEFAULT_MAX_CONJUNCTION_QUERY_BYTES,
        query_executor: QueryExecutor | None = None,
        prefixes: Mapping[str, str] | None = None,
    ) -> None:
        if not isinstance(row_limit, int) or isinstance(row_limit, bool) or row_limit < 0:
            raise ValueError("row_limit must be a non-negative integer")
        if (
            not isinstance(max_values_rows, int)
            or isinstance(max_values_rows, bool)
            or max_values_rows < 1
        ):
            raise ValueError("max_values_rows must be a positive integer")
        if (
            not isinstance(max_values_chunks, int)
            or isinstance(max_values_chunks, bool)
            or not 1 <= max_values_chunks <= MAX_VALUES_CHUNKS
        ):
            raise ValueError(f"max_values_chunks must be between 1 and {MAX_VALUES_CHUNKS}")
        if (
            not isinstance(max_statistics_queries_per_batch, int)
            or isinstance(max_statistics_queries_per_batch, bool)
            or max_statistics_queries_per_batch < 0
        ):
            raise ValueError("max_statistics_queries_per_batch must be a non-negative integer")
        if type(batch_statistics_queries) is not bool:
            raise ValueError("batch_statistics_queries must be a boolean")
        if (
            not isinstance(max_statistics_branches_per_query, int)
            or isinstance(max_statistics_branches_per_query, bool)
            or max_statistics_branches_per_query < 1
        ):
            raise ValueError("max_statistics_branches_per_query must be a positive integer")
        if (
            not isinstance(max_statistics_values_rows_per_query, int)
            or isinstance(max_statistics_values_rows_per_query, bool)
            or max_statistics_values_rows_per_query < 1
        ):
            raise ValueError("max_statistics_values_rows_per_query must be a positive integer")
        if (
            not isinstance(max_statistics_query_bytes, int)
            or isinstance(max_statistics_query_bytes, bool)
            or max_statistics_query_bytes < 1
        ):
            raise ValueError("max_statistics_query_bytes must be a positive integer")
        if (
            not isinstance(max_conjunction_atoms, int)
            or isinstance(max_conjunction_atoms, bool)
            or max_conjunction_atoms < 1
        ):
            raise ValueError("max_conjunction_atoms must be a positive integer")
        if (
            not isinstance(max_conjunction_input_rows, int)
            or isinstance(max_conjunction_input_rows, bool)
            or max_conjunction_input_rows < 1
        ):
            raise ValueError("max_conjunction_input_rows must be a positive integer")
        if (
            not isinstance(max_conjunction_query_bytes, int)
            or isinstance(max_conjunction_query_bytes, bool)
            or max_conjunction_query_bytes < 1
        ):
            raise ValueError("max_conjunction_query_bytes must be a positive integer")
        if backend is None:
            raise TypeError("backend is required")

        self.backend = backend
        self.row_limit = row_limit
        self.max_values_rows = max_values_rows
        self.max_values_chunks = max_values_chunks
        self.max_statistics_queries_per_batch = max_statistics_queries_per_batch
        self.batch_statistics_queries = batch_statistics_queries
        self.max_statistics_branches_per_query = max_statistics_branches_per_query
        self.max_statistics_values_rows_per_query = max_statistics_values_rows_per_query
        self.max_statistics_query_bytes = max_statistics_query_bytes
        self.max_conjunction_atoms = max_conjunction_atoms
        self.max_conjunction_input_rows = max_conjunction_input_rows
        self.max_conjunction_query_bytes = max_conjunction_query_bytes
        self.execution_source = (
            "injected_sparql_json_transport"
            if query_executor is not None
            else "kg_backend.execute_sparql_with_meta"
        )
        self.calls: list[dict[str, str]] = []
        self.statistics_calls: list[dict[str, str]] = []
        self.prefixes = dict(DEFAULT_PREFIXES)
        if prefixes is not None:
            self.prefixes.update(prefixes)
        for name, iri in self.prefixes.items():
            if not isinstance(name, str) or not _PREFIX_NAME.fullmatch(name):
                raise ValueError(f"invalid SPARQL prefix name: {name!r}")
            _validate_iri(iri)

        if query_executor is None:
            query_executor = getattr(backend, "execute_sparql_with_meta", None)
        if not callable(query_executor):
            raise TypeError("backend or query_executor must provide execute_sparql_with_meta")
        self._query_executor = query_executor

    @property
    def request_attempts(self) -> tuple[Mapping[str, object], ...]:
        """Return optional per-attempt evidence exposed by an injected wrapper."""
        attempts = getattr(self._query_executor, "attempts", ())
        if not isinstance(attempts, Sequence) or isinstance(attempts, (str, bytes, bytearray)):
            return ()
        return tuple(item for item in attempts if isinstance(item, Mapping))

    @property
    def snapshot_sha256(self) -> str | None:
        """Expose only an explicit backend graph snapshot token, if supplied."""
        token = getattr(self.backend, "snapshot_sha256", None)
        if callable(token):
            token = token()
        if (
            isinstance(token, str)
            and len(token) == 64
            and all(character in "0123456789abcdef" for character in token)
        ):
            return token
        return None

    def render_query(
        self,
        atom: RelationAtom,
        *,
        binding_rows: Sequence[Mapping[str, BindingValue]] | None = None,
        binding_variables: Sequence[str] = (),
    ) -> str:
        """Render an atom SELECT, optionally constraining it with typed VALUES."""
        if not isinstance(atom, RelationAtom):
            raise TypeError("atom must be a RelationAtom")

        values_clause = ""
        if binding_rows is not None:
            value_variables, normalized = self._normalize_binding_rows(
                atom,
                binding_rows,
                binding_variables,
            )
            if not normalized:
                raise SparqlRenderingError("empty binding input must be short-circuited without a query")
            rows_text = "\n".join(
                "    (" + " ".join(self._render_term(row[name]) for name in value_variables) + ")"
                for row in normalized
            )
            variables_text = " ".join(f"?{name}" for name in value_variables)
            values_clause = f"  VALUES ({variables_text}) {{\n{rows_text}\n  }}\n"

        variables = sorted({
            term.name
            for term in (atom.left, atom.right)
            if isinstance(term, Variable)
        })
        physical_subject, physical_object = (
            (atom.left, atom.right)
            if atom.direction == Direction.FORWARD
            else (atom.right, atom.left)
        )
        if isinstance(physical_subject, BindingValue) and physical_subject.kind != ValueKind.URI:
            raise SparqlRenderingError("an RDF triple subject cannot be a literal")
        if isinstance(physical_subject, Variable) and physical_subject.expected_kind == ValueKind.LITERAL:
            raise SparqlRenderingError("a triple subject variable cannot require a literal")

        subject = self._render_term(physical_subject)
        relation = self._render_relation(atom.relation_id)
        object_value = self._render_term(physical_object)
        projection = " ".join(f"?{name}" for name in variables) or "(1 AS ?__match)"
        ordering = "" if not variables else "\nORDER BY " + " ".join(f"?{name}" for name in variables)
        prefix_lines = "\n".join(
            f"PREFIX {name}: <{iri}>" for name, iri in sorted(self.prefixes.items())
        )
        return (
            f"{prefix_lines}\n"
            f"SELECT DISTINCT {projection}\n"
            f"WHERE {{\n{values_clause}  {subject} {relation} {object_value} .\n}}"
            f"{ordering}\nLIMIT {self.row_limit + 1}"
        )

    def query(self, atom: RelationAtom, *, query_id: str) -> QueryResponse:
        """Run one unbound atom and map completeness evidence conservatively."""
        return self._query(atom, query_id=query_id)

    def render_conjunction_query(
        self,
        atoms: Sequence[RelationAtom],
        *,
        binding_rows: Sequence[Mapping[str, BindingValue]] | None = None,
        binding_variables: Sequence[str] = (),
    ) -> str:
        """Render a bounded conjunctive BGP with an optional typed VALUES seed."""
        checked_atoms = tuple(atoms)
        if not checked_atoms or any(not isinstance(atom, RelationAtom) for atom in checked_atoms):
            raise SparqlRenderingError("conjunction must contain RelationAtom values")
        if len(checked_atoms) > self.max_conjunction_atoms:
            raise SparqlRenderingError("CONJUNCTION_ATOM_LIMIT_EXCEEDED")

        variables_by_name: dict[str, Variable] = {}
        for atom in checked_atoms:
            for term in (atom.left, atom.right):
                if not isinstance(term, Variable):
                    continue
                prior = variables_by_name.get(term.name)
                if (
                    prior is not None
                    and prior.expected_kind is not None
                    and term.expected_kind is not None
                    and prior.expected_kind != term.expected_kind
                ):
                    raise SparqlRenderingError("conjunction variable has conflicting RDF kinds")
                if prior is None or (prior.expected_kind is None and term.expected_kind is not None):
                    variables_by_name[term.name] = term

        variables = tuple(sorted(variables_by_name))
        values_clause = ""
        if binding_rows is None:
            if binding_variables:
                raise SparqlRenderingError("binding variables require binding rows")
        else:
            normalized_variables, normalized_rows = self._normalize_conjunction_binding_rows(
                checked_atoms,
                binding_rows,
                binding_variables,
            )
            if not normalized_rows:
                raise SparqlRenderingError("empty conjunction bindings must be short-circuited")
            if len(normalized_rows) > self.max_conjunction_input_rows:
                raise SparqlRenderingError("CONJUNCTION_VALUES_LIMIT_EXCEEDED")
            rows_text = "\n".join(
                "    (" + " ".join(self._render_term(row[name]) for name in normalized_variables) + ")"
                for row in normalized_rows
            )
            variables_text = " ".join(f"?{name}" for name in normalized_variables)
            values_clause = f"  VALUES ({variables_text}) {{\n{rows_text}\n  }}\n"

        patterns: list[str] = []
        for atom in checked_atoms:
            physical_subject, physical_object = (
                (atom.left, atom.right)
                if atom.direction == Direction.FORWARD
                else (atom.right, atom.left)
            )
            if isinstance(physical_subject, BindingValue) and physical_subject.kind != ValueKind.URI:
                raise SparqlRenderingError("an RDF triple subject cannot be a literal")
            if isinstance(physical_subject, Variable) and physical_subject.expected_kind == ValueKind.LITERAL:
                raise SparqlRenderingError("a triple subject variable cannot require a literal")
            patterns.append(
                "  "
                + self._render_term(physical_subject)
                + " "
                + self._render_relation(atom.relation_id)
                + " "
                + self._render_term(physical_object)
                + " ."
            )

        prefix_lines = "\n".join(
            f"PREFIX {name}: <{iri}>" for name, iri in sorted(self.prefixes.items())
        )
        projection = " ".join(f"?{name}" for name in variables) or "(1 AS ?__match)"
        ordering = "" if not variables else "\nORDER BY " + " ".join(f"?{name}" for name in variables)
        query = (
            f"{prefix_lines}\n"
            f"SELECT DISTINCT {projection}\n"
            "WHERE {\n"
            f"{values_clause}"
            + "\n".join(patterns)
            + "\n}"
            + ordering
            + f"\nLIMIT {self.row_limit + 1}"
        )
        if len(query.encode("utf-8")) > self.max_conjunction_query_bytes:
            raise SparqlRenderingError("CONJUNCTION_QUERY_BYTES_LIMIT_EXCEEDED")
        return query

    def query_conjunction(
        self,
        atoms: Sequence[RelationAtom],
        *,
        query_id: str,
        binding_rows: Sequence[Mapping[str, BindingValue]] | None = None,
        binding_variables: Sequence[str] = (),
    ) -> QueryResponse:
        """Execute one bounded conjunction and preserve typed, complete rows."""
        checked_atoms = tuple(atoms)
        if not isinstance(query_id, str) or not query_id.strip():
            raise ValueError("query_id must be non-empty")
        if not checked_atoms or any(not isinstance(atom, RelationAtom) for atom in checked_atoms):
            raise TypeError("conjunction candidates must contain RelationAtom values")
        call: dict[str, object] = {
            "query_id": query_id,
            "relation_id": "*",
            "relation_ids": json.dumps(
                [
                    {
                        "atom_key": relation_atom_key(atom),
                        "relation_id": atom.relation_id,
                        "direction": atom.direction.value,
                    }
                    for atom in checked_atoms
                ],
                sort_keys=True,
                separators=(",", ":"),
            ),
            "direction": "conjunction",
            "atom_count": str(len(checked_atoms)),
            "transport_executed": "false",
            "dispatch_outcome": "not_dispatched",
        }
        self.calls.append(call)
        try:
            normalized_rows: tuple[dict[str, BindingValue], ...] | None = None
            normalized_variables: tuple[str, ...] = ()
            if binding_rows is not None:
                normalized_variables, normalized_rows = self._normalize_conjunction_binding_rows(
                    checked_atoms,
                    binding_rows,
                    binding_variables,
                )
                call["binding_variables"] = ",".join(normalized_variables)
                call["binding_row_count"] = str(len(normalized_rows))
                if not normalized_rows:
                    call["dispatch_outcome"] = "empty_input_short_circuit"
                    return QueryResponse(
                        rows=(),
                        state=CompletenessState.COMPLETE,
                        reported_row_count=0,
                        row_limit=self.row_limit,
                    )
            query = self.render_conjunction_query(
                checked_atoms,
                binding_rows=normalized_rows,
                binding_variables=normalized_variables,
            )
            call["query_bytes"] = str(len(query.encode("utf-8")))
            call["query_sha256"] = hashlib.sha256(query.encode("utf-8")).hexdigest()
        except Exception as exc:
            message_code = str(exc)
            failure_code = (
                message_code
                if isinstance(exc, SparqlRenderingError)
                and re.fullmatch(r"[A-Z0-9_]{1,64}", message_code)
                else self._failure_code(exc)
            )
            call["failure_code"] = failure_code
            call["dispatch_outcome"] = "denied_before_dispatch"
            return QueryResponse(
                state=CompletenessState.FAILED,
                failure_code=failure_code,
                dispatch_evidence=_dispatch_evidence(
                    call,
                    outcome="denied_before_dispatch",
                ),
            )

        call["input_row_count"] = str(len(normalized_rows) if normalized_rows is not None else 0)
        call["transport_executed"] = "true"
        call["dispatch_outcome"] = "transport_invoked"
        attempt_start = len(self.request_attempts)

        def capture_physical_attempts() -> None:
            call["physical_attempts"] = [
                dict(item) for item in self.request_attempts[attempt_start:]
            ]

        try:
            metadata = self._query_executor(query)
            capture_physical_attempts()
        except SparqlDispatchDenied as exc:
            capture_physical_attempts()
            call["transport_executed"] = "false"
            call["dispatch_outcome"] = "denied_before_dispatch"
            call["dispatch_denial_reason"] = exc.reason
            return QueryResponse(
                state=CompletenessState.FAILED,
                failure_code="REQUEST_BUDGET_DENIED",
                dispatch_evidence=_dispatch_evidence(
                    call,
                    outcome="denied_before_dispatch",
                ),
            )
        except TimeoutError:
            capture_physical_attempts()
            call["failure_code"] = "TIMEOUT"
            call["dispatch_outcome"] = "response_rejected"
            return QueryResponse(
                state=CompletenessState.TIMEOUT,
                failure_code="TIMEOUT",
                dispatch_evidence=_dispatch_evidence(call, outcome="response_rejected"),
            )
        except Exception as exc:
            capture_physical_attempts()
            failure_code = self._failure_code(exc)
            call["failure_code"] = failure_code
            call["dispatch_outcome"] = "response_rejected"
            return QueryResponse(
                state=CompletenessState.FAILED,
                failure_code=failure_code,
                dispatch_evidence=_dispatch_evidence(call, outcome="response_rejected"),
            )

        if metadata is None:
            call["dispatch_outcome"] = "response_rejected"
            return QueryResponse(
                state=CompletenessState.MISSING,
                dispatch_evidence=_dispatch_evidence(call, outcome="response_rejected"),
            )
        if not isinstance(metadata, Mapping):
            call["failure_code"] = "MALFORMED_RESPONSE"
            call["dispatch_outcome"] = "response_rejected"
            return QueryResponse(
                state=CompletenessState.FAILED,
                failure_code="MALFORMED_RESPONSE",
                dispatch_evidence=_dispatch_evidence(call, outcome="response_rejected"),
            )
        status = str(metadata.get("status", "unknown")).strip().lower()
        timed_out = metadata.get("timed_out", False) is True or status in {"timeout", "timed_out"}
        raw_rows = metadata.get("rows")
        if raw_rows is None and timed_out:
            call["dispatch_outcome"] = "response_rejected"
            call["failure_code"] = "TIMEOUT"
            return QueryResponse(
                state=CompletenessState.TIMEOUT,
                failure_code="TIMEOUT",
                dispatch_evidence=_dispatch_evidence(call, outcome="response_rejected"),
            )
        if raw_rows is None and status in {"error", "failed", "failure"}:
            call["dispatch_outcome"] = "response_rejected"
            call["failure_code"] = "BACKEND_ERROR"
            return QueryResponse(
                state=CompletenessState.FAILED,
                failure_code="BACKEND_ERROR",
                dispatch_evidence=_dispatch_evidence(call, outcome="response_rejected"),
            )
        if not isinstance(raw_rows, Sequence) or isinstance(raw_rows, (str, bytes, bytearray)):
            call["dispatch_outcome"] = "response_rejected"
            call["failure_code"] = "MISSING_ROWS"
            return QueryResponse(
                state=CompletenessState.FAILED,
                failure_code="MISSING_ROWS",
                dispatch_evidence=_dispatch_evidence(call, outcome="response_rejected"),
            )

        call["response_row_count"] = str(len(raw_rows))
        try:
            parsed = self._parse_conjunction_rows(checked_atoms, raw_rows[: self.row_limit + 1])
        except Exception as exc:
            failure_code = self._failure_code(exc)
            call["failure_code"] = failure_code
            call["dispatch_outcome"] = "response_rejected"
            return QueryResponse(
                state=CompletenessState.FAILED,
                failure_code=failure_code,
                dispatch_evidence=_dispatch_evidence(
                    call,
                    outcome="response_rejected",
                    transport_response_row_count=len(raw_rows),
                ),
            )
        unique_rows = self._unique_rows(parsed)
        if timed_out:
            state = CompletenessState.TIMEOUT
        elif status in {"ok", "success", "complete"}:
            state = CompletenessState.COMPLETE
        elif status in {"partial", "incomplete"}:
            state = CompletenessState.PARTIAL
        elif status in {"error", "failed", "failure"}:
            state = CompletenessState.FAILED
        else:
            state = CompletenessState.UNKNOWN
        if state == CompletenessState.COMPLETE and len(raw_rows) > self.row_limit:
            state = CompletenessState.TRUNCATED
        captured = unique_rows[: self.row_limit]
        reported_count = len(raw_rows) if state == CompletenessState.TRUNCATED else len(unique_rows)
        call["dispatch_outcome"] = "response_complete" if state == CompletenessState.COMPLETE else "response_rejected"
        if state not in {CompletenessState.COMPLETE, CompletenessState.TRUNCATED}:
            call["failure_code"] = self._status_code(status, timed_out)
        return QueryResponse(
            rows=tuple(captured),
            state=state,
            reported_row_count=reported_count,
            row_limit=self.row_limit,
            failure_code=(
                None
                if state in {CompletenessState.COMPLETE, CompletenessState.TRUNCATED}
                else self._status_code(status, timed_out)
            ),
            dispatch_evidence=_dispatch_evidence(
                call,
                outcome=call["dispatch_outcome"],
                transport_response_row_count=len(raw_rows),
                parsed_distinct_mapping_count=len(unique_rows),
            ),
        )

    def render_count_query(
        self,
        atom: RelationAtom,
        *,
        binding_rows: Sequence[Mapping[str, BindingValue]],
        binding_variables: Sequence[str],
    ) -> str:
        """Render a bounded exact count of distinct atom rows matching typed VALUES."""
        if not isinstance(atom, RelationAtom):
            raise TypeError("atom must be a RelationAtom")
        variables, normalized = self._normalize_binding_rows(
            atom,
            binding_rows,
            binding_variables,
        )
        if not normalized:
            raise SparqlRenderingError("empty statistics bindings must be short-circuited without a query")
        projection = sorted({
            term.name
            for term in (atom.left, atom.right)
            if isinstance(term, Variable)
        })
        if not projection:
            raise SparqlRenderingError("a count query requires at least one projected variable")
        rows_text = "\n".join(
            "      (" + " ".join(self._render_term(row[name]) for name in variables) + ")"
            for row in normalized
        )
        values_text = " ".join(f"?{name}" for name in variables)
        physical_subject, physical_object = (
            (atom.left, atom.right)
            if atom.direction == Direction.FORWARD
            else (atom.right, atom.left)
        )
        if isinstance(physical_subject, BindingValue) and physical_subject.kind != ValueKind.URI:
            raise SparqlRenderingError("an RDF triple subject cannot be a literal")
        if isinstance(physical_subject, Variable) and physical_subject.expected_kind == ValueKind.LITERAL:
            raise SparqlRenderingError("a triple subject variable cannot require a literal")
        prefix_lines = "\n".join(
            f"PREFIX {name}: <{iri}>" for name, iri in sorted(self.prefixes.items())
        )
        relation = self._render_relation(atom.relation_id)
        subject = self._render_term(physical_subject)
        object_value = self._render_term(physical_object)
        projection_text = " ".join(f"?{name}" for name in projection)
        return (
            f"{prefix_lines}\n"
            "SELECT (COUNT(*) AS ?__count)\n"
            "WHERE {\n"
            "  {\n"
            f"    SELECT DISTINCT {projection_text}\n"
            "    WHERE {\n"
            f"      VALUES ({values_text}) {{\n{rows_text}\n      }}\n"
            f"      {subject} {relation} {object_value} .\n"
            "    }\n"
            "  }\n"
            "}"
        )

    def query_bound(
        self,
        atom: RelationAtom,
        *,
        binding_rows: Sequence[Mapping[str, BindingValue]],
        binding_variables: Sequence[str],
        query_id: str,
    ) -> QueryResponse:
        """Run an atom against one or a bounded number of typed VALUES tables."""
        if not isinstance(atom, RelationAtom):
            raise TypeError("atom must be a RelationAtom")
        if not isinstance(query_id, str) or not query_id.strip():
            raise ValueError("query_id must be non-empty")
        try:
            normalized_variables, normalized_rows = self._normalize_binding_rows(
                atom,
                binding_rows,
                binding_variables,
            )
        except Exception:
            return self._query(
                atom,
                query_id=query_id,
                binding_rows=binding_rows,
                binding_variables=binding_variables,
            )

        if (
            len(normalized_rows) <= self.max_values_rows
            or len(normalized_rows) > self.max_values_rows * self.max_values_chunks
        ):
            return self._query(
                atom,
                query_id=query_id,
                binding_rows=normalized_rows,
                binding_variables=normalized_variables,
            )

        return self._query_bound_in_batches(
            atom,
            query_id=query_id,
            binding_rows=normalized_rows,
            binding_variables=normalized_variables,
        )

    @property
    def statistics_query_count(self) -> int:
        """Number of count requests that reached the injected transport."""
        return sum(call.get("transport_executed") == "true" for call in self.statistics_calls)

    def _query_statistics_counts_batched(
        self,
        prepared: Sequence[
            tuple[str, RelationAtom, tuple[str, ...], tuple[dict[str, BindingValue], ...]]
        ],
        *,
        input_row_count: int,
        branch_count: int,
    ) -> dict[str, AtomStatistics]:
        """Run several candidate COUNT branches in one bounded SPARQL request."""
        atom_variable_names = {
            term.name
            for _, atom, _, _ in prepared
            for term in (atom.left, atom.right)
            if isinstance(term, Variable)
        }

        def unused_name(base: str, reserved: set[str]) -> str:
            name = base
            while name in reserved:
                name += "_"
            reserved.add(name)
            return name

        reserved_names = set(atom_variable_names)
        atom_variable = unused_name("__cor_statistics_atom", reserved_names)
        count_variable = unused_name("__cor_statistics_count", reserved_names)
        branches: list[str] = []
        token_to_candidate: dict[str, tuple[str, RelationAtom, tuple[str, ...]]] = {}
        candidate_rows: list[dict[str, object]] = []

        for index, (atom_key, atom, variables, rows) in enumerate(prepared):
            token = str(index)
            token_to_candidate[token] = (atom_key, atom, variables)
            candidate_rows.append({
                "token": token,
                "atom_key": atom_key,
                "relation_id": atom.relation_id,
                "binding_variables": list(variables),
                "input_row_count": len(rows),
            })
            if not rows:
                continue
            projection = sorted({
                term.name
                for term in (atom.left, atom.right)
                if isinstance(term, Variable)
            })
            if not projection:
                self._record_statistics_preflight_failure(
                    failure_code="STATISTICS_EMPTY_PROJECTION",
                    relation_id=atom.relation_id,
                    input_row_count=len(rows),
                )
                raise SparqlStatisticsUnavailable("STATISTICS_EMPTY_PROJECTION")
            physical_subject, physical_object = (
                (atom.left, atom.right)
                if atom.direction == Direction.FORWARD
                else (atom.right, atom.left)
            )
            if isinstance(physical_subject, BindingValue) and physical_subject.kind != ValueKind.URI:
                self._record_statistics_preflight_failure(
                    failure_code="STATISTICS_INVALID_SUBJECT",
                    relation_id=atom.relation_id,
                    input_row_count=len(rows),
                )
                raise SparqlStatisticsUnavailable("STATISTICS_INVALID_SUBJECT")
            if isinstance(physical_subject, Variable) and physical_subject.expected_kind == ValueKind.LITERAL:
                self._record_statistics_preflight_failure(
                    failure_code="STATISTICS_INVALID_SUBJECT",
                    relation_id=atom.relation_id,
                    input_row_count=len(rows),
                )
                raise SparqlStatisticsUnavailable("STATISTICS_INVALID_SUBJECT")
            try:
                subject = self._render_term(physical_subject)
                relation = self._render_relation(atom.relation_id)
                object_value = self._render_term(physical_object)
                value_variables = " ".join(f"?{name}" for name in variables)
                projection_text = " ".join([f"?{atom_variable}", *(f"?{name}" for name in projection)])
                tag_value = self._render_term(BindingValue.literal(token))
                for offset in range(0, len(rows), self.max_values_rows):
                    batch_rows = rows[offset : offset + self.max_values_rows]
                    values_text = "\n".join(
                        "        ("
                        + " ".join(self._render_term(row[name]) for name in variables)
                        + ")"
                        for row in batch_rows
                    )
                    branches.append(
                        "  {\n"
                        f"    SELECT DISTINCT {projection_text}\n"
                        "    WHERE {\n"
                        f"      BIND({tag_value} AS ?{atom_variable})\n"
                        f"      VALUES ({value_variables}) {{\n{values_text}\n      }}\n"
                        f"      {subject} {relation} {object_value} .\n"
                        "    }\n"
                        "  }"
                    )
            except Exception as exc:
                failure_code = self._failure_code(exc)
                self._record_statistics_preflight_failure(
                    failure_code=failure_code,
                    relation_id=atom.relation_id,
                    input_row_count=len(rows),
                )
                raise SparqlStatisticsUnavailable(failure_code) from exc

        if not branches:
            return {
                atom_key: AtomStatistics(row_count=0, distinct_values_by_variable={})
                for atom_key, _, _, _ in prepared
            }
        prefix_lines = "\n".join(
            f"PREFIX {name}: <{iri}>" for name, iri in sorted(self.prefixes.items())
        )
        query = (
            f"{prefix_lines}\n"
            f"SELECT ?{atom_variable} (COUNT(*) AS ?{count_variable})\n"
            "WHERE {\n"
            + "\n  UNION\n".join(branches)
            + f"\n}}\nGROUP BY ?{atom_variable}"
        )
        query_bytes = len(query.encode("utf-8"))
        if query_bytes > self.max_statistics_query_bytes:
            self._record_statistics_preflight_failure(
                failure_code="STATISTICS_QUERY_BYTES_LIMIT_EXCEEDED",
                relation_id="*",
                input_row_count=input_row_count,
            )
            raise SparqlStatisticsUnavailable("STATISTICS_QUERY_BYTES_LIMIT_EXCEEDED")
        if branch_count > self.max_statistics_branches_per_query:
            self._record_statistics_preflight_failure(
                failure_code="STATISTICS_BRANCH_LIMIT_EXCEEDED",
                relation_id="*",
                input_row_count=input_row_count,
            )
            raise SparqlStatisticsUnavailable("STATISTICS_BRANCH_LIMIT_EXCEEDED")

        call = {
            "query_id": f"statistics-batch-{len(self.statistics_calls) + 1:06d}",
            "relation_id": "*",
            "direction": "batch",
            "binding_variables": "per_candidate",
            "input_row_count": str(input_row_count),
            "candidate_count": str(len(prepared)),
            "branch_count": str(branch_count),
            "query_bytes": str(query_bytes),
            "candidate_records": json.dumps(candidate_rows, sort_keys=True, separators=(",", ":")),
            "transport_executed": "false",
            "dispatch_outcome": "not_dispatched",
        }
        call["query_sha256"] = hashlib.sha256(query.encode("utf-8")).hexdigest()
        self.statistics_calls.append(call)
        call["transport_executed"] = "true"
        call["dispatch_outcome"] = "transport_invoked"
        try:
            metadata = self._query_executor(query)
        except SparqlDispatchDenied as exc:
            call["transport_executed"] = "false"
            call["dispatch_outcome"] = "denied_before_dispatch"
            call["dispatch_denial_reason"] = exc.reason
            call["failure_code"] = "REQUEST_BUDGET_DENIED"
            raise SparqlStatisticsUnavailable("REQUEST_BUDGET_DENIED") from exc
        except TimeoutError as exc:
            call["failure_code"] = "TIMEOUT"
            raise SparqlStatisticsUnavailable("TIMEOUT") from exc
        except Exception as exc:
            call["failure_code"] = self._failure_code(exc)
            raise SparqlStatisticsUnavailable(call["failure_code"]) from exc

        if metadata is None or not isinstance(metadata, Mapping):
            call["failure_code"] = "MISSING_METADATA" if metadata is None else "MALFORMED_RESPONSE"
            call["dispatch_outcome"] = "response_rejected"
            raise SparqlStatisticsUnavailable(call["failure_code"])
        status = str(metadata.get("status", "unknown")).strip().lower()
        timed_out = metadata.get("timed_out", False) is True or status in {"timeout", "timed_out"}
        if timed_out:
            call["failure_code"] = "TIMEOUT"
            call["dispatch_outcome"] = "response_rejected"
            raise SparqlStatisticsUnavailable("TIMEOUT")
        if status not in {"ok", "success", "complete"}:
            call["failure_code"] = self._status_code(status, False)
            call["dispatch_outcome"] = "response_rejected"
            raise SparqlStatisticsUnavailable(call["failure_code"])
        raw_rows = metadata.get("rows")
        if not isinstance(raw_rows, Sequence) or isinstance(raw_rows, (str, bytes, bytearray)):
            call["failure_code"] = "MISSING_ROWS"
            call["dispatch_outcome"] = "response_rejected"
            raise SparqlStatisticsUnavailable("MISSING_ROWS")
        call["response_row_count"] = str(len(raw_rows))
        counts = {atom_key: 0 for atom_key, _, _, _ in prepared}
        seen_tokens: set[str] = set()
        for raw_row in raw_rows:
            if not isinstance(raw_row, Mapping):
                call["failure_code"] = "MALFORMED_COUNT_RESULT"
                call["dispatch_outcome"] = "response_rejected"
                raise SparqlStatisticsUnavailable("MALFORMED_COUNT_RESULT")
            tag_binding = raw_row.get(atom_variable)
            if (
                not isinstance(tag_binding, Mapping)
                or tag_binding.get("type") not in {"literal", "typed-literal"}
                or not isinstance(tag_binding.get("value"), str)
            ):
                call["failure_code"] = "MALFORMED_COUNT_TAG"
                call["dispatch_outcome"] = "response_rejected"
                raise SparqlStatisticsUnavailable("MALFORMED_COUNT_TAG")
            token = tag_binding["value"]
            if token not in token_to_candidate or token in seen_tokens:
                call["failure_code"] = "MALFORMED_COUNT_TAG"
                call["dispatch_outcome"] = "response_rejected"
                raise SparqlStatisticsUnavailable("MALFORMED_COUNT_TAG")
            raw_count = raw_row.get(count_variable)
            if not isinstance(raw_count, Mapping):
                call["failure_code"] = "MISSING_COUNT_BINDING"
                call["dispatch_outcome"] = "response_rejected"
                raise SparqlStatisticsUnavailable("MISSING_COUNT_BINDING")
            lexical_count = raw_count.get("value")
            if (
                raw_count.get("type") not in {"literal", "typed-literal"}
                or raw_count.get("datatype") != _XSD_INTEGER
                or not isinstance(lexical_count, str)
                or re.fullmatch(r"\+?[0-9]+", lexical_count) is None
            ):
                call["failure_code"] = "MALFORMED_COUNT_BINDING"
                call["dispatch_outcome"] = "response_rejected"
                raise SparqlStatisticsUnavailable("MALFORMED_COUNT_BINDING")
            atom_key, _, _ = token_to_candidate[token]
            try:
                counts[atom_key] = int(lexical_count)
            except ValueError as exc:
                call["failure_code"] = "MALFORMED_COUNT_BINDING"
                call["dispatch_outcome"] = "response_rejected"
                raise SparqlStatisticsUnavailable("MALFORMED_COUNT_BINDING") from exc
            seen_tokens.add(token)

        call["candidate_estimates"] = json.dumps(
            [
                {
                    "atom_key": atom_key,
                    "relation_id": atom.relation_id,
                    "binding_variables": list(variables),
                    "input_row_count": len(rows),
                    "row_count": counts[atom_key],
                    "query_sha256": call["query_sha256"],
                }
                for atom_key, atom, variables, _ in prepared
            ],
            sort_keys=True,
            separators=(",", ":"),
        )
        call["dispatch_outcome"] = "response_complete"
        return {
            atom_key: AtomStatistics(row_count=counts[atom_key], distinct_values_by_variable={})
            for atom_key, _, _, _ in prepared
        }

    def statistics_for_bound_candidates(
        self,
        atoms: Sequence[RelationAtom],
        *,
        binding_rows: Sequence[Mapping[str, BindingValue]],
        binding_variables_by_atom: Mapping[str, Sequence[str]],
    ) -> dict[str, AtomStatistics]:
        """Count distinct matching atom rows with bounded SPARQL COUNT queries.

        Each candidate uses its own shared-variable signature. Large VALUES sets
        are split only within the configured chunk bound; disjoint normalized
        chunks are counted and summed. A count is returned only when every
        response is an explicit complete typed integer. Any unavailable count
        raises ``SparqlStatisticsUnavailable`` instead of inventing an estimate.
        """
        checked_atoms = tuple(atoms)
        if any(not isinstance(atom, RelationAtom) for atom in checked_atoms):
            raise TypeError("statistics candidates must contain RelationAtom values")
        if not isinstance(binding_variables_by_atom, Mapping):
            raise TypeError("binding_variables_by_atom must be a mapping")
        atoms_by_key = {relation_atom_key(atom): atom for atom in checked_atoms}
        if len(atoms_by_key) != len(checked_atoms):
            raise ValueError("statistics candidates must have unique relation atoms")
        if set(binding_variables_by_atom) != set(atoms_by_key):
            raise ValueError("binding_variables_by_atom must cover exactly the statistics candidates")
        if not checked_atoms:
            return {}
        if not isinstance(binding_rows, Sequence) or isinstance(binding_rows, (str, bytes, bytearray)):
            raise TypeError("binding_rows must be a sequence of typed mappings")

        prepared: list[tuple[str, RelationAtom, tuple[str, ...], tuple[dict[str, BindingValue], ...]]] = []
        planned_query_count = 0
        maximum_input_rows = self.max_values_rows * self.max_values_chunks
        for atom_key, atom in atoms_by_key.items():
            raw_variables = binding_variables_by_atom[atom_key]
            if not isinstance(raw_variables, Sequence) or isinstance(raw_variables, (str, bytes, bytearray)):
                raise TypeError("each statistics binding signature must be a sequence of names")
            variables = tuple(sorted(raw_variables))
            if not variables:
                raise ValueError("bound statistics require at least one shared variable per candidate")
            projected_rows: list[dict[str, BindingValue]] = []
            for index, row in enumerate(binding_rows):
                if not isinstance(row, Mapping) or any(name not in row for name in variables):
                    raise ValueError(f"binding row {index} does not satisfy the candidate signature")
                projected_rows.append({name: row[name] for name in variables})
            normalized_variables, normalized_rows = self._normalize_binding_rows(
                atom,
                projected_rows,
                variables,
            )
            if len(normalized_rows) > maximum_input_rows:
                self._record_statistics_preflight_failure(
                    failure_code="STATISTICS_VALUES_LIMIT_EXCEEDED",
                    relation_id=atom.relation_id,
                    input_row_count=len(normalized_rows),
                )
                raise SparqlStatisticsUnavailable("STATISTICS_VALUES_LIMIT_EXCEEDED")
            batch_count = (
                (len(normalized_rows) + self.max_values_rows - 1) // self.max_values_rows
                if normalized_rows
                else 0
            )
            planned_query_count += batch_count
            prepared.append((atom_key, atom, normalized_variables, normalized_rows))

        if self.batch_statistics_queries:
            total_input_rows = sum(len(rows) for _, _, _, rows in prepared)
            if planned_query_count > self.max_statistics_branches_per_query:
                self._record_statistics_preflight_failure(
                    failure_code="STATISTICS_BRANCH_LIMIT_EXCEEDED",
                    relation_id="*",
                    input_row_count=total_input_rows,
                )
                raise SparqlStatisticsUnavailable("STATISTICS_BRANCH_LIMIT_EXCEEDED")
            if total_input_rows > self.max_statistics_values_rows_per_query:
                self._record_statistics_preflight_failure(
                    failure_code="STATISTICS_VALUES_LIMIT_EXCEEDED",
                    relation_id="*",
                    input_row_count=total_input_rows,
                )
                raise SparqlStatisticsUnavailable("STATISTICS_VALUES_LIMIT_EXCEEDED")
            if planned_query_count and self.max_statistics_queries_per_batch < 1:
                self._record_statistics_preflight_failure(
                    failure_code="STATISTICS_QUERY_LIMIT_EXCEEDED",
                    relation_id="*",
                    input_row_count=total_input_rows,
                )
                raise SparqlStatisticsUnavailable("STATISTICS_QUERY_LIMIT_EXCEEDED")
            if planned_query_count == 0:
                return {
                    atom_key: AtomStatistics(row_count=0, distinct_values_by_variable={})
                    for atom_key, _, _, _ in prepared
                }
            return self._query_statistics_counts_batched(
                prepared,
                input_row_count=total_input_rows,
                branch_count=planned_query_count,
            )

        if planned_query_count > self.max_statistics_queries_per_batch:
            self._record_statistics_preflight_failure(
                failure_code="STATISTICS_QUERY_LIMIT_EXCEEDED",
                relation_id="*",
                input_row_count=sum(len(rows) for _, _, _, rows in prepared),
            )
            raise SparqlStatisticsUnavailable("STATISTICS_QUERY_LIMIT_EXCEEDED")

        result: dict[str, AtomStatistics] = {}
        for atom_key, atom, variables, rows in prepared:
            if not rows:
                result[atom_key] = AtomStatistics(row_count=0, distinct_values_by_variable={})
                continue
            total_count = 0
            batches = (
                rows[offset : offset + self.max_values_rows]
                for offset in range(0, len(rows), self.max_values_rows)
            )
            for batch_index, batch in enumerate(batches, start=1):
                total_count += self._query_statistics_count(
                    atom,
                    binding_rows=batch,
                    binding_variables=variables,
                    batch_index=batch_index,
                )
            result[atom_key] = AtomStatistics(
                row_count=total_count,
                distinct_values_by_variable={},
            )
        return result

    def _query_statistics_count(
        self,
        atom: RelationAtom,
        *,
        binding_rows: Sequence[Mapping[str, BindingValue]],
        binding_variables: Sequence[str],
        batch_index: int,
    ) -> int:
        query_id = f"statistics-{len(self.statistics_calls) + 1:06d}-{relation_atom_key(atom)[:12]}-{batch_index:03d}"
        call = {
            "query_id": query_id,
            "relation_id": atom.relation_id,
            "direction": atom.direction.value,
            "binding_variables": ",".join(binding_variables),
            "input_row_count": str(len(binding_rows)),
            "transport_executed": "false",
            "dispatch_outcome": "not_dispatched",
        }
        try:
            query = self.render_count_query(
                atom,
                binding_rows=binding_rows,
                binding_variables=binding_variables,
            )
        except Exception as exc:
            call["failure_code"] = self._failure_code(exc)
            call["dispatch_outcome"] = "render_failed"
            self.statistics_calls.append(call)
            raise SparqlStatisticsUnavailable(call["failure_code"]) from exc

        query_sha256 = hashlib.sha256(query.encode("utf-8")).hexdigest()
        call["query_sha256"] = query_sha256
        self.statistics_calls.append(call)
        call["transport_executed"] = "true"
        call["dispatch_outcome"] = "transport_invoked"
        try:
            metadata = self._query_executor(query)
        except SparqlDispatchDenied as exc:
            call["transport_executed"] = "false"
            call["dispatch_outcome"] = "denied_before_dispatch"
            call["dispatch_denial_reason"] = exc.reason
            call["failure_code"] = "REQUEST_BUDGET_DENIED"
            raise SparqlStatisticsUnavailable("REQUEST_BUDGET_DENIED") from exc
        except TimeoutError as exc:
            call["failure_code"] = "TIMEOUT"
            raise SparqlStatisticsUnavailable("TIMEOUT") from exc
        except Exception as exc:
            call["failure_code"] = self._failure_code(exc)
            raise SparqlStatisticsUnavailable(call["failure_code"]) from exc

        if metadata is None or not isinstance(metadata, Mapping):
            call["failure_code"] = "MISSING_METADATA" if metadata is None else "MALFORMED_RESPONSE"
            call["dispatch_outcome"] = "response_rejected"
            raise SparqlStatisticsUnavailable(call["failure_code"])
        status = str(metadata.get("status", "unknown")).strip().lower()
        timed_out = metadata.get("timed_out", False) is True or status in {"timeout", "timed_out"}
        if timed_out:
            call["failure_code"] = "TIMEOUT"
            call["dispatch_outcome"] = "response_rejected"
            raise SparqlStatisticsUnavailable("TIMEOUT")
        if status not in {"ok", "success", "complete"}:
            call["failure_code"] = self._status_code(status, False)
            call["dispatch_outcome"] = "response_rejected"
            raise SparqlStatisticsUnavailable(call["failure_code"])
        raw_rows = metadata.get("rows")
        if not isinstance(raw_rows, Sequence) or isinstance(raw_rows, (str, bytes, bytearray)):
            call["failure_code"] = "MISSING_ROWS"
            call["dispatch_outcome"] = "response_rejected"
            raise SparqlStatisticsUnavailable("MISSING_ROWS")
        call["response_row_count"] = str(len(raw_rows))
        if len(raw_rows) != 1 or not isinstance(raw_rows[0], Mapping):
            call["failure_code"] = "MALFORMED_COUNT_RESULT"
            call["dispatch_outcome"] = "response_rejected"
            raise SparqlStatisticsUnavailable("MALFORMED_COUNT_RESULT")
        raw_count = raw_rows[0].get("__count")
        if not isinstance(raw_count, Mapping):
            call["failure_code"] = "MISSING_COUNT_BINDING"
            call["dispatch_outcome"] = "response_rejected"
            raise SparqlStatisticsUnavailable("MISSING_COUNT_BINDING")
        lexical_count = raw_count.get("value")
        datatype = raw_count.get("datatype")
        value_type = raw_count.get("type")
        if (
            value_type not in {"literal", "typed-literal"}
            or datatype != _XSD_INTEGER
            or not isinstance(lexical_count, str)
            or re.fullmatch(r"\+?[0-9]+", lexical_count) is None
        ):
            call["failure_code"] = "MALFORMED_COUNT_BINDING"
            call["dispatch_outcome"] = "response_rejected"
            raise SparqlStatisticsUnavailable("MALFORMED_COUNT_BINDING")
        try:
            count = int(lexical_count)
        except ValueError as exc:
            call["failure_code"] = "MALFORMED_COUNT_BINDING"
            call["dispatch_outcome"] = "response_rejected"
            raise SparqlStatisticsUnavailable(call["failure_code"]) from exc
        call["reported_count"] = str(count)
        call["dispatch_outcome"] = "response_complete"
        return count

    def _record_statistics_preflight_failure(
        self,
        *,
        failure_code: str,
        relation_id: str,
        input_row_count: int,
    ) -> None:
        self.statistics_calls.append({
            "query_id": f"statistics-preflight-{len(self.statistics_calls) + 1:06d}",
            "relation_id": relation_id,
            "input_row_count": str(input_row_count),
            "transport_executed": "false",
            "dispatch_outcome": "denied_before_dispatch",
            "failure_code": failure_code,
        })

    def _query_bound_in_batches(
        self,
        atom: RelationAtom,
        *,
        binding_rows: Sequence[Mapping[str, BindingValue]],
        binding_variables: Sequence[str],
        query_id: str,
    ) -> QueryResponse:
        batch_count = (len(binding_rows) + self.max_values_rows - 1) // self.max_values_rows
        captured_rows: list[Mapping[str, BindingValue]] = []
        subquery_evidence: list[dict[str, object]] = []

        for batch_index, offset in enumerate(range(0, len(binding_rows), self.max_values_rows), start=1):
            batch = binding_rows[offset : offset + self.max_values_rows]
            subquery_id = f"{query_id}-batch-{batch_index:03d}"
            response = self._query(
                atom,
                query_id=subquery_id,
                binding_rows=batch,
                binding_variables=binding_variables,
            )
            call = self.calls[-1]
            call["parent_query_id"] = query_id
            call["batch_index"] = str(batch_index)
            call["batch_count"] = str(batch_count)
            call["input_unique_rows"] = str(len(batch))
            captured_rows.extend(response.rows)
            subquery_evidence.append({
                "query_id": subquery_id,
                "query_sha256": call.get("query_sha256"),
                "batch_index": batch_index,
                "planned_batch_count": batch_count,
                "input_unique_rows": len(batch),
                "state": response.state.value,
                "returned_row_count": response.reported_row_count,
                "captured_row_count": len(response.rows),
                "failure_code": response.failure_code,
                "dispatch_outcome": call.get("dispatch_outcome", "not_dispatched"),
                "transport_executed": call.get("transport_executed") == "true",
                "dispatch_denial_reason": call.get("dispatch_denial_reason"),
            })
            if response.state != CompletenessState.COMPLETE:
                unique_partial = self._unique_rows(captured_rows)
                return QueryResponse(
                    rows=tuple(unique_partial[: self.row_limit]),
                    state=response.state,
                    row_limit=self.row_limit,
                    failure_code=response.failure_code,
                    subquery_evidence=tuple(subquery_evidence),
                )

        unique_rows = self._unique_rows(captured_rows)
        state = (
            CompletenessState.TRUNCATED
            if len(unique_rows) > self.row_limit
            else CompletenessState.COMPLETE
        )
        return QueryResponse(
            rows=tuple(unique_rows[: self.row_limit]),
            state=state,
            reported_row_count=len(unique_rows),
            row_limit=self.row_limit,
            subquery_evidence=tuple(subquery_evidence),
        )

    def _query(
        self,
        atom: RelationAtom,
        *,
        query_id: str,
        binding_rows: Sequence[Mapping[str, BindingValue]] | None = None,
        binding_variables: Sequence[str] = (),
    ) -> QueryResponse:
        if not isinstance(atom, RelationAtom):
            raise TypeError("atom must be a RelationAtom")
        if not isinstance(query_id, str) or not query_id.strip():
            raise ValueError("query_id must be non-empty")

        call = {
            "query_id": query_id,
            "relation_id": atom.relation_id,
            "direction": atom.direction.value,
            "transport_executed": "false",
            "dispatch_outcome": "not_dispatched",
        }
        self.calls.append(call)
        try:
            normalized_rows: tuple[dict[str, BindingValue], ...] | None = None
            normalized_variables: tuple[str, ...] = ()
            if binding_rows is not None:
                normalized_variables, normalized_rows = self._normalize_binding_rows(
                    atom,
                    binding_rows,
                    binding_variables,
                )
                call["binding_variables"] = ",".join(normalized_variables)
                call["binding_row_count"] = str(len(normalized_rows))
                if len(normalized_rows) > self.max_values_rows:
                    call["transport_executed"] = "false"
                    return QueryResponse(
                        state=CompletenessState.FAILED,
                        failure_code="VALUES_LIMIT_EXCEEDED",
                    )
                if not normalized_rows:
                    call["transport_executed"] = "false"
                    return QueryResponse(
                        rows=(),
                        state=CompletenessState.COMPLETE,
                        reported_row_count=0,
                        row_limit=self.row_limit,
                    )
                sparql = self.render_query(
                    atom,
                    binding_rows=normalized_rows,
                    binding_variables=normalized_variables,
                )
            else:
                sparql = self.render_query(atom)
            query_sha256 = hashlib.sha256(sparql.encode("utf-8")).hexdigest()
            call["query_sha256"] = query_sha256
            call["query_bytes"] = str(len(sparql.encode("utf-8")))
            call["transport_executed"] = "true"
            call["dispatch_outcome"] = "transport_invoked"
        except Exception as exc:
            call["transport_executed"] = "false"
            return QueryResponse(state=CompletenessState.FAILED, failure_code=self._failure_code(exc))

        attempt_start = len(self.request_attempts)

        def capture_physical_attempts() -> None:
            call["physical_attempts"] = [
                dict(item) for item in self.request_attempts[attempt_start:]
            ]

        try:
            metadata = self._query_executor(sparql)
            capture_physical_attempts()
        except SparqlDispatchDenied as exc:
            capture_physical_attempts()
            call["transport_executed"] = "false"
            call["dispatch_outcome"] = "denied_before_dispatch"
            call["dispatch_denial_reason"] = exc.reason
            return QueryResponse(
                state=CompletenessState.FAILED,
                failure_code="REQUEST_BUDGET_DENIED",
                dispatch_evidence=_dispatch_evidence(
                    call,
                    outcome="denied_before_dispatch",
                ),
            )
        except TimeoutError:
            capture_physical_attempts()
            return QueryResponse(
                state=CompletenessState.TIMEOUT,
                failure_code="TIMEOUT",
                dispatch_evidence=_dispatch_evidence(call, outcome="response_rejected"),
            )
        except Exception as exc:
            capture_physical_attempts()
            failure_code = self._failure_code(exc)
            call["failure_code"] = failure_code
            return QueryResponse(
                state=CompletenessState.FAILED,
                failure_code=failure_code,
                dispatch_evidence=_dispatch_evidence(call, outcome="response_rejected"),
            )

        if metadata is None:
            return QueryResponse(
                state=CompletenessState.MISSING,
                dispatch_evidence=_dispatch_evidence(call, outcome="response_rejected"),
            )
        if not isinstance(metadata, Mapping):
            call["failure_code"] = "MALFORMED_RESPONSE"
            return QueryResponse(
                state=CompletenessState.FAILED,
                failure_code="MALFORMED_RESPONSE",
                dispatch_evidence=_dispatch_evidence(call, outcome="response_rejected"),
            )

        status = str(metadata.get("status", "unknown")).strip().lower()
        timed_out = metadata.get("timed_out", False) is True or status in {"timeout", "timed_out"}
        raw_rows = metadata.get("rows")
        if raw_rows is None and timed_out:
            return QueryResponse(
                state=CompletenessState.TIMEOUT,
                failure_code="TIMEOUT",
                dispatch_evidence=_dispatch_evidence(call, outcome="response_rejected"),
            )
        if raw_rows is None and status in {"error", "failed", "failure"}:
            return QueryResponse(
                state=CompletenessState.FAILED,
                failure_code="BACKEND_ERROR",
                dispatch_evidence=_dispatch_evidence(call, outcome="response_rejected"),
            )
        if not isinstance(raw_rows, Sequence) or isinstance(raw_rows, (str, bytes, bytearray)):
            return QueryResponse(
                state=CompletenessState.FAILED,
                failure_code="MISSING_ROWS",
                dispatch_evidence=_dispatch_evidence(call, outcome="response_rejected"),
            )

        raw_row_count = len(raw_rows)
        call["response_row_count"] = str(raw_row_count)
        try:
            rows = self._parse_rows(atom, raw_rows[: self.row_limit + 1])
        except Exception as exc:
            failure_code = self._failure_code(exc)
            call["failure_code"] = failure_code
            return QueryResponse(
                state=CompletenessState.FAILED,
                failure_code=failure_code,
                dispatch_evidence=_dispatch_evidence(
                    call,
                    outcome="response_rejected",
                    transport_response_row_count=raw_row_count,
                ),
            )

        unique_rows = self._unique_rows(rows)
        if timed_out:
            state = CompletenessState.TIMEOUT
        elif status in {"ok", "success", "complete"}:
            state = CompletenessState.COMPLETE
        elif status in {"partial", "incomplete"}:
            state = CompletenessState.PARTIAL
        elif status in {"error", "failed", "failure"}:
            state = CompletenessState.FAILED
        else:
            state = CompletenessState.UNKNOWN

        captured = unique_rows[: self.row_limit]
        if state == CompletenessState.COMPLETE and raw_row_count > self.row_limit:
            state = CompletenessState.TRUNCATED
        evidence_outcome = "response_complete" if state == CompletenessState.COMPLETE else "response_rejected"

        reported_count = raw_row_count if state == CompletenessState.TRUNCATED else len(unique_rows)
        if state == CompletenessState.MISSING:
            return QueryResponse(state=state)
        return QueryResponse(
            rows=tuple(captured),
            state=state,
            reported_row_count=reported_count,
            row_limit=self.row_limit,
            failure_code=(
                None
                if state in {CompletenessState.COMPLETE, CompletenessState.TRUNCATED}
                else self._status_code(status, timed_out)
            ),
            dispatch_evidence=_dispatch_evidence(
                call,
                outcome=evidence_outcome,
                transport_response_row_count=raw_row_count,
                parsed_distinct_mapping_count=len(unique_rows),
            ),
        )

    def _normalize_binding_rows(
        self,
        atom: RelationAtom,
        binding_rows: Sequence[Mapping[str, BindingValue]],
        binding_variables: Sequence[str],
    ) -> tuple[tuple[str, ...], tuple[dict[str, BindingValue], ...]]:
        if not isinstance(binding_rows, Sequence) or isinstance(binding_rows, (str, bytes, bytearray)):
            raise SparqlRenderingError("binding_rows must be a sequence of typed rows")
        if not isinstance(binding_variables, Sequence) or isinstance(
            binding_variables, (str, bytes, bytearray)
        ):
            raise SparqlRenderingError("binding_variables must be a sequence of variable names")
        if any(not isinstance(name, str) for name in binding_variables):
            raise SparqlRenderingError("VALUES variable names must be strings")
        variables = tuple(sorted(binding_variables))
        if not variables or any(
            not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name)
            for name in variables
        ):
            raise SparqlRenderingError("VALUES needs valid bound variable names")
        if len(set(variables)) != len(variables):
            raise SparqlRenderingError("VALUES variable names must be unique")
        atom_variables = {
            term.name: term
            for term in (atom.left, atom.right)
            if isinstance(term, Variable)
        }
        if not set(variables) <= set(atom_variables):
            raise SparqlRenderingError("VALUES may bind only variables in the atom")

        unique: dict[
            tuple[tuple[str, tuple[str, str, str | None, str | None]], ...],
            dict[str, BindingValue],
        ] = {}
        for index, raw_row in enumerate(binding_rows):
            if not isinstance(raw_row, Mapping) or set(raw_row) != set(variables):
                raise SparqlRenderingError(f"VALUES row {index} does not match its variable schema")
            row: dict[str, BindingValue] = {}
            for name in variables:
                value = raw_row[name]
                if not isinstance(value, BindingValue):
                    raise SparqlRenderingError("VALUES rows must contain BindingValue objects")
                expected_kind = atom_variables[name].expected_kind
                if expected_kind is not None and value.kind != expected_kind:
                    raise SparqlRenderingError(f"VALUES value has the wrong kind for {name!r}")
                row[name] = value
            key = tuple((name, row[name].identity_key) for name in variables)
            unique.setdefault(key, row)

        def stable_key(
            key: tuple[tuple[str, tuple[str, str, str | None, str | None]], ...],
        ) -> tuple[tuple[str, str, str, str, str], ...]:
            return tuple(
                (name, value[0], value[1], value[2] or "", value[3] or "")
                for name, value in key
            )

        return variables, tuple(unique[key] for key in sorted(unique, key=stable_key))

    def _normalize_conjunction_binding_rows(
        self,
        atoms: Sequence[RelationAtom],
        binding_rows: Sequence[Mapping[str, BindingValue]],
        binding_variables: Sequence[str],
    ) -> tuple[tuple[str, ...], tuple[dict[str, BindingValue], ...]]:
        if not isinstance(binding_rows, Sequence) or isinstance(binding_rows, (str, bytes, bytearray)):
            raise SparqlRenderingError("binding_rows must be a sequence of typed rows")
        if not isinstance(binding_variables, Sequence) or isinstance(
            binding_variables, (str, bytes, bytearray)
        ):
            raise SparqlRenderingError("binding_variables must be a sequence of variable names")
        if any(not isinstance(name, str) for name in binding_variables):
            raise SparqlRenderingError("VALUES variable names must be strings")
        variables = tuple(sorted(binding_variables))
        if not variables or any(
            not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name)
            for name in variables
        ) or len(set(variables)) != len(variables):
            raise SparqlRenderingError("VALUES needs unique, valid bound variable names")

        variables_by_name: dict[str, Variable] = {}
        for atom in atoms:
            for term in (atom.left, atom.right):
                if not isinstance(term, Variable):
                    continue
                prior = variables_by_name.get(term.name)
                if (
                    prior is not None
                    and prior.expected_kind is not None
                    and term.expected_kind is not None
                    and prior.expected_kind != term.expected_kind
                ):
                    raise SparqlRenderingError("conjunction variable has conflicting RDF kinds")
                if prior is None or (prior.expected_kind is None and term.expected_kind is not None):
                    variables_by_name[term.name] = term
        if not set(variables) <= set(variables_by_name):
            raise SparqlRenderingError("VALUES may bind only variables in the conjunction")

        unique: dict[
            tuple[tuple[str, tuple[str, str, str | None, str | None]], ...],
            dict[str, BindingValue],
        ] = {}
        for index, raw_row in enumerate(binding_rows):
            if not isinstance(raw_row, Mapping) or set(raw_row) != set(variables):
                raise SparqlRenderingError(f"VALUES row {index} does not match its variable schema")
            row: dict[str, BindingValue] = {}
            for name in variables:
                value = raw_row[name]
                if not isinstance(value, BindingValue):
                    raise SparqlRenderingError("VALUES rows must contain BindingValue objects")
                expected_kind = variables_by_name[name].expected_kind
                if expected_kind is not None and value.kind != expected_kind:
                    raise SparqlRenderingError(f"VALUES value has the wrong kind for {name!r}")
                row[name] = value
            key = tuple((name, row[name].identity_key) for name in variables)
            unique.setdefault(key, row)

        def stable_key(
            key: tuple[tuple[str, tuple[str, str, str | None, str | None]], ...],
        ) -> tuple[tuple[str, str, str, str, str], ...]:
            return tuple(
                (name, value[0], value[1], value[2] or "", value[3] or "")
                for name, value in key
            )

        return variables, tuple(unique[key] for key in sorted(unique, key=stable_key))

    def _render_relation(self, relation_id: str) -> str:
        if self._is_absolute_iri(relation_id):
            return _validate_iri(relation_id)
        if self._is_declared_qname(relation_id):
            return relation_id
        formatted = str(self.backend.format_relation_node(relation_id)).strip()
        return self._render_backend_node(formatted)

    def _render_term(self, term: Variable | BindingValue) -> str:
        if isinstance(term, Variable):
            return f"?{term.name}"
        if term.kind == ValueKind.URI:
            value = term.value
            if self._is_absolute_iri(value):
                return _validate_iri(value)
            if self._is_declared_qname(value):
                return value
            formatted = str(self.backend.format_entity_node(value)).strip()
            return self._render_backend_node(formatted)

        if term.language is not None and term.datatype is not None:
            raise SparqlRenderingError("a literal cannot have both language and datatype")
        lexical = json.dumps(term.value, ensure_ascii=False)
        if term.language is not None:
            if not _LANGUAGE_TAG.fullmatch(term.language):
                raise SparqlRenderingError("literal language is not a valid language tag")
            return f"{lexical}@{term.language}"
        if term.datatype is not None:
            datatype = self._render_datatype(term.datatype)
            return f"{lexical}^^{datatype}"
        return lexical

    def _render_datatype(self, datatype: str) -> str:
        if self._is_absolute_iri(datatype):
            return _validate_iri(datatype)
        if self._is_declared_qname(datatype):
            return datatype
        raise SparqlRenderingError("literal datatype must be an absolute IRI or declared QName")

    def _render_backend_node(self, value: str) -> str:
        if self._is_absolute_iri(value):
            return _validate_iri(value)
        if self._is_declared_qname(value):
            return value
        raise SparqlRenderingError("backend formatted a node outside the declared SPARQL prefixes")

    def _is_declared_qname(self, value: str) -> bool:
        if ":" not in value:
            return False
        prefix, local = value.split(":", 1)
        return prefix in self.prefixes and bool(_LOCAL_NAME.fullmatch(local))

    def _is_absolute_iri(self, value: str) -> bool:
        return bool(_IRI_SCHEME.match(value)) and not self._is_declared_qname(value)

    def _parse_rows(
        self,
        atom: RelationAtom,
        raw_rows: Sequence[object],
    ) -> list[dict[str, BindingValue]]:
        variables = {
            term.name: term
            for term in (atom.left, atom.right)
            if isinstance(term, Variable)
        }
        parsed: list[dict[str, BindingValue]] = []
        for index, raw_row in enumerate(raw_rows):
            if not isinstance(raw_row, Mapping):
                raise SparqlResultError(f"result row {index} must be an object")
            row: dict[str, BindingValue] = {}
            for name, variable in variables.items():
                binding = raw_row.get(name)
                if not isinstance(binding, Mapping):
                    raise SparqlResultError(f"result row {index} is missing variable {name!r}")
                value = self._parse_binding(binding)
                if variable.expected_kind is not None and value.kind != variable.expected_kind:
                    raise SparqlResultError(f"result row {index} has the wrong RDF kind for {name!r}")
                row[name] = value
            parsed.append(row)
        return parsed

    def _parse_conjunction_rows(
        self,
        atoms: Sequence[RelationAtom],
        raw_rows: Sequence[object],
    ) -> list[dict[str, BindingValue]]:
        variables: dict[str, Variable] = {}
        for atom in atoms:
            for term in (atom.left, atom.right):
                if not isinstance(term, Variable):
                    continue
                prior = variables.get(term.name)
                if (
                    prior is not None
                    and prior.expected_kind is not None
                    and term.expected_kind is not None
                    and prior.expected_kind != term.expected_kind
                ):
                    raise SparqlResultError("conjunction variable has conflicting RDF kinds")
                if prior is None or (prior.expected_kind is None and term.expected_kind is not None):
                    variables[term.name] = term
        parsed: list[dict[str, BindingValue]] = []
        for index, raw_row in enumerate(raw_rows):
            if not isinstance(raw_row, Mapping):
                raise SparqlResultError(f"result row {index} must be an object")
            row: dict[str, BindingValue] = {}
            for name, variable in variables.items():
                binding = raw_row.get(name)
                if not isinstance(binding, Mapping):
                    raise SparqlResultError(f"result row {index} is missing variable {name!r}")
                value = self._parse_binding(binding)
                if variable.expected_kind is not None and value.kind != variable.expected_kind:
                    raise SparqlResultError(f"result row {index} has the wrong RDF kind for {name!r}")
                row[name] = value
            parsed.append(row)
        return parsed

    def _parse_binding(self, binding: Mapping[str, object]) -> BindingValue:
        raw_kind = binding.get("type")
        raw_value = binding.get("value")
        if not isinstance(raw_value, str):
            raise SparqlResultError("SPARQL binding value must be a string")
        if raw_kind == "uri":
            normalized = self.backend.normalize_uri(raw_value)
            if not isinstance(normalized, str) or not normalized.strip():
                raise SparqlResultError("backend normalized a URI to an empty identifier")
            return BindingValue.uri(normalized)
        if raw_kind not in {"literal", "typed-literal"}:
            raise SparqlResultError(f"unsupported SPARQL binding type: {raw_kind!r}")

        datatype = binding.get("datatype")
        language = binding.get("xml:lang", binding.get("lang"))
        if datatype is not None and not isinstance(datatype, str):
            raise SparqlResultError("literal datatype must be a string")
        if language is not None and not isinstance(language, str):
            raise SparqlResultError("literal language must be a string")
        datatype = datatype or None
        language = language or None
        if raw_kind == "typed-literal" and datatype is None:
            raise SparqlResultError("typed-literal binding is missing its datatype")
        if datatype is not None and language is not None:
            raise SparqlResultError("literal binding has both datatype and language")
        return BindingValue.literal(raw_value, datatype=datatype, language=language)

    @staticmethod
    def _unique_rows(rows: Sequence[Mapping[str, BindingValue]]) -> list[dict[str, BindingValue]]:
        unique: dict[tuple[tuple[str, tuple[str, str, str | None, str | None]], ...], dict[str, BindingValue]] = {}
        for row in rows:
            signature = tuple((name, value.identity_key) for name, value in sorted(row.items()))
            unique.setdefault(signature, dict(row))
        return [unique[key] for key in sorted(
            unique,
            key=lambda signature: tuple((name, *(_stable_value_key_value(identity))) for name, identity in signature),
        )]

    @staticmethod
    def _failure_code(exc: Exception) -> str:
        name = type(exc).__name__.upper()
        safe = _BAD_FAILURE_CODE.sub("_", name).strip("_")[:64]
        return safe or "BACKEND_ERROR"

    @staticmethod
    def _status_code(status: str, timed_out: bool) -> str:
        if timed_out:
            return "TIMEOUT"
        if status in {"partial", "incomplete"}:
            return "PARTIAL_RESPONSE"
        return "BACKEND_ERROR" if status in {"error", "failed", "failure"} else "UNKNOWN_STATUS"


def _stable_value_key_value(identity: tuple[str, str, str | None, str | None]) -> tuple[str, str, str, str]:
    return (identity[0], identity[1], identity[2] or "", identity[3] or "")
