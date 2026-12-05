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
from .plan import Direction, RelationAtom, Variable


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
MAX_VALUES_CHUNKS = 16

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
        if backend is None:
            raise TypeError("backend is required")

        self.backend = backend
        self.row_limit = row_limit
        self.max_values_rows = max_values_rows
        self.max_values_chunks = max_values_chunks
        self.execution_source = (
            "injected_sparql_json_transport"
            if query_executor is not None
            else "kg_backend.execute_sparql_with_meta"
        )
        self.calls: list[dict[str, str]] = []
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
            call["transport_executed"] = "true"
            call["dispatch_outcome"] = "transport_invoked"
        except Exception as exc:
            call["transport_executed"] = "false"
            return QueryResponse(state=CompletenessState.FAILED, failure_code=self._failure_code(exc))

        try:
            metadata = self._query_executor(sparql)
        except SparqlDispatchDenied as exc:
            call["transport_executed"] = "false"
            call["dispatch_outcome"] = "denied_before_dispatch"
            call["dispatch_denial_reason"] = exc.reason
            return QueryResponse(
                state=CompletenessState.FAILED,
                failure_code="REQUEST_BUDGET_DENIED",
                dispatch_evidence={
                    "outcome": "denied_before_dispatch",
                    "reason": exc.reason,
                    "query_sha256": call["query_sha256"],
                },
            )
        except TimeoutError:
            return QueryResponse(state=CompletenessState.TIMEOUT, failure_code="TIMEOUT")
        except Exception as exc:
            return QueryResponse(state=CompletenessState.FAILED, failure_code=self._failure_code(exc))

        if metadata is None:
            return QueryResponse(state=CompletenessState.MISSING)
        if not isinstance(metadata, Mapping):
            return QueryResponse(state=CompletenessState.FAILED, failure_code="MALFORMED_RESPONSE")

        status = str(metadata.get("status", "unknown")).strip().lower()
        timed_out = metadata.get("timed_out", False) is True or status in {"timeout", "timed_out"}
        raw_rows = metadata.get("rows")
        if raw_rows is None and timed_out:
            return QueryResponse(state=CompletenessState.TIMEOUT, failure_code="TIMEOUT")
        if raw_rows is None and status in {"error", "failed", "failure"}:
            return QueryResponse(state=CompletenessState.FAILED, failure_code="BACKEND_ERROR")
        if not isinstance(raw_rows, Sequence) or isinstance(raw_rows, (str, bytes, bytearray)):
            return QueryResponse(state=CompletenessState.FAILED, failure_code="MISSING_ROWS")

        raw_row_count = len(raw_rows)
        call["response_row_count"] = str(raw_row_count)
        try:
            rows = self._parse_rows(atom, raw_rows[: self.row_limit + 1])
        except Exception as exc:
            return QueryResponse(state=CompletenessState.FAILED, failure_code=self._failure_code(exc))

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
