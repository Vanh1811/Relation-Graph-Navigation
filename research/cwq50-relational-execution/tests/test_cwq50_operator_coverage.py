from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from evaluation.cwq50_operator_coverage import (
    CoverageInputError,
    load_question_coverage,
    render_markdown,
    validate_projection_record,
)
from evaluation.plan_generation import GoldFreePlanInput
from evaluation import cwq50_harness as harness


ROOT = Path(__file__).resolve().parents[1]
PROJECTION = ROOT / "data" / "cwq50_gold_free_plan_inputs.jsonl"


class Cwq50OperatorCoverageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rows = [json.loads(line) for line in PROJECTION.read_text(encoding="utf-8").splitlines()]

    def test_real_projection_is_reviewed_in_exact_pinned_order_without_plans(self):
        coverage = load_question_coverage(PROJECTION)
        self.assertEqual(len(coverage), 50)
        self.assertEqual([row.question_id for row in coverage], [row["question_id"] for row in self.rows])
        self.assertEqual(
            {label: sum(row.classification == label for row in coverage) for label in ("supported", "unsupported", "uncertain")},
            {"supported": 31, "unsupported": 15, "uncertain": 4},
        )
        self.assertTrue(all(row.relation_grounding == "unavailable" for row in coverage))
        self.assertTrue(all(row.plan_status == "not_generated" for row in coverage))
        self.assertEqual(coverage[0].classification, "supported")
        self.assertEqual(coverage[0].relation_grounding, "unavailable")
        self.assertEqual(coverage[1].classification, "unsupported")
        self.assertEqual(coverage[8].classification, "supported")

    def test_real_question_input_is_valid_and_only_exposes_gold_free_fields(self):
        visible = GoldFreePlanInput.from_record(self.rows[2])
        self.assertEqual(visible.question_id, self.rows[2]["question_id"])
        self.assertEqual(visible.question_text, self.rows[2]["question_text"])
        self.assertEqual(visible.topic_entity_ids, tuple(self.rows[2]["topic_entity_ids"]))
        self.assertEqual(set(visible.__dataclass_fields__), {"question_id", "question_text", "topic_entity_ids"})

    def test_invalid_real_question_input_with_gold_field_is_rejected(self):
        contaminated = dict(self.rows[0], gold_answer_ids=[])
        with self.assertRaises(harness.FrozenCohortError):
            GoldFreePlanInput.from_record(contaminated)
        with self.assertRaises(CoverageInputError):
            validate_projection_record(contaminated, 1)

    def test_missing_question_text_and_invalid_topics_are_rejected(self):
        missing_text = dict(self.rows[0])
        missing_text["question_text"] = " "
        with self.assertRaises(harness.FrozenCohortError):
            GoldFreePlanInput.from_record(missing_text)

        invalid_topics = dict(self.rows[0])
        invalid_topics["topic_entity_ids"] = ["", 7]
        with self.assertRaises(CoverageInputError):
            validate_projection_record(invalid_topics, 1)

    def test_changed_projection_bytes_fail_before_review_annotations(self):
        raw = PROJECTION.read_bytes().replace(b"largest army", b"largest fleet", 1)
        with tempfile.TemporaryDirectory() as directory:
            changed = Path(directory) / "changed.jsonl"
            changed.write_bytes(raw)
            with self.assertRaisesRegex(CoverageInputError, "SHA-256 mismatch"):
                load_question_coverage(changed)

    def test_report_states_operator_only_scope_and_never_claims_a_plan(self):
        rendered = render_markdown(load_question_coverage(PROJECTION))
        self.assertIn("Status: `PARTIALLY_READY`", rendered)
        self.assertIn("No real typed plan was generated for any question", rendered)
        self.assertIn("RelationAtom` accepts any non-empty relation ID", rendered)
        self.assertIn("source manifest", rendered)
        self.assertIn("CoR `relation_search` queries both directions", rendered)
        self.assertIn("TGAR validates abstract branch roots and constraint summaries", rendered)
        self.assertNotIn("source directory is not available", rendered)
        self.assertEqual(rendered.count("not generated; relation grounding unavailable"), 50)
        self.assertIn("144 attempts) is historical only", rendered)
        self.assertIn("10 total physical attempts", rendered)
        self.assertIn("1,920 SU allocation", rendered)
        self.assertIn("no zero-cost claim is made", rendered)
        self.assertIn("Q03 discovery CLI exists but fails closed", rendered)
        self.assertIn("31 structurally representable", rendered)
        self.assertIn("0 grounded plans", rendered)
        self.assertIn("Professor-facing summary", rendered)


if __name__ == "__main__":
    unittest.main()
