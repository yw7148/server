#!/usr/bin/env python3
"""Stage or verify a quiesced DevHub SQLite pair without installing a restore."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import sys
import time


MAIN = "tasks.sqlite3"
LEDGER = MAIN + ".serendipity.sqlite3"
MANIFEST = "pair.json"
SCHEMA = {
    MAIN: {
        "tasks": (), "messages": (), "notes": (), "publications": (),
        "workshop_threads": (), "workshop_messages": (), "worktable_items": (),
    },
    LEDGER: {
        "serendipity_ledger_activation": ("monthStart", "ledgerId", "approval", "startsAt", "endsAt",
                                         "verifiedNanos", "settledNanos"),
        "serendipity_monthly_spend": ("monthStart", "chargedNanos", "pending", "pendingNanos", "fenced"),
        "serendipity_attempts": ("leaseUntil",),
        "serendipity_dispatches": ("generation", "sentAt", "scope", "browser", "ip"),
        "serendipity_results": (), "serendipity_waiters": (), "serendipity_requests": (),
    },
}


def require(condition):
    if not condition:
        raise ValueError("invalid recovery pair")


def regular(path):
    require(not path.is_symlink() and path.is_file() and path.stat().st_size > 0)


def digest(path):
    result = sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def snapshot(source, target, deadline):
    regular(source)

    def progress(_status, _remaining, _total):
        if time.monotonic() >= deadline:
            raise TimeoutError

    # A normal read-only SQLite connection includes committed WAL pages.
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=3)) as original:
        with target.open("xb"):
            pass
        with closing(sqlite3.connect(target)) as copy:
            original.backup(copy, pages=256, progress=progress, sleep=0.1)
            require(copy.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",))
    progress(None, None, None)
    # Some SQLite builds leave an orphan shared-memory file after switching the
    # private copy to DELETE. Only remove it from the closed destination.
    for suffix in ("-wal", "-journal"):
        sidecar = target.with_name(target.name + suffix)
        require(not sidecar.exists() and not sidecar.is_symlink())
    target.with_name(target.name + "-shm").unlink(missing_ok=True)


def inspect(folder):
    files = {}
    for name, tables in SCHEMA.items():
        path = folder / name
        regular(path)
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = path.with_name(name + suffix)
            require(not sidecar.exists() and not sidecar.is_symlink())
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            require(db.execute("PRAGMA integrity_check").fetchone() == ("ok",))
            for table, wanted in tables.items():
                found = {row[1] for row in db.execute(f"PRAGMA table_info('{table}')")}
                require(found and set(wanted) <= found)
        files[name] = digest(path)
    return {"format": 1, "sha256": files}


def stage(source, target, writers_stopped):
    require(writers_stopped)
    source = source.resolve(strict=True)
    target = target.parent.resolve(strict=True) / target.name
    require(source.is_dir() and source != target and source not in target.parents)
    for name in SCHEMA:
        regular(source / name)
    require(not (source / MAIN).samefile(source / LEDGER))
    target.mkdir(mode=0o700)
    deadline = time.monotonic() + 120
    for name in SCHEMA:
        snapshot(source / name, target / name, deadline)
    manifest = json.dumps(inspect(target), sort_keys=True, separators=(",", ":")).encode()
    # An interrupted or partial pair cannot pass verification without this marker.
    with (target / MANIFEST).open("xb") as stream:
        stream.write(manifest)
    return sha256(manifest).hexdigest()


def verify(folder, expected):
    folder = folder.resolve(strict=True)
    marker = folder / MANIFEST
    regular(marker)
    manifest = marker.read_bytes()
    require(sha256(manifest).hexdigest() == expected)
    require(json.loads(manifest) == inspect(folder))


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    create = sub.add_parser("stage")
    create.add_argument("source", type=Path)
    create.add_argument("target", type=Path)
    create.add_argument("--writers-stopped", action="store_true")
    check = sub.add_parser("verify")
    check.add_argument("folder", type=Path)
    check.add_argument("approved_manifest_sha256")
    args = parser.parse_args()
    try:
        if args.action == "stage":
            print(stage(args.source, args.target, args.writers_stopped))
        else:
            verify(args.folder, args.approved_manifest_sha256)
            print("Snapshot pair verified; reconcile the ledger before enabling spending")
    except (OSError, sqlite3.Error, ValueError):
        print("Snapshot pair could not be verified", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
