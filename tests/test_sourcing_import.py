import unittest
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
from zipfile import ZipFile

from openpyxl import Workbook

from app.core.bom_import import BomImport, BomRow
from app.core.bom_selection import AssemblyGroup, SelectedAssemblyGroup
from app.core.hsbt_filtering import HsbtFilteringResult
from app.core.sourcing_import import SourcingImportError, import_sourcing_xlsx
from app.core.sourcing_lookup import SourcingRecord, SourcingValidationError, lookup_sourcing

HEADERS = ("Item", "Description", "Type", "Sourcing", "Material type", "Special alert")
VLOOKUP = "=VLOOKUP(A2,H2:I2,2,FALSE)"


def filtered_bom(*items: str) -> HsbtFilteringResult:
    rows = tuple(
        BomRow(
            line, ("1", item, "Oracle description", "", "Oracle type", *("",) * 13),
            1, item, Decimal(1), Decimal(1),
        )
        for line, item in enumerate(items, start=2)
    )
    group = SelectedAssemblyGroup(AssemblyGroup(1, items), BomImport((), (), rows))
    return HsbtFilteringResult(group, (), ())


class TestSourcingImport(unittest.TestCase):
    def setUp(self) -> None:
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "synthetic.xlsx"
        self.book = Workbook()
        self.addCleanup(self.book.close)
        self.sheet = self.book.active
        self.sheet.title = "Sourcing"
        self.sheet.append(HEADERS)

    def test_reads_fixed_columns_preserves_text_and_formatted_zeroes(self) -> None:
        self.sheet.append(("0007", "Description", "Type", "Noble parts", "Metal", "Alert", "Ignore"))
        self.sheet.append(())
        self.sheet.append((8, None, None, "Buy America", "Plastic", None))
        self.sheet["A4"].number_format = "0000"
        self.sheet.append((None, "Row without an Item"))
        self.book.create_sheet("Other")
        self.book.active = 1
        self.book.save(self.path)
        before = self.path.read_bytes()

        result = import_sourcing_xlsx(self.path, sheet_name="Sourcing")

        self.assertEqual(result.records, (
            SourcingRecord("0007", "Description", "Type", "Noble parts", "Metal", "Alert"),
            SourcingRecord("0008", "", "", "Buy America", "Plastic", ""),
        ))
        self.assertEqual(tuple(warning.cell for warning in result.warnings), ("A5",))
        self.assertEqual(self.path.read_bytes(), before)

    def test_reads_cached_formula_value_and_reports_missing_cache(self) -> None:
        self.sheet.append(("0001", None, None, VLOOKUP, "Metal", None))
        self.sheet.append(("0002", None, None, VLOOKUP, None, None))
        self.book.save(self.path)

        # openpyxl vzorce nepočítá. Do syntetického sešitu vložíme uložený výsledek D2.
        original = BytesIO(self.path.read_bytes())
        xml_ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
        with ZipFile(original) as source, ZipFile(self.path, "w") as target:
            for entry in source.namelist():
                data = source.read(entry)
                if entry == "xl/worksheets/sheet1.xml":
                    root = ElementTree.fromstring(data)
                    cell = root.find(f".//{xml_ns}c[@r='D2']")
                    assert cell is not None
                    cell.set("t", "str")
                    cached = cell.find(f"{xml_ns}v")
                    assert cached is not None
                    cached.text = "Noble part"
                    data = ElementTree.tostring(root)
                target.writestr(entry, data)

        result = import_sourcing_xlsx(self.path)
        self.assertEqual(result.records[0].sourcing, "Noble part")
        self.assertIsNone(result.records[1].sourcing)
        self.assertIsNone(result.records[1].material_type)
        self.assertEqual(tuple(warning.cell for warning in result.warnings), ("D3",))
        self.assertIn("nemá uložený", result.warnings[0].message)
        with self.assertRaisesRegex(SourcingValidationError, "chybí Sourcing"):
            lookup_sourcing(filtered_bom("0002"), result.records)

    def test_lookup_preserves_bom_and_validates_only_used_records(self) -> None:
        self.sheet.append((" --0007", "Database description", "Database type", "Buy America", "Metal"))
        self.sheet.append(("BAD", None, None, "Unknown"))
        self.sheet.append((" --BAD",))
        self.book.save(self.path)
        records = import_sourcing_xlsx(self.path).records
        bom = filtered_bom("0007", "0099")

        result = lookup_sourcing(bom, records)

        self.assertIs(result.found_rows[0].row, bom.filtered_group.bom.rows[0])
        self.assertEqual(result.found_rows[0].row.values[2:5], ("Oracle description", "", "Oracle type"))
        self.assertEqual(result.found_rows[0].material_type, "Metal")
        self.assertEqual(result.missing_items[0].line_numbers, (3,))
        self.assertEqual(result.missing_items[0].item, "0099")
        with self.assertRaises(SourcingValidationError) as caught:
            lookup_sourcing(filtered_bom("BAD"), records)
        self.assertIn("Duplicitní Item 'BAD'", str(caught.exception))
        self.assertIn("nepovolený Sourcing", str(caught.exception))

    def test_empty_database_and_wrong_header(self) -> None:
        self.book.save(self.path)
        self.assertEqual(import_sourcing_xlsx(self.path).records, ())
        self.sheet["D1"] = "Wrong"
        self.book.save(self.path)
        with self.assertRaisesRegex(SourcingImportError, "hlavička v A1:F1"):
            import_sourcing_xlsx(self.path)
