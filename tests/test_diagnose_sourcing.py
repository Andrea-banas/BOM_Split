import csv
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook

PROJECT = Path(__file__).resolve().parents[1]
SOURCING_HEADERS = ("Item", "Description", "Type", "Sourcing", "Material type", "Special alert")


def bom_row(level: int, item: str, item_type: str = "Oracle Type", extended: str = "1") -> tuple[str, ...]:
    return (str(level), item, "Oracle Description", "", item_type, *("",) * 9, "1", "", "", extended)


class TestDiagnoseSourcing(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.tsv = directory / "synthetic input.tsv"
        self.xlsx = directory / "synthetic sourcing.xlsx"

    def write_bom(self, *rows: tuple[str, ...]) -> None:
        with self.tsv.open("w", encoding="utf-16", newline="") as stream:
            writer = csv.writer(stream, delimiter="\t")
            writer.writerow(f"Column {i}" for i in range(18))
            writer.writerows(rows)

    def write_sourcing(self, *rows: tuple[str, ...]) -> None:
        book = Workbook()
        try:
            book.active.append(SOURCING_HEADERS)
            for row in rows:
                book.active.append(row)
            book.save(self.xlsx)
        finally:
            book.close()

    def run_diagnostic(self, groups: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable, "-X", "utf8", "-m", "scripts.diagnose_sourcing",
                str(self.tsv), str(self.xlsx), f"--groups={groups}",
            ],
            cwd=PROJECT,
            capture_output=True,
            encoding="utf-8",
            timeout=10,
        )

    def test_complete_partial_and_zero_coverage_without_modifying_inputs(self) -> None:
        self.write_bom(
            bom_row(1, " - 0001"),
            bom_row(2, "DOC", "S-Drawing-Doc", "0"),
            bom_row(2, " - HSBT456401R0001"),
            bom_row(3, "HSBT-CHILD"),
            bom_row(1, "0002"),
            bom_row(2, "0099"),
            bom_row(2, " --0099"),
            bom_row(1, "0003"),
        )
        self.write_sourcing(
            ("0001", "", "", "Buy America", "Metal"),
            ("0002", "", "", "Noble parts", "Metal"),
            ("DOC", "", "", "Invalid unused record"),
        )
        original_tsv = self.tsv.read_bytes()
        original_xlsx = self.xlsx.read_bytes()
        result = self.run_diagnostic("0001\n0002\n0003")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertEqual(result.stdout.count("Skupina "), 3)
        self.assertIn("Kontrola počtu výskytů: 1 + 0 = 1", result.stdout)
        self.assertIn("Kontrola počtu výskytů: 1 + 2 = 3", result.stdout)
        self.assertIn("Kontrola počtu výskytů: 0 + 1 = 1", result.stdout)
        self.assertIn("Item '0099' | Description 'Oracle Description' | Type 'Oracle Type' | výskyty: 2", result.stdout)
        self.assertEqual(result.stdout.count("Unikátní chybějící Item: 1"), 2)
        self.assertEqual(self.tsv.read_bytes(), original_tsv)
        self.assertEqual(self.xlsx.read_bytes(), original_xlsx)

    def test_reports_uncached_formula_and_used_validation_error_then_continues(self) -> None:
        self.write_bom(bom_row(1, "BAD"), bom_row(2, "MISSING"), bom_row(1, "OK"))
        self.write_sourcing(
            ("BAD", "", "", "=VLOOKUP(A2,H2:I2,2,FALSE)", "Metal"),
            ("OK", "", "", "Buy America", "Metal"),
        )
        result = self.run_diagnostic("BAD\nOK")

        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr, "")
        excel_warnings, groups = result.stdout.split("Skupina 1", maxsplit=1)
        self.assertIn("D2: Vzorec nemá uložený vypočtený výsledek.", excel_warnings)
        first, second = groups.split("Skupina 2", maxsplit=1)
        self.assertIn("Item 'BAD': chybí Sourcing", first)
        self.assertIn("Unikátní chybějící Item: 1", first)
        self.assertIn("Item 'MISSING'", first)
        self.assertNotIn("Kontrola počtu výskytů", first)
        self.assertIn("Kontrola počtu výskytů: 1 + 0 = 1", second)

    def test_invalid_xlsx_is_reported_without_traceback(self) -> None:
        self.write_bom(bom_row(1, "ROOT"))
        self.xlsx.write_bytes(b"synthetic invalid workbook")
        result = self.run_diagnostic("ROOT")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Chyba vstupu:", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
