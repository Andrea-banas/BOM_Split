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
- Dosavadní přesné porovnání Unit Cost není v tomto úkolu změněno na
  numerickou kompatibilitu O/R. Doplňkový syntetický COM test ceny 2,507
  potvrdil, že po Excel Save může vykázat drobnou Unit Cost change pouze
  kvůli XML zápisu ceny. Obě revize přesto bezpečně vznikly; množství,
  nové ceny a Total Cost se tím nemění. Tato hranice je výslovně předaná,
  nikoli zakrytá obecnou tolerancí cen.
- Formát nemá nezávislou evidenci všech původně ponechaných výskytů;
  nelze slíbit detekci každého smazání řádku, které stále ponechá platnou
  jednoznačnou podposloupnost. Podrobnosti jsou v revizní specifikaci.
- Souhrnná diagnostika nebyla přepracována. PR zůstává otevřený,
  bez sloučení do main. V Gitu jsou jen kód, syntetické generátory/testy
  a dokumentace, nikoli sešity, databáze, uploady nebo firemní hodnoty.
