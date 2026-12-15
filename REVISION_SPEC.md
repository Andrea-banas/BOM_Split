# BOM Revision – pravidla porovnávání

Tento dokument popisuje aktuální revizní logiku. Postup uživatele je v
[USER_GUIDE.md](USER_GUIDE.md); limity uploadů, provoz a ukládání jsou v
[INTEGRATION.md](INTEGRATION.md).

## Vstupní dávka a podporované soubory

Dávka obsahuje právě jeden aktuální Oracle TSV a jeden nebo více předchozích
sešitů BOM Split ve formátu XLSX. Každý sešit se zpracuje samostatně podle
svých kořenových sestav. Stejný aktuální TSV platí pro celou dávku. Aplikace
zdrojové soubory ani sourcingovou databázi při generování nemění.

Nové Full BOM exporty od úkolu v1.1.1–1.07a obsahují vlastnost dokumentu
`BOMSplit.CostScope`, i když nebyla vyřazena žádná sestava. Její JSON
manifest v1 určuje `workflow=full-bom`, `cost_scope=included_subtrees`
a neprázdný seznam textových `roots`. Kořeny a jejich pořadí musí přesně
odpovídat normalizovaným kořenům Level 1 v historickém listu `BOMs`.
Manifest smí mít nejvýše 64 KiB v UTF-8; čtené XML části metadat a jejich
vazeb mají limit 256 KiB. Neplatný JSON/XML, duplicity, rozporné nebo vnější
OPC vazby, neznámá verze a neshoda kořenů zastaví celou dávku s diagnostikou.

U označeného sešitu revize hledá Unit Cost, její konflikty, měnu i cenovou
jednotku pouze v příslušných podstromech aktuálního TSV, před odstraněním
dokumentace a sourcingovým splitem. Používá fyzické řádky nového TSV,
nikoli staré pozice ani pouze Item. Prázdná zahrnutá cena se nedoplní
z jiného podstromu; nula je platná. Total cost a rozsah množství se nemění.
Metadata se zachovávají v A01, A02 i dalších revizích; při změně pořadí
aktuálních kořenů se pořadí manifestu přizpůsobí novému listu `BOMs`.

Sešity bez vlastnosti, včetně starších Full BOM a Split by groups,
zachovají hledání cen v celém aktuálním TSV. Smíšená dávka používá politiku
po jednotlivých sešitech. Název souboru nerozhoduje. Dřívější neoznačené
exporty se automaticky nepřeklasifikují. Metadata nejsou podpis a jejich
úplné odstranění nelze bez další evidence původu odlišit od starého sešitu.
Podrobnosti jsou v [popisu CostScope](docs/COST_SCOPE_REVISION_PROPOSAL_v1.1.1.md).

Aktuální TSV je tab-separated Oracle export v podporovaném kódování UTF-8
nebo UTF-16. Má nejméně sloupce A–R se záhlavími `Level`, `Item`,
`Description`, `Type`, `Quantity` a `Extended Quantity` na stejných
pozicích jako v exportu. Dále obsahuje právě jeden sloupec `Unit Cost`
mimo sloupec Item, právě jeden pojmenovaný sloupec `Revision` a právě jeden
pojmenovaný sloupec `Item Seq`. `Level` musí být nezáporné celé číslo;
množství a neprázdné ceny musí být konečná desetinná čísla. Pro každou
sestavu musí existovat právě jeden kořen `Level = 1`.

Předchozí sešit má bezpečný název ve tvaru
`<ProjectID>_FULL_BOM_SPLIT_rev.C00.xlsx`,
`<ProjectID>_BOM_SPLIT_<sestavy>_rev.C00.xlsx` nebo ve starším tvaru
`BOM_Sourcing_Split_<základ>_rev.A00.xlsx`. Písmeno a dvouciferné číslo
označují revizi sešitu. Nové exporty ukládají do vlastní vlastnosti
`BOMSplit.Project` identitu projektu, revizi sešitu, Oracle revizi, režim
exportu a zahrnuté kořeny. Aplikace ověří jejich shodu se sešitem i projektem
aktuálního TSV. Při další revizi zvýší revizi sešitu o jeden krok a
Oracle revizi převezme z názvu aktuálního TSV, například
`<ProjectID>_D07_fullBOM.tsv`, nebo z ručně potvrzených projektových údajů
v **BOM Revision**. Starší sešity bez projektových metadat
nadále používají původní postup.

Přípona stažené kopie, například ` (15)` před `.xlsx`,
je přípustná a do výstupního názvu se nepřenáší. Sešit musí obsahovat všech
osm základních listů; jejich pořadí ve vstupu není podmínkou:

