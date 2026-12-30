"""Synthetic Kitsas books. All money in cents. No customer data or converter calls.

The small default schema keeps CI independent of the upstream application.
For local integration tests, kitsas_root points to a trusted Kitsas source
checkout. That path uses its original sqlite/luo.sql and Yritys chart files.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import struct
import uuid
import zlib
from contextlib import closing
from pathlib import Path


# Hand-calculated source movements, separate annual opening and VAT figures.
# 'movements' values are (debit, credit). 'opening' is debit minus credit.
BOOK_EXPECTATIONS = {
    "kotimaa": {
        "vouchers": 11, "lines": 29, "deleted": 1, "attachments": 2,
        "years": {
            2024: {
                "movements": {
                    1910: (148600, 24100), 2001: (0, 100000), 3000: (2500, 40000),
                    2939: (600, 7500), 4000: (17420, 1000), 1763: (3579, 100),
                    8560: (1, 0),
                },
                "opening": {}, "result": 21079,
                "vat_sales": 6900, "vat_purchases": 3479, "net_vat": 3421,
                "zero_rated_sales": 7500,
                "vat_rows": {
                    "ALV0": (7500, 0), "ALV24": (7500, 1800), "ALV255": (20000, 5100),
                    "OSTO10": (4364, 436), "OSTO24": (2056, 493), "OSTO255": (10000, 2550),
                },
            },
        },
    },
    "jatkuvuus": {
        "vouchers": 6, "lines": 16, "deleted": 0, "attachments": 0,
        "years": {
            2023: {
                "movements": {1910: (100000, 0), 2001: (0, 80000), 2251: (0, 20000)},
                "opening": {}, "result": 0,
                "vat_sales": 0, "vat_purchases": 0, "net_vat": 0,
            },
            2024: {
                "movements": {
                    1910: (12400, 3720), 3000: (0, 10000), 2939: (0, 2400),
                    4000: (3000, 0), 1763: (720, 0),
                },
                "opening": {1910: 100000, 2001: -80000, 2251: -20000},
                "vat_rows": {"ALV24": (10000, 2400), "OSTO24": (3000, 720)},
                "result": 7000, "vat_sales": 2400, "vat_purchases": 720, "net_vat": 1680,
            },
            2025: {
                "movements": {
                    1910: (0, 24550), 1920: (12000, 0), 4000: (10000, 0),
                    1763: (2550, 0),
                },
                "opening": {1910: 108680, 2001: -80000, 2251: -27000, 2939: -2400, 1763: 720},
                "retained_split": (-20000, -7000),
                "vat_rows": {"OSTO255": (10000, 2550)},
                "result": -10000, "vat_sales": 0, "vat_purchases": 2550, "net_vat": -2550,
            },
            2026: {
                "movements": {1910: (1, 0), 3000: (0, 1)},
                "opening": {
                    1910: 84130, 1920: 12000, 2001: -80000, 2251: -17000,
                    2939: -2400, 1763: 3270,
                },
                "retained_split": (-27000, 10000),
                "result": 1, "vat_sales": 0, "vat_purchases": 0, "net_vat": 0,
            },
        },
    },
}


# In each line, positive amounts are debits, negative ones credits.
# Numbers intentionally include gaps and a deleted voucher with a reused number.
_BOOKS = {
    "kotimaa": [
        ("2024-01-02", 1, 300, "Sijoitus", [(1910, 100000), (2001, -100000)]),
        ("2024-01-07", 2, 200, "Myynti 24 %", [
            (1910, 12400), (3000, -10000, 11, 24), (2939, -2400, 111, 24)]),
        ("2024-01-07", 3, 200, "Osittainen hyvitys 24 %", [
            (3000, 2500, 11, 24), (2939, 600, 111, 24), (1910, -3100)]),
        ("2024-02-13", 4, 100, "Osto 10 %", [
            (4000, 5364, 21, 10), (1763, 536, 221, 10), (1910, -5900)]),
        ("2024-07-14", 5, 100, "Pyöristys 24 %", [
            (4000, 2056, 21, 24), (1763, 493, 221, 24), (1910, -2549)]),
        ("2024-08-03", 6, 200, "Poistettu", [(1910, 999), (3000, -999)]),
        ("2024-09-25", 6, 200, "Myynti 25,5 %", [
            (1910, 25100), (3000, -20000, 11, 25.5), (2939, -5100, 111, 25.5)]),
        ("2024-10-25", 7, 100, "Osto 25,5 %", [
            (4000, 10000, 21, 25.5), (1763, 2550, 221, 25.5), (1910, -12550)]),
        ("2024-11-02", 10, 200, "Nollaverokanta", [(1910, 7500), (3000, -7500, 19, 0)]),
        ("2024-11-10", 11, 200, "Ei ALV-käsittelyä", [(1910, 2500), (3000, -2500)]),
        ("2024-12-02", 12, 100, "Ostohyvitys 10 %", [
            (1910, 1100), (4000, -1000, 21, 10), (1763, -100, 221, 10)]),
        ("2024-12-20", 13, 100, "Yksi sentti", [(8560, 1), (1910, -1)]),
    ],
    "jatkuvuus": [
        ("2023-12-31", 1, 9010, "Tilinavaus", [
            (1910, 100000), (2001, -80000), (2251, -20000)]),
        ("2024-01-03", 1, 200, "Myynti", [
            (1910, 12400), (3000, -10000, 11, 24), (2939, -2400, 111, 24)]),
        ("2024-03-07", 3, 100, "Osto", [
            (4000, 3000, 21, 24), (1763, 720, 221, 24), (1910, -3720)]),
        ("2025-01-02", 1, 300, "Tilisiirto", [(1920, 12000), (1910, -12000)]),
        ("2025-05-12", 2, 100, "Tappiollisen vuoden osto", [
            (4000, 10000, 21, 25.5), (1763, 2550, 221, 25.5), (1910, -12550)]),
        ("2026-01-05", 1, 200, "Yksi sentti", [(1910, 1), (3000, -1)]),
    ],
    "puuttuva_verorivi": [
        ("2024-04-04", 1, 100, "Tasapainossa mutta ALV-rivi puuttuu", [
            (4000, 10000, 21, 24), (1910, -10000)]),
    ],
}


def _png():
    """A 1x1 true-colour PNG for the attachment round-trip."""
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag+data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\x33\x66\x99")) + chunk(b"IEND", b""))


def _pdf():
    """A single page, without external files or links."""
    stream = b"BT /F1 14 Tf 40 95 Td (TESTI 125,50 EUR) Tj ET\n"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 140] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"endstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    content = b"%PDF-1.4\n"
    offsets = []
    for i, body in enumerate(objects, 1):
        offsets.append(len(content))
        content += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(content)
    content += b"xref\n0 6\n0000000000 65535 f \n"
    content += b"".join(b"%010d 00000 n \n" % pos for pos in offsets)
    return content + b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % xref


_MINI_SCHEMA = """
CREATE TABLE Asetus(avain TEXT PRIMARY KEY, arvo TEXT, muokattu TEXT);
CREATE TABLE Tili(numero INTEGER PRIMARY KEY, tyyppi TEXT, iban TEXT, json TEXT, muokattu TEXT);
CREATE TABLE Otsikko(numero INTEGER, taso INTEGER, json TEXT, muokattu TEXT, PRIMARY KEY(numero,taso));
CREATE TABLE Tilikausi(alkaa TEXT PRIMARY KEY,loppuu TEXT,json TEXT);
CREATE TABLE Tosite(id INTEGER PRIMARY KEY, pvm TEXT, tyyppi INTEGER, tila INTEGER,
    tunniste INTEGER, sarja TEXT, otsikko TEXT, kumppani INTEGER, laskupvm TEXT,
    erapvm TEXT, viite TEXT, json TEXT);
