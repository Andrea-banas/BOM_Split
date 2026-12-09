# BOM Split + COST

Interní nástroj pro zpracování kusovníků Oracle a export oceněných sešitů pomocí openpyxl.

## Příprava a testování

V adresáři projektu spusťte v PowerShellu následující příkazy. Projekt vyžaduje Python 3.11 nebo novější.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -B scripts\run_tests.py -q
.\.venv\Scripts\python.exe -m pip check
```

Testovací TSV a XLSX vznikají ze syntetických dat. Runner pro každý běh
vytvoří jedinou krátkou, jedinečnou dočasnou složku a odstraní pouze ji, i když
pytest skončí chybou. Vyhrazený kořen `C:\BST` vytvoří při prvním spuštění jen
tehdy, pokud ještě neexistuje; existující složku bez ověřovací značky nikdy
nepřevezme ani nesmaže.

## Spuštění ve Windows

Po jednorázové přípravě `.venv` otevřete jediný desktopový zástupce **BOM Split**. Spustí konzolový PowerShell launcher z projektu a otevře `http://127.0.0.1:5000/bom-split/`. Okno zůstane otevřené; stisknutím **Enter** v něm bezpečně ukončíte aplikaci. Launcher ověří závislosti a existující SQLite v2. Opakované spuštění použije běžící instanci se stejným projektem, verzí souborů aplikace, databází, uploady a nastavením editace. Kontrola zahrnuje i změny souborů bez commitu.

Skripty [Start_BOM_Split.cmd](Start_BOM_Split.cmd) a [Stop_BOM_Split.cmd](Stop_BOM_Split.cmd) zůstávají servisními nástroji. Ověřená instance dokončí již přijaté požadavky včetně exportů a stahování. Pokud Start rozpozná starší kód nebo nastavení, uložte rozepsané formuláře a použijte **Stop → Start**.

Výchozí databáze je `%LOCALAPPDATA%\BOM_Split\data\sourcing.sqlite3`. Soukromé uploady jsou v `%LOCALAPPDATA%\BOM_Split\uploads`. Editace sourcingu je ve výchozím stavu vypnutá. Pro povolení uložíte vedle launcheru místní soubor `bom-split.local.toml`:

```toml
allow_sourcing_edit = true
```

