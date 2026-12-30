"""Only the verified Kirja CLI creates ledgers and commits immutable postings.

SQLite writes are limited to initial chart, VAT and organization settings,
and pending drafts in a disposable database. Never edit an existing ledger.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from .database import fingerprint

# Both tested releases use the same schema. Keep the structure check independent
# of the version string, including for a CLI explicitly supplied by the user.
SCHEMA = "4ef9929087262a5486f4d5695a82be4e355ba79efb1b60153244f93da6c9b29d"
RECEIPT_EXTENSIONS = {"application/pdf": ".pdf", "image/jpeg": ".jpg", "image/png": ".png"}
WIN64 = {
    "kirja 0.27.0": "861e39056a5e5574f9fac56d99000a21633258c1628c92e88c5d506f840991f4",
    "kirja 0.23.3": "33ffe4536c0ed2471a9a17a4a7b68a12ff16c6967d516e8fdaec1dd4a3002f5b",
}
TOOLS = Path(__file__).resolve().parents[1] / "tools"


def local_windows_cli(program=None):
    preferred = TOOLS / "kirja-0.27.0.exe"
    if program is None:
        program = preferred if preferred.is_file() else TOOLS / "kirja.exe"
    if not program.is_file():
        raise ValueError("Kirja CLI puuttuu. Anna --cli tai aseta KIRJA_CLI.")
    with program.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    allowed = (WIN64["kirja 0.27.0"],) if program == preferred else WIN64.values()
    if digest not in allowed:
        raise ValueError("Paikallisen Kirja-työkalun tarkistussumma ei täsmää.")
    return program


def executable(cli):
    explicit = cli or os.getenv("KIRJA_CLI")
    if explicit:
        program = Path(explicit).resolve()
        if os.name == "nt" and program.parent == TOOLS:
            return local_windows_cli(program)
    elif os.name == "nt":
        return local_windows_cli()
    elif path := shutil.which("kirja"):
        program = Path(path).resolve()
    else:
        raise ValueError("Kirja CLI puuttuu. Anna --cli tai aseta KIRJA_CLI.")
    if not program.is_file():
        raise ValueError("Kirja CLI -tiedostoa ei löydy.")
    return program


def cents(value):
    # Do not let the decimal context silently round a sub-cent tail to zero.
    if not isinstance(value, (str, int, Decimal)) or isinstance(value, bool):
        raise ValueError("Kirjan rahamäärä ei ole kokonaisia senttejä.")
    raw = str(value)
    if not re.fullmatch(r"-?[0-9]{1,28}(?:\.[0-9]{1,2}0*)?", raw):
        raise ValueError("Kirjan rahamäärä ei ole kokonaisia senttejä.")
    units, _, fraction = raw.lstrip("-").partition(".")
    return (-1 if raw.startswith("-") else 1) * (int(units) * 100 + int((fraction + "00")[:2]))


def euros(amount):
    if type(amount) is not int or amount < 0:
        raise ValueError("Vientimäärä ei ole positiivisia senttejä.")
    return f"{amount // 100}.{amount % 100:02d}"


def text(value):
    # Kirja requires single-line text for new vouchers.
    if value is not None and not isinstance(value, str):
        raise ValueError("Kirjauksessa on virheellinen tekstikenttä.")
    return re.sub(r"[\x00-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069]", " ", value or "")


def voucher_text(v):
    link = f"Kitsas {v.series or ''}{v.number if v.number is not None else ''} (id {v.id})"
    return text(v.description).strip() or link, text(v.reference).strip() or link


def source_settings(accounts, settings):
    name = text(settings.get("Nimi")).strip()
    if not name:
        raise ValueError("Asetus.Nimi puuttuu.")
    vat = str(settings.get("AlvVelvollinen", "")).strip().upper()
    if vat not in ("ON", "EI", "1", "0", "TRUE", "FALSE", ""):
        raise ValueError("Tuntematon ALV-rekisteröinnin asetus.")
    # Use explicit Kitsas AL/BL account types for future VAT postings.
    mapping = {}
    for kind, standard in (("AL", "1763"), ("BL", "2939")):
        options = [a.code for a in accounts if a.source_type == kind and not a.is_heading]
        if len(options) == 1:
            mapping[standard] = options[0]
        else:
            raise ValueError(f"ALV-tiliä {kind} ei voida valita yksikäsitteisesti.")
    return name, vat, mapping


class Ledger:
    def __init__(self, path: Path, cli=None):
        self.path = path
        self.cli = executable(cli)
        self.warnings = []
        self.version = self.run("--version").strip()
        if self.version not in WIN64:
            raise ValueError(f"Tuntematon Kirja-versio. Testatut versiot ovat {', '.join(WIN64)}.")

    def run(self, *args):
        p = subprocess.run([self.cli, *args], capture_output=True, stdin=subprocess.DEVNULL,
                           encoding="utf-8", errors="replace", timeout=600,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if p.returncode:
            raise ValueError(f"Kirja CLI ({args[0]}): {p.stderr.strip()[:800] or p.stdout[:400]}")
        if p.stderr.strip():
            self.warnings.extend(p.stderr.strip().splitlines())
        return p.stdout

    @contextmanager
    def connect(self, *, write=False):
        if not self.path.is_file():
            raise ValueError("Väliaikainen kirjanpito puuttuu.")
        mode = "rw" if write else "ro"
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=" + mode, uri=True)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            if fingerprint(db) != SCHEMA:
                raise ValueError("Tuntematon Kirja-tiedostomuoto. Muunnos keskeytettiin.")
            with db:
                yield db

    def initialize(self, start, end, accounts, settings):
        if self.path.exists():
            raise ValueError("Kohde on jo olemassa.")
        self.run("init", self.path, "--org", "Kitsas", "--fy-start", start, "--fy-end", end)
        with self.connect(write=True) as db:
            if db.execute("SELECT EXISTS(SELECT 1 FROM vouchers)").fetchone()[0]:
                raise ValueError("Kirjan luoma tietokanta ei ole tyhjä.")
            name, vat, mapping = source_settings(accounts, settings)
            if not vat:
                self.warnings.append("ALV-rekisteröintitieto puuttui, oletuksena ei. Tarkista asetukset.")
            db.execute("""UPDATE organization SET name=?,business_id=?,domicile=?,vat_registered=?
                          WHERE id=1""", (name, settings.get("Ytunnus") or None,
                                          settings.get("Kotipaikka") or None,
                                          int(vat in ("ON", "1", "TRUE"))))
            db.execute("DELETE FROM accounts")
            db.executemany("""INSERT INTO accounts
                (code,name,account_type,parent_code,is_heading,default_vat_code,report_group,is_active)
                VALUES (?,?,?,?,?,?,?,1)""", [
                    (a.code, a.name, a.account_type, a.parent_code, int(a.is_heading),
                     a.default_vat_code, a.report_group) for a in accounts])
            db.execute("""UPDATE vat_codes SET vat_account_code=CASE vat_account_code
                          WHEN '1763' THEN ? WHEN '2939' THEN ? END
                          WHERE vat_account_code IN ('1763','2939')""",
                       (mapping["1763"], mapping["2939"]))
            for direction, code in (("purchase", "1763"), ("sales", "2939")):
                configured = {r[0] for r in db.execute(
                    "SELECT vat_account_code FROM vat_codes WHERE direction=?", (direction,))}
                if configured != {mapping[code]}:
                    raise ValueError("Kirjan käyttämät ALV-tilit eivät täsmää.")
            return dict(db.execute("SELECT code,rate FROM vat_codes WHERE is_active=1"))

    def year_id(self, start, end):
        with self.connect() as db:
            (year_id,) = db.execute("SELECT id FROM fiscal_years WHERE start_date=? AND end_date=?",
                                    (start, end)).fetchone()
            return year_id

    def commit(self, year_id, journal, rates):
        """Stage the opening first, then the original vouchers, all in one transaction."""
        if not journal.opening and not journal.vouchers:
            return {}
        now = datetime.now(timezone.utc)
        keys = {}

        def draft(db, source_id, day, description, reference, note):
            key = "sv-" + str(uuid4())
            timestamp = (now + timedelta(microseconds=len(keys))).isoformat(timespec="microseconds")
            keys[key] = source_id
            db.execute("""INSERT INTO staged_vouchers
                (id,fiscal_year_id,series_code,entry_date,description,reference,source,notes,
                 status,created_at,updated_at) VALUES (?,?,'MU',?,?,?,'kitsas2kirja',?,
                 'pending',?,?)""", (key, year_id, day, description, reference, note, timestamp, timestamp))
            return key

        with self.connect(write=True) as db:
            if journal.opening:
                start = journal.period[0]
                key = draft(db, None, start, "Tilinavaus – Kitsas", f"Kitsas {start}", "Kitsas tilinavaus")
                for n, (account, balance) in enumerate(journal.opening.items(), 1):
                    side = "debit" if balance > 0 else "credit"
                    db.execute("""INSERT INTO staged_voucher_lines
                        (id,staged_voucher_id,line_no,account_code,side,amount)
                        VALUES (?,?,?,?,?,?)""",
                               ("svl-" + str(uuid4()), key, n, account, side, euros(abs(balance))))
            for v in journal.vouchers:
                key = draft(db, v.id, v.date, *voucher_text(v), f"Kitsas id {v.id}")
                for n, line in enumerate(v.postings, 1):
                    code, tax = journal.taxes.get(line.id, (None, None))
                    if code and (code not in rates or Decimal(rates[code]) != Decimal(str(line.vat_rate or 0))):
                        raise ValueError(f"Vienti {line.id}: Kirjan verokanta ei täsmää.")
                    amount = line.debit_cents or line.credit_cents
                    db.execute("""INSERT INTO staged_voucher_lines
                        (id,staged_voucher_id,line_no,account_code,side,amount,description,
                         vat_code,vat_rate,vat_amount) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                               ("svl-" + str(uuid4()), key, n, str(line.account),
                                "debit" if line.debit_cents else "credit", euros(amount),
                                text(line.description) if line.description is not None else None,
                                code, rates.get(code), euros(tax) if code else None))
        self.run("draft", "commit", self.path, "--all", "--fy", year_id, "--yes")
        with self.connect() as db:
            rows = db.execute(
                """SELECT id,committed_voucher_id FROM staged_vouchers
                   WHERE fiscal_year_id=? AND status='committed'""", (year_id,)).fetchall()
            if {k for k, _ in rows} != keys.keys():
                raise ValueError("Vahvistetut luonnokset eivät vastaa lähetettyä erää.")
            ids = {keys[k]: value for k, value in rows}
        if len(set(ids.values())) != len(keys) or None in ids.values():
            raise ValueError("Kaikkia tositteita ei kirjattu täsmälleen kerran.")
        ids.pop(None, None)  # A calculated opening cannot receive a source attachment.
        return ids

    def attach(self, voucher_id, item):
        if type(item.id) is not int:
            raise ValueError("Liitteen lähdetunniste ei ole kokonaisluku.")
        ext = RECEIPT_EXTENSIONS.get(item.mime_type)
        if not ext:
            raise ValueError(f"Liitteen {item.id} tiedostomuoto ei ole Kirjan tukema.")
        # Never let a source filename choose the destination path.
        folder = self.path.parent / "receipts"
        folder.mkdir(exist_ok=True)
        name = re.sub(r'[^\w.() -]', '_', item.filename or "").strip(" .")
        name = Path(name).stem[:75].strip(" .") if name else "liite"
        path = folder / f"{item.id}-{name}{ext}"
        with path.open("xb") as f:
            f.write(item.content)
        try:
            self.run("receipt", "attach", self.path, "--voucher", voucher_id, "--input", path)
        finally:
            path.unlink()

    def report(self, fy, name, *options, custom=False):
        flag = "--template" if custom else "--type"
        return json.loads(self.run("report", self.path, flag, name, "--format", "json",
                                   "--fy", fy, *options))

    def seal(self):
        self.run("check", self.path)
        with self.connect(write=True) as db:
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Kohteessa on viiteavainvirhe.")
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("Kohteen SQLite-eheystarkistus epäonnistui.")
            if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
                raise ValueError("Kirjan kohdetiedosto on käytössä.")
