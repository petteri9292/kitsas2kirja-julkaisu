"""Release CLI. Display concise checks and publish only the .kirja file."""
import argparse
import sqlite3
import subprocess
import sys
from decimal import InvalidOperation
from pathlib import Path

from . import audit, kitsas_reader
from .convert import Cancelled, convert
from .database import snapshot
from .preflight import analyze, digest


def confirm(preview, yes):
    print(preview.text(), flush=True)
    if yes or not preview.notices:
        return True
    if not sys.stdin or not sys.stdin.isatty():
        raise Cancelled("Tarkista huomautukset. Hyväksy ne komentorivillä valitsimella --yes.")
    try:
        return input("Jatketaanko muunnosta? [k/E] ").strip().lower() in {"k", "kyllä", "y", "yes"}
    except (EOFError, KeyboardInterrupt):
        return False


def verify_transfer(source, output):
    before = [digest(source), digest(output)]
    with kitsas_reader.source_snapshot(source) as db, snapshot(output) as target:
        checked = audit.check(db, target)
    if before != [digest(source), digest(output)]:
        raise ValueError("Tiedosto muuttui tarkistuksen aikana.")
    start, end = checked["period"]
    print(f"Siirto täsmää. Tilikausi {start} – {end}, {checked['vouchers']} lähdetositetta, "
          f"{checked['postings']} vientiä, {checked['opening_lines']} avausvientiä ja "
          f"{checked['receipt_links']} tositeliitettä.")


def main():
    parser = argparse.ArgumentParser(
        prog="kitsas2kirja", description="Siirrä viimeisin kirjattu tilikausi ja alkusaldot Kirjaan.")
    parser.add_argument("source", type=Path, help="Suljettu Kitsas-kopio")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--analyze", action="store_true", help="Tarkista lähde ilman muunnosta (oletus)")
    mode.add_argument("-o", "--output", type=Path, help="Luo uusi .kirja-tiedosto")
    mode.add_argument("--verify-transfer", type=Path, help="Tarkista muuttamaton muunnos uudelleen")
    parser.add_argument("--yes", action="store_true", help="Hyväksy muunnoksen huomautukset etukäteen")
    parser.add_argument("--cli", type=Path, help="Kirjan komentorivityökalun polku")
    args = parser.parse_args()
    if not args.output and (args.cli or args.yes):
        parser.error("--cli ja --yes edellyttävät muunnosta (-o).")
    try:
        if args.output:
            result = convert(args.source, args.output, cli=args.cli, confirm=lambda p: confirm(p, args.yes))
            print(f"Luotu ja täsmäytetty {args.output} ({result['kirja']}).")
            for message in result["warnings"]:
                print(message)
            print("Tarkista Kirjassa tilikausien lukitus ja uusien kirjausten ALV-oletukset.")
        elif args.verify_transfer:
            verify_transfer(args.source, args.verify_transfer)
        else:
            print(analyze(args.source).text())
    except Cancelled as exc:
        parser.exit(1, f"{exc}\n")
    except (ValueError, KeyError, TypeError, InvalidOperation, OSError, sqlite3.Error,
            subprocess.TimeoutExpired) as exc:
        parser.exit(2, f"Käsittely keskeytyi. {exc}\n")


if __name__ == "__main__":
    main()
