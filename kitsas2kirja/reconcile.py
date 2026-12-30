"""Independent checks against Kitsas source rows and Kirja's own reports."""
import calendar
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from hashlib import sha256

from . import statements
from .target import cents, text, voucher_text


def same(got, expected, label):
    # These are accounting invariants. They must run even under python -O.
    if got != expected:
        raise ValueError(f"Täsmäytys epäonnistui: {label}.")


def check_chart(db, accounts):
    got = db.execute("""SELECT code,name,account_type,report_group,parent_code,
                        is_heading,default_vat_code,is_active FROM accounts""")
    expected = [(a.code, a.name, a.account_type, a.report_group, a.parent_code,
                 int(a.is_heading), a.default_vat_code, 1) for a in accounts]
    same(sorted(got), sorted(expected), "tilit ja otsikot")


def check_receipts(db, expected):
    got = Counter()
    for key, digest, body, size, mime in db.execute(
            "SELECT id,sha256_hex,content,byte_size,mime_type FROM receipts"):
        same(sha256(body).hexdigest(), digest, "liitteen tavut")
        same(len(body), size, "liitteen koko")
        linked = False
        for (voucher,) in db.execute("SELECT voucher_id FROM voucher_receipts WHERE receipt_id=?",
                                     (key,)):
            linked = True
            got[voucher, digest, mime] += 1
        if not linked:
            raise ValueError("Kohteessa on liite ilman tositetta.")
    same(got, expected, "liitteiden lukumäärä, sisältö tai tositelinkki")


def voucher_check(ledger, year, start, vouchers, links, taxes):
    """Match exact committed postings, including tax tags. Separate automatic openings."""
    originals = {links[v.id]: v for v in vouchers}
    crosswalk = []
    opening = []
    with ledger.connect() as db:
        rows = db.execute("""SELECT id,entry_date,description,reference,series_code,voucher_number
                             FROM vouchers WHERE fiscal_year_id=? ORDER BY voucher_number""", (year,))
        for index, (key, entry_date, desc, reference, series, number) in enumerate(rows, 1):
            same((series, number), ("MU", index), "tositesarja ja juokseva numero")
            lines = db.execute("""SELECT line_no,account_code,side,amount,description,vat_code,
                                  vat_amount,vat_rate FROM voucher_lines WHERE voucher_id=?
                                  ORDER BY line_no""", (key,)).fetchall()
            v = originals.pop(key, None)
            if v is None:
                same(entry_date, start, "automaattisen avauksen päivä")
                if opening or not lines or number != 1:
                    raise ValueError("Odottamaton ylimääräinen tosite.")
                for _, code, side, amount, _, tax, vat, rate in lines:
                    same((tax, vat, rate), (None, None, None), "avauksen ALV")
                    opening.append((code, cents(amount) * (1 if side == "debit" else -1)))
                continue
            label = f"Kitsas-tosite {v.id}"
            same((entry_date, desc, reference), (v.date, *voucher_text(v)), label)
            same(len(lines), len(v.postings), label + " / rivimäärä")
            for i, (line, row) in enumerate(zip(v.postings, lines, strict=True), 1):
                n, code, side, amount, detail, vat_code, vat, rate = row
                target_code, target_tax = taxes.get(line.id, (None, None))
                expected_rate = Decimal(str(line.vat_rate or 0)) if target_code else None
                same((n, code, side, cents(amount), detail, vat_code,
                      cents(vat) if vat is not None else None,
                      Decimal(rate) if rate is not None else None),
                     (i, str(line.account), "debit" if line.debit_cents else "credit",
                      line.debit_cents or line.credit_cents,
                      text(line.description) if line.description is not None else None,
                      target_code, target_tax, expected_rate), f"{label} / vienti {line.id}")
            crosswalk.append(dict(date=entry_date, id=v.id, series=v.series, number=v.number,
                                  kirja=f"{series}-{number:04d}", count=len(lines)))
    same(len(originals), 0, "puuttuvia tositteita")
    return opening, crosswalk


