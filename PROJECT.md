# BOM Split – přehled projektu

## Účel
Interní modul pro zpracování Oracle BOM, sourcingový split, ocenění COST a porovnání revizí. Výsledkem jsou Excelové sešity a revizní report. Výpočty a identifikace položek musí být reprodukovatelné; aplikace nesmí odhadovat chybějící údaje.

## Stav projektu

Verze v1.1.1 je vydaná a její vývoj je ukončen. Následuje předání správci
k nasazení podle [INTEGRATION.md](INTEGRATION.md). Commit vydání, výsledky
ověření a známá omezení eviduje [STATUS.md](STATUS.md).

## Rozsah

- **New BOM Split**: výběr skupin sestav nebo Full BOM s možností vyloučit podstromy, sourcingová validace, split a COST.
- **Sourcing Database**: katalog, audit, řízené úpravy, import Excelu, soft delete a reaktivace na SQLite v3.
- **BOM Revision**: jeden aktuální Oracle TSV a jeden či více historických XLSX; aktualizované sešity, zachování podporované historie a společný report.

## Architektura
Python 3.11+, Flask, openpyxl, SQLite a pytest. `app/core/` obsahuje zpracování dat, `app/web/` webový modul a jeho šablony, `scripts/` provozní a testovací příkazy, `tests/` automatické testy. Modul se integruje jako Blueprint do existujícího Flask portálu, který poskytuje identitu, oprávnění a CSRF. Lokální Windows launcher slouží k samostatnému provozu.

Kód, databáze a soukromé uploady jsou oddělené. Skutečná data, konfigurace, exporty a přihlašovací údaje nepatří do Gitu. Pro vývoj se používá jedna určená lokální pracovní kopie a její existující prostředí; GitHub slouží k verzování a ověřování historie. Testy používají syntetická data.

## Kde začít
Před prací načti [STATUS.md](STATUS.md), [AGENTS.md](AGENTS.md) a relevantní rozhodnutí v [DECISIONS.md](DECISIONS.md). Ověř skutečný Git stav a pracuj jen na zadaném úkolu.

| Dokument | Autoritativní oblast |
|---|---|
| [AGENTS.md](AGENTS.md) | Pravidla kontinuity projektu, změn, testování a bezpečnosti |
| [README.md](README.md) | Příprava a spuštění |
| [INTEGRATION.md](INTEGRATION.md) | Nasazení, konfigurace, databáze, zabezpečení |
| [REVISION_SPEC.md](REVISION_SPEC.md) | Přesná pravidla revizní logiky a formátu |
| [USER_GUIDE.md](USER_GUIDE.md) | Pracovní postupy uživatele |
| [STATUS.md](STATUS.md) | Aktuální ověřený stav a nejbližší úkol |
| [DECISIONS.md](DECISIONS.md) | Stručný přehled platných rozhodnutí a důvodů |
| [docs/](docs/) | Historické roadmapy, návrhy a QA evidence |

Projektový přehled nenahrazuje technickou specifikaci. Při rozporu ověř kód, testy a schválené požadavky; nerozhoduj potichu podle historického QA zápisu.