CREATE TABLE Vienti(id INTEGER PRIMARY KEY, rivi INTEGER, tosite INTEGER REFERENCES Tosite(id),
    tyyppi INTEGER, pvm TEXT, tili INTEGER REFERENCES Tili(numero), kohdennus INTEGER DEFAULT 0,
    selite TEXT, debetsnt INTEGER, kreditsnt INTEGER, eraid INTEGER, alvprosentti NUMERIC,
    alvkoodi INTEGER, kumppani INTEGER, jaksoalkaa TEXT, jaksoloppuu TEXT,
    arkistotunnus TEXT, json TEXT);
CREATE TABLE Liite(id INTEGER PRIMARY KEY, tosite INTEGER REFERENCES Tosite(id), nimi TEXT,
    roolinimi TEXT, tyyppi TEXT, sha TEXT, data BLOB, luotu TEXT, json TEXT);
"""

_MINI_CHART = [
    (1, "H1", "Vastaavaa"), (15, "H2", "Vaihtuvat vastaavat"),
    (17, "H3", "Saamiset"), (1763, "AL", "ALV-saamiset"),
    (19, "H3", "Rahat ja pankkisaamiset"), (1900, "ARK", "Käteisvarat"),
    (1910, "ARP", "Pankkitili 1"), (1920, "ARP", "Pankkitili 2"),
    (2, "H1", "Vastattavaa"), (20, "H2", "Oma pääoma"), (2001, "B", "Osakepääoma"),
    (2251, "BE", "Edellisten tilikausien voitto/tappio"),
    (26, "H2", "Vieras pääoma"), (28, "H3", "Lyhytaikainen vieras pääoma"),
    (2920, "BV", "Verovelka"), (2939, "BL", "Arvonlisäverovelka"),
    (3, "H1", "Tuloslaskelma"), (3, "H2", "Myyntituotot"), (3000, "CL", "Myynti"),
    (4, "H2", "Materiaalit ja palvelut"), (4000, "D", "Ostot"),
    (70, "H2", "Liiketoiminnan muut kulut"), (8560, "D", "Rahaliikenteen kulut"),
]


def _init(db, name, kitsas_root):
    db.execute("PRAGMA foreign_keys=ON")
    options = {"VakioTilikartta": "yritys", "Tilikartta": "Yritys"}
    if kitsas_root is None:
        db.executescript(_MINI_SCHEMA)
        chart = [{"numero": n, "tyyppi": t, "nimi": {"fi": text}} for n, t, text in _MINI_CHART]
    else:
        root = Path(kitsas_root) / "kitsas"
        db.executescript((root / "sqlite" / "luo.sql").read_text(encoding="utf-8-sig"))
        base = root / "tilikartat" / "yritys"
        for file in ("asetukset", "raportit", "tilikartta"):
            options.update(json.loads((base / (file + ".json")).read_text(encoding="utf-8-sig")))
        chart = json.loads((base / "tilit.json").read_text(encoding="utf-8-sig"))
    for entry in chart:
        n, kind = entry.pop("numero"), entry.pop("tyyppi")
        payload = json.dumps(entry, ensure_ascii=False).encode()
        if kind.startswith("H"):
            # The shipped chart contains H4/262 twice. Like SQLiteAlustaja,
            # keep the first caption for a duplicate heading key.
            db.execute("INSERT INTO Otsikko(numero,taso,json) VALUES(?,?,?) "
                       "ON CONFLICT(numero,taso) DO NOTHING",
                       (n, int(kind[1:]), payload))
        else:
            db.execute("INSERT INTO Tili(numero,tyyppi,json) VALUES(?,?,?)", (n, kind, payload))
    options.update(Nimi="TESTI / " + name, Harjoitus="ON", KpVersio="24",
                   UID=str(uuid.uuid4()), muoto="oy", kieli="fi", AlvVelvollinen="ON",
                   AlvKausi="1", AlvAlkaa="2024-01-01", Tilinavaus="0",
                   AlvVelkatili="2939", VeroOmaverotili="2920")
    if name == "jatkuvuus":
        options.update(Tilinavaus="1", TilinavausPvm="2023-12-31", TilitPaatetty="2023-12-31")
    for key, value in options.items():
        if isinstance(value, (list, dict)):
            value = json.dumps(value, ensure_ascii=False)
        db.execute("INSERT INTO Asetus(avain,arvo) VALUES(?,?)", (key, value))
    for year in sorted({v[0][:4] for v in _BOOKS[name]}):
        db.execute("INSERT INTO Tilikausi VALUES(?,?,?)", (year + "-01-01", year + "-12-31", b"{}"))


def create_book(directory: Path, name: str, *, kitsas_root=None) -> Path:
    """Never overwrite originals. The negative control is opt-in."""
    entries = _BOOKS[name]
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (name + ".kitsas")
    path.touch(exist_ok=False)
    with closing(sqlite3.connect(path)) as db, db:
        _init(db, name, kitsas_root)
        for date, number, kind, description, lines in entries:
            status = 0 if description == "Poistettu" else 100
            key = db.execute(
                "INSERT INTO Tosite(pvm,tyyppi,tila,tunniste,otsikko,json) VALUES(?,?,?,?,?,?)",
                (date, kind, status, number, description, b"{}")).lastrowid
            for line_no, line in enumerate(lines, start=1):
                account, amount = line[:2]
                vat_code, rate = line[2:] or (0, None)
                row_kind = 0
                if kind in (100, 200):
                    row_kind = kind + (3 if vat_code in (111, 221) else 2 if account == 1910 else 1)
                db.execute("""
                    INSERT INTO Vienti(rivi,tosite,tyyppi,pvm,tili,selite,debetsnt,kreditsnt,
                        alvprosentti,alvkoodi,json) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                """, (line_no, key, row_kind, date, account, description,
                      amount if amount > 0 else None, -amount if amount < 0 else None,
                      rate, vat_code, b"{}"))
            if name == "kotimaa" and number == 7:
                for filename, mime, body in (("lasku.pdf", "application/pdf", _pdf()),
                                             ("lisätieto.png", "image/png", _png())):
                    db.execute("""
                        INSERT INTO Liite(tosite,nimi,tyyppi,sha,data,luotu) VALUES(?,?,?,?,?,?)
                    """, (key, filename, mime, hashlib.sha256(body).hexdigest().encode(), body,
                          date + " 12:00:00"))
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("Synthetic book contains a broken reference")
    return path


def create_books(directory: Path, *, kitsas_root=None) -> dict[str, Path]:
    """Create only valid books; get the negative control with create_book()."""
    return {name: create_book(directory, name, kitsas_root=kitsas_root)
            for name in BOOK_EXPECTATIONS}


SCENARIOS = ("ostoreskontra", "myyntireskontra", "tase-erat", "poistot", "jaksotukset",
             "verollinen-osto", "yhdistelma")


def create_scenario(directory: Path, name: str, *, kitsas_root=None) -> Path:
    """Synthetic subledgers with deliberately repeated references and partial payments."""
    if name not in SCENARIOS:
        raise ValueError(name)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (name + ".kitsas")
    path.touch(exist_ok=False)
    combined = name == "yhdistelma"
    with closing(sqlite3.connect(path)) as db, db:
        _init(db, "kotimaa", kitsas_root)
        if kitsas_root is None:
            db.execute("CREATE TABLE Kumppani(id INTEGER PRIMARY KEY, nimi TEXT)")
            db.execute("CREATE TABLE Kohdennus(id INTEGER PRIMARY KEY, tyyppi INTEGER, json TEXT)")
            db.execute("CREATE TABLE Merkkaus(vienti INTEGER, kohdennus INTEGER)")
            db.execute("CREATE TABLE Budjetti(tilikausi TEXT, kohdennus INTEGER, tili INTEGER, sentti INTEGER)")
            for n, kind in [(1135, "APT"), (1173, "APM"), (1701, "AO"), (1702, "AO"),
                            (1759, "A"), (1849, "AJ"), (2871, "BO"), (2872, "BO"),
                            (2979, "BJ"), (6860, "DP"), (6870, "DP")]:
                meta = {"nimi": {"fi": f"Testitili {n}"}}
                if kind == "APM":
                    meta.update(menojaannospoisto=25, poistotili=6870)
                if kind == "APT":
                    meta.update(poistotili=6860)
                db.execute("INSERT INTO Tili(numero,tyyppi,json) VALUES(?,?,?)",
                           (n, kind, json.dumps(meta)))
        db.execute("UPDATE Asetus SET arvo=? WHERE avain='Nimi'", ("TESTI / " + name,))
        if combined or name in ("ostoreskontra", "jaksotukset"):
            db.execute("INSERT INTO Tilikausi VALUES('2025-01-01','2025-12-31','{}')")
        if combined or name in ("ostoreskontra", "myyntireskontra", "verollinen-osto"):
            db.executemany("INSERT INTO Kumppani(id,nimi) VALUES(?,?)", [(2, "Testi A"), (3, "Testi B")])
        if combined or name in ("tase-erat", "poistot"):
            for k in (1, 2, 3):
                db.execute("INSERT INTO Kohdennus(id,tyyppi,json) VALUES(?,?,?)",
                           (k, k, json.dumps({"nimi": {"fi": f"Testi {k}"}})))

        def pair(day, kind, debit, credit, cents, *, types=(0, 0), items=(None, None),
                 partner=None, due=None, allocation=0, status=100, meta=None, period=(None, None)):
            number = db.execute("SELECT count(*)+1 FROM Tosite").fetchone()[0]
            key = db.execute(
                """INSERT INTO Tosite
                (pvm,tyyppi,tila,tunniste,otsikko,kumppani,laskupvm,erapvm,viite,json)
                VALUES(?,?,?,?,?,?,?,?,?,'{}')""",
                (day, kind, status, number, f"Testi {number}", partner, day if due else None, due,
                 "1232" if partner else None)).lastrowid
            ids = []
            for side, account in enumerate((debit, credit)):
                item = items[side]
                row = db.execute(
                    """INSERT INTO Vienti
                    (rivi,tosite,tyyppi,pvm,tili,debetsnt,kreditsnt,eraid,alvkoodi,kumppani,
                     kohdennus,jaksoalkaa,jaksoloppuu,json) VALUES(?,?,?,?,?,?,?,?,0,?,?,?,?,?)""",
                    (side + 1, key, types[side], day, account, None if side else cents, cents if side else None,
                     None if item == "new" else item, partner, allocation if not side else 0,
                     *(period if not side else (None, None)), json.dumps(meta if meta and not side else {})))
                ids.append(row.lastrowid)
                if item == "new":
                    db.execute("UPDATE Vienti SET eraid=id WHERE id=?", (row.lastrowid,))
            return ids

        if name == "verollinen-osto":
            # A 125.50 gross bill, 25.10 credit note and a 60.00 partial payment.
            net, ap = pair("2024-10-02", 100, 4000, 2872, 12550, types=(101, 102),
                           items=(None, "new"), partner=2, due="2024-10-16")
            _, refund = pair("2024-10-04", 100, 2872, 4000, 2510, types=(102, 101),
                             items=(ap, None), partner=2)
            for row, day, debit, credit in ((net, "2024-10-02", 10000, None),
                                            (refund, "2024-10-04", None, 2000)):
                db.execute("UPDATE Vienti SET debetsnt=?,kreditsnt=?,alvkoodi=21,alvprosentti=25.5 WHERE id=?",
                           (debit, credit, row))
                db.execute(
                    """INSERT INTO Vienti
                    (rivi,tosite,tyyppi,pvm,tili,debetsnt,kreditsnt,alvprosentti,alvkoodi,kumppani,json)
                    SELECT 3,tosite,103,?,1763,?,?,25.5,221,2,'{}' FROM Vienti WHERE id=?""",
                    (day, 2550 if debit else None, 510 if credit else None, row))
            pair("2024-10-18", 300, 2872, 1910, 6000, types=(301, 302), items=(ap, None), partner=2)
        if combined or name == "ostoreskontra":
            _, a = pair("2024-12-10", 100, 4000, 2871, 10000, types=(101, 102),
                        items=(None, "new"), partner=2, due="2025-01-10")
            pair("2024-12-18", 100, 4000, 2871, 20000, types=(101, 102),
                 items=(None, "new"), partner=3, due="2025-01-20")
            pair("2024-12-23", 300, 2871, 1910, 4000, types=(301, 302), items=(a, None), partner=2)
            pair("2025-01-08", 300, 2871, 1910, 6000, types=(301, 302), items=(a, None), partner=2)
        if combined or name == "myyntireskontra":
            pair("2024-11-10", 210, 1701, 3000, 5000, types=(202, 201),
                 items=("new", None), partner=2, due="2024-11-24")
            b, _ = pair("2024-11-15", 210, 1702, 3000, 10000, types=(202, 201),
                        items=("new", None), partner=3, due="2024-12-05")
            pair("2024-12-01", 300, 1910, 1702, 12000, types=(302, 301), items=(None, b), partner=3)
        if combined or name == "tase-erat":
            loan, _ = pair("2024-02-01", 700, 1759, 1910, 50000, items=("new", None), allocation=1)
            pair("2024-03-01", 700, 1910, 1759, 20000, items=(None, loan))
            other, _ = pair("2024-04-04", 700, 1759, 1910, 8000, items=("new", None), allocation=2)
            pair("2024-09-11", 700, 1910, 1759, 8000, items=(None, other))
            db.execute("INSERT INTO Merkkaus(vienti,kohdennus) VALUES(?,3)", (loan,))
            db.execute("INSERT INTO Budjetti VALUES('2024-01-01',1,4000,7000)")
        if combined or name == "poistot":
            plan, _ = pair("2024-01-01", 700, 1135, 1910, 120000, items=("new", None),
                           meta={"tasaerapoisto": 48})
            pair("2024-02-01", 700, 1173, 1910, 80000, allocation=1)
            closed, _ = pair("2024-01-01", 700, 1135, 1910, 24000, items=("new", None),
                             meta={"tasaerapoisto": 12})
            pair("2024-12-31", 9910, 6860, 1135, 30000, types=(99100, 99102), items=(None, plan))
            _, apm = pair("2024-12-31", 9910, 6870, 1173, 20000, types=(99100, 99102), allocation=1)
            db.execute("UPDATE Vienti SET kohdennus=1 WHERE id=?", (apm,))
            pair("2024-12-31", 9910, 6860, 1135, 24000, types=(99100, 99102), items=(None, closed))
            db.execute("""UPDATE Vienti SET jaksoalkaa='2024-01-01',jaksoloppuu='2024-12-31',
                       json='{"jaksotustili":1135}' WHERE tyyppi=99100 AND tili=6860""")
        if combined or name == "jaksotukset":
            pair("2024-12-01", 100, 4000, 1910, 62000, types=(101, 102),
                 period=("2024-12-01", "2025-01-31"), meta={"jaksotustili": 1849})
            accrual, _ = pair("2024-12-31", 9920, 1849, 4000, 31000,
                              types=(99212, 99211), items=("new", None))
            db.execute("""UPDATE Vienti SET jaksoalkaa='2025-01-01',jaksoloppuu='2025-01-31'
                       WHERE tyyppi=99211""")
            pair("2025-01-01", 9920, 4000, 1849, 31000, types=(99221, 99222),
                 items=(None, accrual), period=("2025-01-01", "2025-01-31"))
            pair("2025-02-01", 100, 4000, 1910, 1000, types=(101, 102))
        if combined:
            pair("2025-02-01", 100, 4000, 2871, 90000, items=(None, "new"), status=50)
            pair("2025-02-01", 100, 4000, 2871, 90000, items=(None, "new"), status=0)
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("Invalid fixture reference")
    return path
