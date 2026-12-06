from __future__ import annotations

import json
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
        self.assertIn("ENDPOINT_MUST_BE_EXACT_CREDENTIAL_FREE_HTTPS_URL", result["blockers"])
        self.assertIn("AUTHENTICATION_SOURCE_UNKNOWN", result["blockers"])
        self.assertIn("ENDPOINT_QUOTA_EVIDENCE_MISSING", result["blockers"])
        self.assertIn("LIVE_DISPATCH_DISABLED", result["blockers"])
        self.assertIn("EXPLICIT_OWNER_AUTHORIZATION_MISSING", result["blockers"])
        self.assertIn("OWNER_AUTHORIZATION_VERIFIER_MISSING", result["blockers"])


if __name__ == "__main__":
    unittest.main()
