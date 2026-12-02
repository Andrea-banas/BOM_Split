import csv
import subprocess
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

PROJECT = Path(__file__).resolve().parents[1]


@pytest.fixture
def inputs(tmp_path: Path) -> tuple[Path, Path, Path]:
    tsv = tmp_path / "synthetic input.tsv"
    xlsx = tmp_path / "synthetic sourcing.xlsx"
    output = tmp_path / "export output"
    with tsv.open("w", encoding="utf-16", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(f"Column {i}" for i in range(1, 49))
        writer.writerow(("1", " --0007", "Oracle", "", "Part", *("",) * 9, "1", "", "",
                         "0.1234567890123456789", *("",) * 30))
        writer.writerow(("1", "0099", "Oracle", "", "Part", *("",) * 9, "1", "", "", "1", *("",) * 30))

    book = Workbook()
    try:
        sheet = book.create_sheet("Sourcing data")
        sheet.append(("Item", "Description", "Type", "Sourcing", "Material type", "Special alert"))
        sheet.append(("0007", "", "", "Buy America", "Metal"))
        sheet.append(("UNUSED", "", "", "=VLOOKUP(A3,H3:I3,2,FALSE)", "Metal"))
        book.save(xlsx)
    finally:
        book.close()
    return tsv, xlsx, output


def run_export(tsv: Path, xlsx: Path, output: Path, groups: str = "0007") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable, "-X", "utf8", "-m", "scripts.export_bom",
            str(tsv), str(xlsx), f"--groups={groups}", "--output", str(output), "--sheet", "Sourcing data",
        ],
        cwd=PROJECT, capture_output=True, encoding="utf-8", timeout=15,
    )


def test_success_reports_paths_and_warnings_and_preserves_inputs(inputs: tuple[Path, Path, Path]) -> None:
    tsv, xlsx, output = inputs
    before = (tsv.read_bytes(), xlsx.read_bytes())
    result = run_export(*inputs)

    assert result.returncode == 0, result.stderr
    path = output / "BOM_Sourcing_Split_0007_rev.A00.xlsx"
    assert f"Vytvořeno {path.name}: {path.resolve()}" in result.stdout
    assert "D3: Vzorec nemá uložený vypočtený výsledek." in result.stderr
    assert "ztrátu číselné přesnosti" in result.stderr
    assert "Sourcing!D2" in result.stderr
    assert (tsv.read_bytes(), xlsx.read_bytes()) == before
    book = load_workbook(path, read_only=True)
    try:
        assert book["Sourcing"]["A2"].value == "0007"
    finally:
        book.close()


def test_missing_sourcing_reports_error_and_leaves_no_export(inputs: tuple[Path, Path, Path]) -> None:
    _, _, output = inputs
    result = run_export(*inputs, groups="0007\n0099")

    assert result.returncode == 1
    assert "doplňte sourcing" in result.stderr
    assert "Traceback" not in result.stderr
    assert not output.exists()


def test_existing_output_is_not_overwritten(inputs: tuple[Path, Path, Path]) -> None:
    _, _, output = inputs
    output.mkdir()
    path = output / "BOM_Sourcing_Split_0007_rev.A00.xlsx"
    path.write_bytes(b"existing file")

    result = run_export(*inputs)

    assert result.returncode == 1
    assert "Výstupní soubor již existuje" in result.stderr
    assert "Traceback" not in result.stderr
    assert path.read_bytes() == b"existing file"


@pytest.mark.parametrize("missing", ["tsv", "xlsx"])
def test_missing_input_path_is_reported(inputs: tuple[Path, Path, Path], missing: str) -> None:
    tsv, xlsx, output = inputs
    bad_path = tsv.parent / f"missing.{missing}"
    result = run_export(bad_path if missing == "tsv" else tsv, bad_path if missing == "xlsx" else xlsx, output)

    assert result.returncode == 1
    assert "Chyba" in result.stderr
    assert bad_path.name in result.stderr
    assert "Traceback" not in result.stderr
    assert not output.exists()
