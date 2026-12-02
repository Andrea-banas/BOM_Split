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
        self.assertEqual(result.invalid_prices, ())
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

    def test_only_checks_requested_items_and_reports_invalid_values(self) -> None:
        path = self.write_tsv(
            "prices.tsv", ("Level", "Item", "Unit Cost"), ("1", "USED", "NaN"), ("1", "USED", "8"),
            ("1", "INVALID-ONLY", "text"), ("1", "OTHER", "1"), ("1", "OTHER", "2"), ("1", "OTHER", "invalid"),
        )
        result = lookup_unit_costs(path, ("USED", "INVALID-ONLY"))
        self.assertEqual(result.prices, {"USED": Decimal("8"), "INVALID-ONLY": None})
        self.assertEqual(result.invalid_prices, (
            InvalidUnitCost("USED", path, 2, "NaN"), InvalidUnitCost("INVALID-ONLY", path, 4, "text"),
        ))

    def test_rejects_missing_or_ambiguous_cost_header(self) -> None:
        for headers in (("Level", "Item", "Cost"), ("Level", "Item", "Unit Cost", "Unit Cost")):
            with self.subTest(headers=headers):
                path = self.write_tsv("header.tsv", headers)
                with self.assertRaisesRegex(UnitCostLookupError, r"header.tsv.*právě jeden sloupec Unit Cost"):
                    lookup_unit_costs(path, ("123",))
