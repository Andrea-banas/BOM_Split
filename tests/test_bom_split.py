import unittest
from decimal import Decimal

from app.core.bom_filtering import filter_documentation
from app.core.bom_import import BomImport, BomRow
from app.core.bom_selection import parse_assembly_groups, select_assembly_groups
from app.core.bom_split import BomSplitError, split_bom
from app.core.hsbt_filtering import filter_hsbt
from app.core.sourcing_lookup import SourcingRecord, lookup_sourcing

HEADERS = ("Level", "Item", *(f"Sloupec {i}" for i in range(3, 19)))
BUY = "Buy America"
ASSEMBLE = "Assemble Secheron"
NOBLE = "Noble part"
NOBLES = "Noble parts"


def make_row(line: int, level: int, item: str, *, documentation: bool = False) -> BomRow:
    item_type, extended = ("S-Drawing-Doc", "0") if documentation else ("Part", "7.500")
    values = (str(level), item, "Popis", "", item_type, *("",) * 9, "2.50", "", "", extended)
    return BomRow(line, values, level, item, Decimal("2.50"), Decimal(extended))


def make_records(entries: dict[str, str]) -> tuple[SourcingRecord, ...]:
    return tuple(
        SourcingRecord(item, sourcing=sourcing, material_type="Synthetic")
        for item, sourcing in entries.items()
    )


