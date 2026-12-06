from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from evaluation import cwq50_harness as harness
from evaluation import cwq50_id_scorer as scorer
from evaluation.cwq50_runner import BudgetedMockSparqlTransport, OfflineRunBudget, run_offline_paired
from diagnostics.request_budget import RequestBudget, Usage
from relational.bindings import BindingValue, ValueKind
from relational.plan import And, RelationAtom, RelationalPlan, Variable


ANSWER = Variable("answer", ValueKind.URI)
WITNESS = Variable("witness", ValueKind.URI)
PLAN = RelationalPlan(
    And(
        RelationAtom(ANSWER, "rel.synthetic.edge", WITNESS),
        RelationAtom(WITNESS, "rel.synthetic.kind", BindingValue.uri("m.kind")),
    ),
    ANSWER,
)
QUESTION_IDS = tuple(f"synthetic-{index:03d}" for index in range(1, 51))
SCORER_CONFIG_PATH = Path(scorer.__file__).with_name("cwq50_id_scorer_config.json")


class DeterministicMockSparqlService:
    offline_mock_only = True

    def __init__(self, *, retry_first_call: bool = False):
        self.calls: list[tuple[str, float]] = []
        self.retry_first_call = retry_first_call

    @staticmethod
    def _uri(value: str) -> dict[str, str]:
        return {"type": "uri", "value": f"http://rdf.freebase.com/ns/{value}"}

    def execute(self, query: str, *, timeout_seconds: float):
        self.calls.append((query, timeout_seconds))
        if self.retry_first_call and len(self.calls) == 1:
            return {"status": "unavailable", "rows": []}
        if "ns:rel.synthetic.edge" in query and "ns:rel.synthetic.kind" in query:
            rows = [{"answer": self._uri("m.answer"), "witness": self._uri("m.witness")}]
        elif "ns:rel.synthetic.edge" in query:
            rows = [{"answer": self._uri("m.answer"), "witness": self._uri("m.witness")}]
        elif "ns:rel.synthetic.kind" in query:
            rows = [{"witness": self._uri("m.witness")}]
        else:
            raise AssertionError("unexpected synthetic query")
        return {"status": "ok", "timed_out": False, "rows": rows}