```text
Buy America
Assembly in America
Noble part
Buy Secheron USA
Assemble + Buy Secheron
Sourcing
BOMs
BOMs_Split
```

Listy `BOMs` a `BOMs_Split` musí mít odpovídající záhlaví a sloupce A–R
potřebné pro porovnání, včetně `Revision` a `Item Seq`. V jejich datových
buňkách jsou povolené pouze pevné hodnoty, nikoli vzorce. List `Sourcing`
podporuje původní sloupce A–F nebo exportní A–H včetně `Unit Cost` a
`Total Cost`; ve formátu A–H smí být vzorec pouze v H (`Total Cost`), zatímco
sloupce A–G musí obsahovat pevné hodnoty. Revizní listy
`Revision_<písmeno><NN>` se zachovají. Nepodporované objekty, externí odkazy
nebo nebezpečný obsah archivu dávku zastaví.

### Identita Item v XLSX

Item se páruje jako text včetně počátečních nul. Například `9150006125`
a `09150006125` označují různé položky. Numerický Item je přípustný jako
nezáporná celočíselná hodnota s nejvýše 15 číslicemi a jednoduchou maskou
ze 2 až 255 nul, která pokryje všechny číslice hodnoty. Maska `000000`
změní zobrazení hodnoty `7` na identifikátor `000007`. Limit se vztahuje
na hodnotu v buňce včetně jejích koncových nul. Úvodní nuly z masky se do
něj nepočítají.

Formát `General`, samotné `0`, krátká či složená maska a hodnota s více než
15 číslicemi blokují zpracování. Stejné pravidlo platí v historických
listech `BOMs`, `BOMs_Split` a `Sourcing`, při sourcingovém importu z XLSX
a při čtení Item pro COST. Revize skončí před párováním, import před
zápisem dávky a COST před oceněním. Diagnostika uvádí soubor, list,
buňku, důvod a nápravu. Zadejte přesný Item z původního zdroje znovu jako
text. Samotná změna formátu na text ztracené číslice neobnoví.

Při čtení přesných hodnot z XML musí každá souřadnice označovat jedinou
buňku ve správném řádku. Opakované nebo neuspořádané řádky, duplicitní
adresy buněk a adresy mimo jejich řádek zastaví sourcingový import i
diagnostiku a export COST.

### Běžné uložení a povolené ruční úpravy v Excelu

Párování ponechaných výskytů připouští pro O/R přesný původní zápis,
15místnou projekci produkčního exportéru a konkrétní 16/17místné zápisy
stejného binary64 po uložení v Excelu. Poslední možnost platí jen pro
numerické buňky, nikoli libovolný text připomínající číslo. Nejde o
interval ani obecnou toleranci. Výpočty dál používají původní `Decimal`
z `BOMs`; při párování se nezaokrouhlují data pro výpočet. Item, Item Seq,
Revision a ostatní identifikační pole se na čísla nepřevádějí.

V historickém listu `Sourcing` lze upravit Unit Cost, Sourcing, Material
type a formátování. Upravené hodnoty představují historický základ pro
porovnání; nové hodnoty nadále pocházejí z aktuálního Oracle a SQLite.
Nejde o zápis do databáze ani o trvalé cenové přepsání dalších exportů.
Neprázdná Unit Cost ze `Sourcing` má přednost. Pokud není dostupná,
náhradní cena se čte z jednoznačně spárovaného řádku `BOMs_Split`.
Pevnou konečnou cenu lze upravit i tam; nesmí však sloužit k rozlišení
jinak shodných výskytů. Neplatná cena nebo nejednoznačné přiřazení dávku
zastaví. Nula zůstává platná cena, prázdná náhradní cena zůstává neznámá.

Porovnání Unit Cost rozlišuje numerickou a textovou historickou buňku.
U numerické připouští kromě přesné shody jen konkrétní 16/17místné zápisy
stejného binary64 aktuální ceny, vznikající při Excel Save. Nezaokrouhluje
ceny na 15 číslic, nepoužívá interval/toleranci ani nezaměňuje nenulovou
cenu za nulu. Sousední rozlišitelná binary64 i přesně zadaný odlišný text
zůstávají změnou. Při více hodnotách musí odpovídat obě celé množiny;
nezamaskuje se tak skutečný konflikt. Původní i nové hodnoty Decimal,
cenové výpočty a dosavadní pravidla pro prázdnou cenu zůstávají zachované.