Jinou existující databázi zvolíte pomocí `database_path` a samostatného `upload_dir`. Příklad konfigurace je v [INTEGRATION.md](INTEGRATION.md#windows-launcher). Pokud port drží jiná aplikace nebo jinak nastavený BOM Split, launcher zobrazí chybu. Po chybě při startu serveru najdete podrobnosti v `%LOCALAPPDATA%\BOM_Split\launcher\server.log`.

Na ploše ponechte jediný zástupce **BOM Split** s ikonou Windows PowerShell, který spouští `scripts/windows_console_launcher.ps1` z aktuálního umístění projektu. Po přesunutí projektu upravte cestu v tomto zástupci.

## Ruční lokální Flask náhled

Lokální server je určený pro vývoj a ověření na loopbacku. Pro produkci použijte registraci Blueprintu, provozní nastavení a postup zálohy i obnovy v [INTEGRATION.md](INTEGRATION.md). Z adresáře projektu spusťte:

```powershell
.\.venv\Scripts\python.exe -m flask --app app.web.dev:create_app run --host 127.0.0.1 --port 5000
```

Otevřete `http://127.0.0.1:5000/bom-split/`. Karta **New BOM Split** otevře nahrávání Oracle TSV a **Sourcing Database** zpřístupní katalog a audit. Karta **BOM Revision** otevře revizní dávku podle [REVISION_SPEC.md](REVISION_SPEC.md). Pro místní práci nastavte před spuštěním Flasku existující soukromou složku mimo projekt, například:

```powershell
$uploads = Join-Path $env:LOCALAPPDATA 'BOM_Split\uploads'
New-Item -ItemType Directory -Force -Path $uploads
$env:BOM_SPLIT_UPLOAD_DIR = '\\?\' + $uploads
```

Tlačítko **Home** v levém horním rohu podstránek vrací na úvodní stránku modulu. Při opuštění neuloženého formuláře prohlížeč zobrazí upozornění.

Upload přijímá UTF-8 a UTF-16, vyžaduje právě jeden sloupec `Unit Cost` a alespoň jednu jednoznačnou sestavu s `Level = 1`. Po ověření TSV se otevřou možnosti zpracování.

- **Full BOM Split** vybere všechny kořeny v pořadí TSV a otevře sourcingovou validaci. Vytvoří jeden Excel se standardními osmi listy. Duplicitní kořen nebo řádek mimo sestavy Level 1, včetně Level 0, výběr zastaví a zobrazí diagnostiku s řádkem TSV.
- **Split by groups** přejde k pracovní ploše se třemi výchozími skupinami. Vyhledejte sestavy podle **Item** nebo **Description** a přetáhněte je do skupin. Přetažením do jiné skupiny je přesunete a přetažením zpět do katalogu je odeberete. Při přetažení mezi skupinami podržte **Ctrl**, pokud chcete sestavu zkopírovat.

**Change file** umožní nahradit TSV. Původní výběr se odstraní až po úspěšné validaci nového souboru. **Change split mode** vrátí ze skupin na volbu režimu a zachová přiřazené sestavy.

Klávesnicí vyberte sestavu pomocí **Enter** nebo **Mezerníku** a pokračujte tlačítkem **Place here** nebo **Return here**. Stejnou sestavu můžete z katalogu přiřadit i do jiné skupiny. Přehled **Expected output** zobrazí počet souborů a po rozbalení jejich názvy. **Continue to validation** se zpřístupní po přiřazení první sestavy, ověří a uloží neprázdné skupiny a otevře validaci sourcingu.

Validace ověří sourcing v SQLite v2 pro všechny potvrzené skupiny. Tabulku můžete prohledávat podle Item, Description nebo Type a filtrovat podle stavu. Oprávněný uživatel uloží všechny připravené změny tlačítkem **Save all**, které ukazuje jejich počet včetně položek mimo filtr. Neúplné návrhy zůstanou rozepsané s informací o chybějícím údaji. **Details** ukáže důvody a původní řádky. Pokud má nový záznam v Oracle různé dvojice Description a Type, vyberte v podrobnostech jednu z nich. Pokud server zjistí konflikt nebo chybu, celou odeslanou dávku odmítne a ponechá rozepsané hodnoty. Po potvrzené bezchybné validaci se tabulka, filtry a **Save all** skryjí a zobrazí se **Validation passed**. Nastavení databáze a oprávnění popisuje [INTEGRATION.md](INTEGRATION.md).

**Continue** spustí export. Web znovu ověří sourcing. Ve skupinovém režimu vytvoří `BOM_Sourcing_Split_<roots>_rev.A00.xlsx` pro každou potvrzenou skupinu. V režimu Full BOM Split vytvoří jeden `BOM_Sourcing_Split_<název_TSV>_<ID_uploadu>_FULL_rev.A00.xlsx` použitelný v **BOM Revision**. Ceny bere z aktuálního Oracle TSV. Na stránce **Export completed** stáhnete jednotlivé sešity nebo při více skupinách společný ZIP. Odkazy platí do expirace uploadu, jeho výměny nebo změny výběru. Pokud jeden export selže, aplikace nezpřístupní žádný nový sešit z dávky.

**Sourcing Database** otevře katalog SQLite v2. V záložce **Database** lze hledat Item nebo Description, zvolit přesnou či částečnou shodu, filtrovat podle sourcingu a materiálového typu a řadit kliknutím na záhlaví. Výsledky se načítají po 50 položkách. Uživatel s oprávněním může založit položku nebo upravit její sourcing a materiálový typ. Při souběžné editaci formulář zachová rozepsané hodnoty, zobrazí aktuální stav a před dalším uložením vyžádá načtení aktuální verze.

Záložka **Audit history** zobrazuje změny z katalogu i z validace sourcingu při exportu nového kusovníku a při revizi. Každé auditní události zobrazí změněná pole s původní a novou hodnotou. Historii lze filtrovat podle Item, autora, akce a rozsahu dat v UTC.

## BOM Revision ve Flasku

V kartě **BOM Revision** vyberte právě jeden aktuální Oracle TSV a jeden nebo více předchozích sešitů `BOM_Sourcing_Split`. Po **Continue** modul ověří vstupy a automaticky zobrazí kořeny a původní i očekávanou revizi každého sešitu. **Details** u sourcingové chyby zobrazí dotčený sešit, kořen a řádky TSV. Oprávněný uživatel potvrdí připravené změny tlačítkem **Save all**. Každá změna se audituje a modul znovu ověří celou dávku.

**Generate revision** připraví oceněné kusovníky a společný `Revision_Report.xlsx`. Výsledky lze stáhnout po jednom nebo jako ZIP. Jméno každého sešitu zachová základ i písmeno revize a číselná část se zvýší. Přípona z opakovaného stažení, například ` (2)` před `.xlsx`, se do nového názvu nepřenese. **New Revision** ukazuje aktuální revizi položky z kompletního Oracle BOMu, i když položka vypadla ze Splitu. Pokud v kompletním BOMu položka chybí nebo nemá revizi, buňka zůstane prázdná. Stránka výsledků upozorní na změny revize na prázdnou hodnotu. Při chybě není žádný výstup dávky dostupný. Odkazy platí pro vlastníka uploadu do jeho expirace.

Společný report obsahuje poslední sloupec **First Item Record**. `Yes` označuje první řádek daného Item ve finálním seřazení reportu; další řádky téže položky mají `No`. Filtr pouze na `Yes` může skrýt jiné typy změn pro stejný Item, proto při kontrole všech změn zobrazte také `No`.

Pro reprodukci syntetické dávky spusťte z kořene projektu tyto příkazy. Generátor v nové složce vedle repozitáře vytvoří vstupy, SQLite s jedním chybějícím sourcingem a `EXPECTED.txt`. Port 5000 musí být volný.

```powershell
$qaDir = Join-Path (Split-Path (Get-Location) -Parent) ("BOM_Split_Revision_QA_" + (Get-Date -Format 'yyyyMMdd-HHmmss'))
.\.venv\Scripts\python.exe -B -c "import sys; from pathlib import Path; sys.path.insert(0, 'tests'); from revision_web_fixtures import build_revision_fixture; build_revision_fixture(Path(sys.argv[1]))" $qaDir
$env:BOM_SPLIT_DATABASE_PATH = Join-Path $qaDir 'synthetic.sqlite3'
$env:BOM_SPLIT_UPLOAD_DIR = Join-Path $qaDir 'uploads'
$env:BOM_SPLIT_DEV_ALLOW_SOURCING_EDIT = '1'
.\.venv\Scripts\python.exe -B -m flask --app app.web.dev:create_app run --host 127.0.0.1 --port 5000
```

Oracle Revision se porovnává v historickém listu `BOMs` a aktuálním TSV před Splitem pro každý odpovídající kořen samostatně. Kontrola zahrnuje kořen, všechny jeho potomky a dokumentaci bez ohledu na množství. Dokumentace má akce **Document revision change**, **Document add** a **Document disable**. Pokud má jeden Item v sestavě více různých revizí, validace ukáže problematické řádky a celou dávku zastaví. Změny množství a přítomnosti v kusovníku se dál počítají z ponechaných výskytů.

U položek ponechaných po Splitu se porovnává přítomnost, součet Extended Quantity, Oracle Description a Type, sourcing, materiálový typ a jednotková cena. Každý potvrzený parametr má ve společném i detailním reportu samostatný řádek s **Old value** a **New value**. Chybějící historická hodnota změnu nepotvrdí. Pokud se sady dostupných hodnot liší a parametr nelze jednoznačně porovnat, dávka zobrazí diagnostiku s oběma sadami a dotčenými řádky.

Detailní `Revision_Axx` i společný report mají zamražené záhlaví a filtr na každém sloupci. Řádky jsou seřazené podle **Assembly**, změny jednotkové ceny jsou v každé sestavě až za konstrukčními změnami. Filtr **Action** umožňuje zobrazit například jen `Quantity change`. Dřívější revizní listy se zachovávají v původním formátu.

## Validace vstupů BOM Revision v Pythonu

```python
from app.core.revision_input import validate_revision_inputs

result = validate_revision_inputs("current.tsv", ["BOM_Sourcing_Split_ROOT_rev.A00.xlsx"])
```

Platný `result.batch` obsahuje původní kořeny v pořadí sešitu, následující revize, výstupní názvy, seznam historických listů a ponechané historické výskyty s množstvím a dostupnou cenou jako `Decimal`. Při chybě zůstane `result.batch` prázdný a `result.issues` obsahuje důvod a dostupný kontext pro opravu vstupu. Volitelný `existing_output_names` přijímá názvy už existující v cílové složce. Podporované profily a omezení popisuje [REVISION_SPEC.md](REVISION_SPEC.md).

## BOM Revision a společný report z Pythonu

```python
from app.core.revision_export import export_bom_revision

result = export_bom_revision(
    "current.tsv",
    ["BOM_Sourcing_Split_ROOT_rev.A00.xlsx"],
    "sourcing.sqlite",
    "output/revision-batch",
)
for issue in result.issues:
    print(issue.code, issue.workbook, issue.sheet, issue.row, issue.reason)
if result.report_path:
    print(result.report_path)
```

Dávka bere jeden nový Oracle TSV, jeden nebo více předchozích Excelů a existující SQLite v2. Kořeny a revize přebírá z jednotlivých sešitů. Z jediného čtecího snímku sourcingu vzniknou oceněné kusovníky s novými revizními listy a společný `Revision_Report.xlsx`. Při chybě má výsledek jen strukturovanou diagnostiku. Varování o omezené zobrazitelné přesnosti Excelu jsou v `workbooks[*].precision_warnings` a `report_precision_warnings`.

Rodič výstupní složky musí existovat a cílová složka dávky musí být nová. Zvolte privátní umístění s právy pro zapisující proces. Celá dávka se objeví najednou v cíli a případný další běh vyžaduje nový název složky. Windows používá atomické přejmenování adresáře, Linux vyžaduje podporu `renameat2(RENAME_NOREPLACE)` v knihovně C a souborovém systému. Podporovaný historický obsah a blokující případy uvádí [REVISION_SPEC.md](REVISION_SPEC.md).

## Společný export BOM Split + COST

V adresáři projektu spusťte v PowerShellu následující příkaz s vlastními vstupy a kořeny. Kořeny jedné skupiny oddělte čárkou. Pro více skupin oddělte skupiny novým řádkem v hodnotě `--groups`.

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m scripts.export_bom_with_cost '.\oracle.tsv' '.\sourcing.xlsx' '--groups=ROOT_A,ROOT_B'
```

Pro každou skupinu vznikne jeden finální osm-listový sešit s cenami a vzorci, například `output/BOM_Sourcing_Split_ROOT_A_ROOT_B_rev.A00.xlsx`. Výchozí složka `output` je relativní k aktuálnímu adresáři. Jinou složku lze zvolit pomocí `--output`. Export odmítne přepsat existující sešit.

Jako alternativu k sourcingovému XLSX zadejte cestu k existující SQLite databázi v2:

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m scripts.export_bom_with_cost '.\oracle.tsv' --sqlite '.\sourcing-test.sqlite3' '--groups=ROOT_A,ROOT_B'
```

SQLite se otevře pouze pro čtení. Cena se stále načítá z aktuálního Oracle TSV. U obou zdrojů sourcingu export nejprve prověří všechny zadané skupiny. Pokud některá obsahuje chybějící nebo neplatný sourcing, příkaz vypíše souhrn podle skupin a žádný finální sešit z dávky nezveřejní.

Při volání z Pythonu použijte `export_bom_workbooks(..., summarize_sourcing_errors=True)`. Výjimka `BomExportSourcingError` poskytuje `diagnostics` s jednou položkou pro každý normalizovaný Item v dané skupině. Každý výskyt obsahuje původní Item, Description a Type, fyzický řádek TSV a odpovídající kořen. Důvody jsou dostupné jako samostatné kódy a zprávy.

## Použití importéru

V adresáři projektu spusťte `python` a použijte importér přímo z Pythonu.

```python
from app.core.bom_import import import_bom

bom = import_bom("export.tsv")
for row in bom.rows:
    print(row.line_number, row.level, row.item, row.quantity, row.extended_quantity)
```

- `bom.headers` obsahuje původní hlavičky v jejich pořadí a `bom.duplicate_headers` obsahuje názvy, které se opakují, v pořadí jejich prvního výskytu.
- `row.values` obsahuje všechny hodnoty jako text podle fyzických pozic. Číslování řádků začíná jedničkou a u víceřádkového záznamu označuje jeho začátek.
- Import čte Level z A, Item z B, Quantity z O a Extended Quantity z R. Další stejnojmenné sloupce zůstanou v `row.values`.
- Level musí být nezáporné celé číslo. Množství musí být konečná desetinná čísla s desetinnou tečkou, případně v exponentovém zápisu. Chyby obsahu hlásí `BomImportError` s číslem řádku.
- Importér soubor pouze čte. Podporuje UTF-8 s BOM i bez něj a UTF-16 v obou pořadích bajtů.

## Místní SQLite úložiště

`ItemDatabase` přijímá explicitní cestu k souboru. V nasazení zadejte trvalou složku mimo adresář aplikace, například `D:\BOM_Data\catalog.sqlite3`. Rodičovská složka musí existovat. `initialize()` založí schéma v2 v prázdné databázi nebo převede známé schéma v1. Nad databází v2 lze inicializaci opakovat.

```python
from app.core.database import ItemData, ItemDatabase

database = ItemDatabase(r"D:\BOM_Data\catalog.sqlite3")
database.initialize()
database.insert(ItemData("0007", sourcing="Buy America"), actor="operator")
record = database.get("0007")
```

- `items` obsahuje původní Item, jedinečný normalizovaný klíč a sourcingové údaje. Prázdné volitelné údaje se ukládají jako `NULL`. Jednotkové ceny se při každém exportu čtou z aktuálního Oracle TSV.
- `item_audit` eviduje vložení a změny prostřednictvím modulu. Ukládá stav před a po změně, čas UTC a volitelně autora a zdroj. Audit se zapíše ve stejné transakci jako položka.
- `PRAGMA user_version` uchovává verzi schématu. Nepodporovanou nebo cizí databázi inicializace odmítne.

Přechod z v1 na v2 vyžaduje SQLite 3.35 nebo novější. První volání `initialize()` odstraní cenové sloupce i cenová pole ze starých auditních snímků v jedné transakci. Sourcingové údaje, identifikátory auditních záznamů, časy, autoři a zdroje zůstanou zachované. Při chybě zůstane databáze ve verzi 1. Migrace se vztahuje na aktivní databázi. Historické zálohy mohou dál obsahovat cenové údaje.

### Import sourcingového XLSX

V katalogu **Sourcing Database** otevřete **Import Excel**, nahrajte XLSX a vyberte list. V prvním řádku musí být pojmenované sloupce **Item**, **Sourcing** a **Material type**. Volitelně přidejte **Description**, **Type** a **Special alert**. Pořadí sloupců je libovolné. Počáteční nuly lze zachovat uložením Item jako text nebo formátem jako `000000`. Web vyžaduje hodnoty bez vzorců.

**Preview** zobrazí počty, vzorek záznamů a diagnostiku. **Import** přidá nové položky až po úspěšné validaci všech řádků. Shoda se ověřuje i u volitelných údajů. Konflikt, neplatná položka nebo souběžná změna relevantního záznamu blokuje zápis. Po úspěchu se přidané položky ihned používají při sourcingové validaci.

V adresáři projektu spusťte v PowerShellu příkaz s explicitní cestou ke zdrojovému sešitu i cílové SQLite databázi. Při prvním importu se založí schéma v2. Databázi v1 je potřeba převést samostatně.

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m scripts.import_sourcing_db '.\sourcing.xlsx' '.\sourcing-test.sqlite3' --author 'tester'
```

Volitelným `--sheet` vyberete list podle názvu. Import vyžaduje Item, platný Sourcing a Material type. Prázdné řádky přeskočí. Duplikáty normalizovaných Item, chybějící povinné hodnoty a diagnostiku buněk vypíše s čísly řádků.

Shodné položky zůstanou beze změny a bez nové auditní události. Pokud se některá položka liší od databáze, výchozí režim vypíše konfliktní řádky a pole a celou dávku odmítne. Pro vědomé nahrazení údajů přidejte `--update-existing`. V tomto režimu se po validaci celé dávky změny uloží v jedné transakci a zapíšou do auditu s autorem, cestou k XLSX a názvem listu.

### Ruční správa sourcingu z Pythonu

`SourcingEditor` pracuje nad existující databází v2. Přesné vyhledávání používá normalizovaný Item včetně počátečních nul. `search()` hledá doslovnou část Item nebo popisu bez rozlišení velikosti písmen a podporuje stránkování pomocí `limit` a `offset`.

```python
from app.core.database import ItemDatabase
from app.core.sourcing_editor import SourcingEditor

editor = SourcingEditor(ItemDatabase(r"D:\BOM_Data\catalog.sqlite3"))
item = editor.get("0007")
if item is not None:
    editor.update_sourcing(
        item.item_key, sourcing="Noble part", material_type="Metal",
        expected_updated_at=item.updated_at, actor="operator", source="manual",
    )
history = editor.history("0007")
```

Ruční uložení vyžaduje sourcing, materiálový typ, autora a zdroj. Úprava mění jen sourcing a materiálový typ. Verzi ověřuje uvnitř zapisovací transakce. Při souběžné změně výjimka `ItemVersionConflict` obsahuje očekávaný čas a aktuální záznam v `current`. Identické uložení nevytváří audit.

`add()` zakládá novou položku. `add_from_diagnostic()` ji může založit přímo z chybějícího sourcingového záznamu v `BomExportSourcingError.diagnostics`. Původní Item, popis a typ převezme z prvního výskytu v Oracle BOM, sourcing a materiálový typ dodá volající.
