import csv
import os
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest
from openpyxl import Workbook, load_workbook

from app.core.bom_export import BomExportResult
from app.core.combined_export import _publish
from scripts.export_bom_with_cost import main

PROJECT = Path(__file__).resolve().parents[1]
SHEETS = (
    "Buy America", "Assembly in America", "Noble part", "Buy Secheron USA",
    "Assemble + Buy Secheron", "Sourcing", "BOMs", "BOMs_Split",
)


def write_inputs(
    directory: Path, second_cost: str = "", *, conflicting: bool = False,
    extra_prices: tuple[tuple[str, str], ...] = (),
) -> tuple[Path, Path, Path]:
    tsv = directory / "synthetic input.tsv"
    xlsx = directory / "synthetic sourcing.xlsx"
    output = directory / "final workbooks"
    headers = [f"Column {column}" for column in range(1, 49)]
    headers[29] = "Unit Cost"
    with tsv.open("w", encoding="utf-16", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(headers)
        entries = [
            ("1", " --0007", "2.5", "3.25"),
            *(("2", item, price, "76.84941") for item, price in extra_prices),
            ("1", "0008", second_cost, "3.25"),
        ]
        if conflicting:
            entries.append(("2", "0008", "17", "3.25"))
        for level, item, price, extended in entries:
            row = [""] * 48
            row[:5] = [level, item, "Oracle", "", "Part"]
            row[14], row[17], row[29] = "1.00", extended, price
            writer.writerow(row)

    book = Workbook()
    try:
        sheet = book.create_sheet("Sourcing data")
        sheet.append(("Item", "Description", "Type", "Sourcing", "Material type", "Special alert"))
        for item in ("0007", "0008", *(item for item, _ in extra_prices)):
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
    return f"BOM_Sourcing_Split_{item}_rev.A00.xlsx"


def test_final_xlsx_serializes_decimal_constants_without_binary_artifacts(tmp_path: Path) -> None:
    prices = (
        ("76.84941", "76.84941"), ("0.55973", "0.55973"), ("83.45095", "83.45095"),
        ("9.9333", "9.9333"), ("0", "0"), ("-0.125", "-0.125"),
        ("0.000000123456", "1.23456E-7"), ("1234567890.12345", "1234567890.12345"),
        ("123456789012345.6", "123456789012346"),
    )
    tsv, xlsx, output = write_inputs(
        tmp_path, extra_prices=tuple((f"X{i}", value) for i, (value, _) in enumerate(prices))
    )
    result = run_export(tsv, xlsx, output, groups="0007")
    assert result.returncode == 0, result.stderr
    assert result.stderr.count("ztrátu číselné přesnosti") == 1
    assert "Sourcing!G11, původní hodnota 123456789012345.6" in result.stderr
    target = output / final_name("0007")
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with ZipFile(target) as archive:
        def sheet_cells(sheet_index: int) -> dict[str, ET.Element]:
            document = ET.fromstring(archive.read(f"xl/worksheets/sheet{sheet_index}.xml"))
            return {cell.attrib["r"]: cell for cell in document.iter(f"{ns}c")}

        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        assert tuple(sheet.attrib["name"] for sheet in workbook.iter(f"{ns}sheet")) == SHEETS
        calc = workbook.find(f"{ns}calcPr")
        assert calc is not None and calc.get("fullCalcOnLoad") == "1"
        sourcing = sheet_cells(6)
        for row, (_, expected) in enumerate(prices, start=3):
            unit = sourcing[f"G{row}"]
            total = sourcing[f"H{row}"]
            assert unit.get("t") == "n" and unit.findtext(f"{ns}v") == expected
            assert unit.get("s") is not None and total.get("s") is not None
            assert total.findtext(f"{ns}f") == f'IF(G{row}="","",G{row}*D{row})'
            assert sourcing[f"D{row}"].findtext(f"{ns}v") == "76.84941"
        # Druhé uložení openpyxl při COST nesmí znovu změnit R ani text z Oracle.
        original = sheet_cells(7)
        assert original["B2"].findtext(f"{ns}is/{ns}t") == " --0007"
        assert original["O3"].findtext(f"{ns}is/{ns}t") == "1.00"
        assert original["R3"].findtext(f"{ns}is/{ns}t") == "76.84941"
        assert sheet_cells(8)["R3"].findtext(f"{ns}v") == "76.84941"

    book = load_workbook(target)
    try:
        sheet = book["Sourcing"]
        assert sheet["G3"].data_type == "n"
        assert sheet["G3"].number_format == "0.#####"
        assert sheet["H3"].data_type == "f"
        assert sheet["G1"].fill.fgColor.rgb == "FF1F4E78"
        assert sheet["G3"].border.left.color.rgb == "FFD9D9D9"
    finally:
        book.close()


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
        book = load_workbook(output / name)
        try:
            assert tuple(book.sheetnames) == SHEETS
            sheet = book["Sourcing"]
            assert (sheet["G1"].value, sheet["H1"].value) == ("Unit cost", "Total cost")
            assert sheet["G2"].value == price
            assert sheet["D2"].value == 3.25
            assert sheet["H2"].value == ('=IF(G2="","",G2*D2)' if price is not None else None)
            for worksheet in book:
                assert worksheet["A1"].fill.fgColor.rgb == "FF1F4E78"
                assert worksheet["A1"].font.color.rgb == "FFFFFFFF"
                assert worksheet.freeze_panes == "A2"
                assert worksheet.auto_filter.ref == worksheet.dimensions
            assert sheet["H1"].fill.fgColor.rgb == "FF1F4E78"
            assert sheet["H2"].border.bottom.color.rgb == "FFD9D9D9"
            if price is not None:
                assert sheet["G2"].number_format == "0.#"
                assert sheet["H2"].number_format == "0.###"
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


def test_default_output_is_relative_to_current_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tsv, xlsx, _ = write_inputs(tmp_path)
    monkeypatch.chdir(tmp_path)

    assert main([str(tsv), str(xlsx), "--groups=0007", "--sheet", "Sourcing data"]) == 0

    output = tmp_path / "output"
    assert tuple(path.name for path in output.iterdir()) == (final_name("0007"),)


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


@pytest.mark.parametrize("failure", ["collision", "replaced", "cleanup"])
def test_second_publication_failure_rolls_back_only_owned_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    staging = tmp_path / "staging"
    staging.mkdir()
    output = tmp_path / "output"
    output.mkdir()
    unrelated = output / "preexisting.xlsx"
    unrelated.write_bytes(b"preexisting")
    first, second = (staging / final_name(item).replace(".xlsx", "_COST.xlsx") for item in ("0007", "0008"))
    for path in (first, second):
        path.write_bytes(b"new export")
    first_target, second_target = (output / final_name(item) for item in ("0007", "0008"))
    replacement = tmp_path / "replacement.xlsx"
    replacement.write_bytes(b"replacement")
    publish_error = FileExistsError("Druhý výstup nelze zveřejnit.")
    operation = "rename" if os.name == "nt" else "link"
    publish_file = getattr(os, operation)

    def fail_second(source: Path, target: Path) -> None:
        if target == second_target:
            target.write_bytes(b"concurrent output")
            if failure == "replaced":
                replacement.replace(first_target)
            raise publish_error
        publish_file(source, target)

    monkeypatch.setattr(os, operation, fail_second)
    if failure == "cleanup":
        unlink = Path.unlink

        def fail_rollback(path: Path, *args: object, **kwargs: object) -> None:
            if path == first_target:
                raise PermissionError("Výstup je zamčený.")
            unlink(path, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", fail_rollback)

    with pytest.raises(FileExistsError) as caught:
        _publish((BomExportResult(first, ()), BomExportResult(second, ())), output)

    assert caught.value is publish_error
    assert unrelated.read_bytes() == b"preexisting"
    assert second_target.read_bytes() == b"concurrent output"
    if failure == "collision":
        assert not first_target.exists()
    elif failure == "replaced":
        assert first_target.read_bytes() == b"replacement"
    else:
        assert first_target.read_bytes() == b"new export"
        assert any("Výstup je zamčený" in note for note in caught.value.__notes__)
