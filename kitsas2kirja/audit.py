"""Re-read both closed databases without relying on the writer's id map or its totals."""
from collections import Counter, defaultdict
from decimal import Decimal
import json

from . import kitsas, statements
from .chart import read_chart
from .database import fingerprint
from .descriptions import is_purchase, partner_names, supplier_name, with_supplier
from .kitsas_reader import iter_attachments, statement_ids
from .reconcile import check_chart, check_receipts, same, source_totals
from .target import SCHEMA, cents, text
from .vat import DOMESTIC_RATES


def _organization(src, dst, chart):
    settings = dict(src.execute("SELECT avain,arvo FROM Asetus"))
    registered = str(settings.get("AlvVelvollinen", "")).strip().upper()
    if registered not in ("ON", "EI", "1", "0", "TRUE", "FALSE", ""):
        raise ValueError("Tuntematon ALV-rekisteröinnin asetus.")
    same(dst.execute("""SELECT name,business_id,domicile,vat_registered,currency,
                        single_series_code FROM organization""").fetchall(),
         [(text(settings.get("Nimi")).strip(), settings.get("Ytunnus") or None,
           settings.get("Kotipaikka") or None, int(registered in ("ON", "TRUE", "1")),
           "EUR", "MU")], "yritystiedot, valuutta ja sarja")
    for kind, direction in (("AL", "purchase"), ("BL", "sales"), ("BL", "reverse_charge")):
        codes = [a.code for a in chart if not a.is_heading and a.source_type == kind]
        configured = dst.execute("SELECT DISTINCT vat_account_code FROM vat_codes WHERE direction=?",
                                 (direction,)).fetchall()
        if len(codes) != 1 or configured != [(codes[0],)]:
            raise ValueError(f"Väärä ALV-tili ({kind}).")
    active = {code: (Decimal(rate), direction) for code, rate, direction in dst.execute(
        "SELECT code,rate,direction FROM vat_codes WHERE is_active=1")}
    for rate, suffix in DOMESTIC_RATES.items():
        same(active.get("OSTO" + suffix), (rate, "purchase"), "ostojen ALV-asetus")
        same(active.get("ALV" + suffix), (rate, "sales"), "myynnin ALV-asetus")
    same(active.get("ALV0"), (0, "exempt"), "nollaverokannan asetus")


def _template(dst, accounts):
    expected = statements.definition(accounts)
    # Kirja serializes the default sign setting explicitly on import.
    for row in expected["rows"]:
        row["turn_sign"] = False
    records = dst.execute("SELECT name,definition FROM report_templates").fetchall()
    same([(name, json.loads(body)) for name, body in records],
         [(statements.NAME, expected)], "raporttipohja ja tilialueet")


def _check_lines(original_rows, actual, size, posted, kind, supplier, title, where):
    same((len(actual), size), (len(original_rows), len(original_rows)), where + " / vientimäärä")
    tax_rows, attributed = Counter(), Counter()
    for source_row, target_row in zip(original_rows, actual, strict=True):
        dt, account, dr, cr, desc, vat, rate, _partner, _account_type = source_row
        signed = (dr or 0) - (cr or 0)
        k, amount, detail, tag, percent, tax = target_row
        expected_desc = title if supplier else None
        if desc is not None:
            expected_desc = text(with_supplier(desc, supplier))
        same((dt, str(account), signed, expected_desc),
             (posted, k, amount, detail), where + " / päivä, tili, puoli, määrä ja selite")
        if vat in (11, 19, 21):
            expected = "ALV" if vat in (11, 19) else "OSTO"
            prefix = expected + ("0" if vat == 19 else
                                 format(Decimal(str(rate)).normalize(), "f").replace(".", ""))
            if tax is None or percent is None:
                raise ValueError(where + " / puuttuva ALV-määrä")
            value = cents(tax)
            rate = Decimal(str(rate or 0))
            same((tag, Decimal(percent)), (prefix, rate), where + " / ALV")
            if vat == 19:
                same((rate, value), (0, 0), where + " / nollaverokanta")
            else:
                expected_tax = (abs(signed) * int(rate * 10) + 500) // 1000
                if value <= 0 or abs(value - expected_tax) > 1:
                    raise ValueError(where + " / veroperuste ja vero eivät vastaa toisiaan.")
                attributed[vat, rate, signed > 0, value] += 1
        else:
            same((tag, percent, tax), (None, None, None), where + " / ylimääräinen ALV")
            if vat in (111, 221):
                tax_rows[11 if vat == 111 else 21, Decimal(str(rate)), signed > 0, abs(signed)] += 1
            elif vat not in (0, None) and not (kind == 9100 and vat == 901):
                raise ValueError(where + " / tuntematon ALV-koodi")
    same(attributed, tax_rows, where + " / ALV-vientien kohdistus")


