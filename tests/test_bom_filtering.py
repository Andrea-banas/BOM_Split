import unittest
from dataclasses import replace
from decimal import Decimal

from app.core.bom_filtering import BomFilteringError, filter_documentation
from app.core.bom_import import BomImport, BomRow
from app.core.bom_selection import parse_assembly_groups, select_assembly_groups


def make_row(
    line: int, level: int, item: str, item_type: str, extended: str
) -> BomRow:
    values = (str(level), item, "", "", item_type, *("",) * 9, "1", "", "", extended, "99")
    return BomRow(line, values, level, item, Decimal("1"), Decimal(extended))


def make_bom(*rows: BomRow) -> BomImport:
    headers = ("Level", "Item", *(f"Sloupec {i}" for i in range(3, 18)), *("Extended Quantity",) * 2)
    return BomImport(headers, ("Extended Quantity",), rows)


class TestBomFiltering(unittest.TestCase):
    def test_removes_documentation_with_all_decimal_zero_formats(self) -> None:
        root = make_row(2, 1, "A", "Assembly", "1")
        docs = tuple(
            make_row(line, 2, "DOC", "S-Drawing-Doc", quantity)
            for line, quantity in enumerate(("0", "0.0", "0.000", "-0.00"), start=3)
        )
        selected, = select_assembly_groups(make_bom(root, *docs), parse_assembly_groups("A"))
        result = filter_documentation(selected)
        self.assertEqual(result.filtered_group.bom.rows, (root,))
        self.assertEqual(tuple(entry.row for entry in result.removed_rows), docs)
        for entry in result.removed_rows:
            self.assertEqual(entry.reason, "Type (E) je S-Drawing-Doc a Extended Quantity (R) je 0.")

    def test_requires_exact_type_and_zero_extended_quantity(self) -> None:
        bom = make_bom(
            make_row(2, 1, "A", "Assembly", "1"),
            make_row(3, 2, "X", "S-Drawing-Doc", "0.01"),
            make_row(4, 2, "X", "S-Drawing-Doc", "-1"),
            make_row(5, 2, "X", "Other", "0"),
            make_row(6, 2, "X", "s-drawing-doc", "0"),
            make_row(7, 2, "X", "S-Drawing-Doc ", "0"),
        )
        selected, = select_assembly_groups(bom, parse_assembly_groups("A"))
        result = filter_documentation(selected)
        self.assertEqual(result.filtered_group.bom.rows, bom.rows)
        self.assertEqual(result.removed_rows, ())

    def test_keeps_descendants_order_values_lines_and_original_objects(self) -> None:
        root = make_row(2, 1, "A", "Assembly", "1")
        doc = make_row(4, 2, "X", "S-Drawing-Doc", "0.000")
        child = make_row(5, 3, "X", "Part", "0")
        sibling = make_row(8, 2, "X", "S-Drawing-Doc", "2")
        bom = make_bom(root, doc, child, sibling)
        original_rows = bom.rows
        selected, = select_assembly_groups(bom, parse_assembly_groups("A"))
        selected_rows = selected.bom.rows

        result = filter_documentation(selected)
        filtered = result.filtered_group
        self.assertIs(filtered.group, selected.group)
        self.assertIs(filtered.bom.headers, bom.headers)
        self.assertIs(filtered.bom.duplicate_headers, bom.duplicate_headers)
        self.assertEqual(tuple(row.line_number for row in filtered.bom.rows), (2, 5, 8))
        for actual, expected in zip(filtered.bom.rows, (root, child, sibling), strict=True):
            self.assertIs(actual, expected)
        self.assertIs(result.removed_rows[0].row, doc)
        self.assertIs(bom.rows, original_rows)
        self.assertIs(selected.bom.rows, selected_rows)
        self.assertEqual(selected.bom.rows, (root, doc, child, sibling))

    def test_empty_group_preserves_metadata(self) -> None:
        selected, = select_assembly_groups(
            make_bom(make_row(2, 1, "A", "Assembly", "1")), parse_assembly_groups("A")
        )
        empty = replace(selected, bom=replace(selected.bom, rows=()))
        result = filter_documentation(empty)
        self.assertEqual(result.filtered_group, empty)
        self.assertEqual(result.removed_rows, ())

    def test_groups_are_filtered_independently(self) -> None:
        first = make_row(2, 1, "A", "Assembly", "1")
        second = make_row(4, 1, "B", "Assembly", "1")
        first_doc = make_row(3, 2, "X", "S-Drawing-Doc", "0")
        second_doc = make_row(5, 2, "X", "S-Drawing-Doc", "0")
        groups = select_assembly_groups(
            make_bom(first, first_doc, second, second_doc), parse_assembly_groups("B\nA")
        )
        first_result, second_result = map(filter_documentation, groups)
        self.assertEqual(first_result.filtered_group.bom.rows, (second,))
        self.assertEqual(second_result.filtered_group.bom.rows, (first,))
        self.assertIs(first_result.removed_rows[0].row, second_doc)
        self.assertIs(second_result.removed_rows[0].row, first_doc)

    def test_missing_physical_column_e_reports_original_line(self) -> None:
        root = make_row(2, 1, "A", "Assembly", "1")
        row = make_row(9, 2, "X", "Part", "1")
        incomplete = replace(row, values=row.values[:4])
        selected, = select_assembly_groups(make_bom(root, incomplete), parse_assembly_groups("A"))
        with self.assertRaisesRegex(BomFilteringError, r"Řádek TSV 9:.*sloupec E"):
            filter_documentation(selected)
