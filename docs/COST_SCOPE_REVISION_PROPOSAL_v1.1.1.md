# Návrh zachování rozsahu oceňování při BOM Revision

Stav: **schválený návrh implementovaný v úkolu v1.1.1–1.07a**. Tento
dokument zachovává původní rozhodnutí a uvádí skutečné limity implementace.
Aktuální revizní pravidla jsou v [REVISION_SPEC.md](../REVISION_SPEC.md).

## Doporučené minimum

Nové Full BOM exporty obsahují jedinou verzovanou vlastní vlastnost XLSX
`BOMSplit.CostScope`. Hodnotou je řetězec s malým JSON manifestem:

```json
{
  "version": 1,
  "workflow": "full-bom",
  "cost_scope": "included_subtrees",
  "roots": ["SYN-ROOT-000001", "00000042"]
}
```

Manifest se ukládá jako standardní vlastnost dokumentu do
`docProps/custom.xml`. Nevyžaduje další list, sloupec, databázovou tabulku,
vedlejší soubor ani vazbu na konkrétní počítač. Item zůstane řetězcem
včetně počátečních nul. Identifikátor kořenů se normalizuje stejným pravidlem
jako výběr sestav. Seznam kořenů pochází z potvrzeného serverového výběru
ve skutečném pořadí TSV; vyřazené kořeny v něm nejsou.

Automatické testy ověřují vlastní export, COST i revize A00 → A01 → A02,
včetně ztráty metadat před zveřejněním. Porovnání XML všech listů a stylů
s neoznačeným skupinovým exportem kontroluje zachování viditelného obsahu.

## Rozhodnutí při revizi každého sešitu

| Stav metadat | Způsob oceňování |
|---|---|
| Manifest chybí | Dosavadní hledání cen v celém aktuálním TSV. Starší sešity a Split by groups zachovají chování. |
| Manifest má podporovanou verzi a souhlasí s BOMs | Ceny, jejich konflikty, měnu a cenovou jednotku hledat pouze v aktuálních zahrnutých podstromech. |
| Manifest je přítomný, ale poškozený, duplicitní, neúplný, neznámé verze nebo nesouhlasí s BOMs | Zastavit celou dávku s konkrétní diagnostikou. Nezvolit tiše globální oceňování. |

Žádné rozhodnutí nevychází ze suffixu `_FULL`, revize v názvu souboru,
počtu kořenů ani podle verze nainstalované aplikace. Přejmenování na jiný
jinak platný vstupní název nesmí politiku změnit. Skupinový export manifest
nevytváří. Sešity z dosavadních úkolů 1.05/1.06 bez manifestu zůstanou
historickými vstupy; jejich zpětné označení nelze automaticky odhadnout.

Manifest je údaj o formátu, nikoli potvrzení důvěryhodnosti obsahu.
Čtení využívá stávající ochrany ZIP/XML, limity rozbalení a zákaz DTD.
Manifest má limit 64 KiB v UTF-8, každá čtená XML část metadat či jejich
vazeb 256 KiB. Ověřují se právě čtyři definovaná pole, jejich typy, přesná
verze, neprázdné textové kořeny bez duplicit po normalizaci a shoda
seznamu včetně pořadí s kořeny `Level = 1` v historickém listu BOMs.
Duplicitní JSON klíče, opakovaná vlastnost či identifikátor vlastnosti,
neplatný XML typ hodnoty a neúplné, vnější či nejednoznačné OPC vazby se
odmítají před načtením sešitu do openpyxl. Chybná metadata nezapnou
historické oceňování. Stejné limity platí už při vytváření exportu.

## Výpočet a přenos do dalších revizí

1. Načtený `PreviousWorkbook` obsahuje explicitní `cost_scope`.
   Každý sešit smí mít jinou politiku i v jedné smíšené dávce.
2. Kořeny se vyhledají ve **stávajícím aktuálním TSV** prostřednictvím
   `select_assembly_groups`. Chybějící nebo nejednoznačný aktuální kořen
   nadále zastaví revizi. Původní čísla řádků ze starého TSV se nepřenášejí.
