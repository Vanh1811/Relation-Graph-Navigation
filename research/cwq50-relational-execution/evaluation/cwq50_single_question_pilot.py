"""One-question pilot gates and mock-only paired execution.

The paired helper is an offline architecture fixture. It refuses real
transports and accepts only MOCK_GROUNDED plans. The live preflight function
reports missing approval inputs. A separately gated production SPARQL
transport exists, but this module contains no live Q03 orchestration command.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from diagnostics.request_budget import RequestBudget, Usage
from diagnostics.trace_contract import validate_trace_events
from evaluation import cwq50_harness as harness
from evaluation.cwq50_runner import (
    OfflineMockSparqlService,
    OfflineRunBudget,
    _record_one,
)
from evaluation.gated_sparql_transport import transport_capture_manifest_verifier
from evaluation.relation_grounding import (
    GroundedPlanOutcome,
    GroundingStatus,
    RelationDiscoveryArtifact,
    RelationGroundingError,
)
from evaluation.ssh_tunnel import SshTunnelBinding


Q03_QUESTION_ID = "WebQTrn-1659_920387fd69ba8ecf8b37f30c53a296c5"
Q03_PROJECTION_SHA256 = "cf0ad6b62fe1a0839f6a42c4837b4b78c8fdfda94294482684294c5d364ef4ba"
Q03_INPUT_SHA256 = "2fac423eb00d8a738bd4abefdfcd5f74fb6fbc9010dbeca0438d9234c378d6c2"


class SingleQuestionPilotError(RuntimeError):
    """A pilot precondition or offline fixture gate failed."""


@dataclass(frozen=True, slots=True)
class SingleQuestionMockBudget:
    max_total_sparql_attempts: int = 6
    max_attempts_per_arm: int = 4
    max_retries_per_query: int = 0
    max_request_timeout_seconds: float = 2.0
    max_total_wall_seconds: float = 30.0

    def __post_init__(self) -> None:
        for name in ("max_total_sparql_attempts", "max_attempts_per_arm"):
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if type(self.max_retries_per_query) is not int or self.max_retries_per_query < 0:
            raise ValueError("max_retries_per_query must be a non-negative integer")
        for name in ("max_request_timeout_seconds", "max_total_wall_seconds"):
            value = getattr(self, name)
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")


@dataclass(frozen=True, slots=True)
class LivePilotConfig:
    gold_free_projection_sha256: str | None = None
    gold_free_question_input_sha256: str | None = None
    endpoint: str | None = None
    allowed_host: str | None = None
    endpoint_allowlist: tuple[str, ...] | None = None
    transport_security_mode: str | None = None
    ssh_tunnel_binding: Mapping[str, Any] | None = None
    snapshot_id: str | None = None
    snapshot_sha256: str | None = None
    snapshot_provenance_ref: str | None = None
    source_provenance_ref: str | None = None
    credential_source_ref: str | None = None
    quota_evidence_ref: str | None = None
    endpoint_completeness_evidence_ref: str | None = None
    attempt_ledger_path: str | None = None
    response_capture_directory: str | None = None
    max_discovery_attempts: int | None = None
    max_control_attempts: int | None = None
    max_treatment_attempts: int | None = None
    max_total_attempts: int | None = None
    max_retries_per_query: int | None = None
    max_response_rows: int | None = None
    max_response_bytes: int | None = None
    request_timeout_seconds: float | None = None
    total_timeout_seconds: float | None = None
    max_spend_usd: float | None = None
    max_cost_per_attempt_usd: float | None = None
    zero_cost_quota_evidence: str | None = None
    model_requests: int = 0
    selection_review_sha256: str | None = None
    capture_manifest_sha256: str | None = None
    transport_policy_sha256: str | None = None
    live_dispatch_enabled: bool = False
    authorization_reference: str | None = None


def live_pilot_blockers(
    *,
    question_id: str,
    outcome: GroundedPlanOutcome | None,
    discovery_artifact: Mapping[str, Any] | RelationDiscoveryArtifact | None,
    config: LivePilotConfig,
    trusted_outcome_verifier: Callable[[GroundedPlanOutcome, RelationDiscoveryArtifact], bool] | None = None,
    transport_capture_manifest: Mapping[str, Any] | None = None,
    trusted_manifest_verifier: Callable[[Mapping[str, Any], str], bool] | None = None,
    trusted_authorization_verifier: Callable[[Mapping[str, Any], LivePilotConfig], bool] | None = None,
) -> tuple[str, ...]:
    """Return every missing live prerequisite without making a network call."""
    blockers: list[str] = []

    def known_text(value: object) -> bool:
        return isinstance(value, str) and bool(value.strip()) and value.strip().casefold() not in {
            "unknown", "missing", "none", "null",
        }

    validated_tunnel_binding: SshTunnelBinding | None = None
    if question_id != Q03_QUESTION_ID:
        blockers.append("PILOT_QUESTION_MUST_BE_FROZEN_Q03")
    if config.gold_free_projection_sha256 is None:
        blockers.append("GOLD_FREE_PROJECTION_HASH_UNKNOWN")
    elif config.gold_free_projection_sha256 != Q03_PROJECTION_SHA256:
        blockers.append("GOLD_FREE_PROJECTION_HASH_MISMATCH")
    if not known_text(config.gold_free_question_input_sha256):
        blockers.append("GOLD_FREE_QUESTION_INPUT_HASH_UNKNOWN")
    elif not re.fullmatch(r"[0-9a-f]{64}", config.gold_free_question_input_sha256):
        blockers.append("GOLD_FREE_QUESTION_INPUT_HASH_INVALID")
    elif config.gold_free_question_input_sha256 != Q03_INPUT_SHA256:
        blockers.append("GOLD_FREE_QUESTION_INPUT_HASH_MISMATCH")
    if outcome is None or outcome.status != GroundingStatus.REAL_GROUNDED or outcome.plan is None:
        blockers.append("REAL_GROUNDED_SELECTION_REQUIRED")
    else:
        if outcome.question_id != question_id:
            blockers.append("GROUNDED_PLAN_QUESTION_ID_MISMATCH")
        if outcome.plan_sha256 != outcome.plan.sha256 or not outcome.atom_evidence:
            blockers.append("GROUNDED_PLAN_HASH_OR_SELECTION_EVIDENCE_INVALID")
    if config.endpoint is None:
        blockers.append("ENDPOINT_UNKNOWN")
    else:
        parsed = urlsplit(config.endpoint)
        common_invalid = not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment
        security_mode = config.transport_security_mode or "https_tls"
        if security_mode == "https_tls":
            if parsed.scheme != "https" or common_invalid:
                blockers.append("ENDPOINT_MUST_BE_EXACT_CREDENTIAL_FREE_HTTPS_URL")
        elif security_mode == "ssh_local_tunnel":
            try:
                if not isinstance(config.ssh_tunnel_binding, Mapping):
                    raise ValueError("missing binding")
                validated_tunnel_binding = SshTunnelBinding(**dict(config.ssh_tunnel_binding))
            except (TypeError, ValueError):
                blockers.append("SSH_TUNNEL_BINDING_UNKNOWN_OR_INVALID")
            if parsed.scheme != "http" or common_invalid:
                blockers.append("TUNNELED_ENDPOINT_MUST_BE_CREDENTIAL_FREE_INTERNAL_HTTP")
            elif validated_tunnel_binding is not None and (
                config.endpoint != validated_tunnel_binding.logical_endpoint
                or config.allowed_host != validated_tunnel_binding.remote_host
                or config.credential_source_ref != validated_tunnel_binding.authentication_source_ref
            ):
                blockers.append("SSH_TUNNEL_BINDING_ENDPOINT_OR_AUTH_SOURCE_MISMATCH")
        else:
            blockers.append("TRANSPORT_SECURITY_MODE_UNSUPPORTED")
        if config.allowed_host is not None and parsed.hostname and parsed.hostname.casefold() != config.allowed_host.casefold():
            blockers.append("ENDPOINT_HOST_NOT_EXACTLY_ALLOWLISTED")
    if (
        config.endpoint is not None
        and (
            not isinstance(config.endpoint_allowlist, tuple)
            or config.endpoint_allowlist != (config.endpoint,)
        )
    ):
        blockers.append("EXACT_SINGLE_ENDPOINT_ALLOWLIST_REQUIRED")
    if not known_text(config.allowed_host):
        blockers.append("ALLOWED_HOST_UNKNOWN")
    if not known_text(config.snapshot_id) or not known_text(config.snapshot_sha256):
        blockers.append("KG_SNAPSHOT_ID_OR_HASH_UNKNOWN")
    elif not re.fullmatch(r"[0-9a-f]{64}", config.snapshot_sha256):
        blockers.append("KG_SNAPSHOT_HASH_INVALID")
    if not known_text(config.snapshot_provenance_ref):
        blockers.append("SNAPSHOT_PROVENANCE_REFERENCE_MISSING")
    if not known_text(config.source_provenance_ref):
        blockers.append("SOURCE_PROVENANCE_REFERENCE_MISSING")
    if not known_text(config.credential_source_ref):
        blockers.append("AUTHENTICATION_SOURCE_UNKNOWN")
    if not known_text(config.quota_evidence_ref):
        blockers.append("ENDPOINT_QUOTA_EVIDENCE_MISSING")
    if not known_text(config.endpoint_completeness_evidence_ref):
        blockers.append("ENDPOINT_COMPLETENESS_EVIDENCE_MISSING")
    if not known_text(config.attempt_ledger_path) or not Path(config.attempt_ledger_path).is_absolute():
        blockers.append("DURABLE_ATTEMPT_LEDGER_PATH_MISSING_OR_NOT_ABSOLUTE")
    if not known_text(config.response_capture_directory) or not Path(config.response_capture_directory).is_absolute():
        blockers.append("DURABLE_RESPONSE_CAPTURE_DIRECTORY_MISSING_OR_NOT_ABSOLUTE")
    parsed_artifact: RelationDiscoveryArtifact | None = None
    if discovery_artifact is None:
        blockers.append("VERIFIED_DISCOVERY_ARTIFACT_MISSING")
    else:
        try:
            parsed_artifact = (
                discovery_artifact
                if isinstance(discovery_artifact, RelationDiscoveryArtifact)
                else RelationDiscoveryArtifact.from_dict(discovery_artifact)
            )
        except (RelationGroundingError, TypeError, ValueError):
            blockers.append("DISCOVERY_ARTIFACT_INVALID")
        if parsed_artifact is not None:
            if parsed_artifact.origin != "captured_runtime" or not parsed_artifact.complete or not parsed_artifact.selected_relations_are_verified():
                blockers.append("DISCOVERY_SOURCE_OR_CANDIDATE_EVIDENCE_UNVERIFIED")
            if parsed_artifact.question_id != question_id:
                blockers.append("DISCOVERY_QUESTION_ID_MISMATCH")
            if parsed_artifact.question_input_sha256 != Q03_INPUT_SHA256:
                blockers.append("DISCOVERY_QUESTION_INPUT_HASH_MISMATCH")
            if config.gold_free_question_input_sha256 and parsed_artifact.question_input_sha256 != config.gold_free_question_input_sha256:
                blockers.append("CONFIG_DISCOVERY_QUESTION_INPUT_HASH_MISMATCH")
            if config.endpoint and config.endpoint != parsed_artifact.endpoint_url:
                blockers.append("DISCOVERY_ENDPOINT_MISMATCH")
            if config.transport_security_mode and parsed_artifact.transport_security_mode != config.transport_security_mode:
                blockers.append("DISCOVERY_TRANSPORT_SECURITY_MODE_MISMATCH")
            if validated_tunnel_binding is not None and parsed_artifact.tunnel_binding_sha256 != validated_tunnel_binding.binding_sha256:
                blockers.append("DISCOVERY_SSH_TUNNEL_BINDING_MISMATCH")
            if config.source_provenance_ref and config.source_provenance_ref != parsed_artifact.source_provenance_ref:
                blockers.append("SOURCE_PROVENANCE_REFERENCE_MISMATCH")
            if config.snapshot_id and parsed_artifact.kg_snapshot_id != config.snapshot_id:
                blockers.append("DISCOVERY_SNAPSHOT_ID_MISMATCH")
            if config.snapshot_sha256 and parsed_artifact.kg_snapshot_sha256 != config.snapshot_sha256:
                blockers.append("DISCOVERY_SNAPSHOT_HASH_MISMATCH")
            if outcome is not None and outcome.artifact_sha256 != parsed_artifact.artifact_sha256:
                blockers.append("GROUNDED_PLAN_DISCOVERY_HASH_MISMATCH")
            if outcome is not None and outcome.status == GroundingStatus.REAL_GROUNDED:
                if not callable(trusted_outcome_verifier):
                    blockers.append("GROUNDING_ATTESTATION_VERIFIER_MISSING")
                else:
                    try:
                        attestation_ok = trusted_outcome_verifier(outcome, parsed_artifact)
                    except Exception:
                        attestation_ok = False
                    if attestation_ok is not True:
                        blockers.append("GROUNDING_ATTESTATION_UNVERIFIED")
                if not isinstance(config.selection_review_sha256, str) or not re.fullmatch(
                    r"[0-9a-f]{64}", config.selection_review_sha256
                ):
                    blockers.append("REVIEWED_SELECTION_RECORD_MISSING_OR_INVALID")
                elif outcome.atom_evidence and any(
                    evidence.get("selection_decision_sha256") != config.selection_review_sha256
                    for evidence in outcome.atom_evidence
                ):
                    blockers.append("REVIEWED_SELECTION_RECORD_MISMATCH")
                if transport_capture_manifest is None:
                    blockers.append("TRANSPORT_CAPTURE_MANIFEST_MISSING")
                else:
                    try:
                        capture_verifier = transport_capture_manifest_verifier(
                            transport_capture_manifest,
                            trusted_manifest_verifier,
                        )
                        if capture_verifier(parsed_artifact) is not True:
                            blockers.append("TRANSPORT_CAPTURE_PROVENANCE_UNVERIFIED")
                        manifest_hash = transport_capture_manifest.get("manifest_sha256")
                        if config.capture_manifest_sha256 != manifest_hash:
                            blockers.append("TRANSPORT_CAPTURE_MANIFEST_HASH_MISMATCH")
                        if transport_capture_manifest.get("policy_sha256") != config.transport_policy_sha256:
                            blockers.append("TRANSPORT_POLICY_HASH_MISMATCH")
                        if transport_capture_manifest.get("approval_reference") != config.authorization_reference:
                            blockers.append("CAPTURE_OWNER_AUTHORIZATION_MISMATCH")
                        if transport_capture_manifest.get("attempt_ledger_ref") != config.attempt_ledger_path:
                            blockers.append("ATTEMPT_LEDGER_PATH_MISMATCH")
                        if transport_capture_manifest.get("response_capture_directory") != config.response_capture_directory:
                            blockers.append("RESPONSE_CAPTURE_DIRECTORY_MISMATCH")
                    except Exception:
                        blockers.append("TRANSPORT_CAPTURE_PROVENANCE_UNVERIFIED")
            if type(config.max_discovery_attempts) is int and config.max_discovery_attempts >= 1:
                if sum(query.physical_attempts for query in parsed_artifact.queries) > config.max_discovery_attempts:
                    blockers.append("DISCOVERY_ATTEMPT_CAP_EXCEEDED")
            if type(config.max_response_rows) is int and config.max_response_rows >= 1:
                if any(query.captured_row_count > config.max_response_rows for query in parsed_artifact.queries):
                    blockers.append("DISCOVERY_RESPONSE_ROW_CAP_EXCEEDED")
            if type(config.max_response_bytes) is int and config.max_response_bytes >= 1:
                import base64
                if any(len(base64.b64decode(query.response_body_base64)) > config.max_response_bytes for query in parsed_artifact.queries):
                    blockers.append("DISCOVERY_RESPONSE_BYTE_CAP_EXCEEDED")
    for name in ("max_discovery_attempts", "max_control_attempts", "max_treatment_attempts", "max_total_attempts", "max_response_rows", "max_response_bytes"):
        value = getattr(config, name)
        if type(value) is not int or value < 1:
            blockers.append(f"{name.upper()}_MISSING_OR_INVALID")
    if type(config.max_retries_per_query) is not int or config.max_retries_per_query < 0:
        blockers.append("MAX_RETRIES_MISSING_OR_INVALID")
    if all(type(getattr(config, name)) is int and getattr(config, name) >= 1 for name in (
        "max_discovery_attempts", "max_control_attempts", "max_treatment_attempts", "max_total_attempts"
    )):
        if config.max_total_attempts < (
            config.max_discovery_attempts + config.max_control_attempts + config.max_treatment_attempts
        ):
            blockers.append("TOTAL_ATTEMPT_CAP_BELOW_PHASE_CAP_SUM")
    for name in ("request_timeout_seconds", "total_timeout_seconds"):
        value = getattr(config, name)
        if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or value <= 0:
            blockers.append(f"{name.upper()}_MISSING_OR_INVALID")
    if not isinstance(config.max_spend_usd, (int, float)) or isinstance(config.max_spend_usd, bool) or not math.isfinite(config.max_spend_usd) or config.max_spend_usd < 0:
        blockers.append("MAXIMUM_SPEND_MISSING_OR_INVALID")
    elif config.max_spend_usd == 0 and not known_text(config.zero_cost_quota_evidence):
        blockers.append("ZERO_COST_QUOTA_EVIDENCE_MISSING")
    if not isinstance(config.max_cost_per_attempt_usd, (int, float)) or isinstance(config.max_cost_per_attempt_usd, bool) or not math.isfinite(config.max_cost_per_attempt_usd) or config.max_cost_per_attempt_usd < 0:
        blockers.append("MAXIMUM_COST_PER_ATTEMPT_MISSING_OR_INVALID")
    elif isinstance(config.max_spend_usd, (int, float)) and config.max_cost_per_attempt_usd > config.max_spend_usd:
        blockers.append("PER_ATTEMPT_COST_EXCEEDS_TOTAL_SPEND")
    elif config.max_spend_usd == 0 and config.max_cost_per_attempt_usd != 0:
        blockers.append("ZERO_COST_QUOTA_REQUIRES_ZERO_PER_ATTEMPT_COST")
    if config.model_requests != 0:
        blockers.append("MODEL_REQUESTS_REQUIRE_SEPARATE_APPROVAL")
    if config.live_dispatch_enabled is not True:
        blockers.append("LIVE_DISPATCH_DISABLED")
    if not known_text(config.authorization_reference):
        blockers.append("EXPLICIT_OWNER_AUTHORIZATION_MISSING")
    authorization_payload = {
        "question_id": question_id,
        "endpoint": config.endpoint,
        "policy_sha256": config.transport_policy_sha256,
        "max_physical_attempts": config.max_total_attempts,
        "approval_reference": config.authorization_reference,
    }
    if not callable(trusted_authorization_verifier):
        blockers.append("OWNER_AUTHORIZATION_VERIFIER_MISSING")
    else:
        try:
            authorization_is_trusted = trusted_authorization_verifier(authorization_payload, config)
        except Exception:
            authorization_is_trusted = False
        if authorization_is_trusted is not True:
            blockers.append("OWNER_AUTHORIZATION_UNVERIFIED")
    if not isinstance(config.transport_policy_sha256, str) or not re.fullmatch(
        r"[0-9a-f]{64}", config.transport_policy_sha256
    ):
        blockers.append("TRANSPORT_POLICY_HASH_MISSING_OR_INVALID")
    return tuple(dict.fromkeys(blockers))


def require_live_pilot_ready(
    *,
    question_id: str,
    outcome: GroundedPlanOutcome | None,
    discovery_artifact: Mapping[str, Any] | None,
    config: LivePilotConfig,
    trusted_outcome_verifier: Callable[[GroundedPlanOutcome, RelationDiscoveryArtifact], bool] | None = None,
    transport_capture_manifest: Mapping[str, Any] | None = None,
    trusted_manifest_verifier: Callable[[Mapping[str, Any], str], bool] | None = None,
    trusted_authorization_verifier: Callable[[Mapping[str, Any], LivePilotConfig], bool] | None = None,
) -> None:
    """Validate the Q03 live preflight; this function never dispatches."""
    blockers = live_pilot_blockers(
        question_id=question_id,
        outcome=outcome,
        discovery_artifact=discovery_artifact,
        config=config,
        trusted_outcome_verifier=trusted_outcome_verifier,
        transport_capture_manifest=transport_capture_manifest,
        trusted_manifest_verifier=trusted_manifest_verifier,
        trusted_authorization_verifier=trusted_authorization_verifier,
    )
    if blockers:
        raise SingleQuestionPilotError("live pilot blocked: " + ",".join(blockers))


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _check_mock_record(record: Mapping[str, Any], root: Path) -> None:
    question_id = record["question_id"]
    accounting = record["accounting"]
    ledger_path = root / accounting["request_ledger_path"]
    ledger_bytes = ledger_path.read_bytes()
    if hashlib.sha256(ledger_bytes).hexdigest() != accounting["request_ledger_sha256"]:
        raise SingleQuestionPilotError("request ledger hash mismatch")
    ledger = json.loads(ledger_bytes)
    totals = harness._validate_request_ledger(ledger, question_id=question_id, run_id=record["run_id"])
    for name in ("llm_requests", "input_tokens", "output_tokens", "sparql_attempts", "sparql_dispatched", "retries", "query_bytes", "physical_response_rows"):
        if accounting[name] != totals[name]:
            raise SingleQuestionPilotError(f"request ledger accounting mismatch: {name}")
    trace_file = root / record["trace_path"]
    trace_bytes = trace_file.read_bytes()
    if hashlib.sha256(trace_bytes).hexdigest() != record["trace_sha256"]:
        raise SingleQuestionPilotError("trace hash mismatch")
    events = json.loads(trace_bytes)
    errors = validate_trace_events(events)
    if errors:
        raise SingleQuestionPilotError(f"trace contract failed: {','.join(errors)}")
    attempts = [event for event in events if event.get("event_type") == "request_attempt"]
    ledger_attempts = {item["request_id"]: item for item in totals["attempts"]}
    if len(attempts) != len(ledger_attempts):
        raise SingleQuestionPilotError("trace and request ledger attempt counts differ")
    for event in attempts:
        attempt = ledger_attempts.get(event.get("request_id"))
        if attempt is None or (
            event.get("attempt_no") != attempt["attempt_no"]
            or event.get("query_sha256") != attempt["request_sha256"]
            or event.get("outcome") != attempt["outcome"]
        ):
            raise SingleQuestionPilotError("trace attempt does not match request ledger")


def run_offline_mock_paired(
    *,
    question_id: str,
    outcome: GroundedPlanOutcome,
    service: OfflineMockSparqlService,
    output_dir: str | Path,
    budget: SingleQuestionMockBudget = SingleQuestionMockBudget(),
) -> dict[str, Any]:
    """Run one mock-grounded typed plan in control and treatment with trace checks."""
    if question_id != Q03_QUESTION_ID:
        raise SingleQuestionPilotError("the initial single-question pilot is frozen to Q03")
    if outcome.status != GroundingStatus.MOCK_GROUNDED or outcome.plan is None:
        raise SingleQuestionPilotError("offline pilot requires a MOCK_GROUNDED typed plan")
    if outcome.question_id != question_id:
        raise SingleQuestionPilotError("grounded plan question ID differs from the requested pilot question")
    if getattr(service, "offline_mock_only", False) is not True:
        raise SingleQuestionPilotError("single-question runner accepts offline_mock_only services only")
    if outcome.plan_sha256 != outcome.plan.sha256:
        raise SingleQuestionPilotError("pinned typed plan hash mismatch")
    output_root = Path(output_dir)
    output_root.mkdir(parents=True, exist_ok=True)
    if any(output_root.iterdir()):
        raise SingleQuestionPilotError("output directory must be empty")

    config_value = {
        "schema": "cwq50.synthetic-single-question-pair.v1",
        "question_id": question_id,
        "plan_sha256": outcome.plan.sha256,
        "control": "per_atom",
        "treatment": "conjunction_pushdown",
        "limits": {
            "max_total_sparql_attempts": budget.max_total_sparql_attempts,
            "max_attempts_per_arm": budget.max_attempts_per_arm,
            "max_retries_per_query": budget.max_retries_per_query,
            "max_request_timeout_seconds": budget.max_request_timeout_seconds,
            "max_total_wall_seconds": budget.max_total_wall_seconds,
        },
    }
    shared_hash = hashlib.sha256(_json_bytes(config_value)).hexdigest()
    paired_hash = shared_hash
    manifest_hash = hashlib.sha256(f"cwq50.synthetic-single-question\0{question_id}".encode()).hexdigest()
    conditions = {}
    for method in ("control", "treatment"):
        condition = {"commit_sha": "0" * 40, "config_sha256": hashlib.sha256(_json_bytes({"method": method, **config_value})).hexdigest()}
        conditions[method] = condition
    case_methods = {f"{question_id}:{method}" for method in ("control", "treatment")}
    request_budget = RequestBudget(
        total=Usage(sparql_attempts=budget.max_total_sparql_attempts),
        per_case_method=Usage(sparql_attempts=budget.max_attempts_per_arm),
        case_methods=case_methods,
        input_nusd_per_token=1,
        output_nusd_per_token=1,
        wall_seconds=budget.max_total_wall_seconds,
    )
    records: dict[str, dict[str, Any]] = {}
    offline_budget = OfflineRunBudget(
        max_total_sparql_attempts=budget.max_total_sparql_attempts,
        max_attempts_per_question_method=budget.max_attempts_per_arm,
        max_retries_per_query=budget.max_retries_per_query,
        max_request_timeout_seconds=budget.max_request_timeout_seconds,
        max_total_wall_seconds=budget.max_total_wall_seconds,
    )
    for method in ("control", "treatment"):
        records[method] = _record_one(
            question_id=question_id,
            ordinal=1,
            plan=outcome.plan,
            method=method,
            condition=conditions[method],
            paired_config_sha256=paired_hash,
            shared_execution_config_sha256=shared_hash,
            manifest_sha256=manifest_hash,
            service=service,
            budget=request_budget,
            run_budget=offline_budget,
            output_root=output_root,
        )
        (output_root / f"{method}.jsonl").write_bytes(_json_bytes(records[method]) + b"\n")
        _check_mock_record(records[method], output_root)
    control = records["control"]
    treatment = records["treatment"]
    if control["plan_sha256"] != treatment["plan_sha256"] or control["plan_sha256"] != outcome.plan.sha256:
        raise SingleQuestionPilotError("paired execution arms did not use the same pinned plan")
    if control["completeness"] != "complete" or treatment["completeness"] != "complete":
        raise SingleQuestionPilotError("incomplete paired execution cannot produce a pilot result")
    def stable_rows(method_record: Mapping[str, Any]) -> list[dict[str, Any]]:
        stable: list[dict[str, Any]] = []
        for row in method_record["typed_result_rows"]:
            sources = [
                {key: value for key, value in source.items() if key != "observed_query_row_id"}
                for source in row["logical_atom_sources"]
            ]
            stable.append({"bindings": row["bindings"], "logical_atom_sources": sources})
        return stable

    if stable_rows(control) != stable_rows(treatment):
        raise SingleQuestionPilotError("paired mock arms disagree on typed bindings or logical provenance")
    return {
        "schema": "cwq50.synthetic-single-question-result.v1",
        "evidence_class": "SYNTHETIC_MOCK_ONLY",
        "question_id": question_id,
        "plan_sha256": outcome.plan.sha256,
        "control": control,
        "treatment": treatment,
        "output_dir": str(output_root),
    }
