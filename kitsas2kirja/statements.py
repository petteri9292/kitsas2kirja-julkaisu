"""Additional report in Kirja, grouped by the original Yritys account ranges."""
import json
from itertools import groupby

from .target import cents

NAME = "Kitsas – tase ja tulos"
LABELS = {
    "fixed_assets": "Pysyvät vastaavat",
    "inventory": "Vaihto-omaisuus",
    "receivables": "Saamiset",
    "financial_securities": "Rahoitusarvopaperit",
    "cash_and_bank": "Rahat ja pankkisaamiset",
    "equity": "Oma pääoma ennen kauden tulosta",
    "minority_interests": "Vähemmistöosuudet",
    "appropriations": "Tilinpäätössiirtojen kertymä ja varaukset",
    "long_term_liabilities": "Pitkäaikainen vieras pääoma",
    "short_term_liabilities": "Lyhytaikainen vieras pääoma",
    "revenue": "Liikevaihto",
    "production_changes": "Varastojen muutos ja valmistus omaan käyttöön",
    "other_operating_income": "Liiketoiminnan muut tuotot",
    "materials_and_services": "Materiaalit ja palvelut",
    "personnel_expenses": "Henkilöstökulut",
    "depreciation": "Poistot ja arvonalentumiset",
    "other_operating_expenses": "Liiketoiminnan muut kulut",
    "financial_income_and_expenses": "Rahoitustuotot ja -kulut",
    "closing_transfers": "Tilinpäätössiirrot",
    "income_taxes": "Tuloverot",
    "minority_result": "Vähemmistöosuudet tuloksesta",
}


def definition(accounts):
    # Kirja ranges are numeric, but Kitsas groups by prefix (also 5-digit codes).
    # Make a separate range each time the group changes in numeric order.
    ranges = {}
    codes = sorted((a for a in accounts if not a.is_heading), key=lambda a: int(a.code))
    for group, members in groupby(codes, key=lambda a: a.source_group):
        block = list(members)
        first, last = block[0].code, block[-1].code
        ranges.setdefault(group, []).append(first if first == last else f"{first}-{last}")
    rows = []
    sections = {"1": [], "2": [], "3": []}
    for group, label in LABELS.items():
        if group not in ranges:
            continue
        rows.append(dict(name=label, source="accounts", items=", ".join(ranges[group])))
        part = ranges[group][0][0]
        sections[part if part in ("1", "2") else "3"].append(str(len(rows)))
    if sections["3"]:
        rows.append(dict(name="Tilikauden tulos", source="rows", items=", ".join(sections["3"])))
        sections["2"].append(str(len(rows)))
    for part, label in (("1", "Vastaavaa yhteensä"), ("2", "Vastattavaa yhteensä")):
        if sections[part]:
            rows.append(dict(name=label, source="rows", items=", ".join(sections[part])))
    return dict(kirja_report_template=1, name=NAME, rows=rows)


def install(ledger, accounts):
    template = ledger.path.parent / "report.json"
    template.write_text(json.dumps(definition(accounts)), encoding="utf-8")
    ledger.run("report-template", "import", ledger.path, "--input", template)


def check(ledger, year, chart, balances):
    report = ledger.report(year, NAME, custom=True)
    if report["notes"]:
        raise ValueError("Kitsas-raportin tilialueet eivät vastaa tilikarttaa.")
    actual = {r["name"]: cents(r["amount"]) for r in report["rows"]}
    expected = {}
    for code, account in chart.items():
        label = LABELS[account.source_group]
        value = balances.get(code, 0)
        expected[label] = expected.get(label, 0) + (value if code.startswith("1") else -value)
    for label, amount in expected.items():
        if actual.get(label) != amount:
            raise ValueError(f"Oman raporttipohjan ryhmä ei täsmää: {label}.")
    return actual
