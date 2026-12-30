"""Reproducible stress case for ordering, signs and non-calendar fiscal years."""
import os
import random
import sqlite3
import tempfile
import unittest
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from fixture_books import _init
from kitsas2kirja.convert import convert


def create_mixed_book(path):
    rng = random.Random(55403)
    expected = defaultdict(Counter)
    with closing(sqlite3.connect(path)) as db, db:
        _init(db, "kotimaa", os.environ.get("KITSAS_ROOT") or None)
        db.execute("DELETE FROM Tilikausi")
        for year in (2024, 2025, 2026):
            db.execute("INSERT INTO Tilikausi(alkaa,loppuu,json) VALUES(?,?,?)",
                       (f"{year-1}-07-01", f"{year}-06-30", b"{}"))
        for n in range(1200):
            year = 2024 + n % 3
            start = date(year-1, 7, 1)
            day = (start + timedelta(days=rng.randrange(365))).isoformat()
            # Deliberately mix all supported rates. This tests posted data,
            # not which rate a business should apply on a particular date.
            rate = (10, 13.5, 14, 24, 25.5)[n % 5]
            net = rng.randint(10, 200000)
            tax = (net * int(rate * 10) + 500) // 1000
            sign = -1 if n % 7 == 0 else 1
            sale = rng.choice((True, False))
            if sale:
                rows = [(1910, net+tax, 0), (3000, -net, 11), (2939, -tax, 111)]
            else:
                rows = [(4000, net, 21), (1763, tax, 221), (1910, -net-tax, 0)]
            plan = expected[year]
            plan["profit"] += (net if sale else -net) * sign
            field = "sales" if sale else "purchases"
            plan[field] += tax * sign
            plan[day[:7], field] += tax * sign
            key = db.execute(
                """INSERT INTO Tosite
                (pvm,tyyppi,tila,tunniste,sarja,otsikko,viite,json) VALUES(?,?,?,?,?,?,?,?)""",
                (day, 200 if sale else 100, 100, 1+n//6, "A" if n % 2 == 0 else "B",
                 f"Ääkköset & <koe> {n}", f"ref#{n}", b"{}")).lastrowid
            rng.shuffle(rows)
            for j, (account, value, code) in enumerate(rows):
                amount = value * sign
                db.execute(
                    """INSERT INTO Vienti
                    (rivi,tosite,tyyppi,pvm,tili,selite,debetsnt,kreditsnt,alvprosentti,alvkoodi,json)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (2*j+1, key, 0, day, account, "test", max(0, amount) or None,
                     max(0, -amount) or None, rate if code else None, code, b"{}"))
    return expected


@unittest.skipUnless(os.getenv("KIRJA_CLI"), "Set KIRJA_CLI")
class MixedYears(unittest.TestCase):
    def test_noncalendar_periods_with_refunds_and_shuffled_tax_lines(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "mixed.kitsas"
            expected = create_mixed_book(path)
            report = convert(path, path.with_suffix(".kirja"))
        self.assertEqual(report["audit"]["vouchers"], 400)
        self.assertEqual(report["audit"]["postings"], 1200)
        self.assertEqual(report["audit"]["period"], ("2025-07-01", "2026-06-30"))
        self.assertEqual(len(report["years"]), 1)
        prior_profit = expected[2024]["profit"] + expected[2025]["profit"]
        self.assertEqual(report["years"][0]["accounts"]["2251"]["opening"], -prior_profit)
        for year in report["years"]:
            plan = expected[int(year["end"][:4])]
            self.assertEqual(year["profit"], plan["profit"])
            self.assertEqual(len(year["months"]), 12)
            for field in ("sales", "purchases"):
                self.assertEqual(year["vat"][field], plan[field])
                for month in year["months"]:
                    self.assertEqual(month[field], plan[month["start"][:7], field])
