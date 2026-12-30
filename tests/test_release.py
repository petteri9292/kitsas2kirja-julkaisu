"""CLI, GUI and conversion contract with generated bookkeeping data."""
import os
from importlib.util import find_spec
import runpy
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from queue import SimpleQueue
from unittest.mock import Mock, patch

from fixture_books import SCENARIOS, create_book, create_scenario

from kitsas2kirja.convert import Cancelled, convert
from kitsas2kirja.preflight import analyze, digest


def edit(path, sql):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(sql)


def run_cli(source, *args):
    return subprocess.run([sys.executable, "-B", "-m", "kitsas2kirja", source, *args],
                          capture_output=True, input="", text=True, encoding="utf-8",
                          env=dict(os.environ, PYTHONIOENCODING="utf-8"), timeout=120)


class Release(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "Koe 1 & Ä.kirja"

    def test_feature_use_and_no_private_details(self):
        expected = {"ostoreskontra": ("Ostoreskontra", "Tase-erät"),
                    "myyntireskontra": ("Myyntireskontra",),
                    "tase-erat": ("Tase-erät", "Projektit", "Kustannuspaikat", "Merkkaukset", "Budjetit"),
                    "poistot": ("Poistot",), "jaksotukset": ("Jaksotukset",),
                    "verollinen-osto": ("Ostoreskontra",),
                    "yhdistelma": ("Ostoreskontra", "Myyntireskontra", "Poistot", "Jaksotukset",
                                   "kirjaamatonta", "poistettua")}
        for name in SCENARIOS:
            with self.subTest(name=name):
                src = create_scenario(self.root, name)
                with patch("kitsas2kirja.target.executable", side_effect=AssertionError):
                    text = analyze(src).text()
                for word in expected[name]:
                    self.assertIn(word, text)
                self.assertNotIn("Testi A", text)
                self.assertNotIn("1232", text)
                self.assertNotIn("€", text)
                if name == "poistot":
                    self.assertNotIn("Jaksotukset", text)
                if name == "ostoreskontra":
                    self.assertNotIn("Poistot", text)

    def test_no_inactive_defaults_or_deleted_features(self):
        src = create_scenario(self.root, "ostoreskontra")
        edit(src, "UPDATE Tosite SET tila=0")
        preview = analyze(src)
        self.assertEqual(preview.vouchers, 0)
        self.assertNotIn("Ostoreskontra", preview.text())
        self.assertNotIn("Poistot", preview.text())

    def test_used_contacts_and_unlocked_years(self):
        src = create_book(self.root, "jatkuvuus")
        self.assertIn("lukitus", analyze(src).text())
        edit(src, "CREATE TABLE Kumppani(id INTEGER PRIMARY KEY, nimi TEXT)")
        edit(src, "INSERT INTO Kumppani VALUES(1, 'Verohallinto')")
        self.assertNotIn("Kumppanit", analyze(src).text())
        edit(src, "INSERT INTO Kumppani VALUES(2, 'Esimerkki')")
        text = analyze(src).text()
        self.assertIn("Kumppanit", text)
        self.assertNotIn("Esimerkki", text)

    def test_source_guards(self):
        for i, sql in enumerate((
                "UPDATE Asetus SET arvo='99' WHERE avain='KpVersio'",
                "UPDATE Asetus SET arvo='yhdistys' WHERE avain='VakioTilikartta'",
                "UPDATE Tosite SET tila=999 WHERE id=2",
                "UPDATE Vienti SET debetsnt=1 WHERE id=1",
                "UPDATE Asetus SET arvo='' WHERE avain='Nimi'",
                "UPDATE Tili SET tyyppi='A' WHERE tyyppi='AL'",
                "ALTER TABLE Vienti ADD COLUMN x TEXT",
                "UPDATE Vienti SET alvkoodi=12, alvprosentti=25.5 WHERE pvm='2025-01-08'")):
            with self.subTest(sql=sql):
                src = create_scenario(self.root / str(i), "ostoreskontra")
                edit(src, sql)
                with self.assertRaises(ValueError):
                    analyze(src)

    def test_receipt_type_and_integrity(self):
        src = create_book(self.root, "kotimaa")
        self.assertEqual(analyze(src).receipts, 2)
        edit(src, "UPDATE Liite SET tyyppi='text/csv' WHERE id=1")
        with self.assertRaisesRegex(ValueError, "tiedostomuoto"):
            analyze(src)
        edit(src, "UPDATE Liite SET sha='abc' WHERE id=1")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            analyze(src)

    def test_technical_error_precedes_confirmation_and_cli(self):
        src = create_book(self.root, "puuttuva_verorivi")
        ask = Mock()
        with patch("kitsas2kirja.convert.Ledger") as ledger, self.assertRaisesRegex(ValueError, "verorivien"):
            convert(src, self.output, confirm=ask)
        ask.assert_not_called()
        ledger.assert_not_called()
        result = run_cli(src, "-o", self.output, "--yes")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(list(self.root.iterdir()), [src])

    def test_refusal_precedes_creation(self):
        src = create_scenario(self.root, "ostoreskontra")
        ask = Mock(return_value=False)
        with patch("kitsas2kirja.convert.Ledger") as ledger, self.assertRaises(Cancelled):
            convert(src, self.output, confirm=ask)
        self.assertEqual(ask.call_args.args[0], analyze(src))
        ledger.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [src])

    def test_changed_source_after_confirmation_rejected(self):
        src = create_scenario(self.root, "poistot")

        def confirm(preview):
            edit(src, "UPDATE Tosite SET otsikko='Muuttunut' WHERE id=1")
            return True

        with patch("kitsas2kirja.convert.Ledger") as ledger, self.assertRaisesRegex(ValueError, "muuttui"):
            convert(src, self.output, confirm=confirm)
        ledger.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [src])

    def test_cli_inspection_and_unattended_cancellation(self):
        src = create_scenario(self.root, "yhdistelma")
        original = digest(src)
        report = run_cli(src, "--analyze")
        self.assertEqual(report.returncode, 0, report.stderr)
        self.assertIn("Jaksotukset", report.stdout)
        self.assertNotIn("Testi A", report.stdout)
        result = run_cli(src, "-o", self.output)
        self.assertEqual(result.returncode, 1)
        self.assertIn("--yes", result.stderr)
        self.assertIn("Ostoreskontra", result.stdout)
        self.assertEqual(list(self.root.iterdir()), [src])
        self.assertEqual(digest(src), original)

    @unittest.skipUnless(find_spec("tkinter"), "Tk unavailable")
    def test_window_bridge(self):
        window = runpy.run_path(str(Path(__file__).resolve().parents[1] / "Muunna.pyw"))["Window"]
        preview = analyze(create_scenario(self.root, "myyntireskontra"))
        for accept in (False, True):
            with self.subTest(accept=accept), ThreadPoolExecutor(max_workers=1) as pool:
                ui = window.__new__(window)
                ui.requests = SimpleQueue()
                ui.root, ui.bar, ui.start_button, ui.review_button, ui.show = (Mock() for _ in range(5))
                ui.task = pool.submit(ui.confirm, preview)
                record = ui.requests.get(timeout=5)
                try:
                    ui.requests.put(record)
                    ui.poll()
                    ui.show.assert_called_with(preview.text())
                    ui.answer(accept)
                    self.assertIs(ui.task.result(timeout=5), accept)
                finally:
                    if not record[1].done():
                        record[1].set_result(False)

    @unittest.skipUnless(os.getenv("KIRJA_CLI"), "Set KIRJA_CLI")
    def test_cli_creates_only_ledger_and_leaves_existing_reports_untouched(self):
        src = create_scenario(self.root, "verollinen-osto")
        extra = [self.output.with_suffix(s) for s in (".tarkistus.html", ".tarkistus.json")]
        for path in extra:
            path.write_bytes(b"untouched")
        result = run_cli(src, "-o", self.output, "--yes")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Ostoreskontra", result.stdout)
        self.assertEqual(set(self.root.iterdir()), {src, self.output, *extra})
        self.assertTrue(all(path.read_bytes() == b"untouched" for path in extra))
        self.assertEqual(run_cli(src, "--verify-transfer", self.output).returncode, 0)

    @unittest.skipUnless(os.getenv("KIRJA_CLI"), "Set KIRJA_CLI")
    def test_synthetic_conversions(self):
        for name in SCENARIOS:
            with self.subTest(name=name):
                src = create_scenario(self.root, name, kitsas_root=os.getenv("KITSAS_ROOT"))
                before = digest(src)
                target = self.root / (name + ".kirja")
                files = set(self.root.iterdir())
                accepted = Mock(return_value=True)
                result = convert(src, target, confirm=accepted)
                accepted.assert_called_once_with(analyze(src))
                self.assertEqual(set(self.root.iterdir()) - files, {target})
                self.assertEqual(digest(src), before)
                self.assertEqual(result["source_sha256"], before)
                self.assertEqual(result["audit"]["postings"], result["source"]["viennit"])
                self.assertEqual(len(result["years"]), 1)
                self.assertNotIn("names", result)
                self.assertNotIn("vouchers", result["years"][0])
                if name == "yhdistelma":
                    accounts = result["years"][0]["accounts"]
                    self.assertEqual(accounts["2871"]["opening"], -26000)
                    self.assertEqual(accounts["2871"]["kirja_balance"], -20000)
                    self.assertEqual(accounts["1849"]["opening"], 31000)
                    self.assertEqual(accounts["1849"]["kirja_balance"], 0)
                if name == "verollinen-osto":
                    self.assertEqual(result["years"][0]["vat"]["purchases"], 2040)
