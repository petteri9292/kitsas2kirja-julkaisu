"""Kitsaan lukija. Ei Kirjan taulujen tai tilinumeroiden oletuksia."""
from datetime import date, timedelta

from .database import fingerprint, require


def organization_settings(db):
    """Only these four source settings are written to Kirja and verified."""
    return dict(db.execute("""
        SELECT avain,arvo FROM Asetus
        WHERE avain IN ('Nimi','Ytunnus','Kotipaikka','AlvVelvollinen')
    """))


def inspect(db):
    require(db, {"Tosite": "id tila", "Vienti": "tosite tili debetsnt kreditsnt",
                 "Tili": "numero"})
    # Tosite::Tila in Kitsas. The journal includes posted invoices in later
    # delivery states as well. Unknown states must never disappear silently.
    if db.execute("""SELECT 1 FROM Tosite WHERE typeof(tila)!='integer' OR tila NOT IN
                  (0,5,10,20,30,40,50,80,100,101,102,110,113,114,120)""").fetchone():
        raise ValueError("Tuntematon tositetila. Tarkista lähdeversion tilakoodit.")
    if db.execute("""
        SELECT 1 FROM Vienti v LEFT JOIN Tosite t ON t.id=v.tosite
        LEFT JOIN Tili a ON a.numero=v.tili
        WHERE t.id IS NULL OR (t.tila>=100 AND (a.numero IS NULL
          OR typeof(coalesce(debetsnt,0))!='integer'
          OR typeof(coalesce(kreditsnt,0))!='integer'
          OR NOT ((coalesce(debetsnt,0)>0 AND coalesce(kreditsnt,0)=0)
               OR (coalesce(debetsnt,0)=0 AND coalesce(kreditsnt,0)>0))))
    """).fetchone():
        raise ValueError("Vientirivin tilissä, tositteessa tai summassa on tarkistettavaa.")
    count = lines = debit = credit = 0
    for n, d, c in db.execute("""
        SELECT count(v.tosite),sum(coalesce(v.debetsnt,0)),sum(coalesce(v.kreditsnt,0))
        FROM Tosite t LEFT JOIN Vienti v ON v.tosite=t.id WHERE t.tila>=100 GROUP BY t.id
    """):
        if n < 2 or d != c:
            raise ValueError("Kirjattu tosite on puutteellinen tai ei täsmää.")
        count += 1
        lines += n
        debit += d
        credit += c
    codes = {str(r[0]) for r in db.execute(
        "SELECT DISTINCT tili FROM Vienti JOIN Tosite ON Tosite.id=Vienti.tosite WHERE tila>=100"
    )}
    return {"rakenne": fingerprint(db), "tositteet": count, "viennit": lines,
            "poistetut": db.execute("SELECT count(*) FROM Tosite WHERE tila=0").fetchone()[0],
            "muut_kirjaamattomat": db.execute(
                "SELECT count(*) FROM Tosite WHERE tila BETWEEN 1 AND 99").fetchone()[0],
            "debet_snt": debit, "kredit_snt": credit, "tileja": len(codes)}, codes


def periods(source):
    years = source.execute("SELECT alkaa,loppuu FROM Tilikausi ORDER BY alkaa").fetchall()
    if not years:
        raise ValueError("Tilikaudet puuttuvat.")
    previous = None
    for start, end in years:
        if not isinstance(start, str) or not isinstance(end, str):
            raise ValueError("Tilikauden päivä puuttuu.")
        a, b = date.fromisoformat(start), date.fromisoformat(end)
        if str(a) != start or str(b) != end or b < a or (
                previous is not None and a - previous != timedelta(days=1)):
            raise ValueError("Tilikausien päivät eivät muodosta yhtenäistä ketjua.")
        previous = b
    return years


def selected_period(db, years):
    """Choose the fiscal year containing the latest posted voucher, ignoring drafts."""
    first, last, missing = db.execute("""
        SELECT min(pvm),max(pvm),count(*)-count(pvm) FROM Tosite WHERE tila>=100
    """).fetchone()
    if missing or (last is not None and not (
            isinstance(first, str) and isinstance(last, str)
            and years[0][0] <= first <= last <= years[-1][1])):
        raise ValueError("Kirjatun tositteen päivä puuttuu tai on tilikausien ulkopuolella.")
    if last is None:
        return years[-1]
    for start, end in years:
        if start <= last <= end:
            return start, end
    raise ValueError("Viimeisen kirjatun tositteen päivä ei ole tilikaudella.")


def period_stats(db, period):
    """Validate all posted amounts for the opening, count only the selected journal."""
    stats, _ = inspect(db)
    n, lines, debit, credit, last = db.execute("""
        SELECT count(distinct t.id),count(v.id),coalesce(sum(v.debetsnt),0),
               coalesce(sum(v.kreditsnt),0),max(t.pvm)
        FROM Tosite t JOIN Vienti v ON v.tosite=t.id
        WHERE t.tila>=100 AND t.pvm BETWEEN ? AND ?
    """, period).fetchone()
    stats.update(aiemmat=stats["tositteet"] - n, tositteet=n, viennit=lines,
                 debet_snt=debit, kredit_snt=credit, viimeinen=last)
    return stats
