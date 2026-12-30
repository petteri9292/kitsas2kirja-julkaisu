"""Check Kitsas before transfer. No Kirja installation required."""
from __future__ import annotations

import hashlib
import shutil
import tempfile
from collections import Counter
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

from . import kitsas
from .chart import read_chart
from .descriptions import is_purchase, partner_names, supplier_name, with_supplier
from .kitsas_reader import iter_attachments, iter_vouchers, source_snapshot, statement_ids
from .model import Voucher
from .notices import Preview, notices
from .target import RECEIPT_EXTENSIONS, source_settings, text, voucher_text
from .vat import map_vat


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def check_closed(path):
    # A previous read-only Windows client can leave an empty WAL and an SHM.
    # Never discard a nonempty log or try to checkpoint the user's database.
    for suffix in ("-wal", "-journal"):
        side = Path(str(path) + suffix)
        if side.exists() and side.stat().st_size:
            raise ValueError("Lähteessä on tapahtumaloki. Sulje Kitsas ja käytä ehjää kopiota.")


def _describe(voucher, names):
    name = supplier_name(names, voucher.partner_id, (line.partner_id for line in voucher.postings))
    if not name:
        return voucher, False
    title = with_supplier(voucher.description, name)
    lines = tuple(replace(line, description=with_supplier(line.description, name)
                          if line.description is not None else title) for line in voucher.postings)
    if len(title) > 1000 or any(len(line.description or "") > 1000 for line in lines):
        raise ValueError(f"Tosite {voucher.id}: toimittajalla täydennetty selite ylittää 1 000 merkkiä.")
    return replace(voucher, description=title, postings=lines), True


@dataclass
class Journal:
    period: tuple[str, str]
    vouchers: list[Voucher]
    taxes: dict[int, tuple[str, int]]
    opening: dict[str, int]
    suppliers: int
    missing_suppliers: int


def _validate_postings(voucher, chart):
    if len({line.line_no for line in voucher.postings}) != len(voucher.postings):
        raise ValueError(f"Tosite {voucher.id}: päällekkäiset rivinumerot.")
    for line in voucher.postings:
        if type(line.line_no) is not int or line.line_no < 0:
            raise ValueError(f"Vienti {line.id}: virheellinen rivinumero.")
        if line.date != voucher.date:
            raise ValueError(f"Vienti {line.id}: päivä eroaa tositteesta.")
        account = chart.get(str(line.account))
        if not account:
            raise ValueError(f"Vienti {line.id}: tili puuttuu tilikartasta.")
        if account.source_type == "T":
            raise ValueError(f"Vienti {line.id}: suora kirjaus laskennalliselle tulostilille.")


def _carry_forward(prior, voucher, chart, retained):
    """Only balance-sheet accounts and the net result survive the fiscal-year boundary."""
    for line in voucher.postings:
        account = chart[str(line.account)]
        code = retained if account.account_type in ("expense", "revenue") else account.code
        prior[code] += (line.debit_cents or 0) - (line.credit_cents or 0)


def _prepare_journal(source, period, first_end, chart, retained):
    names = partner_names(source, period)
    prior = Counter()
    vouchers = []
    taxes = {}
    suppliers = missing_suppliers = 0
    opening_date = None
    for v in iter_vouchers(source, include_attachments=False):
        if v.status < 100:
            continue
        if not isinstance(v.date, str) or str(date.fromisoformat(v.date)) != v.date:
            raise ValueError(f"Tosite {v.id}: päivä puuttuu tai on virheellinen.")
        if v.kind == 9010:
            if v.date > first_end:
                raise ValueError(f"Tosite {v.id}: mukana on uusi käsin tehty avaus.")
            if opening_date is not None:
                raise ValueError("Useita kirjattuja tilinavauksia. Tarkista lähde.")
            opening_date = v.date
        _validate_postings(v, chart)
        if v.date < period[0]:
            _carry_forward(prior, v, chart, retained)
            continue
        account_types = set()
        for line in v.postings:
            number = str(line.account)
            account = chart[number]
            account_types.add(account.source_type)
            text(line.description)
            if line.vat_code in (111, 221):
                required = "BL" if line.vat_code == 111 else "AL"
                if account.source_type != required:
                    raise ValueError(f"Vienti {line.id}: poikkeava ALV-tili {number}.")
        if (type(v.kind) is not int or (v.number is not None and type(v.number) is not int)
                or (v.series is not None and not isinstance(v.series, str))):
            raise ValueError(f"Tosite {v.id}: virheellinen tositelaji, numero tai sarja.")
        voucher_text(v)
        if is_purchase(v.kind, account_types):
            v, found = _describe(v, names)
            suppliers += int(found)
            missing_suppliers += int(not found)
        taxes.update(map_vat(v))
        vouchers.append(v)
    opening = dict(source.execute(
        "SELECT avain,arvo FROM Asetus WHERE avain IN ('Tilinavaus','TilinavausPvm')"))
    flag = str(opening.get("Tilinavaus", "")).strip().upper()
    if flag not in ("1", "ON", "TRUE", "0", "EI", "FALSE", ""):
        raise ValueError("Tuntematon tilinavauksen asetus.")
    if flag in ("1", "ON", "TRUE"):
        if not opening_date or opening.get("TilinavausPvm") not in (None, "", opening_date):
            raise ValueError("Tilinavaus puuttuu tai sen päivä eroaa asetuksista.")
    if sum(prior.values()) != 0:
        raise ValueError("Aiemmista tilikausista laskettu avaus ei ole tasapainossa.")
    balances = {code: value for code, value in sorted(prior.items()) if value}
    vouchers.sort(key=lambda v: (v.date, v.series or "", v.number or 0, v.id))
    return Journal(period, vouchers, taxes, balances, suppliers, missing_suppliers)


