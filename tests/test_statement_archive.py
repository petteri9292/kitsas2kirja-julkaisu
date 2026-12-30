import hashlib
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from fixture_books import _pdf, create_book
from kitsas2kirja.convert import convert
from kitsas2kirja.database import snapshot
from kitsas2kirja.kitsas_reader import source_snapshot
from reader_checks import verify


class StatementArchive(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = create_book(Path(temp.name), "kotimaa")
        self.documents = [("TP_2024-12-31", "application/pdf", _pdf()),
                          ("TPTEKSTI_2024-12-31", "text/plain", b"@tase/PMA@")]
        with closing(sqlite3.connect(self.path)) as db, db:
            for role, mime, body in self.documents:
                db.execute("INSERT INTO Liite(tosite,roolinimi,tyyppi,sha,data) VALUES(0,?,?,?,?)",
                           (role, mime, hashlib.sha256(body).hexdigest().encode(), body))

    def test_only_source_allows_archive(self):
        with self.assertRaisesRegex(ValueError, "Viiteavain"), snapshot(self.path):
            pass
        with source_snapshot(self.path) as db:
            self.assertEqual(verify(db)["liitteet"], 4)

    def test_other_errors_remain_fatal(self):
        for change in (
                "UPDATE Liite SET roolinimi='TP_2024-12-30' WHERE tyyppi='text/plain'",
                "UPDATE Liite SET roolinimi='TPTEKSTI_2023-12-31' WHERE tyyppi='text/plain'",
                "UPDATE Liite SET tyyppi='image/png' WHERE tosite=0",
                "UPDATE Liite SET roolinimi=NULL WHERE tosite=0",
                "UPDATE Liite SET tosite=8888 WHERE tosite=0",
                "UPDATE Vienti SET tosite=0 WHERE id=1",
                "UPDATE Liite SET data=x'ff' WHERE tosite=0"):
            with self.subTest(change=change):
                copy = self.path.with_name("invalid.kitsas")
                copy.write_bytes(self.path.read_bytes())
                with closing(sqlite3.connect(copy)) as db, db:
                    db.execute(change)
                with self.assertRaises(ValueError), source_snapshot(copy) as db:
                    verify(db)

    @unittest.skipUnless(os.environ.get("KIRJA_CLI"), "Set KIRJA_CLI")
    def test_archive_has_no_effect_on_vouchers_or_receipts(self):
        original = self.path.read_bytes()
        dest = self.path.with_suffix(".kirja")
        report = convert(self.path, dest)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(report["archive_files"], len(self.documents))
        self.assertEqual(report["audit"]["archive_files"], len(self.documents))
        self.assertEqual(report["skipped_receipts"], 0)
        with closing(sqlite3.connect(dest.as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM vouchers").fetchone()[0], 11)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM voucher_receipts").fetchone()[0], 2)
