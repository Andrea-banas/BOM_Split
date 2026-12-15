# Technická integrace a provoz BOM Split

Tento dokument je určen správci prostředí a vývojáři Flask portálu. Uživatelské
postupy jsou v [USER_GUIDE.md](USER_GUIDE.md), přesná pravidla revizí v
[REVISION_SPEC.md](REVISION_SPEC.md) a základní místní spuštění v
[README.md](README.md).

## Požadavky a místní vývojový náhled

Podporovaný je Python 3.11 nebo novější. Runtime používá Flask
`>=3.1,<3.2`, openpyxl `>=3.1,<4` a SQLite alespoň 3.35 pro samostatnou
migraci databáze v1. Testy používají pytest `>=8.4,<10`; verze jsou uvedené
v [requirements.txt](requirements.txt).

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m flask --app app.web.dev:create_app run --host 127.0.0.1 --port 5000
```

`app.web.dev:create_app` je pouze lokální vývojový náhled. Před spuštěním
nastavte `BOM_SPLIT_DATABASE_PATH` na existující testovací SQLite v3
a `BOM_SPLIT_UPLOAD_DIR` na existující soukromou složku. Volitelně lze
nastavit `BOM_SPLIT_DEV_ALLOW_SOURCING_EDIT=1`; používejte jen se syntetickou
databází. Vývojová identita je dostupná jen na loopbacku. Tato továrna
nenahrazuje autentizaci ani oprávnění portálu.

## Registrace Blueprintu do portálu

Importujte `create_blueprint` z `app.web.bom_split` a zaregistrujte jej
v existující aplikaci. Názvy služeb identity, oprávnění a CSRF v příkladu
jsou zástupné:

```python
from app.web.bom_split import create_blueprint

portal_app.config.update(
    BOM_SPLIT_DATABASE_PATH=r"D:\ExampleData\BOMSplit\sourcing.sqlite3",
    BOM_SPLIT_UPLOAD_DIR=r"D:\ExampleData\BOMSplit\uploads",
    BOM_SPLIT_DEPLOYMENT_ROOT=r"D:\ExamplePortal\releases",
    BOM_SPLIT_BASE_TEMPLATE="portal/example_shell.html",
    BOM_SPLIT_UPLOAD_MAX_BYTES=25 * 1024 * 1024,
    BOM_SPLIT_UPLOAD_TTL_SECONDS=3600,
    BOM_SPLIT_REVISION_MAX_WORKBOOKS=12,
    BOM_SPLIT_REVISION_MAX_BYTES=192 * 1024 * 1024,
    BOM_SPLIT_REVISION_XLSX_MAX_BYTES=64 * 1024 * 1024,
    BOM_SPLIT_REVISION_UNPACKED_MAX_BYTES=512 * 1024 * 1024,
)

