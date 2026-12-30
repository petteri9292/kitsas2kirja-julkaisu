"""Read closed SQLite snapshots without creating journal files."""
import hashlib
import json
import sqlite3
from contextlib import contextmanager, closing
from pathlib import Path


@contextmanager
def snapshot(path: Path, *, permitted_references=None):
    path = path.resolve(strict=True)
    if any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-journal", "-shm")):
        raise ValueError("Tietokannalla on sivutiedostoja. Käytä suljettua, ehjää kopiota.")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Tietokannan eheystarkistus epäonnistui.")
        permitted = None
        for violation in db.execute("PRAGMA foreign_key_check"):
            if permitted is None:
                permitted = set(permitted_references(db)) if permitted_references else set()
            if violation not in permitted:
                raise ValueError(f"Viiteavainvirhe taulussa {violation[0]}, rivi {violation[1]}.")
        yield db


def fingerprint(db):
    ddl = db.execute(
        "SELECT type,name,sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%' "
        "ORDER BY type,name"
    ).fetchall()
    return hashlib.sha256(json.dumps(ddl).encode()).hexdigest()


def require(db, tables):
    for table, fields in tables.items():
        columns = {r[0] for r in db.execute("SELECT name FROM pragma_table_info(?)", (table,))}
        if not set(fields.split()) <= columns:
            raise ValueError(f"Tuntematon rakenne taulussa {table}.")
