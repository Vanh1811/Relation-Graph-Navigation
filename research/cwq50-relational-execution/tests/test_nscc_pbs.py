from __future__ import annotations

import unittest

from evaluation.nscc_pbs import (
    FREEBASE_GRAPH_IRI,
    NsccPbsEvidenceError,
    parse_qstat_f,
    runtime_binding_sha256,
    validate_dataset_manifest,
)


QSTAT = """Job Id: 26423883.pbs101
    job_state = R
    exec_host = x1002c1s4b0n0/0*16
    Resource_List.select = 1:ncpus=16:mem=256gb
    Resource_List.walltime = 120:00:00
    resources_used.walltime = 00:03:11
    Variable_List = PBS_O_HOME=/home/users/ntu/anh010
"""


class NsccPbsEvidenceTests(unittest.TestCase):
    def test_parses_allowlisted_running_job_fields_and_discards_environment(self):
        evidence = parse_qstat_f(
            QSTAT,
            expected_job_id="26423883.pbs101",
            observed_at_utc="2026-12-07T10:00:00+00:00",
        )
        evidence.require_active_route(
            job_id="26423883.pbs101",
            compute_host="x1002c1s4b0n0",
            minimum_cpus=16,
            minimum_memory_bytes=256 * 1024**3,
        )
        record = evidence.to_dict()
        self.assertEqual(record["state"], "R")
        self.assertEqual(record["allocated_cpus"], 16)
        self.assertEqual(record["allocated_memory_bytes"], 256 * 1024**3)
        self.assertNotIn("Variable_List", record)
        self.assertNotIn("PBS_O_HOME", str(record))
        self.assertEqual(len(record["raw_qstat_sha256"]), 64)

    def test_rejects_finished_or_reallocated_job(self):
        finished = QSTAT.replace("job_state = R", "job_state = F")
        evidence = parse_qstat_f(finished, expected_job_id="26423883.pbs101")
        with self.assertRaisesRegex(NsccPbsEvidenceError, "PBS_JOB_NOT_RUNNING"):
            evidence.require_active_route(job_id="26423883.pbs101", compute_host="x1002c1s4b0n0")
        reallocated = QSTAT.replace("x1002c1s4b0n0", "x1009c9s1b2n0")
        evidence = parse_qstat_f(reallocated, expected_job_id="26423883.pbs101")
        with self.assertRaisesRegex(NsccPbsEvidenceError, "PBS_JOB_NOT_RUNNING"):
            evidence.require_active_route(job_id="26423883.pbs101", compute_host="x1002c1s4b0n0")

    def test_rejects_job_id_mismatch_and_multinode_route(self):
        with self.assertRaisesRegex(NsccPbsEvidenceError, "PBS_JOB_ID_MISMATCH"):
            parse_qstat_f(QSTAT, expected_job_id="other.pbs101")
        multinode = QSTAT.replace("x1002c1s4b0n0/0*16", "x1002c1s4b0n0/0*8+x1003c1s4b0n0/0*8")
        with self.assertRaisesRegex(NsccPbsEvidenceError, "MULTINODE"):
            parse_qstat_f(multinode, expected_job_id="26423883.pbs101")

    def test_dataset_manifest_hashes_self_hosted_files_and_marks_live_consistency(self):
        manifest = {
            "schema": "nscc.virtuoso-dataset-manifest.v1",
            "job_id": "26423883.pbs101",
            "compute_host": "x1002c1s4b0n0",
            "graph_iri": FREEBASE_GRAPH_IRI,
            "db_root": "/scratch/workshop/anh010/freebase/virtuoso_extract/virtuoso_db",
            "source_archive": {
                "path": "/scratch/workshop/anh010/freebase/virtuoso_db.zip",
                "size_bytes": 55_000_000_000,
                "sha256": "a" * 64,
            },
            "virtuoso_version": "07.20.3229-pthreads",
            "launcher_path": "/scratch/workshop/anh010/freebase/run_virtuoso_foreground.pbs",
            "launcher_sha256": "b" * 64,
            "virtuoso_script_path": "/home/users/ntu/anh010/freebase/virtuoso.py",
            "virtuoso_script_sha256": "c" * 64,
            "virtuoso_config_path": "/scratch/workshop/anh010/freebase/virtuoso_extract/virtuoso_db/virtuoso.ini",
            "virtuoso_config_sha256": "d" * 64,
            "extraction_log_path": "/scratch/workshop/anh010/freebase/extract.log",
            "extraction_log_sha256": "e" * 64,
            "database_files": [{
                "path": "/scratch/workshop/anh010/freebase/virtuoso_extract/virtuoso_db/virtuoso.db",
                "size_bytes": 10,
                "sha256": "f" * 64,
            }],
            "database_consistency": "live_non_atomic_hash",
            "captured_at_utc": "2026-12-07T10:00:00+00:00",
        }
        parsed, digest = validate_dataset_manifest(
            manifest,
            expected_job_id="26423883.pbs101",
            expected_compute_host="x1002c1s4b0n0",
        )
        self.assertEqual(parsed["database_consistency"], "live_non_atomic_hash")
        self.assertEqual(len(digest), 64)
        with self.assertRaisesRegex(NsccPbsEvidenceError, "RUNTIME_BINDING"):
            validate_dataset_manifest(
                manifest,
                expected_job_id="26423883.pbs101",
                expected_compute_host="x1002c1s4b0n1",
            )

    def test_runtime_binding_changes_with_job_host_dataset_or_tunnel(self):
        base = runtime_binding_sha256(
            job_id="26423883.pbs101",
            compute_host="x1002c1s4b0n0",
            endpoint="http://x1002c1s4b0n0:8890/sparql",
            graph_iri=FREEBASE_GRAPH_IRI,
            dataset_manifest_sha256="a" * 64,
            tunnel_binding_sha256="b" * 64,
        )
        moved = runtime_binding_sha256(
            job_id="26423883.pbs101",
            compute_host="x1002c1s4b0n1",
            endpoint="http://x1002c1s4b0n1:8890/sparql",
            graph_iri=FREEBASE_GRAPH_IRI,
            dataset_manifest_sha256="a" * 64,
            tunnel_binding_sha256="b" * 64,
        )
        self.assertNotEqual(base, moved)


if __name__ == "__main__":
    unittest.main()
