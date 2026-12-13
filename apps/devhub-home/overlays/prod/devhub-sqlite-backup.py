#!/usr/bin/env python3
"""Create, upload, and verify standalone DevHub SQLite snapshots."""

import argparse
import base64
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
from uuid import uuid4


TABLES = (
    "tasks",
    "messages",
    "notes",
    "publications",
    "workshop_threads",
    "workshop_messages",
    "worktable_items",
)


def checksums(path):
    sha256 = hashlib.sha256()
    md5 = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha256.update(chunk)
            md5.update(chunk)
    return sha256.hexdigest(), base64.b64encode(md5.digest()).decode("ascii")


def inspect_snapshot(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise RuntimeError("SQLite integrity check failed")
        counts = {
            table: db.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
            for table in TABLES
        }
    sha256, md5 = checksums(path)
    return {"sha256": sha256, "md5": md5, "counts": counts}


def snapshot(source, target):
    source_uri = source.resolve().as_uri() + "?mode=ro"
    # Immutable mode here would ignore any live WAL writes.
    with closing(sqlite3.connect(source_uri, uri=True, timeout=10)) as live:
        live.execute("PRAGMA query_only=ON")
        with target.open("xb"):
            pass
        with closing(sqlite3.connect(target)) as copy:
            live.backup(copy, pages=256, sleep=0.1)
            if copy.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                raise RuntimeError("snapshot requires a sidecar")
    report = inspect_snapshot(target)
    with target.with_suffix(".json").open("x") as stream:
        json.dump(report, stream)


def upload(target, bucket, config_path):
    import oci

    report = json.loads(target.with_suffix(".json").read_text())
    if checksums(target) != (report["sha256"], report["md5"]):
        raise RuntimeError("snapshot changed after validation")

    config = oci.config.from_file(str(config_path))
    client = oci.object_storage.ObjectStorageClient(config, timeout=(10, 120))
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    object_name = f"tasks/{stamp}-{uuid4().hex}.sqlite3"
    with target.open("rb") as body:
        client.put_object(
            config["namespace"],
            bucket,
            object_name,
            body,
            content_length=target.stat().st_size,
            content_type="application/vnd.sqlite3",
            content_md5=report["md5"],
            if_none_match="*",
            opc_meta={
                "sha256": report["sha256"],
                "counts": json.dumps(report["counts"], separators=(",", ":")),
            },
            retry_strategy=oci.retry.NoneRetryStrategy(),
        )
    print(json.dumps({"object": object_name, "sha256": report["sha256"], "counts": report["counts"]}))


def verify(target, expected_path):
    expected = json.loads(expected_path.read_text())
    report = inspect_snapshot(target)
    if report["sha256"] != expected["sha256"] or report["counts"] != expected["counts"]:
        raise RuntimeError("restored snapshot does not match")
    print(json.dumps({"integrity_check": "ok", "sha256": report["sha256"], "counts": report["counts"]}))


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    create = commands.add_parser("snapshot")
    create.add_argument("source", type=Path)
    create.add_argument("target", type=Path)

    push = commands.add_parser("upload")
    push.add_argument("target", type=Path)
    push.add_argument("bucket")
    push.add_argument("config", type=Path)

    restore = commands.add_parser("verify")
    restore.add_argument("target", type=Path)
    restore.add_argument("expected", type=Path)
    args = parser.parse_args()

    try:
        if args.command == "snapshot":
            snapshot(args.source, args.target)
        elif args.command == "upload":
            upload(args.target, args.bucket, args.config)
        else:
            verify(args.target, args.expected)
    except Exception as error:
        # SDK and SQLite exceptions can include credentials or record data.
        status = getattr(error, "status", None)
        http_status = f" (HTTP {status})" if isinstance(status, int) else ""
        print(f"{args.command} failed: {type(error).__name__}{http_status}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
