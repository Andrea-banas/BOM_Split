# Návrh zachování rozsahu oceňování při BOM Revision

Stav: **pouze technický návrh pro v1.1.1–1.07, bez implementace revizní
logiky nebo metadat ve výstupních sešitech**. Aktuální omezení popisuje
[REVISION_SPEC.md](../REVISION_SPEC.md).

## Doporučené minimum

Nové Full BOM exporty označit jedinou verzovanou vlastní vlastností XLSX
`BOMSplit.CostScope`. Hodnota bude řetězec s malým JSON manifestem:

```json
{
  "version": 1,
  "workflow": "full-bom",
  "cost_scope": "included_subtrees",
  "roots": ["SYN-ROOT-000001", "00000042"]
}
```

Manifest se uloží jako standardní vlastnost dokumentu do
`docProps/custom.xml`. Nevyžaduje další list, sloupec, databázovou tabulku,
vedlejší soubor ani vazbu na konkrétní počítač. Item zůstane řetězcem
včetně počátečních nul. Identifikátor kořenů se normalizuje stejným pravidlem
jako výběr sestav. Seznam kořenů pochází z potvrzeného serverového výběru
ve skutečném pořadí TSV; vyřazené kořeny v něm nejsou.

Na openpyxl 3.1.5 byl ověřen zápis a opětovné načtení takové vlastnosti
na syntetickém sešitu pouze v paměti. Sešit nadále obsahoval osm listů.
Tento pokus neověřuje přenos metadat dosud neupravenou BOM Revision.

## Rozhodnutí při revizi každého sešitu

| Stav metadat | Budoucí způsob oceňování |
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
Budoucí čtení musí využít stávající ochrany ZIP/XML, limity rozbalení a
zákaz DTD. Navíc omezit velikost manifestu (například 64 KiB), ověřit typ
každého pole, přesnou podporovanou verzi, neprázdné textové kořeny bez
duplicit po normalizaci a přesnou shodu seznamu s kořeny `Level = 1`
v historickém listu BOMs. Duplicitní JSON klíče a opakovanou vlastnost
odmítnout. Zachovat stávající validaci všech ostatních částí sešitu.

## Výpočet a přenos do dalších revizí

1. Přidat explicitní politiku oceňování do načteného `PreviousWorkbook`.
   Každý sešit smí mít jinou politiku i v jedné smíšené dávce.
2. Kořeny vyhledat ve **stávajícím aktuálním TSV** prostřednictvím
   `select_assembly_groups`. Chybějící nebo nejednoznačný aktuální kořen
   nadále zastaví revizi. Původní čísla řádků ze starého TSV se nepřenášejí.
3. Pro označený sešit předat do `export_cost_workbook` již dostupný
   `source_lines={oracle.path: frozenset(row.line_number ...)}` podle
   `selected.bom.rows`. Zahrnout celý vybraný podstrom před odstraněním
   dokumentace a sourcingovým splitem. Samotné filtrování podle Item
   nestačí: stejný Item může mít v jiném podstromu odlišnou cenu.
4. Pro sešit bez manifestu zachovat dnešní volání bez `source_lines`.
   Výpočet Total cost, pravidla prázdné/nulové ceny, množství, revizní
   události a historie se tím nemění.
5. Manifest explicitně přenést do A01, A02 i dalších revizí a znovu
   porovnat s jejich BOMs. Současná revize vytváří nový základní sešit;
   pouhé načtení vlastnosti při vstupu proto její zachování nezajistí.
   Ověřit manifest také po COST a konečném zápisu XLSX.
6. Celou dávku zveřejnit až po kontrole všech sešitů podle stávajících
   pravidel atomického exportu. Vstupy ani starší sešity neměnit.

Po budoucím nasazení se manifest musí zapisovat do všech nově vytvořených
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

Budoucí implementaci ověřit zejména těmito syntetickými scénáři:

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
