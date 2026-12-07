"""Capture, replay, and verify gold-free CoR relation-discovery evidence.

Artifacts are self-contained candidate replays. Their hashes detect accidental
mutation; they do not certify that a remote endpoint or selector was honest.
Only complete, snapshot-pinned evidence plus trusted capture and selection
verification can ground a real plan.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from enum import Enum
import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from relational.bindings import CompletenessState
from relational.plan import And, Direction, Or, PlanNode, RelationAtom, RelationalPlan, relation_atom_key

if TYPE_CHECKING:
    from evaluation.plan_generation import GoldFreePlanInput


DISCOVERY_ARTIFACT_SCHEMA = "cwq50.relation-discovery.v3"
LEGACY_DISCOVERY_ARTIFACT_SCHEMA = "cwq50.relation-discovery.v2"
GROUNDED_PLAN_RECORD_SCHEMA = "cwq50.grounded-plan-record.v2"


class RelationGroundingError(ValueError):
    """A discovery artifact is malformed or has inconsistent evidence."""


class GroundingStatus(str, Enum):
    REAL_GROUNDED = "REAL_GROUNDED"
    # Compatibility alias for callers that used the original generic label.
    GROUNDED = "REAL_GROUNDED"
    MOCK_GROUNDED = "MOCK_GROUNDED"
    UNGROUNDED = "UNGROUNDED"
    BUILD_FAILED = "BUILD_FAILED"


def _canonical_bytes(value: object) -> bytes:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise RelationGroundingError("artifact fields must be canonical JSON values") from exc


def _sha256(value: object) -> str:
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def _check_sha(value: object, name: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise RelationGroundingError(f"{name} must be a lowercase SHA-256 digest")
    return value


_RELATION_RESPONSE_FIELDS = {
    "relation", "predicate", "relation_id", "predicate_id", "relation_ids",
    "predicate_ids", "candidate_relation_ids",
}


def _normalize_response_relation_id(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = value.strip()
    for prefix in ("http://rdf.freebase.com/ns/", "https://rdf.freebase.com/ns/", "ns:"):
        if candidate.startswith(prefix):
            candidate = candidate[len(prefix):]
            break
    if "://" in candidate:
        return None
    return candidate or None


def _relation_ids_from_response(value: object) -> tuple[str, ...]:
    """Extract only values in explicit relation/predicate response fields."""
    found: list[str] = []

    def visit(node: object) -> None:
        if isinstance(node, Mapping):
            for key, child in node.items():
                if isinstance(key, str) and key.casefold() in _RELATION_RESPONSE_FIELDS:
                    if isinstance(child, Mapping):
                        # Standard SPARQL JSON binding: a predicate is an RDF URI.
                        if child.get("type") == "uri":
                            normalized = _normalize_response_relation_id(child.get("value"))
                            if normalized is not None:
                                found.append(normalized)
                    elif isinstance(child, (list, tuple)):
                        for item in child:
                            normalized = _normalize_response_relation_id(item)
                            if normalized is not None:
                                found.append(normalized)
                    else:
                        normalized = _normalize_response_relation_id(child)
                        if normalized is not None:
                            found.append(normalized)
                visit(child)
        elif isinstance(node, (list, tuple)):
            for child in node:
                visit(child)

    visit(value)
    return tuple(found)


def _nonempty(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RelationGroundingError(f"{name} must be a non-empty string")
    return value


def gold_free_input_sha256(question_input: "GoldFreePlanInput") -> str:
    """Hash exactly the data visible to the gold-free plan builder."""
    return _sha256({
        "question_id": question_input.question_id,
        "question_text": question_input.question_text,
        "topic_entity_ids": list(question_input.topic_entity_ids),
    })


@dataclass(frozen=True, slots=True)
class DiscoveryQueryEvidence:
    query_id: str
    topic_entity_id: str
    path_context_sha256: str
    direction: Direction
    query_text: str
    query_sha256: str
    response_body_base64: str
    response_sha256: str
    status: str
    completeness: CompletenessState
    captured_row_count: int
    reported_row_count: int | None
    physical_attempts: int
    candidate_relation_ids: tuple[str, ...]
    kg_snapshot_id: str
    kg_snapshot_sha256: str

    def __post_init__(self) -> None:
        for name in ("query_id", "topic_entity_id", "kg_snapshot_id"):
            _nonempty(getattr(self, name), name)
        for name in ("path_context_sha256", "query_sha256", "response_sha256", "kg_snapshot_sha256"):
            _check_sha(getattr(self, name), name)
        _nonempty(self.query_text, "query_text")
        if hashlib.sha256(self.query_text.encode("utf-8")).hexdigest() != self.query_sha256:
            raise RelationGroundingError("query text does not match its captured SHA-256")
        if not isinstance(self.response_body_base64, str):
            raise RelationGroundingError("response_body_base64 must be a string")
        try:
            response_bytes = base64.b64decode(self.response_body_base64, validate=True)
        except (ValueError, TypeError) as exc:
            raise RelationGroundingError("captured response body is not valid base64") from exc
        if hashlib.sha256(response_bytes).hexdigest() != self.response_sha256:
            raise RelationGroundingError("captured response body does not match its SHA-256")
        try:
            response_document = json.loads(response_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RelationGroundingError("captured discovery response must be UTF-8 JSON") from exc
        if not isinstance(self.direction, Direction):
            object.__setattr__(self, "direction", Direction(self.direction))
        if not isinstance(self.completeness, CompletenessState):
            object.__setattr__(self, "completeness", CompletenessState(self.completeness))
        if self.status not in {"ok", "failed", "timeout", "unknown"}:
            raise RelationGroundingError("discovery status must be ok, failed, timeout, or unknown")
        for name in ("captured_row_count", "physical_attempts"):
            value = getattr(self, name)
            minimum = 0 if name == "captured_row_count" else 1
            if type(value) is not int or value < minimum:
                raise RelationGroundingError(f"{name} must be an integer >= {minimum}")
        if self.reported_row_count is not None and (
            type(self.reported_row_count) is not int or self.reported_row_count < 0
        ):
            raise RelationGroundingError("reported_row_count must be a non-negative integer or null")
        if self.reported_row_count is not None and self.reported_row_count < self.captured_row_count:
            raise RelationGroundingError("reported_row_count cannot be smaller than captured rows")
        if self.completeness == CompletenessState.COMPLETE:
            if self.status != "ok" or self.reported_row_count != self.captured_row_count:
                raise RelationGroundingError("complete discovery evidence needs a successful exact row count")
        if isinstance(self.candidate_relation_ids, (str, bytes)):
            raise RelationGroundingError("candidate_relation_ids must be a sequence")
        candidates = tuple(self.candidate_relation_ids)
        if any(not isinstance(item, str) or not item.strip() for item in candidates):
            raise RelationGroundingError("candidate relation IDs must be non-empty strings")
        if len(set(candidates)) != len(candidates):
            raise RelationGroundingError("candidate relation IDs must be unique within one query")
        response_candidates = set(_relation_ids_from_response(response_document))
        if set(candidates) != response_candidates:
            raise RelationGroundingError(
                "candidate relation IDs do not exactly match relation/predicate fields in captured response rows"
            )
        object.__setattr__(self, "candidate_relation_ids", candidates)

    @classmethod
    def capture(
        cls,
        *,
        query_id: str,
        topic_entity_id: str,
        path_context_sha256: str,
        direction: Direction,
        query_text: str,
        response_bytes: bytes,
        status: str,
        completeness: CompletenessState,
        captured_row_count: int,
        reported_row_count: int | None,
        physical_attempts: int,
        candidate_relation_ids: Sequence[str],
        kg_snapshot_id: str,
        kg_snapshot_sha256: str,
    ) -> "DiscoveryQueryEvidence":
        """Capture hashes alongside the relation IDs needed for offline replay."""
        if not isinstance(query_text, str) or not query_text.strip():
            raise RelationGroundingError("query_text must be non-empty")
        if not isinstance(response_bytes, bytes):
            raise RelationGroundingError("response_bytes must be raw bytes")
        return cls(
            query_id=query_id,
            topic_entity_id=topic_entity_id,
            path_context_sha256=path_context_sha256,
            direction=direction,
            query_text=query_text,
            query_sha256=hashlib.sha256(query_text.encode("utf-8")).hexdigest(),
            response_body_base64=base64.b64encode(response_bytes).decode("ascii"),
            response_sha256=hashlib.sha256(response_bytes).hexdigest(),
            status=status,
            completeness=completeness,
            captured_row_count=captured_row_count,
            reported_row_count=reported_row_count,
            physical_attempts=physical_attempts,
            candidate_relation_ids=tuple(candidate_relation_ids),
            kg_snapshot_id=kg_snapshot_id,
            kg_snapshot_sha256=kg_snapshot_sha256,
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "query_id": self.query_id,
            "topic_entity_id": self.topic_entity_id,
            "path_context_sha256": self.path_context_sha256,
            "direction": self.direction.value,
            "query_text": self.query_text,
            "query_sha256": self.query_sha256,
            "response_body_base64": self.response_body_base64,
            "response_sha256": self.response_sha256,
            "status": self.status,
            "completeness": self.completeness.value,
            "captured_row_count": self.captured_row_count,
            "reported_row_count": self.reported_row_count,
            "physical_attempts": self.physical_attempts,
            "candidate_relation_ids": list(self.candidate_relation_ids),
            "kg_snapshot_id": self.kg_snapshot_id,
            "kg_snapshot_sha256": self.kg_snapshot_sha256,
        }


@dataclass(frozen=True, slots=True)
class SelectedRelationEvidence:
    relation_id: str
    direction: Direction
    discovery_query_id: str
    selection_rank: int

    def __post_init__(self) -> None:
        _nonempty(self.relation_id, "selected relation_id")
        _nonempty(self.discovery_query_id, "discovery_query_id")
        if not isinstance(self.direction, Direction):
            object.__setattr__(self, "direction", Direction(self.direction))
        if type(self.selection_rank) is not int or self.selection_rank < 1:
            raise RelationGroundingError("selection_rank must be a positive integer")

    def to_dict(self) -> dict[str, object]:
        return {
            "relation_id": self.relation_id,
            "direction": self.direction.value,
            "discovery_query_id": self.discovery_query_id,
            "selection_rank": self.selection_rank,
        }


@dataclass(frozen=True, slots=True)
class SelectionEvidence:
    selector_id: str
    config_sha256: str
    input_sha256: str
    output_sha256: str
    response_sha256: str | None
    selected: tuple[SelectedRelationEvidence, ...]

    def __post_init__(self) -> None:
        _nonempty(self.selector_id, "selector_id")
        for name in ("config_sha256", "input_sha256", "output_sha256"):
            _check_sha(getattr(self, name), name)
        if self.response_sha256 is not None:
            _check_sha(self.response_sha256, "selection response_sha256")
        selected = tuple(self.selected)
        if any(not isinstance(item, SelectedRelationEvidence) for item in selected):
            raise RelationGroundingError("selected must contain SelectedRelationEvidence values")
        if [item.selection_rank for item in selected] != list(range(1, len(selected) + 1)):
            raise RelationGroundingError("selection ranks must be consecutive from one")
        object.__setattr__(self, "selected", selected)

    def to_dict(self) -> dict[str, object]:
        return {
            "selector_id": self.selector_id,
            "config_sha256": self.config_sha256,
            "input_sha256": self.input_sha256,
            "output_sha256": self.output_sha256,
            "response_sha256": self.response_sha256,
            "selected": [item.to_dict() for item in self.selected],
        }


@dataclass(frozen=True, slots=True)
class RelationDiscoveryArtifact:
    question_id: str
    question_input_sha256: str
    topic_entity_ids: tuple[str, ...]
    kg_snapshot_id: str
    kg_snapshot_sha256: str
    origin: str
    capture_run_id: str
    capture_code_sha256: str
    queries: tuple[DiscoveryQueryEvidence, ...]
    selection: SelectionEvidence
    artifact_sha256: str
    endpoint_url: str | None = None
    source_provenance_ref: str | None = None
    transport_security_mode: str | None = None
    tunnel_binding_sha256: str | None = None
    artifact_schema: str = DISCOVERY_ARTIFACT_SCHEMA

    def __post_init__(self) -> None:
        for name in ("question_id", "kg_snapshot_id", "capture_run_id"):
            _nonempty(getattr(self, name), name)
        for name in ("question_input_sha256", "kg_snapshot_sha256", "capture_code_sha256", "artifact_sha256"):
            _check_sha(getattr(self, name), name)
        if self.artifact_schema not in {DISCOVERY_ARTIFACT_SCHEMA, LEGACY_DISCOVERY_ARTIFACT_SCHEMA}:
            raise RelationGroundingError("unsupported relation discovery artifact schema")
        if self.origin not in {"captured_runtime", "mock_fixture"}:
            raise RelationGroundingError("origin must be captured_runtime or mock_fixture")
        if self.origin == "captured_runtime":
            _nonempty(self.endpoint_url, "endpoint_url")
            _nonempty(self.source_provenance_ref, "source_provenance_ref")
            endpoint = urlsplit(self.endpoint_url)
            common_invalid = (
                not endpoint.hostname or endpoint.username is not None or endpoint.password is not None
                or endpoint.query or endpoint.fragment
            )
            if endpoint.scheme == "https":
                if common_invalid or self.transport_security_mode not in {None, "https_tls"} or self.tunnel_binding_sha256 is not None:
                    raise RelationGroundingError("captured HTTPS endpoint transport metadata is invalid")
            elif (
                endpoint.scheme != "http"
                or common_invalid
                or self.artifact_schema != DISCOVERY_ARTIFACT_SCHEMA
                or self.transport_security_mode != "ssh_local_tunnel"
                or not isinstance(self.tunnel_binding_sha256, str)
                or not re.fullmatch(r"[0-9a-f]{64}", self.tunnel_binding_sha256)
            ):
                raise RelationGroundingError(
                    "captured HTTP endpoint requires v3 SSH-tunnel evidence and no URL credentials"
                )
        elif (
            (self.endpoint_url is not None and not isinstance(self.endpoint_url, str))
            or (self.source_provenance_ref is not None and not isinstance(self.source_provenance_ref, str))
        ):
            raise RelationGroundingError("mock endpoint and source provenance values must be text or null")
        if isinstance(self.topic_entity_ids, (str, bytes)):
            raise RelationGroundingError("topic_entity_ids must be a sequence")
        topics = tuple(self.topic_entity_ids)
        if not topics or any(not isinstance(item, str) or not item.strip() for item in topics):
            raise RelationGroundingError("topic_entity_ids must contain non-empty IDs")
        if len(set(topics)) != len(topics):
            raise RelationGroundingError("topic_entity_ids must be unique")
        object.__setattr__(self, "topic_entity_ids", topics)
        queries = tuple(self.queries)
        if not queries or any(not isinstance(item, DiscoveryQueryEvidence) for item in queries):
            raise RelationGroundingError("artifact requires discovery query evidence")
        query_ids = [item.query_id for item in queries]
        if len(set(query_ids)) != len(query_ids):
            raise RelationGroundingError("discovery query IDs must be unique")
        if any(item.topic_entity_id not in topics for item in queries):
            raise RelationGroundingError("discovery query topic is not in this question input")
        if any(
            item.kg_snapshot_id != self.kg_snapshot_id
            or item.kg_snapshot_sha256 != self.kg_snapshot_sha256
            for item in queries
        ):
            raise RelationGroundingError("query evidence mixes KG snapshots")
        if not isinstance(self.selection, SelectionEvidence):
            raise RelationGroundingError("selection must be SelectionEvidence")
        object.__setattr__(self, "queries", queries)
        self._validate_evidence_hashes()

    @property
    def complete(self) -> bool:
        directions_by_topic = {
            topic: {query.direction for query in self.queries if query.topic_entity_id == topic}
            for topic in self.topic_entity_ids
        }
        return all(
            query.status == "ok" and query.completeness == CompletenessState.COMPLETE
            for query in self.queries
        ) and all(
            directions == {Direction.FORWARD, Direction.REVERSE}
            for directions in directions_by_topic.values()
        )

    def _selection_input_payload(self) -> dict[str, object]:
        return {
            "question_input_sha256": self.question_input_sha256,
            "queries": [query.to_dict() for query in sorted(self.queries, key=lambda item: item.query_id)],
        }

    def _selection_output_payload(self) -> list[dict[str, object]]:
        return [item.to_dict() for item in self.selection.selected]

    def _artifact_payload(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "schema": self.artifact_schema,
            "question_id": self.question_id,
            "question_input_sha256": self.question_input_sha256,
            "topic_entity_ids": list(self.topic_entity_ids),
            "kg_snapshot_id": self.kg_snapshot_id,
            "kg_snapshot_sha256": self.kg_snapshot_sha256,
            "origin": self.origin,
            "capture_run_id": self.capture_run_id,
            "capture_code_sha256": self.capture_code_sha256,
            "endpoint_url": self.endpoint_url,
            "source_provenance_ref": self.source_provenance_ref,
            "queries": [item.to_dict() for item in self.queries],
            "selection": self.selection.to_dict(),
        }
        if self.artifact_schema == DISCOVERY_ARTIFACT_SCHEMA:
            payload["transport_security_mode"] = self.transport_security_mode
            payload["tunnel_binding_sha256"] = self.tunnel_binding_sha256
        return payload

    def _validate_evidence_hashes(self) -> None:
        if self.selection.input_sha256 != _sha256(self._selection_input_payload()):
            raise RelationGroundingError("selection input hash does not match captured discovery evidence")
        if self.selection.output_sha256 != _sha256(self._selection_output_payload()):
            raise RelationGroundingError("selection output hash does not match selected relations")
        if self.artifact_sha256 != _sha256(self._artifact_payload()):
            raise RelationGroundingError("relation discovery artifact hash mismatch")

    def selected_relations_are_verified(self) -> bool:
        query_by_id = {query.query_id: query for query in self.queries}
        if not self.complete or not self.selection.selected:
            return False
        for selected in self.selection.selected:
            query = query_by_id.get(selected.discovery_query_id)
            if query is None or query.direction != selected.direction:
                return False
            if selected.relation_id not in query.candidate_relation_ids:
                return False
        return True

    def to_dict(self) -> dict[str, object]:
        return {**self._artifact_payload(), "artifact_sha256": self.artifact_sha256}

    @classmethod
    def from_dict(cls, raw: object) -> "RelationDiscoveryArtifact":
        if not isinstance(raw, Mapping):
            raise RelationGroundingError("relation discovery artifact must be an object")
        expected = {
            "schema", "question_id", "question_input_sha256", "topic_entity_ids",
            "kg_snapshot_id", "kg_snapshot_sha256", "origin", "capture_run_id",
            "capture_code_sha256", "endpoint_url", "source_provenance_ref",
            "queries", "selection", "artifact_sha256",
        }
        schema = raw.get("schema")
        if schema == DISCOVERY_ARTIFACT_SCHEMA:
            expected.update({"transport_security_mode", "tunnel_binding_sha256"})
        elif schema != LEGACY_DISCOVERY_ARTIFACT_SCHEMA:
            raise RelationGroundingError("unsupported relation discovery artifact schema")
        if set(raw) != expected:
            raise RelationGroundingError("relation discovery artifact fields do not match schema")
        if not isinstance(raw["topic_entity_ids"], list) or not isinstance(raw["queries"], list):
            raise RelationGroundingError("topic_entity_ids and queries must be arrays")
        query_fields = {
            "query_id", "topic_entity_id", "path_context_sha256", "direction", "query_text",
            "query_sha256", "response_body_base64", "response_sha256", "status", "completeness", "captured_row_count",
            "reported_row_count", "physical_attempts", "candidate_relation_ids",
            "kg_snapshot_id", "kg_snapshot_sha256",
        }
        queries: list[DiscoveryQueryEvidence] = []
        for index, query in enumerate(raw["queries"]):
            if not isinstance(query, Mapping) or set(query) != query_fields:
                raise RelationGroundingError(f"discovery query {index} fields do not match schema")
            if not isinstance(query["candidate_relation_ids"], list):
                raise RelationGroundingError("candidate_relation_ids must be an array")
            try:
                queries.append(DiscoveryQueryEvidence(
                    query_id=query["query_id"],
                    topic_entity_id=query["topic_entity_id"],
                    path_context_sha256=query["path_context_sha256"],
                    direction=Direction(query["direction"]),
                    query_text=query["query_text"],
                    query_sha256=query["query_sha256"],
                    response_body_base64=query["response_body_base64"],
                    response_sha256=query["response_sha256"],
                    status=query["status"],
                    completeness=CompletenessState(query["completeness"]),
                    captured_row_count=query["captured_row_count"],
                    reported_row_count=query["reported_row_count"],
                    physical_attempts=query["physical_attempts"],
                    candidate_relation_ids=tuple(query["candidate_relation_ids"]),
                    kg_snapshot_id=query["kg_snapshot_id"],
                    kg_snapshot_sha256=query["kg_snapshot_sha256"],
                ))
            except (TypeError, ValueError) as exc:
                if isinstance(exc, RelationGroundingError):
                    raise
                raise RelationGroundingError(f"invalid discovery query {index}") from exc
        selection_raw = raw["selection"]
        selection_fields = {
            "selector_id", "config_sha256", "input_sha256", "output_sha256",
            "response_sha256", "selected",
        }
        if not isinstance(selection_raw, Mapping) or set(selection_raw) != selection_fields:
            raise RelationGroundingError("selection evidence fields do not match schema")
        if not isinstance(selection_raw["selected"], list):
            raise RelationGroundingError("selection.selected must be an array")
        selected: list[SelectedRelationEvidence] = []
        selected_fields = {"relation_id", "direction", "discovery_query_id", "selection_rank"}
        for index, item in enumerate(selection_raw["selected"]):
            if not isinstance(item, Mapping) or set(item) != selected_fields:
                raise RelationGroundingError(f"selected relation {index} fields do not match schema")
            try:
                selected.append(SelectedRelationEvidence(
                    relation_id=item["relation_id"],
                    direction=Direction(item["direction"]),
                    discovery_query_id=item["discovery_query_id"],
                    selection_rank=item["selection_rank"],
                ))
            except (TypeError, ValueError) as exc:
                if isinstance(exc, RelationGroundingError):
                    raise
                raise RelationGroundingError(f"invalid selected relation {index}") from exc
        try:
            selection = SelectionEvidence(
                selector_id=selection_raw["selector_id"],
                config_sha256=selection_raw["config_sha256"],
                input_sha256=selection_raw["input_sha256"],
                output_sha256=selection_raw["output_sha256"],
                response_sha256=selection_raw["response_sha256"],
                selected=tuple(selected),
            )
            return cls(
                question_id=raw["question_id"],
                question_input_sha256=raw["question_input_sha256"],
                topic_entity_ids=tuple(raw["topic_entity_ids"]),
                kg_snapshot_id=raw["kg_snapshot_id"],
                kg_snapshot_sha256=raw["kg_snapshot_sha256"],
                origin=raw["origin"],
                capture_run_id=raw["capture_run_id"],
                capture_code_sha256=raw["capture_code_sha256"],
                endpoint_url=raw["endpoint_url"],
                source_provenance_ref=raw["source_provenance_ref"],
                transport_security_mode=raw.get("transport_security_mode"),
                tunnel_binding_sha256=raw.get("tunnel_binding_sha256"),
                artifact_schema=schema,
                queries=tuple(queries),
                selection=selection,
                artifact_sha256=raw["artifact_sha256"],
            )
        except (TypeError, ValueError) as exc:
            if isinstance(exc, RelationGroundingError):
                raise
            raise RelationGroundingError("invalid relation discovery artifact") from exc


def create_relation_discovery_artifact(
    *,
    question_input: "GoldFreePlanInput",
    kg_snapshot_id: str,
    kg_snapshot_sha256: str,
    origin: str,
    capture_run_id: str,
    capture_code_sha256: str,
    endpoint_url: str | None = None,
    source_provenance_ref: str | None = None,
    transport_security_mode: str | None = None,
    tunnel_binding_sha256: str | None = None,
    queries: Sequence[DiscoveryQueryEvidence],
    selected: Sequence[SelectedRelationEvidence],
    selector_id: str,
    selection_config_sha256: str,
    selection_response_sha256: str | None = None,
) -> RelationDiscoveryArtifact:
    """Build a deterministic artifact from CoR head/tail candidate results.

    Runtime captures must include their exact endpoint and source provenance.
    Plain HTTP is accepted only as v3 evidence bound to a managed SSH tunnel.
    """
    input_hash = gold_free_input_sha256(question_input)
    if origin == "captured_runtime" and endpoint_url is not None and transport_security_mode is None:
        if urlsplit(endpoint_url).scheme == "https":
            transport_security_mode = "https_tls"
    query_tuple = tuple(queries)
    selected_tuple = tuple(selected)
    query_payload = {
        "question_input_sha256": input_hash,
        "queries": [query.to_dict() for query in sorted(query_tuple, key=lambda item: item.query_id)],
    }
    selection_output = [item.to_dict() for item in selected_tuple]
    selection = SelectionEvidence(
        selector_id=selector_id,
        config_sha256=selection_config_sha256,
        input_sha256=_sha256(query_payload),
        output_sha256=_sha256(selection_output),
        response_sha256=selection_response_sha256,
        selected=selected_tuple,
    )
    payload: dict[str, object] = {
        "schema": DISCOVERY_ARTIFACT_SCHEMA,
        "question_id": question_input.question_id,
        "question_input_sha256": input_hash,
        "topic_entity_ids": list(question_input.topic_entity_ids),
        "kg_snapshot_id": kg_snapshot_id,
        "kg_snapshot_sha256": kg_snapshot_sha256,
        "origin": origin,
        "capture_run_id": capture_run_id,
        "capture_code_sha256": capture_code_sha256,
        "endpoint_url": endpoint_url,
        "source_provenance_ref": source_provenance_ref,
        "queries": [query.to_dict() for query in query_tuple],
        "selection": selection.to_dict(),
    }
    payload["transport_security_mode"] = transport_security_mode
    payload["tunnel_binding_sha256"] = tunnel_binding_sha256
    return RelationDiscoveryArtifact(
        question_id=question_input.question_id,
        question_input_sha256=input_hash,
        topic_entity_ids=tuple(question_input.topic_entity_ids),
        kg_snapshot_id=kg_snapshot_id,
        kg_snapshot_sha256=kg_snapshot_sha256,
        origin=origin,
        capture_run_id=capture_run_id,
        capture_code_sha256=capture_code_sha256,
        endpoint_url=endpoint_url,
        source_provenance_ref=source_provenance_ref,
        transport_security_mode=transport_security_mode,
        tunnel_binding_sha256=tunnel_binding_sha256,
        artifact_schema=DISCOVERY_ARTIFACT_SCHEMA,
        queries=query_tuple,
        selection=selection,
        artifact_sha256=_sha256(payload),
    )


def replay_candidates(artifact: RelationDiscoveryArtifact | Mapping[str, object], query_id: str) -> tuple[str, ...]:
    """Return pinned candidate IDs for a captured query, with no network access."""
    parsed = artifact if isinstance(artifact, RelationDiscoveryArtifact) else RelationDiscoveryArtifact.from_dict(artifact)
    _nonempty(query_id, "query_id")
    for query in parsed.queries:
        if query.query_id == query_id:
            return query.candidate_relation_ids
    raise RelationGroundingError("query_id is not present in relation discovery artifact")


def _relation_atoms(node: PlanNode) -> tuple[RelationAtom, ...]:
    if isinstance(node, RelationAtom):
        return (node,)
    if isinstance(node, And):
        return (*_relation_atoms(node.left), *_relation_atoms(node.right))
    if isinstance(node, Or):
        return tuple(atom for arm in node.arms for atom in _relation_atoms(arm))
    child = getattr(node, "input", None)
    if child is not None:
        return _relation_atoms(child)
    raise RelationGroundingError(f"unsupported plan node for grounding: {type(node).__name__}")


@dataclass(frozen=True, slots=True)
class GroundedPlanOutcome:
    status: GroundingStatus
    reason_code: str | None
    plan: RelationalPlan | None
    artifact_sha256: str | None
    plan_sha256: str | None
    atom_evidence: tuple[Mapping[str, object], ...] = ()
    question_id: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "schema": GROUNDED_PLAN_RECORD_SCHEMA,
            "grounding_status": self.status.value,
            "reason_code": self.reason_code,
            "artifact_sha256": self.artifact_sha256,
            "plan_sha256": self.plan_sha256,
            "question_id": self.question_id,
            "plan": self.plan.to_dict() if self.plan is not None else None,
            "atom_evidence": [dict(item) for item in self.atom_evidence],
        }


def compile_grounded_plan(
    question_input: "GoldFreePlanInput",
    artifact_record: object | None,
    builder: Callable[["GoldFreePlanInput", RelationDiscoveryArtifact], RelationalPlan],
    *,
    capture_verifier: Callable[[RelationDiscoveryArtifact], bool] | None = None,
    selection_verifier: Callable[[RelationDiscoveryArtifact], bool] | None = None,
) -> GroundedPlanOutcome:
    """Compile a plan only when every predicate/direction is selection-backed.

    Missing, incomplete, mismatched, or non-member evidence returns
    ``UNGROUNDED`` without invoking the builder. Runtime-origin artifacts also
    need trusted capture and semantic-selection verifiers; self-asserted origin
    fields and hashes alone never produce ``REAL_GROUNDED``. A builder
    exception is distinguished as ``BUILD_FAILED``. Mock evidence produces
    ``MOCK_GROUNDED`` only.
    """
    def ungrounded(reason: str, artifact_hash: str | None = None) -> GroundedPlanOutcome:
        return GroundedPlanOutcome(
            GroundingStatus.UNGROUNDED, reason, None, artifact_hash, None,
            question_id=question_input.question_id,
        )

    if artifact_record is None:
        return ungrounded("DISCOVERY_ARTIFACT_MISSING")
    try:
        artifact = (
            artifact_record
            if isinstance(artifact_record, RelationDiscoveryArtifact)
            else RelationDiscoveryArtifact.from_dict(artifact_record)
        )
    except (RelationGroundingError, TypeError, ValueError):
        return ungrounded("DISCOVERY_ARTIFACT_INVALID")
    if (
        artifact.question_id != question_input.question_id
        or artifact.question_input_sha256 != gold_free_input_sha256(question_input)
        or artifact.topic_entity_ids != tuple(question_input.topic_entity_ids)
    ):
        return ungrounded("DISCOVERY_INPUT_MISMATCH", artifact.artifact_sha256)
    if not artifact.complete:
        return ungrounded("DISCOVERY_INCOMPLETE", artifact.artifact_sha256)
    if not artifact.selected_relations_are_verified():
        return ungrounded("SELECTED_RELATION_UNVERIFIED", artifact.artifact_sha256)
    if artifact.origin == "captured_runtime":
        if not callable(capture_verifier):
            return ungrounded("CAPTURE_PROVENANCE_UNVERIFIED", artifact.artifact_sha256)
        if not callable(selection_verifier):
            return ungrounded("SELECTION_DECISION_UNVERIFIED", artifact.artifact_sha256)
        try:
            capture_is_trusted = capture_verifier(artifact)
        except Exception:
            capture_is_trusted = False
        if capture_is_trusted is not True:
            return ungrounded("CAPTURE_PROVENANCE_UNVERIFIED", artifact.artifact_sha256)
        try:
            selection_is_trusted = selection_verifier(artifact)
        except Exception:
            selection_is_trusted = False
        if selection_is_trusted is not True:
            return ungrounded("SELECTION_DECISION_UNVERIFIED", artifact.artifact_sha256)

    try:
        plan = builder(question_input, artifact)
    except Exception as exc:
        return GroundedPlanOutcome(
            GroundingStatus.BUILD_FAILED,
            f"PLAN_BUILDER_{type(exc).__name__.upper()}",
            None,
            artifact.artifact_sha256,
            None,
            question_id=question_input.question_id,
        )
    if not isinstance(plan, RelationalPlan):
        return GroundedPlanOutcome(
            GroundingStatus.BUILD_FAILED,
            "PLAN_BUILDER_RETURNED_INVALID_PLAN",
            None,
            artifact.artifact_sha256,
            None,
            question_id=question_input.question_id,
        )

    selected = {
        (item.relation_id, item.direction): item
        for item in artifact.selection.selected
    }
    query_by_id = {item.query_id: item for item in artifact.queries}
    evidence: list[Mapping[str, object]] = []
    for atom in _relation_atoms(plan.root):
        selected_item = selected.get((atom.relation_id, atom.direction))
        if selected_item is None:
            return ungrounded("PLAN_USES_UNSELECTED_RELATION", artifact.artifact_sha256)
        query = query_by_id[selected_item.discovery_query_id]
        evidence.append({
            "atom_key": relation_atom_key(atom),
            "relation_id": atom.relation_id,
            "direction": atom.direction.value,
            "discovery_query_id": query.query_id,
            "topic_entity_id": query.topic_entity_id,
            "path_context_sha256": query.path_context_sha256,
            "query_sha256": query.query_sha256,
            "response_sha256": query.response_sha256,
            "discovery_status": query.status,
            "discovery_completeness": query.completeness.value,
            "captured_row_count": query.captured_row_count,
            "reported_row_count": query.reported_row_count,
            "physical_attempts": query.physical_attempts,
            "kg_snapshot_id": query.kg_snapshot_id,
            "kg_snapshot_sha256": query.kg_snapshot_sha256,
            "selection_rank": selected_item.selection_rank,
            "selector_id": artifact.selection.selector_id,
            "selection_config_sha256": artifact.selection.config_sha256,
            "selection_input_sha256": artifact.selection.input_sha256,
            "selection_output_sha256": artifact.selection.output_sha256,
            "selection_response_sha256": artifact.selection.response_sha256,
        })
    status = (
        GroundingStatus.MOCK_GROUNDED
        if artifact.origin == "mock_fixture"
        else GroundingStatus.REAL_GROUNDED
    )
    return GroundedPlanOutcome(
        status=status,
        reason_code=None,
        plan=plan,
        artifact_sha256=artifact.artifact_sha256,
        plan_sha256=plan.sha256,
        atom_evidence=tuple(evidence),
        question_id=question_input.question_id,
    )