class Cwq50OfflineRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.manifest_path = self.root / "manifest.csv"
        with self.manifest_path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(("ordinal", "question_id", "gold_answer_ids", "gold_answer_labels"))
            for index, question_id in enumerate(QUESTION_IDS, start=1):
                writer.writerow((index, question_id, json.dumps(["m.answer"]), json.dumps(["Synthetic label"])))
        self.manifest_hash = hashlib.sha256(self.manifest_path.read_bytes()).hexdigest()
        self.plan_inputs_path = self.root / "plan_inputs.jsonl"
        self.plan_inputs_path.write_text("".join(
            json.dumps({
                "schema": harness.PLAN_INPUT_SCHEMA,
                "question_id": question_id,
                "question_text": f"Synthetic question {index}",
                "topic_entity_ids": ["m.topic"],
            }, sort_keys=True) + "\n"
            for index, question_id in enumerate(QUESTION_IDS, start=1)
        ), encoding="utf-8")
        self.plan_set_path = self.root / "plans.jsonl"
        self.plan_set_path.write_text("".join(
            json.dumps({"question_id": question_id, "plan": PLAN.to_dict(), "plan_sha256": PLAN.sha256}, sort_keys=True) + "\n"
            for question_id in QUESTION_IDS
        ), encoding="utf-8")
        self.paired_config_path = self.root / "paired.json"
        self._write_config()
        self.output_dir = self.root / "run"

    def tearDown(self):
        self.temp.cleanup()

    def _write_config(self):
        scorer_hash = hashlib.sha256(Path(scorer.__file__).read_bytes()).hexdigest()
        scorer_config_hash = hashlib.sha256(SCORER_CONFIG_PATH.read_bytes()).hexdigest()
        config = {
            "schema": harness.PAIRED_CONFIG_SCHEMA,
            "manifest_sha256": self.manifest_hash,
            "plan_inputs_sha256": hashlib.sha256(self.plan_inputs_path.read_bytes()).hexdigest(),
            "plan_set_sha256": hashlib.sha256(self.plan_set_path.read_bytes()).hexdigest(),
            "plan_generation": {"commit_sha": "a" * 40, "config_sha256": "b" * 64},
            "shared_execution_config_sha256": "9" * 64,
            "conditions": {
                "control": {"strategy": "per_atom", "commit_sha": "c" * 40, "config_sha256": "d" * 64},
                "treatment": {"strategy": "conjunction", "commit_sha": "e" * 40, "config_sha256": "f" * 64},
            },
            "scorer": {"scorer_sha256": scorer_hash, "config_sha256": scorer_config_hash},
        }
        self.paired_config_path.write_text(json.dumps(config, sort_keys=True, indent=2) + "\n", encoding="utf-8")

    def test_mock_only_paired_artifacts_pass_the_harness_and_exact_id_scorer(self):
        service = DeterministicMockSparqlService(retry_first_call=True)
        with patch.object(harness, "FROZEN_CWQ50_MANIFEST_SHA256", self.manifest_hash):
            run_report = run_offline_paired(
                manifest_path=self.manifest_path,
                plan_inputs_path=self.plan_inputs_path,
                plan_set_path=self.plan_set_path,
                paired_config_path=self.paired_config_path,
                output_dir=self.output_dir,
                service=service,
            )
            self.assertEqual(run_report["status"], "synthetic_mock_complete")
            self.assertEqual(run_report["question_count"], 50)
            self.assertTrue(all(timeout <= 5.0 for _query, timeout in service.calls))
            # Supply an explicit synthetic ranking. The executor itself leaves
            # this field null because its deterministic row order is not ranking evidence.
            for method in ("control", "treatment"):
                records_path = self.output_dir / f"{method}.jsonl"
                records = [json.loads(line) for line in records_path.read_text(encoding="utf-8").splitlines()]
                for record in records:
                    record["ranked_answer_ids"] = ["m.answer"]
                records_path.write_text("".join(json.dumps(record, sort_keys=True) + "\n" for record in records), encoding="utf-8")
            score_bundle = scorer.build_score_bundle(
                manifest_path=self.manifest_path,
                plan_set_path=self.plan_set_path,
                control_path=self.output_dir / "control.jsonl",
                treatment_path=self.output_dir / "treatment.jsonl",
                scorer_config_path=SCORER_CONFIG_PATH,
                expected_manifest_sha256=self.manifest_hash,
            )
            scores_path = self.root / "scores.json"
            scores_path.write_text(json.dumps(score_bundle, sort_keys=True, indent=2) + "\n", encoding="utf-8")
            report = harness.run_paired_harness(
                manifest_path=self.manifest_path,
                plan_inputs_path=self.plan_inputs_path,
                plan_set_path=self.plan_set_path,
                config_path=self.paired_config_path,
                control_path=self.output_dir / "control.jsonl",
                treatment_path=self.output_dir / "treatment.jsonl",
                scores_path=scores_path,
                scorer_artifact_path=Path(scorer.__file__),
                scorer_config_path=SCORER_CONFIG_PATH,
            )
        self.assertEqual(report["question_count"], 50)
        self.assertTrue(report["gates"]["all_50_complete_and_equivalent"])
        self.assertEqual(report["scoring"]["paired_denominator"], 50)
        self.assertEqual(report["scoring"]["aggregates"]["treatment"]["macro_f1"], 1.0)
        self.assertEqual(report["scoring"]["paired_ranking_denominator"], 50)
        self.assertEqual(report["scoring"]["aggregates"]["treatment"]["macro_hits_at_1"], 1.0)
        self.assertEqual(report["accounting"]["control"]["retries"], 1)
        self.assertEqual(report["accounting"]["treatment"]["llm_requests"], 0)

    def test_live_or_unmarked_service_is_rejected_before_output(self):
        class Unmarked:
            def execute(self, query, *, timeout_seconds):
                raise AssertionError("must not dispatch")

        with patch.object(harness, "FROZEN_CWQ50_MANIFEST_SHA256", self.manifest_hash):
            with self.assertRaisesRegex(RuntimeError, "live transports are disabled"):
                run_offline_paired(
                    manifest_path=self.manifest_path,
                    plan_inputs_path=self.plan_inputs_path,
                    plan_set_path=self.plan_set_path,
                    paired_config_path=self.paired_config_path,
                    output_dir=self.output_dir,
                    service=Unmarked(),
                )
        self.assertFalse(self.output_dir.exists())

    def test_budget_exhaustion_is_bounded_and_incomplete(self):
        service = DeterministicMockSparqlService()
        with patch.object(harness, "FROZEN_CWQ50_MANIFEST_SHA256", self.manifest_hash):
            report = run_offline_paired(
                manifest_path=self.manifest_path,
                plan_inputs_path=self.plan_inputs_path,
                plan_set_path=self.plan_set_path,
                paired_config_path=self.paired_config_path,
                output_dir=self.output_dir,
                service=service,
                run_budget=OfflineRunBudget(
                    max_total_sparql_attempts=1,
                    max_attempts_per_question_method=5,
                    max_retries_per_query=0,
                    max_request_timeout_seconds=0.5,
                    max_total_wall_seconds=5,
                ),
            )
        self.assertEqual(report["status"], "blocked_budget_exhausted")
        self.assertLessEqual(len(service.calls), 1)
        control_records = (self.output_dir / "control.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(control_records), 1)
        self.assertNotEqual(json.loads(control_records[0])["completeness"], "complete")

    def test_timeout_retry_is_counted_as_two_bounded_physical_attempts(self):
        class TimeoutOnce:
            offline_mock_only = True

            def __init__(self):
                self.calls = 0
                self.timeouts = []

            def execute(self, query, *, timeout_seconds):
                self.calls += 1
                self.timeouts.append(timeout_seconds)
                if self.calls == 1:
                    raise TimeoutError("synthetic timeout")
                return {"status": "ok", "rows": []}

        service = TimeoutOnce()
        budget = RequestBudget(
            total=Usage(sparql_attempts=2),
            per_case_method=Usage(sparql_attempts=2),
            case_methods={"synthetic-001:control"},
            input_nusd_per_token=1,
            output_nusd_per_token=1,
            wall_seconds=5,
        )
        transport = BudgetedMockSparqlTransport(
            service,
            budget=budget,
            question_id="synthetic-001",
            method="control",
            run_id="timeout-test",
            max_retries=1,
            max_request_timeout_seconds=0.25,
        )
        result = transport("SELECT * WHERE { ?s ?p ?o }")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(service.calls, 2)
        self.assertTrue(all(0 < timeout <= 0.25 for timeout in service.timeouts))
        self.assertEqual([attempt["outcome"] for attempt in transport.attempts], ["failed", "completed"])
        self.assertEqual([attempt["retry"] for attempt in transport.attempts], [False, True])
        self.assertEqual(budget.reserved.sparql_attempts, 2)

    def test_timeout_records_validate_but_cannot_receive_a_paired_score(self):
        class AlwaysTimeout:
            offline_mock_only = True

            def execute(self, query, *, timeout_seconds):
                return {"status": "timeout", "timed_out": True}

        with patch.object(harness, "FROZEN_CWQ50_MANIFEST_SHA256", self.manifest_hash):
            run_report = run_offline_paired(
                manifest_path=self.manifest_path,
                plan_inputs_path=self.plan_inputs_path,
                plan_set_path=self.plan_set_path,
                paired_config_path=self.paired_config_path,
                output_dir=self.output_dir,
                service=AlwaysTimeout(),
            )
            self.assertEqual(run_report["status"], "synthetic_mock_incomplete")
            report = harness.run_paired_harness(
                manifest_path=self.manifest_path,
                plan_inputs_path=self.plan_inputs_path,
                plan_set_path=self.plan_set_path,
                config_path=self.paired_config_path,
                control_path=self.output_dir / "control.jsonl",
                treatment_path=self.output_dir / "treatment.jsonl",
            )
        self.assertEqual(report["gates"]["complete_pair_count"], 0)
        self.assertNotEqual(report["gates"]["all_50_complete_and_equivalent"], True)
        self.assertEqual(report["scoring"]["paired_denominator"], 0)

    def test_nonempty_output_directory_is_preserved_and_rejected(self):
        self.output_dir.mkdir()
        keep = self.output_dir / "important.txt"
        keep.write_text("preserve", encoding="utf-8")
        with patch.object(harness, "FROZEN_CWQ50_MANIFEST_SHA256", self.manifest_hash):
            with self.assertRaisesRegex(RuntimeError, "must be empty"):
                run_offline_paired(
                    manifest_path=self.manifest_path,
                    plan_inputs_path=self.plan_inputs_path,
                    plan_set_path=self.plan_set_path,
                    paired_config_path=self.paired_config_path,
                    output_dir=self.output_dir,
                    service=DeterministicMockSparqlService(),
                )
        self.assertEqual(keep.read_text(encoding="utf-8"), "preserve")


if __name__ == "__main__":
    unittest.main()
