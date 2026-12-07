from __future__ import annotations

import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from types import SimpleNamespace

from evaluation.ssh_tunnel import OpenSshTunnelSession, SshTunnelBinding, SshTunnelError


class _FakeProcess:
    def __init__(self):
        self.returncode = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.returncode = 0
        return 0

    def terminate(self):
        self.terminated = True
        self.returncode = 0

    def kill(self):
        self.returncode = -9


def _binding(known_hosts: Path) -> SshTunnelBinding:
    data = known_hosts.read_bytes()
    return SshTunnelBinding(
        login_host="aspire2antu.nscc.sg",
        login_user="anh010",
        remote_host="x1002c1s4b0n0",
        remote_port=8890,
        local_port=18890,
        known_hosts_path=str(known_hosts),
        known_hosts_sha256=hashlib.sha256(data).hexdigest(),
        authentication_source_ref="fixture:ssh-agent",
    )


class SshTunnelTests(unittest.TestCase):
    def test_binding_pins_remote_endpoint_and_local_loopback_only(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            known_hosts = Path(temp_dir) / "known_hosts"
            known_hosts.write_text("fixture host key\n")
            binding = _binding(known_hosts)
            self.assertEqual(binding.logical_endpoint, "http://x1002c1s4b0n0:8890/sparql")
            self.assertEqual(binding.local_endpoint, "http://127.0.0.1:18890/sparql")
            binding.verify_known_hosts_store()

            with self.assertRaisesRegex(ValueError, "127.0.0.1"):
                SshTunnelBinding(
                    login_host=binding.login_host,
                    login_user=binding.login_user,
                    remote_host=binding.remote_host,
                    remote_port=binding.remote_port,
                    local_port=binding.local_port,
                    known_hosts_path=binding.known_hosts_path,
                    known_hosts_sha256=binding.known_hosts_sha256,
                    authentication_source_ref=binding.authentication_source_ref,
                    local_host="0.0.0.0",
                )

    def test_open_ssh_command_requires_strict_host_key_checks_and_no_shell(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            known_hosts = Path(temp_dir) / "known_hosts"
            known_hosts.write_text("fixture host key\n")
            binding = _binding(known_hosts)
            argv = binding.ssh_command("/tmp/q03-test/c")
            self.assertEqual(argv[0], "ssh")
            self.assertIn("StrictHostKeyChecking=yes", argv)
            self.assertIn(f"UserKnownHostsFile={known_hosts}", argv)
            self.assertIn("ConnectionAttempts=1", argv)
            self.assertIn("ExitOnForwardFailure=yes", argv)
            self.assertIn("127.0.0.1:18890:x1002c1s4b0n0:8890", argv)
            self.assertNotIn("ClearAllForwardings=yes", argv)
            self.assertEqual(argv[-1], "anh010@aspire2antu.nscc.sg")
            self.assertNotIn("-J", argv)

    @unittest.skipUnless(shutil.which("ssh"), "OpenSSH is required for the managed tunnel")
    def test_openssh_effective_config_keeps_the_pinned_local_forward(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            known_hosts = Path(temp_dir) / "known_hosts"
            known_hosts.write_text("fixture host key\n")
            binding = _binding(known_hosts)
            argv = binding.ssh_command("/tmp/q03-test/c", known_hosts_path=str(known_hosts))
            result = subprocess.run(
                [argv[0], "-G", *argv[1:]],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=True,
                text=True,
                timeout=5,
            )
            forwards = [line for line in result.stdout.splitlines() if line.startswith("localforward ")]
            self.assertEqual(len(forwards), 1)
            self.assertIn("[127.0.0.1]:18890 [x1002c1s4b0n0]:8890", forwards[0])

    def test_known_hosts_file_hash_mismatch_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            known_hosts = Path(temp_dir) / "known_hosts"
            known_hosts.write_text("old host key\n")
            binding = _binding(known_hosts)
            known_hosts.write_text("changed host key\n")
            with self.assertRaisesRegex(SshTunnelError, "HASH_MISMATCH"):
                binding.verify_known_hosts_store()

    def test_managed_tunnel_lifecycle_uses_only_fake_process_and_local_control(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            known_hosts = Path(temp_dir) / "known_hosts"
            known_hosts.write_text("fixture host key\n")
            binding = _binding(known_hosts)
            process = _FakeProcess()
            started = []
            controls = []

            def fake_popen(argv, **kwargs):
                started.append((argv, kwargs))
                return process

            def fake_run(argv, **kwargs):
                controls.append((argv, kwargs))
                return SimpleNamespace(returncode=0)

            session = OpenSshTunnelSession(
                binding,
                popen_factory=fake_popen,
                run_factory=fake_run,
                temp_root=temp_dir,
                sleep=lambda _duration: None,
            )
            session.start()
            self.assertTrue(session.active)
            session.ensure_active()
            self.assertEqual(len(started), 1)
            known_hosts_arg = next(item for item in started[0][0] if item.startswith("UserKnownHostsFile="))
            self.assertNotEqual(known_hosts_arg, f"UserKnownHostsFile={known_hosts}")
            self.assertTrue(known_hosts_arg.endswith("/known_hosts"))
            self.assertTrue(all(call[1].get("check") is False for call in controls))
            session.close()
            self.assertFalse(session.active)
            self.assertFalse(list(Path(temp_dir).glob("q03-*")))

    def test_ssh_authentication_source_is_required_without_embedding_secrets(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            known_hosts = Path(temp_dir) / "known_hosts"
            known_hosts.write_text("fixture host key\n")
            args = {
                "login_host": "aspire2antu.nscc.sg",
                "login_user": "anh010",
                "remote_host": "x1002c1s4b0n0",
                "remote_port": 8890,
                "local_port": 18890,
                "known_hosts_path": str(known_hosts),
                "known_hosts_sha256": hashlib.sha256(known_hosts.read_bytes()).hexdigest(),
                "authentication_source_ref": "UNKNOWN",
            }
            with self.assertRaisesRegex(ValueError, "authentication_source_ref"):
                SshTunnelBinding(**args)


if __name__ == "__main__":
    unittest.main()
