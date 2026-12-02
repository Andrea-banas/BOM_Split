import unittest
from dataclasses import replace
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
        self.assertEqual(tuple(entry.sourcing for entry in result.found_rows), ("Buy America", "Noble part", "Noble parts"))
        self.assertEqual(tuple(entry.row.item for entry in result.found_rows), ("ROOT", "0007", "7"))
        self.assertEqual(result.found_rows[1].material_type, "Metal")
        self.assertEqual(result.missing_items, ())
        self.assertTrue(result.ready_for_split_export)

    def test_only_leading_whitespace_and_hyphens_are_removed(self) -> None:
        child = row(5, 2, " \t- -0007-A ")
        filtered = filtered_bom(child)
        result = lookup_sourcing(filtered, (record("ROOT"), record("-0007-A ")))
        self.assertIs(result.found_rows[1].row, child)
        missing = lookup_sourcing(filtered, (record("ROOT"), record("0007-A")))
        self.assertEqual(missing.missing_items, (MissingSourcingItem("0007-A ", (child,)),))
        self.assertFalse(missing.ready_for_split_export)

    def test_reports_all_missing_items_with_original_occurrences(self) -> None:
        first = row(4, 2, " -0001")
        other = row(7, 2, "OTHER")
        later = row(9, 3, "0001")
        later = replace(later, values=(*later.values[:2], "Other description", "", "Other type", *later.values[5:]))
        filtered = filtered_bom(first, other, later)
        result = lookup_sourcing(filtered, (record("ROOT"),))
        self.assertEqual(tuple(entry.row.item for entry in result.found_rows), ("ROOT",))
        self.assertEqual(
            result.missing_items,
            (MissingSourcingItem("0001", (first, later)), MissingSourcingItem("OTHER", (other,))),
        )
        item = result.missing_items[0]
        self.assertEqual((item.item, item.description, item.type), (" -0001", "Original Description", "Original Type"))
        self.assertEqual(item.line_numbers, (4, 9))
        self.assertEqual(item.occurrence_count, 2)
        self.assertIs(item.occurrences[1], later)
        self.assertFalse(result.ready_for_split_export)
        completed = lookup_sourcing(filtered, (record("ROOT"), record(item.normalized_item), record("OTHER")))
        self.assertTrue(completed.ready_for_split_export)
        self.assertEqual(completed.missing_items, ())
        self.assertEqual(tuple(entry.row.line_number for entry in completed.found_rows), (2, 4, 7, 9))

    def test_rejects_exact_and_normalized_database_duplicates(self) -> None:
        for duplicate in ("ROOT", " -- ROOT"):
            with self.subTest(duplicate=duplicate):
                with self.assertRaisesRegex(SourcingValidationError, r"Duplicitní Item 'ROOT'.*1, 2"):
                    lookup_sourcing(filtered_bom(), (record("ROOT"), record(duplicate)))

    def test_aggregates_validation_errors_without_returning_a_partial_result(self) -> None:
        missing = row(5, 2, "MISSING")
        filtered = filtered_bom(missing, row(6, 2, "BAD"))
        records = (
            record("ROOT"),
            SourcingRecord("BAD"),
            SourcingRecord("BAD", sourcing="Buy America ", material_type=" \t"),
            SourcingRecord("OTHER", sourcing=" ", material_type="Metal"),
        )
        with self.assertRaises(SourcingValidationError) as caught:
            lookup_sourcing(filtered, records)
        errors = caught.exception.record_errors
        self.assertEqual(len(errors), 5)
        self.assertTrue(any("záznam 2" in error and "chybí Sourcing" in error for error in errors))
        self.assertTrue(any("záznam 2" in error and "chybí Material type" in error for error in errors))
        self.assertTrue(any("nepovolený Sourcing 'Buy America '" in error for error in errors))
        self.assertTrue(any("záznam 3" in error and "chybí Material type" in error for error in errors))
        self.assertTrue(any("Duplicitní Item 'BAD'" in error for error in errors))
        self.assertEqual(caught.exception.missing_items, (MissingSourcingItem("MISSING", (missing,)),))

    def test_incomplete_unused_record_is_validated_when_item_is_used(self) -> None:
        incomplete = SourcingRecord("0007", material_type="Metal")
        records = (record("ROOT"), incomplete)
        result = lookup_sourcing(filtered_bom(), records)
        self.assertTrue(result.ready_for_split_export)
        self.assertEqual(tuple(entry.row.item for entry in result.found_rows), ("ROOT",))

        with self.assertRaisesRegex(SourcingValidationError, r"Item '0007': chybí Sourcing"):
            lookup_sourcing(filtered_bom(row(5, 2, " -0007")), records)

    def test_incomplete_matching_record_raises_validation_error(self) -> None:
        filtered = filtered_bom(row(5, 2, " -0007"))
        for bad_record, field in (
            (SourcingRecord("0007", material_type="Metal"), "Sourcing"),
            (SourcingRecord("0007", sourcing="Buy America"), "Material type"),
        ):
            with self.subTest(field=field):
                with self.assertRaisesRegex(SourcingValidationError, rf"Item '0007': chybí {field}") as caught:
                    lookup_sourcing(filtered, (record("ROOT"), bad_record))
                self.assertEqual(caught.exception.missing_items, ())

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
        records = (
            record("ROOT"),
            record("X", "Assemble Secheron"),
            SourcingRecord("DOC"),
            SourcingRecord("HSBT-CHILD", sourcing="Invalid"),
            SourcingRecord(" -HSBT-CHILD"),
        )
        result = lookup_sourcing(filtered, iter(records)).found_rows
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
