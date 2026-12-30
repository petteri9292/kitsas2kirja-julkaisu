"""Short pre-transfer notices. No names, invoice amounts, aging or open-item lists."""
import json
from collections import Counter
from dataclasses import dataclass

from .reconcile import same


@dataclass(frozen=True, slots=True)
class Preview:
    period: tuple[str, str]
    last_entry: str | None
    vouchers: int
    postings: int
    receipts: int
    opening_lines: int
    suppliers: int
    notices: tuple[str, ...]

    def text(self):
        start, end = self.period
        lines = [f"Siirrettävä tilikausi {start} – {end}",
                 f"Lähdetositteita {self.vouchers} · Vientejä {self.postings} · Tositeliitteitä {self.receipts}"]
        if self.last_entry:
            lines.append(f"Viimeinen kirjaus {self.last_entry}")
        if self.opening_lines:
            lines.append(f"Lisäksi yksi avaustosite, jossa on {self.opening_lines} tasevientiä.")
        if self.suppliers:
            lines.append(f"Toimittaja löytyi {self.suppliers} tositteelle.")
        if self.notices:
            lines += ["", "Tarkista ennen siirtoa", *("• " + n for n in self.notices)]
        else:
            lines += ["", "Lähdetarkistuksessa ei havaittu siirtoesteitä."]
        lines += ["", "Valitun tilikauden kirjaukset täsmäytetään. Säilytä alkuperäinen Kitsas-tiedosto."]
        return "\n".join(lines)


def _metadata(raw):
    if not raw:
        return {}
    try:
        meta = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return meta if isinstance(meta, dict) else None


def notices(db, journal, chart, stats, differences, registration, archive, skipped):
    """Report use of features, without inferring which invoices or plans remain open."""
    found = set()
    controls = Counter()
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    categories = (dict(db.execute("SELECT id,tyyppi FROM Kohdennus WHERE id<>0"))
                  if "Kohdennus" in tables else {})
    detailed = {code for code, raw in db.execute("SELECT numero,json FROM Tili")
                if (_metadata(raw) or {}).get("erittely") in (2, 3)}
    for number in journal.opening:
        kind = chart[number].source_type
        if kind in ("BO", "AO"):
            found.add("Ostoreskontra" if kind == "BO" else "Myyntireskontra")
        if kind in ("APT", "APM"):
            found.add("Poistot")
        if kind in ("AJ", "BJ"):
            found.add("Jaksotukset")
    for v in journal.vouchers:
        if v.partner_id or 210 <= v.kind <= 219:
            found.add("Kumppanit ja laskut")
        if v.kind == 500:
            found.add("Palkkatiedot")
        for r in v.postings:
            kind = chart[str(r.account)].source_type
            meta = _metadata(r.metadata)
            if meta is None:
                found.add("Puutteelliset lisätiedot")
                meta = {}
            if kind in ("BO", "AO"):
                controls[r.account] += (r.debit_cents or 0) - (r.credit_cents or 0)
                found.add("Ostoreskontra" if kind == "BO" else "Myyntireskontra")
            elif r.kind in (102, 202) and (r.balance_item_id or v.due_date):
                found.add("Mahdolliset laskukohdistukset muilla tileillä")
            if r.balance_item_id or r.account in detailed:
                found.add("Tase-erät")
            if kind in ("APT", "APM", "DP", "DPZ") or v.kind == 9910 or r.kind in (99100, 99102):
                found.add("Poistot")
            if (v.kind == 9920 or kind in ("AJ", "BJ") or r.kind in (99211, 99212, 99221, 99222)
                    or (v.kind != 9910 and r.kind != 99100
                        and (r.period_start or r.period_end or meta.get("jaksotustili")))):
                found.add("Jaksotukset")
            if r.allocation_id:
                category = categories.get(r.allocation_id)
                found.add({1: "Kustannuspaikat", 2: "Projektit"}.get(category, "Muut kohdennukset"))
            if r.partner_id:
                found.add("Kumppanit ja laskut")
            if meta.get("palkkakoodi"):
                found.add("Palkkatiedot")

    # Preserve the independent control-account check without generating ledgers.
    balances = dict(db.execute("""SELECT v.tili,SUM(COALESCE(v.debetsnt,0)-COALESCE(v.kreditsnt,0))
        FROM Vienti v JOIN Tosite t ON t.id=v.tosite JOIN Tili a ON a.numero=v.tili
        WHERE t.tila>=100 AND t.pvm BETWEEN ? AND ? AND a.tyyppi IN ('BO','AO')
        GROUP BY v.tili""", journal.period))
    same(dict(controls), balances, "reskontratilien saldot lähteessä")

    if "Merkkaus" in tables and db.execute("""
        SELECT 1 FROM Merkkaus m JOIN Vienti v ON v.id=m.vienti
        JOIN Tosite t ON t.id=v.tosite WHERE t.tila>=100 AND t.pvm BETWEEN ? AND ? LIMIT 1
    """, journal.period).fetchone():
        found.add("Merkkaukset")
    # A new Kitsas database already contains the tax authority as the first partner.
    if "Kumppani" in tables and db.execute("""SELECT 1 FROM Kumppani
            WHERE id<>1 OR coalesce(nimi,'')<>'Verohallinto' LIMIT 1""").fetchone():
        found.add("Kumppanit ja laskut")
    for table, label in (("Budjetti", "Budjetit"), ("Tuote", "Tuoterekisteri"),
                         ("Rivi", "Laskurivit"), ("Vakioviite", "Vakioviitteet")):
        if table in tables and db.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone():
            found.add(label)

    messages = []
    if stats["aiemmat"]:
        messages.append(f"Aiemmilta tilikausilta jää Kitsaaseen {stats['aiemmat']} tositetta. "
                        "Aiemmista kirjauksista siirtyvät vain tilien alkusaldot.")
    if journal.missing_suppliers:
        messages.append(f"Toimittajaa ei voitu yksilöidä {journal.missing_suppliers} ostotositteelle. "
                        "Niiden selitteet säilyvät ennallaan.")
    if found:
        messages.append("Tarkista näiden toimintojen jatkoseuranta. Lisätiedot jäävät Kitsaaseen.\n  "
                        + ", ".join(sorted(found)) + ".")
    if stats["muut_kirjaamattomat"] or stats["poistetut"] or skipped:
        messages.append(f"Siirron ulkopuolelle jää {stats['muut_kirjaamattomat']} kirjaamatonta ja "
                        f"{stats['poistetut']} poistettua tositetta sekä {skipped} liitettä.")
    if db.execute("SELECT 1 FROM Asetus WHERE avain='TilitPaatetty' AND coalesce(arvo,'')<>''").fetchone():
        messages.append("Kauden lukitus jää Kitsaaseen. Tarkista suljettavat kaudet Kirjassa.")
    if archive:
        messages.append(f"Kitsaan tilinpäätösarkistoon jää {archive} tiedostoa.")
    if not registration:
        messages.append("ALV-rekisteröintitieto puuttuu. Tarkista asetus Kirjassa.")
    if differences:
        messages.append("Kirjan vakioraportin ryhmittely poikkeaa osalla tileistä. "
                        "Käytä Kirjassa raporttipohjaa ”Kitsas – tase ja tulos”.")
    return tuple(messages)
