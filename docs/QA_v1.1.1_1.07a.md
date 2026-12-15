# Ověření v1.1.1 – úkol 1.07a

Datum: 12. 12. 2026. Existující větev
`feature/v1.1.1-full-bom-exclusions`, [PR #24](https://github.com/Andrea-banas/BOM_Split/pull/24).
Výchozí stav: `5b629fc9ddbe298a764350bb36b58010d536e2ed`.

## Implementace

- Modul `app/core/cost_scope.py` zavádí jedinou vlastní vlastnost XLSX
  `BOMSplit.CostScope`. Manifest v1 obsahuje politiku a textové kořeny.
  Vytváří se u všech nových Full BOM exportů, včetně výběru všech sestav.
- Revize vyhodnocuje politiku po jednotlivých sešitech. U označených
  sešitů používá původní řádky zahrnutých podstromů aktuálního TSV pro
  cenu, její konflikty, měnu a cenovou jednotku. Při změně pořadí kořenů
  se manifest přizpůsobí novému BOMs; stará čísla řádků se nepřenášejí.
- Neoznačené sešity a skupiny zachovávají globální hledání cen. Název
  souboru se pro volbu politiky nepoužívá.
- Metadata se kontrolují před openpyxl, po vlastním exportu, po COST a
  před zveřejněním revize. Ztráta značky během zpracování je chyba,
  nikoli důvod přejít na starou politiku. Samostatný COST označených
  sešitů respektuje stejný rozsah a odmítá rozporný ruční override.
- JSON má limit 64 KiB v UTF-8, čtené XML části metadat/vazeb 256 KiB.
  Ověřují se typy, přesná verze a pole, duplicity, Unicode, XML typ
  hodnoty, PID, OPC vazby a shoda kořenů i pořadí s BOMs. Neplatný
  přítomný manifest zastaví celou dávku s diagnostikou daného sešitu.
- Databázové schéma, výpočet Total cost, osm základních listů, jejich
  viditelný obsah, formát a pojmenování se nemění. Test porovnává také
  XML všech listů a stylů proti stejnému neoznačenému skupinovému exportu.

## Automatické testy

Příkaz z kořene prověřovaného klonu používá již existující virtuální
prostředí a nezměněný oficiální projektový runner:

```powershell
& '..\.venv\Scripts\python.exe' -B scripts\run_tests.py -q
& '..\.venv\Scripts\python.exe' -B -m pip check
```

- Kompletní regrese: **520 testů a 47 podtestů prošlo, 0 selhání**,
  199,72 s, exit code 0. Zahrnuje 75 nových testů nad předchozí sadou
  445 testů. Žádné testy nebyly přeskočené. Podadresář
  `C:\BST\rabgdxcc9` byl oficiálním runnerem uklizen.
- `pip check`: `No broken requirements found.`, exit code 0.
- První cílený běh: 123 prošlo, 2 selhání v novém porovnávání objektů
  ColumnDimension z různých sešitů. Test byl opraven na porovnání
  skutečně uložených vlastností a XML. Během úpravy vznikla a byla
  opravena jedna chyba odsazení při sběru testů.
- Následující integrační běh: 21 testů prošlo, 0 selhání, 31,99 s.
- Přidány testy JSON a OOXML manifestu, A00 → A01 → A02, prázdných a
  nulových cen, konfliktů uvnitř/vně výběru, přejmenování a změny pořadí
  aktuálních kořenů, smíšené dávky s globálním oceňováním, více chyb
  současně, ztráty značky, odmítnutí nadlimitního exportu a zachování
  původní ochrany proti webovým rozšířením Excelu.
- Dlouhé názvy Item a vstupní/výstupní XLSX s cestami přes 260 znaků
  zůstávají zachované; soukromé cesty používají ve Windows prefix `\\?\`.
- Všechna data jsou syntetická. Testy používají vlastní podadresáře
  C:\BST a ověřují nezměněné vstupy i SQLite. Runnery nebyly měněny.

## Skutečné otevření a uložení v Excelu

Excel COM byl dostupný, verze 16.0. Samostatný skrytý a ověřený vlastní
proces otevřel a běžným Save uložil kopie dvou syntetických exportů:

| Případ | Kořenů | Délka JSON | Manifest po Save | Item 000007 jako text | Základních listů |
|---|---:|---:|---|---|---:|
| Krátký manifest | 1 | 87 znaků | Zachován | Zachován | 8 |
| Delší manifest | 21 | 1287 znaků | Zachován | Zachován | 8 |

Při pokusu o následnou revizi tento místní Excel vložil do uložených
sešitů vazby `webextensiontaskpanes` a `webextension`. Stávající kontrola
v `revision_history.py` je odmítla kódem `unsafe_workbook` a žádný výstup
revize nezveřejnila. Nejde o ztrátu manifestu: ten byl po uložení u obou
souborů přečten a porovnán s původním. Ochrana nebyla oslabena a nastavení
doplňků uživatelova Excelu se neměnilo. První kontrolní skripty skončily
na této blokaci; závěrečná kontrola výslovně oddělila zachování metadat
od přijetí celého balíčku k revizi.

Toto je **zbývající provozní omezení místního Excel Save**. Procházející
automatické scénáře A00 → A01 → A02 pracují s původními sešity vytvořenými
aplikací, bez dodatečně vložených webových rozšíření. Podpora těchto
rozšíření není součástí tohoto úkolu.

Ověřený vlastní Excel proces byl ukončen a dočasné běhy byly uklizeny.
Lokální JSON záznam kontroly byl předán samostatně mimo Git; syntetické
XLSX po ověření nebyly ponechány v projektu ani commitnuty.

## Zbývající hranice formátu

Manifest není podpis. Pokud někdo odstraní celou vlastnost, nelze soubor
bez další evidence původu odlišit od skutečně starého sešitu. Podle
schváleného návrhu pak platí historická politika; přítomná poškozená či
neznámá značka se nikdy neignoruje. Starší neoznačené Full BOM výstupy
se automaticky nepřeklasifikují a pro novou politiku se musí znovu vytvořit.

Aktuální pravidla: [REVISION_SPEC.md](../REVISION_SPEC.md).
Schválený popis implementace: [CostScope](COST_SCOPE_REVISION_PROPOSAL_v1.1.1.md).
