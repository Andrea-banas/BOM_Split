import csv
import subprocess
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

PROJECT = Path(__file__).resolve().parents[1]


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "BOM_Sourcing_Split_SYNTHETIC rev.A00.xlsx"
    book = Workbook()
    try:
        sheet = book.active
        sheet.title = "Sourcing"
        sheet.append(("Item", "Description", "Type", "Total", "Material type", "Sourcing"))
        for item in ("0007", "ZERO", "MISSING-ITEM"):
            sheet.append((item, "Synthetic", "Part", 2, "Metal", "Buy America"))
        book.save(path)
    finally:
        book.close()
    return path


def write_costs(path: Path, *rows: tuple[str, str]) -> Path:
    with path.open("w", encoding="utf-16", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(("Unit Cost", "Item"))
        writer.writerows((price, item) for item, price in rows)
    return path


def target_for(source: Path) -> Path:
    return source.with_name(f"{source.stem}_COST.xlsx")


def run_export(source: Path, *tsv: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "scripts.export_cost", str(source), *(str(path) for path in tsv)],
        cwd=PROJECT, capture_output=True, encoding="utf-8", timeout=15,
    )


def test_cli_exports_with_precision_warning_and_leaves_missing_cost_blank(source: Path, tmp_path: Path) -> None:
    first = write_costs(tmp_path / "first prices.tsv", ("0007", "0.1234567890123456789"))
    second = write_costs(tmp_path / "second prices.tsv", ("ZERO", "0"))
    paths = (source, first, second)
    before = tuple(path.read_bytes() for path in paths)

    result = run_export(*paths)

    assert result.returncode == 0, result.stderr
    target = target_for(source)
    assert result.stdout.splitlines() == [f"Vytvořeno: {target.resolve()}"]
    assert "ztrátu číselné přesnosti (Sourcing!G2" in result.stderr
    assert "MISSING-ITEM" not in result.stdout + result.stderr
    assert tuple(path.read_bytes() for path in paths) == before
    book = load_workbook(target, read_only=True)
    try:
        sheet = book["Sourcing"]
        assert sheet["G3"].value == 0
        assert sheet["H3"].value == '=IF(G3="","",G3*D3)'
        assert sheet["G4"].value is None and sheet["H4"].value is None
    finally:
        book.close()


@pytest.mark.parametrize(("value", "message"), [("2", "konfliktní Unit Cost"), ("N/A", "neplatnou Unit Cost")])
def test_invalid_or_conflicting_input_reports_error(source: Path, tmp_path: Path, value: str, message: str) -> None:
    tsv = write_costs(tmp_path / "costs.tsv", ("0007", "1"), ("0007", value))
    result = run_export(source, tsv)

    assert result.returncode == 1
    assert message in result.stderr and "0007" in result.stderr and tsv.name in result.stderr
    assert "Traceback" not in result.stderr
    assert not target_for(source).exists()


@pytest.mark.parametrize("missing", ["xlsx", "tsv"])
def test_nonexistent_input_reports_path(source: Path, tmp_path: Path, missing: str) -> None:
    tsv = write_costs(tmp_path / "costs.tsv", ("0007", "1"))
    missing_path = tmp_path / ("BOM_Sourcing_Split_MISSING.xlsx" if missing == "xlsx" else "missing.tsv")
    result = run_export(missing_path if missing == "xlsx" else source, missing_path if missing == "tsv" else tsv)

    assert result.returncode == 1
    assert missing_path.name in result.stderr and "Traceback" not in result.stderr
    assert not target_for(source).exists()


def test_existing_target_is_preserved(source: Path, tmp_path: Path) -> None:
    tsv = write_costs(tmp_path / "costs.tsv", ("0007", "1"))
    target = target_for(source)
    target.write_bytes(b"existing output")

    result = run_export(source, tsv)

    assert result.returncode == 1
    assert "Výstupní soubor již existuje" in result.stderr and "Traceback" not in result.stderr
    assert target.read_bytes() == b"existing output"
