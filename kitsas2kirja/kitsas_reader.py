"""Lossless reader for the three Kitsas voucher tables."""
from collections import defaultdict
from collections.abc import Iterator
from datetime import date
from sqlite3 import Connection

from .database import snapshot
from .model import Attachment, Posting, Voucher

# Keep the adapter explicit. A new source column must not disappear silently.
FIELDS = {
    "Tosite": dict(id="id", pvm="date", tyyppi="kind", tila="status",
                   tunniste="number", sarja="series", otsikko="description",
                   kumppani="partner_id", laskupvm="invoice_date", erapvm="due_date",
                   viite="reference", json="metadata"),
    "Vienti": dict(id="id", rivi="line_no", tosite="voucher_id", tyyppi="kind",
                   pvm="date", tili="account", kohdennus="allocation_id",
                   selite="description", debetsnt="debit_cents", kreditsnt="credit_cents",
                   eraid="balance_item_id", alvprosentti="vat_rate", alvkoodi="vat_code",
                   kumppani="partner_id", jaksoalkaa="period_start", jaksoloppuu="period_end",
                   arkistotunnus="archive_id", json="metadata"),
    "Liite": dict(id="id", tosite="voucher_id", nimi="filename", roolinimi="role",
                  tyyppi="mime_type", sha="source_hash", data="content",
                  luotu="created_at", json="metadata"),
}


def statement_ids(db: Connection) -> set[int]:
    """Kitsas stores TP and TPTEKSTI under /liitteet/0/ by fiscal year end."""
    rows = db.execute("SELECT id,roolinimi,tyyppi FROM Liite WHERE tosite=0").fetchall()
    if not rows:
        return set()
    if db.execute("SELECT 1 FROM Tosite WHERE id=0").fetchone():
        raise ValueError("Tosite 0 on ristiriidassa tilinpäätösarkiston kanssa.")
    ends = {r[0] for r in db.execute("SELECT loppuu FROM Tilikausi")}
    types = {"TP": "application/pdf", "TPTEKSTI": "text/plain"}
    roles = set()
    for key, role, mime in rows:
        prefix, _, end = (role if isinstance(role, str) else "").partition("_")
        if (prefix not in types or mime != types[prefix] or role in roles
                or end not in ends or date.fromisoformat(end).isoformat() != end):
            raise ValueError(f"Liite {key}: tuntematon tilinpäätösliite tai tositelinkki puuttuu.")
        roles.add(role)
    return {row[0] for row in rows}


def _archive_references(db):
    # Permit only the exact foreign key and row used by the Kitsas archive.
    for fk, seq, table, column, target, *_ in db.execute("PRAGMA foreign_key_list(Liite)"):
        if (seq, table, column, target) == (0, "Tosite", "tosite", "id"):
            for key in statement_ids(db):
                yield ("Liite", key, "Tosite", fk)


def source_snapshot(path):
    return snapshot(path, permitted_references=_archive_references)


def _row(db, table, key):
    fields = FIELDS[table]
    row = db.execute(f"SELECT {','.join(fields)} FROM {table} WHERE id=?", (key,)).fetchone()
    if row is None:
        raise ValueError(f"{table}: tietue puuttuu.")
    return dict(zip(fields.values(), row, strict=True))


def _attachment(db, key):
    item = Attachment(**_row(db, "Liite", key))
    if not isinstance(item.content, bytes):
        raise ValueError("Liitteen binäärisisältö puuttuu.")
    digest = item.source_hash
    if isinstance(digest, bytes):
        digest = digest.hex() if len(digest) == 32 else digest.decode("ascii", "replace")
    if not isinstance(digest, str) or digest.lower() != item.sha256_hex:
        raise ValueError("Liitteen SHA-256 puuttuu tai ei täsmää.")
    return item


def iter_attachments(db: Connection, voucher_ids) -> Iterator[Attachment]:
    """Never load the bodies of historical, unposted or archived documents."""
    for key, parent in db.execute("SELECT id,tosite FROM Liite ORDER BY id"):
        if parent in voucher_ids:
            yield _attachment(db, key)


def iter_vouchers(db: Connection, *, include_attachments=True) -> Iterator[Voucher]:
    """Include deleted records. In a two-pass conversion load BLOBs separately."""
    for table, fields in FIELDS.items():
        columns = db.execute("SELECT name,pk FROM pragma_table_info(?)", (table,)).fetchall()
        if {c for c, _ in columns} != set(fields) or [c for c, pk in columns if pk] != ["id"]:
            raise ValueError(f"{table}: tuntematon tietokantarakenne.")
    keys = [r[0] for r in db.execute("SELECT id FROM Tosite ORDER BY id")]
    parents = set(keys)
    lines = defaultdict(list)
    files = defaultdict(list)
    archived = statement_ids(db)
    for table, index, order in (("Vienti", lines, "rivi,id"), ("Liite", files, "id")):
        for parent, key in db.execute(f"SELECT tosite,id FROM {table} ORDER BY {order}"):
            if table == "Liite" and key in archived:
                continue
            if parent not in parents:
                raise ValueError(f"{table}: tositelinkki puuttuu.")
            if table != "Liite" or include_attachments:
                index[parent].append(key)
    for key in keys:
        yield Voucher(**_row(db, "Tosite", key),
                      postings=tuple(Posting(**_row(db, "Vienti", i)) for i in lines[key]),
                      attachments=(tuple(_attachment(db, i) for i in files[key])
                                   if include_attachments else ()))
