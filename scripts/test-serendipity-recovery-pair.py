"""Exercise pair staging and restore verification only on synthetic SQLite files."""

from contextlib import closing
from pathlib import Path
import runpy
import shutil
import sqlite3
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
PAIR = runpy.run_path(str(ROOT / "apps/devhub-home/prepare/serendipity/mtls/recovery-pair.py"))
MAIN, LEDGER = PAIR["MAIN"], PAIR["LEDGER"]


class RecoveryPair(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / "source"
        self.source.mkdir()
        self.out = self.root / "pair"
        self.writers = {}
        for name, schema in PAIR["SCHEMA"].items():
            db = sqlite3.connect(self.source / name)
            self.addCleanup(db.close)
            self.writers[name] = db
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA wal_autocheckpoint=0")
            for table, columns in schema.items():
                db.execute(f"CREATE TABLE {table} ({', '.join(columns or ('id',))})")
            db.commit()
        self.writers[MAIN].execute("INSERT INTO tasks VALUES (7)")
        self.writers[MAIN].commit()
        self.writers[LEDGER].execute("INSERT INTO serendipity_monthly_spend VALUES (1, 200, 'pending', 100, 1)")
        self.writers[LEDGER].commit()

    def stage(self):
        return PAIR["stage"](self.source, self.out, writers_stopped=True)

    def test_wal_and_outstanding_reservations_survive_isolated_restore(self):
        for name in (MAIN, LEDGER):
            self.assertGreater((self.source / (name + "-wal")).stat().st_size, 0)
        approved = self.stage()
        restore = self.root / "restore"
        shutil.copytree(self.out, restore)
        PAIR["verify"](restore, approved)
        with closing(sqlite3.connect(restore / MAIN)) as db:
            self.assertEqual(db.execute("SELECT * FROM tasks").fetchall(), [(7,)])
        with closing(sqlite3.connect(restore / LEDGER)) as db:
            self.assertEqual(db.execute("SELECT * FROM serendipity_monthly_spend").fetchall(),
                             [(1, 200, "pending", 100, 1)])

    def test_valid_but_swapped_ledger_and_partial_copy_fail(self):
        approved = self.stage()
        rival = self.root / "other"
        ledger = self.writers[LEDGER]
        ledger.execute("UPDATE serendipity_monthly_spend SET chargedNanos=1")
        ledger.commit()
        alternate = PAIR["stage"](self.source, rival, writers_stopped=True)
        with self.assertRaises(ValueError):
            PAIR["verify"](rival, approved)
        self.assertNotEqual(alternate, approved)
        shutil.copyfile(rival / LEDGER, self.out / LEDGER)
        with self.assertRaises(ValueError):
            PAIR["verify"](self.out, approved)
        (self.out / LEDGER).unlink()
        with self.assertRaises(ValueError):
            PAIR["verify"](self.out, approved)

    def test_requires_quiescence_and_never_replaces_existing_pair(self):
        with self.assertRaises(ValueError):
            PAIR["stage"](self.source, self.out, writers_stopped=False)
        self.assertFalse(self.out.exists())
        approved = self.stage()
        with self.assertRaises(FileExistsError):
            self.stage()
        PAIR["verify"](self.out, approved)

    def test_missing_ledger_schema_cannot_publish_completion_marker(self):
        ledger = self.writers[LEDGER]
        ledger.execute("DROP TABLE serendipity_ledger_activation")
        ledger.commit()
        with self.assertRaises(ValueError):
            self.stage()
        self.assertFalse((self.out / PAIR["MANIFEST"]).exists())


if __name__ == "__main__":
    unittest.main()
