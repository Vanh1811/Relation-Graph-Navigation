"""Fail-closed semantic-selection boundary for gold-free typed plans.

This module does not guess relation meaning from predicate strings. A caller
supplies a reviewed, question-bound typed conjunction and an auditable decision
record; the boundary verifies its structure, bindings, types, and membership in
captured discovery candidates. Real evidence additionally needs trusted capture
and review verifiers. Offline fixtures can only be MOCK_GROUNDED.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING

from evaluation.relation_grounding import (
    GroundedPlanOutcome,
    GroundingStatus,
    RelationDiscoveryArtifact,
    RelationGroundingError,
    SelectedRelationEvidence,
    compile_grounded_plan,
    gold_free_input_sha256,
)
from relational.bindings import BindingValue, ValueKind
from relational.plan import And, Direction, PlanNode, RelationAtom, RelationalPlan, Variable

if TYPE_CHECKING:
    from evaluation.plan_generation import GoldFreePlanInput


SELECTION_DECISION_SCHEMA = "cwq50.reviewed-selection-decision.v1"


class SelectionDecisionError(ValueError):
    """A reviewed relation-selection record is malformed or unsupported."""


def _canonical(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _sha256(value: object) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _require_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SelectionDecisionError(f"{field} must be non-empty text")
    return value


def _require_sha(value: object, field: str) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise SelectionDecisionError(f"{field} must be a lowercase SHA-256 digest")
    return value


@dataclass(frozen=True, slots=True)
class ReviewedSelectionDecision:
    """A pinned semantic decision that proposes a typed conjunction.

    The record is evidence of what was reviewed, not proof that the reviewer or
    a future model is trustworthy. Real runs must supply a verifier tied to an
    approved review record or signed model response.
    """

    question_id: str
    question_input_sha256: str
    question_structure: str
    question_evidence: str
    rationale: str
    decision_id: str
    reviewer_id: str
    review_record_sha256: str
    plan: RelationalPlan
    selected_relations: tuple[SelectedRelationEvidence, ...]
    decision_sha256: str

    def __post_init__(self) -> None:
        for field in ("question_id", "question_structure", "question_evidence", "rationale", "decision_id", "reviewer_id"):
            _require_text(getattr(self, field), field)
        if self.question_structure != "conjunction":
            raise SelectionDecisionError("unsupported question structure: only conjunction is enabled")
        for field in ("question_input_sha256", "review_record_sha256", "decision_sha256"):
            _require_sha(getattr(self, field), field)
        if not isinstance(self.plan, RelationalPlan):
            raise SelectionDecisionError("plan must be a typed RelationalPlan")
        selected = tuple(self.selected_relations)
        if not selected or any(not isinstance(item, SelectedRelationEvidence) for item in selected):
            raise SelectionDecisionError("selected_relations must contain reviewed candidate references")
        if [item.selection_rank for item in selected] != list(range(1, len(selected) + 1)):
            raise SelectionDecisionError("selection ranks must be consecutive from one")
        object.__setattr__(self, "selected_relations", selected)
        if self.decision_sha256 != _sha256(self._payload()):
            raise SelectionDecisionError("selection decision SHA-256 mismatch")

    def _payload(self) -> dict[str, object]:
        return {
            "schema": SELECTION_DECISION_SCHEMA,
            "question_id": self.question_id,
            "question_input_sha256": self.question_input_sha256,
            "question_structure": self.question_structure,
            "question_evidence": self.question_evidence,
            "rationale": self.rationale,
            "decision_id": self.decision_id,
            "reviewer_id": self.reviewer_id,
            "review_record_sha256": self.review_record_sha256,
            "plan": self.plan.to_dict(),
            "selected_relations": [item.to_dict() for item in self.selected_relations],
        }

    def to_dict(self) -> dict[str, object]:
        return {**self._payload(), "decision_sha256": self.decision_sha256}

    @classmethod
    def from_dict(cls, raw: object) -> "ReviewedSelectionDecision":
        expected = {
            "schema", "question_id", "question_input_sha256", "question_structure",
            "question_evidence", "rationale", "decision_id", "reviewer_id",
            "review_record_sha256", "plan", "selected_relations", "decision_sha256",
        }
        if not isinstance(raw, Mapping) or set(raw) != expected:
            raise SelectionDecisionError("selection decision fields do not match the pinned schema")
        if raw["schema"] != SELECTION_DECISION_SCHEMA or not isinstance(raw["selected_relations"], list):
            raise SelectionDecisionError("unsupported selection decision schema or selected_relations value")
        selected: list[SelectedRelationEvidence] = []
        selected_fields = {"relation_id", "direction", "discovery_query_id", "selection_rank"}
        for item in raw["selected_relations"]:
            if not isinstance(item, Mapping) or set(item) != selected_fields:
                raise SelectionDecisionError("selected relation record fields are invalid")
            try:
                selected.append(SelectedRelationEvidence(
                    relation_id=item["relation_id"],
                    direction=Direction(item["direction"]),
                    discovery_query_id=item["discovery_query_id"],
                    selection_rank=item["selection_rank"],
                ))
            except (TypeError, ValueError) as exc:
                raise SelectionDecisionError("selected relation record is invalid") from exc
        try:
            plan = RelationalPlan.from_dict(raw["plan"])
        except (TypeError, ValueError) as exc:
            raise SelectionDecisionError("selection decision typed plan is invalid") from exc
        return cls(
            question_id=raw["question_id"],
            question_input_sha256=raw["question_input_sha256"],
            question_structure=raw["question_structure"],
            question_evidence=raw["question_evidence"],
            rationale=raw["rationale"],
            decision_id=raw["decision_id"],
            reviewer_id=raw["reviewer_id"],
            review_record_sha256=raw["review_record_sha256"],
            plan=plan,
            selected_relations=tuple(selected),
            decision_sha256=raw["decision_sha256"],
        )


def create_reviewed_selection_decision(
    *,
    question_input: "GoldFreePlanInput",
    question_structure: str,
    question_evidence: str,
    rationale: str,
    decision_id: str,
    reviewer_id: str,
    review_record_sha256: str,
    plan: RelationalPlan,
    selected_relations: Sequence[SelectedRelationEvidence],
) -> ReviewedSelectionDecision:
    """Create canonical decision bytes; this function performs no inference."""
    from evaluation.plan_generation import GoldFreePlanInput
    if not isinstance(question_input, GoldFreePlanInput):
        raise SelectionDecisionError("selection decisions accept GoldFreePlanInput only")
    payload = {
        "schema": SELECTION_DECISION_SCHEMA,
        "question_id": question_input.question_id,
        "question_input_sha256": gold_free_input_sha256(question_input),
        "question_structure": question_structure,
        "question_evidence": question_evidence,
        "rationale": rationale,
        "decision_id": decision_id,
        "reviewer_id": reviewer_id,
        "review_record_sha256": review_record_sha256,
        "plan": plan.to_dict(),
        "selected_relations": [item.to_dict() for item in selected_relations],
    }
    return ReviewedSelectionDecision(
        question_id=question_input.question_id,
        question_input_sha256=gold_free_input_sha256(question_input),
        question_structure=question_structure,
        question_evidence=question_evidence,
        rationale=rationale,
        decision_id=decision_id,
        reviewer_id=reviewer_id,
        review_record_sha256=review_record_sha256,
        plan=plan,
        selected_relations=tuple(selected_relations),
        decision_sha256=_sha256(payload),
    )


def _conjunction_atoms(node: PlanNode) -> tuple[RelationAtom, ...]:
    if isinstance(node, RelationAtom):
        return (node,)
    if isinstance(node, And):
        return (*_conjunction_atoms(node.left), *_conjunction_atoms(node.right))
    raise SelectionDecisionError("unsupported question structure: only typed relation conjunctions are enabled")


def _term_node(term: Variable | BindingValue, topic_ids: set[str]) -> str:
    if isinstance(term, Variable):
        return f"var:{term.name}"
    if term.kind != ValueKind.URI or term.value not in topic_ids:
        raise SelectionDecisionError("relation conjunction constants must be declared gold-free topic entity IDs")
    return f"topic:{term.value}"


def _validate_plan_bindings(
    plan: RelationalPlan,
    atoms: tuple[RelationAtom, ...],
    topic_entity_ids: Sequence[str],
) -> None:
    variables = plan.variables
    if plan.answer.name not in variables:
        raise SelectionDecisionError("typed plan answer variable is not bound")
    answer = variables[plan.answer.name]
    if answer.expected_kind not in (None, ValueKind.URI):
        raise SelectionDecisionError("CWQ entity answer variable must retain URI type")
    topics = set(topic_entity_ids)
    edges: dict[str, set[str]] = {}
    seen_topics: set[str] = set()
    for atom in atoms:
        left = _term_node(atom.left, topics)
        right = _term_node(atom.right, topics)
        if left.startswith("topic:"):
            seen_topics.add(left.removeprefix("topic:"))
        if right.startswith("topic:"):
            seen_topics.add(right.removeprefix("topic:"))
        edges.setdefault(left, set()).add(right)
        edges.setdefault(right, set()).add(left)
    if seen_topics != topics:
        raise SelectionDecisionError("typed conjunction must bind every declared topic entity")
    starts = {f"topic:{item}" for item in topics}
    reached = set(starts)
    pending = list(starts)
    while pending:
        current = pending.pop()
        for neighbour in edges.get(current, ()):
            if neighbour not in reached:
                reached.add(neighbour)
                pending.append(neighbour)
    if any(f"var:{name}" not in reached for name in variables):
        raise SelectionDecisionError("typed variables must connect to a declared topic entity")
    if f"var:{plan.answer.name}" not in reached:
        raise SelectionDecisionError("answer variable is disconnected from the topic entities")


def select_and_build_grounded_plan(
    *,
    question_input: "GoldFreePlanInput",
    discovery_artifact: object | None,
    decision: ReviewedSelectionDecision | None,
    capture_verifier: Callable[[RelationDiscoveryArtifact], bool] | None = None,
    decision_verifier: Callable[[ReviewedSelectionDecision, RelationDiscoveryArtifact], bool] | None = None,
) -> GroundedPlanOutcome:
    """Verify a reviewed selection and emit a grounded typed conjunction.

    There is intentionally no lexical predicate guesser. Missing or
    unverifiable semantic decisions abstain. Runtime-origin evidence requires
    both independent verifiers before it can be REAL_GROUNDED.
    """

    def abstain(reason: str, artifact_hash: str | None = None) -> GroundedPlanOutcome:
        return GroundedPlanOutcome(
            GroundingStatus.UNGROUNDED, reason, None, artifact_hash, None,
            question_id=question_input.question_id,
        )

    from evaluation.plan_generation import GoldFreePlanInput
    if not isinstance(question_input, GoldFreePlanInput):
        return abstain("GOLD_FREE_INPUT_REQUIRED")
    if decision is None:
        return abstain("SELECTION_DECISION_MISSING")
    try:
        artifact = (
            discovery_artifact
            if isinstance(discovery_artifact, RelationDiscoveryArtifact)
            else RelationDiscoveryArtifact.from_dict(discovery_artifact)
        )
    except (RelationGroundingError, TypeError, ValueError):
        return abstain("DISCOVERY_ARTIFACT_INVALID")
    if (
        decision.question_id != question_input.question_id
        or decision.question_input_sha256 != gold_free_input_sha256(question_input)
        or artifact.question_id != question_input.question_id
        or artifact.question_input_sha256 != gold_free_input_sha256(question_input)
        or artifact.topic_entity_ids != tuple(question_input.topic_entity_ids)
    ):
        return abstain("SELECTION_INPUT_MISMATCH", artifact.artifact_sha256)
    if decision.question_evidence not in question_input.question_text:
        return abstain("QUESTION_EVIDENCE_NOT_FOUND", artifact.artifact_sha256)
    if not artifact.complete:
        return abstain("DISCOVERY_INCOMPLETE", artifact.artifact_sha256)
    if not artifact.selected_relations_are_verified():
        return abstain("SELECTED_RELATION_UNVERIFIED", artifact.artifact_sha256)

    try:
        atoms = _conjunction_atoms(decision.plan.root)
        if not atoms:
            return abstain("PLAN_HAS_NO_RELATION_ATOMS", artifact.artifact_sha256)
        _validate_plan_bindings(decision.plan, atoms, question_input.topic_entity_ids)
    except (SelectionDecisionError, ValueError):
        return abstain("UNSUPPORTED_OR_INVALID_TYPED_PLAN", artifact.artifact_sha256)

    artifact_refs = {
        (item.relation_id, item.direction, item.discovery_query_id)
        for item in artifact.selection.selected
    }
    decision_refs = {
        (item.relation_id, item.direction, item.discovery_query_id)
        for item in decision.selected_relations
    }
    if not decision_refs <= artifact_refs:
        return abstain("SELECTION_NOT_BACKED_BY_ARTIFACT", artifact.artifact_sha256)
    if len(decision.selected_relations) != len(atoms):
        return abstain("SELECTION_ATOM_COUNT_MISMATCH", artifact.artifact_sha256)
    for atom in atoms:
        if not any(
            item.relation_id == atom.relation_id and item.direction == atom.direction
            for item in decision.selected_relations
        ):
            return abstain("PLAN_USES_UNSELECTED_RELATION", artifact.artifact_sha256)

    real_origin = artifact.origin == "captured_runtime"
    def verify_selection(parsed: RelationDiscoveryArtifact) -> bool:
        if decision_verifier is None:
            return False
        return decision_verifier(decision, parsed) is True

    result = compile_grounded_plan(
        question_input,
        artifact,
        lambda _question, _artifact: decision.plan,
        capture_verifier=capture_verifier,
        selection_verifier=verify_selection if real_origin else None,
    )
    if result.plan is None:
        return result
    decision_evidence = {
        "selection_decision_id": decision.decision_id,
        "selection_decision_sha256": decision.decision_sha256,
        "reviewer_id": decision.reviewer_id,
        "review_record_sha256": decision.review_record_sha256,
        "question_evidence": decision.question_evidence,
        "selection_rationale": decision.rationale,
    }
    return GroundedPlanOutcome(
        status=result.status,
        reason_code=result.reason_code,
        plan=result.plan,
        artifact_sha256=result.artifact_sha256,
        plan_sha256=result.plan_sha256,
        atom_evidence=tuple({**dict(item), **decision_evidence} for item in result.atom_evidence),
        question_id=question_input.question_id,
    )
