"""Offline-first Q03 stages with a separately gated discovery-only CLI.

Preflight, dry-run, and policy-preview are offline. The live ``discover`` path
requires hash-pinned configuration, independent trust-provider/root material,
signed stage and dispatch authorization, and the built-in managed SSH tunnel.
It captures relation candidates only; semantic selection and execution are
separate stages and are never inferred from discovery output.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import types
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from evaluation import cwq50_harness as harness
from evaluation.cwq50_q03_preflight import evaluate_config
from evaluation.cwq50_single_question_pilot import (
    LivePilotConfig,
    Q03_INPUT_SHA256,
    Q03_PROJECTION_SHA256,
    Q03_QUESTION_ID,
    live_pilot_blockers,
)
from evaluation.gated_sparql_transport import (
    FileResponseCaptureStore,
    GatedSparqlTransport,
    JsonlAttemptLedger,
    LiveDispatchApproval,
    ProductionSparqlHttpClient,
    SharedSparqlBudget,
    SparqlTransportPolicy,
    transport_capture_manifest_verifier,
)
from evaluation.ssh_tunnel import OpenSshTunnelSession, SshTunnelBinding
from evaluation.nscc_pbs import NsccPbsEvidenceError, PbsAllocationBudget, validate_dataset_manifest
from evaluation.grounded_selection import ReviewedSelectionDecision, select_and_build_grounded_plan
from evaluation.plan_generation import GoldFreePlanInput
from evaluation.relation_grounding import (
    CompletenessState,
    Direction,
    DiscoveryQueryEvidence,
    GroundedPlanOutcome,
    GroundingStatus,
    RelationDiscoveryArtifact,
    RelationGroundingError,
    SelectedRelationEvidence,
    create_relation_discovery_artifact,
    gold_free_input_sha256,
    _normalize_response_relation_id,
)
from evaluation.cwq50_id_scorer import normalize_entity_id, score_answer_ids
from diagnostics.trace_contract import TraceRecorder, validate_trace_events
from relational.executor import ExecutionResult, RelationalExecutor
from relational.plan import RelationalPlan
from relational.sparql_adapter import RelationalSparqlAdapter
from relational.trace_adapter import append_execution_events, trace_state
from evaluation.cwq50_runner import _FreebaseNamespaceBackend, _typed_result_rows
from evaluation.cwq50_harness import FROZEN_CWQ50_MANIFEST_SHA256


JOURNAL_SCHEMA = "cwq50.q03-stage-journal.v1"
FREEBASE_GRAPH_IRI = "http://freebase.com"
STAGES = (
    "initialized",
    "discovery_captured",
    "selection_reviewed",
    "plan_pinned",
    "execution_complete",
    "validated",
    "scored",
)
TERMINAL_STAGES = frozenset({"execution_incomplete", "blocked"})
RUN_ID_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")
ARTIFACT_NAME_RE = re.compile(r"[A-Za-z0-9_.-]{1,96}\Z")
SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")


class Q03OrchestrationError(RuntimeError):
    """The local workflow is invalid, incomplete, or cannot safely resume."""


def _validate_q03_discovery_policy(policy: SparqlTransportPolicy) -> None:
    """Enforce the approved discovery ceiling at the orchestration boundary."""
    if not isinstance(policy, SparqlTransportPolicy):
        raise Q03OrchestrationError("DISCOVERY_POLICY_TYPE_INVALID")
    if (
        not policy.live_dispatch_enabled
        or policy.max_total_attempts > 4
        or policy.max_attempts_per_question_method > 4
        or policy.attempt_cap("discovery") > 4
        or policy.max_retries_per_query != 0
        or policy.max_response_rows != 100
        or policy.max_response_bytes > 1_000_000
        or policy.max_query_bytes > 262_144
        or policy.request_timeout_seconds > 30
        or policy.max_total_wall_seconds > 300
    ):
        raise Q03OrchestrationError("DISCOVERY_POLICY_EXCEEDS_APPROVED_SAFETY_CEILINGS")


def _discovery_response_complete(row_count: int, response_body_truncated: object) -> bool:
    """A result at the LIMIT is potentially incomplete even if JSON parsed."""
    return type(row_count) is int and row_count < 100 and response_body_truncated is False


def _validate_scheduler_endpoint_binding(config: Mapping[str, Any]) -> None:
    """Require endpoint, named graph, and SSH route to match the recorded PBS job."""
    scheduler = config.get("scheduler_observation")
    freebase = config.get("freebase")
    if not isinstance(scheduler, Mapping) or not isinstance(freebase, Mapping):
        raise Q03OrchestrationError("SCHEDULER_ROUTE_EVIDENCE_MISSING")
    job_id = scheduler.get("job_id")
    state = scheduler.get("state")
    compute_host = scheduler.get("compute_host")
    endpoint = freebase.get("endpoint")
    binding = freebase.get("ssh_tunnel_binding")
    try:
        parts = urlsplit(endpoint)
        endpoint_port = parts.port
    except (TypeError, ValueError):
        raise Q03OrchestrationError("SCHEDULER_ENDPOINT_GRAPH_BINDING_MISMATCH") from None
    if (
        not isinstance(job_id, str)
        or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", job_id)
        or state != "R"
        or not isinstance(compute_host, str)
        or not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", compute_host)
        or not isinstance(binding, Mapping)
        or parts.scheme != "http"
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or endpoint != f"http://{compute_host}:8890/sparql"
        or parts.hostname != compute_host
        or endpoint_port != 8890
        or parts.path != "/sparql"
        or freebase.get("allowed_host") != compute_host
        or freebase.get("exact_endpoint_allowlist") != [endpoint]
        or freebase.get("named_graph_iri") != FREEBASE_GRAPH_IRI
        or binding.get("remote_host") != compute_host
        or binding.get("pbs_job_id") != job_id
        or binding.get("remote_port") != 8890
        or binding.get("login_host") != "aspire2antu.nscc.sg"
        or binding.get("login_user") != "anh010"
        or binding.get("local_host") != "127.0.0.1"
        or binding.get("local_port") != 18890
        or freebase.get("local_connection_endpoint") != "http://127.0.0.1:18890/sparql"
    ):
        raise Q03OrchestrationError("SCHEDULER_ENDPOINT_GRAPH_BINDING_MISMATCH")


def _canonical(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _load_json(raw: bytes, context: str) -> Any:
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise Q03OrchestrationError(f"{context} is not valid UTF-8 JSON") from exc


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise Q03OrchestrationError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def load_q03_gold_free_input(path: str | Path) -> tuple[GoldFreePlanInput, str, str]:
    """Read only the frozen gold-free projection and return its two pinned hashes."""
    source = Path(path)
    try:
        raw = source.read_bytes()
    except OSError as exc:
        raise Q03OrchestrationError("gold-free projection is unavailable") from exc
    projection_sha = _sha256(raw)
    if projection_sha != Q03_PROJECTION_SHA256:
        raise Q03OrchestrationError("frozen gold-free projection SHA-256 mismatch")
    records, _ = harness._read_jsonl(source, "gold-free Q03 projection")
    matches = [record for record in records if record.get("question_id") == Q03_QUESTION_ID]
    if len(matches) != 1:
        raise Q03OrchestrationError("frozen projection must contain exactly one Q03 record")
    try:
        visible = GoldFreePlanInput.from_record(matches[0])
    except Exception as exc:
        raise Q03OrchestrationError("Q03 projection row violates the gold-free schema") from exc
    input_sha = gold_free_input_sha256(visible)
    if input_sha != Q03_INPUT_SHA256:
        raise Q03OrchestrationError("frozen Q03 input SHA-256 mismatch")
    return visible, projection_sha, input_sha


@dataclass(frozen=True, slots=True)
class StageAuthorization:
    """External authorization scope bound to one exact stage checkpoint."""

    stage: str
    run_id: str
    question_id: str
    config_sha256: str
    policy_sha256: str
    endpoint: str
    previous_checkpoint_sha256: str
    max_physical_attempts: int
    authorization_reference: str
    evidence_sha256: str

    def __post_init__(self) -> None:
        if self.stage not in {"discovery", "execution"}:
            raise ValueError("stage authorization must cover discovery or execution")
        if not RUN_ID_RE.fullmatch(self.run_id):
            raise ValueError("stage authorization run_id is invalid")
        if self.question_id != Q03_QUESTION_ID:
            raise ValueError("stage authorization must be scoped to frozen Q03")
        for name in ("config_sha256", "policy_sha256", "previous_checkpoint_sha256", "evidence_sha256"):
            if not SHA256_RE.fullmatch(getattr(self, name)):
                raise ValueError(f"{name} must be a lowercase SHA-256")
        if not isinstance(self.endpoint, str) or not self.endpoint.strip():
            raise ValueError("stage authorization endpoint is required")
        cap = self.max_physical_attempts
        if type(cap) is not int or cap < 1 or cap > (4 if self.stage == "discovery" else 6):
            raise ValueError("stage authorization exceeds the discovery/execution pilot ceiling")
        if not isinstance(self.authorization_reference, str) or not self.authorization_reference.strip():
            raise ValueError("stage authorization reference is required")

    @property
    def authorization_sha256(self) -> str:
        return _sha256(_canonical(asdict(self)))

    @property
    def scope_sha256(self) -> str:
        """Stable stage budget identity; refreshing a signature cannot reset its cap."""
        return _sha256(_canonical({
            "stage": self.stage,
            "run_id": self.run_id,
            "question_id": self.question_id,
            "config_sha256": self.config_sha256,
            "policy_sha256": self.policy_sha256,
            "endpoint": self.endpoint,
            "previous_checkpoint_sha256": self.previous_checkpoint_sha256,
            "max_physical_attempts": self.max_physical_attempts,
        }))


def verify_stage_authorization(
    authorization: StageAuthorization | None,
    *,
    stage: str,
    run_id: str,
    question_id: str,
    config_sha256: str,
    policy_sha256: str,
    endpoint: str,
    previous_checkpoint_sha256: str,
    trusted_verifier: Callable[[StageAuthorization], bool] | None,
) -> StageAuthorization:
    """Require an independent verifier; a JSON claim or hash alone is insufficient."""
    if not isinstance(authorization, StageAuthorization):
        raise Q03OrchestrationError("STAGE_AUTHORIZATION_MISSING")
    expected = (
        authorization.stage == stage
        and authorization.run_id == run_id
        and authorization.question_id == question_id
        and authorization.config_sha256 == config_sha256
        and authorization.policy_sha256 == policy_sha256
        and authorization.endpoint == endpoint
        and authorization.previous_checkpoint_sha256 == previous_checkpoint_sha256
    )
    if not expected:
        raise Q03OrchestrationError("STAGE_AUTHORIZATION_SCOPE_MISMATCH")
    if not callable(trusted_verifier):
        raise Q03OrchestrationError("TRUSTED_STAGE_AUTHORIZATION_VERIFIER_MISSING")
    try:
        verified = trusted_verifier(authorization)
    except Exception:
        verified = False
    if verified is not True:
        raise Q03OrchestrationError("STAGE_AUTHORIZATION_UNVERIFIED")
    return authorization


def verify_dispatch_stage_binding(
    dispatch_approval: LiveDispatchApproval | None,
    authorization: StageAuthorization,
) -> None:
    """Bind transport dispatch approval to the independently verified stage grant."""
    if not isinstance(dispatch_approval, LiveDispatchApproval):
        raise Q03OrchestrationError("STAGE_DISPATCH_APPROVAL_MISSING")
    if (
        dispatch_approval.phase_name != authorization.stage
        or dispatch_approval.phase_scope_sha256 != authorization.scope_sha256
        or dispatch_approval.phase_attempt_cap != authorization.max_physical_attempts
        or dispatch_approval.phase_approval_reference != authorization.authorization_reference
        or dispatch_approval.phase_approval_sha256 != authorization.authorization_sha256
    ):
        raise Q03OrchestrationError("STAGE_DISPATCH_APPROVAL_BINDING_MISMATCH")


class Q03RunJournal:
    """Create-only artifacts and an fsynced hash chain for resumable stage state."""

    def __init__(self, run_directory: str | Path) -> None:
        self.run_directory = Path(run_directory)
        self.journal_path = self.run_directory / "stage-journal.jsonl"
        self.artifact_directory = self.run_directory / "artifacts"

    @classmethod
    def initialize(
        cls,
        *,
        run_directory: str | Path,
        run_id: str,
        config_path: str | Path,
        inputs_path: str | Path,
    ) -> tuple["Q03RunJournal", dict[str, Any]]:
        if not RUN_ID_RE.fullmatch(run_id):
            raise Q03OrchestrationError("run_id must use letters, digits, dot, underscore or hyphen")
        config_file = Path(config_path).resolve(strict=True)
        inputs_file = Path(inputs_path).resolve(strict=True)
        try:
            config_raw = config_file.read_bytes()
        except OSError as exc:
            raise Q03OrchestrationError("pilot config is unavailable") from exc
        config = _load_json(config_raw, "pilot config")
        _validate_scheduler_endpoint_binding(config)
        preflight = evaluate_config(config)
        if config.get("question", {}).get("question_id") != Q03_QUESTION_ID:
            raise Q03OrchestrationError("pilot config is not bound to frozen Q03")
        visible, projection_sha, input_sha = load_q03_gold_free_input(inputs_file)
        target = Path(run_directory)
        if target.exists() or target.is_symlink():
            raise Q03OrchestrationError("run directory already exists; refusing to overwrite")
        target.mkdir(mode=0o700, parents=True, exist_ok=False)
        os.chmod(target, 0o700)
        artifact_dir = target / "artifacts"
        artifact_dir.mkdir(mode=0o700)
        journal = cls(target)
        initial = {
            "schema": JOURNAL_SCHEMA,
            "stage": "initialized",
            "run_id": run_id,
            "question_id": visible.question_id,
            "question_input_sha256": input_sha,
            "gold_free_projection_sha256": projection_sha,
            "config_sha256": _sha256(config_raw),
            "config_path": str(config_file),
            "inputs_path": str(inputs_file),
            "policy_sha256": config.get("dispatch_authorization", {}).get("policy_sha256"),
            "endpoint": config.get("freebase", {}).get("endpoint"),
            "artifact_name": None,
            "artifact_sha256": None,
            "authorization_reference": None,
            "authorization_sha256": None,
            "authorization_scope_sha256": None,
            "previous_checkpoint_sha256": None,
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        journal._create_initial(initial)
        return journal, {
            "status": "PREPARED_OFFLINE",
            "run_id": run_id,
            "question_id": visible.question_id,
            "question_input_sha256": input_sha,
            "projection_sha256": projection_sha,
            "config_sha256": initial["config_sha256"],
            "blockers": preflight["blockers"],
            "dispatch_attempted": False,
            "network_used": False,
        }

    def _create_initial(self, payload: Mapping[str, Any]) -> None:
        event = self._seal(payload)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(self.journal_path, flags, 0o600)
            try:
                data = _canonical(event) + b"\n"
                os.write(fd, data)
                os.fsync(fd)
            finally:
                os.close(fd)
            directory_fd = os.open(self.run_directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError as exc:
            raise Q03OrchestrationError("cannot create durable run journal") from exc

    @staticmethod
    def _seal(payload: Mapping[str, Any]) -> dict[str, Any]:
        record = dict(payload)
        record["checkpoint_sha256"] = _sha256(_canonical(record))
        return record

    def _read_events(self) -> list[dict[str, Any]]:
        try:
            info = self.journal_path.lstat()
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                raise Q03OrchestrationError("run journal is not a regular file")
            raw = self.journal_path.read_bytes()
        except OSError as exc:
            raise Q03OrchestrationError("run journal is unavailable") from exc
        if not raw.endswith(b"\n"):
            raise Q03OrchestrationError("run journal has a partial final record")
        events: list[dict[str, Any]] = []
        previous: str | None = None
        for line_no, line in enumerate(raw.splitlines(), start=1):
            event = _load_json(line, f"journal line {line_no}")
            if not isinstance(event, dict) or event.get("schema") != JOURNAL_SCHEMA:
                raise Q03OrchestrationError("run journal schema mismatch")
            digest = event.get("checkpoint_sha256")
            unsigned = {key: value for key, value in event.items() if key != "checkpoint_sha256"}
            if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest) or digest != _sha256(_canonical(unsigned)):
                raise Q03OrchestrationError("run journal checkpoint hash mismatch")
            if event.get("previous_checkpoint_sha256") != previous:
                raise Q03OrchestrationError("run journal hash chain is broken")
            if not events:
                if event.get("stage") != "initialized" or previous is not None:
                    raise Q03OrchestrationError("run journal must begin with initialization")
            else:
                prior = events[-1]
                if any(event.get(key) != prior.get(key) for key in (
                    "run_id", "question_id", "question_input_sha256", "gold_free_projection_sha256",
                    "config_sha256", "config_path", "inputs_path",
                )):
                    raise Q03OrchestrationError("run journal identity changed between checkpoints")
                if prior.get("stage") in TERMINAL_STAGES:
                    raise Q03OrchestrationError("run journal is terminal and cannot resume")
                if event.get("stage") == "execution_incomplete" and prior.get("stage") != "plan_pinned":
                    raise Q03OrchestrationError("incomplete execution can only follow a pinned plan")
                prior_index = STAGES.index(prior["stage"])
                next_stage = STAGES[prior_index + 1] if prior_index + 1 < len(STAGES) else None
                if event.get("stage") not in {next_stage, "execution_incomplete", "blocked"}:
                    raise Q03OrchestrationError("run journal has an invalid stage transition")
            name = event.get("artifact_name")
            artifact_hash = event.get("artifact_sha256")
            if name is not None:
                if not isinstance(name, str) or not ARTIFACT_NAME_RE.fullmatch(name):
                    raise Q03OrchestrationError("journal artifact name is unsafe")
                path = self.artifact_directory / name
                try:
                    artifact_info = path.lstat()
                    artifact_raw = path.read_bytes()
                except OSError as exc:
                    raise Q03OrchestrationError("journal artifact is missing") from exc
                if stat.S_ISLNK(artifact_info.st_mode) or not stat.S_ISREG(artifact_info.st_mode):
                    raise Q03OrchestrationError("journal artifact is not a regular file")
                if _sha256(artifact_raw) != artifact_hash:
                    raise Q03OrchestrationError("journal artifact hash mismatch")
            elif artifact_hash is not None:
                raise Q03OrchestrationError("journal artifact hash has no artifact file")
            previous = digest
            events.append(event)
        if not events:
            raise Q03OrchestrationError("run journal is empty")
        return events

    @property
    def latest(self) -> dict[str, Any]:
        return self._read_events()[-1]

    @property
    def latest_checkpoint_sha256(self) -> str:
        return str(self.latest["checkpoint_sha256"])

    def status(self) -> dict[str, Any]:
        events = self._read_events()
        latest = events[-1]
        current_config = Path(latest["config_path"]).read_bytes()
        current_projection = Path(latest["inputs_path"]).read_bytes()
        identity_ok = (
            _sha256(current_config) == latest["config_sha256"]
            and _sha256(current_projection) == latest["gold_free_projection_sha256"]
        )
        if not identity_ok:
            raise Q03OrchestrationError("CONFIG_OR_GOLD_FREE_INPUT_CHANGED; start a new run")
        try:
            visible, projection_sha, input_sha = load_q03_gold_free_input(latest["inputs_path"])
        except Q03OrchestrationError:
            raise
        if visible.question_id != latest["question_id"] or projection_sha != latest["gold_free_projection_sha256"] or input_sha != latest["question_input_sha256"]:
            raise Q03OrchestrationError("RUN_GOLD_FREE_QUESTION_BINDING_MISMATCH")
        stage = latest["stage"]
        if stage in TERMINAL_STAGES:
            next_stage = None
        else:
            index = STAGES.index(stage)
            next_stage = STAGES[index + 1] if index + 1 < len(STAGES) else None
        return {
            "status": "TERMINAL_BLOCKED" if stage in TERMINAL_STAGES else "RESUMABLE_OFFLINE",
            "run_id": latest["run_id"],
            "question_id": latest["question_id"],
            "stage": stage,
            "next_stage": next_stage,
            "checkpoint_count": len(events),
            "latest_checkpoint_sha256": latest["checkpoint_sha256"],
            "config_sha256": latest["config_sha256"],
            "question_input_sha256": latest["question_input_sha256"],
            "dispatch_attempted": False,
            "network_used": False,
        }

    def advance(
        self,
        *,
        stage: str,
        artifact_name: str,
        artifact: Mapping[str, Any],
        trusted_evidence_verifier: Callable[[str, Mapping[str, Any], str], bool] | None,
        authorization: StageAuthorization | None = None,
        trusted_authorization_verifier: Callable[[StageAuthorization], bool] | None = None,
    ) -> dict[str, Any]:
        """Append one verified stage artifact; dispatch phases need separate approval."""
        if stage not in {*STAGES[1:], *TERMINAL_STAGES}:
            raise Q03OrchestrationError("unknown run stage")
        if not ARTIFACT_NAME_RE.fullmatch(artifact_name):
            raise Q03OrchestrationError("artifact name is unsafe")
        if not isinstance(artifact, Mapping):
            raise Q03OrchestrationError("stage artifact must be a JSON object")
        if not callable(trusted_evidence_verifier):
            raise Q03OrchestrationError("TRUSTED_STAGE_EVIDENCE_VERIFIER_MISSING")
        artifact_bytes = _canonical(artifact)
        artifact_hash = _sha256(artifact_bytes)
        try:
            accepted = trusted_evidence_verifier(stage, artifact, artifact_hash)
        except Exception:
            accepted = False
        if accepted is not True:
            raise Q03OrchestrationError("STAGE_EVIDENCE_UNVERIFIED")

        with self.journal_path.open("rb") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                current = self._read_events()
                latest = current[-1]
                if latest["stage"] in TERMINAL_STAGES:
                    raise Q03OrchestrationError("run journal is terminal")
                expected = STAGES[STAGES.index(latest["stage"]) + 1] if latest["stage"] in STAGES[:-1] else None
                if stage not in {expected, "execution_incomplete", "blocked"}:
                    raise Q03OrchestrationError("stage does not follow the latest verified checkpoint")
                authorization_scope: str | None = None
                if stage in {"discovery_captured", "execution_complete", "execution_incomplete"}:
                    authorization_scope = "discovery" if stage == "discovery_captured" else "execution"
                elif stage == "blocked" and latest.get("stage") == "initialized" and authorization is not None:
                    authorization_scope = "discovery"
                elif stage == "blocked" and latest.get("stage") == "plan_pinned" and authorization is not None:
                    authorization_scope = "execution"
                if authorization_scope is not None:
                    config_raw = Path(latest["config_path"]).read_bytes()
                    config_value = _load_json(config_raw, "pilot config")
                    policy_hash = latest.get("policy_sha256")
                    if not isinstance(policy_hash, str) or not SHA256_RE.fullmatch(policy_hash):
                        raise Q03OrchestrationError("PINNED_TRANSPORT_POLICY_HASH_MISSING")
                    auth = verify_stage_authorization(
                        authorization,
                        stage=authorization_scope,
                        run_id=latest["run_id"],
                        question_id=latest["question_id"],
                        config_sha256=latest["config_sha256"],
                        policy_sha256=policy_hash,
                        endpoint=config_value.get("freebase", {}).get("endpoint"),
                        previous_checkpoint_sha256=latest["checkpoint_sha256"],
                        trusted_verifier=trusted_authorization_verifier,
                    )
                else:
                    auth = None
                target = self.artifact_directory / artifact_name
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
                if hasattr(os, "O_NOFOLLOW"):
                    flags |= os.O_NOFOLLOW
                try:
                    fd = os.open(target, flags, 0o600)
                    try:
                        os.write(fd, artifact_bytes)
                        os.fsync(fd)
                    finally:
                        os.close(fd)
                    dirfd = os.open(self.artifact_directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                    try:
                        os.fsync(dirfd)
                    finally:
                        os.close(dirfd)
                except OSError as exc:
                    raise Q03OrchestrationError("cannot create immutable stage artifact") from exc
                payload = {
                    **{key: latest[key] for key in (
                        "schema", "run_id", "question_id", "question_input_sha256",
                        "gold_free_projection_sha256", "config_sha256", "config_path", "inputs_path",
                        "policy_sha256", "endpoint",
                    )},
                    "stage": stage,
                    "artifact_name": artifact_name,
                    "artifact_sha256": artifact_hash,
                    "authorization_reference": auth.authorization_reference if auth else None,
                    "authorization_sha256": auth.authorization_sha256 if auth else None,
                    "authorization_scope_sha256": auth.scope_sha256 if auth else None,
                    "previous_checkpoint_sha256": latest["checkpoint_sha256"],
                    "created_at_utc": datetime.now(timezone.utc).isoformat(),
                }
                event = self._seal(payload)
                with self.journal_path.open("ab") as journal_file:
                    os.fchmod(journal_file.fileno(), 0o600)
                    journal_file.write(_canonical(event) + b"\n")
                    journal_file.flush()
                    os.fsync(journal_file.fileno())
                return self.status()
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def build_relation_discovery_queries(question_input: GoldFreePlanInput, *, limit: int = 100) -> tuple[dict[str, str], ...]:
    """Build the same root head/tail candidate shape used by CoR relation_search."""
    if not isinstance(question_input, GoldFreePlanInput):
        raise Q03OrchestrationError("GoldFreePlanInput is required")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise Q03OrchestrationError("discovery result limit must be between 1 and the pilot row cap")
    queries: list[dict[str, str]] = []
    for topic_index, topic in enumerate(question_input.topic_entity_ids, start=1):
        if not re.fullmatch(r"m\.[A-Za-z0-9_]+", topic):
            raise Q03OrchestrationError("topic entity is not a canonical Freebase ID")
        for direction in ("forward", "reverse"):
            triple = f"ns:{topic} ?relation ?x ." if direction == "forward" else f"?x ?relation ns:{topic} ."
            query = (
                "PREFIX ns: <http://rdf.freebase.com/ns/>\n"
                "SELECT DISTINCT ?relation WHERE {\n"
                f"  GRAPH <{FREEBASE_GRAPH_IRI}> {{ {triple} }}\n"
                "}\n"
                f"LIMIT {limit}"
            )
            queries.append({
                "query_id": f"topic-{topic_index:02d}-{direction}",
                "topic_entity_id": topic,
                "direction": direction,
                "query": query,
            })
    return tuple(queries)


def _artifact_for_event(journal: Q03RunJournal, event: Mapping[str, Any]) -> dict[str, Any]:
    name = event.get("artifact_name")
    if not isinstance(name, str):
        raise Q03OrchestrationError("stage checkpoint has no artifact")
    raw = (journal.artifact_directory / name).read_bytes()
    value = _load_json(raw, f"stage artifact {name}")
    if not isinstance(value, dict):
        raise Q03OrchestrationError("stage artifact root must be an object")
    return value


def _current_config(journal: Q03RunJournal) -> dict[str, Any]:
    latest = journal.latest
    raw = Path(latest["config_path"]).read_bytes()
    if _sha256(raw) != latest["config_sha256"]:
        raise Q03OrchestrationError("CONFIG_CHANGED; create a new run")
    parsed = _load_json(raw, "pilot config")
    if not isinstance(parsed, dict):
        raise Q03OrchestrationError("pilot config root must be an object")
    return parsed


def _live_pilot_config_from_mapping(raw: Mapping[str, Any]) -> LivePilotConfig:
    question = raw.get("question")
    freebase = raw.get("freebase")
    limits = raw.get("proposed_limits_not_authorized")
    selection = raw.get("relation_selection")
    auth = raw.get("dispatch_authorization")
    evidence_store = raw.get("evidence_store")
    if not all(isinstance(item, Mapping) for item in (question, freebase, limits, selection, auth, evidence_store)):
        raise Q03OrchestrationError("PILOT_CONFIG_SECTION_INVALID")
    allowlist = freebase.get("exact_endpoint_allowlist")
    return LivePilotConfig(
        gold_free_projection_sha256=question.get("gold_free_projection_sha256"),
        gold_free_question_input_sha256=question.get("question_input_sha256"),
        endpoint=freebase.get("endpoint"),
        allowed_host=freebase.get("allowed_host"),
        endpoint_allowlist=tuple(allowlist) if isinstance(allowlist, list) else None,
        transport_security_mode=freebase.get("transport_security_mode"),
        ssh_tunnel_binding=freebase.get("ssh_tunnel_binding") if isinstance(freebase.get("ssh_tunnel_binding"), Mapping) else None,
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
        transport_policy_sha256=auth.get("policy_sha256"),
        live_dispatch_enabled=raw.get("live_dispatch_enabled") is True,
        authorization_reference=auth.get("owner_approval_reference"),
    )


def run_q03_discovery_stage(
    *,
    journal: Q03RunJournal,
    question_input: GoldFreePlanInput,
    dataset_manifest: Mapping[str, Any] | None = None,
    policy: SparqlTransportPolicy,
    client: Any,
    dispatch_approval: LiveDispatchApproval,
    trusted_dispatch_verifier: Callable[[LiveDispatchApproval, SparqlTransportPolicy], bool] | None,
    stage_authorization: StageAuthorization | None,
    trusted_stage_authorization_verifier: Callable[[StageAuthorization], bool] | None,
    trusted_discovery_capture_verifier: Callable[[RelationDiscoveryArtifact, Mapping[str, Any]], bool] | None,
    ledger: JsonlAttemptLedger,
    capture_store: FileResponseCaptureStore,
) -> dict[str, Any]:
    """Run the four bounded CoR root candidate queries under discovery-only approval."""
    latest = journal.latest
    if latest.get("stage") != "initialized":
        raise Q03OrchestrationError("discovery stage requires an initialized run")
    if type(client) is not ProductionSparqlHttpClient or client.trusted_channel_transport is not True:
        raise Q03OrchestrationError("REAL_DISCOVERY_REQUIRES_BUILTIN_VERIFIED_PRODUCTION_TRANSPORT")
    if question_input.question_id != latest.get("question_id") or gold_free_input_sha256(question_input) != latest.get("question_input_sha256"):
        raise Q03OrchestrationError("discovery question differs from the pinned gold-free Q03 input")
    config_value = _current_config(journal)
    _validate_scheduler_endpoint_binding(config_value)
    expected_policy = latest.get("policy_sha256")
    freebase_config = config_value.get("freebase", {})
    scheduler_config = config_value.get("scheduler_observation", {})
    dataset_config = config_value.get("self_hosted_virtuoso", {})
    try:
        manifest_document, manifest_sha256 = validate_dataset_manifest(
            dataset_manifest,
            expected_job_id=scheduler_config.get("job_id", ""),
            expected_compute_host=scheduler_config.get("compute_host", ""),
            expected_graph_iri=freebase_config.get("named_graph_iri", FREEBASE_GRAPH_IRI),
        )
    except NsccPbsEvidenceError as exc:
        raise Q03OrchestrationError(f"DISCOVERY_DATASET_MANIFEST_INVALID:{exc}") from exc
    consistency = manifest_document.get("database_consistency")
    if consistency == "metadata_only" or (
        consistency == "live_non_atomic_hash"
        and dataset_config.get("owner_accepted_consistency_limitation") is not True
    ):
        raise Q03OrchestrationError("DISCOVERY_DATASET_CONSISTENCY_LIMITATION_NOT_ACCEPTED")
    if (
        manifest_document.get("db_root") != dataset_config.get("database_root")
        or manifest_document.get("source_archive", {}).get("path") != dataset_config.get("source_archive_path")
        or manifest_sha256 != freebase_config.get("dataset_manifest_sha256")
    ):
        raise Q03OrchestrationError("DISCOVERY_DATASET_MANIFEST_CONFIG_MISMATCH")
    pinned_hashes = {
        "source_archive_sha256": manifest_document.get("source_archive", {}).get("sha256"),
        "launcher_sha256": manifest_document.get("launcher_sha256"),
        "virtuoso_script_sha256": manifest_document.get("virtuoso_script_sha256"),
        "virtuoso_config_sha256": manifest_document.get("virtuoso_config_sha256"),
        "extraction_log_sha256": manifest_document.get("extraction_log_sha256"),
    }
    if any(dataset_config.get(name) != digest for name, digest in pinned_hashes.items()):
        raise Q03OrchestrationError("DISCOVERY_SOURCE_OR_LAUNCHER_HASHES_NOT_PINNED")
    pinned_paths = {
        "active_foreground_launcher_path": manifest_document.get("launcher_path"),
        "virtuoso_python_path": manifest_document.get("virtuoso_script_path"),
        "virtuoso_config_path": manifest_document.get("virtuoso_config_path"),
        "extraction_log_path": manifest_document.get("extraction_log_path"),
    }
    if any(dataset_config.get(name) != path for name, path in pinned_paths.items()):
        raise Q03OrchestrationError("DISCOVERY_LAUNCHER_OR_CONFIG_PATH_MISMATCH")
    if dataset_config.get("snapshot_identity_kind") == "local_manifest_fingerprint" and (
        freebase_config.get("snapshot_sha256") != manifest_sha256
        or dataset_config.get("owner_accepted_consistency_limitation") is not True
    ):
        raise Q03OrchestrationError("DISCOVERY_LOCAL_DATASET_FINGERPRINT_NOT_ACCEPTED")
    try:
        configured_tunnel = SshTunnelBinding(**freebase_config["ssh_tunnel_binding"])
    except (KeyError, TypeError, ValueError):
        raise Q03OrchestrationError("DISCOVERY_SCHEDULER_TUNNEL_BINDING_INVALID") from None
    _validate_q03_discovery_policy(policy)
    if (
        policy.policy_sha256 != expected_policy
        or policy.endpoint != freebase_config.get("endpoint")
        or policy.ssh_tunnel_binding != configured_tunnel
        or policy.scheduler_job_id != config_value.get("scheduler_observation", {}).get("job_id")
        or policy.scheduler_compute_host != config_value.get("scheduler_observation", {}).get("compute_host")
        or policy.named_graph_iri != freebase_config.get("named_graph_iri")
        or policy.dataset_manifest_sha256 != freebase_config.get("dataset_manifest_sha256")
        or not SHA256_RE.fullmatch(str(policy.dataset_manifest_sha256 or ""))
        or policy.ssh_tunnel_binding.pbs_job_id != policy.scheduler_job_id
        or policy.transport_security_mode != "ssh_local_tunnel"
    ):
        raise Q03OrchestrationError("DISCOVERY_POLICY_OR_ENDPOINT_NOT_PINNED_TO_RUN")
    if not isinstance(ledger, JsonlAttemptLedger) or not isinstance(capture_store, FileResponseCaptureStore):
        raise Q03OrchestrationError("DISCOVERY_REQUIRES_DURABLE_LEDGER_AND_CAPTURE_STORE")
    if not callable(trusted_discovery_capture_verifier):
        raise Q03OrchestrationError("TRUSTED_DISCOVERY_CAPTURE_VERIFIER_MISSING")
    auth = verify_stage_authorization(
        stage_authorization,
        stage="discovery",
        run_id=latest["run_id"],
        question_id=latest["question_id"],
        config_sha256=latest["config_sha256"],
        policy_sha256=policy.policy_sha256,
        endpoint=policy.endpoint,
        previous_checkpoint_sha256=latest["checkpoint_sha256"],
        trusted_verifier=trusted_stage_authorization_verifier,
    )
    verify_dispatch_stage_binding(dispatch_approval, auth)
    shared_budget = SharedSparqlBudget(policy)
    transport = GatedSparqlTransport(
        client,
        policy=policy,
        budget=shared_budget,
        question_id=question_input.question_id,
        method="discovery",
        run_id=latest["run_id"],
        ledger=ledger,
        capture_store=capture_store,
        dispatch_approval=dispatch_approval,
        trusted_approval_verifier=trusted_dispatch_verifier,
        phase_name="discovery",
        phase_scope_sha256=auth.scope_sha256,
        phase_attempt_cap=auth.max_physical_attempts,
    )
    query_specs = build_relation_discovery_queries(question_input, limit=100)
    query_evidence: list[DiscoveryQueryEvidence] = []
    for ordinal, spec in enumerate(query_specs, start=1):
        query = spec["query"]
        result = transport(query)
        rows = result.get("rows")
        if not isinstance(rows, list):
            raise Q03OrchestrationError("DISCOVERY_RESPONSE_ROWS_INVALID")
        attempts = [item for item in transport.attempts if item.get("logical_query_no") == ordinal]
        if len(attempts) != 1 or attempts[0].get("outcome") != "completed":
            raise Q03OrchestrationError("DISCOVERY_PHYSICAL_ATTEMPT_ACCOUNTING_INVALID")
        attempt = attempts[0]
        response_hash = attempt.get("response_sha256")
        response_ref = attempt.get("response_capture_ref")
        if not isinstance(response_hash, str) or not isinstance(response_ref, str):
            raise Q03OrchestrationError("DISCOVERY_CAPTURE_REFERENCE_MISSING")
        response_bytes = capture_store.read_verified(
            response_ref,
            response_hash,
            max_bytes=policy.max_response_bytes,
        )
        raw_response = _load_json(response_bytes, "captured discovery response")
        candidate_ids = sorted(set(_normalize_response_relation_id(
            binding.get("value") if isinstance(binding, Mapping) else None
        ) for row in rows if isinstance(row, Mapping)
            for key, binding in row.items() if key.casefold() in {"relation", "predicate"}
            if isinstance(_normalize_response_relation_id(binding.get("value") if isinstance(binding, Mapping) else None), str)))
        # The relation evidence constructor independently re-extracts candidates
        # from the raw response bytes and rejects any mismatch.
        complete = _discovery_response_complete(len(rows), attempt.get("response_body_truncated"))
        context_hash = _sha256(_canonical({
            "question_input_sha256": latest["question_input_sha256"],
            "topic_entity_id": spec["topic_entity_id"],
            "prior_relation_chain": [],
        }))
        query_evidence.append(DiscoveryQueryEvidence.capture(
            query_id=spec["query_id"],
            topic_entity_id=spec["topic_entity_id"],
            path_context_sha256=context_hash,
            direction=Direction.FORWARD if spec["direction"] == "forward" else Direction.REVERSE,
            query_text=query,
            response_bytes=response_bytes,
            status="ok",
            completeness=CompletenessState.COMPLETE if complete else CompletenessState.TRUNCATED,
            captured_row_count=len(rows),
            reported_row_count=len(rows) if complete else None,
            physical_attempts=1,
            candidate_relation_ids=tuple(candidate_ids),
            kg_snapshot_id=policy.kg_snapshot_id or "",
            kg_snapshot_sha256=policy.kg_snapshot_sha256 or "",
        ))
        del raw_response
        if not complete:
            # A LIMIT-sized or byte-truncated result cannot establish the full
            # direction. Stop before spending the remaining physical attempts.
            break
    manifest = transport.capture_manifest(question_input_sha256=latest["question_input_sha256"])
    artifact = create_relation_discovery_artifact(
        question_input=question_input,
        kg_snapshot_id=policy.kg_snapshot_id or "",
        kg_snapshot_sha256=policy.kg_snapshot_sha256 or "",
        origin="captured_runtime",
        capture_run_id=latest["run_id"],
        capture_code_sha256=_sha256(Path(__file__).read_bytes()),
        endpoint_url=policy.endpoint,
        source_provenance_ref=policy.source_provenance_ref,
        transport_security_mode=policy.transport_security_mode,
        tunnel_binding_sha256=(policy.ssh_tunnel_binding.binding_sha256 if policy.ssh_tunnel_binding else None),
        queries=query_evidence,
        selected=(),
        selector_id="cor-root-candidate-discovery",
        selection_config_sha256=policy.policy_sha256,
    )
    if sum(bool(attempt.get("dispatched")) for attempt in transport.attempts) > auth.max_physical_attempts:
        raise Q03OrchestrationError("DISCOVERY_STAGE_ATTEMPT_CAP_EXCEEDED")
    try:
        capture_ok = trusted_discovery_capture_verifier(artifact, manifest)
    except Exception:
        capture_ok = False
    if capture_ok is not True:
        raise Q03OrchestrationError("DISCOVERY_CAPTURE_PROVENANCE_UNVERIFIED")
    attempted_query_ids = [item.query_id for item in query_evidence]
    planned_query_ids = [item["query_id"] for item in query_specs]
    checkpoint = {
        "discovery_artifact": artifact.to_dict(),
        "capture_manifest": manifest,
        "planned_query_ids": planned_query_ids,
        "unattempted_query_ids": [item for item in planned_query_ids if item not in attempted_query_ids],
    }
    if not artifact.complete:
        checkpoint["status"] = "INCOMPLETE"
        journal.advance(
            stage="blocked",
            artifact_name="discovery-incomplete.json",
            artifact=checkpoint,
            trusted_evidence_verifier=lambda _stage, value, _digest: (
                value == checkpoint
                and value.get("status") == "INCOMPLETE"
                and trusted_discovery_capture_verifier(artifact, manifest) is True
            ),
            authorization=auth,
            trusted_authorization_verifier=trusted_stage_authorization_verifier,
        )
        raise Q03OrchestrationError("DISCOVERY_INCOMPLETE; candidate evidence is captured but cannot ground a plan")
    return journal.advance(
        stage="discovery_captured",
        artifact_name="discovery-capture.json",
        artifact=checkpoint,
        trusted_evidence_verifier=lambda _stage, value, _digest: (
            value == checkpoint and trusted_discovery_capture_verifier(artifact, manifest) is True
        ),
        authorization=auth,
        trusted_authorization_verifier=trusted_stage_authorization_verifier,
    )


def review_q03_selection(
    *,
    journal: Q03RunJournal,
    decision: ReviewedSelectionDecision,
    trusted_selection_verifier: Callable[[ReviewedSelectionDecision, RelationDiscoveryArtifact], bool] | None,
    trusted_capture_manifest_verifier: Callable[[Mapping[str, Any], str], bool] | None,
) -> dict[str, Any]:
    """Verify a human semantic selection against captured candidates, without inference."""
    latest = journal.latest
    if latest.get("stage") != "discovery_captured":
        raise Q03OrchestrationError("selection review requires captured relation candidates")
    if not callable(trusted_selection_verifier) or not callable(trusted_capture_manifest_verifier):
        raise Q03OrchestrationError("TRUSTED_SELECTION_OR_CAPTURE_VERIFIER_MISSING")
    discovery_bundle = _artifact_for_event(journal, latest)
    raw_artifact = RelationDiscoveryArtifact.from_dict(discovery_bundle.get("discovery_artifact"))
    manifest = discovery_bundle.get("capture_manifest")
    if not isinstance(manifest, Mapping):
        raise Q03OrchestrationError("DISCOVERY_CAPTURE_MANIFEST_MISSING")
    visible, _projection_sha, _input_sha = load_q03_gold_free_input(latest["inputs_path"])
    if decision.question_id != visible.question_id:
        raise Q03OrchestrationError("SELECTION_QUESTION_ID_MISMATCH")
    if decision.question_input_sha256 != gold_free_input_sha256(visible):
        raise Q03OrchestrationError("SELECTION_GOLD_FREE_INPUT_HASH_MISMATCH")
    enriched = create_relation_discovery_artifact(
        question_input=visible,
        kg_snapshot_id=raw_artifact.kg_snapshot_id,
        kg_snapshot_sha256=raw_artifact.kg_snapshot_sha256,
        origin=raw_artifact.origin,
        capture_run_id=raw_artifact.capture_run_id,
        capture_code_sha256=raw_artifact.capture_code_sha256,
        endpoint_url=raw_artifact.endpoint_url,
        source_provenance_ref=raw_artifact.source_provenance_ref,
        transport_security_mode=raw_artifact.transport_security_mode,
        tunnel_binding_sha256=raw_artifact.tunnel_binding_sha256,
        queries=raw_artifact.queries,
        selected=decision.selected_relations,
        selector_id="reviewed-gold-free-semantic-selection",
        selection_config_sha256=decision.review_record_sha256,
        selection_response_sha256=decision.decision_sha256,
    )
    capture_verifier = transport_capture_manifest_verifier(manifest, trusted_capture_manifest_verifier)
    try:
        capture_ok = capture_verifier(enriched)
        selection_ok = trusted_selection_verifier(decision, enriched)
    except Exception:
        capture_ok = selection_ok = False
    if capture_ok is not True or selection_ok is not True:
        raise Q03OrchestrationError("REVIEWED_SELECTION_OR_CAPTURE_PROVENANCE_UNVERIFIED")
    checkpoint = {
        "discovery_artifact": enriched.to_dict(),
        "capture_manifest": dict(manifest),
        "selection_decision": decision.to_dict(),
    }
    return journal.advance(
        stage="selection_reviewed",
        artifact_name="reviewed-selection.json",
        artifact=checkpoint,
        trusted_evidence_verifier=lambda _stage, _value, _digest: (
            trusted_selection_verifier(decision, enriched) is True and capture_verifier(enriched) is True
        ),
    )


def pin_q03_typed_plan(
    *,
    journal: Q03RunJournal,
    trusted_selection_verifier: Callable[[ReviewedSelectionDecision, RelationDiscoveryArtifact], bool] | None,
    trusted_capture_manifest_verifier: Callable[[Mapping[str, Any], str], bool] | None,
    trusted_outcome_verifier: Callable[[GroundedPlanOutcome, RelationDiscoveryArtifact], bool] | None,
) -> GroundedPlanOutcome:
    """Compile and pin only a REAL_GROUNDED reviewed typed plan."""
    latest = journal.latest
    if latest.get("stage") != "selection_reviewed":
        raise Q03OrchestrationError("plan pinning requires a verified selection-review checkpoint")
    if not all(callable(item) for item in (
        trusted_selection_verifier, trusted_capture_manifest_verifier, trusted_outcome_verifier,
    )):
        raise Q03OrchestrationError("TRUSTED_REAL_GROUNDING_VERIFIERS_MISSING")
    bundle = _artifact_for_event(journal, latest)
    artifact = RelationDiscoveryArtifact.from_dict(bundle.get("discovery_artifact"))
    decision = ReviewedSelectionDecision.from_dict(bundle.get("selection_decision"))
    manifest = bundle.get("capture_manifest")
    visible, _projection_sha, _input_sha = load_q03_gold_free_input(latest["inputs_path"])
    capture_verifier = transport_capture_manifest_verifier(manifest, trusted_capture_manifest_verifier)
    outcome = select_and_build_grounded_plan(
        question_input=visible,
        discovery_artifact=artifact,
        decision=decision,
        capture_verifier=capture_verifier,
        decision_verifier=trusted_selection_verifier,
    )
    if outcome.status != GroundingStatus.REAL_GROUNDED or outcome.plan is None or outcome.plan_sha256 != outcome.plan.sha256:
        raise Q03OrchestrationError(f"PLAN_NOT_REAL_GROUNDED:{outcome.reason_code or outcome.status.value}")
    try:
        attested = trusted_outcome_verifier(outcome, artifact)
    except Exception:
        attested = False
    if attested is not True:
        raise Q03OrchestrationError("GROUNDED_PLAN_ATTESTATION_UNVERIFIED")
    payload = outcome.to_dict()
    journal.advance(
        stage="plan_pinned",
        artifact_name="pinned-plan.json",
        artifact=payload,
        trusted_evidence_verifier=lambda _stage, value, _digest: (
            value == payload
            and value.get("grounding_status") == GroundingStatus.REAL_GROUNDED.value
            and value.get("plan_sha256") == outcome.plan.sha256
            and trusted_outcome_verifier(outcome, artifact) is True
        ),
    )
    return outcome


def _arm_trace(
    *,
    question_id: str,
    run_id: str,
    method: str,
    policy: SparqlTransportPolicy,
    transport: GatedSparqlTransport,
    result: ExecutionResult,
    plan: Any,
    elapsed_ms: float,
) -> dict[str, Any]:
    execution_id = f"{run_id}-{method}"
    trace = TraceRecorder(
        dataset="cwq50_frozen_q03",
        question_id=question_id,
        cohort_hash=FROZEN_CWQ50_MANIFEST_SHA256,
        method=method,
        run_id=execution_id,
        config_hash=policy.policy_sha256,
    )
    append_execution_events(result, trace)
    for attempt in transport.attempts:
        outcome = attempt.get("outcome")
        if outcome in {"failed", "timeout", "retryable_http_failure", "redirect_rejected"}:
            trace_outcome = "failed"
        elif outcome in {"completed", "denied_before_dispatch"}:
            trace_outcome = outcome
        else:
            trace_outcome = "unknown"
        trace.record_request_attempt(
            service="sparql",
            request_id=attempt["request_id"],
            attempt_no=attempt["attempt_no"],
            outcome=trace_outcome,
            parent_operation_id=execution_id,
            latency_ms=attempt.get("latency_ms", 0.0),
            cost_usd=attempt.get("cost_usd", 0.0),
            cost_source="approved_quota_evidence",
            failure_reason=attempt.get("failure_code"),
            query_sha256=attempt.get("request_sha256"),
        )
    attempts = [dict(item) for item in transport.attempts]
    trace.record_accounting(
        llm_requests=0,
        sparql_attempts=len(attempts),
        retries=sum(bool(item.get("retry")) for item in attempts),
        input_tokens=0,
        output_tokens=0,
        latency_ms=elapsed_ms,
        cost_usd=sum(float(item.get("cost_usd", 0.0)) for item in attempts),
        cost_source="approved_quota_evidence",
    )
    trace.finish(terminal_status=trace_state(result.state))
    trace_events = list(trace.events)
    trace_errors = validate_trace_events(trace_events)
    if trace_errors:
        raise Q03OrchestrationError("GENERATED_TRACE_INVALID:" + ",".join(trace_errors))
    try:
        typed_rows = _typed_result_rows(result, plan)
    except Exception as exc:
        raise Q03OrchestrationError("TYPED_RESULT_PROVENANCE_INVALID") from exc
    answer_ids: list[str] = []
    if result.state == CompletenessState.COMPLETE:
        for row in typed_rows:
            value = row.get("bindings", {}).get(plan.answer.name)
            if not isinstance(value, Mapping) or value.get("kind") != "uri" or not isinstance(value.get("value"), str):
                raise Q03OrchestrationError("Q03_ANSWER_BINDING_MUST_BE_TYPED_URI")
            answer_ids.append(value["value"])
    return {
        "method": method,
        "run_id": execution_id,
        "plan_sha256": result.plan_sha256,
        "completeness": result.state.value,
        "typed_result_rows": typed_rows,
        "answer_ids": list(dict.fromkeys(answer_ids)),
        "ranked_answer_ids": None,
        "attempts": attempts,
        "trace_events": trace_events,
        "trace_sha256": _sha256(_canonical(trace_events)),
        "elapsed_ms_this_process": elapsed_ms,
        "accounting": {
            "llm_requests": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "sparql_attempts": len(attempts),
            "sparql_dispatched": sum(bool(item.get("dispatched")) for item in attempts),
            "retries": sum(bool(item.get("retry")) for item in attempts),
            "query_bytes": sum(int(item.get("query_bytes", 0)) for item in attempts),
            "physical_response_rows": sum(int(item.get("response_rows", 0)) for item in attempts),
            "response_bytes": sum(int(item.get("response_bytes", 0)) for item in attempts),
            "cost_usd": sum(float(item.get("cost_usd", 0.0)) for item in attempts),
        },
    }


def execute_q03_paired_stage(
    *,
    journal: Q03RunJournal,
    outcome: GroundedPlanOutcome,
    discovery_artifact: RelationDiscoveryArtifact,
    discovery_capture_manifest: Mapping[str, Any],
    pilot_config: LivePilotConfig,
    policy: SparqlTransportPolicy,
    client: Any,
    backend: Any,
    dispatch_approval: LiveDispatchApproval,
    trusted_dispatch_verifier: Callable[[LiveDispatchApproval, SparqlTransportPolicy], bool] | None,
    stage_authorization: StageAuthorization | None,
    trusted_stage_authorization_verifier: Callable[[StageAuthorization], bool] | None,
    trusted_outcome_verifier: Callable[[GroundedPlanOutcome, RelationDiscoveryArtifact], bool] | None,
    trusted_manifest_verifier: Callable[[Mapping[str, Any], str], bool] | None,
    trusted_owner_authorization_verifier: Callable[[Mapping[str, Any], LivePilotConfig], bool] | None,
    ledger: JsonlAttemptLedger,
    capture_store: FileResponseCaptureStore,
) -> dict[str, Any]:
    """Execute the same pinned REAL_GROUNDED plan through both bounded arms."""
    latest = journal.latest
    if latest.get("stage") != "plan_pinned":
        raise Q03OrchestrationError("paired execution requires a pinned plan checkpoint")
    pinned_outcome = _artifact_for_event(journal, latest)
    if type(client) is not ProductionSparqlHttpClient or client.trusted_channel_transport is not True:
        raise Q03OrchestrationError("REAL_EXECUTION_REQUIRES_BUILTIN_VERIFIED_PRODUCTION_TRANSPORT")
    if (
        outcome.status != GroundingStatus.REAL_GROUNDED
        or outcome.plan is None
        or outcome.plan_sha256 != outcome.plan.sha256
        or outcome.question_id != Q03_QUESTION_ID
        or discovery_artifact.origin != "captured_runtime"
        or outcome.artifact_sha256 != discovery_artifact.artifact_sha256
        or pinned_outcome != outcome.to_dict()
    ):
        raise Q03OrchestrationError("EXECUTION_REQUIRES_TRUSTED_REAL_GROUNDED_Q03_PLAN")
    events = journal._read_events()
    selection_event = next((item for item in reversed(events) if item.get("stage") == "selection_reviewed"), None)
    if selection_event is None:
        raise Q03OrchestrationError("PINNED_PLAN_SELECTION_CHECKPOINT_MISSING")
    selection_bundle = _artifact_for_event(journal, selection_event)
    if (
        selection_bundle.get("discovery_artifact") != discovery_artifact.to_dict()
        or selection_bundle.get("capture_manifest") != dict(discovery_capture_manifest)
    ):
        raise Q03OrchestrationError("EXECUTION_DISCOVERY_OR_CAPTURE_ARTIFACT_CHANGED")
    if latest.get("policy_sha256") != policy.policy_sha256 or latest.get("endpoint") != policy.endpoint:
        raise Q03OrchestrationError("EXECUTION_POLICY_OR_ENDPOINT_CHANGED_SINCE_RUN_INIT")
    if _live_pilot_config_from_mapping(_current_config(journal)) != pilot_config:
        raise Q03OrchestrationError("EXECUTION_CONFIG_OBJECT_DIFFERS_FROM_PINNED_CONFIG")
    if not all(isinstance(item, JsonlAttemptLedger) for item in (ledger,)) or not isinstance(capture_store, FileResponseCaptureStore):
        raise Q03OrchestrationError("EXECUTION_REQUIRES_DURABLE_LEDGER_AND_CAPTURE_STORE")
    try:
        outcome_ok = callable(trusted_outcome_verifier) and trusted_outcome_verifier(outcome, discovery_artifact) is True
    except Exception:
        outcome_ok = False
    if not outcome_ok:
        raise Q03OrchestrationError("GROUNDED_PLAN_ATTESTATION_UNVERIFIED")
    if not callable(trusted_manifest_verifier) or not callable(trusted_owner_authorization_verifier):
        raise Q03OrchestrationError("TRUSTED_CAPTURE_OR_OWNER_AUTHORIZATION_VERIFIER_MISSING")
    blockers = live_pilot_blockers(
        question_id=Q03_QUESTION_ID,
        outcome=outcome,
        discovery_artifact=discovery_artifact,
        config=pilot_config,
        trusted_outcome_verifier=trusted_outcome_verifier,
        transport_capture_manifest=discovery_capture_manifest,
        trusted_manifest_verifier=trusted_manifest_verifier,
        trusted_authorization_verifier=trusted_owner_authorization_verifier,
    )
    if blockers:
        raise Q03OrchestrationError("LIVE_PILOT_PREFLIGHT_BLOCKED:" + ",".join(blockers))
    auth = verify_stage_authorization(
        stage_authorization,
        stage="execution",
        run_id=latest["run_id"],
        question_id=latest["question_id"],
        config_sha256=latest["config_sha256"],
        policy_sha256=policy.policy_sha256,
        endpoint=policy.endpoint,
        previous_checkpoint_sha256=latest["checkpoint_sha256"],
        trusted_verifier=trusted_stage_authorization_verifier,
    )
    verify_dispatch_stage_binding(dispatch_approval, auth)
    if auth.max_physical_attempts > 6:
        raise Q03OrchestrationError("EXECUTION_STAGE_ATTEMPT_CAP_EXCEEDED")

    budget = SharedSparqlBudget(policy)
    arms: dict[str, dict[str, Any]] = {}
    for method, display_method in (
        ("control", "per_atom_control"),
        ("treatment", "conjunction_pushdown_treatment"),
    ):
        transport = GatedSparqlTransport(
            client,
            policy=policy,
            budget=budget,
            question_id=Q03_QUESTION_ID,
            method=method,
            run_id=latest["run_id"],
            ledger=ledger,
            capture_store=capture_store,
            dispatch_approval=dispatch_approval,
            trusted_approval_verifier=trusted_dispatch_verifier,
            phase_name="execution",
            phase_scope_sha256=auth.scope_sha256,
            phase_attempt_cap=auth.max_physical_attempts,
        )
        adapter = RelationalSparqlAdapter(
            backend or _FreebaseNamespaceBackend(),
            row_limit=pilot_config.max_response_rows or 100,
            query_executor=transport,
        )
        started = budget.clock()
        execution = RelationalExecutor(
            adapter,
            execution_id=f"{latest['run_id']}-{method}",
            conjunction_pushdown=(method == "treatment"),
        ).execute(outcome.plan)
        elapsed_ms = max(0.0, (budget.clock() - started) * 1000)
        arm = _arm_trace(
            question_id=Q03_QUESTION_ID,
            run_id=latest["run_id"],
            method=display_method,
            policy=policy,
            transport=transport,
            result=execution,
            plan=outcome.plan,
            elapsed_ms=elapsed_ms,
        )
        arm["transport_method"] = method
        arm["execution_result_sha256"] = _sha256(_canonical({
            "plan_sha256": execution.plan_sha256,
            "state": execution.state.value,
            "rows": [row.to_trace_dict() for row in execution.rows],
            "events": list(execution.events),
        }))
        arms[method] = arm

    control = arms["control"]
    treatment = arms["treatment"]
    both_complete = control["completeness"] == treatment["completeness"] == "complete"
    answers_equal = set(control["answer_ids"]) == set(treatment["answer_ids"])
    dispatched = sum(arm["accounting"]["sparql_dispatched"] for arm in arms.values())
    payload = {
        "schema": "cwq50.q03-paired-live-execution.v1",
        "origin": "captured_runtime",
        "run_id": latest["run_id"],
        "question_id": Q03_QUESTION_ID,
        "question_input_sha256": latest["question_input_sha256"],
        "plan_sha256": outcome.plan.sha256,
        "policy_sha256": policy.policy_sha256,
        "execution_authorization_scope_sha256": auth.scope_sha256,
        "execution_authorization_attempt_cap": auth.max_physical_attempts,
        "discovery_artifact_sha256": discovery_artifact.artifact_sha256,
        "discovery_capture_manifest_sha256": discovery_capture_manifest.get("manifest_sha256"),
        "same_pinned_plan_for_both_arms": control["plan_sha256"] == treatment["plan_sha256"] == outcome.plan.sha256,
        "both_arms_complete": both_complete,
        "typed_answer_set_equivalent": answers_equal if both_complete else None,
        "dispatch_accounting": {
            "physical_attempts": dispatched,
            "max_total_physical_attempts": policy.max_total_attempts,
            "max_discovery_physical_attempts": policy.attempt_cap("discovery"),
            "max_control_physical_attempts": policy.attempt_cap("control"),
            "max_treatment_physical_attempts": policy.attempt_cap("treatment"),
            "model_requests": 0,
            "model_tokens": 0,
            "cost_usd": sum(arm["accounting"]["cost_usd"] for arm in arms.values()),
        },
        "provenance_row_id_semantics": (
            "SPARQL JSON has no server row identifiers; row IDs in typed traces are local deterministic identifiers "
            "derived from captured bindings and query context, while raw response bytes remain separately captured."
        ),
        "arms": arms,
    }
    if not both_complete:
        journal.advance(
            stage="execution_incomplete",
            artifact_name="paired-execution-incomplete.json",
            artifact=payload,
            trusted_evidence_verifier=lambda _stage, value, _digest: value == payload and value.get("both_arms_complete") is False,
            authorization=auth,
            trusted_authorization_verifier=trusted_stage_authorization_verifier,
        )
        raise Q03OrchestrationError("PAIRED_EXECUTION_INCOMPLETE; run is terminal and cannot be scored")
    return journal.advance(
        stage="execution_complete",
        artifact_name="paired-execution.json",
        artifact=payload,
        trusted_evidence_verifier=lambda _stage, value, _digest: (
            value == payload
            and value.get("plan_sha256") == outcome.plan.sha256
            and value.get("same_pinned_plan_for_both_arms") is True
        ),
        authorization=auth,
        trusted_authorization_verifier=trusted_stage_authorization_verifier,
    )


def validate_q03_paired_execution(
    *,
    journal: Q03RunJournal,
    policy: SparqlTransportPolicy,
    ledger: JsonlAttemptLedger,
    capture_store: FileResponseCaptureStore,
) -> dict[str, Any]:
    """Reconcile paired traces, captures and physical request events before scoring."""
    latest = journal.latest
    if latest.get("stage") != "execution_complete":
        raise Q03OrchestrationError("validation requires a completed paired execution")
    pair = _artifact_for_event(journal, latest)
    errors: list[str] = []
    if pair.get("schema") != "cwq50.q03-paired-live-execution.v1" or pair.get("origin") != "captured_runtime":
        errors.append("PAIR_SCHEMA_OR_ORIGIN_INVALID")
    if pair.get("question_id") != Q03_QUESTION_ID or pair.get("question_input_sha256") != latest["question_input_sha256"]:
        errors.append("PAIR_QUESTION_BINDING_MISMATCH")
    if pair.get("policy_sha256") != policy.policy_sha256 or pair.get("plan_sha256") is None:
        errors.append("PAIR_POLICY_OR_PLAN_HASH_MISMATCH")
    stage_events = journal._read_events()
    plan_event = next((item for item in reversed(stage_events) if item.get("stage") == "plan_pinned"), None)
    if plan_event is None:
        errors.append("PINNED_PLAN_CHECKPOINT_MISSING")
        answer_variable = None
    else:
        plan_payload = _artifact_for_event(journal, plan_event)
        try:
            pinned_plan = RelationalPlan.from_dict(plan_payload["plan"])
            if pinned_plan.sha256 != pair.get("plan_sha256"):
                errors.append("PAIR_DOES_NOT_MATCH_PINNED_PLAN")
            answer_variable = pinned_plan.answer.name
        except Exception:
            errors.append("PINNED_PLAN_INVALID")
            answer_variable = None
    arms = pair.get("arms")
    if not isinstance(arms, Mapping) or set(arms) != {"control", "treatment"}:
        errors.append("PAIR_ARMS_MISSING")
        arms = {}
    all_arm_attempts: dict[str, Mapping[str, Any]] = {}
    for method, display_method in (("control", "per_atom_control"), ("treatment", "conjunction_pushdown_treatment")):
        arm = arms.get(method)
        if not isinstance(arm, Mapping):
            errors.append(f"{method.upper()}_ARM_INVALID")
            continue
        if arm.get("plan_sha256") != pair.get("plan_sha256") or arm.get("completeness") != "complete":
            errors.append(f"{method.upper()}_PLAN_OR_COMPLETENESS_INVALID")
        if arm.get("transport_method") != method or arm.get("ranked_answer_ids") is not None:
            errors.append(f"{method.upper()}_METHOD_OR_RANKING_EVIDENCE_INVALID")
        recomputed_answers: list[str] = []
        if answer_variable is not None:
            try:
                for typed_row in arm.get("typed_result_rows", []):
                    bindings = typed_row.get("bindings") if isinstance(typed_row, Mapping) else None
                    binding = bindings.get(answer_variable) if isinstance(bindings, Mapping) else None
                    if not isinstance(binding, Mapping) or binding.get("kind") != "uri":
                        raise ValueError("answer binding is not a typed URI")
                    recomputed_answers.append(normalize_entity_id(binding.get("value")))
                recomputed_answers = list(dict.fromkeys(recomputed_answers))
                recorded_answers = [normalize_entity_id(item) for item in arm.get("answer_ids", [])]
                if recorded_answers != recomputed_answers:
                    errors.append(f"{method.upper()}_ANSWER_IDS_DO_NOT_MATCH_TYPED_ROWS")
            except Exception:
                errors.append(f"{method.upper()}_TYPED_ANSWER_ROWS_INVALID")
        trace = arm.get("trace_events")
        if not isinstance(trace, list) or _sha256(_canonical(trace)) != arm.get("trace_sha256"):
            errors.append(f"{method.upper()}_TRACE_HASH_MISMATCH")
        elif validate_trace_events(trace):
            errors.append(f"{method.upper()}_TRACE_INVALID")
        attempts = arm.get("attempts")
        if not isinstance(attempts, list):
            errors.append(f"{method.upper()}_ATTEMPTS_MISSING")
            continue
        for item in attempts:
            if not isinstance(item, Mapping) or item.get("method") != method:
                errors.append(f"{method.upper()}_ATTEMPT_INVALID")
                continue
            request_id = item.get("request_id")
            if not isinstance(request_id, str) or request_id in all_arm_attempts:
                errors.append(f"{method.upper()}_REQUEST_ID_DUPLICATE_OR_INVALID")
                continue
            all_arm_attempts[request_id] = item
            if item.get("dispatched") is not True or item.get("outcome") != "completed" or item.get("retry") is not False:
                errors.append(f"{method.upper()}_ATTEMPT_NOT_COMPLETE_SINGLE_TRY")
            endpoint_host = policy.allowed_hostname
            if (
                item.get("endpoint_url") != policy.endpoint
                or item.get("allowed_hostname") != endpoint_host
                or item.get("final_url") != policy.endpoint
                or item.get("final_url_matches_allowlist") is not True
                or item.get("redirect_count") != 0
                or item.get("policy_sha256") != policy.policy_sha256
                or item.get("response_bytes", policy.max_response_bytes + 1) > policy.max_response_bytes
                or item.get("response_rows", policy.max_response_rows + 1) > policy.max_response_rows
                or item.get("query_bytes", policy.max_query_bytes + 1) > policy.max_query_bytes
                or item.get("phase_name") != "execution"
                or item.get("phase_scope_sha256") != pair.get("execution_authorization_scope_sha256")
                or item.get("phase_attempt_cap") != pair.get("execution_authorization_attempt_cap")
            ):
                errors.append(f"{method.upper()}_ATTEMPT_POLICY_METADATA_INVALID")
            if policy.transport_security_mode == "https_tls":
                if (
                    item.get("transport_security_mode") != "https_tls"
                    or item.get("secure_channel_verified") is not True
                    or item.get("tls_verified") is not True
                    or not SHA256_RE.fullmatch(str(item.get("tls_peer_certificate_sha256", "")))
                ):
                    errors.append(f"{method.upper()}_TLS_EVIDENCE_INVALID")
            else:
                tunnel_hash = policy.ssh_tunnel_binding.binding_sha256 if policy.ssh_tunnel_binding else None
                local_endpoint = policy.ssh_tunnel_binding.local_endpoint if policy.ssh_tunnel_binding else None
                if (
                    item.get("transport_security_mode") != "ssh_local_tunnel"
                    or item.get("secure_channel_verified") is not True
                    or item.get("tls_verified") is not False
                    or item.get("tunnel_binding_sha256") != tunnel_hash
                    or item.get("local_connection_endpoint") != local_endpoint
                ):
                    errors.append(f"{method.upper()}_SSH_TUNNEL_EVIDENCE_INVALID")
            response_ref = item.get("response_capture_ref")
            response_hash = item.get("response_sha256")
            if not isinstance(response_ref, str) or not isinstance(response_hash, str):
                errors.append(f"{method.upper()}_RESPONSE_CAPTURE_MISSING")
            else:
                try:
                    response_body = capture_store.read_verified(response_ref, response_hash, max_bytes=policy.max_response_bytes)
                    decoded_rows = GatedSparqlTransport._decode_result(response_body)
                    if len(decoded_rows) != item.get("response_rows"):
                        errors.append(f"{method.upper()}_CAPTURE_RESPONSE_ROW_MISMATCH")
                except Exception:
                    errors.append(f"{method.upper()}_RESPONSE_CAPTURE_INVALID")
        trace_ids = {
            event.get("request_id") for event in trace or []
            if isinstance(event, Mapping) and event.get("event_type") == "request_attempt"
        }
        if trace_ids != {item.get("request_id") for item in attempts if isinstance(item, Mapping)}:
            errors.append(f"{method.upper()}_TRACE_LEDGER_REQUEST_ID_MISMATCH")

    ledger_events = ledger.read_events()
    relevant_reservations = [
        item for item in ledger_events
        if item.get("event") == "pre_dispatch_reservation"
        and item.get("run_id") == pair.get("run_id")
        and item.get("question_id") == Q03_QUESTION_ID
    ]
    relevant_results = [
        item for item in ledger_events
        if item.get("event") == "attempt_result"
        and item.get("run_id") == pair.get("run_id")
        and item.get("question_id") == Q03_QUESTION_ID
    ]
    reservation_by_id = {item.get("request_id"): item for item in relevant_reservations}
    result_by_id = {item.get("request_id"): item for item in relevant_results}
    if len(reservation_by_id) != len(relevant_reservations) or set(reservation_by_id) != set(result_by_id):
        errors.append("LEDGER_RESERVATION_RESULT_MISMATCH")
    if len(relevant_reservations) > policy.max_total_attempts:
        errors.append("TOTAL_PHYSICAL_ATTEMPT_CAP_EXCEEDED")
    for method, cap in policy.attempt_caps_by_method:
        count = sum(item.get("method") == method for item in relevant_reservations)
        if count > cap:
            errors.append(f"{method.upper()}_PHYSICAL_ATTEMPT_CAP_EXCEEDED")
    if sum(item.get("method") == "discovery" for item in relevant_reservations) > policy.attempt_cap("discovery"):
        errors.append("DISCOVERY_PHYSICAL_ATTEMPT_CAP_EXCEEDED")
    execution_reservations = [
        item for item in relevant_reservations
        if item.get("method") in {"control", "treatment"}
    ]
    if (
        len(execution_reservations) > pair.get("execution_authorization_attempt_cap", 0)
        or any(
            item.get("phase_name") != "execution"
            or item.get("phase_scope_sha256") != pair.get("execution_authorization_scope_sha256")
            or item.get("phase_attempt_cap") != pair.get("execution_authorization_attempt_cap")
            for item in execution_reservations
        )
    ):
        errors.append("EXECUTION_STAGE_AUTHORIZATION_ACCOUNTING_MISMATCH")
    expected_ids = set(all_arm_attempts)
    execution_ids = {
        item.get("request_id") for item in relevant_reservations
        if item.get("method") in {"control", "treatment"}
    }
    if expected_ids != execution_ids:
        errors.append("PAIR_LEDGER_PHYSICAL_ATTEMPT_MISMATCH")
    for request_id, attempt in all_arm_attempts.items():
        result = result_by_id.get(request_id)
        reservation = reservation_by_id.get(request_id)
        if result is None or reservation is None:
            errors.append("PAIR_LEDGER_ATTEMPT_MISSING")
        elif any(
            result.get(key) != attempt.get(key)
            for key in ("request_id", "method", "run_id", "request_sha256", "outcome", "response_sha256", "response_rows", "response_bytes")
        ):
            errors.append("PAIR_LEDGER_ATTEMPT_CONTENT_MISMATCH")
        elif reservation.get("request_sha256") != attempt.get("request_sha256"):
            errors.append("PAIR_LEDGER_QUERY_HASH_MISMATCH")

    if pair.get("same_pinned_plan_for_both_arms") is not True:
        errors.append("PAIRED_PLAN_HASH_NOT_SHARED")
    if pair.get("typed_answer_set_equivalent") is not True:
        errors.append("TYPED_ANSWER_SET_DIVERGENCE")
    report = {
        "schema": "cwq50.q03-execution-validation.v1",
        "run_id": pair.get("run_id"),
        "question_id": Q03_QUESTION_ID,
        "plan_sha256": pair.get("plan_sha256"),
        "validated": not errors,
        "errors": errors,
        "physical_attempts": len(relevant_reservations),
        "trace_count": 2,
        "capture_count": len(all_arm_attempts),
        "dispatch_attempted": False,
        "network_used": False,
    }
    if errors:
        journal.advance(
            stage="blocked",
            artifact_name="paired-validation-failure.json",
            artifact=report,
            trusted_evidence_verifier=lambda _stage, value, _digest: value == report and bool(value["errors"]),
        )
        raise Q03OrchestrationError("PAIRED_VALIDATION_FAILED:" + ",".join(errors))
    return journal.advance(
        stage="validated",
        artifact_name="paired-validation.json",
        artifact=report,
        trusted_evidence_verifier=lambda _stage, value, _digest: value == report and value["validated"] is True,
    )


def score_validated_q03_pair(
    *,
    journal: Q03RunJournal,
    gold_answer_ids: tuple[str, ...] | list[str],
) -> dict[str, Any]:
    """Score only after execution validation; gold stays outside all planning APIs."""
    latest = journal.latest
    if latest.get("stage") != "validated":
        raise Q03OrchestrationError("Q03 gold scoring requires a validated paired execution")
    events = journal._read_events()
    validation = _artifact_for_event(journal, latest)
    if validation.get("validated") is not True or validation.get("errors") != []:
        raise Q03OrchestrationError("Q03 score gate requires a clean paired-validation artifact")
    execution_event = next((item for item in reversed(events) if item.get("stage") == "execution_complete"), None)
    if execution_event is None:
        raise Q03OrchestrationError("validated journal lacks the paired execution artifact")
    pair = _artifact_for_event(journal, execution_event)
    plan_event = next((item for item in reversed(events) if item.get("stage") == "plan_pinned"), None)
    if plan_event is None:
        raise Q03OrchestrationError("validated journal lacks a pinned plan")
    plan_payload = _artifact_for_event(journal, plan_event)
    plan = RelationalPlan.from_dict(plan_payload["plan"])
    scores: dict[str, Any] = {}
    for method in ("control", "treatment"):
        arm = pair["arms"][method]
        if arm.get("completeness") != "complete" or arm.get("plan_sha256") != plan.sha256:
            raise Q03OrchestrationError("scorer input is not a complete execution of the pinned plan")
        predicted: list[str] = []
        for row in arm["typed_result_rows"]:
            binding = row.get("bindings", {}).get(plan.answer.name)
            if not isinstance(binding, Mapping) or binding.get("kind") != "uri":
                raise Q03OrchestrationError("exact-ID scorer accepts only typed URI answer bindings")
            predicted.append(binding["value"])
        scores[method] = score_answer_ids(gold_answer_ids, predicted, ranked_answer_ids=None)
    score_record = {
        "schema": "cwq50.q03-single-question-score.v1",
        "scope": "single_question_only_not_cwq50_result",
        "question_id": Q03_QUESTION_ID,
        "plan_sha256": plan.sha256,
        "paired_execution_sha256": execution_event.get("artifact_sha256"),
        "gold_answer_ids_sha256": _sha256(_canonical(sorted({normalize_entity_id(value) for value in gold_answer_ids}))),
        "ranked_answer_ids": None,
        "hits_at_1": None,
        "scores": scores,
    }
    return journal.advance(
        stage="scored",
        artifact_name="single-question-score.json",
        artifact=score_record,
        trusted_evidence_verifier=lambda _stage, value, _digest: (
            value == score_record and value.get("scope") == "single_question_only_not_cwq50_result"
        ),
    )


def evaluate_q03_stage_config(config_path: str | Path, inputs_path: str | Path) -> dict[str, Any]:
    """Combine current field preflight with frozen gold-free input validation."""
    config_raw = Path(config_path).read_bytes()
    config = _load_json(config_raw, "pilot config")
    _validate_scheduler_endpoint_binding(config)
    visible, projection_sha, input_sha = load_q03_gold_free_input(inputs_path)
    result = evaluate_config(config)
    blockers = list(result.get("blockers", []))
    freebase = config.get("freebase", {})
    scheduler = config.get("scheduler_observation", {})
    dataset = config.get("self_hosted_virtuoso", {})
    if scheduler.get("evidence_status") != "LIVE_QSTAT_CAPTURED":
        blockers.append("FRESH_AUTHENTICATED_PBS_QSTAT_REQUIRED")
    if not SHA256_RE.fullmatch(str(freebase.get("dataset_manifest_sha256", ""))):
        blockers.append("VIRTUOSO_DATASET_MANIFEST_SHA256_MISSING")
    for field in (
        "source_archive_sha256", "launcher_sha256", "virtuoso_script_sha256",
        "virtuoso_config_sha256", "extraction_log_sha256",
    ):
        if not SHA256_RE.fullmatch(str(dataset.get(field, ""))):
            blockers.append(f"VIRTUOSO_{field.upper()}_MISSING")
    if dataset.get("database_consistency") not in {"quiescent_hash", "live_non_atomic_hash"}:
        blockers.append("VIRTUOSO_DATABASE_FILE_PROVENANCE_MISSING")
    if freebase.get("ssh_forwarding_policy_status") != "OWNER_OR_NSCC_CONFIRMED":
        blockers.append("SSH_LOCAL_FORWARDING_POLICY_UNCONFIRMED")
    blockers = list(dict.fromkeys(blockers))
    return {
        **result,
        "status": "BLOCKED" if blockers else result["status"],
        "blockers": blockers,
        "gold_free_question_input_sha256": input_sha,
        "gold_free_projection_sha256": projection_sha,
        "question_text_available": bool(visible.question_text),
        "stage_journal_available": True,
        "live_stage_verifiers_available": False,
        "next_command": "init" if result["question_id"] == Q03_QUESTION_ID else None,
    }


def evaluate_q03_discovery_preflight(
    config_path: str | Path,
    inputs_path: str | Path,
    dataset_manifest_path: str | Path | None,
) -> dict[str, Any]:
    """Validate discovery-only inputs without requiring a plan or touching network."""
    config_raw = Path(config_path).read_bytes()
    config = _load_json(config_raw, "pilot config")
    visible, projection_sha, input_sha = load_q03_gold_free_input(inputs_path)
    blockers: list[str] = []
    try:
        _validate_scheduler_endpoint_binding(config)
    except Q03OrchestrationError as exc:
        blockers.append(str(exc))
    scheduler = config.get("scheduler_observation", {})
    freebase = config.get("freebase", {})
    dataset_config = config.get("self_hosted_virtuoso", {})
    limits = config.get("discovery_only_limits_not_authorized", {})
    required_limits = {
        "max_physical_attempts": 4,
        "max_retries_per_query": 0,
        "max_response_rows": 100,
        "max_response_bytes": 1_000_000,
        "max_query_bytes": 262_144,
        "max_request_timeout_seconds": 30,
        "max_total_wall_seconds": 300,
        "max_concurrency": 1,
        "max_model_requests": 0,
        "max_model_input_tokens": 0,
        "max_model_output_tokens": 0,
    }
    for name, expected in required_limits.items():
        if limits.get(name) != expected:
            blockers.append(f"DISCOVERY_LIMIT_{name.upper()}_MISMATCH")
    if config.get("live_dispatch_enabled") is not True:
        blockers.append("LIVE_DISCOVERY_DISABLED_IN_CONFIG")
    authorization = config.get("dispatch_authorization", {})
    if (
        not isinstance(authorization, Mapping)
        or authorization.get("stage") != "discovery"
        or authorization.get("max_physical_attempts") != 4
        or authorization.get("endpoint") != freebase.get("endpoint")
        or not isinstance(authorization.get("owner_approval_reference"), str)
        or authorization.get("owner_approval_reference", "").casefold() in {"", "unknown", "missing"}
        or not SHA256_RE.fullmatch(str(authorization.get("policy_sha256", "")))
        or not SHA256_RE.fullmatch(str(authorization.get("approval_evidence_sha256", "")))
    ):
        blockers.append("DISCOVERY_OWNER_APPROVAL_SCOPE_NOT_PINNED")
    if freebase.get("ssh_forwarding_policy_status") != "OWNER_OR_NSCC_CONFIRMED":
        blockers.append("SSH_LOCAL_FORWARDING_POLICY_UNCONFIRMED")
    tunnel_raw = freebase.get("ssh_tunnel_binding")
    try:
        binding = SshTunnelBinding(**tunnel_raw) if isinstance(tunnel_raw, Mapping) else None
        if binding is None:
            raise ValueError("missing binding")
        binding.verify_known_hosts_store()
    except (TypeError, ValueError, OSError, RuntimeError):
        blockers.append("SSH_KNOWN_HOSTS_PIN_OR_AUTHENTICATION_SOURCE_UNVERIFIED")
        binding = None
    if binding is not None and binding.pbs_job_id != scheduler.get("job_id"):
        blockers.append("SSH_TUNNEL_PBS_JOB_BINDING_MISMATCH")
    if not isinstance(dataset_manifest_path, (str, Path)):
        blockers.append("VIRTUOSO_DATASET_MANIFEST_FILE_REQUIRED")
        dataset_digest = None
    else:
        try:
            manifest_raw = Path(dataset_manifest_path).read_bytes()
            manifest = _load_json(manifest_raw, "Virtuoso dataset manifest")
            manifest_value, dataset_digest = validate_dataset_manifest(
                manifest,
                expected_job_id=scheduler.get("job_id", ""),
                expected_compute_host=scheduler.get("compute_host", ""),
                expected_graph_iri=freebase.get("named_graph_iri", FREEBASE_GRAPH_IRI),
            )
            if (
                freebase.get("dataset_manifest_sha256") != dataset_digest
                or manifest_value.get("db_root") != dataset_config.get("database_root")
                or manifest_value.get("source_archive", {}).get("path") != dataset_config.get("source_archive_path")
            ):
                blockers.append("VIRTUOSO_DATASET_MANIFEST_CONFIG_MISMATCH")
            manifest_hash_fields = {
                "source_archive_sha256": manifest_value.get("source_archive", {}).get("sha256"),
                "launcher_sha256": manifest_value.get("launcher_sha256"),
                "virtuoso_script_sha256": manifest_value.get("virtuoso_script_sha256"),
                "virtuoso_config_sha256": manifest_value.get("virtuoso_config_sha256"),
                "extraction_log_sha256": manifest_value.get("extraction_log_sha256"),
            }
            if any(dataset_config.get(name) != digest for name, digest in manifest_hash_fields.items()):
                blockers.append("VIRTUOSO_SOURCE_OR_LAUNCHER_HASHES_NOT_PINNED")
            manifest_path_fields = {
                "active_foreground_launcher_path": manifest_value.get("launcher_path"),
                "virtuoso_python_path": manifest_value.get("virtuoso_script_path"),
                "virtuoso_config_path": manifest_value.get("virtuoso_config_path"),
                "extraction_log_path": manifest_value.get("extraction_log_path"),
            }
            if any(dataset_config.get(name) != path for name, path in manifest_path_fields.items()):
                blockers.append("VIRTUOSO_LAUNCHER_OR_CONFIG_PATH_MISMATCH")
            if manifest_value.get("database_consistency") == "metadata_only":
                blockers.append("VIRTUOSO_DATABASE_CONTENT_HASHES_REQUIRED")
            if (
                manifest_value.get("database_consistency") == "live_non_atomic_hash"
                and dataset_config.get("owner_accepted_consistency_limitation") is not True
            ):
                blockers.append("VIRTUOSO_NON_ATOMIC_HASH_LIMITATION_NOT_ACCEPTED")
            basenames = {Path(item["path"]).name for item in manifest_value["database_files"]}
            if not {"virtuoso.db", "virtuoso.ini"}.issubset(basenames):
                blockers.append("VIRTUOSO_DATABASE_OR_CONFIG_FILE_HASH_MISSING")
            if manifest_value.get("virtuoso_version") != dataset_config.get("virtuoso_version"):
                blockers.append("VIRTUOSO_VERSION_MANIFEST_MISMATCH")
            if dataset_config.get("snapshot_identity_kind") == "official_source":
                # The separate trusted source verifier must authenticate an
                # official checksum; a local archive hash is not that proof.
                if not freebase.get("snapshot_provenance_ref"):
                    blockers.append("OFFICIAL_SOURCE_SNAPSHOT_PROVENANCE_MISSING")
            elif dataset_config.get("snapshot_identity_kind") == "local_manifest_fingerprint":
                if (
                    freebase.get("snapshot_sha256") != dataset_digest
                    or dataset_config.get("owner_accepted_consistency_limitation") is not True
                ):
                    blockers.append("LOCAL_DATASET_FINGERPRINT_LIMITATION_NOT_ACCEPTED")
        except (OSError, NsccPbsEvidenceError, Q03OrchestrationError, TypeError, KeyError):
            dataset_digest = None
            blockers.append("VIRTUOSO_DATASET_MANIFEST_INVALID_OR_UNAVAILABLE")
    if not SHA256_RE.fullmatch(str(freebase.get("snapshot_sha256", ""))):
        blockers.append("KG_SNAPSHOT_OR_DATASET_FINGERPRINT_SHA256_MISSING")
    if not all(
        isinstance(freebase.get(name), str)
        and freebase[name].strip()
        and freebase[name].casefold() not in {"unknown", "missing", "none", "null"}
        for name in (
            "snapshot_id", "snapshot_provenance_ref", "source_provenance_ref",
            "quota_evidence_ref", "endpoint_completeness_evidence_ref",
            "credential_source_ref",
        )
    ):
        blockers.append("DISCOVERY_SOURCE_SNAPSHOT_QUOTA_OR_COMPLETENESS_PROVENANCE_MISSING")
    if dataset_config.get("snapshot_identity_kind") not in {"official_source", "local_manifest_fingerprint"}:
        blockers.append("DATASET_SNAPSHOT_IDENTITY_KIND_UNDECLARED")
    trust = config.get("trusted_verification", {})
    for field in ("provider_sha256", "trust_root_sha256"):
        if not SHA256_RE.fullmatch(str(trust.get(field, ""))):
            blockers.append(f"TRUSTED_VERIFICATION_{field.upper()}_MISSING")
    for field in ("provider_path", "trust_root_path"):
        value = trust.get(field)
        if not isinstance(value, str) or not Path(value).is_absolute():
            blockers.append(f"TRUSTED_VERIFICATION_{field.upper()}_MISSING")
    stage_limits = config.get("discovery_only_limits_not_authorized", {})
    accounting_mode = stage_limits.get("budget_accounting_mode", "usd_per_attempt")
    if accounting_mode == "pbs_job_allocation_su":
        try:
            pbs_budget = PbsAllocationBudget.from_dict(stage_limits.get("pbs_allocation_budget"))
            expected_mem = int(scheduler.get("allocated_memory_gb", 0)) * 1024**3
            if (
                pbs_budget.job_id != scheduler.get("job_id")
                or pbs_budget.allocated_cpus != scheduler.get("allocated_cpus")
                or pbs_budget.allocated_memory_bytes != expected_mem
                or pbs_budget.requested_walltime_seconds != 120 * 3600
                or pbs_budget.evidence_ref != freebase.get("quota_evidence_ref")
                or pbs_budget.in_doubt_su + 0.001 < pbs_budget.allocation_cap_su
            ):
                blockers.append("NSCC_PBS_ALLOCATION_BUDGET_BINDING_MISMATCH")
            if pbs_budget.balance_su <= 0:
                blockers.append("NSCC_PBS_ALLOCATION_BALANCE_UNAVAILABLE")
            try:
                pbs_budget.verify_evidence_file()
            except NsccPbsEvidenceError as exc:
                blockers.append(str(exc))
        except NsccPbsEvidenceError:
            blockers.append("NSCC_PBS_ALLOCATION_EVIDENCE_MISSING_OR_INVALID")
        if stage_limits.get("max_total_spend_usd") != "UNKNOWN" or stage_limits.get("max_cost_per_attempt_usd") != "UNKNOWN":
            blockers.append("PBS_ALLOCATION_MODE_MUST_NOT_INVENT_USD_PER_REQUEST_COST")
    elif accounting_mode == "usd_per_attempt":
        total_cost = stage_limits.get("max_total_spend_usd")
        attempt_cost = stage_limits.get("max_cost_per_attempt_usd")
        if (
            not isinstance(total_cost, (int, float)) or isinstance(total_cost, bool)
            or not math.isfinite(total_cost) or total_cost < 0
            or not isinstance(attempt_cost, (int, float)) or isinstance(attempt_cost, bool)
            or not math.isfinite(attempt_cost) or attempt_cost < 0
            or total_cost < 4 * attempt_cost
            or (total_cost == 0 and (
                attempt_cost != 0
                or stage_limits.get("zero_cost_quota_evidence", stage_limits.get("quota_evidence_ref"))
                in {None, "UNKNOWN", "MISSING", ""}
            ))
        ):
            blockers.append("NSCC_CURRENCY_SPEND_LIMIT_NOT_FINITE_OR_VERIFIED")
    else:
        blockers.append("NSCC_BUDGET_ACCOUNTING_MODE_UNSUPPORTED")
    if not isinstance(config.get("evidence_store"), Mapping) or any(
        not isinstance(config["evidence_store"].get(name), str)
        or not Path(config["evidence_store"][name]).is_absolute()
        for name in ("attempt_ledger_path", "response_capture_directory")
    ):
        blockers.append("DURABLE_DISCOVERY_EVIDENCE_PATHS_MISSING")
    return {
        "status": "READY_FOR_APPROVAL" if not blockers else "BLOCKED",
        "question_id": visible.question_id,
        "question_input_sha256": input_sha,
        "gold_free_projection_sha256": projection_sha,
        "config_sha256": _sha256(config_raw),
        "dataset_manifest_sha256": dataset_digest,
        "configured_pbs_job_id": scheduler.get("job_id"),
        "configured_compute_host": scheduler.get("compute_host"),
        "endpoint": freebase.get("endpoint"),
        "named_graph_iri": freebase.get("named_graph_iri"),
        "limits": limits,
        "runtime_checks": {
            "pbs_job_state_and_compute_host_rechecked_over_authenticated_ssh_before_each_sparql_attempt": True,
            "host_key_hash_verified_before_tunnel_start": True,
            "job_mismatch_consumes_reserved_attempt_and_stops_before_sparql_dispatch": True,
        },
        "contains_gold_or_labels": False,
        "dispatch_attempted": False,
        "network_used": False,
        "blockers": list(dict.fromkeys(blockers)),
    }


def evaluate_q03_discovery_dry_run(
    config_path: str | Path,
    inputs_path: str | Path,
    *,
    dataset_manifest_path: str | Path | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Print the exact four graph-scoped discovery queries without networking."""
    config_raw = Path(config_path).read_bytes()
    config = _load_json(config_raw, "pilot config")
    _validate_scheduler_endpoint_binding(config)
    visible, projection_sha, input_sha = load_q03_gold_free_input(inputs_path)
    config_sha = _sha256(config_raw)
    scheduler = config.get("scheduler_observation", {})
    job_id = scheduler.get("job_id", "unknown") if isinstance(scheduler, Mapping) else "unknown"
    generated_run_id = run_id or f"q03d-{str(job_id).replace('.', '-')}-{input_sha[:8]}-{config_sha[:8]}"
    if not RUN_ID_RE.fullmatch(generated_run_id):
        raise Q03OrchestrationError("run_id must use letters, digits, dot, underscore or hyphen")
    queries = build_relation_discovery_queries(visible, limit=100)
    status = evaluate_q03_discovery_preflight(config_path, inputs_path, dataset_manifest_path)
    return {
        "status": "DRY_RUN_BLOCKED" if status["status"] == "BLOCKED" else "DRY_RUN_READY_FOR_APPROVAL",
        "run_id": generated_run_id,
        "question_id": visible.question_id,
        "question_input_sha256": input_sha,
        "gold_free_projection_sha256": projection_sha,
        "config_sha256": config_sha,
        "dataset_manifest_sha256": status.get("dataset_manifest_sha256"),
        "configured_pbs_job_id": job_id,
        "configured_compute_host": scheduler.get("compute_host") if isinstance(scheduler, Mapping) else None,
        "endpoint": config.get("freebase", {}).get("endpoint"),
        "named_graph_iri": config.get("freebase", {}).get("named_graph_iri"),
        "query_count": len(queries),
        "queries": [
            {
                **spec,
                "query_sha256": hashlib.sha256(spec["query"].encode("utf-8")).hexdigest(),
            }
            for spec in queries
        ],
        "limits": config.get("discovery_only_limits_not_authorized", {}),
        "runtime_checks": status["runtime_checks"],
        "blockers": status["blockers"],
        "contains_gold_or_labels": False,
        "dispatch_attempted": False,
        "network_used": False,
        "note": "Dry-run renders only; it does not initialize a journal, open SSH, or send SPARQL.",
    }


