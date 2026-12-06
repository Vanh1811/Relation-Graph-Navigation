"""Gold-free interface for deterministic typed-plan builders.

This module accepts only the frozen question text and topic entity IDs. It has
no model, network, graph, scorer, or gold-data integration. A caller supplies a
local builder and pins its source, configuration, and commit fingerprints.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
from collections.abc import Mapping
from typing import TYPE_CHECKING, Callable

from evaluation import cwq50_harness as harness
from relational.plan import RelationalPlan, Variable

if TYPE_CHECKING:
    from evaluation.relation_grounding import GroundedPlanOutcome, RelationDiscoveryArtifact


GENERATION_RECEIPT_SCHEMA = "cwq50.gold-free-plan-generation.v1"


@dataclass(frozen=True, slots=True)
class GoldFreePlanInput:
    """The entire question-level value visible to a plan builder."""

    question_id: str
    question_text: str
    topic_entity_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.question_id, str) or not self.question_id.strip():
            raise harness.FrozenCohortError("gold-free plan input needs a question_id")
        if not isinstance(self.question_text, str) or not self.question_text.strip():
            raise harness.FrozenCohortError("gold-free plan input needs question_text")
        if isinstance(self.topic_entity_ids, (str, bytes)):
            raise harness.FrozenCohortError("topic_entity_ids must be a sequence of IDs")
        try:
            topic_ids = tuple(self.topic_entity_ids)
        except TypeError as exc:
            raise harness.FrozenCohortError("topic_entity_ids must be a sequence of IDs") from exc
        if any(not isinstance(topic_id, str) or not topic_id.strip() for topic_id in topic_ids):
            raise harness.FrozenCohortError("topic_entity_ids must contain non-empty strings")
        object.__setattr__(self, "topic_entity_ids", topic_ids)

    @classmethod
    def from_record(cls, record: Mapping[str, object]) -> "GoldFreePlanInput":
        """Build the strict, gold-free value from one projection record."""
        expected_keys = {"schema", "question_id", "question_text", "topic_entity_ids"}
        if not isinstance(record, Mapping) or set(record) != expected_keys:
            raise harness.FrozenCohortError(
                "gold-free plan input fields must be exactly schema, question_id, question_text, and topic_entity_ids"
            )
        if record["schema"] != harness.PLAN_INPUT_SCHEMA:
            raise harness.FrozenCohortError("gold-free plan input schema is unsupported")
        topics = record["topic_entity_ids"]
        if not isinstance(topics, (list, tuple)):
            raise harness.FrozenCohortError("topic_entity_ids must be an array")
        return cls(
            question_id=record["question_id"],
            question_text=record["question_text"],
            topic_entity_ids=tuple(topics),
        )


@dataclass(frozen=True, slots=True)
class PlanGenerationBundle:
    """Canonical plan-set bytes and the fingerprints needed to reproduce them."""

    plan_set_bytes: bytes
    plan_set_sha256: str
    receipt_bytes: bytes
    receipt_sha256: str


PlanBuilder = Callable[[GoldFreePlanInput], RelationalPlan]
GroundedPlanBuilder = Callable[[GoldFreePlanInput, "RelationDiscoveryArtifact"], RelationalPlan]


def generate_grounded_plan(
    *,
    input_record: Mapping[str, object],
    discovery_artifact: object | None,
    builder: GroundedPlanBuilder,
    capture_verifier: Callable[["RelationDiscoveryArtifact"], bool] | None = None,
    selection_verifier: Callable[["RelationDiscoveryArtifact"], bool] | None = None,
) -> "GroundedPlanOutcome":
    """Pass one strict gold-free input and verified CoR evidence to a builder.

    This bridge deliberately lives beside ``generate_typed_plan_set`` so
    callers cannot bypass the projection schema when using relation-grounding
    evidence. Missing or invalid evidence is returned as ``UNGROUNDED`` by the
    verifier without calling ``builder``.
    """
    visible_input = GoldFreePlanInput.from_record(input_record)
    from evaluation.relation_grounding import compile_grounded_plan

    return compile_grounded_plan(
        visible_input,
        discovery_artifact,
        builder,
        capture_verifier=capture_verifier,
        selection_verifier=selection_verifier,
    )


def generate_typed_plan_set(
    *,
    manifest_path: str | Path,
    plan_inputs_path: str | Path,
    builder: PlanBuilder,
    generator_name: str,
    generator_commit_sha: str,
    generator_source_sha256: str,
    generator_config_sha256: str,
) -> PlanGenerationBundle:
    """Build one canonical plan per frozen ID and bind it to exact input hashes.

    The callable is deliberately injected: this function does not load plugins
    or discover a model/provider. Reproducibility depends on the caller pinning
    the builder and its configuration; the tests exercise this contract with a
    deterministic synthetic builder only.
    """
    if not callable(builder):
        raise harness.FrozenCohortError("plan builder must be a local callable")
    if not isinstance(generator_name, str) or not generator_name.strip():
        raise harness.FrozenCohortError("generator_name must be non-empty")
    harness._require_commit(generator_commit_sha, "generator_commit_sha")
    harness._require_sha(generator_source_sha256, "generator_source_sha256")
    harness._require_sha(generator_config_sha256, "generator_config_sha256")

    question_ids = harness.load_frozen_manifest(
        manifest_path,
        expected_sha256=harness.FROZEN_CWQ50_MANIFEST_SHA256,
    )
    manifest_sha256 = hashlib.sha256(Path(manifest_path).read_bytes()).hexdigest()
    plan_inputs_sha256 = harness.validate_plan_inputs(plan_inputs_path, question_ids)
    input_records, _ = harness._read_jsonl(Path(plan_inputs_path), "gold-free plan inputs")

    plan_records: list[dict[str, object]] = []
    for question_id, record in zip(question_ids, input_records):
        visible_input = GoldFreePlanInput.from_record(record)
        try:
            plan = builder(visible_input)
        except Exception as exc:
            raise harness.FrozenCohortError(
                f"gold-free plan builder failed for frozen question {question_id}"
            ) from exc
        if not isinstance(plan, RelationalPlan):
            raise harness.FrozenCohortError(
                f"gold-free plan builder returned an invalid plan for frozen question {question_id}"
            )
        if not isinstance(plan.answer, Variable) or plan.answer.name not in plan.variables:
            raise harness.FrozenCohortError(
                f"gold-free plan for frozen question {question_id} lacks a declared answer variable"
            )
        harness._plan_atoms(plan.root)
        plan_records.append({
            "question_id": question_id,
            "plan": plan.to_dict(),
            "plan_sha256": plan.sha256,
        })

    plan_set_bytes = b"".join(harness.canonical_json(row) + b"\n" for row in plan_records)
    plan_set_sha256 = hashlib.sha256(plan_set_bytes).hexdigest()
    receipt = {
        "schema": GENERATION_RECEIPT_SCHEMA,
        "mode": "offline_injected_builder",
        "manifest_sha256": manifest_sha256,
        "plan_inputs_sha256": plan_inputs_sha256,
        "plan_set_sha256": plan_set_sha256,
        "plan_count": len(plan_records),
        "generator_name": generator_name,
        "generator_commit_sha": generator_commit_sha,
        "generator_source_sha256": generator_source_sha256,
        "generator_config_sha256": generator_config_sha256,
    }
    receipt_bytes = harness.canonical_json(receipt) + b"\n"
    return PlanGenerationBundle(
        plan_set_bytes=plan_set_bytes,
        plan_set_sha256=plan_set_sha256,
        receipt_bytes=receipt_bytes,
        receipt_sha256=hashlib.sha256(receipt_bytes).hexdigest(),
    )
