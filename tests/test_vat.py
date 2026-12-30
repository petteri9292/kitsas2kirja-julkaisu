import unittest
from dataclasses import replace

from kitsas2kirja.model import Posting, Voucher
from kitsas2kirja.vat import map_vat


def line(n, code, cents, rate=None):
    return Posting(id=n, line_no=n, voucher_id=5, kind=0, date="2024-12-01",
                   account=n, allocation_id=None, description=None,
                   debit_cents=max(0, cents), credit_cents=max(0, -cents),
                   balance_item_id=None, vat_rate=rate, vat_code=code,
                   partner_id=None, period_start=None, period_end=None,
                   archive_id=None, metadata=None)


def voucher(*rows, kind=100):
    return Voucher(id=5, date="2024-12-01", kind=kind, status=100,
                   number=7, series=None, description=None, partner_id=None,
                   invoice_date=None, due_date=None, reference=None, metadata=None,
                   postings=rows, attachments=())


class VatMappingTests(unittest.TestCase):
    def test_zero_rated_and_unclassified_are_distinct(self):
        v = voucher(line(1, 0, 1000), line(2, 19, -300, 0), line(3, None, -700))
        self.assertEqual(map_vat(v), {2: ("ALV0", 0)})

    def test_net_and_tax_rows_are_not_recalculated_or_duplicated(self):
        # Source tax is one cent below the standard net-based calculation.
        v = voucher(line(1, 221, 239, 24), line(2, 21, 1000, 24), line(3, 0, -1239))
        self.assertEqual(map_vat(v), {2: ("OSTO24", 239)})

    def test_rates_and_refunds(self):
        for rate, suffix, amount in [(10, "10", 100), (13.5, "135", 135), (14, "14", 140),
                                     (24, "24", 240), ("25.50", "255", 255)]:
            for base, tax, prefix in [(11, 111, "ALV"), (21, 221, "OSTO")]:
                for sign in (-1, 1):
                    with self.subTest(rate=rate, base=base, sign=sign):
                        v = voucher(line(1, base, sign * 1000, rate),
                                    line(2, tax, sign * amount, rate),
                                    line(3, 0, -sign * (1000 + amount)))
                        self.assertEqual(map_vat(v), {1: (prefix + suffix, amount)})

    def test_interleaved_and_identical_tax_rows(self):
        v = voucher(line(1, 11, -1000, 24), line(2, 11, -2000, 24),
                    line(3, 11, -1000, 24), line(4, 111, -480, 24),
                    line(5, 111, -240, 24), line(6, 111, -240, 24),
                    line(7, 0, 4960))
        self.assertEqual(map_vat(v), {1: ("ALV24", 240), 2: ("ALV24", 480),
                                      3: ("ALV24", 240)})

    def test_exact_match_precedes_one_cent_tolerance(self):
        for taxes in ((240, 241), (241, 240)):
            with self.subTest(taxes=taxes):
                v = voucher(line(1, 21, 1000, 24), line(2, 21, 1004, 24),
                            *(line(n, 221, tax, 24) for n, tax in enumerate(taxes, 3)),
                            line(5, 0, -2485))
                self.assertEqual(map_vat(v), {1: ("OSTO24", 240), 2: ("OSTO24", 241)})
        # The exact pair leaves only one choice for the row that is a cent off.
        v = voucher(line(1, 21, 1000, 24), line(2, 21, 1004, 24),
                    line(3, 221, 242, 24), line(4, 221, 240, 24))
        self.assertEqual(map_vat(v), {1: ("OSTO24", 240), 2: ("OSTO24", 242)})
        # Two bases of 240 and one of 241 cannot be told apart by 240, 241, 241.
        v = voucher(line(1, 21, 1000, 24), line(2, 21, 1001, 24), line(3, 21, 1004, 24),
                    line(4, 221, 240, 24), line(5, 221, 241, 24), line(6, 221, 241, 24))
        with self.assertRaises(ValueError):
            map_vat(v)

    def test_unmatched_and_ambiguous_pairs_are_rejected(self):
        net, tax = line(1, 21, 1000, 24), line(2, 221, 240, 24)
        for rows in [(net,), (tax,), (net, line(2, 221, -240, 24)),
                     (net, line(2, 221, 240, 10)), (net, line(2, 111, 240, 24)),
                     (net, line(2, 221, 900, 24)),
                     (net, tax, line(3, 21, 1000, 24), line(4, 221, 241, 24)),
                     (net, tax, line(3, 21, 1000, 24), line(4, 221, 480, 24)),
                     (net, replace(tax, date="2024-11-30")),
                     (net, replace(tax, credit_cents=1))]:
            with self.subTest(count=len(rows)), self.assertRaises(ValueError):
                map_vat(voucher(*rows))

    def test_settlement_is_not_reported_again(self):
        a, b = line(1, 901, 200), line(2, 901, -200)
        self.assertEqual(map_vat(voucher(a, b, kind=9100)), {})
        with self.assertRaises(ValueError):
            map_vat(voucher(a, b))
        with self.assertRaises(ValueError):
            map_vat(voucher(line(1, 11, -1000, 24), kind=9100))

    def test_unsupported_codes_and_invalid_rates(self):
        for code, rate in [(12, 24), (22, 24), (0, 25.5), (11, 8), (19, 10),
                           (18, 24), (11, "NaN"), (11, "bad"), (21, None)]:
            with self.subTest(code=code, rate=rate), self.assertRaises(ValueError):
                map_vat(voucher(line(1, code, 1000, rate)))
