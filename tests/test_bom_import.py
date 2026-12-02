import csv
import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from app.core.bom_import import BomImportError, import_bom


class TestBomImport(unittest.TestCase):
    def setUp(self) -> None:
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "synthetic.tsv"
        self.headers = [f"Sloupec {i}" for i in range(1, 21)]
        self.headers[0:2] = ["Level", "Item"]
        self.headers[14] = "Quantity"
        self.headers[17:19] = ["Extended Quantity", "Extended Quantity"]

    def row(self, level: str = "0", item: str = "000123") -> list[str]:
        values = [f"Test {i}" for i in range(1, 21)]
        values[0:2] = [level, item]
        values[14] = "2.50"
        values[17:19] = ["7.500", "999"]
        return values

    def write_tsv(self, *rows: list[str], encoding: str = "utf-8") -> None:
        with self.path.open("w", newline="", encoding=encoding) as stream:
            csv.writer(stream, delimiter="\t").writerows((self.headers, *rows))

    def test_encodings(self) -> None:
        for encoding in ("utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be"):
            with self.subTest(encoding=encoding):
                row = self.row(item="000123-ž")
                self.write_tsv(row, encoding=encoding)
                self.assertEqual(import_bom(self.path).rows[0].values, tuple(row))

    def test_physical_positions_and_leading_zeroes(self) -> None:
        self.write_tsv(self.row(level="4"))
        row = import_bom(self.path).rows[0]
        self.assertEqual((row.level, row.item), (4, "000123"))
        self.assertEqual(row.quantity, Decimal("2.50"))
        self.assertEqual(row.extended_quantity, Decimal("7.500"))

    def test_order_and_original_line_numbers(self) -> None:
        first = self.row(item="000007")
        first[3] = 'Test\ts TAB a s "uvozovkami"\na novým řádkem'
        second = self.row(item="000001")
        self.write_tsv(first, second)
        original = self.path.read_bytes()
        result = import_bom(self.path)
        self.assertEqual(tuple(row.values for row in result.rows), (tuple(first), tuple(second)))
        self.assertEqual(tuple(row.line_number for row in result.rows), (2, 4))
        self.assertEqual(self.path.read_bytes(), original)

    def test_duplicate_headers(self) -> None:
        self.write_tsv(self.row())
        result = import_bom(self.path)
        self.assertEqual(result.headers, tuple(self.headers))
        self.assertEqual(result.duplicate_headers, ("Extended Quantity",))
        self.assertEqual(result.rows[0].values[18], "999")

    def test_invalid_level_reports_physical_line(self) -> None:
        first = self.row()
        first[3] = "První\nDruhý"
        for level in ("", "-1", "1.5", "text"):
            with self.subTest(level=level):
                self.write_tsv(first, self.row(level=level))
                with self.assertRaisesRegex(BomImportError, r"Řádek 4:.*Level \(A\)") as caught:
                    import_bom(self.path)
                self.assertEqual(caught.exception.line_number, 4)

    def test_invalid_and_missing_quantities(self) -> None:
        for index, column in ((14, "Quantity"), (17, "Extended Quantity")):
            for value in ("", " ", "NaN", "Infinity", "0,5", "1_000", "text"):
                with self.subTest(column=column, value=value):
                    row = self.row()
                    row[index] = value
                    self.write_tsv(row)
                    prefix = "Neplatná hodnota pro" if value.strip() else "Chybí"
                    with self.assertRaisesRegex(BomImportError, f"Řádek 2: {prefix} {column}"):
                        import_bom(self.path)

    def test_missing_header_columns(self) -> None:
        self.headers = self.headers[:17]
        self.write_tsv()
        with self.assertRaisesRegex(BomImportError, "Řádek 1: Chybí požadované sloupce"):
            import_bom(self.path)

    def test_short_and_long_rows(self) -> None:
        for row in (self.row()[:17], self.row() + ["Navíc"]):
            with self.subTest(columns=len(row)):
                self.write_tsv(self.row(), row)
                with self.assertRaisesRegex(BomImportError, "Řádek 3: Nesprávný počet sloupců"):
                    import_bom(self.path)

    def test_truncated_quoted_record(self) -> None:
        self.write_tsv()
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write('0\t"nedokončené pole')
        with self.assertRaisesRegex(BomImportError, "Řádek 2: Neplatný formát TSV"):
            import_bom(self.path)

    def test_invalid_encoding(self) -> None:
        self.write_tsv(self.row())
        original = self.path.read_bytes()
        self.path.write_bytes(original + b"\xff")
        with self.assertRaisesRegex(BomImportError, "Řádek 3:.*UTF-8"):
            import_bom(self.path)

    def test_empty_file(self) -> None:
        self.path.write_bytes(b"")
        with self.assertRaisesRegex(BomImportError, "Řádek 1: Chybí hlavička"):
            import_bom(self.path)

    def test_decimal_precision_and_trailing_zeroes(self) -> None:
        row = self.row()
        row[14] = "12345678901234567890.12345678901234567890"
        row[17] = "0.0000000000000000000000000000000000100"
        self.write_tsv(row)
        imported = import_bom(self.path).rows[0]
        self.assertEqual(str(imported.quantity), row[14])
        self.assertEqual(imported.extended_quantity.as_tuple(), Decimal(row[17]).as_tuple())
