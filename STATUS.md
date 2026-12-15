# BOM Split – aktuální stav

Aktualizováno 15. 12. 2026.

## Stav verzí a větví

- Stabilní vydání v1.1.0 je na `main` (`41d7761`).
- Kandidát v1.1.1 je ve větvi `feature/v1.1.1-full-bom-exclusions`. [PR #24](https://github.com/Andrea-banas/BOM_Split/pull/24) je otevřený a čeká na schválení.
- Ověřený commit kódu pro v1.1.1 je `43731a7`.

## Souhrn změn pro vydání v1.1.1

- **Full BOM Split** umožňuje vyloučit celé podstromy před sourcingovou kontrolou a oceněním. Metadata `BOMSplit.CostScope` přenášejí rozsah COST do dalších revizí. Starší sešity bez těchto metadat a **Split by groups** používají dosavadní globální rozsah.
- **BOM Revision** podporuje běžné uložení a vymezené ruční úpravy v Excelu. Přesněji páruje opakované výskyty, zachovává historii a rozlišuje skutečnou změnu Unit Cost od rozdílného zápisu téže hodnoty při uložení.
- BOM Revision, sourcingový import ve webu i CLI a COST chrání [identitu Item v XLSX](REVISION_SPEC.md#identita-item-v-xlsx). Nejednoznačné souřadnice XML při čtení přesných hodnot zastaví zpracování.
- **Sourcing Database** na SQLite v3 podporuje soft delete a explicitní reaktivaci s transakčním auditem. **Import Excel** automaticky připraví náhled, pokud sešit obsahuje právě jeden vhodný list.
- Souhrnná diagnostika BOM Revision sdružuje nálezy a označuje neúplnost při dosažení limitu. Exporty používají jednotné pojmenování a ukládají metadata projektu a Oracle revize.

## Ověření kandidáta

- Praktický test **BOM Revision** podle ověření uživatele prošel. Vznikly přesně dvě očekávané události, `Quantity change` a `Unit Cost change`, bez neočekávaných změn.
- Úplná regrese kódu v `43731a7` prošla nad syntetickými daty, **740 testů a 47 podtestů**. Při přípravě dokumentace se produkční kód ani testy nezměnily, proto se úplná regrese neopakovala.
- Cílené ověření nad syntetickými daty pokrylo šest testů migrace v2 → v3 včetně zálohy WAL a rollbacku při selhání transakce a šest integračních testů včetně obnovy do kandidátní cesty. Všechny prošly. `pip check` prošel bez chyb.

## Známá omezení

- Přípona stažené kopie ` (1)` před `.tsv` znemožní automatické vyplnění **Project ID** a **Oracle revision**. Použijte původní název nebo obě pole vyplňte ručně.
- Konfliktní Unit Cost v posuzovaném cenovém rozsahu nebo různé Oracle revize téhož Item v rámci sestavy blokují zpracování. Případná změna pravidel závisí na potvrzení platnosti takových vstupních dat.
- Podpora Excelu připouští jen konkrétní pasivní doplněk. Úplné odstranění metadat CostScope vede k interpretaci sešitu jako staršího. Ruční smazání řádku, které zachová jednoznačnou přípustnou podposloupnost, nemusí být zjistitelné. [Pravidla pro uložení a úpravy v Excelu](REVISION_SPEC.md#běžné-uložení-a-povolené-ruční-úpravy-v-excelu)

## Připravenost k vydání a nasazení

Kandidát je připravený ke schválení PR #24. GitHub vydání následuje po
schválení a sloučení. [Integrační dokumentace](INTEGRATION.md) popisuje
výslovnou migraci na SQLite v3 a [návrat na v1.1.0](INTEGRATION.md#návrat-na-v110)
z ověřené zálohy v2. Uživatel dříve ověřil lokální schéma v3 pomocí
`PRAGMA user_version`.

Před produkčním nasazením musí správce ověřit cílový portál a souborový
systém, schválit a nacvičit postup migrace a návratu a zajistit ověřenou
zálohu. Produkční nasazení a migrace čekají na toto ověření.

## Následující úkol

Schválit PR #24 k vydání v1.1.1.

## Předání

Po uzavření úkolu aktualizuj tento soubor: datum, ověřený commit kódu/testů, skutečný výsledek testů, zbývající blokátory a jediný následující úkol. Nepopisuj zde celý průběh práce. Před zahájením vždy ověř aktuální větev, HEAD, pracovní strom a upstream; tento zápis není živý výpis Gitu.
