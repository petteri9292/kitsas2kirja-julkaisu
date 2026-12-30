"""Kitsaan Yritys-tilikartan muunnos Kirjan tileiksi.

read_chart(db) palauttaa tilit ja otsikot lähteen tilikarttajärjestyksessä.
code on Kirjan tilitunnus, parent_code sen otsikko ja level otsikkotaso.
source_number, source_type ja source_group kuvaavat alkuperäistä tilikarttaa.
account_type ja report_group ovat Kirjan hyväksymiä arvoja. Jos samaa ryhmää
ei ole, notes kertoo poikkeamasta. Esimerkiksi rahoitusarvopaperit pitää
eritellä erikseen source_group-kentän perusteella täydentävässä raportissa.

default_vat_code koskee tulevien kirjausten syöttöoletusta. Sen tuonti on
valinnainen, koska lähteen oletukset voivat olla vanhentuneita. Historiallisten
vientien verotiedot on aina luettava itse vientiriveiltä.
"""
import json
import sqlite3
from dataclasses import dataclass

from .database import require


@dataclass(frozen=True, slots=True)
class Account:
    code: str
    name: str
    account_type: str
    report_group: str
    parent_code: str | None
    is_heading: bool
    default_vat_code: str | None
    source_type: str
    level: int | None
    source_number: str
    source_group: str
    notes: tuple[str, ...] = ()


# Tyyppikoodit: Kitsaan db/tilityyppimodel.cpp. B tarkoittaa koko
# vastattavaa-puolta. Oma pääoma ja velat erotetaan numeroryhmän mukaan.
_ASSETS = {"A", "APM", "APT", "AS", "AO", "AJ", "AL", "ALM", "AV", "ARK", "ARP"}
_EQUITY = {"BE", "T", "BY"}
_LIABILITIES = {"BS", "BSP", "BO", "BJ", "BL", "BLM", "BV"}
_REVENUE = {"C", "CL", "CLZ", "CZ"}
_EXPENSES = {"D", "DP", "DZ", "DH", "DPZ", "DVE"}


def _account_type(kind: str, prefix: int) -> str:
    if kind in _ASSETS:
        return "asset"
    if kind in _EQUITY:
        return "equity"
    if kind == "B":
        return "equity" if prefix < 250 else "liability"
    if kind in _LIABILITIES:
        return "liability"
    if kind in _REVENUE:
        return "revenue"
    if kind in _EXPENSES:
        return "expense"
    raise ValueError("Kitsaan tilikartassa on tuntematon tilityyppi.")


# Kolminumeroiset alarajat Kitsaan yritys/raportit.json -ryhmistä.
# Käytä etuliitteitä, jotta myös viisinumeroiset tilit kohdistuvat oikein.
_GROUPS = (
    (100, "fixed_assets", "asset"),
    (150, "inventory", "asset"),
    (160, "receivables", "asset"),
    (186, "financial_securities", "asset"),
    (190, "cash_and_bank", "asset"),
    (200, "equity", "equity"),
    (239, "minority_interests", "equity"),
    (240, "appropriations", "equity"),
    (250, "appropriations", "liability"),
    (260, "long_term_liabilities", "liability"),
    (280, "short_term_liabilities", "liability"),
    (300, "revenue", "revenue"),
    (360, "production_changes", "revenue"),
    (365, "other_operating_income", "revenue"),
    (400, "materials_and_services", "expense"),
    (500, "personnel_expenses", "expense"),
    (680, "depreciation", "expense"),
    (700, "other_operating_expenses", "expense"),
    (900, "financial_income_and_expenses", "revenue"),
    (930, "financial_income_and_expenses", "expense"),
    (970, "closing_transfers", "expense"),
    (990, "income_taxes", "expense"),
    (999, "minority_result", "expense"),
)