portal_app.register_blueprint(create_blueprint(
    url_prefix="/tps/bom-split",
    resolve_identity=lambda: example_identity_service.current_user_id(),
    has_permission=lambda actor: example_policy.allows(actor, "bom_split.view"),
    has_sourcing_edit_permission=lambda actor: example_policy.allows(
        actor, "bom_split.sourcing.edit"
    ),
    issue_csrf_token=lambda: example_csrf.issue_token(),
    validate_csrf_token=lambda token: example_csrf.is_valid(token),
))
```

`resolve_identity()` musí vrátit stabilní neprázdný identifikátor ověřeného
uživatele nebo `None`. `has_permission(actor)` musí výslovně vrátit `True`;
zamítnutí, chybějící adaptér nebo chyba adaptéru znamená HTTP 403. Ochrana
zahrnuje také statické soubory Blueprintu. `has_sourcing_edit_permission`
samostatně řídí zápisy do katalogu a opravy sourcingu; bez jeho výslovného
souhlasu zůstává modul pouze pro čtení.

`issue_csrf_token()` a `validate_csrf_token(token)` musí používat stejnou
ověřenou relaci. Oba adaptéry jsou povinné pro formuláře se zápisem. Autor
auditu se bere pouze z ověřené serverové identity; klientská pole ani
hlavičky identitu neurčují. Při standardním prefixu přidejte do navigace
portálu odkaz na `url_for("bom_split.index")`.

Portálový importní název nesmí kolidovat s existujícím balíčkem `app`.
Pokud portál již vlastní tento název, umístěte sledovaný obsah `app/` pod
jedinečný importní název, například `bom_split_module/`, zachovejte v něm
strukturu `core/`, `web/templates/` a `web/static/` a importujte Blueprint
z tohoto balíčku. Pro příkazy z `scripts/` použijte vlastní checkout vydání.
Do portálu nekopírujte pracovní data ani místní konfiguraci.

## Šablona, statické soubory a CSP

`BOM_SPLIT_BASE_TEMPLATE` označuje rodičovskou Jinja šablonu portálu
a poskytuje bloky `title`, `head` a `content`. Modul zachovává obsah bloku
`head` a připojuje vlastní CSS. Pokud portál používá jiné názvy bloků,
přidejte tenkou šablonu, která je namapuje. Samostatná
`bom_split/local_base.html` je pouze jednoduchý místní obal.

Styly jsou omezené na `.bom-split`. Nadřazená šablona může nastavit
`data-theme="light"` nebo `data-theme="dark"` a vlastní proměnné CSS
`--bom-split-background`, `--bom-split-surface`, `--bom-split-text`,
`--bom-split-muted`, `--bom-split-border`, `--bom-split-accent`,
`--bom-split-accent-background`, `--bom-split-font` a
`--bom-split-radius`. JavaScript se načítá jako same-origin ES moduly;
modul nevyžaduje `unsafe-inline` ani CDN. Ověřte CSP, URL prefix včetně
případného prefixu proxy a ochranu statických souborů.

## Databáze, cesty a oprávnění

`BOM_SPLIT_DATABASE_PATH` musí být absolutní cesta k existující sourcingové
SQLite v3. Databáze musí být mimo checkout aplikace, kořen nasazení
a veřejné statické soubory. Web při startu databázi neinicializuje ani
nemigruje. V režimu čtení stačí oprávnění ke čtení; zápis vyžaduje oprávnění
modulu, zvláštní sourcingové oprávnění, platný CSRF token a zapisovatelnou
databázi i její nadřazený adresář pro soubory SQLite žurnálu.

`BOM_SPLIT_UPLOAD_DIR` musí být existující soukromá zapisovatelná složka mimo
checkout, kořen nasazení, statické soubory a databázi. Přístup k ní má mít
jen účet služby a oprávnění správci. Databázi, uploady, zálohy i dočasné
soubory portálu oddělte od veřejného webového prostoru. Před nasazením
ověřte typ souborového systému, SQLite zámky a atomické operace na cílovém
stroji.

Všechny cesty portálu načítá hostitelská aplikace. Následující nastavení
Blueprint čte z `portal_app.config`:

| Nastavení | Výchozí hodnota | Účel |
|---|---:|---|
| `BOM_SPLIT_DEPLOYMENT_ROOT` | `portal_app.root_path` | Kořen, který nesmí obsahovat databázi ani uploady. |
| `BOM_SPLIT_UPLOAD_MAX_BYTES` | 25 MiB | Maximální velikost Oracle TSV. |
| `BOM_SPLIT_UPLOAD_TTL_SECONDS` | 3 600 s | Životnost uploadů od jejich uložení. |
| `BOM_SPLIT_REVISION_MAX_WORKBOOKS` | 12 | Nejvyšší počet předchozích XLSX v dávce. |
| `BOM_SPLIT_REVISION_XLSX_MAX_BYTES` | 64 MiB | Limit jednoho předchozího XLSX. |
| `BOM_SPLIT_REVISION_MAX_BYTES` | 192 MiB | Celkový limit revizní dávky včetně TSV. |
| `BOM_SPLIT_REVISION_UNPACKED_MAX_BYTES` | 512 MiB | Součet rozbalených XLSX v dávce. |

Revize dále omezují archiv na 2 048 částí a každý čtený list na 2 500 000
buněk; limit velikosti TSV přebírají z `BOM_SPLIT_UPLOAD_MAX_BYTES`.
Webový sourcingový import má limit 8 MiB na XLSX, 64 MiB po rozbalení,
256 částí archivu, 200 000 buněk a 16 Mi znaků importovaných hodnot.
Limity webového serveru, reverzní proxy a WSGI serveru mohou být přísnější
a musí se posoudit společně.

## Windows launcher

Pro místní Windows provoz ponechte jediného desktopového zástupce
**BOM Split**. Musí otevírat viditelné okno PowerShellu pro
`scripts/windows_console_launcher.ps1` z aktuálního umístění projektu.
PowerShell používá `.\.venv\Scripts\python.exe`, spouští aplikaci na
`127.0.0.1:5000` bez debuggeru a automatického reloadu a otevírá prohlížeč.
Zástupce ponechá konzoli otevřenou; **Enter** požádá ověřenou instanci
o bezpečné ukončení. `Start_BOM_Split.cmd` a `Stop_BOM_Split.cmd` jsou
servisní nástroje.

Launcher používá existující SQLite v3 a její schéma ověřuje bez zápisu.
Výchozí cesty jsou:

```text
%LOCALAPPDATA%\BOM_Split\data\sourcing.sqlite3
%LOCALAPPDATA%\BOM_Split\uploads
%LOCALAPPDATA%\BOM_Split\launcher
```

Lokální, Gitem ignorovaný `bom-split.local.toml` vedle launcheru může
obsahovat pouze tyto klíče:

```toml
database_path = 'D:\ExampleQA\synthetic.sqlite3'
upload_dir = 'D:\ExampleQA\private-uploads'
allow_sourcing_edit = false
```

Všechny cesty musí být běžné absolutní cesty na místním disku mimo projekt;
databáze, uploady a runtime složka se nesmějí překrývat. Jiná databáze
vyžaduje zvláštní `upload_dir`. Výchozí editace je vypnutá; `true` ji povolí
jen tehdy, když oprávnění dovolí zápis. Nedávejte tento místní soubor do Gitu.

Launcher ověří závislosti a databázi před startem. Existující instanci
rozpozná podle projektu, cest, oprávnění a otisku Python souborů, šablon,
statických souborů a launcher skriptů, včetně necommitnutých změn. Po změně
kódu či konfigurace uložte formuláře a proveďte **Stop → Start**. Ověřené
ukončení odmítne nové pracovní požadavky a dokončí přijaté požadavky
a streamy; nepoužívá ukončování procesu podle PID. Neověřený proces launcher
neukončuje. Chyba serveru se zapisuje do
`%LOCALAPPDATA%\BOM_Split\launcher\server.log`.

Na Windows launcher přidává prefix `\\?\` cestě uploadů, nikoli SQLite.
Při ručním místním spuštění Flasku použijte stejný prefix jen pro
`BOM_SPLIT_UPLOAD_DIR`; cesty SQLite ponechte standardní, aby zůstalo
kompatibilní `Path.as_uri()` a zpracování SQLite URI.

## Bezpečné regresní testování a dlouhé cesty

Spusťte z kořene repozitáře:

```powershell
.\.venv\Scripts\python.exe -B scripts\run_tests.py -q
.\.venv\Scripts\python.exe -m pip check
```

`scripts/run_tests.py` používá ve Windows krátký vyhrazený kořen `C:\BST`;
jinde používá `BST` v systémovém dočasném adresáři. Při prvním spuštění
vytvoří kořen pouze tehdy, pokud neexistuje, a před použitím zapíše
vlastnickou značku. Existující cestu bez platné značky nikdy nepřevezme,
neupraví ani nesmaže; při odmítnutí nejprve ověřte její původ se správcem.

Každý běh vytváří jeden jedinečný podadresář a úklid odstraní pouze tento
ověřený adresář, i při chybě pytestu. Nepředávejte vlastní `--basetemp`,
nevytvářejte sdílený testovací adresář a nemažte ručně kořen `C:\BST`.
V testech zůstávají všechny vstupy syntetické. Runner aplikuje Windows
prefix `\\?\` na uploadové adresáře uvnitř vlastního testovacího běhu;
SQLite cesty zůstávají bez prefixu.

## Import a záloha sourcingové databáze

Ve webu je **Import Excel** dostupný pouze uživateli s editovacím
oprávněním nad existující SQLite v3. Náhled databázi nemění. Import proběhne
v jedné transakci jen po validaci celé dávky, přidává nové položky a
připisuje audit. Rozdílný existující záznam nebo změna relevantního záznamu
po náhledu dávku odmítne.

CLI import přijímá XLSX a explicitní cestu databáze. Pro Item používá
[stejná pravidla jako webový import](REVISION_SPEC.md#identita-item-v-xlsx).
Parametr `--author` je povinný.
Volitelný `--sheet` vybírá list, `--update-existing` výslovně povolí
aktualizace rozdílných záznamů. Importéru nepředávejte produkční databázi
bez schváleného provozního postupu:

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m scripts.import_sourcing_db `
  'D:\ExampleInput\sourcing.xlsx' `
  'D:\ExampleData\BOMSplit\sourcing-test.sqlite3' `
  --author 'tester'
