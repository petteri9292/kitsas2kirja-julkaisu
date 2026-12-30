"""Independent expectations for a partial year, opening balances and supplier names."""
import hashlib
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fixture_books import _pdf, create_book, create_scenario
from kitsas2kirja import audit
from kitsas2kirja.convert import convert
from kitsas2kirja.database import snapshot
from kitsas2kirja.descriptions import with_supplier
from kitsas2kirja.preflight import analyze, inspect_source
from kitsas2kirja.target import Ledger


class CurrentPeriod(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.output = self.root / "tulos.kirja"

    def partial_year(self):
        source = create_book(self.root, "jatkuvuus")
        with closing(sqlite3.connect(source)) as db, db:
            db.execute("INSERT INTO Tilikausi VALUES('2027-01-01','2027-12-31','{}')")
            db.execute("INSERT INTO Tosite(pvm,tila) VALUES('2027-01-02',50),('2027-01-03',0)")
            db.execute("UPDATE Tosite SET pvm='2026-01-01' WHERE id=6")
            db.execute("UPDATE Vienti SET pvm='2026-01-01' WHERE tosite=6")
            db.execute("UPDATE Tosite SET otsikko='HISTORIA' WHERE id=5")
            db.execute("UPDATE Vienti SET alvkoodi=999 WHERE tosite=5")
            db.execute("""INSERT INTO Liite(tosite,nimi,tyyppi,sha,data)
                          VALUES(5,'vanha.csv','text/csv','invalid',x'00')""")
            pdf = _pdf()
            db.execute("""INSERT INTO Liite(tosite,nimi,tyyppi,sha,data)
                          VALUES(6,'uusi.pdf','application/pdf',?,?)""",
                       (hashlib.sha256(pdf).hexdigest(), pdf))
        return source

    def test_preview_ignores_future_drafts_and_only_loads_selected_receipts(self):
        source = self.partial_year()
        preview = analyze(source)
        self.assertEqual(preview.period, ("2026-01-01", "2026-12-31"))
        self.assertEqual(preview.last_entry, "2026-01-01")
        self.assertEqual((preview.vouchers, preview.postings, preview.receipts), (1, 2, 1))
        self.assertEqual(preview.opening_lines, 6)
        self.assertNotIn("HISTORIA", preview.text())

    def test_history_still_has_to_balance(self):
        source = self.partial_year()
        with closing(sqlite3.connect(source)) as db, db:
            db.execute("UPDATE Vienti SET debetsnt=debetsnt+1 WHERE tosite=5 AND debetsnt>0")
        with self.assertRaisesRegex(ValueError, "täsmää"):
            analyze(source)

    def test_balances_net_to_zero_without_a_spurious_opening(self):
        source = create_book(self.root, "jatkuvuus")
        with closing(sqlite3.connect(source)) as db, db:
            db.execute("UPDATE Tosite SET tila=0 WHERE id<6")
            db.execute("UPDATE Asetus SET arvo='0' WHERE avain='Tilinavaus'")
        self.assertEqual(analyze(source).opening_lines, 0)

    def test_line_partner_fallback_conflict_and_no_customer(self):
        source = create_scenario(self.root, "verollinen-osto")
        with closing(sqlite3.connect(source)) as db, db:
            db.execute("UPDATE Tosite SET kumppani=NULL WHERE id=1")
            db.execute("UPDATE Vienti SET kumppani=3 WHERE tosite=2 AND rivi=1")
            db.execute("UPDATE Vienti SET selite='Osto' WHERE tosite=1")
            db.execute("UPDATE Kumppani SET nimi='Ää & Öö' WHERE id=2")
        with snapshot(source) as db:
            plan = inspect_source(db)
            purchase, refund, payment = plan.journal.vouchers
            self.assertEqual(purchase.description, "Testi 1 – Ää & Öö")
            self.assertEqual({line.description for line in purchase.postings}, {"Osto – Ää & Öö"})
            self.assertEqual(refund.description, "Testi 2")
            self.assertEqual(payment.description, "Testi 3 – Ää & Öö")
            self.assertEqual([line.description for line in payment.postings], [payment.description] * 2)
            self.assertEqual(plan.journal.missing_suppliers, 1)
            self.assertNotIn("Ää & Öö", plan.preview.text())
        sales = create_scenario(self.root, "myyntireskontra")
        with snapshot(sales) as db:
            plan = inspect_source(db)
            self.assertEqual(plan.preview.suppliers, 0)
            self.assertEqual([v.description for v in plan.journal.vouchers],
                             ["Testi 1", "Testi 2", "Testi 3"])

    def test_sales_do_not_load_customer_names(self):
        source = create_scenario(self.root, "myyntireskontra")

        def reject_customer_name(raw):
            self.assertNotIn(raw, (b"Testi A", b"Testi B"))
            return raw.decode("utf-8")

        with snapshot(source) as db:
            db.text_factory = reject_customer_name
            inspect_source(db)

    def test_description_deduplication_and_missing_names(self):
        self.assertEqual(with_supplier("Lasku TESTI  Oy", "Testi Oy"), "Lasku TESTI  Oy")
        self.assertEqual(with_supplier("Satuva", "Satu"), "Satuva – Satu")
        self.assertEqual(with_supplier(None, "Esimerkki"), "Esimerkki")
        source = create_scenario(self.root, "verollinen-osto")
        with closing(sqlite3.connect(source)) as db, db:
            db.execute("UPDATE Kumppani SET nimi='   '")
        with snapshot(source) as db:
            plan = inspect_source(db)
            self.assertEqual(plan.preview.suppliers, 0)
            self.assertEqual(plan.journal.vouchers[0].description, "Testi 1")
            self.assertIn("ei voitu yksilöidä", plan.preview.text())

    def test_long_supplier_never_silently_truncates_original(self):
        source = create_scenario(self.root, "verollinen-osto")
        with closing(sqlite3.connect(source)) as db, db:
            db.execute("UPDATE Tosite SET otsikko=? WHERE id=1", ("x" * 999,))
        with self.assertRaisesRegex(ValueError, "1 000"):
            analyze(source)

    @unittest.skipUnless(os.getenv("KIRJA_CLI"), "Set KIRJA_CLI")
    def test_opening_first_on_same_day_and_only_current_attachment(self):
        source = self.partial_year()
        result = convert(source, self.output)
        self.assertEqual(result["skipped_receipts"], 1)
        with snapshot(self.output) as db:
            self.assertEqual(db.execute("""SELECT voucher_number,entry_date,description FROM vouchers
                                          ORDER BY voucher_number""").fetchall(),
                             [(1, "2026-01-01", "Tilinavaus – Kitsas"), (2, "2026-01-01", "Yksi sentti")])
            self.assertEqual(db.execute("""SELECT v.voucher_number,r.content FROM receipts r
                                          JOIN voucher_receipts l ON l.receipt_id=r.id
                                          JOIN vouchers v ON l.voucher_id=v.id""").fetchall(), [(2, _pdf())])
            self.assertEqual(db.execute("SELECT count(*) FROM staged_vouchers").fetchone()[0], 2)
        with closing(sqlite3.connect(source)) as db, db:
            db.execute("UPDATE Vienti SET debetsnt=debetsnt+1 WHERE tosite=1 AND tili=1910")
            db.execute("UPDATE Vienti SET kreditsnt=kreditsnt+1 WHERE tosite=1 AND tili=2001")
        with snapshot(source) as src, snapshot(self.output) as dst:
            with self.assertRaisesRegex(ValueError, "avausrivit"):
                audit.check(src, dst)

    @unittest.skipUnless(os.getenv("KIRJA_CLI"), "Set KIRJA_CLI")
    def test_ledger_displays_supplier_and_audit_detects_changed_name(self):
        source = create_scenario(self.root, "verollinen-osto")
        with closing(sqlite3.connect(source)) as db, db:
            db.execute("UPDATE Vienti SET selite='Osto' WHERE tosite=1")
        result = convert(source, self.output)
        self.assertEqual(result["audit"]["suppliers"], 3)
        with snapshot(self.output) as db:
            rows = db.execute("SELECT description,reference FROM vouchers ORDER BY voucher_number").fetchall()
            self.assertEqual(rows, [(f"Testi {i} – Testi A", "1232") for i in range(1, 4)])
            self.assertEqual(db.execute("""SELECT count(*) FROM voucher_lines
                                          WHERE description='Osto – Testi A'""").fetchone()[0], 3)
        with closing(sqlite3.connect(source)) as db, db:
            db.execute("UPDATE Kumppani SET nimi='Vaihdettu' WHERE id=2")
        with snapshot(source) as src, snapshot(self.output) as dst, self.assertRaisesRegex(ValueError, "tekstit"):
            audit.check(src, dst)

    @unittest.skipUnless(os.getenv("KIRJA_CLI"), "Set KIRJA_CLI")
    def test_balanced_but_incorrect_opening_is_never_published(self):
        source = create_book(self.root, "jatkuvuus")
        commit = Ledger.commit

        def wrong_amounts(ledger, fy, journal, rates):
            journal.opening["1910"] += 1
            journal.opening["2251"] -= 1
            return commit(ledger, fy, journal, rates)

        with patch.object(Ledger, "commit", wrong_amounts), self.assertRaisesRegex(ValueError, "avauksen"):
            convert(source, self.output)
        self.assertFalse(self.output.exists())
