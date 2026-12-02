import csv
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook

PROJECT = Path(__file__).resolve().parents[1]


def bom_row(level: int, item: str, extended: str, item_type: str = "Oracle Type") -> tuple[str, ...]:
    return (str(level), item, "Oracle Description", "", item_type, *("",) * 9, "100", "", "", extended)


class TestDiagnoseFullSplit(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.tsv = directory / "synthetic input.tsv"
        self.xlsx = directory / "synthetic sourcing.xlsx"

    def write_inputs(self, rows: tuple[tuple[str, ...], ...], sourcing: dict[str, str]) -> None:
        with self.tsv.open("w", encoding="utf-16", newline="") as stream:
            writer = csv.writer(stream, delimiter="\t")
            writer.writerow(f"Column {i}" for i in range(18))
            writer.writerows(rows)
        book = Workbook()
        try:
            sheet = book.create_sheet("Lookup with spaces")
            sheet.append(("Item", "Description", "Type", "Sourcing", "Material type", "Special alert"))
            for item, value in sourcing.items():
                sheet.append((item, "Database Description", "Database Type", value, "Synthetic"))
            book.save(self.xlsx)
        finally:
            book.close()

    def run_diagnostic(self, groups: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable, "-X", "utf8", "-m", "scripts.diagnose_full_split",
                str(self.tsv), str(self.xlsx), f"--groups={groups}", "--sheet", "Lookup with spaces",
            ],
            cwd=PROJECT,
            capture_output=True,
            encoding="utf-8",
            timeout=10,
        )

    def test_runs_all_stages_and_reports_exact_totals_without_writing_inputs(self) -> None:
        self.write_inputs(
            (
                bom_row(1, " - 0001", "1.25"),
                bom_row(2, "DOC", "0", "S-Drawing-Doc"),
                bom_row(2, " --HSBT456401R0001", "15"),
                bom_row(3, "HSBT-CHILD", "12"),
                bom_row(2, "ASSEMBLY", "2.50"),
                bom_row(3, "BRANCH", "10.25"),
                bom_row(4, "NOBLE", "0.125"),
                bom_row(5, "CHILD", "20.50"),
                bom_row(2, " --0001", "0.00000000000000000000000000001"),
                bom_row(2, "US-ASSY", "2"),
                bom_row(2, "US-BUY", "3"),
            ),
            {
                "0001": "Buy America", "ASSEMBLY": "Assemble Secheron", "BRANCH": "Buy America",
                "NOBLE": "Noble parts", "CHILD": "Buy America",
                "US-ASSY": "Assemble America", "US-BUY": "Buy Secheron USA",
            },
        )
        original_tsv = self.tsv.read_bytes()
        original_xlsx = self.xlsx.read_bytes()
        result = self.run_diagnostic("0001")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Ponecháno po dokumentaci a HSBT: 8", result.stdout)
        self.assertIn("Ponecháno po hierarchickém splitu: 6", result.stdout)
        self.assertIn("Odstraněno pravidly Assemble Secheron / Noble: 2", result.stdout)
        self.assertIn("Noble výskyty odstraněné hierarchickým splitem: 0", result.stdout)
        self.assertIn("Unikátní agregované kombinace: 5", result.stdout)
        for category in ("Buy America", "Assembly in America", "Noble part", "Buy Secheron USA", "Assemble + Buy Secheron"):
            self.assertIn(f"    {category}: 1", result.stdout)
        self.assertIn("Součet R před splitem: 39.62500000000000000000000000001", result.stdout)
        for label in ("Součet R po splitu", "Součet Total v agregaci", "Součet Total ve všech kategoriích"):
            self.assertIn(f"{label}: 8.87500000000000000000000000001", result.stdout)
        self.assertEqual(self.tsv.read_bytes(), original_tsv)
        self.assertEqual(self.xlsx.read_bytes(), original_xlsx)

    def test_counts_both_noble_variants_and_reports_only_removed_occurrences(self) -> None:
        self.write_inputs(
            (
                bom_row(1, "ROOT", "1"),
                bom_row(2, "ASSEMBLY", "1"),
                bom_row(3, "NOBLE-A", "1"),
                bom_row(4, " -NOBLE-B", "1"),
                bom_row(4, "NOBLE-A", "1"),
                bom_row(3, "NOBLE-B", "1"),
            ),
            {"ROOT": "Buy America", "ASSEMBLY": "Assemble Secheron",
             "NOBLE-A": "Noble part", "NOBLE-B": "Noble parts"},
        )
        result = self.run_diagnostic("ROOT")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Noble výskyty před hierarchickým splitem (Noble part: 2, Noble parts: 2)", result.stdout)
        self.assertIn("Noble výskyty po hierarchickém splitu (Noble part: 1, Noble parts: 1)", result.stdout)
        self.assertIn("Noble výskyty odstraněné hierarchickým splitem: 2", result.stdout)
        details = tuple(line.strip() for line in result.stdout.splitlines() if line.startswith("    Item "))
        self.assertEqual(details, (
            "Item ' -NOBLE-B' | řádek TSV 5 | Noble parts",
            "Item 'NOBLE-A' | řádek TSV 6 | Noble part",
        ))

    def test_blocks_incomplete_and_invalid_groups_and_processes_valid_group(self) -> None:
        self.write_inputs(
            (
                bom_row(1, "MISSING", "1"),
                bom_row(2, "KNOWN", "3"),
                bom_row(1, "BAD", "1"),
                bom_row(1, "OK", "1"),
            ),
            {"KNOWN": "Buy America", "BAD": "Invalid sourcing", "OK": "Buy America"},
        )
        result = self.run_diagnostic("MISSING\nBAD\nOK")

        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr, "")
        missing, remainder = result.stdout.split("Skupina 2", maxsplit=1)
        invalid, valid = remainder.split("Skupina 3", maxsplit=1)
        self.assertIn("Item 'MISSING'", missing)
        self.assertIn("Split přeskočen", missing)
        self.assertIn("nepovolený Sourcing", invalid)
        self.assertIn("Split přeskočen", invalid)
        self.assertNotIn("Unikátní agregované kombinace", missing + invalid)
        self.assertNotIn("Součet R", missing + invalid)
        self.assertIn("Ponecháno po hierarchickém splitu: 1", valid)
        self.assertIn("Součet Total ve všech kategoriích: 1", valid)
