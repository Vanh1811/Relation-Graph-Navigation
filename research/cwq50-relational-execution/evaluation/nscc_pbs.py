"""Parse authenticated PBS evidence and bind Q03 runs to a self-hosted KG job.

This module does not contact NSCC. The live SSH tunnel asks the authenticated
login host for ``qstat -f <job-id>`` and passes the captured output here. Dataset
manifest validation is deliberately strict; file hashes identify the observed
files but do not turn a mutable running Virtuoso database into an atomic snapshot.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any, Mapping


PBS_JOB_ID_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")
HOST_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?\Z")
SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
FREEBASE_GRAPH_IRI = "http://freebase.com"


class NsccPbsEvidenceError(ValueError):
    """PBS or dataset evidence is absent, malformed, or inconsistent."""


@dataclass(frozen=True, slots=True)
class PbsAllocationBudget:
    """Job-level SU reservation evidence; it assigns no price to SPARQL calls."""

    project: str
    job_id: str
    allocated_cpus: int
    allocated_memory_bytes: int
    requested_walltime_seconds: int
    su_rate_per_cpu_hour: float
    grant_su: float
    used_su: float
    balance_su: float
    in_doubt_su: float
    observed_at: str
    evidence_ref: str
    evidence_sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.project, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", self.project):
            raise NsccPbsEvidenceError("PBS_BUDGET_PROJECT_INVALID")
        if not isinstance(self.job_id, str) or not PBS_JOB_ID_RE.fullmatch(self.job_id):
            raise NsccPbsEvidenceError("PBS_BUDGET_JOB_ID_INVALID")
        for name in ("allocated_cpus", "allocated_memory_bytes", "requested_walltime_seconds"):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise NsccPbsEvidenceError("PBS_BUDGET_ALLOCATION_RESOURCE_INVALID")
        for name in ("su_rate_per_cpu_hour", "grant_su", "used_su", "balance_su", "in_doubt_su"):
            value = getattr(self, name)
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) or value < 0:
                raise NsccPbsEvidenceError("PBS_BUDGET_AMOUNT_INVALID")
        if self.su_rate_per_cpu_hour <= 0 or self.grant_su <= 0:
            raise NsccPbsEvidenceError("PBS_BUDGET_RATE_OR_GRANT_INVALID")
        if self.in_doubt_su > self.grant_su or self.used_su > self.grant_su:
            raise NsccPbsEvidenceError("PBS_BUDGET_EXCEEDS_GRANT")
        if not math.isclose(self.grant_su - self.used_su - self.in_doubt_su, self.balance_su, abs_tol=0.01):
            raise NsccPbsEvidenceError("PBS_BUDGET_BALANCE_ARITHMETIC_MISMATCH")
        if self.in_doubt_su + 0.001 < self.allocation_cap_su:
            raise NsccPbsEvidenceError("PBS_BUDGET_IN_DOUBT_BELOW_JOB_RESERVATION")
        if not isinstance(self.observed_at, str):
            raise NsccPbsEvidenceError("PBS_BUDGET_OBSERVATION_TIME_INVALID")
        try:
            observed = datetime.fromisoformat(self.observed_at.replace("Z", "+00:00"))
        except (TypeError, ValueError) as exc:
            raise NsccPbsEvidenceError("PBS_BUDGET_OBSERVATION_TIME_INVALID") from exc
        if observed.tzinfo is None:
            raise NsccPbsEvidenceError("PBS_BUDGET_OBSERVATION_TIME_INVALID")
        if not isinstance(self.evidence_ref, str) or not self.evidence_ref.strip():
            raise NsccPbsEvidenceError("PBS_BUDGET_EVIDENCE_REFERENCE_MISSING")
        if not isinstance(self.evidence_sha256, str) or not SHA256_RE.fullmatch(self.evidence_sha256):
            raise NsccPbsEvidenceError("PBS_BUDGET_EVIDENCE_SHA256_INVALID")

    @property
    def allocation_cap_su(self) -> float:
        return self.allocated_cpus * self.requested_walltime_seconds / 3600 * self.su_rate_per_cpu_hour

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def verify_evidence_file(self) -> None:
        """Verify the saved owner allocation evidence before preflight or live use."""
        path = Path(self.evidence_ref)
        if not path.is_absolute() or not path.is_file():
            raise NsccPbsEvidenceError("PBS_BUDGET_EVIDENCE_FILE_MISSING")
        try:
            actual_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError as exc:
            raise NsccPbsEvidenceError("PBS_BUDGET_EVIDENCE_FILE_UNREADABLE") from exc
        if actual_sha256 != self.evidence_sha256:
            raise NsccPbsEvidenceError("PBS_BUDGET_EVIDENCE_FILE_HASH_MISMATCH")

    @classmethod
    def from_dict(cls, raw: object) -> "PbsAllocationBudget":
        fields = {
            "project", "job_id", "allocated_cpus", "allocated_memory_bytes", "requested_walltime_seconds",
            "su_rate_per_cpu_hour", "grant_su", "used_su", "balance_su", "in_doubt_su", "observed_at",
            "evidence_ref", "evidence_sha256",
        }
        if not isinstance(raw, Mapping) or set(raw) != fields:
            raise NsccPbsEvidenceError("PBS_BUDGET_SCHEMA_MISMATCH")
        try:
            budget = cls(**dict(raw))
        except TypeError as exc:
            raise NsccPbsEvidenceError("PBS_BUDGET_SCHEMA_MISMATCH") from exc
        return budget


def _canonical_sha256(value: object) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _memory_bytes(value: str) -> int:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(b|kb|kib|mb|mib|gb|gib|tb|tib)\s*", value, re.I)
    if not match:
        raise NsccPbsEvidenceError("PBS_MEMORY_RESOURCE_UNPARSEABLE")
    number = float(match.group(1))
    unit = match.group(2).casefold()
    powers = {"b": 0, "kb": 1, "kib": 1, "mb": 2, "mib": 2, "gb": 3, "gib": 3, "tb": 4, "tib": 4}
    return int(number * (1024 ** powers[unit]))


def _walltime_seconds(value: str | None) -> int | None:
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"(?:(\d+)-)?(\d+):(\d{2}):(\d{2})", value.strip())
    if match is None:
        return None
    days, hours, minutes, seconds = (int(part or 0) for part in match.groups())
    if minutes > 59 or seconds > 59:
        return None
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def _parse_qstat_attributes(output: str) -> tuple[str | None, dict[str, str]]:
    job_id: str | None = None
    attributes: dict[str, str] = {}
    current: str | None = None
    for raw_line in output.splitlines():
        line = raw_line.rstrip()
        job_match = re.fullmatch(r"\s*Job Id:\s*(\S+)\s*", line)
        if job_match:
            job_id = job_match.group(1)
            current = None
            continue
        attribute_match = re.match(r"^\s*([A-Za-z][A-Za-z0-9_.\[\]-]*)\s*=\s*(.*)$", line)
        if attribute_match:
            current = attribute_match.group(1)
            attributes[current] = attribute_match.group(2).strip()
            continue
        if current is not None and line.strip():
            attributes[current] += " " + line.strip()
    return job_id, attributes


@dataclass(frozen=True, slots=True)
class PbsJobEvidence:
    job_id: str
    state: str
    compute_host: str
    allocated_cpus: int
    allocated_memory_bytes: int
    requested_walltime: str | None
    used_walltime: str | None
    raw_qstat_sha256: str
    observed_at_utc: str
    source: str = "authenticated_ssh_qstat"

    def __post_init__(self) -> None:
        if not PBS_JOB_ID_RE.fullmatch(self.job_id):
            raise NsccPbsEvidenceError("PBS_JOB_ID_INVALID")
        if self.state not in {"R", "Q", "H", "E", "F", "S", "T", "U", "W", "M"}:
            raise NsccPbsEvidenceError("PBS_JOB_STATE_INVALID")
        if not HOST_RE.fullmatch(self.compute_host):
            raise NsccPbsEvidenceError("PBS_COMPUTE_HOST_INVALID")
        if type(self.allocated_cpus) is not int or self.allocated_cpus < 1:
            raise NsccPbsEvidenceError("PBS_CPU_ALLOCATION_INVALID")
        if type(self.allocated_memory_bytes) is not int or self.allocated_memory_bytes < 1:
            raise NsccPbsEvidenceError("PBS_MEMORY_ALLOCATION_INVALID")
        if not SHA256_RE.fullmatch(self.raw_qstat_sha256):
            raise NsccPbsEvidenceError("PBS_QSTAT_HASH_INVALID")
        try:
            observed = datetime.fromisoformat(self.observed_at_utc.replace("Z", "+00:00"))
        except ValueError as exc:
            raise NsccPbsEvidenceError("PBS_OBSERVATION_TIME_INVALID") from exc
        if observed.tzinfo is None:
            raise NsccPbsEvidenceError("PBS_OBSERVATION_TIME_INVALID")

    @property
    def evidence_sha256(self) -> str:
        return _canonical_sha256(asdict(self))

    @property
    def remaining_walltime_seconds(self) -> int | None:
        requested = _walltime_seconds(self.requested_walltime)
        used = _walltime_seconds(self.used_walltime)
        if requested is None or used is None or used > requested:
            return None
        return requested - used

    def require_active_route(
        self,
        *,
        job_id: str,
        compute_host: str,
        minimum_cpus: int = 1,
        minimum_memory_bytes: int = 1,
        expected_cpus: int | None = None,
        expected_memory_bytes: int | None = None,
        expected_walltime_seconds: int | None = None,
        minimum_remaining_seconds: int = 0,
    ) -> None:
        if (
            self.job_id != job_id
            or self.state != "R"
            or self.compute_host != compute_host
            or self.allocated_cpus < minimum_cpus
            or self.allocated_memory_bytes < minimum_memory_bytes
            or (expected_cpus is not None and self.allocated_cpus != expected_cpus)
            or (expected_memory_bytes is not None and self.allocated_memory_bytes != expected_memory_bytes)
            or (
                expected_walltime_seconds is not None
                and _walltime_seconds(self.requested_walltime) != expected_walltime_seconds
            )
            or (minimum_remaining_seconds > 0 and (
                self.remaining_walltime_seconds is None
                or self.remaining_walltime_seconds < minimum_remaining_seconds
            ))
        ):
            raise NsccPbsEvidenceError("PBS_JOB_NOT_RUNNING_ON_PINNED_ROUTE")

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "evidence_sha256": self.evidence_sha256}

    @classmethod
    def from_dict(cls, raw: object) -> "PbsJobEvidence":
        fields = {
            "job_id", "state", "compute_host", "allocated_cpus", "allocated_memory_bytes",
            "requested_walltime", "used_walltime", "raw_qstat_sha256", "observed_at_utc", "source",
            "evidence_sha256",
        }
        if not isinstance(raw, Mapping) or set(raw) != fields:
            raise NsccPbsEvidenceError("PBS_EVIDENCE_SCHEMA_MISMATCH")
        document = {key: raw[key] for key in fields if key != "evidence_sha256"}
        evidence = cls(**document)
        if raw.get("evidence_sha256") != evidence.evidence_sha256:
            raise NsccPbsEvidenceError("PBS_EVIDENCE_HASH_MISMATCH")
        return evidence


def parse_qstat_f(
    output: str,
    *,
    expected_job_id: str,
    observed_at_utc: str | None = None,
) -> PbsJobEvidence:
    """Parse the allowlisted fields from one ``qstat -f`` response.

    ``output`` must be obtained over the host-key-verified SSH login route. No
    command output, arbitrary PBS attribute, or environment variable is copied
    into the evidence record.
    """
    if not isinstance(output, str) or not output.strip():
        raise NsccPbsEvidenceError("PBS_QSTAT_OUTPUT_EMPTY")
    if not PBS_JOB_ID_RE.fullmatch(expected_job_id):
        raise NsccPbsEvidenceError("PBS_JOB_ID_INVALID")
    actual_job_id, attributes = _parse_qstat_attributes(output)
    if actual_job_id != expected_job_id:
        raise NsccPbsEvidenceError("PBS_JOB_ID_MISMATCH")
    state = attributes.get("job_state")
    exec_host = attributes.get("exec_host")
    select = attributes.get("Resource_List.select", "")
    host_matches = re.findall(r"(?:^|[+,])([A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?)/\d+(?:\*\d+)?(?=$|[+,])", exec_host or "")
    hosts = set(host_matches)
    if len(hosts) != 1:
        raise NsccPbsEvidenceError("PBS_COMPUTE_HOST_MISSING_OR_MULTINODE")
    cpu_match = re.search(r"(?:^|:)ncpus=(\d+)(?=:|$)", select)
    mem_match = re.search(r"(?:^|:)mem=([^:]+)(?=:|$)", select, re.I)
    if cpu_match is None:
        cpu_value = attributes.get("Resource_List.ncpus") or attributes.get("resources_used.ncpus")
        if not cpu_value or not cpu_value.isdecimal():
            raise NsccPbsEvidenceError("PBS_CPU_ALLOCATION_MISSING")
        cpus = int(cpu_value)
    else:
        cpus = int(cpu_match.group(1))
    memory_value = mem_match.group(1) if mem_match else attributes.get("Resource_List.mem")
    if not memory_value:
        raise NsccPbsEvidenceError("PBS_MEMORY_ALLOCATION_MISSING")
    memory_bytes = _memory_bytes(memory_value)
    observed = observed_at_utc or datetime.now(timezone.utc).isoformat()
    return PbsJobEvidence(
        job_id=expected_job_id,
        state=state or "",
        compute_host=next(iter(hosts)),
        allocated_cpus=cpus,
        allocated_memory_bytes=memory_bytes,
        requested_walltime=attributes.get("Resource_List.walltime"),
        used_walltime=attributes.get("resources_used.walltime"),
        raw_qstat_sha256=hashlib.sha256(output.encode("utf-8")).hexdigest(),
        observed_at_utc=observed,
    )


def validate_dataset_manifest(
    raw: object,
    *,
    expected_job_id: str,
    expected_compute_host: str,
    expected_graph_iri: str = FREEBASE_GRAPH_IRI,
) -> tuple[dict[str, Any], str]:
    """Validate a self-hosted Virtuoso file manifest and return its canonical hash.

    A manifest fingerprint identifies the inspected files; it is not an upstream
    Freebase release hash and cannot prove a consistent snapshot if the database
    files were hashed while Virtuoso was mutating them.
    """
    if not isinstance(raw, Mapping):
        raise NsccPbsEvidenceError("DATASET_MANIFEST_INVALID")
    required = {
        "schema", "job_id", "compute_host", "graph_iri", "db_root",
        "source_archive", "launcher_path", "launcher_sha256",
        "virtuoso_script_path", "virtuoso_script_sha256",
        "virtuoso_config_path", "virtuoso_config_sha256",
        "extraction_log_path", "extraction_log_sha256", "virtuoso_version",
        "database_files", "database_consistency", "captured_at_utc",
    }
    if set(raw) != required or raw.get("schema") != "nscc.virtuoso-dataset-manifest.v1":
        raise NsccPbsEvidenceError("DATASET_MANIFEST_SCHEMA_MISMATCH")
    if (
        raw.get("job_id") != expected_job_id
        or raw.get("compute_host") != expected_compute_host
        or raw.get("graph_iri") != expected_graph_iri
    ):
        raise NsccPbsEvidenceError("DATASET_MANIFEST_RUNTIME_BINDING_MISMATCH")
    for name in ("launcher_sha256", "virtuoso_script_sha256", "virtuoso_config_sha256", "extraction_log_sha256"):
        if not isinstance(raw.get(name), str) or not SHA256_RE.fullmatch(raw[name]):
            raise NsccPbsEvidenceError("DATASET_MANIFEST_FILE_HASH_MISSING")
    for name in ("launcher_path", "virtuoso_script_path", "virtuoso_config_path", "extraction_log_path"):
        if not isinstance(raw.get(name), str) or not raw[name].startswith("/"):
            raise NsccPbsEvidenceError("DATASET_MANIFEST_FILE_PATH_MISSING")
    archive = raw.get("source_archive")
    if not isinstance(archive, Mapping) or set(archive) != {"path", "size_bytes", "sha256"}:
        raise NsccPbsEvidenceError("DATASET_SOURCE_ARCHIVE_EVIDENCE_MISSING")
    if (
        not isinstance(archive.get("path"), str)
        or not archive["path"].startswith("/")
        or type(archive.get("size_bytes")) is not int
        or archive["size_bytes"] < 1
        or not isinstance(archive.get("sha256"), str)
        or not SHA256_RE.fullmatch(archive["sha256"])
    ):
        raise NsccPbsEvidenceError("DATASET_SOURCE_ARCHIVE_EVIDENCE_INVALID")
    files = raw.get("database_files")
    if not isinstance(files, list) or not files:
        raise NsccPbsEvidenceError("DATASET_DATABASE_FILE_MANIFEST_MISSING")
    for item in files:
        if (
            not isinstance(item, Mapping)
            or set(item) != {"path", "size_bytes", "sha256"}
            or not isinstance(item.get("path"), str)
            or not item["path"].startswith(str(raw.get("db_root", "")) + "/")
            or type(item.get("size_bytes")) is not int
            or item["size_bytes"] < 0
            or not isinstance(item.get("sha256"), str)
            or not SHA256_RE.fullmatch(item["sha256"])
        ):
            raise NsccPbsEvidenceError("DATASET_DATABASE_FILE_MANIFEST_INVALID")
    if raw.get("database_consistency") not in {"quiescent_hash", "live_non_atomic_hash", "metadata_only"}:
        raise NsccPbsEvidenceError("DATASET_CONSISTENCY_MODE_INVALID")
    if not isinstance(raw.get("db_root"), str) or not raw["db_root"].startswith("/"):
        raise NsccPbsEvidenceError("DATASET_DB_ROOT_INVALID")
    if not isinstance(raw.get("virtuoso_version"), str) or not raw["virtuoso_version"].strip():
        raise NsccPbsEvidenceError("VIRTUOSO_VERSION_MISSING")
    try:
        captured = datetime.fromisoformat(str(raw.get("captured_at_utc")).replace("Z", "+00:00"))
    except ValueError as exc:
        raise NsccPbsEvidenceError("DATASET_MANIFEST_TIME_INVALID") from exc
    if captured.tzinfo is None:
        raise NsccPbsEvidenceError("DATASET_MANIFEST_TIME_INVALID")
    document = dict(raw)
    return document, _canonical_sha256(document)


def runtime_binding_sha256(
    *,
    job_id: str,
    compute_host: str,
    endpoint: str,
    graph_iri: str,
    dataset_manifest_sha256: str,
    tunnel_binding_sha256: str | None,
) -> str:
    """Stable Q03 binding over the job-hosted endpoint and inspected dataset."""
    if not PBS_JOB_ID_RE.fullmatch(job_id) or not HOST_RE.fullmatch(compute_host):
        raise NsccPbsEvidenceError("RUNTIME_BINDING_SCHEDULER_ID_INVALID")
    if not SHA256_RE.fullmatch(dataset_manifest_sha256) or (
        tunnel_binding_sha256 is not None and not SHA256_RE.fullmatch(tunnel_binding_sha256)
    ):
        raise NsccPbsEvidenceError("RUNTIME_BINDING_PROVENANCE_HASH_INVALID")
    return _canonical_sha256({
        "schema": "cwq50.q03.pbs-runtime-binding.v1",
        "job_id": job_id,
        "compute_host": compute_host,
        "endpoint": endpoint,
        "graph_iri": graph_iri,
        "dataset_manifest_sha256": dataset_manifest_sha256,
        "tunnel_binding_sha256": tunnel_binding_sha256,
    })
