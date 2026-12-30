"""Failures that a balance-only or count-only comparison would miss."""
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from fixture_books import create_book
from kitsas2kirja import audit
from kitsas2kirja.convert import build, convert
from kitsas2kirja.preflight import inspect_source
from kitsas2kirja.target import Ledger, cents, local_windows_cli


class Validation(unittest.TestCase):
    def test_exact_cents(self):
        self.assertEqual(cents("-123.4500"), -12345)
        self.assertEqual(cents(Decimal("0.01")), 1)
        self.assertEqual(cents("9999999999999999999999999999.99"), 10**30-1)
        for value in (None, True, 0.1, "1.001", "0.010000000000000000000000000001",
                      "NaN", "inf", "1e2", "1,23", "++12", "1.23x"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                cents(value)

    def test_untrusted_tools(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "kirja.exe"
            path.write_bytes(b"not an executable")
            with self.assertRaisesRegex(ValueError, "tarkistussumma"):
                local_windows_cli(path)
        with patch("kitsas2kirja.target.executable"), patch.object(Ledger, "run", return_value="kirja 9.9"):
            with self.assertRaisesRegex(ValueError, "versio"):
                Ledger(Path("unused"))

    def test_source_guards(self):
        with tempfile.TemporaryDirectory() as folder:
            source = create_book(Path(folder), "jatkuvuus")
            with closing(sqlite3.connect(source)) as db:
                for sql, message in (
                    ("UPDATE Tosite SET tyyppi=9010,pvm='2023-12-31' WHERE id=2", "Useita"),
                    ("UPDATE Tosite SET tyyppi=9010 WHERE id=2", "avaus"),
                    ("UPDATE Asetus SET arvo='2023-12-30' WHERE avain='TilinavausPvm'", "päivä"),
                    ("UPDATE Tosite SET tyyppi=300 WHERE tyyppi=9010", "puuttuu"),
                    ("UPDATE Vienti SET rivi=NULL WHERE id=1", "rivinumero"),
                    ("UPDATE Vienti SET rivi=1 WHERE tosite=1", "rivinumerot"),
                ):
                    with self.subTest(sql=sql):
                        db.execute(sql)
                        with self.assertRaisesRegex(ValueError, message):
                            inspect_source(db)
                        db.rollback()
                db.execute("UPDATE Asetus SET arvo='99' WHERE avain='KpVersio'")
                with self.assertRaisesRegex(ValueError, "tietokantaversio"):
                    build(db, None)


@unittest.skipUnless(os.getenv("KIRJA_CLI"), "Set KIRJA_CLI")
class FinalAudit(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.src = create_book(self.root, "kotimaa")
        self.dst = self.root / "tulos.kirja"

    def unpublished(self):
        for suffix in (".kirja", ".tarkistus.html", ".tarkistus.json"):
            self.assertFalse(self.dst.with_suffix(suffix).exists())

    def test_wrong_receipt_link(self):
        attach = Ledger.attach

        def misdirect(ledger, key, item):
            with ledger.connect() as db:
                other, = db.execute("SELECT id FROM vouchers WHERE id<>? LIMIT 1", (key,)).fetchone()
            attach(ledger, other, item)

        with patch.object(Ledger, "attach", misdirect), self.assertRaisesRegex(ValueError, "tositelinkki"):
            convert(self.src, self.dst)
        self.unpublished()

    def test_incorrect_origin_after_valid_checks(self):
        seal = Ledger.seal

        def change_note(ledger):
            seal(ledger)
            with ledger.connect(write=True) as db:
                db.execute("UPDATE staged_vouchers SET notes='Kitsas id 999'")

        with patch.object(Ledger, "seal", change_note), self.assertRaisesRegex(ValueError, "alkuperä"):
            convert(self.src, self.dst)
        self.unpublished()

    def test_inactive_vat_code_and_changed_template(self):
        convert(self.src, self.dst)
        with closing(sqlite3.connect(self.src)) as src, closing(sqlite3.connect(self.dst)) as dst:
            for sql, label in (
                ("UPDATE vat_codes SET is_active=0 WHERE code='OSTO255'", "ALV-asetus"),
                ("UPDATE report_templates SET definition='{}'", "raporttipohja"),
            ):
                with self.subTest(sql=sql):
                    dst.execute(sql)
                    with self.assertRaisesRegex(ValueError, label):
                        audit.check(src, dst)
                    dst.rollback()

    def test_month_without_vat_still_checked(self):
        original = Ledger.report

        def extra_tax(ledger, fy, name, *args, **kwargs):
            report = original(ledger, fy, name, *args, **kwargs)
            if name == "alv" and "2024-12-01" in args:
                report["total_sales_vat"] = "0.01"
            return report

        with patch.object(Ledger, "report", extra_tax), self.assertRaisesRegex(ValueError, "2024-12-01"):
            convert(self.src, self.dst)
        self.unpublished()

    def test_collision_at_last_rename_preserves_existing_ledger(self):
        check = audit.check

        def another_writer(src, dst):
            self.dst.write_bytes(b"other ledger")
            return check(src, dst)

        with patch.object(audit, "check", another_writer), self.assertRaises(FileExistsError):
            convert(self.src, self.dst)
        self.assertEqual(self.dst.read_bytes(), b"other ledger")
        for suffix in (".tarkistus.html", ".tarkistus.json"):
            self.assertFalse(self.dst.with_suffix(suffix).exists())

    def test_source_change_after_snapshot_stops_transfer(self):
        check = audit.check

        def concurrent_edit(src, dst):
            with closing(sqlite3.connect(self.src)) as db, db:
                db.execute("UPDATE Asetus SET arvo='Modified' WHERE avain='Nimi'")
            return check(src, dst)

        with patch.object(audit, "check", concurrent_edit), self.assertRaisesRegex(ValueError, "muuttui"):
            convert(self.src, self.dst)
        self.unpublished()

    def test_late_sidecar_blocks_publication(self):
        check = audit.check
        path = self.dst.with_suffix(".kirja-wal")

        def concurrent_open(src, dst):
            path.write_bytes(b"unrelated WAL")
            return check(src, dst)

        with patch.object(audit, "check", concurrent_open), self.assertRaises(FileExistsError):
            convert(self.src, self.dst)
        self.assertEqual(path.read_bytes(), b"unrelated WAL")
        self.unpublished()

    def test_repeatable_read_only_check(self):
        with closing(sqlite3.connect(self.src)) as db, db:
            db.execute("UPDATE Tosite SET laskupvm='2023-12-30',otsikko=NULL WHERE id=1")
            db.execute("UPDATE Tosite SET otsikko='  Testi  ' WHERE id=2")
        result = convert(self.src, self.dst)
        a = result["audit"]
        self.assertEqual((a["receipt_links"], a["vouchers"], a["postings"]), (2, 11, 29))
        with closing(sqlite3.connect(self.dst)) as db:
            rows = db.execute("""SELECT entry_date,description FROM vouchers
                                 ORDER BY voucher_number LIMIT 2""").fetchall()
            self.assertEqual(rows, [("2024-01-02", "Kitsas 1 (id 1)"), ("2024-01-07", "Testi")])
        raw = subprocess.check_output([sys.executable, "-B", "-m", "kitsas2kirja", self.src,
                                       "--verify-transfer", self.dst], env=dict(os.environ, PYTHONUTF8="1"))
        self.assertIn("Siirto täsmää", raw.decode("utf-8"))
        self.assertEqual(set(self.root.iterdir()), {self.dst, self.src})
