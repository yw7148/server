import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest


SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "apps/devhub-home/overlays/prod/devhub-sqlite-backup.py"
)
COUNTS = {
    "tasks": 1,
    "messages": 2,
    "notes": 3,
    "publications": 4,
    "workshop_threads": 5,
    "workshop_messages": 6,
    "worktable_items": 7,
}


class BackupTest(unittest.TestCase):
    def test_committed_wal_and_isolated_restore(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "live.sqlite3"
            snapshot = Path(directory) / "backup.sqlite3"
            restored = Path(directory) / "restored.sqlite3"

            with sqlite3.connect(source) as writer:
                self.assertEqual(writer.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
                writer.execute("PRAGMA wal_autocheckpoint=0")
                for table, count in COUNTS.items():
                    writer.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)")
                    writer.executemany(f"INSERT INTO {table} VALUES (?)", [(i,) for i in range(count)])
                writer.commit()
                writer.execute("INSERT INTO notes VALUES (99)")
                self.assertGreater(source.with_suffix(".sqlite3-wal").stat().st_size, 0)

                with sqlite3.connect(source.as_uri() + "?immutable=1", uri=True) as main_file:
                    self.assertIsNone(main_file.execute(
                        "SELECT name FROM sqlite_master WHERE name='notes'"
                    ).fetchone())

                subprocess.run([sys.executable, SCRIPT, "snapshot", source, snapshot], check=True)
                self.assertTrue(writer.in_transaction)
                self.assertEqual(writer.execute("SELECT count(*) FROM notes").fetchone(), (4,))
                writer.rollback()

            expected = snapshot.with_suffix(".json")
            shutil.copyfile(snapshot, restored)
            result = subprocess.check_output(
                [sys.executable, SCRIPT, "verify", restored, expected], text=True
            )
            report = json.loads(result)
            self.assertEqual(report["integrity_check"], "ok")
            self.assertEqual(report["counts"], COUNTS)

            with sqlite3.connect(restored) as copy:
                copy.execute("INSERT INTO notes VALUES (99)")
            result = subprocess.run(
                [sys.executable, SCRIPT, "verify", restored, expected],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
