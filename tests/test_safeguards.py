import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fixture_books import create_book
from kitsas2kirja.convert import convert
from kitsas2kirja.reconcile import check_statement_lines
from kitsas2kirja.target import Ledger


class Safeguards(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = create_book(self.root, "kotimaa")
        self.output = self.root / "tulos.kirja"

    def test_existing_file_preserved(self):
        for suffix in [".kirja", ".kirja-shm", ".kirja-journal", ".kirja-wal"]:
            existing = self.output.with_suffix(suffix)
            existing.write_bytes(b"old")
            with self.assertRaises(FileExistsError):
                convert(self.source, self.output)
            self.assertEqual(existing.read_bytes(), b"old")
            existing.unlink()

    def test_wal_data_must_not_be_ignored(self):
        wal = Path(str(self.source) + "-wal")
        wal.write_bytes(b"non-empty")
        with self.assertRaisesRegex(ValueError, "tapahtumaloki"):
            convert(self.source, self.output)
        self.assertEqual(wal.read_bytes(), b"non-empty")

    def test_settled_totals_can_hide_changes(self):
        empty = dict(lines=[])
        pnl = dict(operating_sections=[empty], financial_section=empty, tax_section=empty)
        bs = dict(asset_sections=[empty], equity_and_liability_sections=[empty])
        with self.assertRaisesRegex(ValueError, "tilirivit"):
            check_statement_lines(pnl, bs, {"1910": 1, "1920": -1}, 0)

    @unittest.skipUnless(os.getenv("KIRJA_CLI"), "Set KIRJA_CLI")
    def test_source_groups_and_non_posted_status(self):
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("""INSERT INTO Tili(numero,tyyppi,json)
                          VALUES (1881,'A','{"nimi":{"fi":"Arvopaperit"}}')""")
            db.execute("UPDATE Vienti SET tili=1881 WHERE tili=8560")
            db.execute("UPDATE Tosite SET tila=50 WHERE tila=0")
            db.execute("UPDATE Tosite SET tila=110 WHERE tyyppi=200 AND tila=100")
        r = convert(self.source, self.output)
        self.assertEqual(r["source"]["muut_kirjaamattomat"], 1)
        self.assertEqual(r["source"]["tositteet"], 11)
        self.assertEqual(r["years"][0]["groups"]["Rahoitusarvopaperit"], 1)
        self.assertIn("1881", r["group_differences"])

    @unittest.skipUnless(os.getenv("KIRJA_CLI"), "Set KIRJA_CLI")
    def test_cent_discrepancy_aborts_publication(self):
        original = Ledger.report

        def alter(ledger, fy, name, *args, **kwargs):
            report = original(ledger, fy, name, *args, **kwargs)
            if name == "alv":
                report["net_vat_payable"] = "34.22"
            return report

        with patch.object(Ledger, "report", alter), self.assertRaisesRegex(ValueError, "ALV"):
            convert(self.source, self.output)
        self.assertFalse(self.output.exists())
        self.assertFalse(self.output.with_suffix(".tarkistus.html").exists())

    @unittest.skipUnless(os.getenv("KIRJA_CLI"), "Set KIRJA_CLI")
    def test_bad_line_date_is_rejected(self):
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("UPDATE Vienti SET pvm='2024-01-03' WHERE id=1")
        with self.assertRaisesRegex(ValueError, "päivä"):
            convert(self.source, self.output)
        self.assertFalse(self.output.exists())
