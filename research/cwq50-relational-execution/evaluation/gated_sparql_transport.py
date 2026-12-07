"""Separately gated, bounded SPARQL transport.

Offline tests inject fake clients. The production HTTP client is usable only
with an explicit question/endpoint-scoped approval capability, a durable
write-ahead request ledger, a durable response capture directory, pinned
endpoint/snapshot/provenance/quota metadata, and live dispatch enabled.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import fcntl
import hashlib
from http.client import HTTPConnection, HTTPSConnection
import json
import math
import os
from pathlib import Path
import queue
import re
import socket
import ssl
import stat
import threading
import time
from typing import Any, Callable, Mapping, Protocol
from urllib.parse import urlsplit

from evaluation.ssh_tunnel import OpenSshTunnelSession, SshTunnelBinding, SshTunnelError
from evaluation.nscc_pbs import NsccPbsEvidenceError, PbsAllocationBudget, PbsJobEvidence, runtime_binding_sha256
from relational.sparql_adapter import SparqlDispatchDenied


class GatedTransportError(RuntimeError):
    """A response or policy violation prevents a complete execution."""


@dataclass(frozen=True, slots=True)
class SparqlTransportPolicy:
    endpoint: str
    endpoint_allowlist: tuple[str, ...]
    max_total_attempts: int
    max_attempts_per_question_method: int
    max_retries_per_query: int
    request_timeout_seconds: float
    max_total_wall_seconds: float
    max_total_spend_usd: float | None
    max_cost_per_attempt_usd: float | None
    attempt_caps_by_method: tuple[tuple[str, int], ...] = ()
    max_query_bytes: int = 262_144
    max_response_bytes: int = 10_000_000
    max_response_rows: int = 100_000
    allowed_hostname: str | None = None
    kg_snapshot_id: str | None = None
    kg_snapshot_sha256: str | None = None
    snapshot_provenance_ref: str | None = None
    source_provenance_ref: str | None = None
    credential_source_ref: str | None = None
    quota_evidence_ref: str | None = None
    endpoint_completeness_evidence_ref: str | None = None
    attempt_ledger_path: str | None = None
    response_capture_directory: str | None = None
    live_dispatch_enabled: bool = False
    approval_reference: str | None = None
    transport_security_mode: str = "https_tls"
    ssh_tunnel_binding: SshTunnelBinding | None = None
    scheduler_job_id: str | None = None
    scheduler_compute_host: str | None = None
    dataset_manifest_sha256: str | None = None
    named_graph_iri: str | None = None
    budget_accounting_mode: str = "usd_per_attempt"
    pbs_allocation_budget: PbsAllocationBudget | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.endpoint, str) or not self.endpoint:
            raise ValueError("endpoint must be an exact allowlisted URL")
        if not isinstance(self.endpoint_allowlist, tuple) or not self.endpoint_allowlist:
            raise ValueError("endpoint_allowlist must be a non-empty tuple of exact URLs")
        if len(set(self.endpoint_allowlist)) != len(self.endpoint_allowlist):
            raise ValueError("endpoint_allowlist must not contain duplicates")
        if self.transport_security_mode not in {"https_tls", "ssh_local_tunnel"}:
            raise ValueError("transport_security_mode must be https_tls or ssh_local_tunnel")
        for endpoint in self.endpoint_allowlist:
            parts = urlsplit(endpoint)
            try:
                port = parts.port
            except ValueError as exc:
                raise ValueError("allowlisted endpoints must have a valid port") from exc
            if (
                not parts.hostname
                or parts.username is not None
                or parts.password is not None
                or parts.query
                or parts.fragment
            ):
                raise ValueError("allowlisted endpoints must be credential-free URLs without query or fragment")
            if self.transport_security_mode == "https_tls" and parts.scheme != "https":
                raise ValueError("HTTPS mode requires credential-free HTTPS endpoints")
            if self.transport_security_mode == "ssh_local_tunnel" and parts.scheme != "http":
                raise ValueError("SSH tunnel mode requires an internal HTTP origin carried only through SSH")
        if self.endpoint not in self.endpoint_allowlist:
            raise ValueError("selected endpoint is not an exact allowlist member")
        endpoint_parts = urlsplit(self.endpoint)
        endpoint_host = endpoint_parts.hostname
        if self.allowed_hostname is not None and (
            not isinstance(self.allowed_hostname, str)
            or endpoint_host is None
            or endpoint_host.casefold() != self.allowed_hostname.casefold()
        ):
            raise ValueError("allowed_hostname must exactly match the selected endpoint hostname")
        if self.transport_security_mode == "https_tls":
            if self.ssh_tunnel_binding is not None:
                raise ValueError("HTTPS transport must not carry SSH tunnel binding metadata")
        else:
            binding = self.ssh_tunnel_binding
            if not isinstance(binding, SshTunnelBinding):
                raise ValueError("SSH tunnel mode requires a validated SshTunnelBinding")
            if (
                self.endpoint != binding.logical_endpoint
                or endpoint_parts.hostname != binding.remote_host
                or endpoint_parts.port != binding.remote_port
                or endpoint_parts.path != "/sparql"
                or self.allowed_hostname != binding.remote_host
            ):
                raise ValueError("SSH tunnel endpoint must match its exact remote host, port, and /sparql path")
            if len(self.endpoint_allowlist) != 1 or self.endpoint_allowlist != (binding.logical_endpoint,):
                raise ValueError("SSH tunnel mode requires one exact remote endpoint allowlist entry")
        for name in (
            "max_total_attempts",
            "max_attempts_per_question_method",
            "max_query_bytes",
            "max_response_bytes",
            "max_response_rows",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if type(self.max_retries_per_query) is not int or self.max_retries_per_query < 0:
            raise ValueError("max_retries_per_query must be a non-negative integer")
        if not isinstance(self.attempt_caps_by_method, tuple):
            raise ValueError("attempt_caps_by_method must be a tuple of (method, cap) pairs")
        method_names: list[str] = []
        for pair in self.attempt_caps_by_method:
            if (
                not isinstance(pair, tuple) or len(pair) != 2
                or not isinstance(pair[0], str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,24}", pair[0])
                or type(pair[1]) is not int or pair[1] < 1
                or pair[1] > self.max_attempts_per_question_method
                or pair[1] > self.max_total_attempts
            ):
                raise ValueError("method attempt caps must be unique positive integers within the per-method ceiling")
            method_names.append(pair[0])
        if len(set(method_names)) != len(method_names):
            raise ValueError("attempt_caps_by_method contains duplicate method names")
        for name in ("request_timeout_seconds", "max_total_wall_seconds"):
            value = getattr(self, name)
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive; UNKNOWN is not executable")
        if self.budget_accounting_mode == "usd_per_attempt":
            if self.pbs_allocation_budget is not None:
                raise ValueError("USD accounting cannot also claim a PBS allocation budget")
            for name in ("max_total_spend_usd", "max_cost_per_attempt_usd"):
                value = getattr(self, name)
                if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or value < 0:
                    raise ValueError(f"{name} must be a finite non-negative spend limit")
            if self.max_total_spend_usd == 0:
                if self.max_cost_per_attempt_usd != 0 or not self._known_reference(self.quota_evidence_ref):
                    raise ValueError("zero-cost dispatch requires zero per-attempt cost and verified quota evidence")
            elif self.max_cost_per_attempt_usd <= 0 or self.max_cost_per_attempt_usd > self.max_total_spend_usd:
                raise ValueError("spend cap must cover at least one positive maximum-cost attempt")
        elif self.budget_accounting_mode == "pbs_job_allocation_su":
            budget = self.pbs_allocation_budget
            if not isinstance(budget, PbsAllocationBudget):
                raise ValueError("PBS/SU accounting requires validated job-allocation evidence")
            if self.max_total_spend_usd is not None or self.max_cost_per_attempt_usd is not None:
                raise ValueError("PBS/SU accounting must leave USD per-attempt cost unknown, not zero")
            if (
                budget.job_id != self.scheduler_job_id
                or budget.evidence_ref != self.quota_evidence_ref
                or budget.allocated_cpus < 1
                or budget.requested_walltime_seconds < self.max_total_wall_seconds
            ):
                raise ValueError("PBS/SU allocation evidence does not cover the pinned job and discovery window")
        else:
            raise ValueError("budget_accounting_mode must be usd_per_attempt or pbs_job_allocation_su")
        if type(self.live_dispatch_enabled) is not bool:
            raise ValueError("live_dispatch_enabled must be a boolean")
        if self.live_dispatch_enabled:
            required = (
                ("allowed_hostname", self.allowed_hostname),
                ("kg_snapshot_id", self.kg_snapshot_id),
                ("kg_snapshot_sha256", self.kg_snapshot_sha256),
                ("snapshot_provenance_ref", self.snapshot_provenance_ref),
                ("source_provenance_ref", self.source_provenance_ref),
                ("credential_source_ref", self.credential_source_ref),
                ("quota_evidence_ref", self.quota_evidence_ref),
                ("endpoint_completeness_evidence_ref", self.endpoint_completeness_evidence_ref),
                ("attempt_ledger_path", self.attempt_ledger_path),
                ("response_capture_directory", self.response_capture_directory),
                ("approval_reference", self.approval_reference),
                ("scheduler_job_id", self.scheduler_job_id),
                ("scheduler_compute_host", self.scheduler_compute_host),
                ("dataset_manifest_sha256", self.dataset_manifest_sha256),
                ("named_graph_iri", self.named_graph_iri),
            )
            missing = [name for name, value in required if not self._known_reference(value)]
            if missing:
                raise ValueError("enabled dispatch requires: " + ",".join(missing))
            if not re.fullmatch(r"[0-9a-f]{64}", self.kg_snapshot_sha256 or ""):
                raise ValueError("enabled dispatch requires a lowercase KG snapshot SHA-256")
            if self.transport_security_mode == "ssh_local_tunnel" and self.ssh_tunnel_binding is None:
                raise ValueError("enabled SSH dispatch requires a pinned SSH tunnel binding")
            if (
                not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", self.scheduler_job_id or "")
                or not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", self.scheduler_compute_host or "")
                or self.scheduler_compute_host.casefold() != (self.allowed_hostname or "").casefold()
                or not re.fullmatch(r"[0-9a-f]{64}", self.dataset_manifest_sha256 or "")
                or not re.fullmatch(r"https?://[^\s<>]+", self.named_graph_iri or "")
            ):
                raise ValueError("enabled dispatch requires a valid PBS job, host, graph and dataset manifest binding")
            if self.transport_security_mode == "ssh_local_tunnel" and (
                self.ssh_tunnel_binding is None
                or self.ssh_tunnel_binding.pbs_job_id != self.scheduler_job_id
                or self.ssh_tunnel_binding.remote_host != self.scheduler_compute_host
            ):
                raise ValueError("enabled SSH dispatch tunnel must bind the same PBS job and compute host")
            if len(self.endpoint_allowlist) != 1:
                raise ValueError("production dispatch requires a single exact endpoint allowlist entry")
            if set(method_names) != {"discovery", "control", "treatment"}:
                raise ValueError("production dispatch requires discovery, control, and treatment attempt caps")

    def attempt_cap(self, method: str) -> int:
        return dict(self.attempt_caps_by_method).get(method, self.max_attempts_per_question_method)

    @staticmethod
    def _known_reference(value: object) -> bool:
        return isinstance(value, str) and bool(value.strip()) and value.strip().casefold() not in {
            "unknown", "missing", "none", "null",
        }

    @property
    def policy_sha256(self) -> str:
        payload = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    @property
    def runtime_binding_sha256(self) -> str | None:
        if not all((self.scheduler_job_id, self.scheduler_compute_host, self.dataset_manifest_sha256, self.named_graph_iri)):
            return None
        tunnel_sha = self.ssh_tunnel_binding.binding_sha256 if self.ssh_tunnel_binding is not None else None
        return runtime_binding_sha256(
            job_id=self.scheduler_job_id,
            compute_host=self.scheduler_compute_host,
            endpoint=self.endpoint,
            graph_iri=self.named_graph_iri,
            dataset_manifest_sha256=self.dataset_manifest_sha256,
            tunnel_binding_sha256=tunnel_sha,
        )


@dataclass(frozen=True, slots=True)
class SparqlHttpResponse:
    status_code: int
    final_url: str
    redirect_count: int
    headers: Mapping[str, str]
    body: bytes
    tls_verified: bool = False
    transport_name: str = "offline_fake"
    tls_peer_certificate_sha256: str | None = None
    body_truncated: bool = False
    transport_security_mode: str = "unverified"
    secure_channel_verified: bool = False
    tunnel_binding_sha256: str | None = None

    def __post_init__(self) -> None:
        if type(self.status_code) is not int or not 100 <= self.status_code <= 599:
            raise ValueError("status_code must be an HTTP status integer")
        if not isinstance(self.final_url, str) or not self.final_url:
            raise ValueError("final_url must be non-empty text")
        if type(self.redirect_count) is not int or self.redirect_count < 0:
            raise ValueError("redirect_count must be a non-negative integer")
        if not isinstance(self.headers, Mapping) or any(
            not isinstance(key, str) or not isinstance(value, str)
            for key, value in self.headers.items()
        ):
            raise ValueError("headers must map strings to strings")
        if not isinstance(self.body, bytes):
            raise ValueError("body must be response bytes")
        if type(self.tls_verified) is not bool:
            raise ValueError("tls_verified must be a boolean")
        if type(self.body_truncated) is not bool:
            raise ValueError("body_truncated must be a boolean")
        if not isinstance(self.transport_name, str) or not self.transport_name:
            raise ValueError("transport_name must be non-empty text")
        if self.tls_peer_certificate_sha256 is not None and not re.fullmatch(
            r"[0-9a-f]{64}", self.tls_peer_certificate_sha256
        ):
            raise ValueError("tls_peer_certificate_sha256 must be a lowercase SHA-256 or null")
        if self.transport_security_mode not in {"unverified", "https_tls", "ssh_local_tunnel"}:
            raise ValueError("transport_security_mode is unsupported")
        if type(self.secure_channel_verified) is not bool:
            raise ValueError("secure_channel_verified must be a boolean")
        if self.tunnel_binding_sha256 is not None and not re.fullmatch(r"[0-9a-f]{64}", self.tunnel_binding_sha256):
            raise ValueError("tunnel_binding_sha256 must be a lowercase SHA-256 or null")
        if self.transport_security_mode == "https_tls" and self.secure_channel_verified and not self.tls_verified:
            raise ValueError("verified HTTPS channel requires tls_verified")
        if self.transport_security_mode == "ssh_local_tunnel" and (
            self.tls_verified or not self.secure_channel_verified or self.tunnel_binding_sha256 is None
        ):
            raise ValueError("SSH channel evidence requires a verified tunnel binding and no TLS claim")


class SingleAttemptSparqlClient(Protocol):
    """Injected client contract; implementations must not retry or redirect."""

    offline_test_only: bool
    automatic_retries: int
    follows_redirects: bool

    def request_once(
        self,
        endpoint: str,
        query: str,
        *,
        timeout_seconds: float,
        allow_redirects: bool,
        automatic_retries: int,
        max_response_bytes: int,
    ) -> SparqlHttpResponse: ...


@dataclass(frozen=True, slots=True)
class LiveDispatchApproval:
    """Explicit, narrowly scoped approval supplied by an operator at run time."""

    question_id: str
    run_id: str
    endpoint: str
    approval_reference: str
    max_physical_attempts: int
    policy_sha256: str
    attempt_ledger_path: str
    response_capture_directory: str
    phase_name: str | None = None
    phase_scope_sha256: str | None = None
    phase_attempt_cap: int | None = None
    phase_approval_reference: str | None = None
    phase_approval_sha256: str | None = None

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value.strip() for value in (
            self.question_id, self.run_id, self.endpoint, self.approval_reference,
            self.policy_sha256, self.attempt_ledger_path, self.response_capture_directory,
        )):
            raise ValueError("live dispatch approval requires question, endpoint, and approval reference")
        if type(self.max_physical_attempts) is not int or self.max_physical_attempts < 1:
            raise ValueError("approval physical-attempt ceiling must be a positive integer")
        if not re.fullmatch(r"[0-9a-f]{64}", self.policy_sha256):
            raise ValueError("approval must bind the complete transport policy SHA-256")
        if (
            not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", self.run_id)
            or not Path(self.attempt_ledger_path).is_absolute()
            or not Path(self.response_capture_directory).is_absolute()
        ):
            raise ValueError("approval requires a safe run ID and absolute evidence-store paths")
        phase_fields = (
            self.phase_name,
            self.phase_scope_sha256,
            self.phase_attempt_cap,
            self.phase_approval_reference,
            self.phase_approval_sha256,
        )
        if any(value is not None for value in phase_fields):
            if (
                self.phase_name not in {"discovery", "execution"}
                or not isinstance(self.phase_scope_sha256, str)
                or not re.fullmatch(r"[0-9a-f]{64}", self.phase_scope_sha256)
                or type(self.phase_attempt_cap) is not int
                or not 1 <= self.phase_attempt_cap <= (4 if self.phase_name == "discovery" else 6)
                or not isinstance(self.phase_approval_reference, str)
                or not self.phase_approval_reference.strip()
                or not isinstance(self.phase_approval_sha256, str)
                or not re.fullmatch(r"[0-9a-f]{64}", self.phase_approval_sha256)
                or self.max_physical_attempts != self.phase_attempt_cap
            ):
                raise ValueError("stage dispatch approval fields are incomplete or invalid")


class AttemptLedger(Protocol):
    durable: bool

    def reserve_before_dispatch(self, record: Mapping[str, Any]) -> None: ...
    def complete_attempt(self, record: Mapping[str, Any]) -> None: ...
    def record_denial(self, record: Mapping[str, Any]) -> None: ...


def _canonical_json_line(value: Mapping[str, Any]) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"


def _resolve_host_with_timeout(
    hostname: str,
    port: int,
    timeout_seconds: float,
    *,
    resolver: Callable[..., Any] = socket.getaddrinfo,
) -> tuple[tuple[Any, ...], ...]:
    """Resolve before opening a socket, with a bounded wait and no late connect."""
    result_queue: queue.Queue[tuple[bool, Any]] = queue.Queue(maxsize=1)

    def resolve() -> None:
        try:
            result_queue.put((True, resolver(hostname, port, type=socket.SOCK_STREAM)))
        except Exception as exc:
            result_queue.put((False, exc))

    worker = threading.Thread(target=resolve, name="sparql-dns-resolution", daemon=True)
    worker.start()
    try:
        succeeded, result = result_queue.get(timeout=timeout_seconds)
    except queue.Empty as exc:
        raise TimeoutError("SPARQL hostname resolution exceeded request deadline") from exc
    if not succeeded:
        raise OSError("SPARQL hostname resolution failed") from result
    addresses = tuple(
        item for item in result
        if isinstance(item, tuple) and len(item) == 5 and item[0] in {socket.AF_INET, socket.AF_INET6}
    )
    if not addresses:
        raise OSError("SPARQL hostname resolution returned no supported address")
    return addresses


class _ResolvedAddressHTTPSConnection(HTTPSConnection):
    """Verified-TLS HTTPS connection pinned to the bounded DNS result set."""

    def __init__(self, host: str, port: int, *, timeout: float, context: ssl.SSLContext, addresses: tuple[tuple[Any, ...], ...]):
        super().__init__(host, port=port, timeout=timeout, context=context)
        self._resolved_addresses = addresses

    def connect(self) -> None:
        if self.sock is not None:
            return
        last_error: OSError | None = None
        for family, socktype, proto, _canonname, sockaddr in self._resolved_addresses:
            raw_socket = socket.socket(family, socktype, proto)
            try:
                raw_socket.settimeout(self.timeout)
                raw_socket.connect(sockaddr)
                self.sock = self._context.wrap_socket(raw_socket, server_hostname=self.host)
                return
            except OSError as exc:
                last_error = exc
                raw_socket.close()
        if last_error is not None:
            raise last_error
        raise OSError("SPARQL hostname has no connectable addresses")


class MemoryAttemptLedger:
    """In-memory ledger used only by fake-client tests."""

    durable = False

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def reserve_before_dispatch(self, record: Mapping[str, Any]) -> None:
        self.events.append({**record, "event": "pre_dispatch_reservation"})

    def complete_attempt(self, record: Mapping[str, Any]) -> None:
        self.events.append({**record, "event": "attempt_result"})

    def record_denial(self, record: Mapping[str, Any]) -> None:
        self.events.append({**record, "event": "dispatch_denied"})


class JsonlAttemptLedger:
    """Append-only write-ahead ledger; every append is flushed before return."""

    durable = True

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def read_events(self) -> list[dict[str, Any]]:
        """Read and validate the append-only event file without following links."""
        if not self.path.exists():
            return []
        flags = os.O_RDONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        with self._lock:
            try:
                fd = os.open(self.path, flags)
            except OSError as exc:
                raise SparqlDispatchDenied("ATTEMPT_LEDGER_UNAVAILABLE") from exc
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise SparqlDispatchDenied("ATTEMPT_LEDGER_NOT_REGULAR")
                fcntl.flock(fd, fcntl.LOCK_SH)
                chunks: list[bytes] = []
                while True:
                    chunk = os.read(fd, 1024 * 1024)
                    if not chunk:
                        break
                    chunks.append(chunk)
                raw = b"".join(chunks)
            finally:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
                os.close(fd)
        if raw and not raw.endswith(b"\n"):
            raise SparqlDispatchDenied("ATTEMPT_LEDGER_PARTIAL_FINAL_RECORD")
        events: list[dict[str, Any]] = []
        for line in raw.splitlines():
            try:
                item = json.loads(line)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise SparqlDispatchDenied("ATTEMPT_LEDGER_MALFORMED") from exc
            if not isinstance(item, dict) or not isinstance(item.get("event"), str):
                raise SparqlDispatchDenied("ATTEMPT_LEDGER_MALFORMED")
            events.append(item)
        return events

    def _append(self, record: Mapping[str, Any], event: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        event_record = {**record, "event": event}
        payload = _canonical_json_line(event_record)
        flags = os.O_RDWR | os.O_APPEND | os.O_CREAT
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        with self._lock:
            fd = os.open(self.path, flags, 0o600)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise OSError("attempt ledger target is not a regular file")
                os.fchmod(fd, 0o600)
                fcntl.flock(fd, fcntl.LOCK_EX)
                if event in {"pre_dispatch_reservation", "attempt_result"}:
                    os.lseek(fd, 0, os.SEEK_SET)
                    previous_bytes = os.read(fd, os.fstat(fd).st_size)
                    previous_events: list[dict[str, Any]] = []
                    for line in previous_bytes.splitlines():
                        try:
                            parsed = json.loads(line)
                        except json.JSONDecodeError as exc:
                            raise SparqlDispatchDenied("ATTEMPT_LEDGER_MALFORMED") from exc
                        if not isinstance(parsed, dict):
                            raise SparqlDispatchDenied("ATTEMPT_LEDGER_MALFORMED")
                        previous_events.append(parsed)
                    if event == "pre_dispatch_reservation":
                        self._enforce_reservation_caps(record, previous_events)
                    else:
                        matching_reservation = any(
                            prior.get("event") == "pre_dispatch_reservation"
                            and prior.get("request_id") == record.get("request_id")
                            for prior in previous_events
                        )
                        prior_result = any(
                            prior.get("event") == "attempt_result"
                            and prior.get("request_id") == record.get("request_id")
                            for prior in previous_events
                        )
                        if not matching_reservation or prior_result:
                            raise SparqlDispatchDenied("ATTEMPT_RESULT_WITHOUT_UNIQUE_RESERVATION")
                view = memoryview(payload)
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        raise OSError("short write to attempt ledger")
                    view = view[written:]
                os.fsync(fd)
            finally:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
                os.close(fd)
            directory_fd = os.open(self.path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)

    @staticmethod
    def _enforce_reservation_caps(record: Mapping[str, Any], events: list[dict[str, Any]]) -> None:
        run_id = record.get("run_id")
        question_id = record.get("question_id")
        method = record.get("method")
        matching = [
            event for event in events
            if event.get("event") == "pre_dispatch_reservation"
            and event.get("run_id") == run_id
            and event.get("question_id") == question_id
        ]
        if any(event.get("policy_sha256") != record.get("policy_sha256") for event in matching):
            raise SparqlDispatchDenied("ATTEMPT_LEDGER_POLICY_MISMATCH")
        phase = record.get("phase_name")
        phase_scope = record.get("phase_scope_sha256")
        phase_cap = record.get("phase_attempt_cap")
        if phase is not None or phase_scope is not None or phase_cap is not None:
            if (
                phase not in {"discovery", "execution"}
                or not isinstance(phase_scope, str)
                or not re.fullmatch(r"[0-9a-f]{64}", phase_scope)
                or type(phase_cap) is not int
                or phase_cap < 1
            ):
                raise SparqlDispatchDenied("ATTEMPT_LEDGER_STAGE_SCOPE_INVALID")
            phase_events = [event for event in matching if event.get("phase_name") == phase]
            if any(
                event.get("phase_scope_sha256") != phase_scope
                or event.get("phase_attempt_cap") != phase_cap
                for event in phase_events
            ):
                raise SparqlDispatchDenied("ATTEMPT_LEDGER_STAGE_SCOPE_MISMATCH")
            if len(phase_events) >= phase_cap:
                raise SparqlDispatchDenied("STAGE_PHYSICAL_ATTEMPT_CAP")
        if any(event.get("request_id") == record.get("request_id") for event in matching):
            raise SparqlDispatchDenied("ATTEMPT_LEDGER_REQUEST_ID_COLLISION")
        total_cap = record.get("max_total_physical_attempts")
        method_cap = record.get("max_attempts_per_question_method")
        if type(total_cap) is not int or type(method_cap) is not int:
            raise SparqlDispatchDenied("ATTEMPT_LEDGER_CAPS_MISSING")
        if len(matching) >= total_cap:
            raise SparqlDispatchDenied("TOTAL_PHYSICAL_ATTEMPT_CAP")
        method_events = [event for event in matching if event.get("method") == method]
        if len(method_events) >= method_cap:
            raise SparqlDispatchDenied("QUESTION_METHOD_ATTEMPT_CAP")
        retries_cap = record.get("max_retries_per_query")
        attempt_no = record.get("attempt_no")
        logical_query_no = record.get("logical_query_no")
        logical_attempts = [
            event for event in method_events
            if event.get("logical_query_no") == logical_query_no
        ]
        if type(retries_cap) is not int or type(attempt_no) is not int:
            raise SparqlDispatchDenied("ATTEMPT_LEDGER_RETRY_CAP_MISSING")
        if attempt_no != len(logical_attempts) + 1 or attempt_no > retries_cap + 1:
            raise SparqlDispatchDenied("QUERY_RETRY_CAP")
        accounting_mode = record.get("budget_accounting_mode", "usd_per_attempt")
        if accounting_mode == "usd_per_attempt":
            spend_cap = record.get("max_total_spend_usd")
            reserved_cost = record.get("reserved_cost_usd")
            if not isinstance(spend_cap, (int, float)) or not isinstance(reserved_cost, (int, float)):
                raise SparqlDispatchDenied("ATTEMPT_LEDGER_SPEND_CAP_MISSING")
            spend_used = sum(float(event.get("reserved_cost_usd", 0.0)) for event in matching)
            if spend_used + float(reserved_cost) > float(spend_cap) + 1e-12:
                raise SparqlDispatchDenied("TOTAL_SPEND_CAP")
        elif accounting_mode == "pbs_job_allocation_su":
            allocation_cap = record.get("pbs_job_allocation_cap_su")
            quota_ref = record.get("pbs_quota_evidence_ref")
            quota_sha256 = record.get("pbs_quota_evidence_sha256")
            if (
                not isinstance(allocation_cap, (int, float))
                or isinstance(allocation_cap, bool)
                or not math.isfinite(float(allocation_cap))
                or allocation_cap <= 0
                or not isinstance(quota_ref, str)
                or not quota_ref.strip()
                or quota_ref.strip().casefold() in {"unknown", "missing", "none", "null"}
                or not isinstance(quota_sha256, str)
                or not re.fullmatch(r"[0-9a-f]{64}", quota_sha256)
                or record.get("reserved_cost_usd") is not None
                or record.get("max_total_spend_usd") is not None
                or any(
                    event.get("budget_accounting_mode") != accounting_mode
                    or event.get("pbs_job_allocation_cap_su") != allocation_cap
                    or event.get("pbs_quota_evidence_ref") != quota_ref
                    or event.get("pbs_quota_evidence_sha256") != quota_sha256
                    for event in matching
                )
            ):
                raise SparqlDispatchDenied("PBS_ALLOCATION_LEDGER_BUDGET_MISMATCH")
        else:
            raise SparqlDispatchDenied("ATTEMPT_LEDGER_BUDGET_MODE_INVALID")
        wall_cap = record.get("max_total_wall_seconds")
        if not isinstance(wall_cap, (int, float)) or wall_cap <= 0:
            raise SparqlDispatchDenied("ATTEMPT_LEDGER_WALL_CAP_MISSING")
        if matching:
            try:
                first_start = min(
                    datetime.fromisoformat(event["reserved_at_utc"])
                    for event in matching
                )
                current = datetime.fromisoformat(str(record["reserved_at_utc"]))
            except (KeyError, TypeError, ValueError) as exc:
                raise SparqlDispatchDenied("ATTEMPT_LEDGER_TIMESTAMP_INVALID") from exc
            if (current - first_start).total_seconds() >= float(wall_cap):
                raise SparqlDispatchDenied("TOTAL_WALL_TIME_CAP")

    def reserve_before_dispatch(self, record: Mapping[str, Any]) -> None:
        self._append(record, "pre_dispatch_reservation")

    def complete_attempt(self, record: Mapping[str, Any]) -> None:
        self._append(record, "attempt_result")

    def record_denial(self, record: Mapping[str, Any]) -> None:
        self._append(record, "dispatch_denied")


class ResponseCaptureStore(Protocol):
    durable: bool

    def capture(self, request_id: str, body: bytes) -> str: ...


class MemoryResponseCaptureStore:
    durable = False

    def __init__(self) -> None:
        self.responses: dict[str, bytes] = {}

    def capture(self, request_id: str, body: bytes) -> str:
        digest = hashlib.sha256(body).hexdigest()
        self.responses[request_id] = body
        return f"memory:{digest}"


class FileResponseCaptureStore:
    """Create-only response evidence files with restrictive permissions."""

    durable = True

    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)

    def capture(self, request_id: str, body: bytes) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,180}", request_id):
            raise ValueError("request_id contains unsafe path characters")
        self.directory.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(body).hexdigest()
        path = self.directory / f"{request_id.replace(':', '_')}-{digest}.response.bin"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(path, flags, 0o600)
        try:
            view = memoryview(body)
            while view:
                written = os.write(fd, view)
                view = view[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
        directory_fd = os.open(self.directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        return str(path)

    def read_verified(self, capture_ref: str, expected_sha256: str, *, max_bytes: int) -> bytes:
        """Read a prior capture only when it is a regular in-directory file with the pinned hash."""
        if not isinstance(capture_ref, str) or not capture_ref:
            raise GatedTransportError("RESUME_CAPTURE_REFERENCE_MISSING")
        if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
            raise GatedTransportError("RESUME_CAPTURE_HASH_INVALID")
        path = Path(capture_ref)
        try:
            info = path.lstat()
            root_info = self.directory.lstat()
            resolved_root = self.directory.resolve(strict=True)
            resolved_path = path.resolve(strict=True)
        except OSError as exc:
            raise GatedTransportError("RESUME_CAPTURE_UNAVAILABLE") from exc
        if (
            stat.S_ISLNK(info.st_mode)
            or not stat.S_ISREG(info.st_mode)
            or stat.S_ISLNK(root_info.st_mode)
            or not stat.S_ISDIR(root_info.st_mode)
            or resolved_path.parent != resolved_root
            or info.st_size > max_bytes
        ):
            raise GatedTransportError("RESUME_CAPTURE_PATH_OR_SIZE_INVALID")
        flags = os.O_RDONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        try:
            fd = os.open(path, flags)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise GatedTransportError("RESUME_CAPTURE_NOT_REGULAR")
                body = b""
                while len(body) <= max_bytes:
                    chunk = os.read(fd, min(1024 * 1024, max_bytes + 1 - len(body)))
                    if not chunk:
                        break
                    body += chunk
            finally:
                os.close(fd)
        except OSError as exc:
            raise GatedTransportError("RESUME_CAPTURE_UNAVAILABLE") from exc
        if len(body) > max_bytes or hashlib.sha256(body).hexdigest() != expected_sha256:
            raise GatedTransportError("RESUME_CAPTURE_HASH_OR_SIZE_MISMATCH")
        return body


class ProductionSparqlHttpClient:
    """Single bounded HTTPS request or HTTP request over a managed SSH tunnel.

    Direct HTTPS authentication is supplied by an owner-configured callback.
    Tunnel mode has no HTTP credential; OpenSSH authenticates the login host
    with strict known-host checking and forwards only to the pinned Freebase
    host/port. Neither mode follows redirects or retries internally.
    """

    offline_test_only = False
    automatic_retries = 0
    follows_redirects = False

    def __init__(
        self,
        *,
        endpoint: str,
        allowed_hostname: str,
        credential_source_ref: str,
        auth_header_provider: Callable[[], tuple[str, str] | None] | None = None,
        connection_factory: Callable[..., Any] | None = None,
        transport_security_mode: str = "https_tls",
        ssh_tunnel_binding: SshTunnelBinding | None = None,
        ssh_tunnel_session: OpenSshTunnelSession | None = None,
        pbs_allocation_budget: PbsAllocationBudget | None = None,
        pbs_minimum_remaining_seconds: int = 0,
    ) -> None:
        parts = urlsplit(endpoint)
        try:
            endpoint_port = parts.port
        except ValueError as exc:
            raise ValueError("production client requires a valid endpoint port") from exc
        common_invalid = (
            not isinstance(allowed_hostname, str) or not allowed_hostname.strip()
            or parts.hostname is None
            or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment
            or parts.hostname.casefold() != allowed_hostname.casefold()
        )
        if transport_security_mode == "https_tls":
            if common_invalid or parts.scheme != "https" or ssh_tunnel_binding is not None or ssh_tunnel_session is not None:
                raise ValueError("HTTPS client requires an exact credential-free HTTPS endpoint and hostname")
            if not callable(auth_header_provider):
                raise ValueError("direct HTTPS client requires an explicit HTTP credential provider")
        elif transport_security_mode == "ssh_local_tunnel":
            if (
                common_invalid or parts.scheme != "http"
                or not isinstance(ssh_tunnel_binding, SshTunnelBinding)
                or not isinstance(ssh_tunnel_session, OpenSshTunnelSession)
                or ssh_tunnel_session.binding != ssh_tunnel_binding
                or endpoint != ssh_tunnel_binding.logical_endpoint
                or allowed_hostname != ssh_tunnel_binding.remote_host
                or endpoint_port != ssh_tunnel_binding.remote_port
                or parts.path != "/sparql"
                or auth_header_provider is not None
                or credential_source_ref != ssh_tunnel_binding.authentication_source_ref
            ):
                raise ValueError("HTTP is permitted only for the exact remote endpoint through its managed SSH tunnel")
        else:
            raise ValueError("transport_security_mode must be https_tls or ssh_local_tunnel")
        if not isinstance(credential_source_ref, str) or not credential_source_ref.strip():
            raise ValueError("production client requires an explicit credential-source reference")
        if connection_factory is not None and getattr(connection_factory, "offline_test_only", False) is not True:
            raise ValueError("injected connection factories must declare offline_test_only=True")
        self.endpoint = endpoint
        self.allowed_hostname = allowed_hostname
        self.credential_source_ref = credential_source_ref
        self.auth_header_provider = auth_header_provider
        self.transport_security_mode = transport_security_mode
        self.ssh_tunnel_binding = ssh_tunnel_binding
        self.ssh_tunnel_session = ssh_tunnel_session
        if pbs_allocation_budget is not None and not isinstance(pbs_allocation_budget, PbsAllocationBudget):
            raise ValueError("PBS allocation budget must be validated evidence")
        if type(pbs_minimum_remaining_seconds) is not int or pbs_minimum_remaining_seconds < 0:
            raise ValueError("PBS minimum remaining walltime must be a non-negative integer")
        if pbs_allocation_budget is not None and (
            ssh_tunnel_binding is None or pbs_allocation_budget.job_id != ssh_tunnel_binding.pbs_job_id
        ):
            raise ValueError("PBS allocation budget must bind the SSH tunnel job ID")
        self.pbs_allocation_budget = pbs_allocation_budget
        self.pbs_minimum_remaining_seconds = pbs_minimum_remaining_seconds
        self.trusted_tls_transport = connection_factory is None and transport_security_mode == "https_tls"
        self.trusted_channel_transport = connection_factory is None and (
            transport_security_mode == "https_tls"
            or (
                transport_security_mode == "ssh_local_tunnel"
                and isinstance(ssh_tunnel_session, OpenSshTunnelSession)
                and ssh_tunnel_session.offline_test_only is False
            )
        )
        if connection_factory is not None:
            self.transport_name = "injected_test_connection"
        elif transport_security_mode == "https_tls":
            self.transport_name = "python_https_verified_tls"
        else:
            self.transport_name = "python_http_over_managed_openssh_tunnel"
        self._gate_binding: tuple[str, str, str, str] | None = None
        self.connection_factory = connection_factory
        self.last_pbs_evidence: PbsJobEvidence | None = None

    def request_once(
        self,
        endpoint: str,
        query: str,
        *,
        timeout_seconds: float,
        allow_redirects: bool,
        automatic_retries: int,
        max_response_bytes: int,
        gate_binding: tuple[str, str, str, str] | None = None,
    ) -> SparqlHttpResponse:
        if self.trusted_channel_transport and (self._gate_binding is None or gate_binding != self._gate_binding):
            raise SparqlDispatchDenied("PRODUCTION_CLIENT_REQUIRES_GATED_TRANSPORT")
        self.last_pbs_evidence = None
        if endpoint != self.endpoint or urlsplit(endpoint).hostname.casefold() != self.allowed_hostname.casefold():
            raise GatedTransportError("ENDPOINT_OR_HOST_MISMATCH")
        if allow_redirects is not False or automatic_retries != 0:
            raise GatedTransportError("REDIRECTS_AND_HIDDEN_RETRIES_FORBIDDEN")
        auth: tuple[str, str] | None = None
        if self.transport_security_mode == "https_tls":
            try:
                auth = self.auth_header_provider() if self.auth_header_provider is not None else None
            except Exception:
                raise SparqlDispatchDenied("AUTHENTICATION_SOURCE_UNAVAILABLE_OR_INVALID") from None
            if (
                not isinstance(auth, tuple) or len(auth) != 2
                or not isinstance(auth[0], str) or not re.fullmatch(r"[A-Za-z0-9-]+", auth[0])
                or auth[0].casefold() in {"host", "content-length", "content-type", "accept", "transfer-encoding"}
                or not isinstance(auth[1], str) or not auth[1].strip()
                or any((ord(char) < 0x20 and char != "\t") or ord(char) == 0x7F for char in auth[1])
            ):
                raise SparqlDispatchDenied("AUTHENTICATION_SOURCE_UNAVAILABLE_OR_INVALID")
        parts = urlsplit(endpoint)
        port = parts.port or 443
        target = parts.path or "/"
        headers = {
            "Content-Type": "application/sparql-query; charset=utf-8",
            "Accept": "application/sparql-results+json",
            "Accept-Encoding": "identity",
        }
        if auth is not None:
            headers[auth[0]] = auth[1]
        deadline = time.monotonic() + timeout_seconds
        if self.connection_factory is None:
            if self.transport_security_mode == "https_tls":
                addresses = _resolve_host_with_timeout(
                    parts.hostname,
                    port,
                    max(0.0, deadline - time.monotonic()),
                )
                connection = _ResolvedAddressHTTPSConnection(
                    parts.hostname,
                    port,
                    timeout=max(0.0, deadline - time.monotonic()),
                    context=ssl.create_default_context(),
                    addresses=addresses,
                )
            else:
                if self.ssh_tunnel_session is None or self.ssh_tunnel_binding is None:
                    raise SparqlDispatchDenied("SSH_TUNNEL_BINDING_MISSING")
                try:
                    if not self.ssh_tunnel_session.active:
                        self.ssh_tunnel_session.start(timeout_seconds=max(0.0, deadline - time.monotonic()))
                    self.ssh_tunnel_session.ensure_active(
                        timeout_seconds=max(0.05, min(2.0, deadline - time.monotonic()))
                    )
                except SshTunnelError as exc:
                    raise SparqlDispatchDenied(str(exc)) from None
                if self.ssh_tunnel_session.binding.binding_sha256 != self.ssh_tunnel_binding.binding_sha256:
                    raise SparqlDispatchDenied("SSH_TUNNEL_BINDING_MISMATCH")
                if self.ssh_tunnel_binding.pbs_job_id is not None and self.connection_factory is None:
                    try:
                        self.last_pbs_evidence = self.ssh_tunnel_session.check_bound_pbs_job(
                            expected_job_id=self.ssh_tunnel_binding.pbs_job_id,
                            expected_compute_host=self.ssh_tunnel_binding.remote_host,
                            expected_cpus=(
                                self.pbs_allocation_budget.allocated_cpus
                                if self.pbs_allocation_budget is not None else None
                            ),
                            expected_memory_bytes=(
                                self.pbs_allocation_budget.allocated_memory_bytes
                                if self.pbs_allocation_budget is not None else None
                            ),
                            expected_walltime_seconds=(
                                self.pbs_allocation_budget.requested_walltime_seconds
                                if self.pbs_allocation_budget is not None else None
                            ),
                            minimum_remaining_seconds=self.pbs_minimum_remaining_seconds,
                            timeout_seconds=max(1.0, min(15.0, deadline - time.monotonic())),
                        )
                    except SshTunnelError as exc:
                        raise SparqlDispatchDenied(str(exc)) from None
                connection = HTTPConnection(
                    self.ssh_tunnel_binding.local_host,
                    self.ssh_tunnel_binding.local_port,
                    timeout=max(0.0, deadline - time.monotonic()),
                )
        else:
            if self.transport_security_mode == "ssh_local_tunnel" and self.ssh_tunnel_session is not None:
                self.ssh_tunnel_session.ensure_active(
                    timeout_seconds=max(0.05, min(2.0, deadline - time.monotonic()))
                )
                connect_host = self.ssh_tunnel_binding.local_host
                connect_port = self.ssh_tunnel_binding.local_port
            else:
                connect_host, connect_port = parts.hostname, port
            connection = self.connection_factory(connect_host, connect_port, timeout_seconds)
        try:
            def apply_deadline() -> None:
                remaining_time = deadline - time.monotonic()
                if remaining_time <= 0:
                    raise TimeoutError("SPARQL request exceeded total request timeout")
                if hasattr(connection, "timeout"):
                    connection.timeout = remaining_time
                sock = getattr(connection, "sock", None)
                if sock is not None:
                    sock.settimeout(remaining_time)

            connect = getattr(connection, "connect", None)
            if callable(connect):
                apply_deadline()
                connect()
            apply_deadline()
            connection.request("POST", target, body=query.encode("utf-8"), headers=headers)
            apply_deadline()
            response_obj = connection.getresponse()
            apply_deadline()
            socket_obj = getattr(connection, "sock", None)
            certificate = (
                socket_obj.getpeercert(binary_form=True)
                if socket_obj is not None and self.transport_security_mode == "https_tls"
                else None
            )
            certificate_hash = hashlib.sha256(certificate).hexdigest() if certificate else None
            chunks: list[bytes] = []
            remaining_bytes = max_response_bytes
            while remaining_bytes > 0:
                apply_deadline()
                chunk = response_obj.read(min(65_536, remaining_bytes))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining_bytes -= len(chunk)
            body = b"".join(chunks)
            response_headers = {key: value for key, value in response_obj.getheaders()}
            declared_length = next(
                (value for key, value in response_headers.items() if key.casefold() == "content-length"),
                None,
            )
            try:
                declared_too_large = declared_length is not None and int(declared_length) > max_response_bytes
            except (TypeError, ValueError):
                declared_too_large = True
            response_is_closed = getattr(response_obj, "isclosed", None)
            try:
                response_finished = bool(response_is_closed()) if callable(response_is_closed) else False
            except Exception:
                response_finished = False
            body_truncated = declared_too_large or (remaining_bytes == 0 and not response_finished)
            status_code = int(response_obj.status)
            final_url = endpoint
        finally:
            close = getattr(connection, "close", None)
            if callable(close):
                close()
        return SparqlHttpResponse(
            status_code=status_code,
            final_url=final_url,
            redirect_count=0,
            headers=response_headers,
            body=body,
            tls_verified=self.trusted_tls_transport,
            transport_name=self.transport_name,
            tls_peer_certificate_sha256=certificate_hash,
            body_truncated=body_truncated,
            transport_security_mode=self.transport_security_mode if self.trusted_channel_transport else "unverified",
            secure_channel_verified=self.trusted_channel_transport,
            tunnel_binding_sha256=(
                self.ssh_tunnel_binding.binding_sha256
                if self.transport_security_mode == "ssh_local_tunnel" and self.trusted_channel_transport
                and self.ssh_tunnel_binding is not None else None
            ),
        )

    def _bind_live_gate(
        self,
        *,
        question_id: str,
        run_id: str,
        policy_sha256: str,
        approval_reference: str,
    ) -> None:
        """Bind this client to the already validated one-question policy gate."""
        if not self.trusted_channel_transport:
            raise GatedTransportError("unverified or injected connections cannot be live-bound")
        if not question_id or not run_id or not policy_sha256 or not approval_reference:
            raise GatedTransportError("live gate binding is incomplete")
        self._gate_binding = (question_id, run_id, policy_sha256, approval_reference)


@dataclass(slots=True)
class SharedSparqlBudget:
    policy: SparqlTransportPolicy
    clock: Any = time.monotonic
    started_at: float = field(init=False)
    reserved_attempts: int = field(default=0, init=False)
    reserved_spend_usd: float = field(default=0.0, init=False)
    attempts_by_case: dict[str, int] = field(default_factory=dict, init=False)
    restored_run_ids: set[str] = field(default_factory=set, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def __post_init__(self) -> None:
        self.started_at = self.clock()

    def reserve(self, case_key: str, method: str) -> tuple[float, int]:
        with self._lock:
            elapsed = self.clock() - self.started_at
            if elapsed >= self.policy.max_total_wall_seconds:
                raise SparqlDispatchDenied("TOTAL_WALL_TIME_CAP")
            case_count = self.attempts_by_case.get(case_key, 0)
            if self.reserved_attempts >= self.policy.max_total_attempts:
                raise SparqlDispatchDenied("TOTAL_PHYSICAL_ATTEMPT_CAP")
            if case_count >= self.policy.attempt_cap(method):
                raise SparqlDispatchDenied("QUESTION_METHOD_ATTEMPT_CAP")
            next_spend = self.reserved_spend_usd
            if self.policy.budget_accounting_mode == "usd_per_attempt":
                next_spend += float(self.policy.max_cost_per_attempt_usd)
                if next_spend > float(self.policy.max_total_spend_usd) + 1e-12:
                    raise SparqlDispatchDenied("TOTAL_SPEND_CAP")
            self.reserved_attempts += 1
            self.attempts_by_case[case_key] = case_count + 1
            self.reserved_spend_usd = next_spend
            remaining = self.policy.max_total_wall_seconds - elapsed
            return min(self.policy.request_timeout_seconds, remaining), case_count + 1

    def restore_from_events(
        self,
        run_id: str,
        question_id: str,
        events: Sequence[Mapping[str, Any]],
    ) -> None:
        """Restore durable reservations once so process resume cannot reset budgets."""
        with self._lock:
            if run_id in self.restored_run_ids:
                return
            if self.reserved_attempts or self.reserved_spend_usd or self.attempts_by_case:
                raise SparqlDispatchDenied("BUDGET_RESTORE_REQUIRES_FRESH_SHARED_BUDGET")
            reservations = [
                event for event in events
                if event.get("event") == "pre_dispatch_reservation"
                and event.get("run_id") == run_id
                and event.get("question_id") == question_id
            ]
            if any(event.get("policy_sha256") != self.policy.policy_sha256 for event in reservations):
                raise SparqlDispatchDenied("ATTEMPT_LEDGER_POLICY_MISMATCH")
            spend = 0.0
            attempts_by_case: dict[str, int] = {}
            timestamps: list[datetime] = []
            for event in reservations:
                method = event.get("method")
                cost = event.get("reserved_cost_usd")
                timestamp = event.get("reserved_at_utc")
                common_invalid = not isinstance(method, str) or method not in dict(self.policy.attempt_caps_by_method) or not isinstance(timestamp, str)
                if self.policy.budget_accounting_mode == "usd_per_attempt":
                    cost_invalid = (
                        not isinstance(cost, (int, float)) or isinstance(cost, bool)
                        or not math.isfinite(float(cost)) or float(cost) < 0
                    )
                else:
                    cost_invalid = (
                        cost is not None
                        or event.get("budget_accounting_mode") != "pbs_job_allocation_su"
                        or event.get("pbs_job_allocation_cap_su") != self.policy.pbs_allocation_budget.allocation_cap_su
                        or event.get("pbs_quota_evidence_ref") != self.policy.pbs_allocation_budget.evidence_ref
                        or event.get("pbs_quota_evidence_sha256") != self.policy.pbs_allocation_budget.evidence_sha256
                    )
                if common_invalid or cost_invalid:
                    raise SparqlDispatchDenied("ATTEMPT_LEDGER_RESERVATION_INVALID")
                try:
                    parsed = datetime.fromisoformat(timestamp)
                except ValueError as exc:
                    raise SparqlDispatchDenied("ATTEMPT_LEDGER_TIMESTAMP_INVALID") from exc
                if parsed.tzinfo is None:
                    raise SparqlDispatchDenied("ATTEMPT_LEDGER_TIMESTAMP_INVALID")
                timestamps.append(parsed.astimezone(timezone.utc))
                if self.policy.budget_accounting_mode == "usd_per_attempt":
                    spend += float(cost)
                case_key = f"{question_id}:{method}"
                attempts_by_case[case_key] = attempts_by_case.get(case_key, 0) + 1
            spend_cap = self.policy.max_total_spend_usd
            if len(reservations) > self.policy.max_total_attempts or (
                self.policy.budget_accounting_mode == "usd_per_attempt"
                and spend_cap is not None and spend > spend_cap + 1e-12
            ):
                raise SparqlDispatchDenied("ATTEMPT_LEDGER_EXCEEDS_POLICY_CAP")
            if any(count > self.policy.attempt_cap(key.rsplit(":", 1)[-1]) for key, count in attempts_by_case.items()):
                raise SparqlDispatchDenied("ATTEMPT_LEDGER_EXCEEDS_METHOD_CAP")
            if timestamps:
                first = min(timestamps)
                now = datetime.now(timezone.utc)
                if first > now:
                    raise SparqlDispatchDenied("ATTEMPT_LEDGER_TIMESTAMP_IN_FUTURE")
                elapsed = (now - first).total_seconds()
                self.started_at = self.clock() - elapsed
            self.reserved_attempts = len(reservations)
            self.reserved_spend_usd = spend
            self.attempts_by_case.update(attempts_by_case)
            self.restored_run_ids.add(run_id)


class GatedSparqlTransport:
    """Bounded SPARQL query executor with write-ahead accounting and capture."""

    RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})

    def __init__(
        self,
        client: SingleAttemptSparqlClient,
        *,
        policy: SparqlTransportPolicy,
        budget: SharedSparqlBudget,
        question_id: str,
        method: str,
        run_id: str,
        ledger: AttemptLedger | None = None,
        capture_store: ResponseCaptureStore | None = None,
        dispatch_approval: LiveDispatchApproval | None = None,
        trusted_approval_verifier: Callable[[LiveDispatchApproval, SparqlTransportPolicy], bool] | None = None,
        phase_name: str | None = None,
        phase_scope_sha256: str | None = None,
        phase_attempt_cap: int | None = None,
    ) -> None:
        if type(getattr(client, "automatic_retries", None)) is not int or client.automatic_retries != 0:
            raise GatedTransportError("client must disable hidden automatic retries")
        if getattr(client, "follows_redirects", None) is not False:
            raise GatedTransportError("client must disable automatic redirects")
        if budget.policy != policy:
            raise GatedTransportError("shared budget policy does not match transport policy")
        for label, value in (("question_id", question_id), ("method", method), ("run_id", run_id)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{label} must be a non-empty string")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", run_id):
            raise ValueError("run_id contains unsafe characters for evidence filenames")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,24}", method):
            raise ValueError("method contains unsafe characters for evidence filenames")
        offline_client = getattr(client, "offline_test_only", False) is True
        if not offline_client and not isinstance(client, ProductionSparqlHttpClient):
            raise GatedTransportError("non-test clients must use ProductionSparqlHttpClient")
        supplied_phase_scope = (phase_name, phase_scope_sha256, phase_attempt_cap)
        if any(value is not None for value in supplied_phase_scope):
            if (
                phase_name not in {"discovery", "execution"}
                or not isinstance(phase_scope_sha256, str)
                or not re.fullmatch(r"[0-9a-f]{64}", phase_scope_sha256)
                or type(phase_attempt_cap) is not int
                or not 1 <= phase_attempt_cap <= (4 if phase_name == "discovery" else 6)
                or (method == "discovery") != (phase_name == "discovery")
            ):
                raise GatedTransportError("stage authorization scope is invalid for this transport method")
        if not offline_client and any(value is None for value in supplied_phase_scope):
            raise GatedTransportError("production dispatch requires a separately scoped discovery/execution approval")
        if offline_client:
            self.ledger = ledger or MemoryAttemptLedger()
            self.capture_store = capture_store or MemoryResponseCaptureStore()
        else:
            if not isinstance(client, ProductionSparqlHttpClient):
                raise GatedTransportError("non-test clients must use ProductionSparqlHttpClient")
            if not policy.live_dispatch_enabled:
                raise GatedTransportError("production dispatch is disabled by policy")
            if policy.pbs_allocation_budget is not None:
                try:
                    policy.pbs_allocation_budget.verify_evidence_file()
                except NsccPbsEvidenceError as exc:
                    raise GatedTransportError(str(exc)) from exc
            if method not in dict(policy.attempt_caps_by_method):
                raise GatedTransportError("production method has no explicit per-phase attempt cap")
            q03_phase_caps = dict(policy.attempt_caps_by_method)
            if not (
                policy.max_total_attempts <= 10
                and q03_phase_caps.get("discovery", 11) <= 4
                and q03_phase_caps.get("control", 11) <= 4
                and q03_phase_caps.get("treatment", 11) <= 2
                and policy.max_retries_per_query == 0
                and policy.request_timeout_seconds <= 30
                and policy.max_total_wall_seconds <= 300
                and policy.max_response_rows <= 100
                and policy.max_response_bytes <= 1_000_000
                and policy.max_query_bytes <= 262_144
            ):
                raise GatedTransportError("production policy exceeds the fixed Q03 pilot safety ceilings")
            if not client.trusted_channel_transport:
                raise GatedTransportError("production dispatch requires built-in verified TLS or managed SSH-tunnel transport")
            if (
                client.endpoint != policy.endpoint
                or client.allowed_hostname != policy.allowed_hostname
                or client.credential_source_ref != policy.credential_source_ref
                or client.transport_security_mode != policy.transport_security_mode
                or client.ssh_tunnel_binding != policy.ssh_tunnel_binding
                or client.pbs_allocation_budget != policy.pbs_allocation_budget
                or (
                    policy.budget_accounting_mode == "pbs_job_allocation_su"
                    and client.pbs_minimum_remaining_seconds != int(policy.max_total_wall_seconds)
                )
            ):
                raise GatedTransportError("production client endpoint, transport, hostname, or credential source mismatch")
            if not isinstance(dispatch_approval, LiveDispatchApproval):
                raise GatedTransportError("production dispatch requires explicit scoped owner authorization")
            if (
                dispatch_approval.phase_name != phase_name
                or dispatch_approval.phase_scope_sha256 != phase_scope_sha256
                or dispatch_approval.phase_attempt_cap != phase_attempt_cap
                or not dispatch_approval.phase_approval_reference
                or not dispatch_approval.phase_approval_sha256
            ):
                raise GatedTransportError("dispatch approval does not include the separate stage authorization")
            if (
                dispatch_approval.question_id != question_id
                or dispatch_approval.endpoint != policy.endpoint
                or dispatch_approval.approval_reference != policy.approval_reference
                or dispatch_approval.max_physical_attempts != phase_attempt_cap
                or dispatch_approval.policy_sha256 != policy.policy_sha256
            ):
                raise GatedTransportError("owner authorization does not cover this question, endpoint, and stage attempt cap")
            if not callable(trusted_approval_verifier):
                raise GatedTransportError("production dispatch requires an independent trusted authorization verifier")
            try:
                approval_is_trusted = trusted_approval_verifier(dispatch_approval, policy)
            except Exception:
                approval_is_trusted = False
            if approval_is_trusted is not True:
                raise GatedTransportError("owner authorization evidence is unverified")
            if not isinstance(ledger, JsonlAttemptLedger):
                raise GatedTransportError("production dispatch requires a durable write-ahead attempt ledger")
            if not isinstance(capture_store, FileResponseCaptureStore):
                raise GatedTransportError("production dispatch requires durable raw-response capture")
            if (
                dispatch_approval.run_id != run_id
                or Path(dispatch_approval.attempt_ledger_path).resolve() != ledger.path.resolve()
                or Path(dispatch_approval.response_capture_directory).resolve() != capture_store.directory.resolve()
                or Path(policy.attempt_ledger_path or "").resolve() != ledger.path.resolve()
                or Path(policy.response_capture_directory or "").resolve() != capture_store.directory.resolve()
            ):
                raise GatedTransportError("approval does not cover this run ID and evidence-store paths")
            client._bind_live_gate(
                question_id=question_id,
                run_id=run_id,
                policy_sha256=policy.policy_sha256,
                approval_reference=policy.approval_reference or "",
            )
            self.ledger = ledger
            self.capture_store = capture_store
        self.client = client
        self.policy = policy
        self.budget = budget
        self.question_id = question_id
        self.method = method
        self.dispatch_approval = dispatch_approval
        self.phase_name = phase_name
        self.phase_scope_sha256 = phase_scope_sha256
        self.phase_attempt_cap = phase_attempt_cap
        self.phase_approval_reference = dispatch_approval.phase_approval_reference if dispatch_approval else None
        self.phase_approval_sha256 = dispatch_approval.phase_approval_sha256 if dispatch_approval else None
        self.case_key = f"{question_id}:{method}"
        self.run_id = run_id
        self.logical_queries = 0
        self.attempts: list[dict[str, Any]] = []
        if isinstance(self.ledger, JsonlAttemptLedger):
            try:
                self.budget.restore_from_events(self.run_id, self.question_id, self.ledger.read_events())
            except SparqlDispatchDenied as exc:
                raise GatedTransportError(str(exc)) from exc

    def _request_id(self, logical_query_no: int, attempt_no: int) -> str:
        question_short = hashlib.sha256(self.question_id.encode("utf-8")).hexdigest()[:10]
        return f"{self.run_id}:{self.method}:{question_short}:sparql:{logical_query_no:04d}:{attempt_no:02d}"

    def capture_manifest(self, *, question_input_sha256: str) -> dict[str, Any]:
        """Return a hashed manifest that a trusted verifier must independently attest."""
        if not re.fullmatch(r"[0-9a-f]{64}", question_input_sha256):
            raise ValueError("question_input_sha256 must be a lowercase SHA-256")
        ledger_path = getattr(self.ledger, "path", None)
        ledger_sha256 = (
            hashlib.sha256(Path(ledger_path).read_bytes()).hexdigest()
            if ledger_path is not None and Path(ledger_path).is_file()
            else None
        )
        payload = {
            "schema": "cwq50.sparql-transport-capture.v1",
            "capture_origin": (
                "captured_runtime"
                if isinstance(self.client, ProductionSparqlHttpClient) and self.client.trusted_channel_transport
                else "mock_fixture"
            ),
            "question_id": self.question_id,
            "question_input_sha256": question_input_sha256,
            "run_id": self.run_id,
            "method": self.method,
            "endpoint_url": self.policy.endpoint,
            "allowed_hostname": self.policy.allowed_hostname or urlsplit(self.policy.endpoint).hostname,
            "transport_security_mode": self.policy.transport_security_mode,
            "ssh_tunnel_binding": (
                asdict(self.policy.ssh_tunnel_binding) if self.policy.ssh_tunnel_binding is not None else None
            ),
            "ssh_tunnel_binding_sha256": (
                self.policy.ssh_tunnel_binding.binding_sha256
                if self.policy.ssh_tunnel_binding is not None else None
            ),
            "local_connection_endpoint": (
                self.policy.ssh_tunnel_binding.local_endpoint
                if self.policy.ssh_tunnel_binding is not None else None
            ),
            "kg_snapshot_id": self.policy.kg_snapshot_id,
            "kg_snapshot_sha256": self.policy.kg_snapshot_sha256,
            "snapshot_provenance_ref": self.policy.snapshot_provenance_ref,
            "source_provenance_ref": self.policy.source_provenance_ref,
            "credential_source_ref": self.policy.credential_source_ref,
            "quota_evidence_ref": self.policy.quota_evidence_ref,
            "endpoint_completeness_evidence_ref": self.policy.endpoint_completeness_evidence_ref,
            "scheduler_job_id": self.policy.scheduler_job_id,
            "scheduler_compute_host": self.policy.scheduler_compute_host,
            "dataset_manifest_sha256": self.policy.dataset_manifest_sha256,
            "named_graph_iri": self.policy.named_graph_iri,
            "runtime_binding_sha256": self.policy.runtime_binding_sha256,
            "policy_sha256": self.policy.policy_sha256,
            "attempt_ledger_ref": str(ledger_path) if ledger_path is not None else None,
            "attempt_ledger_sha256": ledger_sha256,
            "response_capture_directory": self.policy.response_capture_directory,
            "max_total_attempts": self.policy.max_total_attempts,
            "max_retries_per_query": self.policy.max_retries_per_query,
            "max_response_bytes": self.policy.max_response_bytes,
            "max_response_rows": self.policy.max_response_rows,
            "request_timeout_seconds": self.policy.request_timeout_seconds,
            "max_total_wall_seconds": self.policy.max_total_wall_seconds,
            "max_total_spend_usd": self.policy.max_total_spend_usd,
            "max_cost_per_attempt_usd": self.policy.max_cost_per_attempt_usd,
            "budget_accounting_mode": self.policy.budget_accounting_mode,
            "pbs_allocation_budget": (
                self.policy.pbs_allocation_budget.to_dict()
                if self.policy.pbs_allocation_budget is not None else None
            ),
            "approval_reference": self.policy.approval_reference,
            "attempts": [dict(attempt) for attempt in self.attempts],
        }
        digest = hashlib.sha256(_canonical_json_line(payload).rstrip(b"\n")).hexdigest()
        return {**payload, "manifest_sha256": digest}

    @staticmethod
    def _header(headers: Mapping[str, str], name: str) -> str | None:
        return next((value for key, value in headers.items() if key.casefold() == name.casefold()), None)

    @staticmethod
    def _decode_result(body: bytes) -> list[dict[str, Any]]:
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GatedTransportError("MALFORMED_JSON") from exc
        if not isinstance(payload, Mapping):
            raise GatedTransportError("MALFORMED_SPARQL_RESULT")
        head = payload.get("head")
        results = payload.get("results")
        if not isinstance(head, Mapping) or not isinstance(head.get("vars"), list):
            raise GatedTransportError("MALFORMED_SPARQL_HEAD")
        variables = head["vars"]
        if any(not isinstance(name, str) or not name for name in variables):
            raise GatedTransportError("MALFORMED_SPARQL_VARIABLES")
        if not isinstance(results, Mapping) or not isinstance(results.get("bindings"), list):
            raise GatedTransportError("MALFORMED_SPARQL_BINDINGS")
        rows = results["bindings"]
        for row in rows:
            if not isinstance(row, Mapping) or not set(row).issubset(set(variables)):
                raise GatedTransportError("MALFORMED_SPARQL_ROW")
            for binding in row.values():
                if (
                    not isinstance(binding, Mapping)
                    or not isinstance(binding.get("type"), str)
                    or not isinstance(binding.get("value"), str)
                ):
                    raise GatedTransportError("MALFORMED_SPARQL_BINDING")
        return rows

    def _record(
        self,
        *,
        request_id: str,
        attempt_no: int,
        query_hash: str,
        query_bytes: int,
        started: float,
        outcome: str,
        dispatched: bool,
        cost_usd: float | None,
        status_code: int | None = None,
        response: SparqlHttpResponse | None = None,
        failure_code: str | None = None,
        capture_ref: str | None = None,
        response_rows: int = 0,
    ) -> None:
        body = response.body if response is not None and isinstance(response.body, bytes) else b""
        record = {
                "request_id": request_id,
                "attempt_no": attempt_no,
                "logical_query_no": self.logical_queries,
                "question_id": self.question_id,
                "method": self.method,
                "run_id": self.run_id,
                "service": "sparql",
                "outcome": outcome,
                "request_sha256": query_hash,
                "endpoint_url": self.policy.endpoint,
                "allowed_hostname": self.policy.allowed_hostname or urlsplit(self.policy.endpoint).hostname,
                "transport_security_mode": self.policy.transport_security_mode,
                "tunnel_binding_sha256": (
                    self.policy.ssh_tunnel_binding.binding_sha256
                    if self.policy.ssh_tunnel_binding is not None else None
                ),
                "local_connection_endpoint": (
                    self.policy.ssh_tunnel_binding.local_endpoint
                    if self.policy.ssh_tunnel_binding is not None else None
                ),
                "dispatched": dispatched,
                "retry": attempt_no > 1,
                "input_tokens": 0,
                "output_tokens": 0,
                "query_bytes": query_bytes,
                "response_bytes": len(body),
                "response_sha256": hashlib.sha256(body).hexdigest() if body else None,
                "response_capture_ref": capture_ref,
                "response_rows": response_rows,
                "response_body_truncated": response.body_truncated if response is not None else None,
                "cost_usd": cost_usd if self.policy.budget_accounting_mode == "usd_per_attempt" else None,
                "budget_accounting_mode": self.policy.budget_accounting_mode,
                "pbs_job_allocation_cap_su": (
                    self.policy.pbs_allocation_budget.allocation_cap_su
                    if self.policy.pbs_allocation_budget is not None else None
                ),
                "pbs_quota_evidence_ref": (
                    self.policy.pbs_allocation_budget.evidence_ref
                    if self.policy.pbs_allocation_budget is not None else None
                ),
                "pbs_quota_evidence_sha256": (
                    self.policy.pbs_allocation_budget.evidence_sha256
                    if self.policy.pbs_allocation_budget is not None else None
                ),
                "latency_ms": max(0.0, (self.budget.clock() - started) * 1000),
                "http_status": status_code,
                "redirect_count": response.redirect_count if response is not None else 0,
                "final_url": response.final_url if response is not None else None,
                "final_url_matches_allowlist": response.final_url == self.policy.endpoint if response is not None else None,
                "tls_verified": response.tls_verified if response is not None else None,
                "tls_peer_certificate_sha256": response.tls_peer_certificate_sha256 if response is not None else None,
                "transport_name": response.transport_name if response is not None else None,
                "transport_security_mode": response.transport_security_mode if response is not None else None,
                "secure_channel_verified": response.secure_channel_verified if response is not None else None,
                "tunnel_binding_sha256": response.tunnel_binding_sha256 if response is not None else None,
                "local_connection_endpoint": (
                    self.policy.ssh_tunnel_binding.local_endpoint
                    if self.policy.ssh_tunnel_binding is not None else None
                ),
                "safe_response_headers_json": json.dumps(
                    self._safe_response_headers(response.headers),
                    sort_keys=True,
                    separators=(",", ":"),
                ) if response is not None else "{}",
                "failure_code": failure_code,
                "policy_sha256": self.policy.policy_sha256,
                "phase_name": self.phase_name,
                "phase_scope_sha256": self.phase_scope_sha256,
                "phase_attempt_cap": self.phase_attempt_cap,
                "phase_approval_reference": self.phase_approval_reference,
                "phase_approval_sha256": self.phase_approval_sha256,
                "approval_reference": self.policy.approval_reference,
                "kg_snapshot_id": self.policy.kg_snapshot_id,
                "kg_snapshot_sha256": self.policy.kg_snapshot_sha256,
                "snapshot_provenance_ref": self.policy.snapshot_provenance_ref,
                "source_provenance_ref": self.policy.source_provenance_ref,
                "scheduler_job_id": self.policy.scheduler_job_id,
                "scheduler_compute_host": self.policy.scheduler_compute_host,
                "dataset_manifest_sha256": self.policy.dataset_manifest_sha256,
                "named_graph_iri": self.policy.named_graph_iri,
                "runtime_binding_sha256": self.policy.runtime_binding_sha256,
                "pbs_job_evidence": (
                    self.client.last_pbs_evidence.to_dict()
                    if isinstance(self.client, ProductionSparqlHttpClient)
                    and self.client.last_pbs_evidence is not None else None
                ),
            }
        self.attempts.append(record)
        try:
            if dispatched:
                self.ledger.complete_attempt(record)
            else:
                self.ledger.record_denial(record)
        except Exception as exc:
            raise GatedTransportError("ATTEMPT_LEDGER_WRITE_FAILED") from exc

    @staticmethod
    def _safe_response_headers(headers: Mapping[str, str]) -> dict[str, str]:
        allowed = {"content-type", "content-length", "content-encoding", "date", "etag", "last-modified", "retry-after"}
        return {
            key.casefold(): value[:512]
            for key, value in headers.items()
            if key.casefold() in allowed
        }

    def _capture(self, request_id: str, response: SparqlHttpResponse) -> str:
        try:
            return self.capture_store.capture(request_id, response.body)
        except Exception as exc:
            raise GatedTransportError("RESPONSE_CAPTURE_WRITE_FAILED") from exc

    def _replay_completed_query(self, query_hash: str, query_bytes: int) -> Mapping[str, Any] | None:
        """Replay one exact prior successful query; ambiguous outcomes never redispatch."""
        if not isinstance(self.ledger, JsonlAttemptLedger):
            return None
        try:
            events = self.ledger.read_events()
        except SparqlDispatchDenied as exc:
            raise GatedTransportError(str(exc)) from exc
        matching = [
            event for event in events
            if event.get("run_id") == self.run_id
            and event.get("question_id") == self.question_id
            and event.get("method") == self.method
            and event.get("logical_query_no") == self.logical_queries
            and event.get("event") in {"pre_dispatch_reservation", "attempt_result", "dispatch_denied"}
        ]
        if not matching:
            return None
        reservations = [event for event in matching if event.get("event") == "pre_dispatch_reservation"]
        results = [event for event in matching if event.get("event") == "attempt_result"]
        denials = [event for event in matching if event.get("event") == "dispatch_denied"]
        if (
            len(reservations) != 1
            or len(results) != 1
            or denials
            or reservations[0].get("request_id") != results[0].get("request_id")
        ):
            raise GatedTransportError("RESUME_PRIOR_ATTEMPT_AMBIGUOUS")
        reservation, result = reservations[0], results[0]
        request_id = self._request_id(self.logical_queries, 1)
        if any(
            event.get("request_id") != request_id
            or event.get("request_sha256", event.get("request_sha256")) != query_hash
            or event.get("policy_sha256") != self.policy.policy_sha256
            or event.get("endpoint_url") != self.policy.endpoint
            for event in (reservation, result)
        ):
            raise GatedTransportError("RESUME_PRIOR_ATTEMPT_BINDING_MISMATCH")
        if (
            reservation.get("query_bytes") != query_bytes
            or result.get("query_bytes") != query_bytes
            or result.get("outcome") != "completed"
            or result.get("dispatched") is not True
            or result.get("failure_code") is not None
            or result.get("http_status") is None
            or result.get("redirect_count") != 0
            or result.get("final_url") != self.policy.endpoint
            or result.get("final_url_matches_allowlist") is not True
            or result.get("retry") is not False
        ):
            raise GatedTransportError("RESUME_PRIOR_ATTEMPT_NOT_REPLAYABLE")
        capture_ref = result.get("response_capture_ref")
        response_hash = result.get("response_sha256")
        capture_store = self.capture_store
        if not isinstance(capture_store, FileResponseCaptureStore) or not isinstance(response_hash, str):
            raise GatedTransportError("RESUME_DURABLE_CAPTURE_REQUIRED")
        body = capture_store.read_verified(
            capture_ref,
            response_hash,
            max_bytes=self.policy.max_response_bytes,
        )
        rows = self._decode_result(body)
        if len(rows) != result.get("response_rows") or len(rows) > self.policy.max_response_rows:
            raise GatedTransportError("RESUME_CAPTURE_ROW_COUNT_MISMATCH")
        if isinstance(self.client, ProductionSparqlHttpClient) and (
            result.get("transport_security_mode") != self.policy.transport_security_mode
            or result.get("tunnel_binding_sha256") != (
                self.policy.ssh_tunnel_binding.binding_sha256
                if self.policy.ssh_tunnel_binding is not None else None
            )
        ):
            raise GatedTransportError("RESUME_TRANSPORT_BINDING_MISMATCH")
        self.attempts.append(dict(result))
        return {"status": "ok", "rows": rows}

    def __call__(self, query: str) -> Mapping[str, Any]:
        if not isinstance(query, str) or not query:
            raise TypeError("SPARQL query must be non-empty text")
        self.logical_queries += 1
        encoded = query.encode("utf-8")
        query_hash = hashlib.sha256(encoded).hexdigest()
        if len(encoded) > self.policy.max_query_bytes:
            request_id = self._request_id(self.logical_queries, 1)
            started = self.budget.clock()
            self._record(
                request_id=request_id,
                attempt_no=1,
                query_hash=query_hash,
                query_bytes=len(encoded),
                started=started,
                outcome="denied_before_dispatch",
                dispatched=False,
                cost_usd=0.0,
                failure_code="QUERY_SIZE_CAP",
            )
            raise SparqlDispatchDenied("QUERY_SIZE_CAP")
        if not self.policy.live_dispatch_enabled:
            request_id = self._request_id(self.logical_queries, 1)
            started = self.budget.clock()
            self._record(
                request_id=request_id,
                attempt_no=1,
                query_hash=query_hash,
                query_bytes=len(encoded),
                started=started,
                outcome="denied_before_dispatch",
                dispatched=False,
                cost_usd=0.0,
                failure_code="LIVE_DISPATCH_DISABLED",
            )
            raise SparqlDispatchDenied("LIVE_DISPATCH_DISABLED")

        replayed = self._replay_completed_query(query_hash, len(encoded))
        if replayed is not None:
            return replayed

        for attempt_no in range(1, self.policy.max_retries_per_query + 2):
            request_id = self._request_id(self.logical_queries, attempt_no)
            started = self.budget.clock()
            try:
                timeout_seconds, _ = self.budget.reserve(self.case_key, self.method)
            except SparqlDispatchDenied as exc:
                self._record(
                    request_id=request_id,
                    attempt_no=attempt_no,
                    query_hash=query_hash,
                    query_bytes=len(encoded),
                    started=started,
                    outcome="denied_before_dispatch",
                    dispatched=False,
                    cost_usd=0.0,
                    failure_code=exc.reason,
                )
                raise

            reservation = {
                "request_id": request_id,
                "question_id": self.question_id,
                "method": self.method,
                "run_id": self.run_id,
                "logical_query_no": self.logical_queries,
                "attempt_no": attempt_no,
                "endpoint_url": self.policy.endpoint,
                "allowed_hostname": self.policy.allowed_hostname or urlsplit(self.policy.endpoint).hostname,
                "request_sha256": query_hash,
                "query_bytes": len(encoded),
                "reserved_cost_usd": self.policy.max_cost_per_attempt_usd,
                "budget_accounting_mode": self.policy.budget_accounting_mode,
                "pbs_job_allocation_cap_su": (
                    self.policy.pbs_allocation_budget.allocation_cap_su
                    if self.policy.pbs_allocation_budget is not None else None
                ),
                "pbs_quota_evidence_ref": (
                    self.policy.pbs_allocation_budget.evidence_ref
                    if self.policy.pbs_allocation_budget is not None else None
                ),
                "pbs_quota_evidence_sha256": (
                    self.policy.pbs_allocation_budget.evidence_sha256
                    if self.policy.pbs_allocation_budget is not None else None
                ),
                "policy_sha256": self.policy.policy_sha256,
                "phase_name": self.phase_name,
                "phase_scope_sha256": self.phase_scope_sha256,
                "phase_attempt_cap": self.phase_attempt_cap,
                "phase_approval_reference": self.phase_approval_reference,
                "phase_approval_sha256": self.phase_approval_sha256,
                "approval_reference": self.policy.approval_reference,
                "requested_timeout_seconds": timeout_seconds,
                "response_byte_cap": self.policy.max_response_bytes,
                "response_row_cap": self.policy.max_response_rows,
                "max_total_physical_attempts": self.policy.max_total_attempts,
                "max_attempts_per_question_method": self.policy.attempt_cap(self.method),
                "max_retries_per_query": self.policy.max_retries_per_query,
                "max_total_spend_usd": self.policy.max_total_spend_usd,
                "max_total_wall_seconds": self.policy.max_total_wall_seconds,
                "reserved_at_utc": datetime.now(timezone.utc).isoformat(),
            }
            try:
                self.ledger.reserve_before_dispatch(reservation)
            except SparqlDispatchDenied as exc:
                denial = {
                    **reservation,
                    "outcome": "denied_before_dispatch",
                    "dispatched": False,
                    "failure_code": exc.reason,
                }
                self.attempts.append(denial)
                try:
                    self.ledger.record_denial(denial)
                except Exception:
                    pass
                raise
            except Exception as exc:
                denial = {
                    **reservation,
                    "outcome": "denied_before_dispatch",
                    "dispatched": False,
                    "failure_code": "WRITE_AHEAD_LEDGER_FAILED",
                }
                self.attempts.append(denial)
                raise SparqlDispatchDenied("WRITE_AHEAD_LEDGER_FAILED") from exc

            try:
                request_kwargs = {
                    "timeout_seconds": timeout_seconds,
                    "allow_redirects": False,
                    "automatic_retries": 0,
                    "max_response_bytes": self.policy.max_response_bytes,
                }
                if isinstance(self.client, ProductionSparqlHttpClient):
                    request_kwargs["gate_binding"] = (
                        self.question_id,
                        self.run_id,
                        self.policy.policy_sha256,
                        self.policy.approval_reference or "",
                    )
                response = self.client.request_once(self.policy.endpoint, query, **request_kwargs)
            except SparqlDispatchDenied as exc:
                self._record(
                    request_id=request_id,
                    attempt_no=attempt_no,
                    query_hash=query_hash,
                    query_bytes=len(encoded),
                    started=started,
                    outcome="denied_before_dispatch",
                    dispatched=False,
                    cost_usd=0.0,
                    failure_code=exc.reason,
                )
                raise
            except TimeoutError:
                self._record(
                    request_id=request_id,
                    attempt_no=attempt_no,
                    query_hash=query_hash,
                    query_bytes=len(encoded),
                    started=started,
                    outcome="timeout",
                    dispatched=True,
                    cost_usd=self.policy.max_cost_per_attempt_usd,
                    failure_code="TIMEOUT",
                )
                if attempt_no <= self.policy.max_retries_per_query:
                    continue
                raise
            except Exception as exc:
                self._record(
                    request_id=request_id,
                    attempt_no=attempt_no,
                    query_hash=query_hash,
                    query_bytes=len(encoded),
                    started=started,
                    outcome="failed",
                    dispatched=True,
                    cost_usd=self.policy.max_cost_per_attempt_usd,
                    failure_code="CLIENT_FAILURE",
                )
                raise GatedTransportError("CLIENT_FAILURE") from exc

            if not isinstance(response, SparqlHttpResponse):
                self._record(
                    request_id=request_id,
                    attempt_no=attempt_no,
                    query_hash=query_hash,
                    query_bytes=len(encoded),
                    started=started,
                    outcome="failed",
                    dispatched=True,
                    cost_usd=self.policy.max_cost_per_attempt_usd,
                    failure_code="INVALID_HTTP_RESPONSE",
                )
                raise GatedTransportError("INVALID_HTTP_RESPONSE")

            try:
                capture_ref = self._capture(request_id, response)
            except GatedTransportError as exc:
                self._record(
                    request_id=request_id,
                    attempt_no=attempt_no,
                    query_hash=query_hash,
                    query_bytes=len(encoded),
                    started=started,
                    outcome="failed",
                    dispatched=True,
                    cost_usd=self.policy.max_cost_per_attempt_usd,
                    status_code=response.status_code,
                    response=response,
                    failure_code=str(exc),
                )
                raise

            if (
                response.final_url != self.policy.endpoint
                or response.redirect_count != 0
                or 300 <= response.status_code < 400
            ):
                self._record(
                    request_id=request_id,
                    attempt_no=attempt_no,
                    query_hash=query_hash,
                    query_bytes=len(encoded),
                    started=started,
                    outcome="redirect_rejected",
                    dispatched=True,
                    cost_usd=self.policy.max_cost_per_attempt_usd,
                    status_code=response.status_code,
                    response=response,
                    failure_code="REDIRECT_REJECTED",
                    capture_ref=capture_ref,
                )
                raise GatedTransportError("REDIRECT_REJECTED")

            secure_response = False
            if isinstance(self.client, ProductionSparqlHttpClient):
                if self.policy.transport_security_mode == "https_tls":
                    secure_response = (
                        response.tls_verified is True
                        and response.secure_channel_verified is True
                        and response.transport_security_mode == "https_tls"
                        and response.transport_name == "python_https_verified_tls"
                        and response.tls_peer_certificate_sha256 is not None
                    )
                elif self.policy.transport_security_mode == "ssh_local_tunnel":
                    binding = self.policy.ssh_tunnel_binding
                    secure_response = (
                        binding is not None
                        and response.tls_verified is False
                        and response.secure_channel_verified is True
                        and response.transport_security_mode == "ssh_local_tunnel"
                        and response.transport_name == "python_http_over_managed_openssh_tunnel"
                        and response.tunnel_binding_sha256 == binding.binding_sha256
                    )
            if isinstance(self.client, ProductionSparqlHttpClient) and not secure_response:
                self._record(
                    request_id=request_id,
                    attempt_no=attempt_no,
                    query_hash=query_hash,
                    query_bytes=len(encoded),
                    started=started,
                    outcome="failed",
                    dispatched=True,
                    cost_usd=self.policy.max_cost_per_attempt_usd,
                    status_code=response.status_code,
                    response=response,
                    failure_code="UNVERIFIED_TRANSPORT_SECURITY",
                    capture_ref=capture_ref,
                )
                raise GatedTransportError("UNVERIFIED_TRANSPORT_SECURITY")

            response_content_encoding = self._header(response.headers, "content-encoding") or "identity"
            if response.body_truncated or len(response.body) > self.policy.max_response_bytes:
                response_limit_failure = "RESPONSE_SIZE_CAP"
            elif response_content_encoding.strip().casefold() not in {"", "identity"}:
                response_limit_failure = "UNSUPPORTED_CONTENT_ENCODING"
            else:
                response_limit_failure = None
            if response_limit_failure is not None:
                self._record(
                    request_id=request_id,
                    attempt_no=attempt_no,
                    query_hash=query_hash,
                    query_bytes=len(encoded),
                    started=started,
                    outcome="failed",
                    dispatched=True,
                    cost_usd=self.policy.max_cost_per_attempt_usd,
                    status_code=response.status_code,
                    response=response,
                    failure_code=response_limit_failure,
                    capture_ref=capture_ref,
                )
                raise GatedTransportError(response_limit_failure)

            if response.status_code in self.RETRYABLE_STATUS_CODES:
                self._record(
                    request_id=request_id,
                    attempt_no=attempt_no,
                    query_hash=query_hash,
                    query_bytes=len(encoded),
                    started=started,
                    outcome="retryable_http_failure",
                    dispatched=True,
                    cost_usd=self.policy.max_cost_per_attempt_usd,
                    status_code=response.status_code,
                    response=response,
                    failure_code=f"HTTP_{response.status_code}",
                    capture_ref=capture_ref,
                )
                if attempt_no <= self.policy.max_retries_per_query:
                    continue
                raise GatedTransportError(f"HTTP_{response.status_code}")

            if not 200 <= response.status_code < 300:
                self._record(
                    request_id=request_id,
                    attempt_no=attempt_no,
                    query_hash=query_hash,
                    query_bytes=len(encoded),
                    started=started,
                    outcome="failed",
                    dispatched=True,
                    cost_usd=self.policy.max_cost_per_attempt_usd,
                    status_code=response.status_code,
                    response=response,
                    failure_code=f"HTTP_{response.status_code}",
                    capture_ref=capture_ref,
                )
                raise GatedTransportError(f"HTTP_{response.status_code}")

            content_type = self._header(response.headers, "content-type") or ""
            if content_type.split(";", 1)[0].strip().casefold() != "application/sparql-results+json":
                failure = "UNEXPECTED_CONTENT_TYPE"
                rows: list[dict[str, Any]] = []
            else:
                try:
                    rows = self._decode_result(response.body)
                    failure = None
                except GatedTransportError as exc:
                    failure = str(exc)
                    rows = []
            if failure is not None:
                self._record(
                    request_id=request_id,
                    attempt_no=attempt_no,
                    query_hash=query_hash,
                    query_bytes=len(encoded),
                    started=started,
                    outcome="failed",
                    dispatched=True,
                    cost_usd=self.policy.max_cost_per_attempt_usd,
                    status_code=response.status_code,
                    response=response,
                    failure_code=failure,
                    capture_ref=capture_ref,
                )
                raise GatedTransportError(failure)

            if len(rows) > self.policy.max_response_rows:
                self._record(
                    request_id=request_id,
                    attempt_no=attempt_no,
                    query_hash=query_hash,
                    query_bytes=len(encoded),
                    started=started,
                    outcome="failed",
                    dispatched=True,
                    cost_usd=self.policy.max_cost_per_attempt_usd,
                    status_code=response.status_code,
                    response=response,
                    failure_code="RESPONSE_ROW_CAP",
                    capture_ref=capture_ref,
                    response_rows=len(rows),
                )
                raise GatedTransportError("RESPONSE_ROW_CAP")

            self._record(
                request_id=request_id,
                attempt_no=attempt_no,
                query_hash=query_hash,
                query_bytes=len(encoded),
                started=started,
                outcome="completed",
                dispatched=True,
                cost_usd=self.policy.max_cost_per_attempt_usd,
                status_code=response.status_code,
                response=response,
                capture_ref=capture_ref,
                response_rows=len(rows),
            )
            return {"status": "ok", "rows": rows}

        raise AssertionError("bounded retry loop exited unexpectedly")


def transport_capture_manifest_verifier(
    manifest: Mapping[str, Any] | None,
    trusted_manifest_verifier: Callable[[Mapping[str, Any], str], bool] | None,
    *,
    require_selection: bool = True,
    verify_capture_files: bool = False,
) -> Callable[[Any], bool]:
    """Build the capture-verifier callback expected by relation grounding.

    Hashes and fields are checked locally, then the supplied trust-root callback
    must independently attest the complete manifest. Mock/self-declared
    manifests can never pass this verifier.
    """
    def verify(artifact: Any) -> bool:
        if not isinstance(manifest, Mapping) or not callable(trusted_manifest_verifier):
            return False
        try:
            from evaluation.relation_grounding import RelationDiscoveryArtifact

            parsed = artifact if isinstance(artifact, RelationDiscoveryArtifact) else RelationDiscoveryArtifact.from_dict(artifact)
            manifest_data = dict(manifest)
            digest = manifest_data.pop("manifest_sha256")
            calculated = hashlib.sha256(_canonical_json_line(manifest_data).rstrip(b"\n")).hexdigest()
            if digest != calculated:
                return False
            if (
                manifest_data.get("schema") != "cwq50.sparql-transport-capture.v1"
                or manifest_data.get("capture_origin") != "captured_runtime"
                or manifest_data.get("method") not in {"discovery", "relation_discovery"}
                or not re.fullmatch(r"[0-9a-f]{64}", str(manifest_data.get("attempt_ledger_sha256", "")))
                or not re.fullmatch(r"[0-9a-f]{64}", str(manifest_data.get("policy_sha256", "")))
                or not isinstance(manifest_data.get("attempt_ledger_ref"), str)
                or not isinstance(manifest_data.get("response_capture_directory"), str)
                or not isinstance(manifest_data.get("credential_source_ref"), str)
                or not isinstance(manifest_data.get("quota_evidence_ref"), str)
                or not isinstance(manifest_data.get("endpoint_completeness_evidence_ref"), str)
                or not isinstance(manifest_data.get("approval_reference"), str)
                or parsed.origin != "captured_runtime"
                or parsed.question_id != manifest_data.get("question_id")
                or parsed.question_input_sha256 != manifest_data.get("question_input_sha256")
                or parsed.capture_run_id != manifest_data.get("run_id")
                or parsed.endpoint_url != manifest_data.get("endpoint_url")
                or parsed.transport_security_mode not in {None, manifest_data.get("transport_security_mode")}
                or parsed.tunnel_binding_sha256 != manifest_data.get("ssh_tunnel_binding_sha256")
                or parsed.source_provenance_ref != manifest_data.get("source_provenance_ref")
                or parsed.kg_snapshot_id != manifest_data.get("kg_snapshot_id")
                or parsed.kg_snapshot_sha256 != manifest_data.get("kg_snapshot_sha256")
                or (manifest_data.get("transport_security_mode") == "ssh_local_tunnel" and manifest_data.get("named_graph_iri") != "http://freebase.com")
                or not isinstance(manifest_data.get("scheduler_job_id"), str)
                or not isinstance(manifest_data.get("scheduler_compute_host"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", str(manifest_data.get("dataset_manifest_sha256", "")))
                or not re.fullmatch(r"[0-9a-f]{64}", str(manifest_data.get("runtime_binding_sha256", "")))
                or not parsed.complete
                or (require_selection and not parsed.selected_relations_are_verified())
            ):
                return False
            endpoint = manifest_data.get("endpoint_url")
            host = manifest_data.get("allowed_hostname")
            parts = urlsplit(endpoint) if isinstance(endpoint, str) else None
            security_mode = manifest_data.get("transport_security_mode")
            if (
                parts is None or parts.hostname is None
                or parts.hostname.casefold() != str(host).casefold()
            ):
                return False
            tunnel_binding_data = manifest_data.get("ssh_tunnel_binding")
            if security_mode == "https_tls":
                if parts.scheme != "https" or tunnel_binding_data is not None:
                    return False
                tunnel_binding_hash = None
                local_endpoint = None
            elif security_mode == "ssh_local_tunnel":
                if parts.scheme != "http" or not isinstance(tunnel_binding_data, Mapping):
                    return False
                try:
                    binding = SshTunnelBinding(**dict(tunnel_binding_data))
                except (TypeError, ValueError):
                    return False
                tunnel_binding_hash = binding.binding_sha256
                local_endpoint = binding.local_endpoint
                if (
                    endpoint != binding.logical_endpoint
                    or host != binding.remote_host
                    or manifest_data.get("ssh_tunnel_binding_sha256") != tunnel_binding_hash
                    or manifest_data.get("local_connection_endpoint") != local_endpoint
                    or binding.pbs_job_id != manifest_data.get("scheduler_job_id")
                ):
                    return False
            else:
                return False
            from evaluation.nscc_pbs import PbsJobEvidence, runtime_binding_sha256

            expected_runtime_binding = runtime_binding_sha256(
                job_id=manifest_data["scheduler_job_id"],
                compute_host=manifest_data["scheduler_compute_host"],
                endpoint=endpoint,
                graph_iri=manifest_data["named_graph_iri"],
                dataset_manifest_sha256=manifest_data["dataset_manifest_sha256"],
                tunnel_binding_sha256=tunnel_binding_hash,
            )
            if (
                manifest_data["scheduler_compute_host"].casefold() != str(host).casefold()
                or expected_runtime_binding != manifest_data["runtime_binding_sha256"]
                or (
                    security_mode == "ssh_local_tunnel"
                    and any(f"GRAPH <{manifest_data['named_graph_iri']}>" not in query.query_text for query in parsed.queries)
                )
            ):
                return False
            attempts = manifest_data.get("attempts")
            if not isinstance(attempts, list):
                return False
            dispatched = [item for item in attempts if isinstance(item, Mapping) and item.get("dispatched") is True]
            if len(dispatched) != len(attempts):
                return False
            if len(dispatched) != len(parsed.queries):
                return False
            observed_pairs: list[tuple[str, str]] = []
            for attempt in dispatched:
                if (
                    attempt.get("endpoint_url") != endpoint
                    or attempt.get("policy_sha256") != manifest_data.get("policy_sha256")
                    or not isinstance(attempt.get("allowed_hostname"), str)
                    or attempt["allowed_hostname"].casefold() != host.casefold()
                    or attempt.get("redirect_count") != 0
                    or attempt.get("transport_security_mode") != security_mode
                    or attempt.get("tunnel_binding_sha256") != tunnel_binding_hash
                    or attempt.get("local_connection_endpoint") != local_endpoint
                ):
                    return False
                if security_mode == "ssh_local_tunnel":
                    pbs_evidence = attempt.get("pbs_job_evidence")
                    try:
                        parsed_pbs_evidence = PbsJobEvidence.from_dict(pbs_evidence)
                        parsed_pbs_evidence.require_active_route(
                            job_id=manifest_data["scheduler_job_id"],
                            compute_host=manifest_data["scheduler_compute_host"],
                        )
                    except (TypeError, ValueError):
                        return False
                if attempt.get("http_status") is None:
                    if attempt.get("outcome") not in {"timeout", "failed"} or attempt.get("response_sha256") is not None:
                        return False
                else:
                    common_response_valid = (
                        attempt.get("final_url") == endpoint
                        and attempt.get("final_url_matches_allowlist") is True
                        and isinstance(attempt.get("response_capture_ref"), str)
                    )
                    if security_mode == "https_tls":
                        secure_transport_valid = (
                            attempt.get("tls_verified") is True
                            and attempt.get("secure_channel_verified") is True
                            and attempt.get("transport_security_mode") == "https_tls"
                            and attempt.get("transport_name") == "python_https_verified_tls"
                            and isinstance(attempt.get("tls_peer_certificate_sha256"), str)
                            and re.fullmatch(r"[0-9a-f]{64}", attempt.get("tls_peer_certificate_sha256", "")) is not None
                        )
                    else:
                        secure_transport_valid = (
                            attempt.get("tls_verified") is False
                            and attempt.get("secure_channel_verified") is True
                            and attempt.get("transport_security_mode") == "ssh_local_tunnel"
                            and attempt.get("transport_name") == "python_http_over_managed_openssh_tunnel"
                            and attempt.get("tunnel_binding_sha256") == tunnel_binding_hash
                            and attempt.get("local_connection_endpoint") == local_endpoint
                            and attempt.get("tls_peer_certificate_sha256") is None
                        )
                    if not common_response_valid or not secure_transport_valid:
                        return False
                    if verify_capture_files:
                        capture_ref = attempt.get("response_capture_ref")
                        try:
                            capture_path = Path(capture_ref)
                            capture_root = Path(manifest_data["response_capture_directory"]).resolve(strict=True)
                            capture_info = capture_path.lstat()
                            if (
                                stat.S_ISLNK(capture_info.st_mode)
                                or not stat.S_ISREG(capture_info.st_mode)
                                or capture_info.st_size > int(manifest_data["max_response_bytes"])
                                or capture_path.resolve(strict=True).parent != capture_root
                            ):
                                return False
                            captured_body = capture_path.read_bytes()
                        except (OSError, TypeError, ValueError):
                            return False
                        if hashlib.sha256(captured_body).hexdigest() != attempt.get("response_sha256"):
                            return False
                    request_hash = attempt.get("request_sha256")
                    response_hash = attempt.get("response_sha256")
                    if not isinstance(request_hash, str) or not isinstance(response_hash, str):
                        return False
                    observed_pairs.append((request_hash, response_hash))
            expected_pairs = sorted((query.query_sha256, query.response_sha256) for query in parsed.queries)
            if sorted(observed_pairs) != expected_pairs:
                return False
            if verify_capture_files:
                ledger_path = Path(manifest_data["attempt_ledger_ref"])
                try:
                    ledger_info = ledger_path.lstat()
                    ledger_bytes = ledger_path.read_bytes()
                except OSError:
                    return False
                if (
                    stat.S_ISLNK(ledger_info.st_mode)
                    or not stat.S_ISREG(ledger_info.st_mode)
                    or hashlib.sha256(ledger_bytes).hexdigest() != manifest_data["attempt_ledger_sha256"]
                ):
                    return False
            actual_by_query: dict[str, list[Mapping[str, Any]]] = {}
            for attempt in dispatched:
                query_hash = attempt.get("request_sha256")
                if not isinstance(query_hash, str):
                    return False
                actual_by_query.setdefault(query_hash, []).append(attempt)
            expected_by_query: dict[str, list[Any]] = {}
            for query in parsed.queries:
                expected_by_query.setdefault(query.query_sha256, []).append(query)
            if set(actual_by_query) != set(expected_by_query):
                return False
            for query_hash, queries in expected_by_query.items():
                actual = actual_by_query[query_hash]
                if len(actual) != sum(query.physical_attempts for query in queries):
                    return False
                successful_hashes = {
                    attempt.get("response_sha256")
                    for attempt in actual
                    if attempt.get("outcome") == "completed"
                }
                for query in queries:
                    if query.response_sha256 not in successful_hashes:
                        return False
            return trusted_manifest_verifier(manifest, digest) is True
        except Exception:
            return False

    return verify
