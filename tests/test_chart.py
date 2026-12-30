import json
import sqlite3
import unittest

from kitsas2kirja.chart import read_chart


class ChartTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE Tili(numero INTEGER PRIMARY KEY, tyyppi TEXT, json TEXT);
            CREATE TABLE Otsikko(numero INTEGER, taso INTEGER, json TEXT);
            CREATE TABLE Asetus(avain TEXT, arvo TEXT);
            INSERT INTO Asetus VALUES ('VakioTilikartta', 'yritys');
        """)

    def account(self, number, kind, **metadata):
        metadata.setdefault("nimi", {"fi": f"Tili {number}"})
        self.db.execute("INSERT INTO Tili VALUES (?,?,?)", (number, kind, json.dumps(metadata)))

    def heading(self, number, level):
        self.db.execute("INSERT INTO Otsikko VALUES (?,?,?)",
                        (number, level, json.dumps({"nimi": {"fi": f"Otsikko {level}"}})))

    def test_stack_placement_and_five_digit_codes(self):
        for heading in ((1, 1), (17, 3), (176, 4), (19, 3), (1900, 4), (19, 2)):
            self.heading(*heading)
        self.account(1900, "ARK")
        self.account(17631, "ALM")
        self.account(1763, "AL")
        self.account(1910, "ARP")
        rows = read_chart(self.db)
        self.assertEqual([a.code for a in rows],
                         ["H1_1", "H17_3", "H176_4", "1763", "17631", "H19_2",
                          "H19_3", "H1900_4", "1900", "1910"])
        self.assertEqual([a.parent_code for a in rows],
                         [None, "H1_1", "H17_3", "H176_4", "H176_4", "H1_1",
                          "H19_2", "H19_3", "H1900_4", "H1900_4"])
        self.assertTrue(rows[7].is_heading)
        self.assertFalse(rows[8].is_heading)
        self.assertEqual(rows[7].source_number, rows[8].source_number)

    def test_account_groups_and_credit_side(self):
        # Independently chosen edge cases from Yritys report group boundaries.
        examples = [
            (1021, "APT", "asset", "fixed_assets"),
            (1499, "A", "asset", "fixed_assets"),
            (1510, "A", "asset", "inventory"),
            (17631, "ALM", "asset", "receivables"),
            (1910, "ARP", "asset", "cash_and_bank"),
            (2001, "B", "equity", "equity"),
            (2251, "BE", "equity", "equity"),
            (2371, "T", "equity", "equity"),
            (2411, "B", "equity", "appropriations"),
            (2511, "B", "liability", "appropriations"),
            (2671, "BO", "liability", "long_term_liabilities"),
            (2835, "B", "liability", "short_term_liabilities"),
            (2871, "BO", "liability", "short_term_liabilities"),
            (29391, "BLM", "liability", "short_term_liabilities"),
            (3000, "CL", "revenue", "revenue"),
            (3650, "CZ", "revenue", "other_operating_income"),
            (4000, "D", "expense", "materials_and_services"),
            (5990, "D", "expense", "personnel_expenses"),
            (6820, "DP", "expense", "depreciation"),
            (7000, "D", "expense", "other_operating_expenses"),
            (8999, "DZ", "expense", "other_operating_expenses"),
            (9270, "CZ", "revenue", "financial_income_and_expenses"),
            (9500, "D", "expense", "financial_income_and_expenses"),
            (9900, "DVE", "expense", "income_taxes"),
        ]
        for number, kind, _, _ in examples:
            self.account(number, kind)
        mapped = {a.code: a for a in read_chart(self.db)}
        for number, kind, target, group in examples:
            with self.subTest(number=number):
                row = mapped[str(number)]
                self.assertEqual((row.source_type, row.account_type, row.report_group),
                                 (kind, target, group))
                self.assertFalse(row.notes)

    def test_report_group_exceptions_remain_visible(self):
        self.account(1881, "A")
        self.account(4270, "C")
        securities, refund = read_chart(self.db)
        self.assertEqual(securities.source_group, "financial_securities")
        self.assertEqual(securities.account_type, "asset")
        self.assertTrue(securities.notes)
        self.assertEqual(refund.source_group, "materials_and_services")
        self.assertEqual(refund.account_type, "revenue")
        self.assertTrue(refund.notes)

    def test_explicit_vat_defaults_and_name_fallback(self):
        self.account(3000, "CL", alvlaji=11, alvprosentti=25.5)
        self.account(3100, "CLZ", alvlaji=19, alvprosentti=0)
        self.account(4000, "D", alvlaji=21, alvprosentti=24, nimi={"sv": "Inköp"})
        self.account(4010, "D", alvlaji=21, alvprosentti=13.5)
        self.account(4100, "D", alvlaji=25, alvprosentti=24)
        self.assertTrue(all(a.default_vat_code is None for a in read_chart(self.db)))
        rows = read_chart(self.db, import_vat_defaults=True)
        self.assertEqual([a.default_vat_code for a in rows],
                         ["ALV255", "ALV0", "OSTO24", "OSTO135", None])
        self.assertEqual(rows[2].name, "Inköp")
        self.assertTrue(rows[-1].notes)

    def test_reject_unsupported_data(self):
        self.account(1001, "A")
        for sql in (
            "UPDATE Tili SET tyyppi='X'",
            "UPDATE Tili SET tyyppi='D'",
            "UPDATE Tili SET json='{}'",
            "UPDATE Tili SET json='invalid'",
            "UPDATE Asetus SET arvo='asoy'",
        ):
            with self.subTest(sql=sql):
                self.db.execute("SAVEPOINT t")
                self.db.execute(sql)
                with self.assertRaises(ValueError):
                    read_chart(self.db)
                self.db.execute("ROLLBACK TO t")
                self.db.execute("RELEASE t")
