import csv
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import load_workbook

from app.core.bom_export import BomExportError, export_bom_workbooks
from app.core.bom_filtering import filter_documentation
from app.core.bom_import import import_bom
from app.core.bom_selection import parse_assembly_groups, select_assembly_groups
from app.core.bom_split import BomSplitError, split_bom
from app.core.hsbt_filtering import filter_hsbt
from app.core.item_normalization import normalize_item
from app.core.sourcing_lookup import SourcingRecord, SourcingValidationError, lookup_sourcing

SHEETS = (
    "Buy America", "Assembly in America", "Noble part", "Buy Secheron USA",
    "Assemble + Buy Secheron", "Sourcing", "BOMs", "BOMs_Split",
)
SUMMARY = ("Item", "Description", "Type", "Total", "Material type", "Sourcing")


def oracle_row(level: int, item: str, extended: str, *, type_: str = "Oracle Type") -> list[str]:
    values = [f"Data {column}" for column in range(1, 49)]
    values[:5] = [str(level), item, "Oracle Description", "=1+1", type_]
    values[14] = "123.50"
    values[17:19] = [extended, "999"]
    return values


def records(**items: str) -> tuple[SourcingRecord, ...]:
    return tuple(
        SourcingRecord(item, "Database Description", "Database Type", sourcing, "Metal")
        for item, sourcing in items.items()
    )