def vat_source(source, start, end):
    """Signed net and VAT from separate journal rows, never from converter output."""
    pairs = defaultdict(lambda: [0, 0])
    rows = source.execute("""
        SELECT v.alvkoodi, v.alvprosentti, sum(coalesce(v.debetsnt,0)-coalesce(v.kreditsnt,0))
        FROM Vienti v JOIN Tosite t ON v.tosite=t.id
        WHERE t.tila>=100 AND v.pvm BETWEEN ? AND ? AND coalesce(v.alvkoodi,0)<>0
        GROUP BY 1,2""", (start, end))
    for k, rate, net in rows:
        if k == 901:
            continue
        if k not in (11, 19, 21, 111, 221):
            raise ValueError(f"Tuntematon ALV-täsmäytyskoodi {k}.")
        kind = "purchase" if k in (21, 221) else "exempt" if k == 19 else "sales"
        entry = pairs[kind, Decimal(str(rate or 0))]
        entry[int(k in (111, 221))] += net if kind == "purchase" else -net
    return dict(pairs)


def check_vat(source, ledger, year, start, end):
    report = ledger.report(year, "alv", "--start", start, "--end", end)
    expected = vat_source(source, start, end)
    got = {(r["direction"], Decimal(r["rate"])): [cents(r["tax_base"]), cents(r["vat_amount"])]
           for r in report["rows"]}
    label = f"ALV {start} – {end}"
    same(len(got), len(report["rows"]), label + " / koodit")
    same(got, expected, label + " / veroperusteet ja verot")
    sales = sum(v[1] for (kind, _), v in expected.items() if kind == "sales")
    purchases = sum(v[1] for (kind, _), v in expected.items() if kind == "purchase")
    zero = expected.get(("exempt", Decimal(0)), [0, 0])[0]
    same([cents(report[key]) for key in ("total_sales_vat", "total_deductible_vat",
                                         "net_vat_payable")],
         [sales, purchases, sales - purchases], label + " / nettomäärä")
    fields = Counter()
    for r in report["vat_return"]:
        fields[r["field"]] += cents(r["amount"])
    same(fields["zero_rated_sales"], zero, label + " / nollaverokanta")
    same(fields["domestic_sales_vat"], sales, label + " / myynnin vero")
    same(fields["deductible_vat"], purchases, label + " / vähennys")
    same(fields["net_vat"], sales - purchases, label + " / tilitettävä vero")
    return dict(start=start, end=end, sales=sales, purchases=purchases, net=sales-purchases,
                zero=zero, rows={r["vat_code"]: [cents(r["tax_base"]), cents(r["vat_amount"])]
                                 for r in report["rows"]})


def source_totals(source, start, end, retained):
    # Kitsas saldotroute.cpp: prior balance accounts carry forward, prior P&L
    # accumulates in the BE account. Kirja posts the same amounts explicitly.
    prior = Counter()
    movement = {}
    totals = source.execute("""
        SELECT CAST(v.tili AS TEXT), v.pvm < ?,
               sum(coalesce(v.debetsnt,0)),sum(coalesce(v.kreditsnt,0))
        FROM Vienti v JOIN Tosite t ON t.id=v.tosite
        WHERE t.tila>=100 AND v.pvm<=? GROUP BY 1,2""", (start, end))
    for code, before, d, c in totals:
        if before:
            prior[code if code[0] < '3' else retained] += d - c
        else:
            movement[code] = (d, c)
    return {k: v for k, v in prior.items() if v}, movement