```

Příkaz může vytvořit schéma v3 v nové prázdné databázi, jejíž rodičovská
složka existuje. Databáze v1/v2 se importem nemigruje automaticky.
Odstraněný Item vždy zablokuje celou dávku, i s `--update-existing`;
reaktivace je samostatná výslovná operace v katalogu.

Zálohu vytvářejte do nového souboru v existující neveřejné složce. Skript
ověří schéma v2 nebo v3 a integritu, použije SQLite Backup API včetně potvrzených
transakcí z WAL, a zdroj otevře jen pro čtení. Existující cílový soubor
nepřepisuje:

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m scripts.backup_sourcing_db `
  'D:\ExampleData\BOMSplit\sourcing.sqlite3' `
  'D:\ExampleBackups\sourcing-before-release.sqlite3'
```

Obnovu nejprve nacvičte do nové kandidátní cesty a v izolovaném režimu
ověřte katalog, audit a schéma:

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m scripts.backup_sourcing_db `
  'D:\ExampleBackups\sourcing-before-release.sqlite3' `
  'D:\ExampleRestore\sourcing-candidate.sqlite3'
```

Rodičovské složky cíle musí předem existovat a cíl včetně souborů SQLite
žurnálu nesmí existovat. Nekopírujte prostě živý SQLite soubor. Ostrou
obnovu provádějte až po zastavení zápisů, ověření kandidáta a schválení
odpovědným správcem.

## Migrace sourcingu v2 → v3

Nový kód vyžaduje schéma v3. Web ani launcher existující v2 automaticky
nemigrují; stabilní vydání v1.1.0 používá svou původní v2. Migraci nejprve
nacvičte na syntetických datech. Ostrá změna vyžaduje schválený provozní
postup a odstavení všech zapisovatelů po dobu zálohování, migrace a ověření.

```powershell
.\.venv\Scripts\python.exe -B -X utf8 -m scripts.migrate_sourcing_db `
  'D:\ExampleData\synthetic-v2.sqlite3' `
  --backup 'D:\ExampleBackups\synthetic-before-v3.sqlite3' --confirm-v3
