import csv
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

PROJECT = Path(__file__).resolve().parents[1]


def make_row(level: int, item: str, item_type: str = "Part", quantity: str = "1") -> tuple[str, ...]:
    return (str(level), item, "", "", item_type, *("",) * 9, "1", "", "", quantity)


class TestDiagnoseBom(unittest.TestCase):
    def run_diagnostic(self, path: Path, groups: str, *options: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "scripts.diagnose_bom", str(path), "--groups", groups, *options],
            cwd=PROJECT,
            capture_output=True,
            encoding="utf-8",
            timeout=10,
        )

    def test_multiple_groups_count_filter_overlap_once_and_keep_tsv_unchanged(self) -> None:
        rows = (
            make_row(1, "0001"),
            make_row(2, "HSBT456401R0001"),
            make_row(3, "DOC", "S-Drawing-Doc", "0.000"),
            make_row(3, "CHILD"),
            make_row(2, "KEEP"),
            make_row(0, "STOP"),
            make_row(2, "ORPHAN"),
            make_row(1, "0002"),
            make_row(2, "DOC2", "S-Drawing-Doc", "0"),
        )
        with TemporaryDirectory() as directory:
            path = Path(directory) / "synthetic.tsv"
            with path.open("w", encoding="utf-16", newline="") as stream:
                writer = csv.writer(stream, delimiter="\t")
                writer.writerow(f"Column {i}" for i in range(18))
                writer.writerows(rows)
            original = path.read_bytes()
            result = self.run_diagnostic(path, "0002, 0001\n0002")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(path.read_bytes(), original)
            self.assertIn("Původní TSV: 9, vybráno: 7", result.stdout)
            self.assertIn("Dokumentace: 2, HSBT: 3, překryv: 1", result.stdout)
            self.assertIn("Odstraněno unikátních řádků: 4, ponecháno: 3", result.stdout)
            self.assertIn("Původní TSV: 9, vybráno: 2", result.stdout)
            self.assertIn("Odstraněno unikátních řádků: 1, ponecháno: 1", result.stdout)
            self.assertEqual(result.stdout.count("Kontroly hranic sestav"), 2)
            self.assertIn("Řádek TSV 8: začátek větve bez kořene", result.stderr)

    def test_invalid_tsv_reports_line_and_exits_nonzero(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.tsv"
            path.write_text("Level\tItem\n", encoding="utf-8")
            result = self.run_diagnostic(path, "A")
            self.assertEqual(result.returncode, 1)
            self.assertIn("Řádek 1: Chybí požadované sloupce", result.stderr)
            self.assertEqual(result.stdout, "")

    def test_padded_root_requires_opt_in_and_rejects_ambiguous_match(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "padded.tsv"
            with path.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream, delimiter="\t")
                writer.writerow(f"Column {i}" for i in range(18))
                writer.writerows((make_row(1, " A "), make_row(1, "B "), make_row(1, " B")))
            self.assertEqual(self.run_diagnostic(path, "A").returncode, 1)
            result = self.run_diagnostic(path, "A", "--match-padded-roots")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("vybráno: 1", result.stdout)
            self.assertIn("okrajové bílé znaky", result.stderr)
            ambiguous = self.run_diagnostic(path, "B", "--match-padded-roots")
            self.assertEqual(ambiguous.returncode, 1)
            self.assertIn("více variant", ambiguous.stderr)
