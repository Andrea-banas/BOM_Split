import csv
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from app.core.bom_import import BomImport, BomRow, import_bom
from app.core.bom_selection import (
    BomSelectionError,
    parse_assembly_groups,
    select_assembly_groups,
)

HEADERS = ("Level", "Item", *(f"Sloupec {i}" for i in range(3, 21)))


def make_values(level: int, item: str) -> tuple[str, ...]:
    return (str(level), item, *("test" for _ in range(12)), "1.25", "", "", "2.50", "", "")


def make_bom(*entries: tuple[int, str]) -> BomImport:
    rows = tuple(
        BomRow(line, make_values(level, item), level, item, Decimal("1.25"), Decimal("2.50"))
        for line, (level, item) in enumerate(entries, start=2)
    )
    return BomImport(HEADERS, (), rows)


class TestBomSelection(unittest.TestCase):
    def test_selects_root_and_descendants_until_next_root(self) -> None:
        bom = make_bom((1, "A"), (2, "X"), (3, "Y"), (1, "B"), (2, "Z"))
        result, = select_assembly_groups(bom, parse_assembly_groups("A"))
        self.assertEqual(result.bom.rows, bom.rows[:3])

    def test_two_roots_follow_tsv_order_and_skip_other_assemblies(self) -> None:
        bom = make_bom((1, "A"), (2, "X"), (1, "B"), (2, "Y"), (1, "C"), (2, "Z"))
        result, = select_assembly_groups(bom, parse_assembly_groups(" C, A"))
        self.assertEqual(result.group.root_items, ("C", "A"))
        self.assertEqual(result.bom.rows, bom.rows[:2] + bom.rows[4:])

    def test_multiple_independent_groups_can_reuse_a_root(self) -> None:
        bom = make_bom((1, "A"), (2, "X"), (1, "B"), (2, "Y"))
        results = select_assembly_groups(bom, parse_assembly_groups("B\r\nA, B\r\n"))
        self.assertEqual(tuple(result.group.line_number for result in results), (1, 2))
        self.assertEqual(tuple(result.bom.rows for result in results), (bom.rows[2:], bom.rows))

    def test_level_zero_ends_subtree_and_excludes_orphan_rows(self) -> None:
        bom = make_bom((2, "Z"), (1, "A"), (2, "X"), (0, "STOP"), (2, "Y"), (1, "B"))
        first, second = select_assembly_groups(bom, parse_assembly_groups("A\nB"))
        self.assertEqual(first.bom.rows, bom.rows[1:3])
        self.assertEqual(second.bom.rows, bom.rows[-1:])

    def test_deep_nesting_and_repeated_items_stay_in_order(self) -> None:
        bom = make_bom((1, "A"), (2, "X"), (4000, "X"), (3, "A"), (2, "X"))
        result, = select_assembly_groups(bom, parse_assembly_groups("A"))
        self.assertEqual(result.bom.rows, bom.rows)

    def test_root_item_matches_exactly_and_only_at_level_one(self) -> None:
        bom = make_bom((1, "0001"), (2, "000"), (0, "STOP"))
        for item in ("000", "1", "STOP"):
            with self.subTest(item=item):
                with self.assertRaisesRegex(BomSelectionError, rf"'{item}'.*Level=1 chybí"):
                    select_assembly_groups(bom, parse_assembly_groups(item))

    def test_duplicate_root_reports_tsv_row_numbers(self) -> None:
        bom = make_bom((1, "A"), (2, "X"), (1, "A"), (1, "B"))
        with self.assertRaisesRegex(BomSelectionError, r"'A'.*duplicitní.*řádky TSV 2, 4"):
            select_assembly_groups(bom, parse_assembly_groups("A"))
        result, = select_assembly_groups(bom, parse_assembly_groups("B"))
        self.assertEqual(result.bom.rows, bom.rows[-1:])

    def test_normalizes_only_leading_whitespace_and_dashes_on_both_sides(self) -> None:
        bom = make_bom(
            (1, "\t -  -00071"), (2, "X"), (1, "--ZX-402 "), (2, "Y"), (1, "ZX-402")
        )
        result, = select_assembly_groups(bom, parse_assembly_groups(" - ZX-402 ,\t--00071"))
        self.assertEqual(result.group.root_items, ("--ZX-402 ", "\t -  -00071"))
        self.assertEqual(result.bom.rows, bom.rows[:4])
        self.assertIs(result.bom.rows[0], bom.rows[0])
        exact_tail, = select_assembly_groups(bom, parse_assembly_groups("ZX-402"))
        self.assertEqual(exact_tail.bom.rows, bom.rows[-1:])

    def test_normalized_collision_rejects_even_an_exact_match(self) -> None:
        bom = make_bom((1, "A-772"), (2, "X"), (1, " \t--A-772"))
        with self.assertRaisesRegex(BomSelectionError, r"shoda je nejednoznačná.*řádky TSV 2, 4"):
            select_assembly_groups(bom, parse_assembly_groups("A-772"))

    def test_rejects_duplicate_and_empty_normalized_requests(self) -> None:
        with self.assertRaisesRegex(BomSelectionError, "opakovaně"):
            parse_assembly_groups("019, - -019")
        with self.assertRaisesRegex(BomSelectionError, "chybí Item"):
            parse_assembly_groups("019, - -")

    def test_repeated_root_in_one_group_is_invalid(self) -> None:
        with self.assertRaisesRegex(BomSelectionError, r"Řádek zadání 2:.*'A'.*opakovaně"):
            parse_assembly_groups("B\nA, A")

    def test_empty_and_malformed_input(self) -> None:
        for text in ("", " \r\n", ",A", "A,", "A,,B", "A\n\nB"):
            with self.subTest(text=text):
                with self.assertRaises(BomSelectionError):
                    parse_assembly_groups(text)
        with self.assertRaises(BomSelectionError):
            select_assembly_groups(make_bom((1, "A")), ())

    def test_validates_all_groups_before_returning_a_result(self) -> None:
        bom = make_bom((1, "A"), (1, "B"), (1, "B"))
        with self.assertRaises(BomSelectionError) as caught:
            select_assembly_groups(bom, parse_assembly_groups("A\nMISSING\nB"))
        self.assertIn("Řádek zadání 2: kořen 'MISSING'", str(caught.exception))
        self.assertIn("Řádek zadání 3: kořen 'B'", str(caught.exception))

    def test_preserves_imported_rows_columns_line_numbers_and_source(self) -> None:
        headers = HEADERS[:17] + ("Extended Quantity",) * 2 + HEADERS[19:]
        first = list(make_values(1, "0002"))
        first[3] = "První\nDruhý"
        with TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.tsv"
            with path.open("w", encoding="utf-16", newline="") as stream:
                csv.writer(stream, delimiter="\t").writerows(
                    (headers, first, make_values(1, "0001"), make_values(2, "0002"))
                )
            source = path.read_bytes()
            bom = import_bom(path)
            original_rows = bom.rows
            result, = select_assembly_groups(bom, parse_assembly_groups("0001"))
            self.assertIs(result.bom.headers, bom.headers)
            self.assertEqual(result.bom.duplicate_headers, ("Extended Quantity",))
            self.assertIs(result.bom.rows[0], original_rows[1])
            self.assertIs(result.bom.rows[1], original_rows[2])
            self.assertEqual(tuple(row.line_number for row in result.bom.rows), (4, 5))
            self.assertIs(bom.rows, original_rows)
            self.assertEqual(path.read_bytes(), source)

    def test_selects_from_thousands_of_rows(self) -> None:
        entries = [(level, item) for root in range(2500) for level, item in ((1, str(root)), (2, "X"))]
        bom = make_bom(*entries)
        result, = select_assembly_groups(bom, parse_assembly_groups("2499, 0"))
        self.assertEqual(result.bom.rows, bom.rows[:2] + bom.rows[-2:])
