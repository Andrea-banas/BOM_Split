import csv
import subprocess
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

PROJECT = Path(__file__).resolve().parents[1]
SHEETS = (
    "Buy America", "Assembly in America", "Noble part", "Buy Secheron USA",
    "Assemble + Buy Secheron", "Sourcing", "BOMs", "BOMs_Split",
)


def write_inputs(directory: Path, second_cost: str = "", *, conflicting: bool = False) -> tuple[Path, Path, Path]:
    tsv = directory / "synthetic input.tsv"
    xlsx = directory / "synthetic sourcing.xlsx"
    output = directory / "final workbooks"
    headers = [f"Column {column}" for column in range(1, 49)]
    headers[29] = "Unit Cost"
    with tsv.open("w", encoding="utf-16", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(headers)
        entries = [("1", " --0007", "2.5"), ("1", "0008", second_cost)]
        if conflicting:
            entries.append(("2", "0008", "17"))
        for level, item, price in entries:
            row = [""] * 48
            row[:5] = [level, item, "Oracle", "", "Part"]
            row[14], row[17], row[29] = "1.00", "3.25", price
            writer.writerow(row)

    book = Workbook()
    try:
        sheet = book.create_sheet("Sourcing data")
        sheet.append(("Item", "Description", "Type", "Sourcing", "Material type", "Special alert"))
        for item in ("0007", "0008"):
            sheet.append((item, "", "", "Buy America", "Metal"))
        book.save(xlsx)
    finally:
        book.close()
    return tsv, xlsx, output


def run_export(tsv: Path, xlsx: Path, output: Path, *, groups: str = "0007\n0008") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable, "-X", "utf8", "-m", "scripts.export_bom_with_cost",
            str(tsv), str(xlsx), f"--groups={groups}", "--output", str(output), "--sheet", "Sourcing data",
        ],
        cwd=PROJECT, capture_output=True, encoding="utf-8", timeout=20,
    )


def final_name(item: str) -> str:
    return f"BOM_Sourcing_Split_{item}_rev.A00_COST.xlsx"


def test_publishes_only_one_priced_workbook_per_group_and_preserves_inputs(tmp_path: Path) -> None:
    tsv, xlsx, output = write_inputs(tmp_path)
    before = (tsv.read_bytes(), xlsx.read_bytes())

    result = run_export(tsv, xlsx, output)

    assert result.returncode == 0, result.stderr
    names = (final_name("0007"), final_name("0008"))
    assert {path.name for path in output.iterdir()} == set(names)
    assert result.stdout.splitlines() == [f"Vytvořeno: {output / name}" for name in names]
    assert (tsv.read_bytes(), xlsx.read_bytes()) == before
    assert not tuple(tmp_path.glob(".bom-split-cost-*"))
    for name, price in zip(names, (2.5, None), strict=True):
        book = load_workbook(output / name, read_only=True)
        try:
            assert tuple(book.sheetnames) == SHEETS
            sheet = book["Sourcing"]
            assert (sheet["G1"].value, sheet["H1"].value) == ("Unit cost", "Total cost")
            assert sheet["G2"].value == price
            assert sheet["D2"].value == 3.25
            assert sheet["H2"].value == ('=IF(G2="","",G2*D2)' if price is not None else None)
        finally:
            book.close()


@pytest.mark.parametrize(("price", "conflicting", "message"), [
    ("N/A", False, "neplatnou Unit Cost"), ("1", True, "konfliktní Unit Cost"),
])
def test_cost_error_in_later_group_prevents_any_publication(
    tmp_path: Path, price: str, conflicting: bool, message: str
) -> None:
    tsv, xlsx, output = write_inputs(tmp_path, price, conflicting=conflicting)

    result = run_export(tsv, xlsx, output)

    assert result.returncode == 1
    assert "0008" in result.stderr and message in result.stderr
    assert "Traceback" not in result.stderr
    assert not output.exists()
    assert not tuple(tmp_path.glob(".bom-split-cost-*"))


def test_existing_final_workbook_blocks_publication_without_overwriting(tmp_path: Path) -> None:
    tsv, xlsx, output = write_inputs(tmp_path)
    output.mkdir()
    existing = output / final_name("0008")
    existing.write_bytes(b"existing output")

    result = run_export(tsv, xlsx, output)

    assert result.returncode == 1
    assert "Výstupní soubor již existuje" in result.stderr and existing.name in result.stderr
    assert tuple(output.iterdir()) == (existing,)
    assert existing.read_bytes() == b"existing output"
