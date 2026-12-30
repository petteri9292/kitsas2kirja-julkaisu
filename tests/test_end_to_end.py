"""Run the actual Kirja CLI. Set KIRJA_CLI to the executable to enable."""
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from collections import Counter, defaultdict
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from fixture_books import BOOK_EXPECTATIONS, create_book


def cents(text):
    value = Decimal(text) * 100
    if value != int(value):
        raise AssertionError("Unexpected sub-cent amount")
    return int(value)


def signature(db, source, year):
    """Match whole vouchers including line order and attached bytes, ignoring IDs."""
    if source:
        entries = db.execute("""
            SELECT t.id, t.pvm, v.tili, coalesce(v.debetsnt,0)-coalesce(v.kreditsnt,0)
            FROM Tosite t JOIN Vienti v ON v.tosite=t.id WHERE t.tila>=100 AND substr(t.pvm,1,4)=?
            ORDER BY t.id,v.rivi
        """, (str(year),))
        files = db.execute("""
            SELECT l.tosite,l.tyyppi,l.data FROM Liite l JOIN Tosite t ON l.tosite=t.id
            WHERE t.tila>=100 AND substr(t.pvm,1,4)=?
        """, (str(year),))
    else:
        entries = ((key, date, int(code), cents(amount) * {"debit": 1, "credit": -1}[side])
                   for key, date, code, amount, side in db.execute("""
                       SELECT v.id,v.entry_date,l.account_code,l.amount,l.side
                       FROM vouchers v JOIN voucher_lines l ON l.voucher_id=v.id
                       ORDER BY v.id,l.line_no
                   """))
        files = db.execute("""
            SELECT l.voucher_id,r.mime_type,r.content
            FROM receipts r JOIN voucher_receipts l ON l.receipt_id=r.id
        """)
    vouchers = defaultdict(list)
    attachments = defaultdict(list)
    for key, date, account, signed in entries:
        vouchers[key, date].append((account, signed))
    for key, mime, body in files:
        attachments[key].append((mime, body))
    return Counter((date, tuple(lines), tuple(sorted(attachments[key])))
                   for (key, date), lines in vouchers.items())


@unittest.skipUnless(os.environ.get("KIRJA_CLI"), "Set KIRJA_CLI to run integration tests")
class KirjaRoundTrip(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name) / "Koekansio ä"
        self.cli = Path(os.environ["KIRJA_CLI"])
        self.output = self.directory / "kohde.kirja"

    def report(self, fy_id, kind):
        data = subprocess.check_output(
            [self.cli, "report", self.output, "--fy", fy_id, "--type", kind, "--format", "json"]
        )
        return json.loads(data)

    def check_year(self, fy_id, planned):
        # The CLI presents debit/credit totals inclusive of an opening voucher.
        expected = dict(planned["movements"])
        for n, balance in planned["opening"].items():
            d, c = expected.get(n, (0, 0))
            expected[n] = (d + max(balance, 0), c + max(-balance, 0))
        ledger = self.report(fy_id, "paakirja")
        actual = {int(a["account_code"]): (cents(a["total_debit"]), cents(a["total_credit"]))
                  for a in ledger["accounts"] if a["entries"]}
        self.assertEqual(actual, expected)
        for row in ledger["accounts"]:
            n = int(row["account_code"])
            d, c = expected.get(n, (0, 0))
            self.assertEqual(cents(row["closing_balance"]), c-d if 2000 <= n < 4000 else d-c)
        vat = self.report(fy_id, "alv")
        self.assertEqual(cents(vat["total_sales_vat"]), planned["vat_sales"])
        self.assertEqual(cents(vat["total_deductible_vat"]), planned["vat_purchases"])
        self.assertEqual(cents(vat["net_vat_payable"]), planned["net_vat"])
        rows = {r["vat_code"]: (cents(r["tax_base"]), cents(r["vat_amount"])) for r in vat["rows"]}
        self.assertEqual(len(rows), len(vat["rows"]))
        self.assertEqual(rows, planned.get("vat_rows", {}))
        self.assertEqual(cents(self.report(fy_id, "tuloslaskelma")["net_profit"]), planned["result"])
        balance = self.report(fy_id, "tase")
        self.assertTrue(balance["is_balanced"])
        self.assertEqual(cents(balance["current_period_profit"]), planned["result"])
        self.assertEqual(cents(balance["total_assets"]),
                         sum(d-c for n, (d, c) in expected.items() if n < 2000))

    def check_conversion(self, name):
        from kitsas2kirja.convert import convert

        source = create_book(self.directory, name)
        before = source.read_bytes()
        expected = BOOK_EXPECTATIONS[name]
        result = convert(source, self.output, cli=self.cli)
        actual = subprocess.check_output([self.cli, "--version"], text=True).strip()
        self.assertEqual(result["kirja"], actual)
        self.assertEqual(set(self.directory.iterdir()), {self.output, source})
        self.assertEqual(source.read_bytes(), before)
        self.assertTrue(self.output.is_file())
        subprocess.check_output([self.cli, "check", self.output])
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src, \
             closing(sqlite3.connect(self.output.as_uri() + "?mode=ro", uri=True)) as dst:
            years = dict(dst.execute("SELECT cast(substr(start_date,1,4) as int),id FROM fiscal_years"))
            year = max(expected["years"])
            self.assertEqual(set(years), {year})
            planned = expected["years"][year]
            all_accounts = {int(code): label for code, label in dst.execute(
                "SELECT code,name FROM accounts WHERE is_heading=0 AND is_active=1")}
            for code, info in src.execute("SELECT numero,json FROM Tili"):
                self.assertEqual(all_accounts[code], json.loads(info)["nimi"]["fi"])
            self.assertEqual(dst.execute("SELECT count(*) FROM receipts").fetchone()[0],
                             expected["attachments"])
            originals = signature(src, True, year)
            imported = signature(dst, False, year)
            self.assertFalse(originals-imported, "Source line, voucher or attachment changed")
            openings = Counter()
            if planned["opening"]:
                rows = tuple(sorted(planned["opening"].items()))
                openings[f"{year}-01-01", rows, ()] += 1
            extra = Counter((date, tuple(sorted(rows)), files)
                            for date, rows, files in (imported-originals).elements())
            self.assertEqual(extra, openings)
            self.assertEqual(dst.execute("SELECT count(*) FROM vouchers").fetchone()[0],
                             originals.total() + openings.total())
        self.check_year(years[year], planned)

    def test_domestic_taxes_corrections_and_attachments(self):
        self.check_conversion("kotimaa")

    def test_carry_profit_and_loss_into_retained_earnings(self):
        self.check_conversion("jatkuvuus")

    def test_missing_vat_counterpart_stops_export(self):
        from kitsas2kirja.convert import convert

        bad = create_book(self.directory, "puuttuva_verorivi")
        before = bad.read_bytes()
        with self.assertRaises(ValueError):
            convert(bad, self.output, cli=self.cli)
        for suffix in (".kirja", ".tarkistus.json", ".tarkistus.html"):
            self.assertFalse(self.output.with_suffix(suffix).exists())
        self.assertEqual(bad.read_bytes(), before)
