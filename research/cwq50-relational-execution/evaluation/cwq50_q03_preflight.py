"""Read-only, offline preflight for the Q03 pilot configuration template."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

from evaluation.cwq50_single_question_pilot import (
    LivePilotConfig,
    Q03_QUESTION_ID,
    live_pilot_blockers,
)


def evaluate_config(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("pilot config root must be a JSON object")
    question = raw.get("question")
    freebase = raw.get("freebase")
    limits = raw.get("proposed_limits_not_authorized")
    selection = raw.get("relation_selection")
    auth = raw.get("dispatch_authorization")
    evidence_store = raw.get("evidence_store")
    if not all(isinstance(item, dict) for item in (question, freebase, limits, selection, auth, evidence_store)):
        raise ValueError("pilot config is missing a required object section")
    endpoint_allowlist = freebase.get("exact_endpoint_allowlist")
    config = LivePilotConfig(
        gold_free_projection_sha256=question.get("gold_free_projection_sha256"),
        gold_free_question_input_sha256=question.get("question_input_sha256"),
        endpoint=freebase.get("endpoint"),
        allowed_host=freebase.get("allowed_host"),
        endpoint_allowlist=tuple(endpoint_allowlist) if isinstance(endpoint_allowlist, list) else None,
        transport_security_mode=freebase.get("transport_security_mode"),
        ssh_tunnel_binding=freebase.get("ssh_tunnel_binding") if isinstance(freebase.get("ssh_tunnel_binding"), dict) else None,
        snapshot_id=freebase.get("snapshot_id"),
        snapshot_sha256=freebase.get("snapshot_sha256"),
        snapshot_provenance_ref=freebase.get("snapshot_provenance_ref"),
        source_provenance_ref=freebase.get("source_provenance_ref"),
        credential_source_ref=freebase.get("credential_source_ref"),
        quota_evidence_ref=freebase.get("quota_evidence_ref"),
        endpoint_completeness_evidence_ref=freebase.get("endpoint_completeness_evidence_ref"),
        attempt_ledger_path=evidence_store.get("attempt_ledger_path"),
        response_capture_directory=evidence_store.get("response_capture_directory"),
        max_discovery_attempts=limits.get("max_discovery_physical_attempts"),
        max_control_attempts=limits.get("max_control_physical_attempts"),
        max_treatment_attempts=limits.get("max_treatment_physical_attempts"),
        max_total_attempts=limits.get("max_total_physical_attempts"),
        max_retries_per_query=limits.get("max_retries_per_query"),
        max_response_rows=limits.get("max_response_rows"),
        max_response_bytes=limits.get("max_response_bytes"),
        request_timeout_seconds=limits.get("max_request_timeout_seconds"),
        total_timeout_seconds=limits.get("max_total_wall_seconds"),
        max_spend_usd=limits.get("max_total_spend_usd"),
        max_cost_per_attempt_usd=limits.get("max_cost_per_attempt_usd"),
        zero_cost_quota_evidence=limits.get("zero_cost_quota_evidence"),
        model_requests=limits.get("max_model_requests", 0),
        selection_review_sha256=selection.get("review_record_sha256"),
        capture_manifest_sha256=selection.get("capture_manifest_sha256"),
        live_dispatch_enabled=raw.get("live_dispatch_enabled") is True,
        authorization_reference=auth.get("owner_approval_reference"),
        transport_policy_sha256=auth.get("policy_sha256"),
    )
    question_id = question.get("question_id")
    blockers = live_pilot_blockers(
        question_id=question_id if isinstance(question_id, str) else "",
        outcome=None,
        discovery_artifact=None,
        config=config,
    )
    canonical = json.dumps(raw, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return {
        "status": "BLOCKED" if blockers else "PREFLIGHT_FIELDS_PRESENT",
        "question_id": Q03_QUESTION_ID,
        "config_sha256": hashlib.sha256(canonical).hexdigest(),
        "dispatch_attempted": False,
        "network_used": False,
        "blockers": list(blockers),
        "note": "Field preflight only; real discovery, plan, trusted verifiers, and live authorization remain separate gates.",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path, help="Q03 pilot JSON config")
    args = parser.parse_args(argv)
    raw = json.loads(args.config.read_text(encoding="utf-8"))
    result = evaluate_config(raw)
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0 if result["status"] != "BLOCKED" else 2


if __name__ == "__main__":
    sys.exit(main())
