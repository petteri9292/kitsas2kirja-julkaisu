"""One-line Kirja descriptions. Never infer a supplier from a customer or free text."""
import re

from .target import text


def partner_names(db, period):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='Kumppani'").fetchone():
        return {}
    return dict(db.execute("""
        SELECT id,nimi FROM Kumppani WHERE id IN (
            SELECT kumppani FROM Tosite WHERE tila>=100 AND pvm BETWEEN ? AND ?
            UNION
            SELECT v.kumppani FROM Vienti v JOIN Tosite t ON t.id=v.tosite
            WHERE t.tila>=100 AND t.pvm BETWEEN ? AND ?
        )
    """, (*period, *period)))


def is_purchase(kind, account_types):
    # Kitsas TositeTyyppi. A transfer is a supplier payment only when accounts
    # payable are involved and there is no accounts receivable counterpart.
    return kind in (100, 110, 120) or (
        kind == 300 and "BO" in account_types and "AO" not in account_types
    )


def supplier_name(names, partner, line_partners):
    ids = {key for key in (partner, *line_partners) if key}
    if len(ids) != 1:
        return None
    name = names.get(ids.pop())
    if not isinstance(name, str):
        return None
    return " ".join(text(name).split()) or None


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
