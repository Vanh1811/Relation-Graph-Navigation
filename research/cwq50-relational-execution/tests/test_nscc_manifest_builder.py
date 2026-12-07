from __future__ import annotations

import tempfile
import unittest
from argparse import Namespace
from pathlib import Path

from evaluation.build_nscc_virtuoso_manifest import build_manifest
from evaluation.nscc_pbs import validate_dataset_manifest


class NsccManifestBuilderTests(unittest.TestCase):
    def test_collects_file_hashes_and_explicit_live_consistency(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            db = base / "db"
            db.mkdir()
            paths = {
                "archive": base / "virtuoso_db.zip",
                "launcher": base / "run_virtuoso_foreground.pbs",
                "script": base / "virtuoso.py",
                "config": db / "virtuoso.ini",
                "extract": base / "extract.log",
                "store": db / "virtuoso.db",
            }
            for name, path in paths.items():
                path.write_bytes(f"fixture:{name}".encode())
            args = Namespace(
                graph_iri="http://freebase.com",
                consistency="live_non_atomic_hash",
                accept_live_non_atomic=True,
                db_root=str(db),
                database_file=[str(paths["store"]), str(paths["config"])],
                source_archive=str(paths["archive"]),
                launcher=str(paths["launcher"]),
                virtuoso_script=str(paths["script"]),
                virtuoso_config=str(paths["config"]),
                extraction_log=str(paths["extract"]),
                virtuoso_version="mock-version",
                job_id="26423883.pbs101",
                compute_host="x1002c1s4b0n0",
            )
            manifest = build_manifest(args)
            self.assertEqual(manifest["database_consistency"], "live_non_atomic_hash")
            self.assertEqual(manifest["launcher_path"], str(paths["launcher"]))
            self.assertEqual({Path(x["path"]).name for x in manifest["database_files"]}, {"virtuoso.db", "virtuoso.ini"})
            self.assertEqual(len(manifest["source_archive"]["sha256"]), 64)
            parsed, digest = validate_dataset_manifest(
                manifest,
                expected_job_id="26423883.pbs101",
                expected_compute_host="x1002c1s4b0n0",
            )
            self.assertEqual(parsed["schema"], "nscc.virtuoso-dataset-manifest.v1")
            self.assertEqual(len(digest), 64)

    def test_refuses_live_hash_without_explicit_limitation_acceptance(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            db = base / "db"
            db.mkdir()
            args = Namespace(
                graph_iri="http://freebase.com",
                consistency="live_non_atomic_hash",
                accept_live_non_atomic=False,
                db_root=str(db),
            )
            with self.assertRaisesRegex(ValueError, "--accept-live-non-atomic"):
                build_manifest(args)


if __name__ == "__main__":
    unittest.main()
