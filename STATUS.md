# BOM Split – aktuální stav

Aktualizováno: 2026-12-15. Tento soubor slouží k předání vývoje.

## Stav verzí a větví
- Stabilní vydání: v1.1.0, `main` (při kontrole `41d7761`).
- Rozpracované vydání: v1.1.1, větev `feature/v1.1.1-full-bom-exclusions`, [PR #24](https://github.com/Andrea-banas/BOM_Split/pull/24), otevřený.
- Ochrana identity Item je dokončená v commitu `v1.1.1: protect XLSX Item identity` na větvi PR #24. Výchozí commit byl `180588e`.

## Dokončené změny ve vývojové větvi
- Full BOM: vyloučení podstromů a zachování rozsahu COST v následných revizích (CostScope).
- Kompatibilita s podporovaným Excel Save, přesné porovnání cen a opakovaných výskytů.
- SQLite v3: soft delete, reaktivace a zjednodušený sourcingový katalog/import.
- Souhrnná diagnostika revizí, limit diagnostiky a projektová metadata/pojmenování exportů.
- Opravené testovací reprezentace legacy XLSX a dlouhých cest.
- [Ochrana identity Item v XLSX](REVISION_SPEC.md#identita-item-v-xlsx) pokrývá BOM Revision, sourcingový import ve webu a CLI a COST.
- Oprava nálezu P1 blokuje zpracování sešitu s nejednoznačnými souřadnicemi při čtení přesných hodnot z XML.

## Poslední ověření
Po opravě nálezu P1 prošlo **740 testů a 47 podtestů** nad syntetickými
daty. `pip check` a `git diff --check` prošly bez chyb.
Starší QA evidence je v [docs/](docs/).

Lokální migrace databáze na schéma v3 byla uživatelem ověřena pomocí `PRAGMA user_version`. Neznamená schválení migrace produkční databáze.

`First Item Record` patří pouze do společného reportu.

## Následující úkol

Praktické ověření ochrany identity Item před vydáním.

## Otevřené body před vydáním
- Prověřit hlášené nerozpoznání TSV názvu s příponou stažené kopie ` (1)`; v ověřeném kódu není její automatická podpora potvrzená.
- Rozhodnutí o konfliktních cenách či různých Oracle revizích jednoho Item v rámci sestavy měnit pouze po potvrzení legitimity dat; současná blokující pravidla neobcházet.
- Opravit zastaralou zmínku o SQLite v2 v úvodu USER_GUIDE pro vývojovou v1.1.1 (README a INTEGRATION vyžadují v3).
- Schválit PR #24 a vydání po praktickém ověření.

## Předání
Po uzavření úkolu aktualizuj tento soubor: datum, ověřený commit kódu/testů, skutečný výsledek testů, zbývající blokátory a jediný následující úkol. Nepopisuj zde celý průběh práce. Před zahájením vždy ověř aktuální větev, HEAD, pracovní strom a upstream; tento zápis není živý výpis Gitu.
