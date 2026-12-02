import unittest
from decimal import Decimal

from app.core.bom_filtering import filter_documentation
from app.core.bom_import import BomImport, BomRow
from app.core.bom_selection import parse_assembly_groups, select_assembly_groups
from app.core.hsbt_filtering import HsbtFilteringResult, filter_hsbt
from app.core.sourcing_lookup import (
    MissingSourcingItem,
    SourcingRecord,
    SourcingValidationError,
    lookup_sourcing,
)

HEADERS = ("Level", "Item", "Description", "Test", "Type", *(f"Sloupec {i}" for i in range(6, 19)))


def row(line: int, level: int, item: str, *, documentation: bool = False) -> BomRow:
    item_type, extended = ("S-Drawing-Doc", "0") if documentation else ("Original Type", "1.25")
    values = (str(level), item, "Original Description", "", item_type, *("",) * 9, "1", "", "", extended)
    return BomRow(line, values, level, item, Decimal("1"), Decimal(extended))


def filtered_bom(*children: BomRow) -> HsbtFilteringResult:
    bom = BomImport(HEADERS, (), (row(2, 1, "ROOT"), *children))
    selected, = select_assembly_groups(bom, parse_assembly_groups("ROOT"))
    return filter_hsbt(selected, filter_documentation(selected))


def record(item: str, sourcing: str = "Buy America") -> SourcingRecord:
    return SourcingRecord(item, "Database Description", "Database Type", sourcing, "Metal", "Alert")


class TestSourcingLookup(unittest.TestCase):
    def test_exact_lookup_preserves_leading_zeroes_and_noble_variants(self) -> None:
        filtered = filtered_bom(row(5, 2, "0007"), row(8, 2, "7"))
        result = lookup_sourcing(
            filtered, (record("7", "Noble parts"), record("ROOT"), record("0007", "Noble part"))
        )
        self.assertEqual(tuple(entry.sourcing for entry in result), ("Buy America", "Noble part", "Noble parts"))
        self.assertEqual(tuple(entry.row.item for entry in result), ("ROOT", "0007", "7"))
        self.assertEqual(result[1].material_type, "Metal")

    def test_only_leading_whitespace_and_hyphens_are_removed(self) -> None:
        child = row(5, 2, " \t- -0007-A ")
        filtered = filtered_bom(child)
        result = lookup_sourcing(filtered, (record("ROOT"), record("-0007-A ")))
        self.assertIs(result[1].row, child)
        with self.assertRaises(SourcingValidationError) as caught:
            lookup_sourcing(filtered, (record("ROOT"), record("0007-A")))
        self.assertEqual(caught.exception.missing_items, (MissingSourcingItem(child.item, (5,)),))

    def test_reports_all_missing_items_with_original_occurrences(self) -> None:
        filtered = filtered_bom(row(4, 2, "0001"), row(7, 2, "OTHER"), row(9, 3, "0001"))
        with self.assertRaises(SourcingValidationError) as caught:
            lookup_sourcing(filtered, (record("ROOT"),))
        self.assertEqual(
            caught.exception.missing_items,
            (MissingSourcingItem("0001", (4, 9)), MissingSourcingItem("OTHER", (7,))),
        )
        self.assertIn("řádky TSV 4, 9", str(caught.exception))

    def test_rejects_exact_and_normalized_database_duplicates(self) -> None:
        for duplicate in ("ROOT", " -- ROOT"):
            with self.subTest(duplicate=duplicate):
                with self.assertRaisesRegex(SourcingValidationError, r"Duplicitní Item 'ROOT'.*1, 2"):
                    lookup_sourcing(filtered_bom(), (record("ROOT"), record(duplicate)))

    def test_aggregates_validation_errors_without_returning_a_partial_result(self) -> None:
        filtered = filtered_bom(row(5, 2, "MISSING"), row(6, 2, "BAD"))
        records = (
            record("ROOT"),
            SourcingRecord("BAD"),
            SourcingRecord("BAD", sourcing="Buy America ", material_type=" \t"),
            SourcingRecord("OTHER", sourcing=" ", material_type="Metal"),
        )
        with self.assertRaises(SourcingValidationError) as caught:
            lookup_sourcing(filtered, records)
        errors = caught.exception.record_errors
        self.assertEqual(len(errors), 6)
        self.assertTrue(any("záznam 2" in error and "chybí Sourcing" in error for error in errors))
        self.assertTrue(any("záznam 2" in error and "chybí Material type" in error for error in errors))
        self.assertTrue(any("nepovolený Sourcing 'Buy America '" in error for error in errors))
        self.assertTrue(any("záznam 3" in error and "chybí Material type" in error for error in errors))
        self.assertTrue(any("záznam 4" in error and "chybí Sourcing" in error for error in errors))
        self.assertTrue(any("Duplicitní Item 'BAD'" in error for error in errors))
        self.assertEqual(caught.exception.missing_items, (MissingSourcingItem("MISSING", (5,)),))

    def test_requires_records_only_for_kept_rows(self) -> None:
        first = row(10, 2, "X")
        second = row(18, 3, "X")
        filtered = filtered_bom(
            row(4, 2, "DOC", documentation=True),
            row(5, 2, "HSBT456401R0001"),
            row(6, 3, "HSBT-CHILD"),
            first,
            second,
        )
        original_rows = filtered.filtered_group.bom.rows
        records = (record("ROOT"), record("X", "Assemble Secheron"))
        result = lookup_sourcing(filtered, iter(records))
        self.assertEqual(tuple(entry.row.line_number for entry in result), (2, 10, 18))
        self.assertEqual(tuple(entry.row.item for entry in result), ("ROOT", "X", "X"))
        for entry, original in zip(result, original_rows, strict=True):
            self.assertIs(entry.row, original)
            self.assertEqual(entry.row.values[2], "Original Description")
            self.assertEqual(entry.row.values[4], "Original Type")
        self.assertIs(filtered.filtered_group.bom.rows, original_rows)
        self.assertEqual(records[1].description, "Database Description")
        self.assertEqual(records[1].type, "Database Type")
        self.assertEqual(result[1].sourcing, "Assemble Secheron")
        self.assertEqual(len(filtered.removed_documentation_rows), 1)
        self.assertEqual(len(filtered.removed_hsbt_rows), 2)
