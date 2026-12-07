from __future__ import annotations

import json
import hashlib
from pathlib import Path
import unittest

from evaluation.cwq50_q03_preflight import evaluate_config


ROOT = Path(__file__).resolve().parents[1]


class Q03PreflightTests(unittest.TestCase):
    def test_template_reports_blockers_without_network_or_dispatch(self):
        raw = json.loads((ROOT / "reports" / "CWQ50_Q03_PILOT_CONFIG.template.json").read_text())
        result = evaluate_config(raw)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertFalse(result["dispatch_attempted"])
        self.assertFalse(result["network_used"])
        self.assertIn("SSH_TUNNEL_BINDING_UNKNOWN_OR_INVALID", result["blockers"])
        self.assertIn("AUTHENTICATION_SOURCE_UNKNOWN", result["blockers"])
        self.assertIn("ENDPOINT_QUOTA_EVIDENCE_MISSING", result["blockers"])
        self.assertIn("ENDPOINT_COMPLETENESS_EVIDENCE_MISSING", result["blockers"])
        self.assertIn("LIVE_DISPATCH_DISABLED", result["blockers"])
        self.assertIn("EXPLICIT_OWNER_AUTHORIZATION_MISSING", result["blockers"])
        self.assertIn("OWNER_AUTHORIZATION_VERIFIER_MISSING", result["blockers"])

    def test_explicit_tunnel_endpoint_passes_transport_shape_but_not_live_gates(self):
        raw = json.loads((ROOT / "reports" / "CWQ50_Q03_PILOT_CONFIG.template.json").read_text())
        known_hosts_hash = hashlib.sha256(b"fixture-known-hosts\n").hexdigest()
        raw["freebase"]["credential_source_ref"] = "fixture:ssh-agent"
        raw["freebase"]["ssh_tunnel_binding"] = {
            "login_host": "aspire2antu.nscc.sg",
            "login_user": "anh010",
            "remote_host": "x1002c1s4b0n0",
            "remote_port": 8890,
            "local_port": 18890,
            "local_host": "127.0.0.1",
            "known_hosts_path": "/private/tmp/q03-known-hosts",
            "known_hosts_sha256": known_hosts_hash,
            "authentication_source_ref": "fixture:ssh-agent",
        }
        result = evaluate_config(raw)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertNotIn("SSH_TUNNEL_BINDING_UNKNOWN_OR_INVALID", result["blockers"])
        self.assertNotIn("TUNNELED_ENDPOINT_MUST_BE_CREDENTIAL_FREE_INTERNAL_HTTP", result["blockers"])
        self.assertIn("KG_SNAPSHOT_ID_OR_HASH_UNKNOWN", result["blockers"])
        self.assertFalse(result["network_used"])


if __name__ == "__main__":
    unittest.main()
