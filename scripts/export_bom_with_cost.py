"""Export finálních BOM Split sešitů včetně Oracle cen."""

import argparse
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Sequence
from zipfile import BadZipFile

from openpyxl.utils.exceptions import IllegalCharacterError, InvalidFileException

from app.core.bom_export import BomExportResult, export_bom_workbooks
from app.core.cost_export import export_cost_workbook
from app.core.sourcing_import import import_sourcing_xlsx


def _publish(staged: tuple[BomExportResult, ...], output: Path) -> tuple[BomExportResult, ...]:
    results = tuple(
        BomExportResult(output / f"{entry.path.stem.removesuffix('_COST')}.xlsx", entry.precision_warnings)
        for entry in staged
    )
    for result in results:
        if result.path.exists() or result.path.is_symlink():
            raise FileExistsError(f"Výstupní soubor již existuje: {result.path}")

    output.mkdir(exist_ok=True)
    published: list[tuple[Path, os.stat_result]] = []
    try:
        for entry, result in zip(staged, results, strict=True):
            staged_stat = entry.path.stat()
            # Zveřejni hotový sešit atomicky a odmítni i cíl vytvořený mezi kontrolou a zápisem.
            if os.name == "nt":
                os.rename(entry.path, result.path)
            else:
                os.link(entry.path, result.path)
            published.append((result.path, staged_stat))
    except OSError as publish_error:
        for path, staged_stat in reversed(published):
            try:
                current = path.lstat()
                # Stejná cesta může od zveřejnění patřit jinému souboru.
                if (current.st_dev, current.st_ino) == (staged_stat.st_dev, staged_stat.st_ino):
                    path.unlink()
            except FileNotFoundError:
                continue
            except OSError as cleanup_error:
                publish_error.add_note(f"Úklid {path}: {cleanup_error}")
        raise
    return results


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tsv", type=Path, help="Oracle TSV s kusovníkem a sloupcem Unit Cost")
    parser.add_argument("xlsx", type=Path, help="Sourcingová databáze XLSX")
    parser.add_argument("--groups", required=True, help="Item oddělené čárkami, jedna skupina na řádek")
    parser.add_argument("--output", default=Path("output"), type=Path, help="Složka pro finální sešity (výchozí: output)")
    parser.add_argument("--sheet", help="Název sourcingového listu, jinak se použije aktivní list")
    args = parser.parse_args(argv)

    try:
        sourcing = import_sourcing_xlsx(args.xlsx, sheet_name=args.sheet)
        for warning in sourcing.warnings:
            print(f"Upozornění XLSX {sourcing.sheet_name!r}!{warning.cell}: {warning.message}", file=sys.stderr)

        output = args.output.resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        # Dočasná složka je vedle výstupu, aby finální přesun proběhl na stejném svazku.
        with TemporaryDirectory(prefix=".bom-split-cost-", dir=output.parent, ignore_cleanup_errors=True) as temp:
            split_workbooks = export_bom_workbooks(args.tsv, args.groups, sourcing.records, temp)
            staged: list[BomExportResult] = []
            for split in split_workbooks:
                cost = export_cost_workbook(split.path, args.tsv)
                staged.append(BomExportResult(cost.path, split.precision_warnings + cost.precision_warnings))
            results = _publish(tuple(staged), output)
    except (OSError, ValueError, ArithmeticError, BadZipFile, InvalidFileException, IllegalCharacterError,
            SyntaxError, KeyError) as error:
        message = str(error) or "Vstup obsahuje znak, který nelze zapsat do XLSX."
        print(f"Chyba exportu BOM Split + COST: {message}", file=sys.stderr)
        for note in getattr(error, "__notes__", ()):
            print(f"Upozornění: {note}", file=sys.stderr)
        return 1

    for result in results:
        print(f"Vytvořeno: {result.path}")
        for warning in result.precision_warnings:
            print(
                f"Upozornění na možnou ztrátu číselné přesnosti v {result.path.name} "
                f"({warning.sheet}!{warning.cell}, původní hodnota {warning.value}).",
                file=sys.stderr,
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
