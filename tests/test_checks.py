import sqlite3
import tempfile
import unittest
from pathlib import Path

from kitsas2kirja import kitsas
from kitsas2kirja.database import fingerprint, snapshot


class Checks(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE Tili(numero INTEGER PRIMARY KEY);
            CREATE TABLE Tosite(id INTEGER PRIMARY KEY, tila INTEGER);
            CREATE TABLE Vienti(tosite INTEGER,tili INTEGER,debetsnt INTEGER,kreditsnt INTEGER);
            INSERT INTO Tili VALUES (1),(2);
            INSERT INTO Tosite VALUES (1,100),(2,0);
            INSERT INTO Vienti VALUES (1,1,123,NULL),(1,2,NULL,123),(2,1,500,NULL);
        """)

    def test_cents_and_deleted(self):
        result, codes = kitsas.inspect(self.db)
        self.assertEqual(codes, {"1", "2"})
        self.assertEqual((result["debet_snt"], result["poistetut"]), (123, 1))

    def test_voucher_balance(self):
        self.db.execute("UPDATE Vienti SET kreditsnt=122 WHERE tili=2")
        with self.assertRaises(ValueError):
            kitsas.inspect(self.db)

    def test_unknown_status(self):
        self.db.execute("UPDATE Tosite SET tila=42")
        with self.assertRaises(ValueError):
            kitsas.inspect(self.db)

    def test_fingerprint_detects_schema_change(self):
        before = fingerprint(self.db)
        self.db.execute("ALTER TABLE Tili ADD COLUMN extra TEXT")
        self.assertNotEqual(before, fingerprint(self.db))

    def test_closed_copy(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "demo #1.kitsas"
            target = sqlite3.connect(path)
            self.db.backup(target)
            target.close()
            original = path.read_bytes()
            with snapshot(path) as db:
                kitsas.inspect(db)
                with self.assertRaises(sqlite3.OperationalError):
                    db.execute("DELETE FROM Tili")
            self.assertEqual(original, path.read_bytes())
            Path(str(path)+"-wal").touch()
            with self.assertRaises(ValueError), snapshot(path):
                pass
