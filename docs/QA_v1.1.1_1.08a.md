# Ověření v1.1.1 – úkol 1.08a

Datum: 12. 12. 2026. Existující větev
`feature/v1.1.1-full-bom-exclusions`, [PR #24](https://github.com/Andrea-banas/BOM_Split/pull/24).
Výchozí commit: `326384994e139e5fa412a9ae7b904d19f9587589`.

## Změna chování

- Párování historických O/R připouští přesně vymezené numerické zápisy
  produkčního exportéru a Excelu. Není zavedena obecná tolerance ani
  zaokrouhlení výpočtů; původní hodnoty `Decimal` se zachovávají.
- Unit Cost se vynechává z identity výskytu, ale nezastupuje ostatní
  identifikační pole, pořadí ani kontrolu jednoznačnosti. Historický
  Sourcing a Material type lze změnit v listu Sourcing. Jeho neprázdná
  cena má přednost; náhradní cena se čte ze spárovaného BOMs_Split.
- Známý nenavázaný webový doplněk se odstraní jen z validovaného snímku
  v paměti. Původní XLSX se nepřepisuje. Neznámá definice/verze, properties,
  bindings, další části, vnější či zpětné vztahy a aktivní obsah blokují
  celou dávku před otevřením v openpyxl.
- Historie podporuje obsahově shodné téma a paletu po Excel Save,
  vymezené pasivní atributy xr:uid, x14ac:dyDescent a mc:Ignorable a
  zapnuté přímé formáty. Význam stylů, hodnoty, vzorce i cache se zachovají.
  Neznámé rozšíření, vypnuté aplikování formátů, změněné téma/paleta a
  jiný datumový systém zůstávají blokující.
- Schéma databáze, CostScope, názvy výstupů, osm základních listů,
  Total Cost ani mechanismus souhrnné diagnostiky se nemění.

Autoritativní pravidla a hranice párování jsou v
[REVISION_SPEC.md](../REVISION_SPEC.md).

## Cílené testy a závislosti

Podle místních instrukcí byl použit nezměněný správce `C:\BST\Run-Pytest.py`
s Pythonem existujícího `.venv` a z pracovního adresáře tohoto klonu:

```powershell
& '..\.venv\Scripts\python.exe' -B 'C:\BST\Run-Pytest.py' tests/test_revision_snapshot.py tests/test_revision_excel_compatibility.py -q
& '..\.venv\Scripts\python.exe' -B 'C:\BST\Run-Pytest.py' -q
& '..\.venv\Scripts\python.exe' -B -m pip check
```

- Závěrečné cílené ověření: **99 prošlo, 0 selhání**, 48,71 s.
- Kompletní regrese: **619 testů a 47 podtestů prošlo, 0 selhání**,
  247,58 s, exit code 0. Zahrnuje všech 520 dosavadních testů i 99 nových.
  Běh `C:\BST\re2m1atif` byl runnerem uklizen.
- `pip check`: `No broken requirements found.`, exit code 0.
- Úvodní dosavadní relevantní sada: 77 prošlo. První nové scénáře: 75
  prošlo. Před závěrečným cíleným během selhaly čtyři nové kontroly stylů
  kvůli porovnávání StyleProxy objektů; i rovnost takového objektu se
  sebou vrací False. Test byl opraven na obsah písem, výplní a okrajů.
  Selhání není zamlčeno ani obejito vynecháním testů.
- Testy zahrnují sousední binary64 a skutečné změny množství, přesné
  historické desetinné hodnoty, počáteční nuly, kolize přesnosti, ruční
  ceny a sourcing, nejednoznačné výskyty, poškozené pořadí/identifikátory,
  bezpečnost balíčku, smíšené dávky a vstupní/výstupní cesty přes 260 znaků.

## Skutečný desktopový Excel

Excel COM 16.0 byl dostupný. Samostatná skrytá instance otevřela syntetický
export, změnila cenu Sourcing!G3 na 7,25, nastavila její číselný formát a
tučné písmo a provedla běžný Save. Aplikace následně vytvořila A01. Excel
pak otevřel A01, změnil cenu na 8,5 a znovu uložil; aplikace vytvořila A02.
To je skutečné otevření/editace/Save v Excelu přes COM, nikoli lidský klikací
test ani náhrada uložením přes openpyxl.

V historickém Revision_A01 byl navíc přímo Excelem uložen samostatný
vzorec `SUM(K2:K2)` v Q4, formát 0.0000, kurzíva, šířka Q a výška řádku 4.
Po A02 bylo porovnáno a zachováno:

- hodnoty a datové typy všech buněk historie;
- písma, výplně, okraje, zarovnání, ochrana a číselné formáty;
- zamrazení, filtr, upravená šířka a výška;
- text vzorce i jeho uložený numerický výsledek 2,5;
- oba revizní listy, CostScope a původní vstupní XLSX, TSV a syntetická SQLite.

Excel při každém Save přidal identifikovaný tříčástový doplněk. Výstupní
revize ho neobsahují. Nedošlo k falešné Quantity change. Předchozí pokusy
odhalily a postupně doplnily validaci nulové šířky skrytého panelu,
serializace tématu/palety, pasivních revizních atributů a apply*="1" stylů.
Závěrečný běh tyto kontroly skutečně splnil; ochrany nebyly vypnuté.

Vlastní Excel procesy byly ověřeny a ukončeny. Každý syntetický běh měl
vlastní podadresář přímo v C:\BST a úklid ve finally, také při neúspěšných
pokusech. Závěrečný běh `C:\BST\r108a-tdwnw40v` byl odstraněn. Skutečné
firemní uploady, databáze a místní konfigurace nebyly součástí ověření.

## Zbývající hranice

- Podporovaná je jen přesná známá definice doplňku a prázdné datové vazby.
  Jiná verze nebo doplněk vyžaduje samostatné bezpečnostní posouzení.
- Falešná Unit Cost change po Save ceny 2,507, původně doložená v commitu
  58ea097, je opravena níže uvedenou korekcí po Code Review. Rozlišitelné
  změny a textové přesné ceny se nadále porovnávají bez obecné tolerance.
- Formát nemá nezávislou evidenci všech původně ponechaných výskytů;
  nelze slíbit detekci každého smazání řádku, které stále ponechá platnou
  jednoznačnou podposloupnost. Podrobnosti jsou v revizní specifikaci.
- Souhrnná diagnostika nebyla přepracována. PR zůstává otevřený,
  bez sloučení do main. V Gitu jsou jen kód, syntetické generátory/testy
  a dokumentace, nikoli sešity, databáze, uploady nebo firemní hodnoty.

## Korekce po Code Review commitu 58ea097

Opraveny jsou pouze dva požadované body. Nevznikl další klon, prostředí,
databázové schéma, exportní formát ani nový dokument QA.

### Párování opakovaných výskytů

Candidate cache sdílí existující seřazené indexové seznamy podle identity,
O/R a jejich datových typů. Nevytváří sloučený seznam pro každý řádek.
Nejlevější/nejpravější přiřazení používá binární hledání přímo v nejvýše
čtyřech seznamech; kontrola jednoznačnosti a původního pořadí se nemění.
Paměť nemá původní kvadratickou složku pro n shodných výskytů.

Regresní test s 3000 opakovanými řádky kontroluje sdílené seznamy a odmítne
nejednoznačnost po odstranění jednoho výskytu. Další test brání zaměnění
textové a numerické buňky v cache. Samostatná syntetická diagnostika pro
1000 a 4000 výskytů použila v obou případech jen dva seznamy, obsahující
1001 a 4001 indexů; orientační časy s tracemalloc byly 0,054 a 0,2124 s.
Nejde o časový limit testu závislý na vytížení stroje.

### Unit Cost po Excel Save

Původ numerické buňky se přenáší interně ze Sourcing nebo náhradní ceny
BOMs_Split. Porovnání přijme pouze přesnou shodu nebo konkrétní 16/17místné
zápisy téhož binary64 aktuální ceny. U textové buňky zůstává přesná shoda.
Nevznikla obecná tolerance, zaokrouhlení na 15 číslic ani změna hodnot
používaných ve výpočtech. Obě množiny známých cen musí odpovídat celé;
skutečný konflikt se nadále odmítne.

Testy pokrývají cenu 2,507, 0,1, 76,84941, nulu, malá čísla, oba zápisy,
sousední binary64, rozlišitelné změny z Oracle i ruční editace, přesný
text, zachování vícemístných Decimal, náhradní cenu a konfliktní výskyty.

### Výsledky a skutečný Excel

Obě opravy byly dokončeny před spuštěním kompletní regrese:

- Cílená sada: **114 prošlo, 0 selhání**, 36,10 s.
- Kompletní sada: **641 testů a 47 podtestů prošlo, 0 selhání**,
  179,81 s, exit code 0; všech 619 dosavadních testů a 22 nových.
- `pip check`: `No broken requirements found.`
- Excel COM 16.0 znovu uložil cenu kořene 2,507 beze změny. Falešná
  cenová událost nevznikla v A01 ani A02. Současné skutečné ruční změny
  jiné ceny na 7,25 a 8,5 se správně zaznamenaly.
- A00 → A01 → A02 zachoval historii, formátování, rozměry, vzorec,
  jeho uložený výsledek, CostScope a nezměněné syntetické vstupy/SQLite.
  Známý doplněk ve výsledných sešitech není. Při těchto korekcích nebyl
  neúspěšný test ani vynechaný regresní scénář.

Stejný místní runner jako výše; cílený výběr byl
`tests/test_revision_excel_compatibility.py tests/test_revision_parameters.py tests/test_revision_input.py`.
Logy jsou uloženy mimo Git v existujícím schváleném adresáři:

```text
%LOCALAPPDATA%\BOM_Split\manual-v1.1.1-3263849\diagnostics\
  review-108a-targeted.log
  review-108a-full.log
  review-108a-excel.log
  review-108a-performance.json
  review-108a-runtime-verification.json
```

Vlastní dočasné adresáře `C:\BST\rj2huw8g2`, `C:\BST\rxlsv09kt` a
`C:\BST\r108a-cn9o2_it` byly uklizeny; vlastní Excel byl ukončen.
Skutečná databáze nebyla použita pro automatické testy. Pro ruční aplikaci
se používá pouze čtení existující reálné databáze; kontrola předání ověřuje
cestu pracovní kopie, commit a otisk kódu, režim ro, zakázané editace,
HTTP dostupnost a nezměněný hash databáze. Provozní konfigurace, záznam
instance a aplikační logy zůstávají v existujícím runtime mimo Git.

Přesnost, kterou historický XLSX již předtím nevratně ztratil, nelze
rekonstruovat. Kompatibilita číselných zápisů nepředstírá obnovení takových
dat. Další hranice známého doplňku a evidence odstraněných řádků výše
zůstávají beze změny.
