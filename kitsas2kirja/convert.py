"""One-way, checked conversion of an unmodified local Kitsas snapshot."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from . import audit, reconcile, statements
from .database import snapshot
from .kitsas_reader import source_snapshot
from .preflight import check_receipts, copy_source, digest, input_path, inspect_source, verify_source
from .target import Ledger

__all__ = ["Cancelled", "convert"]


class Cancelled(Exception):
    """The user declined the preview. No target was initialized."""


def build(source, ledger, *, plan=None):
    if plan is None:
        plan = inspect_source(source)
    accounts, chart, codes = plan.accounts, plan.chart, plan.used
    result_account, settings = plan.retained, plan.settings
    stats, journal = plan.stats, plan.journal
    rates = ledger.initialize(*journal.period, accounts, settings)
    statements.install(ledger, accounts)
    year = ledger.year_id(*journal.period)
    links = ledger.commit(year, journal, rates)
    opening, crosswalk = reconcile.voucher_check(
        ledger, year, journal.period[0], journal.vouchers, links, journal.taxes)
    report = reconcile.compare_year(source, ledger, year, journal.period, chart,
                                    result_account, opening, crosswalk)
    reconcile.same(len(links), stats["tositteet"], "kirjattujen tositteiden määrä")
    reconcile.same(sum(len(v.postings) for v in journal.vouchers), stats["viennit"], "vientimäärä")
    reconcile.same(sum((line.debit_cents or 0) for v in journal.vouchers for line in v.postings),
                   stats["debet_snt"], "kauden debetviennit")
    reconcile.same(sum((line.credit_cents or 0) for v in journal.vouchers for line in v.postings),
                   stats["kredit_snt"], "kauden kreditviennit")
    count, skipped, archive_count = check_receipts(source, links, ledger)
    ledger.seal()
    return dict(kirja=ledger.version, source=stats, accounts=len(chart), headings=len(accounts)-len(chart),
                retained=result_account, names={n: chart[n].name for n in sorted(codes)},
                receipts=count, skipped_receipts=skipped, archive_files=archive_count, years=[report],
                group_differences={n: [chart[n].source_group, chart[n].report_group]
                                   for n in sorted(codes) if chart[n].notes},
                notices=plan.preview.notices, warnings=ledger.warnings)


def _check_destination(output):
    sides = [Path(str(output) + s) for s in ("-wal", "-shm", "-journal")]
    if any(os.path.lexists(p) for p in (output, *sides)):
        raise FileExistsError("Samanniminen tiedosto tai sivutiedosto on jo olemassa.")


def convert(source: Path, output: Path, *, cli=None, confirm=None):
    """Publish only a checked ledger. Interactive callers confirm the exact plan used."""
    source = input_path(source)
    output = Path(output).absolute()
    if output.suffix.lower() != ".kirja":
        raise ValueError("Valitse uusi .kirja-tiedosto.")
    _check_destination(output)
    before = digest(source)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".k2k-") as directory:
        folder = Path(directory).resolve()
        raw = folder / "input.kitsas"
        copy_source(source, raw, before)
        with source_snapshot(raw) as db:
            plan = inspect_source(db)
            if confirm is not None:
                if not confirm(plan.preview):
                    raise Cancelled("Muunnos peruttiin.")
                verify_source(source, before)
                _check_destination(output)
            ledger = Ledger(folder / "output.kirja", cli)
            report = build(db, ledger, plan=plan)
            with snapshot(ledger.path) as finished:
                report["audit"] = audit.check(db, finished)
            counts = report["audit"]
            reconcile.same((counts["receipt_links"], counts["skipped_receipts"], counts["archive_files"]),
                           (report["receipts"], report["skipped_receipts"], report["archive_files"]),
                           "liitteiden jako")
        report.update(source_sha256=before, kirja_sha256=digest(ledger.path))
        verify_source(source, before)
        _check_destination(output)
        # Both operations fail if another writer creates the target after the check.
        if os.name == "nt":
            ledger.path.rename(output)
        else:
            os.link(ledger.path, output)
    return report