class TestBomSplit(unittest.TestCase):
    def test_hierarchical_split_keeps_deep_and_sibling_noble_exceptions(self) -> None:
        rows = (
            make_row(2, 1, "ROOT"),
            make_row(4, 2, "ASSEMBLY"),
            make_row(6, 3, "SHARED"),
            make_row(7, 4, "NESTED"),
            make_row(8, 5, "BRANCH"),
            make_row(10, 9, "NOBLE"),
            make_row(11, 10, "CHILD"),
            make_row(12, 11, "NESTED-NOBLE"),
            make_row(13, 9, "NOBLES"),
            make_row(15, 3, "BRANCH"),
            make_row(16, 2, "SHARED"),
            make_row(17, 1, "SECOND"),
            make_row(18, 2, "LEAF-ASSEMBLY"),
        )
        original, = select_assembly_groups(
            BomImport(HEADERS, (), rows), parse_assembly_groups("SECOND, ROOT")
        )
        docs = filter_documentation(original)
        filtered = filter_hsbt(original, docs)
        records = make_records(
            {
                "ROOT": BUY, "ASSEMBLY": ASSEMBLE, "SHARED": BUY, "NESTED": ASSEMBLE,
                "BRANCH": BUY, "NOBLE": NOBLE, "CHILD": BUY, "NESTED-NOBLE": NOBLES,
                "NOBLES": NOBLES, "SECOND": BUY, "LEAF-ASSEMBLY": ASSEMBLE,
            }
        )
        sourcing = lookup_sourcing(filtered, records)
        sourced_rows = sourcing.found_rows
        result = split_bom(original, sourcing)
        kept_indices = (0, 1, 5, 8, 10, 11, 12)
        self.assertEqual(result.kept_rows, tuple(sourced_rows[index] for index in kept_indices))
        for entry, index in zip(result.kept_rows, kept_indices, strict=True):
            self.assertIs(entry, sourced_rows[index])
            self.assertIs(entry.row, rows[index])
            self.assertEqual(entry.row.quantity, Decimal("2.50"))
            self.assertEqual(entry.row.extended_quantity, Decimal("7.500"))
        self.assertEqual(
            tuple(entry.row.line_number for entry in result.removed_rows), (6, 7, 8, 11, 12, 15)
        )
        self.assertIn("Assemble Secheron na řádku TSV 4", result.removed_rows[1].reason)
        self.assertIn("Noble položky na řádku TSV 10", result.removed_rows[4].reason)
        self.assertEqual(original.bom.rows, rows)
        self.assertIs(sourcing.found_rows, sourced_rows)
        self.assertEqual(records[1].sourcing, ASSEMBLE)

    def test_noble_outside_assembly_and_original_filtered_boundaries(self) -> None:
        rows = (
            make_row(2, 1, "ROOT"),
            make_row(3, 2, "NOBLE"),
            make_row(4, 3, "CHILD"),
            make_row(5, 2, "DOC", documentation=True),
            make_row(6, 3, "KEEP"),
            make_row(7, 2, "ASSEMBLY"),
            make_row(8, 3, "CHILD"),
            make_row(10, 1, "SECOND", documentation=True),
            make_row(11, 3, "KEEP"),
        )
        original, = select_assembly_groups(BomImport(HEADERS, (), rows), parse_assembly_groups("ROOT, SECOND"))
        filtered = filter_hsbt(original, filter_documentation(original))
        records = make_records({"ROOT": BUY, "NOBLE": NOBLES, "CHILD": BUY, "KEEP": BUY, "ASSEMBLY": ASSEMBLE})
        result = split_bom(original, lookup_sourcing(filtered, records))
        self.assertEqual(tuple(entry.row.line_number for entry in result.kept_rows), (2, 3, 6, 7, 11))
        self.assertEqual(tuple(entry.row.line_number for entry in result.removed_rows), (4, 8))

    def test_groups_are_independent_and_plain_group_preserves_all_rows(self) -> None:
        rows = (
            make_row(2, 1, "A"),
            make_row(3, 2, "X"),
            make_row(4, 1, "B"),
            make_row(5, 2, "X"),
        )
        first, second = select_assembly_groups(BomImport(HEADERS, (), rows), parse_assembly_groups("A\nB"))
        records = make_records({"A": ASSEMBLE, "B": BUY, "X": BUY})
        for original, kept, removed in ((first, (2,), (3,)), (second, (4, 5), ())):
            with self.subTest(group=original.group.root_items):
                filtered = filter_hsbt(original, filter_documentation(original))
                result = split_bom(original, lookup_sourcing(filtered, records))
                self.assertEqual(tuple(entry.row.line_number for entry in result.kept_rows), kept)
                self.assertEqual(tuple(entry.row.line_number for entry in result.removed_rows), removed)

    def test_refuses_split_with_missing_sourcing(self) -> None:
        rows = (make_row(2, 1, "ROOT"), make_row(3, 2, "UNKNOWN"))
        original, = select_assembly_groups(BomImport(HEADERS, (), rows), parse_assembly_groups("ROOT"))
        filtered = filter_hsbt(original, filter_documentation(original))
        sourcing = lookup_sourcing(filtered, make_records({"ROOT": BUY}))
        with self.assertRaisesRegex(BomSplitError, "doplňte sourcing"):
            split_bom(original, sourcing)

    def test_empty_cleaned_group(self) -> None:
        rows = (make_row(2, 1, "HSBT456401R0001"), make_row(3, 2, "CHILD"))
        original, = select_assembly_groups(BomImport(HEADERS, (), rows), parse_assembly_groups("HSBT456401R0001"))
        filtered = filter_hsbt(original, filter_documentation(original))
        result = split_bom(original, lookup_sourcing(filtered, ()))
        self.assertEqual(result.kept_rows, ())
        self.assertEqual(result.removed_rows, ())

    def test_large_deep_bom(self) -> None:
        rows = (
            make_row(2, 1, "ROOT"),
            make_row(3, 2, "ASSEMBLY"),
            *(make_row(level + 1, level, "PART") for level in range(3, 6003)),
            make_row(6004, 6003, "NOBLE"),
            make_row(6005, 2, "PART"),
        )
        original, = select_assembly_groups(BomImport(HEADERS, (), rows), parse_assembly_groups("ROOT"))
        filtered = filter_hsbt(original, filter_documentation(original))
        records = make_records({"ROOT": BUY, "ASSEMBLY": ASSEMBLE, "PART": BUY, "NOBLE": NOBLE})
        result = split_bom(original, lookup_sourcing(filtered, records))
        self.assertEqual(tuple(entry.row.line_number for entry in result.kept_rows), (2, 3, 6004, 6005))
        self.assertEqual(len(result.removed_rows), 6000)