def _index(src, dst, period):
    origins = {}
    for key, label, fy, state, source in dst.execute(
            "SELECT committed_voucher_id,notes,fiscal_year_id,status,source FROM staged_vouchers"):
        same((state, source), ("committed", "kitsas2kirja"), "luonnoksen tila ja alkuperä")
        if not key or key in origins:
            raise ValueError("Luonnoksen tositelinkki puuttuu tai toistuu.")
        origins[key] = (label, fy)
    lines = defaultdict(list)
    for key, num, code, side, amt, desc, vat, rate, tax in dst.execute("""
            SELECT voucher_id,line_no,account_code,side,amount,description,vat_code,vat_rate,vat_amount
            FROM voucher_lines ORDER BY voucher_id,line_no"""):
        if side not in ("debit", "credit") or cents(amt) <= 0:
            raise ValueError("Väärä viennin puoli tai summa.")
        same(num, len(lines[key]) + 1, "viennin rivinumero")
        signed = cents(amt) if side == "debit" else -cents(amt)
        lines[key].append((code, signed, desc, vat, rate, tax))
    source_lines = defaultdict(list)
    for row in src.execute("""SELECT v.tosite,v.pvm,v.tili,v.debetsnt,v.kreditsnt,v.selite,
                           v.alvkoodi,v.alvprosentti,v.kumppani,a.tyyppi
                           FROM Vienti v JOIN Tosite t ON t.id=v.tosite JOIN Tili a ON a.numero=v.tili
                           WHERE t.tila>=100 AND t.pvm BETWEEN ? AND ?
                           ORDER BY v.tosite,v.rivi,v.id""", period):
        source_lines[row[0]].append(row[1:])
    return origins, lines, source_lines


def _check_opening(start, fy, vouchers, origins, lines, prior):
    if not prior:
        return
    if not vouchers:
        raise ValueError("Tilinavaus puuttuu.")
    key, day, series, number, title, reference, size = vouchers.pop(0)
    same((day, series, number, title, reference, size),
         (start, "MU", 1, "Tilinavaus – Kitsas", f"Kitsas {start}", len(prior)), "avaustosite")
    same(origins.pop(key, None), ("Kitsas tilinavaus", fy), "avauksen alkuperä")
    rows = lines.pop(key, [])
    same([(code, signed) for code, signed, *_ in rows], sorted(prior.items()), "avausrivit")
    if any(row[3:] != (None, None, None) for row in rows):
        raise ValueError("Avauksessa on veromerkintä.")