def _read_local_regular_file(path_value: object, label: str) -> bytes:
    if not isinstance(path_value, str) or not Path(path_value).is_absolute():
        raise Q03OrchestrationError(f"{label}_PATH_MUST_BE_ABSOLUTE")
    path = Path(path_value)
    try:
        info = path.lstat()
        if path.is_symlink() or not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022:
            raise Q03OrchestrationError(f"{label}_FILE_UNSAFE")
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                raise Q03OrchestrationError(f"{label}_FILE_CHANGED_WHILE_OPENING")
            chunks: list[bytes] = []
            while True:
                chunk = os.read(fd, 1024 * 1024)
                if not chunk:
                    break
                chunks.append(chunk)
            payload = b"".join(chunks)
        finally:
            os.close(fd)
    except OSError as exc:
        raise Q03OrchestrationError(f"{label}_FILE_UNAVAILABLE") from exc
    return payload


def _read_pinned_local_file(path_value: object, expected_sha256: object, label: str) -> bytes:
    payload = _read_local_regular_file(path_value, label)
    if not isinstance(expected_sha256, str) or _sha256(payload) != expected_sha256:
        raise Q03OrchestrationError(f"{label}_SHA256_MISMATCH")
    return payload


def _load_discovery_trust_context(
    config: Mapping[str, Any],
    *,
    run_id: str,
    config_sha256: str,
    policy: SparqlTransportPolicy,
    previous_checkpoint_sha256: str,
    approval_bundle_path: str | Path,
) -> Mapping[str, Any]:
    """Load an owner-provisioned, hash-pinned verifier adapter; never default-trust JSON."""
    trust = config.get("trusted_verification")
    if not isinstance(trust, Mapping):
        raise Q03OrchestrationError("TRUSTED_VERIFICATION_ADAPTER_NOT_CONFIGURED")
    provider_bytes = _read_pinned_local_file(trust.get("provider_path"), trust.get("provider_sha256"), "TRUST_PROVIDER")
    trust_root = _read_pinned_local_file(trust.get("trust_root_path"), trust.get("trust_root_sha256"), "TRUST_ROOT")
    approval_bytes = _read_local_regular_file(approval_bundle_path, "DISCOVERY_APPROVAL_BUNDLE")
    approval_bundle = _load_json(approval_bytes, "signed discovery approval bundle")
    provider_path = Path(str(trust["provider_path"]))
    module_name = f"_q03_trust_provider_{trust['provider_sha256'][:16]}"
    module = types.ModuleType(module_name)
    module.__file__ = str(provider_path)
    sys.modules[module_name] = module
    try:
        exec(compile(provider_bytes, str(provider_path), "exec"), module.__dict__)
        factory = getattr(module, "create_q03_discovery_trust_context", None)
        if not callable(factory):
            raise Q03OrchestrationError("TRUSTED_VERIFICATION_ADAPTER_API_MISSING")
        context = factory(
            approval_bundle=approval_bundle,
            trust_root_bytes=trust_root,
            run_context={
                "run_id": run_id,
                "question_id": Q03_QUESTION_ID,
                "config_sha256": config_sha256,
                "policy_sha256": policy.policy_sha256,
                "endpoint": policy.endpoint,
                "previous_checkpoint_sha256": previous_checkpoint_sha256,
                "max_physical_attempts": 4,
                "approval_bundle_sha256": _sha256(approval_bytes),
            },
        )
    except Q03OrchestrationError:
        raise
    except Exception as exc:
        raise Q03OrchestrationError("TRUSTED_VERIFICATION_ADAPTER_REJECTED_APPROVAL") from exc
    finally:
        sys.modules.pop(module_name, None)
    required = {
        "dispatch_approval", "stage_authorization", "trusted_dispatch_verifier",
        "trusted_stage_authorization_verifier", "trusted_discovery_capture_verifier",
    }
    if not isinstance(context, Mapping) or not required.issubset(context):
        raise Q03OrchestrationError("TRUSTED_VERIFICATION_CONTEXT_INCOMPLETE")
    return context


