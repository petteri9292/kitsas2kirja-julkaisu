"""One-line Kirja descriptions. Never infer a supplier from a customer or free text."""
import re

from .target import text


def is_purchase(kind, account_types):
    # Kitsas TositeTyyppi. A transfer is a supplier payment only when accounts
    # payable are involved and there is no accounts receivable counterpart.
    return kind in (100, 110, 120) or (
        kind == 300 and "BO" in account_types and "AO" not in account_types
    )


def supplier_name(db, partner, line_partners):
    """Look up one unambiguous purchase partner, without loading other contacts."""
    ids = {key for key in (partner, *line_partners) if key}
    if len(ids) != 1:
        return None
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='Kumppani'").fetchone():
        return None
    row = db.execute("SELECT nimi FROM Kumppani WHERE id=?", (ids.pop(),)).fetchone()
    if not row or not isinstance(row[0], str):
        return None
    return " ".join(text(row[0]).split()) or None


def with_supplier(original, name):
    """Keep the original wording, including case, when it already names the supplier."""
    if not name:
        return original
    base = text(original).strip()
    folded = " ".join(base.casefold().split())
    if not base:
        return name
    if re.search(r"(?<!\w)" + re.escape(name.casefold()) + r"(?!\w)", folded):
        return base
    return f"{base} – {name}"
