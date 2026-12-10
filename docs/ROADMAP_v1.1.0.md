# BOM Split v1.1.0

Výchozí vydání je `v1.0.0` (`4df895f2a9b0cf0f81b893590f9c0ab8289dbee4`).

| ID | Úkol | Stav | Akceptační kritéria | PR | Výsledky testů |
|---|---|---|---|---|---|
| 1.01 | Full BOM Split | Dokončeno · sloučeno do main | Všechny jednoznačné kořeny v jednom oceněném XLSX s osmi listy. Přímá validace sourcingu, zachovaný skupinový postup, bezpečný výstup a použití v BOM Revision. | [PR #14](https://github.com/Andrea-banas/BOM_Split/pull/14) | 339 testů a 47 podtestů prošlo, `pip check` bez chyb. Oba režimy v Chrome na portu 5000 se syntetickou databází. |
| 1.02 | Save all – hromadné ukládání sourcingu | Dokončeno · sloučeno do main | Oba pracovní postupy ukládají připravené položky z celé tabulky jednou transakcí. Verze, konflikty, audit a rozepsané hodnoty jsou zachované. | [PR #15](https://github.com/Andrea-banas/BOM_Split/pull/15) | 353 testů a 47 podtestů prošlo, `pip check` bez chyb. Chrome ověřil oba postupy se syntetickou databází včetně filtrování, konfliktu a exportu. |
| 1.03 | Import vlastního sourcingového Excelu | Dokončeno · sloučeno do main | Náhled pouze pro čtení, volba listu, diagnostika a atomický import pouze nových položek s auditem. Změnu relevantního záznamu od náhledu import odmítne. CLI zůstává funkční. | [PR #16](https://github.com/Andrea-banas/BOM_Split/pull/16) | 368 testů a 47 podtestů prošlo, `pip check` bez chyb. Chrome ověřil import a okamžitou sourcingovou validaci se syntetickou SQLite. |
| 1.04 | Porovnání revizí všech položek původního BOMu včetně dokumentace | Dokončeno · sloučeno do main | Oracle Revision kompletního BOMu po sešitech a kořenech, změny dokumentace, strukturovaná diagnostika nejednoznačnosti, sloučení bez duplicit a zachování historie. | [PR #17](https://github.com/Andrea-banas/BOM_Split/pull/17) | 372 testů a 47 podtestů prošlo, `pip check` bez chyb. Chrome ověřil syntetickou revizi a obsah obou reportů. |
| 1.05 | Rozšířené porovnávání parametrů položek ponechaných po Splitu | Dokončeno · sloučeno do main | Samostatná událost pro každý potvrzený parametr s původní a novou hodnotou, bez duplicit při Full BOM, s diagnostikou nejednoznačnosti a zachováním historie. | [PR #18](https://github.com/Andrea-banas/BOM_Split/pull/18) | 383 testů a 47 podtestů, `pip check`, všech 12 typů událostí ověřeno v Chrome. |
| 1.06 | Revision Report – finální formát obou výstupů | Dokončeno · sloučeno do main | Přesných 10 a 15 sloupců, aktuální Oracle revize, jeden řádek na parametr, barvy a AutoFilter. Řazení podle Assembly s cenovými změnami na konci sestavy, zachovaná historie A00 → A01 → A02. Oprava výběru režimu v New BOM Split po praktické kontrole. | [PR #19](https://github.com/Andrea-banas/BOM_Split/pull/19) | 384 testů a 47 podtestů, `pip check`, všech 12 akcí a oba režimy Splitu ověřeny v Chrome, filtr ověřen v Excelu. |
| 1.07 | Spouštění a bezpečné ukončení ve Windows | Dokončeno · sloučeno do main | Jediný původní zástupce PowerShellu, ověření SQLite v2, oddělené soukromé uploady, detekce lokálně změněných zdrojů, bezpečné ukončení ověřené relace a bezpečný krátký testovací kořen. | [PR #20](https://github.com/Andrea-banas/BOM_Split/pull/20) | 411 testů a 47 podtestů, `pip check`. Ověřen Start → Stop → Start, cizí proces, dlouhé cesty a bezpečné první spuštění test runneru. |
| 1.07a | První výskyt položky ve společném Revision Report | Dokončeno · sloučeno do main | Poslední sloupec `First Item Record` označí `Yes` první řádek Item podle finálního řazení a `No` další výskyty. Zachovat původní řádky, hodnoty a formátování, rozšířit AutoFilter, neměnit detailní listy a upozornit na skryté další změny při filtrování `Yes`. | [PR #21](https://github.com/Andrea-banas/BOM_Split/pull/21) | 412 testů a 47 podtestů prošlo, `pip check` bez chyb. Syntetický report ověřen s filtrem `Yes`. |
| 1.08 | Aktualizace dokumentace | Dokončeno · sloučeno do main | Rozdělit českou dokumentaci mezi základní informace, uživatelský návod, integraci, přesnou revizní specifikaci, vývojová pravidla a roadmapu; ověřit popisy i příkazy proti implementaci. | [PR #22](https://github.com/Andrea-banas/BOM_Split/pull/22) | Sloučeno 10. 12. 2026. |
| 1.09 | Kompletní automatické a praktické testování | Dokončeno · sloučeno do main | Regresní sada, kontrola závislostí a scénáře se syntetickými daty pro oba režimy Splitu, COST, sourcing, revize, oprávnění, souběh, launcher a dlouhé cesty. | [PR #23](https://github.com/Andrea-banas/BOM_Split/pull/23) | 412 testů a 47 podtestů prošlo; `pip check` bez chyb. Ověřeny oba režimy včetně COST, Save all, Excel import a konflikty, audit, všech 12 revizních akcí, First Item Record, A00 → A01 → A02 s historií, portálové adaptéry, CSRF, izolace a souběh. Windows launcher a rozšířené cesty pokrývají cílené regresní testy; praktický Start → Stop → Start byl ověřen v úkolu 1.07. Reálný podnikový portál a cílový Linuxový filesystem nebyly v tomto prostředí dostupné. |
| 1.10 | Vydání v1.1.0 a úklid GitHubu | Dokončeno · vydáno | Vydat schválený stav `main` jako `v1.1.0`, zachovat `v1.0.0` a odstranit pouze bezpečně sloučené pracovní větve cyklu. | [GitHub Release v1.1.0](https://github.com/Andrea-banas/BOM_Split/releases/tag/v1.1.0) | Vydání založeno na čistém a synchronizovaném `main`; původní `v1.0.0` zůstává zachováno. |

## Poznámka k regresi pro úkol 1.09

- PR #19 po opravě výběru režimu obsahoval 384 testů. Novým případem je `test_switching_split_modes_preserves_group_assignments`. Počet 383 ve výsledku úplného běhu je počet úspěšných testů, který nezahrnoval jeden test s timeoutem. Před opravou výběru režimu měla sada 383 testů.
- `test_host_identity_prefix_template_theme_csrf_and_parallel_export` překročil 30sekundový limit při souběhu regresních běhů na stejném Windows stroji. Samostatně prošel a paralelní export trval 10,06 s. V 1.09 ověřit opakovatelnost a zaznamenat podmínky a dobu běhu.

## Závazná pravidla

- Pravidla BOM Splitu se nemění. Položky S-SA nadále vyžadují sourcing.
- Export chybějících sourcingových položek do Excelu se nebude implementovat.
- Import vlastního sourcingového Excelu nesmí automaticky přepisovat existující záznamy.
- Revize se porovnávají v celém původním BOMu včetně dokumentace. Přidání a odstranění dokumentace se sleduje.
- Ostatní parametry se porovnávají pouze u položek ponechaných po Splitu.
- Action obsahuje konkrétní typ změny: Add, Disable, Quantity change, Revision change, Description change, Type change, Sourcing change, Material type change, Unit Cost change.
- Jeden změněný parametr znamená jeden řádek reportu. Revizní události se neduplikují.
- Historie revizních listů se zachová. Historické údaje se neodvozují ze současné databáze.
- SQLite v2, audit, COST, zabezpečení a integrace do portálu se zachovají.
- Uživatelské rozhraní zůstává v angličtině.

## Schválené požadavky pro úkol 1.06

- Odstranit sloupce `Change type` a `Scope` z reportu.
- Přejmenovat sloupec `Revision` na `New Revision`.
- Zachovat konkrétní typ změny ve sloupci `Action`. Dokumentace má typy `Document revision change`, `Document add` a `Document disable`.
- Každý změněný parametr má v reportu vlastní řádek.
- Zachovat interní rozlišení **Full BOM** a **BOM Split**.
- Použít aktuální Oracle Revision z úplného BOMu, i když položka vypadla ze Splitu. U chybějící položky ponechat buňku prázdnou.
- Přesné pořadí sloupců, barvy a filtrování jsou v [technické specifikaci](../REVISION_SPEC.md#výstupy).