def _journal(src, dst, retained, period):
    start, end = period
    same(dst.execute("SELECT start_date,end_date,status FROM fiscal_years").fetchall(),
         [(start, end, "open")], "tilikausi ja lukitus")
    same(dst.execute("SELECT count(*) FROM vat_periods").fetchone()[0], 0, "ALV-lukitukset")
    same(dst.execute("SELECT count(*) FROM vouchers WHERE corrects_voucher_id IS NOT NULL")
         .fetchone()[0], 0, "ylimääräiset korjauslinkit")
    fy, = dst.execute("SELECT id FROM fiscal_years").fetchone()
    origins, lines, source_lines = _index(src, dst, period)
    vouchers = dst.execute("""SELECT id,entry_date,series_code,voucher_number,description,
                            reference,line_count FROM vouchers WHERE fiscal_year_id=?
                            ORDER BY voucher_number""", (fy,)).fetchall()
    prior, _ = source_totals(src, start, end, retained)
    _check_opening(start, fy, vouchers, origins, lines, prior)
    originals = src.execute("""SELECT id,pvm,sarja,tunniste,otsikko,viite,kumppani,tyyppi
                               FROM Tosite WHERE tila>=100 AND pvm BETWEEN ? AND ?
                               ORDER BY pvm,coalesce(sarja,''),coalesce(tunniste,0),id""", period).fetchall()
    same(len(vouchers), len(originals), f"tositemäärä {start}")
    partners = partner_names(src, period)
    links = {}
    suppliers = 0
    first = 2 if prior else 1
    for num, (original, got) in enumerate(zip(originals, vouchers, strict=True), first):
        sid, day, series, number, title, ref, partner, kind = original
        key, posted, code, ordinal, label, reference, size = got
        where = f"Kitsas {sid} / {start} MU-{num:04d}"
        fallback = f"Kitsas {series or ''}{number if number is not None else ''} (id {sid})"
        rows = source_lines.pop(sid, [])
        supplier = None
        if is_purchase(kind, {row[-1] for row in rows}):
            supplier = supplier_name(partners, partner, (row[-2] for row in rows))
            suppliers += int(bool(supplier))
        expected_title = text(with_supplier(title, supplier)).strip() or fallback
        same(origins.pop(key, None), (f"Kitsas id {sid}", fy), where + " / alkuperä")
        same((posted, code, ordinal, label, reference),
             (day, "MU", num, expected_title, text(ref).strip() or fallback),
             where + " / tunniste ja tekstit")
        links[sid] = key
        _check_lines(rows, lines.pop(key, []), size, posted, kind, supplier, expected_title, where)
    if origins or lines or source_lines:
        raise ValueError("Kohdistamattomia tositteita tai vientejä.")
    return links, len(prior), suppliers


def _attachments(src, dst, links, period):
    archive = statement_ids(src)
    omitted = src.execute("""SELECT count(*) FROM Liite l JOIN Tosite t ON l.tosite=t.id
                              WHERE t.tila<100 OR t.pvm NOT BETWEEN ? AND ?""", period).fetchone()[0]
    expected = Counter()
    size = 0
    for item in iter_attachments(src, links):
        expected[links[item.voucher_id], item.sha256_hex, item.mime_type] += 1
        size += len(item.content)
    same(src.execute("SELECT count(*) FROM Liite").fetchone()[0],
         expected.total() + omitted + len(archive), "lähteen liitteiden kohdistus")
    check_receipts(dst, expected)
    return dict(receipt_links=expected.total(), receipt_bytes=size, archive_files=len(archive),
                skipped_receipts=omitted)


def check(src, dst):
    """Check a new, unedited transfer against the source, ignoring the writer's id map."""
    same(fingerprint(dst), SCHEMA, "Kirjan tietokantarakenne")
    period = kitsas.selected_period(src, kitsas.periods(src))
    stats = kitsas.period_stats(src, period)
    accounts = read_chart(src)
    check_chart(dst, accounts)
    _template(dst, accounts)
    retained = [a.code for a in accounts if not a.is_heading and a.source_type == "BE"]
    same(len(retained), 1, "edellisten tilikausien tulostili")
    _organization(src, dst, accounts)
    links, opening_lines, suppliers = _journal(src, dst, retained[0], period)
    same(len(links), stats["tositteet"], "lähdetositteet")
    same(dst.execute("SELECT count(*) FROM vouchers").fetchone()[0],
         len(links) + bool(opening_lines), "valmiin tiedoston tositemäärä")
    same(dst.execute("SELECT count(*) FROM voucher_lines").fetchone()[0],
         stats["viennit"] + opening_lines, "valmiin tiedoston vientimäärä")
    metrics = _attachments(src, dst, links, period)
    metrics.update(vouchers=len(links), postings=stats["viennit"], period=period,
                   opening_lines=opening_lines, suppliers=suppliers)
    return metrics