Pořadí, hierarchie, ostatní původní pole a množství nadále omezují párování.
Přidaný, přesunutý nebo změněný řádek, který nemá jednoznačný protějšek,
se nepřiřazuje odhadem. Dosavadní formát ale ukládá jen ponechanou
podposloupnost, nikoli nezávislý podepsaný seznam všech jejích výskytů.
Samotné odstranění řádku, po němž stále zbývá jednoznačná přípustná
podposloupnost, nelze obecně prokázat. Řádky proto ručně nemažte; úplná
detekce takové manipulace by vyžadovala další evidenci původního splitu.

Při revizi se před načtením dat ověřuje celý archiv a jeho vztahy. Pouze
přesně identifikovaný interní doplněk z lokální diagnostiky lze odstranit
z datového snímku v paměti. Kontrola zahrnuje otisk celé definice reference
včetně verze, přesné části a typy, uzavřený graf vztahů, limity 16 KiB
obou XML částí doplňku a prázdné properties, bindings, alternateReferences
a snapshot. Nesmí existovat vazba z listů či jiných částí na doplněk.
Odstraní se jeho tři části, dva vztahy a dvě deklarace ContentType;
ostatní části včetně CostScope a historie zůstávají obsahově zachované.
Vstup se nemění, doplněk se nespouští ani nestahuje. Neznámý doplněk,
verze či neprázdná datová vazba, externí vztahy, VBA, ActiveX a OLE nadále
zastaví celou dávku. Nejde o obecné povolení webových rozšíření.

U historických listů se připouští pouze shodné téma s jinou serializací XML,
shodná výchozí paleta uložená jinou reprezentací a přesně vymezené pasivní
atributy Excelu `xr:uid`, `x14ac:dyDescent` a `mc:Ignorable`. Jejich hodnoty
se validují; používané atributy se zachovají s platnými namespace deklaracemi.
Zapnuté přímé formáty applyFont/Fill/Border/NumberFormat se přenesou;
jejich vypnutí, neznámé atributy, objekty, změna barev/písem nebo datumového
systému zůstávají blokující. Podporované historické vzorce a cache se
zachovávají podle dosavadních pravidel.

Číselná část revize se zvýší o jedna, písmeno zůstane stejné:
`A00 → A01`, `C09 → C10`, `A98 → A99`. Vstup s revizí `99`, kolize cílového
názvu nebo již existující list pro následující revizi dávku zastaví.

## Dvě nezávislé oblasti porovnání

### Úplný Oracle BOM

Oracle Revision se porovnává v úplném historickém listu `BOMs` s aktuálním
Oracle TSV před filtrováním a rozdělením kusovníku. Vyhodnocení probíhá
samostatně pro každý odpovídající kořen a každý normalizovaný Item.
V rámci kořene musí mít všechny výskyty Item jednu jednoznačnou hodnotu
Oracle Revision; více různých hodnot je blokující chyba. Přechod mezi
prázdnou a neprázdnou revizí je změna.

Dokumentace typu `S-Drawing-Doc` se sleduje i mimo zachované položky Splitu.
Přidání nebo odebrání dokumentu vytváří samostatnou událost. Při odpovídající
změně přítomnosti se nevytváří duplicitní běžná událost `Add` nebo `Disable`.

### Ponechané položky BOM Split

Další změny se porovnávají pouze u položek skutečně ponechaných v
`BOMs_Split`, odděleně podle vstupního sešitu, kořene Assembly a
normalizovaného Item. Přítomnost položky se určuje podle výskytů, ne podle
množství; položka s nulovým množstvím proto zůstává přítomná.

`Extended Quantity` z fyzického sloupce R se přesně sečte za všechny výskyty
daného Item v daném kořeni. Změna součtu vytváří jednu událost `Quantity
change`. Přesun Item mezi dvěma kořeny se vykáže jako samostatné `Disable`
a `Add`.

Description a Type pocházejí z odpovídajících řádků Oracle. Historické
Sourcing a Material type se berou z historického listu `Sourcing`; nové
hodnoty z jediného aktuálního snímku sourcingové SQLite v3. Unit Cost se
porovnává podle dostupných historických údajů a aktuální ceny z Oracle TSV.
Nula je platná cena. Pokud některá strana cenu nemá, cenová změna se
nepotvrdí.

U opakovaných výskytů se pro každý parametr porovnají množiny známých hodnot.
Stejné množiny znamenají beze změny. Rozdílné jednočlenné množiny vytvoří
jednu událost. Pokud se hodnoty liší a nelze je jednoznačně spárovat,
validace uvede hodnoty a řádky a zastaví celou dávku. Chybějící historická
hodnota sama o sobě změnu nepotvrzuje.

