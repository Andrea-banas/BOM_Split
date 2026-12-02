import unittest
from decimal import Decimal, localcontext

from app.core.bom_aggregation import BomAggregationError, aggregate_bom
from app.core.bom_import import BomRow
from app.core.bom_split import BomSplitResult
from app.core.sourcing_lookup import SourcedRow


def make_row(
    line: int,
    item: str,
    extended: str,
    *,
    description: str = "Popis Oracle",
    item_type: str = "Part Oracle",
    sourcing: str = "Buy America",
    material_type: str = "Synthetic",
) -> SourcedRow:
    values = ("2", item, description, "", item_type, *("",) * 9, "123", "", "", extended)
    row = BomRow(line, values, 2, item, Decimal("123"), Decimal(extended))
    return SourcedRow(row, sourcing, material_type)


class TestBomAggregation(unittest.TestCase):
    def test_maps_all_seven_sourcing_values_and_conserves_totals(self) -> None:
        sourcing_values = (
            "Noble parts", "Buy Secheron", "Buy America", "Assemble America",
            "Noble part", "Buy Secheron USA", "Assemble Secheron",
        )
        rows = tuple(
            make_row(line, str(line), "0.125", sourcing=sourcing)
            for line, sourcing in enumerate(sourcing_values, start=2)
        )
        result = aggregate_bom(BomSplitResult(rows, ()))
        self.assertEqual(tuple(item.sourcing for item in result.sourcing_items), sourcing_values)
        self.assertEqual(
            tuple((category.name, tuple(item.sourcing for item in category.items)) for category in result.categories),
            (
                ("Buy America", ("Buy America",)),
                ("Assembly in America", ("Assemble America",)),
                ("Noble part", ("Noble parts", "Noble part")),
                ("Buy Secheron USA", ("Buy Secheron USA",)),
                ("Assemble + Buy Secheron", ("Buy Secheron", "Assemble Secheron")),
            ),
        )
        categorized = tuple(item for category in result.categories for item in category.items)
        self.assertCountEqual(categorized, result.sourcing_items)
        expected = sum(entry.row.extended_quantity for entry in rows)
        self.assertEqual(expected, Decimal("0.875"))
        self.assertEqual(sum(item.total for item in result.sourcing_items), expected)
        self.assertEqual(sum(item.total for item in categorized), expected)

    def test_groups_by_normalized_item_and_exact_oracle_description_and_type(self) -> None:
        rows = (
            make_row(2, " \t- -0007", "0.10"),
            make_row(3, "0007", "0.4", description="Jiný popis"),
            make_row(4, "0007", "0.5", item_type="Jiný typ"),
            make_row(5, "0007", "0.20"),
            make_row(6, "7", "0.6"),
            make_row(7, "0007- ", "0.7"),
        )
        split = BomSplitResult(rows, ())
        original_values = split.kept_rows[0].row.values
        result = aggregate_bom(split)
        self.assertEqual(
            tuple((item.item, item.description, item.type, item.total) for item in result.sourcing_items),
            (
                ("0007", "Popis Oracle", "Part Oracle", Decimal("0.30")),
                ("0007", "Jiný popis", "Part Oracle", Decimal("0.4")),
                ("0007", "Popis Oracle", "Jiný typ", Decimal("0.5")),
                ("7", "Popis Oracle", "Part Oracle", Decimal("0.6")),
                ("0007- ", "Popis Oracle", "Part Oracle", Decimal("0.7")),
            ),
        )
        self.assertEqual(result.sourcing_items[0].material_type, "Synthetic")
        self.assertIs(split.kept_rows, rows)
        self.assertIs(rows[0].row.values, original_values)
        self.assertEqual(rows[0].row.item, " \t- -0007")
        self.assertEqual(rows[0].row.quantity, Decimal("123"))

    def test_adds_decimal_exactly_even_with_low_caller_precision(self) -> None:
        rows = (
            make_row(2, "A", "123456789012345678901234567890.0001"),
            make_row(3, "A", "0.00000000000000000001"),
            make_row(4, "B", "-123456789012345678901234567890.0001", sourcing="Buy Secheron"),
        )
        with localcontext() as context:
            context.prec = 3
            result = aggregate_bom(BomSplitResult(rows, ()))
            self.assertEqual(context.prec, 3)
        self.assertEqual(result.sourcing_items[0].total, Decimal("123456789012345678901234567890.00010000000000000001"))
        with localcontext() as context:
            context.prec = 55
            self.assertEqual(sum(item.total for item in result.sourcing_items), Decimal("0.00000000000000000001"))

    def test_rejects_conflicting_sourcing_or_material_for_same_key(self) -> None:
        variants = (
            make_row(8, "0001", "2", sourcing="Noble parts"),
            make_row(8, "0001", "2", sourcing="Noble part", material_type="Other"),
        )
        for other in variants:
            with self.subTest(other=other):
                first = make_row(2, " -0001", "1", sourcing="Noble part")
                with self.assertRaisesRegex(BomAggregationError, r"Konfliktní.*řádky TSV 2 a 8"):
                    aggregate_bom(BomSplitResult((first, other), ()))

    def test_empty_split_returns_five_empty_categories(self) -> None:
        result = aggregate_bom(BomSplitResult((), ()))
        self.assertEqual(result.sourcing_items, ())
        self.assertEqual(len(result.categories), 5)
        self.assertTrue(all(not category.items for category in result.categories))