class TestBomExport(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.tsv = self.directory / "synthetic.tsv"
        self.output = self.directory / "out"
        headers = [f"Column {column}" for column in range(1, 49)]
        headers[:5] = ["Level", "Item", "Description", "Note", "Type"]
        headers[14] = "Quantity"
        headers[17:19] = ["Extended Quantity", "Extended Quantity"]
        headers[-1] = ""
        self.headers = tuple(headers)

    def write_bom(self, *rows: list[str]) -> None:
        with self.tsv.open("w", encoding="utf-16", newline="") as stream:
            csv.writer(stream, delimiter="\t").writerows((self.headers, *rows))

    def test_eight_sheets_match_original_split_and_totals(self) -> None:
        self.write_bom(
            oracle_row(1, " - 0001", "1.25"),
            oracle_row(2, "ASSEMBLY", "2.5"),
            oracle_row(3, "CHILD", "20"),
            oracle_row(4, "0002", "0.125"),
            oracle_row(2, "DOC", "0", type_="S-Drawing-Doc"),
            oracle_row(2, " --HSBT456401R0001", "7"),
            oracle_row(3, "SUPPRESSED", "9"),
            oracle_row(2, "--0001", "0.25"),
        )
        sourcing = records(**{
            "0001": "Buy America", "ASSEMBLY": "Assemble Secheron", "CHILD": "Buy Secheron",
            "0002": "Noble parts",
        })
        before = self.tsv.read_bytes()
        original, = select_assembly_groups(import_bom(self.tsv), parse_assembly_groups("0001"))
        filtered = filter_hsbt(original, filter_documentation(original))
        split = split_bom(original, lookup_sourcing(filtered, sourcing))
        result, = export_bom_workbooks(self.tsv, "0001", sourcing, self.output)

        self.assertEqual(self.tsv.read_bytes(), before)
        self.assertEqual(result.path.name, "BOM_Sourcing_Split_0001_rev.A00.xlsx")
        self.assertEqual(result.precision_warnings, ())
        book = load_workbook(result.path)
        self.addCleanup(book.close)
        self.assertEqual(tuple(book.sheetnames), SHEETS)
        self.assertEqual(tuple(book[name].max_row for name in SHEETS), (2, 1, 2, 1, 2, 4, 9, 5))
        for sheet in book:
            self.assertEqual(sheet.freeze_panes, "A2")
            self.assertEqual(sheet.auto_filter.ref, sheet.dimensions)
            for header in sheet[1]:
                self.assertTrue(header.font.bold)
                self.assertEqual(header.font.color.rgb, "FFFFFFFF")
                self.assertEqual(header.fill.fgColor.rgb, "FF1F4E78")
            for row in sheet.iter_rows(min_row=2):
                for cell in row:
                    self.assertEqual(cell.border.left.style, "thin")
                    self.assertEqual(cell.border.left.color.rgb, "FFD9D9D9")
            self.assertGreaterEqual(sheet.column_dimensions["A"].width, 12)
        for name in SHEETS[:5]:
            self.assertEqual(tuple(cell.value for cell in book[name][1]), SUMMARY)
        summary = book["Sourcing"]
        self.assertEqual(tuple(cell.value for cell in summary[1]), (*SUMMARY, "Unit Cost", "Total Cost"))
        self.assertEqual(tuple(summary[f"D{i}"].value for i in range(2, 5)), (1.5, 2.5, 0.125))
        self.assertEqual(tuple(summary[f"A{i}"].value for i in range(2, 5)), ("0001", "ASSEMBLY", "0002"))
        self.assertEqual(summary["B2"].value, "Oracle Description")
        self.assertEqual(summary["C2"].value, "Oracle Type")
        self.assertEqual(summary["E2"].value, "Metal")
        self.assertEqual(summary["F4"].value, "Noble parts")
        self.assertEqual(summary["A2"].data_type, "s")
        self.assertEqual(summary["D2"].data_type, "n")
        self.assertEqual(summary["D2"].number_format, "0.#")
        self.assertEqual(summary["D4"].number_format, "0.###")
        self.assertTrue(all(summary[f"{column}{line}"].value is None for column in "GH" for line in range(2, 5)))

        for name, expected, normalized in (
            ("BOMs", original.bom.rows, False),
            ("BOMs_Split", tuple(entry.row for entry in split.kept_rows), True),
        ):
            sheet = book[name]
            self.assertEqual(sheet.max_column, 48)
            headers = tuple(cell.value for cell in sheet[1])
            expected_headers = list(self.headers)
            expected_headers[18] = "Extended Quantity_2" if normalized else "Extended Quantity"
            expected_headers[-1] = "Blank_48" if normalized else None
            self.assertEqual(headers, tuple(expected_headers))
            for actual, row in zip(sheet.iter_rows(min_row=2), expected, strict=True):
                values = list(row.values)
                if normalized:
                    values[1] = normalize_item(row.item)
                    values[14] = float(row.quantity)
                    values[17] = float(row.extended_quantity)
                self.assertEqual([cell.value for cell in actual], values)
                self.assertEqual(actual[1].data_type, "s")
                self.assertEqual(actual[3].data_type, "s")
                self.assertEqual(actual[14].data_type, "n" if normalized else "s")
                self.assertEqual(actual[17].data_type, "n" if normalized else "s")

    def test_original_bom_preserves_all_48_columns_as_text(self) -> None:
        original = oracle_row(1, "0007", "0.000")
        original[14] = "001.00"
        original[18] = "0007.000 "
        self.write_bom(original)
        result, = export_bom_workbooks(self.tsv, "0007", records(**{"0007": "Buy America"}), self.output)
        book = load_workbook(result.path)
        self.addCleanup(book.close)

        raw = book["BOMs"][2]
        self.assertEqual(len(raw), 48)
        self.assertEqual([cell.value for cell in raw], original)
        self.assertTrue(all(cell.data_type == "s" for cell in raw))
        split = book["BOMs_Split"][2]
        self.assertEqual(len(split), 48)
        expected = list(original)
        expected[14], expected[17] = 1, 0
        self.assertEqual([cell.value for cell in split], expected)
        self.assertEqual((split[1].data_type, split[14].data_type, split[17].data_type, split[18].data_type),
                         ("s", "n", "n", "s"))

    def test_one_file_per_group_with_safe_dynamic_names_and_collision_detection(self) -> None:
        self.write_bom(oracle_row(1, "R/01", "1"), oracle_row(1, "X:02", "2"), oracle_row(1, "R:01", "3"))
        sourcing = records(**{"R/01": "Buy America", "X:02": "Buy America", "R:01": "Buy America"})
        results = export_bom_workbooks(self.tsv, "R/01, X:02\nX:02", iter(sourcing), self.output)
        self.assertEqual(tuple(result.path.name for result in results), (
            "BOM_Sourcing_Split_R_01_X_02_rev.A00.xlsx", "BOM_Sourcing_Split_X_02_rev.A00.xlsx",
        ))
        self.assertEqual(len(tuple(self.output.iterdir())), 2)
        unused = self.directory / "collision"
        with self.assertRaisesRegex(BomExportError, "Kolize názvu"):
            export_bom_workbooks(self.tsv, "R/01\nR:01", sourcing, unused)
        self.assertFalse(unused.exists())

    def test_existing_file_requires_explicit_overwrite(self) -> None:
        self.write_bom(oracle_row(1, "R", "1"))
        self.output.mkdir()
        path = self.output / "BOM_Sourcing_Split_R_rev.A00.xlsx"
        path.write_bytes(b"existing file")
        sourcing = records(R="Buy America")
        with self.assertRaises(FileExistsError):
            export_bom_workbooks(self.tsv, "R", sourcing, self.output)
        self.assertEqual(path.read_bytes(), b"existing file")
        result, = export_bom_workbooks(self.tsv, "R", sourcing, self.output, overwrite=True)
        self.assertEqual(result.path, path)
        self.assertNotEqual(path.read_bytes(), b"existing file")

    def test_missing_or_invalid_sourcing_does_not_publish_earlier_groups(self) -> None:
        self.write_bom(oracle_row(1, "VALID", "1"), oracle_row(1, "BAD", "2"))
        with self.assertRaisesRegex(BomSplitError, "doplňte sourcing"):
            export_bom_workbooks(self.tsv, "VALID\nBAD", records(VALID="Buy America"), self.output)
        with self.assertRaises(SourcingValidationError):
            export_bom_workbooks(self.tsv, "VALID\nBAD", records(VALID="Buy America", BAD="Invalid"), self.output)
        self.assertFalse(self.output.exists())

    def test_warns_about_excel_precision_and_stores_a_number(self) -> None:
        value = "0.1234567890123456789"
        self.write_bom(oracle_row(1, "R", value))
        result, = export_bom_workbooks(self.tsv, "R", records(R="Buy America"), self.output)
        self.assertEqual(
            {(warning.sheet, warning.cell) for warning in result.precision_warnings},
            {("Buy America", "D2"), ("Sourcing", "D2"), ("BOMs_Split", "R2")},
        )
        self.assertTrue(all(warning.value == Decimal(value) for warning in result.precision_warnings))
        book = load_workbook(result.path)
        self.addCleanup(book.close)
        self.assertEqual(book["Sourcing"]["D2"].data_type, "n")

    def test_quantity_format_hides_binary_artifacts_and_preserves_small_values(self) -> None:
        original = oracle_row(1, "R", "0.00000000000000000000125")
        original[14] = "0.500002"
        self.write_bom(original)
        result, = export_bom_workbooks(self.tsv, "R", records(R="Buy America"), self.output)
        self.assertEqual(result.precision_warnings, ())
        book = load_workbook(result.path)
        self.addCleanup(book.close)
        plain, split = book["BOMs"], book["BOMs_Split"]
        self.assertEqual(plain["O2"].value, "0.500002")
        self.assertEqual(plain["R2"].value, original[17])
        self.assertEqual(split["O2"].number_format, "0.######")
        self.assertEqual(split["R2"].number_format, "0.##############E+00")
        self.assertAlmostEqual(split["O2"].value, 0.500002)
        self.assertEqual(split["R2"].value, float(original[17]))
