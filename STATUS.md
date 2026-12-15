# BOM Split – aktuální stav

Aktualizováno 15. 12. 2026.

## Stav verzí a větví

- Stabilní [vydání v1.1.1](https://github.com/Andrea-banas/BOM_Split/releases/tag/v1.1.1) bylo publikováno 15. 12. 2026. Tag `v1.1.1` označuje commit `e0acd04915589c5eee8d928a6e611195d7514937` na `main`.
- [PR #24](https://github.com/Andrea-banas/BOM_Split/pull/24) byl sloučen do `main`. Větev `feature/v1.1.1-full-bom-exclusions` byla odstraněna lokálně i na GitHubu.
- Vývoj v1.1.1 je ukončen. Následuje předání správci k nasazení.

## Souhrn změn pro vydání v1.1.1

- **Full BOM Split** umožňuje vyloučit celé podstromy před sourcingovou kontrolou a oceněním. Metadata `BOMSplit.CostScope` přenášejí rozsah COST do dalších revizí. Starší sešity bez těchto metadat a **Split by groups** používají dosavadní globální rozsah.
- **BOM Revision** podporuje běžné uložení a vymezené ruční úpravy v Excelu. Přesněji páruje opakované výskyty, zachovává historii a rozlišuje skutečnou změnu Unit Cost od rozdílného zápisu téže hodnoty při uložení.
- BOM Revision, sourcingový import ve webu i CLI a COST chrání [identitu Item v XLSX](REVISION_SPEC.md#identita-item-v-xlsx). Nejednoznačné souřadnice XML při čtení přesných hodnot zastaví zpracování.
- **Sourcing Database** na SQLite v3 podporuje soft delete a explicitní reaktivaci s transakčním auditem. **Import Excel** automaticky připraví náhled, pokud sešit obsahuje právě jeden vhodný list.
- Souhrnná diagnostika BOM Revision sdružuje nálezy a označuje neúplnost při dosažení limitu. Exporty používají jednotné pojmenování a ukládají metadata projektu a Oracle revize.

## Ověření vydané verze

- Praktický test **BOM Revision** podle ověření uživatele prošel. Vznikly přesně dvě očekávané události, `Quantity change` a `Unit Cost change`, bez neočekávaných změn.
- Úplná regrese kódu v `43731a7` prošla nad syntetickými daty, **740 testů a 47 podtestů**. Od ověřeného commitu po tag `v1.1.1` se měnila pouze dokumentace.
- Cílené ověření nad syntetickými daty pokrylo šest testů migrace v2 → v3 včetně zálohy WAL a rollbacku při selhání transakce a šest integračních testů včetně obnovy do kandidátní cesty. Všechny prošly. `pip check` prošel bez chyb.
- Uživatel ověřil lokální schéma v3 příkazem `PRAGMA user_version`.

## Známá omezení

- Přípona stažené kopie ` (1)` před `.tsv` znemožní automatické vyplnění **Project ID** a **Oracle revision**. Použijte původní název nebo obě pole vyplňte ručně.
- Konfliktní Unit Cost v posuzovaném cenovém rozsahu nebo různé Oracle revize téhož Item v rámci sestavy blokují zpracování. Případná změna pravidel závisí na potvrzení platnosti takových vstupních dat.
- Podpora Excelu připouští jen konkrétní pasivní doplněk. Úplné odstranění metadat CostScope vede k interpretaci sešitu jako staršího. Ruční smazání řádku, které zachová jednoznačnou přípustnou podposloupnost, nemusí být zjistitelné. [Pravidla pro uložení a úpravy v Excelu](REVISION_SPEC.md#běžné-uložení-a-povolené-ruční-úpravy-v-excelu)

## Předání správci k nasazení

Podkladem pro nasazení je publikované vydání `v1.1.1`. Správce před
nasazením ověří cílový portál a souborový systém, zajistí ověřenou zálohu
a schválí a nacvičí [migraci na SQLite v3](INTEGRATION.md#migrace-sourcingu-v2--v3)
a [návrat na v1.1.0](INTEGRATION.md#návrat-na-v110). Produkční nasazení
a migrace čekají na provozní ověření a schválení správce.
