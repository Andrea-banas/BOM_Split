"""Výhradně syntetická data pro webovou a CLI kontrolu sourcingu."""

import csv
import sqlite3
from contextlib import closing
from pathlib import Path

from app.core.database import ItemData, ItemDatabase

ROOTS = ("00001", "00002", "00003")
GROUPS = "\n".join(ROOTS)
ROWS = (
    (1, "00001", "Synthetic Secheron assembly", "Assembly", 1),
    (2, "BASE-LEVEL2", "Synthetic intermediate assembly", "Assembly", 1),
    (3, "BASE-LEVEL3", "Synthetic intermediate part", "Part", 1),
    (4, " --00009", "Deep Noble item", "Part", 1),
    (5, "NOBLE-CHILD", "Synthetic Noble child", "Part", 1),
    (2, "00077", "Shared <QA & first> description", "Assembly variant", 1),
    (2, "DOC-ZERO", "Synthetic zero document", "S-Drawing-Doc", 0),
    (2, "DOC-KEEP", "Synthetic nonzero document", "S-Drawing-Doc", 2),
    (2, " --HSBT456401R0001", "Synthetic filtered assembly", "Assembly", 1),
    (3, "HSBT-CHILD", "Synthetic filtered child", "Part", 1),
    (1, "00002", "Synthetic American assembly", "Assembly", 1),
    (2, " --00077", "Alternate description", "Part variant", 1),
    (2, "BAD-SOURCE", "Synthetic invalid sourcing", "Part", 1),
    (2, "NOBLE-SINGLE", "Synthetic Noble part", "Part", 1),
    (1, "00003", "Synthetic Secheron USA assembly", "Assembly", 1),
    (2, "00077", "Alternate description", "Part variant", 1),
    (2, "BAD-MATERIAL", "Synthetic missing material type", "Part", 1),
    (2, "ACQ", "Synthetic purchased part", "Part", 1),
    (1, "00004", "Synthetic unselected assembly", "Assembly", 1),
    (2, "UNSELECTED", "Synthetic unselected part", "Part", 1),
)


def create_qa_data(directory: Path, *, extra_missing: int = 0) -> tuple[Path, ItemDatabase]:
    path = directory / "synthetic-qa.tsv"
    headers = [f"Column {index}" for index in range(19)]
    for index, name in (
        (0, "Level"), (1, "Item"), (2, "Description"), (4, "Type"),
        (14, "Quantity"), (17, "Extended Quantity"), (18, "Unit Cost"),
    ):
        headers[index] = name
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(headers)
        extra_rows = tuple((2, f"00{index:05d}", f"Synthetic QA row {index}", "Part", 1)
                           for index in range(1, extra_missing + 1))
        for level, item, description, item_type, extended in (*ROWS[:-2], *extra_rows, *ROWS[-2:]):
            row = [""] * len(headers)
            row[0], row[1], row[2], row[4] = str(level), item, description, item_type
            row[14], row[17], row[18] = "1", str(extended), "1.25"
            writer.writerow(row)
    db = ItemDatabase(directory / "synthetic-qa.sqlite3")
    db.initialize()
    for item, sourcing in (
        ("00001", "Assemble Secheron"), ("BASE-LEVEL2", "Buy Secheron"),
        ("BASE-LEVEL3", "Assemble America"), ("NOBLE-CHILD", "Buy Secheron USA"),
        ("DOC-KEEP", "Buy America"), ("00002", "Assemble America"), ("NOBLE-SINGLE", "Noble part"),
        ("00003", "Buy Secheron USA"), ("ACQ", "Buy Secheron"), ("BAD-SOURCE", "Buy America"),
        ("BAD-MATERIAL", "Buy America"),
    ):
        db.insert(ItemData(item, sourcing=sourcing, material_type=None if item == "BAD-MATERIAL" else "Synthetic"))
    with closing(sqlite3.connect(db.path)) as conn, conn:
        conn.execute("UPDATE items SET sourcing = ? WHERE item_key = ?", ("<QA invalid>", "BAD-SOURCE"))
    return path, db
