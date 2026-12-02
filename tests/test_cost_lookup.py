import csv
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from app.core.cost_lookup import (
    InvalidUnitCost,
    UnitCostCandidate,
    UnitCostConflict,
    UnitCostConflictError,
    UnitCostLookupError,
    UnitCostValidationError,
    lookup_unit_costs,
)


class TestUnitCostLookup(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(TemporaryDirectory()))

    def write_tsv(
        self, name: str, *rows: tuple[str, ...], encoding: str = "utf-8"
    ) -> Path:
        path = self.directory / name
        with path.open("w", encoding=encoding, newline="") as stream:
            csv.writer(stream, delimiter="\t").writerows(rows)
        return path

    def test_reads_physical_item_and_named_cost_preserving_precision_and_zeroes(self) -> None:
        value = "12345678901234567890.12345678901234567890"
        path = self.write_tsv(
            "first.tsv",
            ("Unit Cost", "Other label", "Item"),
            (value, " -  --0007", "DECOY"),
            ("5.25", "7", "0007"),
        )
        original = path.read_bytes()
        result = lookup_unit_costs(path, ("--0007", "7", "DECOY"))

        self.assertEqual(result.prices, {"0007": Decimal(value), "7": Decimal("5.25"), "DECOY": None})
        self.assertEqual(result.missing_items, ("DECOY",))
        self.assertEqual(path.read_bytes(), original)

    def test_combines_encodings_and_deduplicates_costs_and_valid_zero(self) -> None:
        first = self.write_tsv("utf8.tsv", ("Level", "Item", "Unit Cost"), ("1", "001", "0.000"),
                               ("1", "002", "2.50"), ("1", "003", "  "), encoding="utf-8-sig")
        second = self.write_tsv("utf16.tsv", ("Level", "Item", "Description", "Unit Cost"),
                                ("1", " -001", "Ž", "0"), ("1", "002", "", "2.5"), ("1", "004", "", "3"),
                                encoding="utf-16")
        result = lookup_unit_costs((first, second), ("001", "002", "003", "004", "005", "-004"))

        self.assertEqual(list(result.prices), ["001", "002", "003", "004", "005"])
        self.assertEqual(result.prices, {
            "001": Decimal("0"), "002": Decimal("2.50"), "003": None, "004": Decimal("3"), "005": None,
        })
        self.assertEqual(result.missing_items, ("003", "005"))

    def test_reports_distinct_conflicting_prices_and_all_source_names(self) -> None:
        first = self.write_tsv("one.tsv", ("Level", "Item", "Unit Cost"), ("1", "0007", "1.25"))
        second = self.write_tsv("two.tsv", ("Level", "Item", "Unit Cost"), ("1", " --0007", "2.50"),
                                ("1", "0007", "1.250"))

        with self.assertRaises(UnitCostConflictError) as caught:
            lookup_unit_costs((first, second), ("0007",))
        self.assertEqual(caught.exception.conflicts, (
            UnitCostConflict("0007", (
                UnitCostCandidate(Decimal("1.25"), (first, second)),
                UnitCostCandidate(Decimal("2.50"), (second,)),
            )),
        ))
        self.assertIn("Item '0007' má konfliktní Unit Cost: 1.25 (one.tsv, two.tsv), 2.50 (two.tsv)", str(caught.exception))

    def test_ignores_invalid_and_conflicting_prices_for_unrequested_items(self) -> None:
        path = self.write_tsv(
            "prices.tsv", ("Level", "Item", "Unit Cost"), ("1", "USED", "8"),
            ("1", "OTHER", "1"), ("1", "OTHER", "2"), ("1", "OTHER", "invalid"),
        )
        self.assertEqual(lookup_unit_costs(path, ("USED",)).prices, {"USED": Decimal("8")})

    def test_invalid_nonblank_price_rejects_lookup(self) -> None:
        for value in ("N/A", "text", "NaN"):
            with self.subTest(value=value):
                path = self.write_tsv("invalid.tsv", ("Level", "Item", "Unit Cost"), ("1", "-0007", value))
                before = path.read_bytes()
                with self.assertRaises(UnitCostValidationError) as caught:
                    lookup_unit_costs(path, ("0007",))
                self.assertEqual(caught.exception.invalid_prices, (InvalidUnitCost("0007", path, 2, value),))
                self.assertEqual(caught.exception.conflicts, ())
                self.assertIn(f"Item '0007' má neplatnou Unit Cost {value!r} ({path}, řádek 2)", str(caught.exception))
                self.assertEqual(path.read_bytes(), before)

    def test_valid_price_does_not_hide_invalid_price_for_same_item(self) -> None:
        path = self.write_tsv("mixed.tsv", ("Level", "Item", "Unit Cost"), ("1", "0007", "0"),
                              ("1", "0007", "N/A"))
        with self.assertRaises(UnitCostValidationError) as caught:
            lookup_unit_costs(path, ("0007",))
        self.assertEqual(caught.exception.invalid_prices, (InvalidUnitCost("0007", path, 3, "N/A"),))

    def test_reports_conflicts_and_invalid_prices_together(self) -> None:
        first = self.write_tsv("first.tsv", ("Level", "Item", "Unit Cost"), ("1", "A", "1"), ("1", "B", "text"))
        second = self.write_tsv("second.tsv", ("Level", "Item", "Unit Cost"), ("1", "A", "2"), ("1", "A", "NaN"))
        with self.assertRaises(UnitCostConflictError) as caught:
            lookup_unit_costs((first, second), ("A", "B"))
        self.assertEqual(caught.exception.conflicts, (
            UnitCostConflict("A", (UnitCostCandidate(Decimal("1"), (first,)), UnitCostCandidate(Decimal("2"), (second,)))),
        ))
        self.assertEqual(caught.exception.invalid_prices, (
            InvalidUnitCost("B", first, 3, "text"), InvalidUnitCost("A", second, 3, "NaN"),
        ))
        self.assertIn("konfliktní Unit Cost", str(caught.exception))
        self.assertIn("neplatnou Unit Cost 'text'", str(caught.exception))
        self.assertIn("neplatnou Unit Cost 'NaN'", str(caught.exception))

    def test_rejects_missing_or_ambiguous_cost_header(self) -> None:
        for headers in (("Level", "Item", "Cost"), ("Level", "Item", "Unit Cost", "Unit Cost")):
            with self.subTest(headers=headers):
                path = self.write_tsv("header.tsv", headers)
                with self.assertRaisesRegex(UnitCostLookupError, r"header.tsv.*právě jeden sloupec Unit Cost"):
                    lookup_unit_costs(path, ("123",))