def _discovery_policy_from_config(
    config: Mapping[str, Any],
    *,
    ledger_path: Path,
    capture_directory: Path,
) -> SparqlTransportPolicy:
    freebase = config["freebase"]
    limits = config["discovery_only_limits_not_authorized"]
    evidence = config["evidence_store"]
    binding = SshTunnelBinding(**freebase["ssh_tunnel_binding"])
    if not ledger_path.is_absolute() or not capture_directory.is_absolute():
        raise Q03OrchestrationError("DISCOVERY_EVIDENCE_PATHS_MUST_BE_ABSOLUTE")
    accounting_mode = limits.get("budget_accounting_mode", "usd_per_attempt")
    pbs_budget = None
    total_cost: float | None
    per_attempt_cost: float | None
    if accounting_mode == "pbs_job_allocation_su":
        try:
            pbs_budget = PbsAllocationBudget.from_dict(limits.get("pbs_allocation_budget"))
        except NsccPbsEvidenceError as exc:
            raise Q03OrchestrationError(f"NSCC_PBS_ALLOCATION_EVIDENCE_INVALID:{exc}") from exc
        total_cost = None
        per_attempt_cost = None
    elif accounting_mode == "usd_per_attempt":
        total_raw = limits.get("max_total_spend_usd")
        attempt_raw = limits.get("max_cost_per_attempt_usd")
        if not isinstance(total_raw, (int, float)) or not isinstance(attempt_raw, (int, float)):
            raise Q03OrchestrationError("NSCC_ALLOCATION_COST_ENVELOPE_NOT_PINNED")
        total_cost = float(total_raw)
        per_attempt_cost = float(attempt_raw)
    else:
        raise Q03OrchestrationError("NSCC_BUDGET_ACCOUNTING_MODE_UNSUPPORTED")
    return SparqlTransportPolicy(
        endpoint=freebase["endpoint"],
        endpoint_allowlist=tuple(freebase["exact_endpoint_allowlist"]),
        max_total_attempts=4,
        max_attempts_per_question_method=4,
        max_retries_per_query=0,
        request_timeout_seconds=limits["max_request_timeout_seconds"],
        max_total_wall_seconds=limits["max_total_wall_seconds"],
        max_total_spend_usd=total_cost,
        max_cost_per_attempt_usd=per_attempt_cost,
        attempt_caps_by_method=(("discovery", 4), ("control", 1), ("treatment", 1)),
        max_query_bytes=limits["max_query_bytes"],
        max_response_bytes=limits["max_response_bytes"],
        max_response_rows=limits["max_response_rows"],
        allowed_hostname=freebase["allowed_host"],
        kg_snapshot_id=freebase["snapshot_id"],
        kg_snapshot_sha256=freebase["snapshot_sha256"],
        snapshot_provenance_ref=freebase["snapshot_provenance_ref"],
        source_provenance_ref=freebase["source_provenance_ref"],
        credential_source_ref=freebase["credential_source_ref"],
        quota_evidence_ref=freebase["quota_evidence_ref"],
        endpoint_completeness_evidence_ref=freebase["endpoint_completeness_evidence_ref"],
        attempt_ledger_path=str(ledger_path),
        response_capture_directory=str(capture_directory),
        live_dispatch_enabled=True,
        approval_reference=config["dispatch_authorization"]["owner_approval_reference"],
        transport_security_mode="ssh_local_tunnel",
        ssh_tunnel_binding=binding,
        scheduler_job_id=config["scheduler_observation"]["job_id"],
        scheduler_compute_host=config["scheduler_observation"]["compute_host"],
        dataset_manifest_sha256=freebase["dataset_manifest_sha256"],
        named_graph_iri=freebase["named_graph_iri"],
        budget_accounting_mode=accounting_mode,
        pbs_allocation_budget=pbs_budget,
    )


