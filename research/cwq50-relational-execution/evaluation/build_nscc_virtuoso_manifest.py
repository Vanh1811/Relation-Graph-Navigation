"""Create a read-only provenance manifest for the existing PBS-hosted Virtuoso files.

Run only on an allocated compute node, never on a login node. Hashing a live DB
is expensive and non-atomic; mark that limitation explicitly. This utility does
not start/stop Virtuoso, change files, query SPARQL, or claim an upstream release.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
import socket
import sys
from typing import Any


GRAPH_IRI = "http://freebase.com"


def _file_record(path_value: str, *, root: Path | None = None) -> dict[str, Any]:
    path = Path(path_value)
    if not path.is_absolute():
        raise ValueError("all manifest input paths must be absolute")
    info = path.lstat()
    if path.is_symlink() or not stat.S_ISREG(info.st_mode):
        raise ValueError(f"manifest input is not a regular non-symlink file: {path}")
    if root is not None:
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise ValueError("database file must be inside the declared database root") from exc
    digest = hashlib.sha256()
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            raise ValueError(f"manifest input changed while opening: {path}")
        while True:
            block = os.read(fd, 4 * 1024 * 1024)
            if not block:
                break
            digest.update(block)
    finally:
        os.close(fd)
    return {"path": str(path), "size_bytes": opened.st_size, "sha256": digest.hexdigest()}


def build_manifest(args: argparse.Namespace) -> dict[str, Any]:
    if args.graph_iri != GRAPH_IRI:
        raise ValueError("the Q03 manifest graph must be http://freebase.com")
    if args.consistency not in {"quiescent_hash", "live_non_atomic_hash"}:
        raise ValueError("consistency must be quiescent_hash or live_non_atomic_hash")
    if args.consistency == "live_non_atomic_hash" and not args.accept_live_non_atomic:
        raise ValueError("live database hashing requires --accept-live-non-atomic")
    db_root = Path(args.db_root)
    if not db_root.is_absolute() or not db_root.is_dir() or db_root.is_symlink():
        raise ValueError("db_root must be an absolute existing directory, not a symlink")
    db_root = db_root.absolute()
    files = [_file_record(item, root=db_root) for item in args.database_file]
    if len({item["path"] for item in files}) != len(files):
        raise ValueError("database-file list contains duplicates")
    names = {Path(item["path"]).name for item in files}
    if not {"virtuoso.db", "virtuoso.ini"}.issubset(names):
        raise ValueError("database-file list must include virtuoso.db and virtuoso.ini")
    archive = _file_record(args.source_archive)
    launcher = _file_record(args.launcher)
    script = _file_record(args.virtuoso_script)
    config = _file_record(args.virtuoso_config)
    extraction_log = _file_record(args.extraction_log)
    document = {
        "schema": "nscc.virtuoso-dataset-manifest.v1",
        "job_id": args.job_id,
        "compute_host": args.compute_host,
        "graph_iri": args.graph_iri,
        "db_root": str(db_root),
        "source_archive": archive,
        "launcher_path": launcher["path"],
        "launcher_sha256": launcher["sha256"],
        "virtuoso_script_path": script["path"],
        "virtuoso_script_sha256": script["sha256"],
        "virtuoso_config_path": config["path"],
        "virtuoso_config_sha256": config["sha256"],
        "extraction_log_path": extraction_log["path"],
        "extraction_log_sha256": extraction_log["sha256"],
        "virtuoso_version": args.virtuoso_version,
        "database_files": sorted(files, key=lambda item: item["path"]),
        "database_consistency": args.consistency,
        "captured_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    return document


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--compute-host", required=True)
    parser.add_argument("--graph-iri", default=GRAPH_IRI)
    parser.add_argument("--db-root", required=True)
    parser.add_argument("--source-archive", required=True)
    parser.add_argument("--launcher", required=True, help="the actual PBS script used by this running service")
    parser.add_argument("--virtuoso-script", required=True)
    parser.add_argument("--virtuoso-config", required=True)
    parser.add_argument("--extraction-log", required=True)
    parser.add_argument("--virtuoso-version", required=True)
    parser.add_argument("--database-file", action="append", required=True)
    parser.add_argument("--consistency", choices=("quiescent_hash", "live_non_atomic_hash"), required=True)
    parser.add_argument("--accept-live-non-atomic", action="store_true")
    parser.add_argument("--out", required=True, help="new manifest file; existing files are never overwritten")
    args = parser.parse_args(argv)
    try:
        actual_job = os.environ.get("PBS_JOBID")
        actual_host = socket.gethostname().split(".", 1)[0]
        if actual_job != args.job_id or actual_host != args.compute_host:
            raise ValueError("run on the allocated compute node with matching PBS_JOBID and hostname")
        manifest = build_manifest(args)
        output = Path(args.out)
        if not output.is_absolute() or output.is_symlink():
            raise ValueError("--out must be an absolute non-symlink path")
        parent_info = output.parent.lstat()
        if output.parent.is_symlink() or not stat.S_ISDIR(parent_info.st_mode) or parent_info.st_mode & 0o002:
            raise ValueError("--out parent must be an existing non-world-writable directory")
        payload = (json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(output, flags, 0o600)
        try:
            with os.fdopen(fd, "wb", closefd=True) as target:
                target.write(payload)
                target.flush()
                os.fsync(target.fileno())
        except Exception:
            output.unlink(missing_ok=True)
            raise
        print(json.dumps({"manifest_path": str(output), "manifest_file_sha256": hashlib.sha256(payload).hexdigest(), "files_hashed": len(manifest["database_files"]) + 5, "consistency": manifest["database_consistency"]}, sort_keys=True))
        return 0
    except (OSError, ValueError) as exc:
        print(f"manifest not written: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