3. Pro označený sešit se předá do `export_cost_workbook` již dostupný
   `source_lines={oracle.path: frozenset(row.line_number ...)}` podle
   `selected.bom.rows`. Zahrnuje se celý vybraný podstrom před odstraněním
   dokumentace a sourcingovým splitem. Samotné filtrování podle Item
   nestačí: stejný Item může mít v jiném podstromu odlišnou cenu.
4. Pro sešit bez manifestu zůstává původní volání bez `source_lines`.
   Výpočet Total cost, pravidla prázdné/nulové ceny, množství, revizní
   události a historie se tím nemění.
5. Manifest se explicitně přenáší do A01, A02 i dalších revizí a porovnává
   s jejich BOMs. Pořadí kořenů se odvodí z nového BOMs. Kontrola probíhá
   po prvním zápisu, po COST i před konečným zveřejněním. Samostatný COST
   u označeného sešitu rovněž odvodí cenu jen ze zahrnutých podstromů;
   rozporný ručně předaný `source_lines` odmítne.
6. Celá dávka se zveřejní až po kontrole všech sešitů podle stávajících
   pravidel atomického exportu. Vstupy ani starší sešity se nemění.

Manifest se zapisuje do všech nově vytvořených
Full BOM exportů, i když uživatel nevyřadil žádnou sestavu. Rozsah má
zůstat stabilní i při přidání dalších kořenů do pozdějšího Oracle TSV.

## Hranice řešení a testy před nasazením

Vlastnost není digitální podpis. Úplné odstranění všech metadat nelze
spolehlivě odlišit od skutečně starého sešitu, má-li jeho původní chování
zůstat bez dalších podmínek. Název souboru tento problém neřeší. Minimální
návrh proto předpokládá zachování metadat při práci s novými exporty;
poškozený přítomný manifest zpracování zastaví. Pokud má aplikace odhalit
i jeho úplné odstranění nebo prokazovat původ dokumentu, je nutný další
požadavek na externí evidenci původu / důvěryhodný podpis. To není součást
tohoto minimálního návrhu a nesmí být předstíráno kontrolním hashem JSON.

Automatické ověření pokrývá následující syntetické scénáře:

- Nový označený Full BOM se stejným Item a konfliktní cenou mimo výběr;
  cena ani měna/jednotka mimo rozsah se neuplatní.
- Prázdná zahrnutá cena se nedoplní z vyřazeného podstromu; nula je platná.
- Starší sešit se suffixem `_FULL` bez manifestu nadále používá celý TSV;
  Split by groups zůstává stejný.
- Přejmenování označeného sešitu, přeskládání aktuálního TSV a počáteční
  nuly nemění politiku ani identitu kořenů.
- Smíšená dávka starých a nových sešitů používá rozsah po jednotlivých
  sešitech, nikoli jednotnou politiku pro celou dávku.
- Neplatný, nadlimitní, rozporný nebo neznámý manifest zastaví celou
  dávku před zveřejněním; nevytvoří se dílčí výstupy.
- A00 → A01 → A02 zachová politiku, všech osm základních listů, historii,
  názvy souborů, formát a přesné desetinné hodnoty. Zahrnout dlouhé cesty
  vstupních i výstupních XLSX přes 260 znaků.

## Praktické ověření Excel Save

Excel COM 16.0 zachoval manifesty o délce 87 a 1287 znaků (1 a 21 kořenů)
po běžném otevření a uložení; osm listů i textové počáteční nuly zůstaly.
Tento místní Excel při Save zároveň přidal vazby `webextensiontaskpanes`
a `webextension`. Existující ochrana revizí takto uložené sešity odmítá
jako `unsafe_workbook`; nebyla oslabena. Zachování metadat proto nelze
zaměňovat za podporu těchto dodatečných rozšíření Excelu.
Úplný protokol: [QA 1.07a](QA_v1.1.1_1.07a.md).

Následný úkol 1.08a doplnil přísně validovaný datový snímek právě tohoto
známého nenavázaného doplňku a kompatibilitu číselných zápisů i pasivního
historického formátování po Excel Save. Výše uvedená blokace popisuje
výchozí stav 1.07a. Aktuální pravidla jsou v
[REVISION_SPEC.md](../REVISION_SPEC.md); neznámé doplňky a aktivní obsah
zůstávají blokované a schéma CostScope se nemění.
