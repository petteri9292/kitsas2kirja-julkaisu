"""Check the synthetic source books against independent expectations."""
import tempfile
import unittest
from pathlib import Path

from fixture_books import BOOK_EXPECTATIONS, create_book, create_books
from kitsas2kirja.database import snapshot
from kitsas2kirja.kitsas import inspect
from reader_checks import verify


class FixtureTests(unittest.TestCase):
    def test_book_totals(self):
        with tempfile.TemporaryDirectory() as folder:
            for name, book in create_books(Path(folder)).items():
                expected = BOOK_EXPECTATIONS[name]
                with self.subTest(name=name), snapshot(book) as db:
                    info, _ = inspect(db)
                    self.assertEqual(info["tositteet"], expected["vouchers"])
                    self.assertEqual(info["poistetut"], expected["deleted"])
                    self.assertEqual(info["viennit"], expected["lines"])
                    self.assertEqual(verify(db)["liitteet"], expected["attachments"])
                    self.check_years(db, expected["years"])

    def check_years(self, db, years):
        opening = {}
        for year, planned in years.items():
            self.assertEqual(opening, planned["opening"])
            if "retained_split" in planned:
                self.assertEqual(sum(planned["retained_split"]), opening[2251])
            rows = db.execute("""
                SELECT tili,sum(coalesce(debetsnt,0)),sum(coalesce(kreditsnt,0))
                FROM Vienti v JOIN Tosite t ON v.tosite=t.id
                WHERE t.tila>=100 AND substr(v.pvm,1,4)=? GROUP BY tili
            """, (str(year),)).fetchall()
            self.assertEqual({n: (d, c) for n, d, c in rows}, planned["movements"])
            profit = sum(c - d for n, d, c in rows if n >= 3000)
            self.assertEqual(profit, planned["result"])
            taxes = dict(db.execute("""
                SELECT alvkoodi,sum(coalesce(debetsnt,0)-coalesce(kreditsnt,0))
                FROM Vienti v JOIN Tosite t ON v.tosite=t.id
                WHERE t.tila>=100 AND substr(v.pvm,1,4)=? GROUP BY alvkoodi
            """, (str(year),)))
            self.assertEqual(-taxes.get(111, 0), planned["vat_sales"])
            self.assertEqual(taxes.get(221, 0), planned["vat_purchases"])
            self.assertEqual(planned["vat_sales"]-planned["vat_purchases"], planned["net_vat"])
            self.assertEqual(-taxes.get(19, 0), planned.get("zero_rated_sales", 0))
            for n, debit, credit in rows:
                if n < 3000:
                    opening[n] = opening.get(n, 0) + debit - credit
            if profit:
                opening[2251] = opening.get(2251, 0) - profit
            self.assertEqual(sum(opening.values()), 0)

    def test_refuse_to_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            path = create_book(Path(folder), "kotimaa")
            before = path.read_bytes()
            with self.assertRaises(FileExistsError):
                create_book(Path(folder), "kotimaa")
            self.assertEqual(path.read_bytes(), before)
