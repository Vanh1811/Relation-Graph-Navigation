"""Offline contract tests for the frozen-cohort input and paired replay gate."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from diagnostics.trace_contract import TraceRecorder
from evaluation import cwq50_harness as harness
from evaluation.plan_generation import GoldFreePlanInput, generate_typed_plan_set
from relational.bindings import BindingValue, ValueKind
from relational.plan import And, Direction, RelationAtom, RelationalPlan, Variable


ANSWER = Variable("answer", ValueKind.URI)
WITNESS = Variable("witness", ValueKind.URI)
PLAN = RelationalPlan(
    And(
        RelationAtom(ANSWER, "rel.synthetic.edge", WITNESS),
        RelationAtom(WITNESS, "rel.synthetic.kind", BindingValue.uri("m.kind"), Direction.FORWARD),
    ),
    ANSWER,
)
PLAN_HASH = PLAN.sha256
MANIFEST_IDS = tuple(f"offline-{index:03d}" for index in range(1, 51))
COMMITS = {"control": "c" * 40, "treatment": "e" * 40}
CONFIG_HASHES = {"control": "d" * 64, "treatment": "f" * 64}
SCORER_ARTIFACT_BYTES = b"offline test scorer artifact\n"
SCORER_CONFIG_BYTES = b"offline test scorer config\n"
SCORER_HASH = hashlib.sha256(SCORER_ARTIFACT_BYTES).hexdigest()
SCORER_CONFIG_HASH = hashlib.sha256(SCORER_CONFIG_BYTES).hexdigest()


def _json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


class FrozenCwqHarnessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        manifest_text = "ordinal,question_id\n" + "".join(
            f"{index},{question_id}\n" for index, question_id in enumerate(MANIFEST_IDS, start=1)
        )
        self.manifest_path = self.root / "manifest.csv"
        self.manifest_path.write_text(manifest_text, encoding="utf-8", newline="")
        self.manifest_hash = hashlib.sha256(self.manifest_path.read_bytes()).hexdigest()
        self.plan_inputs_path = self.root / "plan_inputs.jsonl"
        self.plan_inputs_path.write_text(
            "".join(
                json.dumps({
                    "schema": harness.PLAN_INPUT_SCHEMA,
                    "question_id": question_id,
                    "question_text": f"Synthetic question {index}",
                    "topic_entity_ids": ["m.topic"],
                }, sort_keys=True) + "\n"
                for index, question_id in enumerate(MANIFEST_IDS, start=1)
            ),
            encoding="utf-8",
        )
        self.plan_set_path = self.root / "plans.jsonl"
        self.plan_set_path.write_text(
            "".join(
                json.dumps({
                    "question_id": question_id,
                    "plan": PLAN.to_dict(),
                    "plan_sha256": PLAN_HASH,
                }, sort_keys=True) + "\n"
                for question_id in MANIFEST_IDS
            ),
            encoding="utf-8",
        )
        self.plan_inputs_hash = hashlib.sha256(self.plan_inputs_path.read_bytes()).hexdigest()
        self.plan_set_hash = hashlib.sha256(self.plan_set_path.read_bytes()).hexdigest()
        self.config_path = self.root / "config.json"
        self.scorer_path = self.root / "scorer.py"
        self.scorer_path.write_bytes(SCORER_ARTIFACT_BYTES)
        self.scorer_config_path = self.root / "scorer-config.json"
        self.scorer_config_path.write_bytes(SCORER_CONFIG_BYTES)
        self.config_path.write_bytes(_json_bytes({
            "schema": harness.PAIRED_CONFIG_SCHEMA,
            "manifest_sha256": self.manifest_hash,
            "plan_inputs_sha256": self.plan_inputs_hash,
            "plan_set_sha256": self.plan_set_hash,
            "plan_generation": {"commit_sha": "a" * 40, "config_sha256": "b" * 64},
            "shared_execution_config_sha256": "9" * 64,
            "conditions": {
                "control": {
                    "strategy": "per_atom",
                    "commit_sha": COMMITS["control"],
                    "config_sha256": CONFIG_HASHES["control"],
                },
                "treatment": {
                    "strategy": "conjunction",
                    "commit_sha": COMMITS["treatment"],
                    "config_sha256": CONFIG_HASHES["treatment"],
                },
            },
            "scorer": {"scorer_sha256": SCORER_HASH, "config_sha256": SCORER_CONFIG_HASH},
        }))
        self.control_path = self.root / "control.jsonl"
        self.treatment_path = self.root / "treatment.jsonl"
        with patch.object(harness, "FROZEN_CWQ50_MANIFEST_SHA256", self.manifest_hash):
            self._write_execution_artifacts()
        self.scores_path = self.root / "scores.json"
        self.scores_path.write_bytes(_json_bytes({
            "schema": harness.SCORE_BUNDLE_SCHEMA,
            "manifest_sha256": self.manifest_hash,
            "scorer_sha256": SCORER_HASH,
            "config_sha256": SCORER_CONFIG_HASH,
            "control_records_sha256": hashlib.sha256(self.control_path.read_bytes()).hexdigest(),
            "treatment_records_sha256": hashlib.sha256(self.treatment_path.read_bytes()).hexdigest(),
            "rows": [
                {
                    "question_id": question_id,
                    "control": {"exact_match": True, "precision": 1.0, "recall": 1.0, "f1": 1.0, "hits_at_1": None},
                    "treatment": {"exact_match": True, "precision": 1.0, "recall": 1.0, "f1": 1.0, "hits_at_1": None},
                }
                for question_id in MANIFEST_IDS
            ],
        }))

    def tearDown(self):
        self.temp.cleanup()

    def _trace_event(
        self,
        trace,
        *,
        question_id,
        run_id,
        config_hash,
        row_id,
        request_id,
        relation_atoms=(),
        sources=(),
    ):
        result_binding = {
            "answer": BindingValue.uri("m.answer").to_dict(),
            "witness": BindingValue.uri("m.witness").to_dict(),
        }
        relation_ids = [
            {
                "relation_id": atom.relation_id,
                "direction": "head_to_tail" if atom.direction == Direction.FORWARD else "tail_to_head",
            }
            for atom in relation_atoms
        ]
        row = {
            "row_id": row_id,
            "bindings": result_binding,
            "source_query_ids": [f"{run_id}:{row_id}"],
            "source_row_ids": [row_id],
            "branch_ids": [f"{run_id}:branch"],
        }
        fields = {
            "query_id": f"{run_id}:{row_id}",
            "parent_query_id": None,
            "branch_id": f"{run_id}:branch",
            "relation_ids": relation_ids or [{"relation_id": "rel.synthetic.path", "direction": "head_to_tail"}],
            "request_outcome": "completed",
            "returned_row_count": 1,
            "captured_row_count": 1,
            "returned_rows": [row],
            "returned_row_ids": [row_id],
            "candidate_provenance": [],
            "dispatch_evidence": {
                "outcome": "response_complete",
                "query_sha256": hashlib.sha256(request_id.encode()).hexdigest(),
                "query_bytes": 100,
                "transport_response_row_count": 1,
                "parsed_distinct_mapping_count": 1,
            },
            "completeness": {
                "state": "complete",
                "limit": 100,
                "timed_out": False,
                "failure_reason": None,
                "retry_count": 0,
                "row_set_sha256": "3" * 64,
            },
        }
        if sources:
            fields["atom_provenance_by_row"] = [{
                "returned_query_row_id": row_id,
                "atom_sources": list(sources),
            }]
        trace.emit("query_completed", **fields)

    def _write_run(self, condition: str) -> Path:
        run_dir = self.root / condition
        (run_dir / "traces").mkdir(parents=True)
        (run_dir / "ledgers").mkdir()
        records = []
        expected_sources = harness._expected_atom_sources(
            harness._plan_atoms(PLAN.root),
            {"answer": BindingValue.uri("m.answer"), "witness": BindingValue.uri("m.witness")},
        )
        for index, question_id in enumerate(MANIFEST_IDS, start=1):
            run_id = f"{condition}-{index:03d}"
            row_ids = (
                [f"{run_id}:path", f"{run_id}:atom-1", f"{run_id}:atom-2"]
                if condition == "control"
                else [f"{run_id}:path", f"{run_id}:fused"]
            )
            logical_sources = []
            if condition == "control":
                for source, row_id in zip(expected_sources, row_ids[1:]):
                    logical_sources.append({**source, "observed_query_row_id": row_id})
            else:
                logical_sources = [
                    {**source, "observed_query_row_id": row_ids[1]}
                    for source in expected_sources
                ]
            trace = TraceRecorder(
                dataset="cwq_synthetic_fixture",
                question_id=question_id,
                cohort_hash=self.manifest_hash,
                method=condition,
                run_id=run_id,
                config_hash=CONFIG_HASHES[condition],
            )
            path_row = row_ids[0]
            self._trace_event(
                trace,
                question_id=question_id,
                run_id=run_id,
                config_hash=CONFIG_HASHES[condition],
                row_id=path_row,
                request_id=f"{run_id}:request:1",
            )
            if condition == "control":
                atoms = harness._plan_atoms(PLAN.root)
                for request_no, (atom, source, row_id) in enumerate(
                    zip(atoms, logical_sources, row_ids[1:]),
                    start=2,
                ):
                    self._trace_event(
                        trace,
                        question_id=question_id,
                        run_id=run_id,
                        config_hash=CONFIG_HASHES[condition],
                        row_id=row_id,
                        request_id=f"{run_id}:request:{request_no}",
                        relation_atoms=(atom,),
                        sources=(source,),
                    )
                request_count = 3
            else:
                self._trace_event(
                    trace,
                    question_id=question_id,
                    run_id=run_id,
                    config_hash=CONFIG_HASHES[condition],
                    row_id=row_ids[1],
                    request_id=f"{run_id}:request:2",
                    relation_atoms=harness._plan_atoms(PLAN.root),
                    sources=logical_sources,
                )
                request_count = 2
            attempts = []
            for attempt_no in range(1, request_count + 1):
                request_id = f"{run_id}:request:{attempt_no}"
                request_hash = hashlib.sha256(request_id.encode()).hexdigest()
                trace.record_request_attempt(
                    service="sparql",
                    request_id=request_id,
                    attempt_no=1,
                    outcome="completed",
                    query_sha256=request_hash,
                )
                attempts.append({
                    "request_id": request_id,
                    "attempt_no": 1,
                    "service": "sparql",
                    "outcome": "completed",
                    "request_sha256": request_hash,
                    "dispatched": True,
                    "retry": False,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "query_bytes": 100,
                    "response_rows": 1,
                    "cost_usd": 0.0,
                })
            trace.emit(
                "terminal_selection",
                input_candidate_ids=["m.answer"],
                selected_ids=["m.answer"],
                emitted_ids=["m.answer"],
                transformations=[],
                serialization_error=None,
                observed_values=[{
                    "value": BindingValue.uri("m.answer").to_dict(),
                    "row_ids": row_ids,
                    "query_ids": [f"{run_id}:output"],
                }],
                emitted_values=[{
                    "value": BindingValue.uri("m.answer").to_dict(),
                    "row_ids": row_ids,
                    "query_ids": [f"{run_id}:output"],
                }],
                completeness={"state": "complete", "source_state": "complete"},
                plan_sha256=PLAN_HASH,
            )
            trace.finish(terminal_status="complete")
            trace_path = run_dir / "traces" / f"{index:03d}.json"
            trace_bytes = _json_bytes(list(trace.events))
            trace_path.write_bytes(trace_bytes)
            ledger = {
                "schema": "cwq50.request-ledger.v1",
                "question_id": question_id,
                "run_id": run_id,
                "attempts": attempts,
            }
            ledger_path = run_dir / "ledgers" / f"{index:03d}.json"
            ledger_bytes = _json_bytes(ledger)
            ledger_path.write_bytes(ledger_bytes)
            records.append({
                "schema": harness.EXECUTION_RECORD_SCHEMA,
                "question_id": question_id,
                "run_id": run_id,
                "plan_sha256": PLAN_HASH,
                "commit_sha": COMMITS[condition],
                "config_sha256": CONFIG_HASHES[condition],
                "paired_config_sha256": hashlib.sha256(self.config_path.read_bytes()).hexdigest(),
                "shared_execution_config_sha256": "9" * 64,
                "completeness": "complete",
                "typed_result_rows": [{
                    "bindings": {
                        "answer": BindingValue.uri("m.answer").to_dict(),
                        "witness": BindingValue.uri("m.witness").to_dict(),
                    },
                    "observed_query_row_ids": row_ids,
                    "logical_atom_sources": logical_sources,
                }],
                "ranked_answer_ids": None,
                "accounting": {
                    "llm_requests": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "sparql_attempts": request_count,
                    "sparql_dispatched": request_count,
                    "retries": 0,
                    "query_bytes": request_count * 100,
                    "physical_response_rows": request_count,
                    "captured_result_rows": 1,
                    "elapsed_ms": 1.0,
                    "cost_usd": 0.0,
                    "request_ledger_path": f"{condition}/ledgers/{index:03d}.json",
                    "request_ledger_sha256": hashlib.sha256(ledger_bytes).hexdigest(),
                },
                "trace_path": f"{condition}/traces/{index:03d}.json",
                "trace_sha256": hashlib.sha256(trace_bytes).hexdigest(),
            })
        record_path = self.root / f"{condition}.jsonl"
        record_path.write_text(
            "".join(json.dumps(record, sort_keys=True) + "\n" for record in records),
            encoding="utf-8",
        )
        return record_path

    def _write_execution_artifacts(self):
        self._write_run("control")
        self._write_run("treatment")

    def _run(self, scores_path=None):
        return harness.run_paired_harness(
            manifest_path=self.manifest_path,
            plan_inputs_path=self.plan_inputs_path,
            plan_set_path=self.plan_set_path,
            config_path=self.config_path,
            control_path=self.control_path,
            treatment_path=self.treatment_path,
            scores_path=scores_path,
            scorer_artifact_path=self.scorer_path if scores_path is not None else None,
            scorer_config_path=self.scorer_config_path if scores_path is not None else None,
        )

    def test_manifest_plan_trace_provenance_accounting_and_scores_pair(self):
        with patch.object(harness, "FROZEN_CWQ50_MANIFEST_SHA256", self.manifest_hash):
            report = self._run(self.scores_path)
        self.assertEqual(report["question_count"], 50)
        self.assertTrue(report["gates"]["all_50_complete_and_equivalent"])
        self.assertEqual(report["gates"]["complete_pair_count"], 50)
        self.assertEqual(report["scoring"]["paired_denominator"], 50)
        self.assertEqual(report["scoring"]["treatment_minus_control"]["macro_f1"], 0.0)
        self.assertEqual(report["accounting"]["control"]["sparql_dispatched"], 150)
        self.assertEqual(report["accounting"]["treatment"]["sparql_dispatched"], 100)
        self.assertEqual(report["cases"][0]["control_observed_query_row_count"], 3)
        self.assertEqual(report["cases"][0]["treatment_observed_query_row_count"], 2)

    def test_manifest_fingerprint_and_gold_free_input_schema_are_mandatory(self):
        with self.assertRaises(harness.FrozenCohortError):
            harness.load_frozen_manifest(self.manifest_path)
        with patch.object(harness, "FROZEN_CWQ50_MANIFEST_SHA256", self.manifest_hash):
            ids = harness.load_frozen_manifest(
                self.manifest_path,
                expected_sha256=self.manifest_hash,
            )
            record = json.loads(self.plan_inputs_path.read_text(encoding="utf-8").splitlines()[0])
            record["gold_answers"] = ["m.hidden"]
            lines = self.plan_inputs_path.read_text(encoding="utf-8").splitlines()
            lines[0] = json.dumps(record, sort_keys=True)
            self.plan_inputs_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            with self.assertRaises(harness.FrozenCohortError):
                harness.validate_plan_inputs(self.plan_inputs_path, ids)

    def test_missing_scorer_output_is_reported_as_a_quality_blocker(self):
        with patch.object(harness, "FROZEN_CWQ50_MANIFEST_SHA256", self.manifest_hash):
            report = self._run()
        self.assertEqual(report["scoring"]["status"], "not_supplied")
        self.assertFalse(report["scoring"]["paired_denominator"])

    def test_result_cannot_reference_an_unobserved_query_row(self):
        lines = self.treatment_path.read_text(encoding="utf-8").splitlines()
        record = json.loads(lines[0])
        record["typed_result_rows"][0]["observed_query_row_ids"][1] = "r-not-in-trace"
        lines[0] = json.dumps(record, sort_keys=True)
        self.treatment_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with patch.object(harness, "FROZEN_CWQ50_MANIFEST_SHA256", self.manifest_hash):
            with self.assertRaises(harness.FrozenCohortError):
                self._run()

    def test_score_bundle_must_bind_to_exact_paired_run_files(self):
        bundle = json.loads(self.scores_path.read_text(encoding="utf-8"))
        bundle["control_records_sha256"] = "0" * 64
        self.scores_path.write_bytes(_json_bytes(bundle))
        with patch.object(harness, "FROZEN_CWQ50_MANIFEST_SHA256", self.manifest_hash):
            with self.assertRaisesRegex(harness.FrozenCohortError, "control inputs"):
                self._run(self.scores_path)

    def test_score_bundle_requires_the_pinned_scorer_files(self):
        self.scorer_path.write_bytes(b"changed scorer\n")
        with patch.object(harness, "FROZEN_CWQ50_MANIFEST_SHA256", self.manifest_hash):
            with self.assertRaisesRegex(harness.FrozenCohortError, "scorer artifact hash"):
                self._run(self.scores_path)

    def test_query_trace_response_counts_must_match_physical_ledger(self):
        run_dir = self.root / "control"
        ledger_path = run_dir / "ledgers" / "001.json"
        ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
        ledger["attempts"][0]["response_rows"] = 2
        ledger_bytes = _json_bytes(ledger)
        ledger_path.write_bytes(ledger_bytes)
        records = self.control_path.read_text(encoding="utf-8").splitlines()
        record = json.loads(records[0])
        record["accounting"]["physical_response_rows"] += 1
        record["accounting"]["request_ledger_sha256"] = hashlib.sha256(ledger_bytes).hexdigest()
        records[0] = json.dumps(record, sort_keys=True)
        self.control_path.write_text("\n".join(records) + "\n", encoding="utf-8")
        with patch.object(harness, "FROZEN_CWQ50_MANIFEST_SHA256", self.manifest_hash):
            with self.assertRaisesRegex(harness.FrozenCohortError, "attempt ledger"):
                self._run()

    def test_missing_trace_fails_closed(self):
        (self.root / "control" / "traces" / "001.json").unlink()
        with patch.object(harness, "FROZEN_CWQ50_MANIFEST_SHA256", self.manifest_hash):
            with self.assertRaisesRegex(harness.FrozenCohortError, "trace"):
                self._run()

    def test_execution_plan_hash_must_match_the_pinned_plan_set(self):
        lines = self.control_path.read_text(encoding="utf-8").splitlines()
        record = json.loads(lines[0])
        record["plan_sha256"] = "0" * 64
        lines[0] = json.dumps(record, sort_keys=True)
        self.control_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with patch.object(harness, "FROZEN_CWQ50_MANIFEST_SHA256", self.manifest_hash):
            with self.assertRaisesRegex(harness.FrozenCohortError, "frozen typed plan"):
                self._run()

    def test_request_ledger_hash_mismatch_fails_closed(self):
        lines = self.control_path.read_text(encoding="utf-8").splitlines()
        record = json.loads(lines[0])
        record["accounting"]["request_ledger_sha256"] = "0" * 64
        lines[0] = json.dumps(record, sort_keys=True)
        self.control_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with patch.object(harness, "FROZEN_CWQ50_MANIFEST_SHA256", self.manifest_hash):
            with self.assertRaisesRegex(harness.FrozenCohortError, "recorded SHA-256"):
                self._run()

    def test_incomplete_pair_cannot_receive_a_50_pair_score(self):
        run_record_lines = self.control_path.read_text(encoding="utf-8").splitlines()
        record = json.loads(run_record_lines[0])
        trace_path = self.root / record["trace_path"]
        trace = json.loads(trace_path.read_text(encoding="utf-8"))
        terminal = next(event for event in trace if event["event_type"] == "terminal_selection")
        terminal["emitted_values"] = []
        terminal["completeness"] = {"state": "partial", "source_state": "partial"}
        trace[-1]["terminal_status"] = "partial"
        trace_bytes = _json_bytes(trace)
        trace_path.write_bytes(trace_bytes)
        record["completeness"] = "partial"
        record["typed_result_rows"] = []
        record["accounting"]["captured_result_rows"] = 0
        record["trace_sha256"] = hashlib.sha256(trace_bytes).hexdigest()
        run_record_lines[0] = json.dumps(record, sort_keys=True)
        self.control_path.write_text("\n".join(run_record_lines) + "\n", encoding="utf-8")
        with patch.object(harness, "FROZEN_CWQ50_MANIFEST_SHA256", self.manifest_hash):
            report = self._run(self.scores_path)
        self.assertEqual(report["gates"]["complete_pair_count"], 49)
        self.assertEqual(report["scoring"]["status"], "blocked_incomplete_pairs")
        self.assertEqual(report["scoring"]["paired_denominator"], 0)

    def test_plan_generation_exposes_only_gold_free_input_and_is_reproducible(self):
        observed_fields = set()

        def synthetic_builder(value: GoldFreePlanInput) -> RelationalPlan:
            observed_fields.update(value.__dataclass_fields__)
            self.assertEqual(value.topic_entity_ids, ("m.topic",))
            self.assertFalse(hasattr(value, "answer"))
            return PLAN

        kwargs = {
            "manifest_path": self.manifest_path,
            "plan_inputs_path": self.plan_inputs_path,
            "builder": synthetic_builder,
            "generator_name": "test.synthetic.builder",
            "generator_commit_sha": "a" * 40,
            "generator_source_sha256": "1" * 64,
            "generator_config_sha256": "2" * 64,
        }
        with patch.object(harness, "FROZEN_CWQ50_MANIFEST_SHA256", self.manifest_hash):
            first = generate_typed_plan_set(**kwargs)
            second = generate_typed_plan_set(**kwargs)
            generated_path = self.root / "generated-plans.jsonl"
            generated_path.write_bytes(first.plan_set_bytes)
            plans, plan_set_hash = harness.validate_plan_set(generated_path, MANIFEST_IDS)
        self.assertEqual(observed_fields, {"question_id", "question_text", "topic_entity_ids"})
        self.assertEqual(first.plan_set_bytes, second.plan_set_bytes)
        self.assertEqual(first.receipt_bytes, second.receipt_bytes)
        self.assertEqual(first.plan_set_sha256, plan_set_hash)
        self.assertEqual(len(plans), 50)

    def test_plan_generation_rejects_gold_bearing_input_before_calling_builder(self):
        lines = self.plan_inputs_path.read_text(encoding="utf-8").splitlines()
        record = json.loads(lines[0])
        record["gold_answers"] = ["m.forbidden"]
        lines[0] = json.dumps(record, sort_keys=True)
        self.plan_inputs_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        builder_calls = []
        with patch.object(harness, "FROZEN_CWQ50_MANIFEST_SHA256", self.manifest_hash):
            with self.assertRaises(harness.FrozenCohortError):
                generate_typed_plan_set(
                    manifest_path=self.manifest_path,
                    plan_inputs_path=self.plan_inputs_path,
                    builder=lambda value: builder_calls.append(value) or PLAN,
                    generator_name="test.synthetic.builder",
                    generator_commit_sha="a" * 40,
                    generator_source_sha256="1" * 64,
                    generator_config_sha256="2" * 64,
                )
        self.assertEqual(builder_calls, [])


if __name__ == "__main__":
    unittest.main()
