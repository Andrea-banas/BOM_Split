# Uživatelský návod BOM Split

Tento návod popisuje viditelné pracovní postupy. Přesná pravidla revizního
porovnání jsou v [REVISION_SPEC.md](REVISION_SPEC.md); nasazení a správu
databáze řeší [INTEGRATION.md](INTEGRATION.md).

## Spuštění a ukončení

Na novém počítači nejprve připravte checkout a `.venv` podle
[README.md](README.md), ověřte dostupnost existující SQLite v2 podle
[INTEGRATION.md](INTEGRATION.md#windows-launcher) a v PowerShellu vytvořte
jeden zástupce na ploše. V příkazu nahraďte `C:\Projects\BOM_Split`
skutečnou cestou k checkoutu:

```powershell
$project = (Resolve-Path -LiteralPath 'C:\Projects\BOM_Split').Path
$launcher = Join-Path $project 'scripts\windows_console_launcher.ps1'
$python = Join-Path $project '.venv\Scripts\python.exe'
$desktop = [Environment]::GetFolderPath('Desktop')
$shortcutPath = Join-Path $desktop 'BOM Split.lnk'
$powerShell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) { throw "Launcher not found: $launcher" }
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw "Python environment not found: $python" }
if (Test-Path -LiteralPath $shortcutPath) { throw "Shortcut already exists; inspect it before replacing: $shortcutPath" }
$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($shortcutPath)
$shortcut.TargetPath = $powerShell
$shortcut.Arguments = '-NoLogo -NoProfile -File "' + $launcher + '"'
$shortcut.WorkingDirectory = $project
$shortcut.WindowStyle = 1
$shortcut.IconLocation = '{0},0' -f $powerShell
$shortcut.Save()
```

Tento příkaz vytvoří `BOM Split.lnk` s ikonou Windows PowerShell. Nevytvářejte
na ploše zástupce servisních skriptů `Start_BOM_Split.cmd` ani
`Stop_BOM_Split.cmd`. Pokud zástupce `BOM Split.lnk` už existuje, nejprve
ověřte jeho cíl; uvedený příkaz jej záměrně nepřepíše. Neobcházejte případnou
systémovou zásadu spouštění PowerShell skriptů.

Poté používejte jediného desktopového zástupce **BOM Split**. Otevře
konzolové okno PowerShellu, spustí aplikaci na
`http://127.0.0.1:5000/bom-split/` a otevře ji v prohlížeči. Okno ponechte
otevřené. Stisknutím **Enter** v něm požádáte aplikaci o bezpečné ukončení;
probíhající požadavky a stahování se dokončí. Samostatný
`Stop_BOM_Split.cmd` je servisní nástroj, nikoli druhý zástupce na ploše.
Neověřený proces na portu 5000 neukončujte.

Výchozí databáze je `%LOCALAPPDATA%\BOM_Split\data\sourcing.sqlite3`,
soukromé uploady jsou v `%LOCALAPPDATA%\BOM_Split\uploads`. Sourcingové
editace jsou ve výchozím stavu vypnuté. Oprávnění, volitelnou místní
konfiguraci a výměnu databáze popisuje [INTEGRATION.md](INTEGRATION.md).

Na úvodní stránce vyberte **New BOM Split**, **BOM Revision** nebo
**Sourcing Database**. Odkaz **Home** v levém horním rohu vrátí na úvodní
stránku modulu.

## Vstupní soubory

### Oracle BOM TSV

Použijte export Oracle oddělený tabulátory s příponou `.tsv`. Aplikace čte
UTF-8 (s BOM i bez něj) a UTF-16. Záhlaví musí mít nejméně sloupce A–R
a každý datový řádek musí mít stejný počet sloupců jako záhlaví.

| Sloupec | Obsah |
|---|---|
| A | `Level`, nezáporné celé číslo |
| B | `Item` |
| C | `Description` |
| E | `Type` |
| O | `Quantity`, konečné desetinné číslo |
| R | `Extended Quantity`, konečné desetinné číslo |

Pro **New BOM Split** musí export dále obsahovat právě jeden sloupec
`Unit Cost` mimo sloupec B. Prázdná cena je přípustná, nula je platná;
neplatná nebo rozporná cena export zastaví. **BOM Revision** vyžaduje navíc
právě jeden pojmenovaný sloupec `Revision` a `Item Seq`. Zachovejte původní
pořadí řádků a strukturu sestav.

### Sourcingový Excel

Pro **Import Excel** použijte běžný XLSX bez maker, externích odkazů a vzorců
v importovaných polích. Hlavičky jsou v prvním řádku, jejich pořadí je
libovolné. Povinné jsou `Item`, `Sourcing` a `Material type`; volitelné jsou
`Description`, `Type` a `Special alert`. Item zadávejte jako text. Pro
číselné buňky platí [pravidla pro nulové masky a přesnost](REVISION_SPEC.md#identita-item-v-xlsx).
Pokud Excel číslice ztratil, zadejte ověřený Item z původního zdroje znovu jako text.
Webový import přijímá soubor do 8 MiB.

## New BOM Split

1. Na kartě **New BOM Split** nahrajte jeden Oracle TSV a stiskněte
   **Continue**.
2. Zvolte způsob výběru sestav:
   - **Full BOM Split** otevře výběr kořenových sestav `Level = 1`.
     Všechny sestavy začínají v **Included assemblies**. Lze je vyhledat
     podle Item nebo Description, přetáhnout mezi oběma seznamy nebo vybrat
     a přesunout tlačítkem **Move here**. Počítadla ukazují celé seznamy
     i při vyhledávání. **Continue to validation** potvrdí výběr na serveru;
     alespoň jedna jednoznačná sestava musí zůstat zahrnutá. Vyřazené kořeny
     i všichni jejich potomci se vynechají před kontrolou sourcingu a hledáním
     cen, včetně kontrol měny a cenové jednotky. Stejný Item v zahrnutém
     podstromu zůstává zpracován. Očekávaným výstupem je jeden XLSX.
     **Back to Full BOM Split** z validace obnoví poslední potvrzené rozdělení;
     změny v seznamu se ukládají až novým potvrzením. **Back to Split Options**
     vrátí uživatele k výběru režimu.
     Opakované kořeny jsou označené **Ambiguous**; upozornění uvádí Item
     a řádky TSV. Dokud některý jejich výskyt zůstává v **Included assemblies**,
     nelze pokračovat, ani když jej vyhledávací filtr skryje. Vyřaďte všechny
     výskyty daného Item nebo nahrajte opravený TSV s jednoznačnými kořeny.
   - **Split by groups** otevře pracovní plochu skupin. Začíná se třemi
     skupinami; tlačítka **New group** a **Delete** umožní upravit jejich
     počet. Vyhledejte sestavu podle Item nebo Description, přetáhněte ji
     do skupiny nebo ji vyberte a použijte **Place here**. **Return here**
     ji vrátí do katalogu. Přetažením do jiné skupiny ji přesunete; při
     přetažení se stisknutým **Ctrl** ji zkopírujete. Jeden kořen může být
     ve více skupinách, v každé skupině však pouze jednou. Nejednoznačné
     kořeny se vybrat nedají.
3. Zkontrolujte **Expected output** a pokračujte tlačítkem
   **Continue to validation**. **Change split mode** zachová přiřazené
   sestavy; **Change file** nahradí vstup až po úspěšné validaci nového TSV.
4. Před potvrzením výběru zkontrolujte **Project ID** a **Oracle revision**.
   Z jednoznačného názvu jako `DEMO_C00_fullBOM.tsv` se předvyplní
   `DEMO` a `C00`. Jinak hodnoty zadejte ručně. Výstup se pojmenuje
   `DEMO_FULL_BOM_SPLIT_rev.C00.xlsx` nebo
   `DEMO_BOM_SPLIT_<sestavy>_rev.C00.xlsx`. Při více skupinách bude
   společný archiv `DEMO_BOM_SPLIT_rev.C00.zip`.
5. Ve **Sourcing validation** ověřte chybějící nebo neplatné údaje. Tabulku
   lze hledat podle Item, Description nebo Type a filtrovat podle stavu.
   **Details** ukáže důvod, řádky TSV a dotčené skupiny. Pokud se u
   chybějícího záznamu liší dvojice Description a Type, vyberte v **Details**
   jednu dvojici z odpovídajícího řádku Oracle.
6. Uživatel s oprávněním může připravené změny odeslat tlačítkem
   **Save all**. Číslo v tlačítku zahrnuje všechny připravené návrhy, nejen
   řádky právě zobrazené filtrem. Dávka se uloží celá nebo vůbec; při
   konfliktu zůstanou rozepsané hodnoty k opravě. Úspěšné změny se zapíší
   do auditu. Po **Validation passed** zvolte **Continue**.
7. Stáhněte sešit nebo společný ZIP na stránce **Export completed**.
   Výstupy obsahují BOM Split + COST a osm základních listů. Ceny pocházejí
   z aktuálního Oracle TSV; sourcing a materiálový typ z databáze.
   V režimu **Full BOM Split** obsahují také listy **BOMs** a **BOMs_Split**
   pouze zahrnuté podstromy. Prázdná cena se nepřebírá z vyřazené sestavy;
   nula je platná cena. Výpočet **Total cost** a osm výstupních listů
   zůstávají stejné.

## Sourcing Database

Na kartě **Database** vyhledejte Item nebo Description. **Match** přepíná
mezi **Contains** a **Exact**; další filtry vybírají `Sourcing` a
`Material type`. Kliknutím na záhlaví se mění řazení. Výsledky se zobrazují
po 50 položkách.

Přidání nebo úprava vyžaduje sourcingové oprávnění. Editovat lze `Sourcing`
a `Material type`; při souběžné změně aplikace oznámí konflikt a zachová
rozepsané hodnoty. Nové záznamy vyžadují Item, povolenou hodnotu Sourcing
a neprázdný Material type.

### Delete selected a reaktivace

Ve filtru **Status** je výchozí **Active**. Checkboxy vybírají jednotlivé
položky; horní checkbox vybírá všechny položky na aktuální stránce.
Tlačítko **Delete selected (n)** uvádí počet vybraných položek. Změna
stránky nebo filtrů výběr vymaže. **Add item** a **Import Excel** jsou vlevo
nad tabulkou; červené **Delete selected** vpravo provede odstranění přímo,
bez další potvrzovací stránky. Bez výběru je deaktivované. Katalog po
operaci zachová filtry, řazení a dostupnou stránku a oznámí počet položek.
Pokud poslední stránka zanikne, zobrazí nejbližší dostupnou. Při souběžné
změně byť jedné položky se nezmění žádná z nich.

Odstranění je logické: položka zmizí z aktivního katalogu a sourcingových
kontrol, její data a audit zůstanou. Ve **Status → Deleted** lze položky
vybrat a přímo obnovit pomocí **Reactivate selected** na stejném místě
vpravo. **Add item** a **Import Excel** jsou v tomto pohledu skryté.
Obnoví se jejich původní hodnoty; neplatný sourcing je poté stále nutné
opravit běžnou editací. Mazání i reaktivace vyžadují stejné sourcingové
oprávnění jako editace a zaznamenávají skutečného autora, čas a operaci.

### Import Excel

1. Zvolte **Import Excel**, nahrajte XLSX a stiskněte **Continue**.
2. Pokud právě jeden list obsahuje potřebné hlavičky, jeho náhled se zobrazí
   automaticky. Výběr **Worksheet** a **Preview** se zobrazí jen při více
   vhodných listech. Náhled databázi nemění; ukáže nové, shodné, konfliktní
   a neplatné položky. Nesouvisející listy se do výběru nezapočítávají.
3. Opravte konflikty nebo neplatné řádky ve zdrojovém sešitu, nahrajte
   opravený soubor a vytvořte nový náhled.
4. Po bezchybném náhledu zvolte **Import**. Webový import přidá pouze nové
   položky. Shodné existující položky ponechá beze změny; rozdílný existující
   Item nebo souběžná změna po náhledu zastaví celou dávku.
   Při zastaralém náhledu jediného listu použijte **Reload** pro nové ověření.

Odstraněný Item je konflikt i při shodě všech údajů. Import jej sám
neobnoví, a to ani s CLI přepínačem **--update-existing**. Nejprve jej
výslovně reaktivujte v **Deleted**, zkontrolujte údaje a vytvořte nový náhled.

Záložka **Audit history** umožňuje filtrovat změny podle Item, autora, akce
a data. Časy auditu jsou v UTC. Uživatelé bez editovacího oprávnění mohou
katalog a audit pouze číst.

## BOM Revision

Nový **Full BOM Split** ukládá rozsah cen do neviditelné vlastnosti XLSX
**BOMSplit.CostScope**, i když žádné sestavy nevyřadíte. **BOM Revision**
zachová oceňování pouze zahrnutých podstromů i v dalších revizích. Stejný
Item ve vyřazené sestavě neovlivní cenu, měnu ani cenovou jednotku. Osm
základních listů a jejich vzhled zůstávají stejné.

Starší sešity a **Split by groups** bez značky dál hledají ceny v celém
aktuálním TSV. V jedné dávce mohou být oba typy; název souboru politiku
neurčuje. Poškozená či nepodporovaná metadata zastaví celou dávku s uvedením
problematického sešitu. Metadata nemažte ani ručně neupravujte: jejich
úplné odstranění nelze rozlišit od starého sešitu. Dřívější neoznačené
Full BOM exporty je pro nový režim nutné znovu vytvořit. Podrobnosti jsou
v [REVISION_SPEC.md](REVISION_SPEC.md).

1. Na kartě **BOM Revision** nahrajte právě jeden aktuální Oracle TSV a jeden
   nebo více původních sešitů `BOM_Sourcing_Split` ve formátu XLSX. Každý
   sešit může obsahovat více kořenů. Jejich názvy a nové revize aplikace
   rozpozná automaticky.
2. Po **Continue** zkontrolujte tabulku **Revision batch** a případné
   **Revision issues**. Přehled uvádí počet kontrolovaných souborů, chyb
   a dotčených souborů. Tabulka podle dostupných údajů uvádí soubor, list,
   řádek, buňku, Item, důvod a doporučenou opravu. **Skipped checks** uvádí
   kontroly, které potřebují opravený vstup. Při blokující chybě není žádný
   výstup z dávky ke stažení.
3. Pokud validace najde problém se sourcingem, oprávněný uživatel ho může
   opravit stejně jako v **New BOM Split**. Zvolte **Generate revision**
   až po úspěšné validaci.
4. Stáhněte aktualizované sešity, společný `Revision_Report.xlsx` nebo
   **Download all as ZIP**. Přípona revize zvýší pouze dvoumístné číslo,
   například `rev.C00.xlsx` → `rev.C01.xlsx`; písmeno zůstane stejné.
   Původní soubory se nepřepisují.

Před nahráním můžete v listu **Sourcing** upravit **Unit Cost**, **Sourcing**
a **Material type** a sešit běžně uložit v Excelu. Tyto hodnoty budou
historickým základem porovnání; aktuální ceny se nadále čtou z nového TSV
a sourcing z databáze. Databáze se úpravou sešitu nemění. Cenu lze upravit
i v **BOMs_Split**, pokud výskyt zůstane jednoznačný; neprázdná cena
z **Sourcing** má přednost. Množství, identifikátory a pořadí historických
řádků neměňte a řádky nemažte.

Běžné uložení numerických buněk a podporované formátování jsou přípustné.
Známý nenavázaný webový doplněk Excelu se při revizi odstraní pouze
z pracovního snímku; původní sešit se nepřepíše. Neznámá rozšíření, externí
odkazy a aktivní obsah mohou zpracování nadále zastavit. Přesná omezení
popisuje [REVISION_SPEC.md](REVISION_SPEC.md).

Každý aktualizovaný sešit zachová původní základní listy i podporované
historické listy a přidá detailní `Revision_<revize>`. Společný report má
jeden list `Revision Report` a poslední sloupec **First Item Record**:
`Yes` označuje první řádek Item v konečném pořadí celého reportu, další
řádky stejného Item mají `No`. Detailní listy tento sloupec nemají.

Filtr **Yes** ponechá jeden řádek pro každý Item, takže položka v reportu
zůstane zastoupená, ale může skrýt její další změny. Další řádky téhož
normalizovaného Item mají `No` a mohou uvádět i jiné typy změn. Při kontrole
úplné historie zahrňte také `No`. Podrobná definice všech 12 akcí
a porovnávání je v [REVISION_SPEC.md](REVISION_SPEC.md).