def _classify(number: str, kind: str, heading: bool) -> tuple[str, str, str]:
    prefix = int(number[:3].ljust(3, "0"))
    _, source, expected = next(row for row in reversed(_GROUPS) if row[0] <= prefix)
    target_type = expected if heading else _account_type(kind, prefix)
    if target_type != expected:
        # Hyvitykset voivat olla Kitsaan kuluryhmissä tulotilejä. Kirja
        # sallii tulotilille vain tulo- tai rahoitusryhmän.
        if {expected, target_type} == {"expense", "revenue"}:
            if source not in ("financial_income_and_expenses", "closing_transfers"):
                fallback = ("other_operating_income" if target_type == "revenue"
                            else "other_operating_expenses")
                return target_type, source, fallback
        else:
            raise ValueError(f"Tili {number}: tilityyppi ei vastaa Yritys-tilikartan ryhmää.")
    target = {
        "financial_securities": "receivables",
        "minority_interests": "equity",
        "production_changes": "other_operating_income",
        "closing_transfers": "financial_income_and_expenses",
        "minority_result": "income_taxes",
    }.get(source, source)
    return target_type, source, target


def _default_vat(meta: dict) -> str | None:
    kind = meta.get("alvlaji")
    if kind in (None, 0):
        return None
    if kind == 19:
        return "ALV0"
    # Vain yksiselitteiset kotimaiset netto-oletukset.
    prefix = {11: "ALV", 21: "OSTO"}.get(kind)
    suffix = {10: "10", 13.5: "135", 14: "14", 24: "24", 25.5: "255"}.get(
        meta.get("alvprosentti")
    )
    return prefix + suffix if prefix and suffix else None


def _details(data, number: str) -> tuple[dict, str]:
    try:
        meta = json.loads(data)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Tili {number}: tilitietoja ei voitu lukea.") from exc
    names = meta.get("nimi") if isinstance(meta, dict) else None
    name = names
    if isinstance(names, dict):
        name = names.get("fi") or names.get("sv") or names.get("en")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"Tili {number}: nimi puuttuu.")
    return meta, name.strip()


def read_chart(db: sqlite3.Connection, *, import_vat_defaults: bool = False) -> list[Account]:
    """Lue kaikki Yritys-tilikartan otsikot ja tilit ilman kirjoituksia."""
    require(db, {"Tili": "numero tyyppi json", "Otsikko": "numero taso json"})
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='Asetus' COLLATE NOCASE").fetchone():
        row = db.execute("SELECT arvo FROM Asetus WHERE avain='VakioTilikartta'").fetchone()
        if row and row[0] and row[0].lower() != "yritys":
            raise ValueError("Vain Kitsaan Yritys-tilikartta on tuettu.")

    # Kitsaan initroute.cpp järjestää numerot tekstinä ja samannumeroiset
    # otsikot tason mukaan ennen tilejä. Tilimodel.cpp käyttää otsikkopinoa.
    rows = db.execute("""
        SELECT CAST(numero AS TEXT) AS koodi, taso, NULL, json FROM Otsikko
        UNION ALL
        SELECT CAST(numero AS TEXT), 99, tyyppi, json FROM Tili
        ORDER BY koodi, taso
    """)
    stack: list[tuple[int, str]] = []
    seen = set()
    result = []
    for number, level, kind, data in rows:
        if not number or not number.isascii() or not number.isdigit() or number.startswith("0"):
            raise ValueError("Tilikartassa on virheellinen tilinumero.")
        heading = kind is None
        if heading:
            if not isinstance(level, int) or not 1 <= level <= 64:
                raise ValueError(f"Otsikon {number} taso ei kelpaa.")
            while stack and stack[-1][0] >= level:
                stack.pop()
            kind = f"H{level}"
        code = f"H{number}_{level}" if heading else number
        if len(code) > 16 or code in seen:
            raise ValueError(f"Tilitunniste {code} on liian pitkä tai toistuu.")
        seen.add(code)
        meta, name = _details(data, number)
        account_type, source, target = _classify(number, kind, heading)
        notes = []
        if source != target:
            notes.append(f"Kirjan vakioraportin ryhmä poikkeaa lähteestä ({source} → {target}).")
        vat = None
        if import_vat_defaults and not heading:
            vat = _default_vat(meta)
            if meta.get("alvlaji") and not vat:
                notes.append("Tilin ALV-oletukselle ei löytynyt varmaa vastinetta.")
        result.append(Account(
            code=code, name=name, account_type=account_type, report_group=target,
            parent_code=stack[-1][1] if stack else None, is_heading=heading,
            default_vat_code=vat, source_type=kind, level=level if heading else None,
            source_number=number, source_group=source, notes=tuple(notes),
        ))
        if heading:
            stack.append((level, code))
    if not any(not a.is_heading for a in result):
        raise ValueError("Tilikartasta puuttuvat kirjaustilit.")
    return result
