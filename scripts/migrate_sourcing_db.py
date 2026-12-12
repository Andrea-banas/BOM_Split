"""Výslovná migrace sourcingové SQLite v2 → v3 s povinnou ověřenou zálohou."""

import argparse
import sqlite3
import sys
from pathlib import Path

from app.core.database import ItemDatabase
from scripts.backup_sourcing_db import backup_sourcing_database


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("--backup", type=Path, required=True, help="Nový soubor zálohy v existující soukromé složce")
    parser.add_argument("--confirm-v3", action="store_true", required=True, help="Výslovné potvrzení změny schématu")
    args = parser.parse_args(argv)
    try:
        backup_sourcing_database(args.database, args.backup)
        ItemDatabase(args.database).migrate_v2()
    except (OSError, sqlite3.Error, ValueError) as error:
        print(f"Migrace nebyla dokončena: {error}", file=sys.stderr)
        return 1
    print(f"Migrace v3 dokončena. Ověřená záloha: {args.backup}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