def check_receipts(source, links, ledger=None):
    expected = Counter()
    archived = statement_ids(source)
    total = source.execute("SELECT count(*) FROM Liite").fetchone()[0]
    for item in iter_attachments(source, links):
        target_id = links[item.voucher_id]
        key = (target_id, item.sha256_hex, item.mime_type)
        if expected[key]:
            raise ValueError(f"Tositteella {item.voucher_id} on kaksi identtistä liitettä.")
        if type(item.id) is not int or item.mime_type not in RECEIPT_EXTENSIONS:
            raise ValueError(f"Liitteen {item.id} tiedostomuoto ei ole Kirjan tukema.")
        if ledger is not None:
            ledger.attach(target_id, item)
        expected[key] += 1
    count = expected.total()
    return count, total - len(archived) - count, len(archived)


@dataclass
class Plan:
    accounts: list
    chart: dict
    journal: Journal
    settings: dict
    retained: str
    used: set
    stats: dict
    preview: Preview


def inspect_source(source):
    version = source.execute("SELECT arvo FROM Asetus WHERE avain='KpVersio'").fetchone()
    if version and str(version[0]) != "24":
        raise ValueError("Tuntematon Kitsas-tietokantaversio. Tarkista lähderakenne.")
    years = kitsas.periods(source)
    period = kitsas.selected_period(source, years)
    accounts = read_chart(source)
    chart = {a.code: a for a in accounts if not a.is_heading}
    retained = [a.code for a in chart.values() if a.source_type == "BE"]
    if len(retained) != 1:
        raise ValueError("Tarvitaan yksi BE-tili edellisten tilikausien tulokselle.")
    stats = kitsas.period_stats(source, period)
    journal = _prepare_journal(source, period, years[0][1], chart, retained[0])
    settings = dict(source.execute(
        "SELECT avain,arvo FROM Asetus WHERE avain IN ('Nimi','Ytunnus','Kotipaikka','AlvVelvollinen')"))
    _, registration, _ = source_settings(accounts, settings)
    vouchers = journal.vouchers
    codes = set(journal.opening) | {str(line.account) for v in vouchers for line in v.postings}
    stats["tileja"] = len(codes)
    count, skipped, archive_count = check_receipts(source, {v.id: v.id for v in vouchers})
    messages = notices(source, journal, chart, stats, any(chart[n].notes for n in codes),
                       registration, archive_count, skipped)
    preview = Preview(journal.period, stats["viimeinen"], stats["tositteet"], stats["viennit"],
                      count, len(journal.opening), journal.suppliers, messages)
    return Plan(accounts, chart, journal, settings, retained[0], codes, stats, preview)


def input_path(source):
    source = Path(source).resolve(strict=True)
    if source.suffix.lower() != ".kitsas":
        raise ValueError("Valitse .kitsas-tiedosto.")
    check_closed(source)
    return source


def copy_source(source, raw, before):
    shutil.copyfile(source, raw)
    check_closed(source)
    if before != digest(raw):
        raise ValueError("Lähde muuttui kopioitaessa.")


def verify_source(source, before):
    check_closed(source)
    if before != digest(source):
        raise ValueError("Lähde muuttui käsittelyn aikana.")
    check_closed(source)


def analyze(source: Path) -> Preview:
    """Optional read-only check, independent of the Kirja installation."""
    source = input_path(source)
    before = digest(source)
    with tempfile.TemporaryDirectory(prefix=".k2k-check-") as directory:
        raw = Path(directory) / "input.kitsas"
        copy_source(source, raw, before)
        with source_snapshot(raw) as db:
            preview = inspect_source(db).preview
    verify_source(source, before)
    return preview
