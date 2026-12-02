import unittest
from decimal import Decimal

from app.core.bom_filtering import filter_documentation
from app.core.bom_import import BomImport, BomRow
from app.core.bom_selection import parse_assembly_groups, select_assembly_groups
from app.core.hsbt_filtering import filter_hsbt

HSBT = "HSBT456401R0001"
HEADERS = ("Level", "Item", *(f"Sloupec {i}" for i in range(3, 19)))


def row(line: int, level: int, item: str, *, documentation: bool = False) -> BomRow:
    item_type, extended = ("S-Drawing-Doc", "0.000") if documentation else ("Part", "1")
    values = (str(level), item, "", "", item_type, *("",) * 9, "1", "", "", extended)
    return BomRow(line, values, level, item, Decimal("1"), Decimal(extended))


class TestHsbtFiltering(unittest.TestCase):
    def test_normalizes_hsbt_prefix_without_changing_original_items_or_boundaries(self) -> None:
        rows = (
            row(2, 1, "A"),
            row(3, 2, f" \t-  --{HSBT}", documentation=True),
            row(4, 3, "DOC-CHILD", documentation=True),
            row(5, 4, "DESCENDANT"),
            row(6, 2, f"--{HSBT}-OTHER"),
            row(7, 3, "SIBLING-CHILD"),
            row(8, 2, f" -{HSBT} "),
            row(9, 2, f"--{HSBT}"),
            row(10, 3, "SECOND-DESCENDANT"),
            row(11, 2, "SIBLING"),
        )
        original, = select_assembly_groups(BomImport(HEADERS, (), rows), parse_assembly_groups("A"))
        result = filter_hsbt(original, filter_documentation(original))
        self.assertEqual(result.filtered_group.bom.rows, (rows[0], *rows[4:7], rows[9]))
        self.assertEqual(tuple(entry.row.line_number for entry in result.removed_hsbt_rows), (3, 4, 5, 9, 10))
        self.assertEqual(tuple(entry.row.line_number for entry in result.removed_documentation_rows), (3, 4))
        self.assertIs(result.removed_hsbt_rows[0].row, rows[1])
        self.assertEqual(result.removed_hsbt_rows[0].row.item, f" \t-  --{HSBT}")
        self.assertEqual(original.bom.rows, rows)

    def test_removes_deep_descendants_and_preserves_same_item_outside(self) -> None:
        rows = (
            row(2, 1, "A"),
            row(4, 2, HSBT),
            row(5, 3, "X"),
            row(8, 4000, "SYNTHETIC-NOBLE"),
            row(9, 2, "X"),
            row(10, 3, f"{HSBT}-OTHER"),
        )
        original, = select_assembly_groups(BomImport(HEADERS, (), rows), parse_assembly_groups("A"))
        result = filter_hsbt(original, filter_documentation(original))
        self.assertEqual(result.filtered_group.bom.rows, (rows[0], *rows[4:]))
        self.assertEqual(tuple(entry.row.line_number for entry in result.removed_hsbt_rows), (4, 5, 8))
        self.assertIn("řádku TSV 4", result.removed_hsbt_rows[-1].reason)

    def test_nested_and_separate_occurrences_end_at_equal_or_lower_level(self) -> None:
        rows = (
            row(2, 1, "A"),
            row(3, 3, HSBT),
            row(4, 4, HSBT),
            row(5, 5, "CHILD"),
            row(6, 4, "OUTSIDE-NESTED"),
            row(7, 2, "LOWER"),
            row(8, 3, HSBT),
            row(9, 3, "EQUAL"),
        )
        original, = select_assembly_groups(BomImport(HEADERS, (), rows), parse_assembly_groups("A"))
        result = filter_hsbt(original, filter_documentation(original))
        self.assertEqual(result.filtered_group.bom.rows, (rows[0], rows[5], rows[7]))
        self.assertEqual(tuple(entry.row for entry in result.removed_hsbt_rows), (*rows[1:5], rows[6]))
        self.assertIn("řádku TSV 4", result.removed_hsbt_rows[2].reason)
        self.assertIn("řádku TSV 3", result.removed_hsbt_rows[3].reason)

    def test_documentation_root_still_ends_hsbt_at_assembly_boundary(self) -> None:
        rows = (
            row(2, 1, HSBT),
            row(3, 2, "END-OF-FIRST"),
            row(6, 1, "B", documentation=True),
            row(7, 2, "START-OF-SECOND"),
            row(8, 2, HSBT),
        )
        original, = select_assembly_groups(BomImport(HEADERS, (), rows), parse_assembly_groups("B, " + HSBT))
        result = filter_hsbt(original, filter_documentation(original))
        self.assertEqual(result.filtered_group.bom.rows, (rows[3],))
        self.assertEqual(tuple(entry.row for entry in result.removed_hsbt_rows), (*rows[:2], rows[4]))
        self.assertIs(result.removed_documentation_rows[0].row, rows[2])

    def test_uses_original_boundaries_and_retains_both_audits(self) -> None:
        rows = (
            row(2, 1, "A"),
            row(3, 2, "BEFORE", documentation=True),
            row(4, 3, HSBT, documentation=True),
            row(5, 4, "DOC-CHILD", documentation=True),
            row(6, 4, "PART-CHILD"),
            row(8, 2, "BOUNDARY", documentation=True),
            row(9, 4, "KEEP"),
        )
        bom = BomImport(HEADERS, (), rows)
        original, = select_assembly_groups(bom, parse_assembly_groups("A"))
        original_rows = original.bom.rows
        documentation = filter_documentation(original)
        documentation_rows = documentation.filtered_group.bom.rows

        result = filter_hsbt(original, documentation)

        self.assertIs(result.removed_documentation_rows, documentation.removed_rows)
        self.assertEqual(tuple(entry.row for entry in result.removed_documentation_rows), (*rows[1:4], rows[5]))
        self.assertEqual(tuple(entry.row for entry in result.removed_hsbt_rows), rows[2:5])
        self.assertIs(result.filtered_group.bom.rows[1], rows[6])
        self.assertEqual(result.filtered_group.bom.rows, (rows[0], rows[6]))
        self.assertIs(bom.rows, rows)
        self.assertIs(original.bom.rows, original_rows)
        self.assertIs(documentation.filtered_group.bom.rows, documentation_rows)
        self.assertEqual(documentation_rows, (rows[0], rows[4], rows[6]))

    def test_absence_preserves_documentation_result(self) -> None:
        rows = (row(2, 1, "A"), row(3, 2, "DOC", documentation=True), row(4, 2, HSBT.lower()))
        original, = select_assembly_groups(BomImport(HEADERS, (), rows), parse_assembly_groups("A"))
        documentation = filter_documentation(original)
        result = filter_hsbt(original, documentation)
        self.assertIs(result.filtered_group, documentation.filtered_group)
        self.assertIs(result.removed_documentation_rows, documentation.removed_rows)
        self.assertEqual(result.removed_hsbt_rows, ())