def evaluate_q03_discovery_policy_preview(
    config_path: str | Path,
    inputs_path: str | Path,
    dataset_manifest_path: str | Path,
) -> dict[str, Any]:
    """Compute the bounded policy digest locally; never open SSH or SPARQL."""
    config_raw = Path(config_path).read_bytes()
    config = _load_json(config_raw, "pilot config")
    visible, projection_sha, input_sha = load_q03_gold_free_input(inputs_path)
    scheduler = config.get("scheduler_observation", {})
    freebase = config.get("freebase", {})
    manifest = _load_json(Path(dataset_manifest_path).read_bytes(), "Virtuoso dataset manifest")
    _manifest, manifest_hash = validate_dataset_manifest(
        manifest,
        expected_job_id=scheduler.get("job_id", ""),
        expected_compute_host=scheduler.get("compute_host", ""),
        expected_graph_iri=freebase.get("named_graph_iri", FREEBASE_GRAPH_IRI),
    )
    if freebase.get("dataset_manifest_sha256") != manifest_hash:
        raise Q03OrchestrationError("POLICY_PREVIEW_DATASET_MANIFEST_HASH_MISMATCH")
    evidence = config.get("evidence_store", {})
    policy = _discovery_policy_from_config(
        config,
        ledger_path=Path(evidence.get("attempt_ledger_path", "")),
        capture_directory=Path(evidence.get("response_capture_directory", "")),
    )
    config_sha256 = _sha256(config_raw)
    configured_policy_hash = config.get("dispatch_authorization", {}).get("policy_sha256")
    policy_matches = configured_policy_hash == policy.policy_sha256
    run_id = (
        f"q03d-{str(scheduler.get('job_id', 'unknown')).replace('.', '-')}-"
        f"{input_sha[:8]}-{config_sha256[:8]}"
    ) if policy_matches else None
    return {
        "status": "POLICY_PINNED" if policy_matches else "POLICY_HASH_NEEDS_PINNING",
        "run_id": run_id,
        "question_id": visible.question_id,
        "question_input_sha256": input_sha,
        "gold_free_projection_sha256": projection_sha,
        "config_sha256": config_sha256,
        "dataset_manifest_sha256": manifest_hash,
        "policy_sha256": policy.policy_sha256,
        "configured_policy_sha256": configured_policy_hash,
        "endpoint": policy.endpoint,
        "named_graph_iri": policy.named_graph_iri,
        "physical_attempt_cap": policy.attempt_cap("discovery"),
        "retries": policy.max_retries_per_query,
        "timeout_seconds": policy.request_timeout_seconds,
        "max_total_wall_seconds": policy.max_total_wall_seconds,
        "dispatch_attempted": False,
        "network_used": False,
        "note": "No SSH, scheduler query, model, or SPARQL request was made.",
    }


