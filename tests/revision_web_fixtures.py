"""Syntetická dávka pro automatické testy i ruční průchod v prohlížeči."""

from dataclasses import dataclass
from pathlib import Path

from app.core.database import ItemData, ItemDatabase
from app.core.item_normalization import normalize_item
from test_revision_input import bom_row, make_tsv, make_workbook

MISSING = "DEMO-ADD"


@dataclass(frozen=True)
class RevisionFixture:
    oracle: Path
    history: tuple[Path, ...]
    database: ItemDatabase
    uploads: Path


def build_revision_fixture(folder: Path) -> RevisionFixture:
    folder.mkdir()
    uploads = folder / "uploads"
    uploads.mkdir()
    roots = tuple(bom_row(1, f"00{number}", extended="1", cost="2.5") for number in range(1001, 1007))
    a, b, c, d, e, f = roots
    old = (
        (a, bom_row(2, "DEMO-CHANGE", revision="A", extended="2"), bom_row(2, "DEMO-DISABLE"),
         bom_row(2, "DEMO-CLEAR", revision="C"), b, bom_row(2, "DEMO-SHARED")),
        (c, bom_row(2, "DEMO-RELEASE", revision=""), d, bom_row(2, "DEMO-TRANSFER")),
        (e, bom_row(2, "DEMO-ADJUST", extended="5"), f, bom_row(2, "DEMO-SHARED")),
    )
    new = (
        a, bom_row(2, "DEMO-CHANGE", revision="B", extended="3", cost="1.35"),
        bom_row(2, MISSING, extended="0.5", cost="0"), bom_row(2, "DEMO-CLEAR", revision=""),
        b, bom_row(2, "DEMO-SHARED"), c, bom_row(2, "DEMO-RELEASE", revision="C"),
        d, e, bom_row(2, "DEMO-TRANSFER"), bom_row(2, "DEMO-ADJUST", extended="4"),
        f, bom_row(2, "DEMO-SHARED"), bom_row(2, "DEMO-ZERO", extended="0", cost="0"),
    )
    oracle = make_tsv(folder, new)
    history = tuple(
        make_workbook(folder, f"Demo_{index}", revision, rows, costs=costs)
        for index, (revision, rows, costs) in enumerate(zip(
            ("A00", "C03", "A08"), old, (None, {"DEMO-TRANSFER": "0"}, {}), strict=True,
        ), 1)
    )
    database = ItemDatabase(folder / "synthetic.sqlite3")
    database.initialize()
    for item in dict.fromkeys(normalize_item(row[1]) for row in new):
        if item != MISSING:
            database.insert(ItemData(item, sourcing="Buy America", material_type="Synthetic material"), actor="fixture")
    (folder / "EXPECTED.txt").write_text(
        """BOM Revision | synthetic browser acceptance fixture

Open http://127.0.0.1:5000/bom-split/revision/upload
Upload synthetic-oracle.tsv and the three BOM_Sourcing_Split_Demo_*.xlsx files.

Demo_1: assemblies 001001 and 001002, A00 -> A01, 5 changes.
Demo_2: assemblies 001003 and 001004, C03 -> C04, 2 changes.
Demo_3: assemblies 001005 and 001006, A08 -> A09, 3 changes.

Fix DEMO-ADD with Sourcing = Buy America and Material type = Synthetic metal.
Generate revision. Expect three updated workbooks and a combined report with 10 rows.
The ZIP contains all four Excel files. The first historical workbook has no COST.

001001 DEMO-CHANGE Quantity change 2 -> 3 and a separate Revision change to B, current Unit Cost 1.35.
001001 DEMO-ADD Add 0 -> 0.5, Unit Cost 0.
001001 DEMO-CLEAR Oracle Revision C -> blank, Action Revision change, 2 -> 2.
001001 DEMO-DISABLE Disable 2 -> 0.
001003 DEMO-RELEASE Oracle Revision blank -> C, Action Revision change, 2 -> 2.
001004 DEMO-TRANSFER Disable 2 -> 0, historic Unit Cost 0.
001005 DEMO-ADJUST Quantity change 5 -> 4.
001005 DEMO-TRANSFER Add 0 -> 2, Unit Cost blank.
001006 DEMO-ZERO Add 0 -> 0, Unit Cost 0.
""",
        encoding="utf-8",
    )
    return RevisionFixture(oracle, history, database, uploads)