```

Oba rodičovské adresáře musejí existovat. Záloha musí být nový soubor;
existující cíl se nepřepíše. Backup API zachová i potvrzené transakce WAL.
Migrace kontroluje identitu, strukturu a integritu v2 a v jediné transakci
přidá `is_deleted`, `deleted_at`, `deleted_by`, rozšíří auditní operace o
`delete` a `reactivate` a nastaví user_version=3. Stávající položky zůstanou
aktivní, s původním Item, údaji a časovými značkami. ID, autor, časy,
zdroj a přesný obsah všech starých JSON snímků auditu se zachovají.
Chyba vrátí všechny změny schématu i dat; ověřená záloha zůstane dostupná.
Neznámé vlastní auditní indexy/triggery se neodstraňují potichu: migrace
se zastaví a vyžádá samostatné posouzení. Chybějící databázi nezaloží.

Před povolením zápisů ověřte `PRAGMA user_version` (hodnota `3`), katalog
a audit v režimu čtení v1.1.1. Uchovejte ověřenou předmigrační zálohu v2
a konfiguraci v1.1.0 pro případ [návratu](#návrat-na-v110).

Soft delete i reaktivace běží pod `BEGIN IMMEDIATE`, ověří všechny
`updated_at` verze před zápisem a uloží stav i audit celé dávky atomicky.
Výběr je omezen na 100 položek na požadavek; katalog zobrazuje stránku po
50. Aktivní čtení, exporty a sourcingové kontroly vynechávají odstraněné
záznamy. Historie a pohled Deleted jsou dostupné dál podle stávajících
oprávnění. Hromadný import nesmí automaticky reaktivovat položku.

### Návrat na v1.1.0

1. Zastavte instanci v1.1.1 a všechny zapisovatele. Pokud už v1.1.1
   přijímala zápisy, uchovejte ověřený snímek v3 pro jejich pozdější
   vypořádání. Předmigrační záloha tyto zápisy neobsahuje.
2. Z předmigrační zálohy obnovte [ověřeného kandidáta](#import-a-záloha-sourcingové-databáze)
   v nové cestě. Ověřte `PRAGMA user_version` (hodnota `2`) a ve v1.1.0
   v izolovaném režimu ověřte katalog a historii auditu.
3. Vraťte aplikaci a konfiguraci v1.1.0, nastavte `BOM_SPLIT_DATABASE_PATH`
   na ověřenou databázi v2 a ověřte provoz v režimu čtení před opětovným
   povolením zápisů. U Windows launcheru použijte jeho `database_path`
   podle [konfigurace launcheru](#windows-launcher).

## Diagnostika publikace BOM Revision

Událost `publication_failed` se zapisuje do neveřejného aplikačního logu
s typem systémové výjimky, `errno`, `winerror` a fází
`core.batch_publication` nebo `web.batch_publication`. Uživatelská stránka
zobrazí obecnou chybu publikace. Neúspěšné atomické přejmenování se
automaticky neopakuje.

## Úklid uploadů

Potvrzené uploady jsou soukromé, vázané na vlastníka a expirují po
`BOM_SPLIT_UPLOAD_TTL_SECONDS`. Revize jsou uloženy v `.revisions`,
sourcingové importy v `.sourcing-imports`. Změna kroku neprodlužuje TTL.
Naplánujte pravidelný úklid pod stejnou Flask konfigurací a účtem služby:

```powershell
.\.venv\Scripts\python.exe -m flask --app app.web.dev:create_app bom_split cleanup-uploads
```

Pro portál použijte jeho obvyklé `--app` a stejnou konfiguraci jako WSGI
aplikace. Sledujte návratový kód, poslední úspěšný běh a volné místo.
Právě používané uploady a streamované odpovědi se přeskočí a uklidí při
dalším běhu.

## Příprava a provoz v podnikovém portálu

Nasazení ověřujte nejprve v odděleném testovacím prostředí se syntetickou
SQLite, uploady a identitami. Přenášejte pouze soubory sledované Gitem.
Provozní Flask aplikace musí používat spravovaný WSGI server portálu;
Flask vývojový server patří jen k místnímu náhledu.

Před schválením nasazení správce potvrdí:

- importní název, místo registrace Blueprintu, URL prefix a položku navigace;
- ověřenou identitu, oprávnění k modulu i sourcing editaci, CSRF relaci
  sdílenou všemi workery a správného auditního autora;
- rodičovskou šablonu, CSP, same-origin statické soubory a chování motivu;
- verze Pythonu, Flasku a SQLite, WSGI procesy/vlákna, proxy limity,
  časové limity a maximální velikosti ověřené na cílovém prostředí;
- při nasazení na Linux ověřte dostupnost `renameat2(RENAME_NOREPLACE)`
  v C knihovně i jeho podporu na konkrétním cílovém souborovém systému pod
  účtem služby. Revizní export tuto operaci vyžaduje pro atomické zveřejnění
  bez přepsání existujícího cíle; bez ověření jej na daném úložišti nenasazujte;
- oddělené produkční a testovací cesty pro databázi, uploady, pracovní
  soubory a zálohy; oprávnění, zamykání a atomické operace cílového úložiště;
- účet a interval úklidu, TTL, retenční pravidla, monitoring záloh,
  vlastníka obnovy a schválený postup [návratu na v1.1.0](#návrat-na-v110).

Ověřte také zákaz přístupu neoprávněných identit, read-only režim,
konflikty souběžných zápisů, bezpečnost CSRF a vlastnictví uploadů.
Automatické integrační scénáře používají syntetické vstupy a lze je spustit
vyhrazeným runnerem:

```powershell
.\.venv\Scripts\python.exe -B scripts\run_tests.py -q tests\test_portal_integration.py
```

Interní nastavení konkrétního firemního portálu není součástí tohoto
repozitáře; před produkčním nasazením musí správce ověřit jeho adaptéry,
limity a úložiště.
