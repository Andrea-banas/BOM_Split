"""Vytvoří ověřený snímek sourcingové SQLite v2/v3 do nového souboru."""

import argparse
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Sequence

from app.core.database import ItemDatabase


def backup_sourcing_database(source: Path, destination: Path) -> None:
    source = source.resolve(strict=True)
    destination = destination.absolute()
    related = (destination, *(destination.with_name(destination.name + suffix)
                              for suffix in ("-wal", "-shm", "-journal")))
    if any(path.exists() or path.is_symlink() for path in related):
        raise FileExistsError("Cílový soubor nebo jeho doprovodné soubory již existují.")
    ItemDatabase(source).check_schema(allow_v2=True)

    # SQLite Backup API zahrne potvrzené transakce i z WAL a nezmění zdrojovou databázi.
    with TemporaryDirectory(prefix=".sourcing-backup-", dir=destination.parent) as work:
        snapshot = Path(work) / "snapshot.sqlite3"
        os.close(os.open(snapshot, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        with closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)) as reader:
            with closing(sqlite3.connect(snapshot)) as writer:
                reader.backup(writer)
                if (writer.execute("PRAGMA quick_check").fetchall() != [("ok",)]
                        or writer.execute("PRAGMA foreign_key_check").fetchone() is not None):
                    raise ValueError("Záloha neprošla kontrolou integrity SQLite.")
        ItemDatabase(snapshot).check_schema(allow_v2=True)
        if os.name == "nt":
            snapshot.rename(destination)
        else:
            os.link(snapshot, destination)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Existující SQLite databáze v2 nebo v3")
    parser.add_argument("destination", type=Path, help="Nový soubor v existující soukromé složce")
    args = parser.parse_args(argv)
    try:
        backup_sourcing_database(args.source, args.destination)
    except (OSError, sqlite3.Error, ValueError) as error:
        print(f"Záloha nebyla vytvořena. {error}", file=sys.stderr)
        return 1
    print(f"Ověřený snímek SQLite: {args.destination}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