def check_statement_lines(pnl, bs, balances, profit):
    """Zero grand-total differences cannot prove that offsetting rows survived."""
    for parts, digits, name in (
        (bs["asset_sections"], "1", "vastaavaa"),
        (bs["equity_and_liability_sections"], "2", "vastattavaa"),
        (pnl["operating_sections"] + [pnl["financial_section"], pnl["tax_section"]],
         "3456789", "tuloslaskelma"),
    ):
        expected = [(n, v if digits == "1" else -v) for n, v in balances.items()
                    if n[0] in digits and v]
        if digits == "2" and profit:
            expected.append(("TULOS", profit))
        got = [(line["account_code"], cents(line["amount"]))
               for group in parts for line in group["lines"]]
        same(Counter(got), Counter(expected), f"{name} / tilirivit")


def compare_year(source, ledger, year, dates, chart, retained, opening, crosswalk):
    start, end = dates
    label = f"tilikausi {start} – {end}"
    prior, movement = source_totals(source, start, end, retained)
    same(Counter(opening), Counter(prior.items()),
         label + " / avauksen yksittäiset viennit")
    od, oc = Counter(), Counter()
    for code, value in opening:
        if code[0] >= "3":
            raise ValueError("Automaattisessa tilinavauksessa on tuloslaskelmatili.")
        od[code] += max(value, 0)
        oc[code] += max(-value, 0)
    net = {k: od[k] - oc[k] for k in od if od[k] != oc[k]}
    same(net, prior, label + " / tilinavaus")
    actual = ledger.report(year, "paakirja")["accounts"]
    accounts = {row["account_code"]: row for row in actual}
    same(set(accounts), set(od) | set(movement), label + " / käytetyt tilit")
    same(len(accounts), len(actual), label + " / pääkirjan tilimäärä")
    balances, results = {}, {}
    for code, row in accounts.items():
        d, c = movement.get(code, (0, 0))
        signed = 1 if chart[code].account_type in ("asset", "expense") else -1
        balance = prior.get(code, 0) + d - c
        got_d = cents(row["total_debit"]) - od[code]
        got_c = cents(row["total_credit"]) - oc[code]
        got_balance = cents(row["closing_balance"]) * signed
        same((got_d, got_c, got_balance), (d, c, balance), f"{label} / tili {code}")
        balances[code] = balance
        results[code] = dict(opening=prior.get(code, 0), debit=d, credit=c, balance=balance,
                             kirja_debit=got_d, kirja_credit=got_c, kirja_balance=got_balance)

    profit = -sum(v for k, v in balances.items() if k[0] >= "3")
    assets = sum(v for k, v in balances.items() if k.startswith("1"))
    pnl = ledger.report(year, "tuloslaskelma")
    bs = ledger.report(year, "tase")
    check_statement_lines(pnl, bs, balances, profit)
    same(cents(pnl["net_profit"]), profit, label + " / tulos")
    same(cents(bs["current_period_profit"]), profit, label + " / taseen tulos")
    same((cents(bs["total_assets"]), cents(bs["total_equity_and_liabilities"]), bs["is_balanced"]),
         (assets, assets, True), label + " / tase")
    custom = statements.check(ledger, year, chart, balances)
    for name, value in (("Tilikauden tulos", profit), ("Vastaavaa yhteensä", assets),
                        ("Vastattavaa yhteensä", assets)):
        same(custom.get(name, 0), value, label + " / " + name)
    vat = check_vat(source, ledger, year, start, end)
    months = []
    # Check every month containing postings, including months without VAT.
    for (month,) in source.execute("""SELECT DISTINCT substr(v.pvm,1,7) FROM Vienti v
            JOIN Tosite t ON v.tosite=t.id WHERE t.tila>=100 AND v.pvm BETWEEN ? AND ?
            ORDER BY 1""", (start, end)):
        first = date.fromisoformat(month + "-01")
        last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
        months.append(check_vat(source, ledger, year, max(start, str(first)), min(end, str(last))))
    return dict(start=start, end=end, accounts=results, profit=profit, assets=assets,
                opening_lines=len(opening), vouchers=crosswalk, vat=vat, months=months, groups=custom)
