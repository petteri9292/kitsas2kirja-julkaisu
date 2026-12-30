"""Kitsaan kotimaisten nettokirjausten ALV-tiedot Kirjan vientiriveille."""
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation

from .model import Code, Posting, Voucher

# Kitsas kitsas.h: MYYNNIT_NETTO + 100 and OSTOT_NETTO + 200.
_TAX_TO_BASE = {111: 11, 221: 21}
_PREFIX = {11: "ALV", 21: "OSTO"}
DOMESTIC_RATES = {Decimal(s): s.replace(".", "") for s in ("10", "13.5", "14", "24", "25.5")}


def _rate(line: Posting) -> Decimal:
    try:
        rate = Decimal(str(line.vat_rate)) if line.vat_rate is not None else Decimal(0)
    except InvalidOperation as exc:
        raise ValueError(f"Vienti {line.id}: virheellinen ALV-prosentti.") from exc
    if not rate.is_finite():
        raise ValueError(f"Vienti {line.id}: virheellinen ALV-prosentti.")
    return rate


def _side_and_cents(line: Posting) -> tuple[str, int]:
    debit = 0 if line.debit_cents is None else line.debit_cents
    credit = 0 if line.credit_cents is None else line.credit_cents
    if type(debit) is int and type(credit) is int:
        if debit > 0 and credit == 0:
            return "debit", debit
        if credit > 0 and debit == 0:
            return "credit", credit
    raise ValueError(f"Vienti {line.id}: tarkista ALV-rivin debet ja kredit.")


def map_vat(voucher: Voucher) -> dict[Code, tuple[str, int]]:
    """Palauta perusteviennin tunnisteelle verokoodi ja kirjattu vero sentteinä.

    Kaikki rahaviennit, myös verotilin erilliset viennit, siirretään sellaisinaan.
    Kirja päättelee veron etumerkin perusteviennin puolesta myös hyvityksissä.
    Pelkkää tilitystä (9100/901) ei ilmoiteta toista kertaa verollisena.
    """
    result = {}
    bases = defaultdict(list)
    taxes = defaultdict(list)
    for line in voucher.postings:
        code = line.vat_code
        if code is None or code == 0:
            if _rate(line):
                raise ValueError(f"Vienti {line.id}: ALV-prosentti ilman verokoodia.")
            continue
        if voucher.kind == 9100:
            if code == 901:
                continue
            raise ValueError(f"Vienti {line.id}: tilityksen ALV-oikaisu vaatii tarkistuksen.")
        if line.date and line.date != voucher.date:
            raise ValueError(f"Vienti {line.id}: ALV-rivin päivä poikkeaa tositteesta.")
        side, amount = _side_and_cents(line)
        rate = _rate(line)
        if code == 19 and rate == 0:
            result[line.id] = ("ALV0", 0)
            continue
        base_code = _TAX_TO_BASE.get(code, code)
        if base_code not in _PREFIX or rate not in DOMESTIC_RATES:
            raise ValueError(f"Vienti {line.id}: ALV-koodia {code} ja kantaa {rate} ei tueta.")
        key = (base_code, rate, side)
        if code in _TAX_TO_BASE:
            taxes[key].append(amount)
        else:
            bases[key].append((line.id, amount))

    for key in bases.keys() | taxes.keys():
        base_code, rate, side = key
        code = _PREFIX[base_code] + DOMESTIC_RATES[rate]
        fail = f"Tosite {voucher.id}: {code} ({side}), "
        if len(bases[key]) != len(taxes[key]):
            raise ValueError(fail + "veroperusteiden ja verorivien lukumäärät eroavat.")

        # Kirja permits a one-cent difference for VAT split from a gross amount.
        # Use the formula only to check pairing, never as the reported amount.
        by_amount = Counter(taxes[key])
        expected = {line_id: (net * int(rate * 10) + 500) // 1000 for line_id, net in bases[key]}
        # Settle exact amounts first, but only when every base with that amount has
        # its own tax row. Otherwise the choice between the bases is still open.
        exact = {t for t, count in Counter(expected.values()).items() if by_amount[t] == count}
        rest = Counter({t: count for t, count in by_amount.items() if t not in exact})
        for line_id, tax in expected.items():
            if tax not in exact:
                candidates = [t for t in (tax - 1, tax, tax + 1) if t in rest]
                if len(candidates) != 1 or rest[candidates[0]] == 0:
                    raise ValueError(fail + f"viennin {line_id} verorivi ei ole yksiselitteinen.")
                tax = candidates[0]
                rest[tax] -= 1
            result[line_id] = (code, tax)
    return result
