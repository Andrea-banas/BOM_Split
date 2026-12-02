import csv
import subprocess
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook

PROJECT = Path(__file__).resolve().parents[1]
HEADERS = ("Item", "Description", "Type", "Total", "Material type", "Sourcing")


def write_xlsx(path: Path, *items: str, sheet_name: str = "Sourcing", headers: tuple[str, ...] = HEADERS) -> Path:
    book = Workbook()
    try:
        sheet = book.active
        sheet.title = sheet_name
        sheet.append(headers)
        for item in items:
            sheet.append((item, "Synthetic", "Part", 1, "Metal", "Buy America"))
        book.save(path)
    finally:
        book.close()
    return path


def write_tsv(path: Path, *rows: tuple[str, str], encoding: str = "utf-8") -> Path:
    with path.open("w", encoding=encoding, newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(("Unit Cost", "Item"))
        writer.writerows((cost, item) for item, cost in rows)
    return path


def diagnose(xlsx: Path, *tsv: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "scripts.diagnose_cost", str(xlsx), *(str(path) for path in tsv)],
        cwd=PROJECT, capture_output=True, encoding="utf-8", timeout=15,
    )


def test_full_coverage_preserves_leading_zeroes_and_all_inputs(tmp_path: Path) -> None:
    xlsx = write_xlsx(tmp_path / "synthetic output.xlsx", "0007", "7", "--0007")
    first = write_tsv(tmp_path / "first.tsv", ("0007", "4.25"))
    second = write_tsv(tmp_path / "second.tsv", ("7", "9"), encoding="utf-16")
    paths = (xlsx, first, second)
    originals = tuple(path.read_bytes() for path in paths)

    result = diagnose(*paths)

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert result.stdout.splitlines() == [
        "Unikátní Item: 2", "Nalezené ceny: 2", "Chybějící ceny: 0", "Platné nulové ceny: 0",
    ]
    assert tuple(path.read_bytes() for path in paths) == originals


def test_partial_coverage_counts_zero_and_only_reports_missing_count(tmp_path: Path) -> None:
    xlsx = write_xlsx(tmp_path / "out.xlsx", "0007", "MISSING-ITEM", "NO-RECORD")
    tsv = write_tsv(tmp_path / "cost.tsv", (" -0007", "0.000"), ("MISSING-ITEM", ""))
    result = diagnose(xlsx, tsv)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "Unikátní Item: 3", "Nalezené ceny: 1", "Chybějící ceny: 2", "Platné nulové ceny: 1",
    ]


def test_reports_conflicts_and_invalid_prices_without_traceback(tmp_path: Path) -> None:
    xlsx = write_xlsx(tmp_path / "out.xlsx", "0007")
    first = write_tsv(tmp_path / "first.tsv", ("0007", "1.25"))
    second = write_tsv(tmp_path / "second.tsv", ("0007", "2.50"), ("0007", "N/A"))
    result = diagnose(xlsx, first, second)

    assert result.returncode == 1
    assert "Item '0007' má konfliktní Unit Cost: 1.25 (first.tsv), 2.50 (second.tsv)" in result.stderr
    assert "Item '0007' má neplatnou Unit Cost 'N/A'" in result.stderr
    assert "second.tsv, řádek 3" in result.stderr
    assert "Traceback" not in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize("problem", ["archive", "sheet", "headers", "tsv"])
def test_invalid_inputs_report_a_readable_error(tmp_path: Path, problem: str) -> None:
    xlsx = tmp_path / "out.xlsx"
    tsv = write_tsv(tmp_path / "cost.tsv", ("0007", "1"))
    if problem == "archive":
        xlsx.write_bytes(b"synthetic invalid archive")
    else:
        write_xlsx(
            xlsx, "0007",
            sheet_name="Other" if problem == "sheet" else "Sourcing",
            headers=("Wrong", *HEADERS[1:]) if problem == "headers" else HEADERS,
        )
    if problem == "tsv":
        tsv.write_text("Level\tItem\tWrong header\n", encoding="utf-8")

    result = diagnose(xlsx, tsv)

    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert "Chyba" in result.stderr
    if problem == "tsv":
        assert "Unit Cost" in result.stderr and tsv.name in result.stderr
    else:
        assert "při čtení XLSX" in result.stderr and xlsx.name in result.stderr
