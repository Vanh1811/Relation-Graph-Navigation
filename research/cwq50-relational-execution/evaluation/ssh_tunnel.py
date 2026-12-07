"""Pinned OpenSSH local forwarding for the NSCC-internal HTTP endpoint.

The SPARQL client may use HTTP only through a tunnel session created by this
module. The tunnel is loopback-bound, has one fixed remote destination, uses
strict known-host checking, and never invokes a shell or stores credentials.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from typing import Any, Callable

from evaluation.nscc_pbs import PbsJobEvidence, parse_qstat_f


class SshTunnelError(RuntimeError):
    """An SSH tunnel cannot be proven active or does not match its pin."""


def _canonical_hash(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()


@dataclass(frozen=True, slots=True)
class SshTunnelBinding:
    """Exact logical endpoint and authenticated SSH route for one pilot run."""

    login_host: str
    login_user: str
    remote_host: str
    remote_port: int
    local_port: int
    known_hosts_path: str
    known_hosts_sha256: str
    authentication_source_ref: str
    local_host: str = "127.0.0.1"
    pbs_job_id: str | None = None

    def __post_init__(self) -> None:
        host_pattern = r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?"
        for name in ("login_host", "remote_host"):
            value = getattr(self, name)
            if not isinstance(value, str) or not re.fullmatch(host_pattern, value):
                raise ValueError(f"{name} must be a plain allowlisted hostname")
        if not isinstance(self.login_user, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", self.login_user):
            raise ValueError("login_user must be a simple SSH account name")
        if self.local_host != "127.0.0.1":
            raise ValueError("SSH local forwarding must bind only to 127.0.0.1")
        for name in ("remote_port", "local_port"):
            port = getattr(self, name)
            minimum = 1 if name == "remote_port" else 1024
            if type(port) is not int or not minimum <= port <= 65535:
                raise ValueError(f"{name} is outside the permitted TCP port range")
        path = Path(self.known_hosts_path)
        if not path.is_absolute():
            raise ValueError("known_hosts_path must be absolute")
        if not re.fullmatch(r"[0-9a-f]{64}", self.known_hosts_sha256):
            raise ValueError("known_hosts_sha256 must be a lowercase SHA-256")
        if not isinstance(self.authentication_source_ref, str) or not self.authentication_source_ref.strip() or self.authentication_source_ref.casefold() == "unknown":
            raise ValueError("authentication_source_ref must identify the SSH credential source")
        if self.pbs_job_id is not None and not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", self.pbs_job_id):
            raise ValueError("pbs_job_id must be a safe PBS job identifier")

    @property
    def logical_endpoint(self) -> str:
        return f"http://{self.remote_host}:{self.remote_port}/sparql"

    @property
    def local_endpoint(self) -> str:
        return f"http://{self.local_host}:{self.local_port}/sparql"

    @property
    def binding_sha256(self) -> str:
        return _canonical_hash(asdict(self))

    def verify_known_hosts_store(self) -> None:
        path = Path(self.known_hosts_path)
        try:
            info = path.lstat()
        except OSError as exc:
            raise SshTunnelError("SSH_KNOWN_HOSTS_STORE_UNAVAILABLE") from exc
        if path.is_symlink() or not path.is_file() or info.st_mode & 0o022:
            raise SshTunnelError("SSH_KNOWN_HOSTS_STORE_UNSAFE")
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError as exc:
            raise SshTunnelError("SSH_KNOWN_HOSTS_STORE_UNAVAILABLE") from exc
        if digest != self.known_hosts_sha256:
            raise SshTunnelError("SSH_KNOWN_HOSTS_STORE_HASH_MISMATCH")

    def ssh_command(
        self,
        control_path: str,
        *,
        executable: str = "ssh",
        known_hosts_path: str | None = None,
    ) -> list[str]:
        """Build argv only; the caller must launch it with shell=False."""
        if not Path(control_path).is_absolute():
            raise ValueError("control_path must be absolute")
        pinned_known_hosts = known_hosts_path or self.known_hosts_path
        if not Path(pinned_known_hosts).is_absolute():
            raise ValueError("known_hosts_path override must be absolute")
        destination = f"{self.login_user}@{self.login_host}"
        return [
            executable,
            "-F", "/dev/null",
            "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={pinned_known_hosts}",
            "-o", "GlobalKnownHostsFile=/dev/null",
            "-o", "UpdateHostKeys=no",
            "-o", "PubkeyAuthentication=no",
            "-o", "PreferredAuthentications=keyboard-interactive,password",
            "-o", "ConnectTimeout=10",
            "-o", "ConnectionAttempts=1",
            "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=2",
            "-o", "ControlMaster=yes",
            "-o", "ControlPersist=no",
            "-o", f"ControlPath={control_path}",
            "-N", "-T",
            "-L", f"{self.local_host}:{self.local_port}:{self.remote_host}:{self.remote_port}",
            destination,
        ]


class OpenSshTunnelSession:
    """A managed OpenSSH master; no socket is accepted as tunnel evidence alone."""

    offline_test_only = False

    def __init__(
        self,
        binding: SshTunnelBinding,
        *,
        startup_timeout_seconds: float = 30.0,
        ssh_executable: str = "ssh",
        popen_factory: Callable[..., Any] = subprocess.Popen,
        run_factory: Callable[..., Any] = subprocess.run,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        temp_root: str = "/tmp",
    ) -> None:
        if not isinstance(binding, SshTunnelBinding):
            raise TypeError("binding must be SshTunnelBinding")
        if not isinstance(startup_timeout_seconds, (int, float)) or startup_timeout_seconds <= 0 or startup_timeout_seconds > 60:
            raise ValueError("startup timeout must be in (0, 60] seconds")
        if not isinstance(ssh_executable, str) or not ssh_executable.strip():
            raise ValueError("ssh_executable must be non-empty")
        self.binding = binding
        self.startup_timeout_seconds = float(startup_timeout_seconds)
        self.ssh_executable = ssh_executable
        self._popen_factory = popen_factory
        self._run_factory = run_factory
        self._clock = clock
        self._sleep = sleep
        self._temp_root = temp_root
        self._proc: Any | None = None
        self._control_directory: str | None = None
        self._control_path: str | None = None
        self._known_hosts_copy: str | None = None
        self._started = False

    @property
    def active(self) -> bool:
        return self._started and self._proc is not None and self._proc.poll() is None

    def _control(self, operation: str, *, timeout: float = 2.0) -> bool:
        if self._control_path is None:
            return False
        command = [
            self.ssh_executable, "-F", "/dev/null", "-S", self._control_path,
            "-O", operation, f"{self.binding.login_user}@{self.binding.login_host}",
        ]
        try:
            result = self._run_factory(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return getattr(result, "returncode", 1) == 0

    def start(self, *, timeout_seconds: float | None = None) -> None:
        if self.active:
            self.ensure_active()
            return
        if self._proc is not None:
            raise SshTunnelError("SSH_TUNNEL_PROCESS_NOT_ACTIVE")
        self.binding.verify_known_hosts_store()
        ssh_path = shutil.which(self.ssh_executable)
        if ssh_path is None:
            raise SshTunnelError("OPENSSH_EXECUTABLE_UNAVAILABLE")
        self.ssh_executable = ssh_path
        directory = tempfile.mkdtemp(prefix="q03-", dir=self._temp_root)
        os.chmod(directory, 0o700)
        self._control_directory = directory
        self._control_path = str(Path(directory) / "c")
        copied_known_hosts = Path(directory) / "known_hosts"
        self._known_hosts_copy = str(copied_known_hosts)
        try:
            known_hosts_bytes = Path(self.binding.known_hosts_path).read_bytes()
            if hashlib.sha256(known_hosts_bytes).hexdigest() != self.binding.known_hosts_sha256:
                raise SshTunnelError("SSH_KNOWN_HOSTS_STORE_HASH_MISMATCH")
            fd = os.open(copied_known_hosts, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "wb", closefd=True) as pinned_file:
                    pinned_file.write(known_hosts_bytes)
                    pinned_file.flush()
                    os.fsync(pinned_file.fileno())
            except Exception:
                copied_known_hosts.unlink(missing_ok=True)
                raise
        except SshTunnelError:
            self.close()
            raise
        except OSError as exc:
            self.close()
            raise SshTunnelError("SSH_KNOWN_HOSTS_STORE_UNAVAILABLE") from exc
        args = self.binding.ssh_command(
            self._control_path,
            executable=self.ssh_executable,
            known_hosts_path=str(copied_known_hosts),
        )
        try:
            self._proc = self._popen_factory(args, stdin=None, stdout=None, stderr=None, close_fds=True)
        except OSError as exc:
            self.close()
            raise SshTunnelError("SSH_TUNNEL_START_FAILED") from exc
        effective_timeout = self.startup_timeout_seconds if timeout_seconds is None else min(
            self.startup_timeout_seconds, max(0.0, float(timeout_seconds))
        )
        if effective_timeout <= 0:
            self.close()
            raise SshTunnelError("SSH_TUNNEL_START_TIMEOUT")
        deadline = self._clock() + effective_timeout
        while self._clock() < deadline:
            if self._proc.poll() is not None:
                self.close()
                raise SshTunnelError("SSH_TUNNEL_EXITED_BEFORE_AUTHENTICATED_READY")
            remaining = max(0.1, min(2.0, deadline - self._clock()))
            if self._control("check", timeout=remaining):
                self._started = True
                return
            self._sleep(min(0.1, max(0.0, deadline - self._clock())))
        self.close()
        raise SshTunnelError("SSH_TUNNEL_START_TIMEOUT")

    def ensure_active(self, *, timeout_seconds: float = 2.0) -> None:
        if self._proc is None or self._proc.poll() is not None or not self._control("check", timeout=timeout_seconds):
            self._started = False
            raise SshTunnelError("SSH_TUNNEL_NOT_AUTHENTICATED_OR_CLOSED")
        self._started = True

    def check_bound_pbs_job(
        self,
        *,
        expected_job_id: str,
        expected_compute_host: str,
        expected_cpus: int | None = None,
        expected_memory_bytes: int | None = None,
        expected_walltime_seconds: int | None = None,
        minimum_remaining_seconds: int = 0,
        timeout_seconds: float = 15.0,
    ) -> PbsJobEvidence:
        """Recheck the PBS allocation over the already authenticated login SSH master.

        The only permitted remote command is ``qstat -f <validated-job-id>``.
        The result is parsed immediately and is never logged with arbitrary PBS
        attributes such as environment variables or credentials.
        """
        if (
            self.binding.pbs_job_id != expected_job_id
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", expected_job_id)
            or self.binding.remote_host != expected_compute_host
        ):
            raise SshTunnelError("PBS_JOB_TUNNEL_BINDING_MISMATCH")
        self.ensure_active(timeout_seconds=min(2.0, timeout_seconds))
        if self._control_path is None or self._known_hosts_copy is None:
            raise SshTunnelError("SSH_TUNNEL_CONTROL_EVIDENCE_MISSING")
        command = [
            self.ssh_executable,
            "-F", "/dev/null",
            "-S", self._control_path,
            "-o", f"UserKnownHostsFile={self._known_hosts_copy}",
            "-o", "GlobalKnownHostsFile=/dev/null",
            "-o", "StrictHostKeyChecking=yes",
            "-o", "UpdateHostKeys=no",
            "-o", "ControlMaster=no",
            "-o", "ControlPersist=no",
            f"{self.binding.login_user}@{self.binding.login_host}",
            "qstat", "-f", expected_job_id,
        ]
        try:
            result = self._run_factory(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise SshTunnelError("PBS_QSTAT_OVER_AUTHENTICATED_SSH_FAILED") from exc
        if getattr(result, "returncode", 1) != 0:
            raise SshTunnelError("PBS_QSTAT_OVER_AUTHENTICATED_SSH_FAILED")
        stdout = getattr(result, "stdout", b"")
        if isinstance(stdout, bytes):
            try:
                stdout = stdout.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise SshTunnelError("PBS_QSTAT_OUTPUT_INVALID_UTF8") from exc
        if not isinstance(stdout, str):
            raise SshTunnelError("PBS_QSTAT_OUTPUT_INVALID")
        try:
            evidence = parse_qstat_f(stdout, expected_job_id=expected_job_id)
            evidence.require_active_route(
                job_id=expected_job_id,
                compute_host=expected_compute_host,
                expected_cpus=expected_cpus,
                expected_memory_bytes=expected_memory_bytes,
                expected_walltime_seconds=expected_walltime_seconds,
                minimum_remaining_seconds=minimum_remaining_seconds,
            )
        except ValueError as exc:
            raise SshTunnelError(str(exc)) from exc
        return evidence

    def close(self) -> None:
        proc = self._proc
        if proc is not None and proc.poll() is None:
            self._control("exit", timeout=2.0)
            try:
                proc.wait(timeout=3.0)
            except (OSError, subprocess.SubprocessError):
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                except (OSError, subprocess.SubprocessError):
                    try:
                        proc.kill()
                    except OSError:
                        pass
        self._proc = None
        self._started = False
        if self._control_directory is not None:
            shutil.rmtree(self._control_directory, ignore_errors=True)
        self._control_directory = None
        self._control_path = None
        self._known_hosts_copy = None

    def __enter__(self) -> "OpenSshTunnelSession":
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()
