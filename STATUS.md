# BOM Split – aktuální stav

Aktualizováno: 2026-12-14. Tento soubor je předávací bod pro další vývoj, nikoli náhrada Gitu nebo QA evidence.

## Stav verzí a větví
- Stabilní vydání: v1.1.0, `main` (při kontrole `41d7761`).
- Rozpracované vydání: v1.1.1, větev `feature/v1.1.1-full-bom-exclusions`, [PR #24](https://github.com/Andrea-banas/BOM_Split/pull/24), otevřený.
- Poslední ověřený commit implementace a testů před přidáním této dokumentace: [`be5183e`](https://github.com/Andrea-banas/BOM_Split/commit/be5183ea9b437ccf75f7af03eac61658c0f9f0e0). Obsahuje pouze opravu dvou testovacích souborů oproti `c10b636`.

## Dokončené změny ve vývojové větvi
- Full BOM: vyloučení podstromů a zachování rozsahu COST v následných revizích (CostScope).
- Kompatibilita s podporovaným Excel Save, přesné porovnání cen a opakovaných výskytů.
- SQLite v3: soft delete, reaktivace a zjednodušený sourcingový katalog/import.
- Souhrnná diagnostika revizí, limit diagnostiky a projektová metadata/pojmenování exportů.
- Opravené testovací reprezentace legacy XLSX a dlouhých cest; produkční validace se v posledním commitu nezměnila.

## Poslední ověření
Lokální běh nahlášený vývojářem: **720 testů a 47 podtestů prošlo, 0 selhání**; `pip check` a `git diff --check` bez chyb. Výsledek souvisí s opravami uloženými v `be5183e`; testovací logy nebyly nezávisle znovu spuštěny ani přidány do Gitu. Starší podrobná QA evidence je v [docs/](docs/).

Lokální migrace databáze na schéma v3 byla uživatelem ověřena pomocí `PRAGMA user_version`. Neznamená schválení migrace produkční databáze.

## Následující úkol – ochrana identity Item
Syntetická analýza odhalila riziko při čtení historického XLSX: numerická buňka bez obnovitelné nulové masky (`General`) neobsahuje informaci o původních počátečních nulách. Textový TSV, textové XLSX a SQLite klíče je zachovávají. Společný bod čtení je `app/core/sourcing_import.py::_item_text`, používaný i při COST a revizním čtení.

Nejdříve schválit politiku kompatibility numerických historických Item. Nuly nedoplňovat odhadem; samotná změna formátu na text neobnoví ztracené číslice. Zabránit falešným událostem Add/Disable a chybnému párování, zachovat platné maskované i textové identifikátory. Přidat syntetické regresní testy. Zatím žádná oprava této oblasti není v ověřeném commitu.

`First Item Record` je v pořádku, pouze ve společném reportu; neměnit.

## Otevřené body před vydáním
- Prověřit hlášené nerozpoznání TSV názvu s příponou stažené kopie ` (1)`; v ověřeném kódu není její automatická podpora potvrzená.
- Rozhodnutí o konfliktních cenách či různých Oracle revizích jednoho Item v rámci sestavy měnit pouze po potvrzení legitimity dat; současná blokující pravidla neobcházet.
- Opravit zastaralou zmínku o SQLite v2 v úvodu USER_GUIDE pro vývojovou v1.1.1 (README a INTEGRATION vyžadují v3).
- Po schválené opravě zopakovat úplnou regresi a praktické ověření. Následně schválit PR #24 a vydání; nepřidávat nové funkce.

## Předání
Po uzavření úkolu aktualizuj tento soubor: datum, ověřený commit kódu/testů, skutečný výsledek testů, zbývající blokátory a jediný následující úkol. Nepopisuj zde celý průběh práce. Před zahájením vždy ověř aktuální větev, HEAD, pracovní strom a upstream; tento zápis není živý výpis Gitu.