def run_q03_discovery_cli(args: argparse.Namespace) -> dict[str, Any]:
    """Run only approved, pinned Q03 relation discovery from the Mac host."""
    readiness = evaluate_q03_discovery_preflight(args.config, args.inputs, args.dataset_manifest)
    if readiness["blockers"]:
        return {
            **readiness,
            "status": "BLOCKED",
            "dispatch_attempted": False,
            "network_used": False,
        }
    config_raw = Path(args.config).read_bytes()
    config = _load_json(config_raw, "pilot config")
    visible, _projection_sha, _input_sha = load_q03_gold_free_input(args.inputs)
    manifest = _load_json(Path(args.dataset_manifest).read_bytes(), "Virtuoso dataset manifest")
    journal = Q03RunJournal(args.run_dir)
    if journal.latest.get("run_id") != args.run_id or journal.latest.get("stage") != "initialized":
        raise Q03OrchestrationError("DISCOVERY_REQUIRES_MATCHING_INITIALIZED_RUN")
    if journal.latest.get("config_sha256") != readiness["config_sha256"]:
        raise Q03OrchestrationError("DISCOVERY_CONFIG_DIFFERS_FROM_PINNED_JOURNAL")
    evidence = config["evidence_store"]
    ledger_path = Path(evidence["attempt_ledger_path"])
    capture_directory = Path(evidence["response_capture_directory"])
    policy = _discovery_policy_from_config(config, ledger_path=ledger_path, capture_directory=capture_directory)
    if config["dispatch_authorization"].get("policy_sha256") != policy.policy_sha256:
        raise Q03OrchestrationError("DISCOVERY_POLICY_HASH_DIFFERS_FROM_APPROVAL")
    context = _load_discovery_trust_context(
        config,
        run_id=args.run_id,
        config_sha256=readiness["config_sha256"],
        policy=policy,
        previous_checkpoint_sha256=journal.latest["checkpoint_sha256"],
        approval_bundle_path=args.approval_bundle,
    )
    binding = policy.ssh_tunnel_binding
    if not isinstance(binding, SshTunnelBinding):
        raise Q03OrchestrationError("DISCOVERY_SSH_TUNNEL_BINDING_MISSING")
    session = OpenSshTunnelSession(binding)
    client = ProductionSparqlHttpClient(
        endpoint=policy.endpoint,
        allowed_hostname=policy.allowed_hostname or "",
        credential_source_ref=policy.credential_source_ref or "",
        transport_security_mode="ssh_local_tunnel",
        ssh_tunnel_binding=binding,
        ssh_tunnel_session=session,
        pbs_allocation_budget=policy.pbs_allocation_budget,
        pbs_minimum_remaining_seconds=(
            int(policy.max_total_wall_seconds)
            if policy.budget_accounting_mode == "pbs_job_allocation_su" else 0
        ),
    )
    try:
        result = run_q03_discovery_stage(
            journal=journal,
            question_input=visible,
            dataset_manifest=manifest,
            policy=policy,
            client=client,
            dispatch_approval=context["dispatch_approval"],
            trusted_dispatch_verifier=context["trusted_dispatch_verifier"],
            stage_authorization=context["stage_authorization"],
            trusted_stage_authorization_verifier=context["trusted_stage_authorization_verifier"],
            trusted_discovery_capture_verifier=context["trusted_discovery_capture_verifier"],
            ledger=JsonlAttemptLedger(ledger_path),
            capture_store=FileResponseCaptureStore(capture_directory),
        )
        return {"status": "DISCOVERY_CAPTURED", "run_id": args.run_id, **result}
    finally:
        session.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    preflight = sub.add_parser("preflight", help="validate frozen inputs/config; no network")
    preflight.add_argument("--config", required=True, type=Path)
    preflight.add_argument("--inputs", required=True, type=Path)
    initialize = sub.add_parser("init", help="create an immutable local Q03 run journal; no network")
    initialize.add_argument("--config", required=True, type=Path)
    initialize.add_argument("--inputs", required=True, type=Path)
    initialize.add_argument("--run-dir", required=True, type=Path)
    initialize.add_argument("--run-id", required=True)
    status = sub.add_parser("status", help="verify/resume a local stage journal; no network")
    status.add_argument("--run-dir", required=True, type=Path)
    dry_run = sub.add_parser("dry-run", help="render the frozen Q03 discovery queries; no network")
    dry_run.add_argument("--config", required=True, type=Path)
    dry_run.add_argument("--inputs", required=True, type=Path)
    dry_run.add_argument("--dataset-manifest", type=Path)
    dry_run.add_argument("--run-id")
    discover = sub.add_parser(
        "discover",
        help="perform only separately approved Q03 relation discovery through the pinned SSH tunnel",
    )
    discover.add_argument("--config", required=True, type=Path)
    discover.add_argument("--inputs", required=True, type=Path)
    discover.add_argument("--dataset-manifest", required=True, type=Path)
    discover.add_argument("--run-dir", required=True, type=Path)
    discover.add_argument("--run-id", required=True)
    discover.add_argument("--approval-bundle", required=True, type=Path)
    policy_preview = sub.add_parser(
        "policy-preview",
        help="compute the final candidate policy hash and run ID without network access",
    )
    policy_preview.add_argument("--config", required=True, type=Path)
    policy_preview.add_argument("--inputs", required=True, type=Path)
    policy_preview.add_argument("--dataset-manifest", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "preflight":
            result = evaluate_q03_stage_config(args.config, args.inputs)
            code = 0 if result["status"] != "BLOCKED" else 2
        elif args.command == "dry-run":
            result = evaluate_q03_discovery_dry_run(
                args.config, args.inputs, dataset_manifest_path=args.dataset_manifest, run_id=args.run_id
            )
            code = 0 if result["status"] != "DRY_RUN_BLOCKED" else 2
        elif args.command == "discover":
            result = run_q03_discovery_cli(args)
            code = 0 if result.get("status") == "DISCOVERY_CAPTURED" else 2
        elif args.command == "policy-preview":
            result = evaluate_q03_discovery_policy_preview(args.config, args.inputs, args.dataset_manifest)
            code = 0 if result["status"] == "POLICY_PINNED" else 2
        elif args.command == "init":
            _journal, result = Q03RunJournal.initialize(
                run_directory=args.run_dir,
                run_id=args.run_id,
                config_path=args.config,
                inputs_path=args.inputs,
            )
            code = 0
        else:
            result = Q03RunJournal(args.run_dir).status()
            code = 0
        print(json.dumps(result, sort_keys=True, indent=2))
        return code
    except (OSError, ValueError, Q03OrchestrationError) as exc:
        print(json.dumps({
            "status": "BLOCKED",
            "error": str(exc),
            "dispatch_attempted": "UNKNOWN" if getattr(args, "command", None) == "discover" else False,
            "network_used": "UNKNOWN" if getattr(args, "command", None) == "discover" else False,
        }, sort_keys=True, indent=2), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