## Dvanáct typů změn

| Oblast | `Action` | Význam |
|---|---|---|
| BOM Split | `Add` | Item nově přítomný v ponechaném Splitu; `Old Qty` je 0. |
| BOM Split | `Disable` | Item již není v ponechaném Splitu; `New Qty` je 0. |
| BOM Split | `Quantity change` | Změnil se součet Extended Quantity za kořen a Item. |
| BOM Split | `Description change` | Změnil se jednoznačně porovnatelný Oracle Description. |
| BOM Split | `Type change` | Změnil se jednoznačně porovnatelný Oracle Type. |
| BOM Split | `Sourcing change` | Změnil se jednoznačně porovnatelný Sourcing. |
| BOM Split | `Material type change` | Změnil se jednoznačně porovnatelný Material type. |
| BOM Split | `Unit Cost change` | Změnila se dostupná, platná Unit Cost. |
| Úplný BOM | `Revision change` | Změnila se Oracle Revision položky. |
| Úplný BOM | `Document revision change` | Změnila se Oracle Revision dokumentace. |
| Úplný BOM | `Document add` | Dokumentace přibyla v úplném Oracle BOMu. |
| Úplný BOM | `Document disable` | Dokumentace zmizela z úplného Oracle BOMu. |

Každý potvrzený parametr má vlastní řádek; změny různých kořenů nebo vstupních
sešitů se neslučují. Akce pro Oracle Revision a dokumentaci vycházejí z
úplného BOMu, ostatní parametry pouze z ponechaných výskytů BOM Splitu.

## Výstupy

Každý vstupní sešit vytvoří novou revizi. Výstup má osm základních listů
v kanonickém pořadí uvedeném výše, za nimi zachované podporované historické
listy a nakonec jeden nový detailní list `Revision_<nová revize>`. Jeho
15 sloupců jsou:

```text
Assembly | Sourcing | Action | Item | Description | New Revision | Type | Item Seq | Quantity | Extended Quantity | Unit Cost | Old Qty | New Qty | Old value | New value
```

Společný `Revision_Report.xlsx` obsahuje jediný list `Revision Report`
a tyto sloupce:

```text
Assembly | Sourcing | Action | Item | Description | New Revision | Old Qty | New Qty | Old value | New value | First Item Record
```

V obou reportech je záhlaví anglicky, první řádek je zamražený a AutoFilter
pokrývá všechny sloupce. Řádky se řadí podle Assembly; události `Unit Cost
change` jsou v rámci Assembly za ostatními změnami. `Item` a `Assembly`
zůstávají textem včetně počátečních nul. Známá množství a ceny jsou číselné
buňky. `Add` a `Document add` mají zelený text, `Disable` a
`Document disable` červený a `Quantity change` tmavě oranžový. Změněná
`New Revision` je červená a tučná.

### First Item Record

Pouze společný report má poslední sloupec `First Item Record`. `Yes` je
první řádek daného normalizovaného Item v konečném, celém reportu; všechny
další jeho řádky mají `No`, i když pocházejí z jiné Assembly nebo sešitu.
Hodnota se přiřazuje až po konečném seřazení.

Filtr na `Yes` ponechá jeden řádek pro každý normalizovaný Item v reportu,
ale další řádky stejného Item mají `No` a filtrování je skryje. Tyto řádky
mohou obsahovat další změny téhož Item, včetně jiných typů změn; `Yes` tedy
neznamená, že jsou zobrazeny všechny jeho změny. Při úplné kontrole zahrňte
také `No`. Detailní listy jednotlivých sešitů tento sloupec nemají. Přidání
sloupce nemění žádné původní řádky ani nevytváří další list.

## Konzistence dávky a historie

Celá dávka se nejprve ověří a připraví v soukromé pracovní složce. Výstupy
se zveřejní společně; chyba jednoho sešitu nezpřístupní částečný výsledek.
Vstupní sešity, Oracle TSV a SQLite zůstávají nezměněné. Při nulovém počtu
změn vznikne aktualizovaný sešit s novým revizním listem obsahujícím
`No changes detected` a společný report se záhlavím a filtrem.

Historické revizní listy se zachovávají včetně hodnot, formátování, vzorců
a podporovaných nastavení. U vzorců se nepřepočítávají externí zdroje ani
odkazy na nově vytvořené základní listy. Nepodporované vzorce, objekty,
motivy, externí vztahy nebo aktivní obsah mohou dávku zastavit, aby se
historie nepřenesla ztrátově. Provozní limity vstupů a podmínky úložiště
jsou v [INTEGRATION.md](INTEGRATION.md).
