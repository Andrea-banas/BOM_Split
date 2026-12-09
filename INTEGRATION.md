# Integrace modulu BOM Split do Flask portálu

BOM Split se registruje jako Blueprint `bom_split` do existující Flask aplikace. Úvodní stránka obsahuje karty **New BOM Split**, **BOM Revision** a **Sourcing Database**. **New BOM Split** otevírá nahrávání Oracle TSV a **Sourcing Database** otevírá katalog a audit. **BOM Revision** přijímá aktuální Oracle TSV a předchozí sešity a nabídne oceněné revize a společný report. Chování popisuje [REVISION_SPEC.md](REVISION_SPEC.md).

## Instalace a místní náhled

- Python 3.11 nebo novější a SQLite 3.35 nebo novější z modulu `sqlite3`. Verzi SQLite ověřte v běhovém prostředí portálu pomocí `python -c "import sqlite3; print(sqlite3.sqlite_version)"`.
- Běhové závislosti jsou Flask `>=3.1,<3.2` a openpyxl `>=3.1,<4`. Jinja2, Werkzeug a Click dodává Flask. Pro testy je potřeba pytest `>=8.4,<10`. Použijte omezení z `requirements.txt` a otestujte je společně se závislostmi portálu.
- Pro export ani správu sourcingu nejsou potřeba externí služby, přístup k internetu ani AI.

Z adresáře projektu spusťte:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m flask --app app.web.dev:create_app run --host 127.0.0.1 --port 5000
```

Otevřete `http://127.0.0.1:5000/bom-split/`. Lokální továrna poskytuje syntetickou vývojovou identitu pouze pro loopback. Tento režim je určený pro lokální práci a testování.

Pro místní ověření kroku Validation nastavte před spuštěním absolutní cestu k existující testovací databázi v2. Volitelný druhý řádek povolí opravy v lokálním náhledu. Použijte ho pouze s testovací databází.

```powershell
$env:BOM_SPLIT_DATABASE_PATH = 'D:\ExampleData\BOMSplit\sourcing-test.sqlite3'
$env:BOM_SPLIT_DEV_ALLOW_SOURCING_EDIT = '1'
```

Bez databáze je místní náhled dostupný s upozorněním na konfiguraci.

### Windows launcher

Jediný desktopový zástupce **BOM Split** spouští `scripts/windows_console_launcher.ps1` ve viditelném okně Windows PowerShell. Skript používá připravenou `.venv` a ověřený Python launcher; aplikace běží na `127.0.0.1:5000` bez debuggeru a automatického reloadu. Připravenost ověřuje místním požadavkem s autentizovanou odpovědí. Stejnou instanci rozpozná podle projektu, cest, režimu editace a otisku obsahu Python souborů, šablon, statických souborů a pomocných launcher skriptů při startu. Upravené, přidané nebo odstraněné soubory se projeví i bez Gitu. Nový server načítá Python zdroj bez použití dříve zkompilované cache. Enter v okně zástupce požádá ověřenou instanci o bezpečné ukončení.

`Start_BOM_Split.cmd` a `Stop_BOM_Split.cmd` zůstávají servisními nástroji. Stop ověří projekt a konkrétní relaci běžícího serveru podepsanou výzvou přes loopback a ukončení si vyžádá přímo od této instance. Identifikace a ukončení nepoužívají PID. Ověřený server odmítne nové pracovní požadavky a dokončí přijaté požadavky včetně streamů. Při delším čekání nástroj po 60 sekundách zobrazí stav a server pokračuje v dokončování. Po úpravě kódu či konfigurace použijte **Stop → Start**. Starší launcher bez tohoto ovládacího rozhraní vyžaduje ukončení prostřednictvím jeho původního ovládání.

Pokud chcete použít samostatnou testovací SQLite, uložte vedle launcheru lokální, Gitem ignorovaný soubor `bom-split.local.toml`. Použijte běžné absolutní cesty mimo projekt:

```toml
database_path = 'D:\ExampleQA\synthetic.sqlite3'
upload_dir = 'D:\ExampleQA\private-uploads'
allow_sourcing_edit = false
```

Jiná databáze vyžaduje samostatný adresář uploadů mimo výchozí. Launcher ověřuje existující schéma v2 bez zápisu a přidává prefix `\\?\` pouze cestě uploadů. SQLite používá běžnou cestu. Databáze pouze pro čtení se dá použít k validaci. Nastavení `allow_sourcing_edit = true` povolí lokální editaci jen tam, kde ji umožňuje souborový systém.

Testy spouštějte přes `python scripts/run_tests.py`. Ve Windows runner používá krátký vyhrazený kořen `C:\BST`, jinde adresář `BST` v systémovém dočasném umístění. Chybějící kořen vytvoří při prvním spuštění a označí vlastnickou značkou. Pokud už cesta existuje, ale značka chybí nebo je neplatná, runner ji odmítne a ponechá beze změny; složku ručně nemažte bez předchozí kontroly. Pro každý běh vytvoří jediný jedinečný podadresář a odstraní pouze ten pomocí prefixu rozšířených cest, i při selhání pytestu. Nepředávejte vlastní `--basetemp` a nemažte sdílené nebo ručně pojmenované testovací složky. Prefix `\\?\` se používá pro testovací uploady stejně jako v launcheru; cesta SQLite zůstává standardní.

Vývojové nastavení launcheru je určeno pro Windows. Na Linuxu lze dál spouštět lokální Flask náhled ručně s běžnými absolutními cestami.

## Příprava vydání a registrace v portálu

1. Připravte oddělené testovací prostředí portálu se syntetickou databází, vlastním pracovním adresářem a testovacími identitami. Ověřte kompatibilitu závislostí a proces nasazení na konkrétním testovaném commitu.
2. Přeneste pouze soubory sledované Gitem. Pokud portál používá vlastní balíček `app`, umístěte sledovaný obsah složky `app/` modulu pod jedinečný importní název, například `bom_split_module/`, se zachováním složek `core/`, `web/templates/` a `web/static/`. Registraci potom importujte z `bom_split_module.web.bom_split`. Pro příkazy z `scripts/` používejte samostatný checkout vydání a jeho vlastní Python prostředí. Nekopírujte pracovní složku se skutečnými daty.
3. V portálu nastavte místní provozní cesty, připojte šablonu a adaptéry a přidejte odkaz do navigace TPS. Vývojovou továrnu `app.web.dev:create_app` do portálu neregistrujte.

V místě, kde portál registruje své Blueprinty, přidejte následující volání. Názvy služeb identity a oprávnění v příkladu jsou syntetické. Nahraďte je skutečnými adaptéry portálu.

```python
from app.web.bom_split import create_blueprint

portal_app.config.update(
    BOM_SPLIT_DATABASE_PATH=r"D:\ExampleData\BOMSplit\sourcing.sqlite3",
    BOM_SPLIT_UPLOAD_DIR=r"D:\ExampleData\BOMSplit\uploads",
    BOM_SPLIT_UPLOAD_MAX_BYTES=25 * 1024 * 1024,
    BOM_SPLIT_UPLOAD_TTL_SECONDS=3600,
    BOM_SPLIT_REVISION_MAX_WORKBOOKS=12,
    BOM_SPLIT_REVISION_MAX_BYTES=192 * 1024 * 1024,
    BOM_SPLIT_REVISION_XLSX_MAX_BYTES=64 * 1024 * 1024,
    BOM_SPLIT_REVISION_UNPACKED_MAX_BYTES=512 * 1024 * 1024,
    BOM_SPLIT_DEPLOYMENT_ROOT=r"D:\ExamplePortal\releases",
    BOM_SPLIT_BASE_TEMPLATE="portal/example_shell.html",
)

portal_app.register_blueprint(create_blueprint(
    url_prefix="/tps/bom-split",
    resolve_identity=lambda: example_identity_service.current_user_id(),
    has_permission=lambda actor: example_policy.allows(actor, "bom_split.view"),
    has_sourcing_edit_permission=lambda actor: example_policy.allows(actor, "bom_split.sourcing.edit"),
    issue_csrf_token=lambda: example_csrf.issue_token(),
    validate_csrf_token=lambda token: example_csrf.is_valid(token),
))
```

- `resolve_identity()` vrací stabilní neprázdný identifikátor uživatele z ověřeného serverového kontextu nebo `None`.
- `has_permission(actor)` vrací `True`, pokud má identita přístup k modulu. Chybějící adaptér, neověřená identita, zamítnutí nebo selhání adaptéru vrátí HTTP 403. Kontrola se vztahuje i na statické soubory modulu.
- V autorizovaném požadavku Blueprintu získá budoucí audit autora funkcí `current_actor()` z `app.web.bom_split`. Adaptér identity musí používat ověřenou relaci portálu. Formulářová pole, parametry URL a klientské hlavičky nejsou zdrojem auditní identity.
- Prefix nastavuje `url_prefix`, výchozí hodnota je `/bom-split`. Při standardní registraci přidejte položku **TPS → BOM Split** do navigace portálu s odkazem `url_for("bom_split.index")`.
- Ukázka používá hodnoty `portal_app.config`. Portál načítá cestu k souborům a další nastavení vlastním způsobem. Proměnné prostředí `BOM_SPLIT_DATABASE_PATH`, `BOM_SPLIT_UPLOAD_DIR` a `BOM_SPLIT_DEV_ALLOW_SOURCING_EDIT` automaticky načítá jen místní vývojová továrna.

## Šablona a styl

`BOM_SPLIT_BASE_TEMPLATE` označuje šablonu dostupnou v Jinja prostředí portálu. Musí poskytnout tři bloky:

- `title` pro titulek dokumentu.
- `head` pro metadatovou a stylovou část. Modul zachovává obsah tohoto bloku a připojuje svůj lokální CSS soubor.
- `content` pro hlavní obsah uvnitř stávajícího rozložení portálu.

Pokud portál používá jiné názvy bloků, připojte tenkou nadřazenou šablonu, která je namapuje. Samostatná šablona `bom_split/local_base.html` slouží jako výchozí jednoduchý obal. Navigaci, sidebar, přihlášení a přepínání motivu zajišťuje portál.

Styly jsou omezené na namespace `.bom-split`. Modul respektuje `data-theme="light"` a `data-theme="dark"` na nadřazeném prvku. Bez této volby se řídí systémovým motivem. Portál může na svém obalu nastavit vlastní hodnoty proměnných `--bom-split-background`, `--bom-split-surface`, `--bom-split-text`, `--bom-split-muted`, `--bom-split-border`, `--bom-split-accent`, `--bom-split-accent-background`, `--bom-split-font` a `--bom-split-radius`.

Prohlížeč načítá lokální JavaScript jako moduly ze stejného původu. Ověřte, že politika CSP portálu umožňuje tyto soubory a jeho vlastní formuláře. Modul nevyžaduje `unsafe-inline` ani externí CDN.

## Nahrávání Oracle TSV

- `BOM_SPLIT_UPLOAD_DIR` nastavte na existující absolutní cestu k soukromé zapisovatelné složce. Složka se nesmí překrývat s kořenem nasazení ani veřejnou složkou. Přístup k ní má mít pouze účet služby a správce. Při použití více procesů stejné instance musí mít přístup ke stejnému adresáři a souborovým zámkům operačního systému.
- `BOM_SPLIT_UPLOAD_MAX_BYTES` omezuje samotný TSV, výchozí hodnota je 25 MiB. Modul omezuje také velikost požadavku před načtením multipart formuláře. Pokud je limit portálu nebo proxy přísnější, uplatní se i ten.
- Revize používají podadresář `.revisions` uvnitř `BOM_SPLIT_UPLOAD_DIR` a stejný interval expirace. `BOM_SPLIT_REVISION_MAX_WORKBOOKS` omezuje počet XLSX na 12. `BOM_SPLIT_REVISION_XLSX_MAX_BYTES` omezuje každý XLSX na 64 MiB a `BOM_SPLIT_REVISION_MAX_BYTES` omezuje všechny vstupy v dávce na 192 MiB. `BOM_SPLIT_REVISION_UNPACKED_MAX_BYTES` omezuje součet rozbalených XLSX na 512 MiB. Hodnoty jsou výchozí. TSV podléhá společnému TSV limitu. Modulu musí vyhovět také limity portálu, WSGI serveru a proxy pro velikost požadavku, počet částí multipart a čas zpracování.
- Před zahájením revizního exportu modul ověří otisky vstupů. Celá dávka používá jeden čtecí snímek sourcingu. XLSX, společný report a ZIP se zveřejní jednou operací ve složce uploadu. Pro Linux ověřte před nasazením `renameat2(RENAME_NOREPLACE)` v knihovně C a na konkrétním cílovém souborovém systému. Úložiště musí poskytovat stejné souborové zámky všem procesům instance. Sdílené nebo síťové úložiště použijte až po ověření zámků i atomického přejmenování na cílovém prostředí.
- `BOM_SPLIT_UPLOAD_TTL_SECONDS` udává životnost potvrzeného uploadu od uložení, výchozí hodnota je 3 600 sekund. Při otevření expirovaného uploadu se soubor odstraní. Pro automatický úklid naplánujte pod účtem služby pravidelný běh příkazu níže se stejnou Flask konfigurací. Sledujte jeho návratový kód, poslední úspěšný běh a volné místo. Právě používané uploady, včetně probíhajících stahování, příkaz přeskočí a zpracuje je při dalším běhu.
- `issue_csrf_token()` vrací token svázaný s aktuální relací. `validate_csrf_token(token)` vrací `True` po jeho ověření proti téže relaci. Modul používá formulářové pole `csrf_token` a vyžaduje oba adaptéry. Pokud portál validuje token i globálně, připojte adaptéry k téže ochraně a zachovejte její nastavení. Lokální náhled má vlastní vývojovou relaci.
- Po validaci upload přesměruje do Groups se serverem vygenerovaným ID. V záhlaví Groups je původní jméno. Uložený soubor má pevný interní název a původní bajty. Při výměně server ověří vlastníka a verzi skupin. Původní upload včetně skupin vyřadí až po úspěšné validaci nového TSV.
- Upload ověřuje také hlavičky `Description` ve sloupci C a `Type` ve sloupci E. Pokud normalizovaný Item označuje více kořenů s `Level = 1`, souhrn označí všechny jeho výskyty jako **Ambiguous**. Upload pokračuje, pokud existuje alespoň jeden jednoznačný kořen. Krok Groups výběr nejednoznačného Item odmítne.
- Příkaz úklidu odstraňuje i osiřelé adresáře `.pending-<UUID>`. Běžící upload drží zámek operačního systému od vytvoření do zveřejnění nebo odstranění adresáře. Ukončením procesu se zámek uvolní. Úložiště musí podporovat souborové zámky mezi procesy. Případné adresáře se starším formátem jména `.pending-*` bez UUID správce uklidí až po zastavení všech procesů starého sestavení, protože tato sestavení zámek nepoužívají.

```powershell
python -m flask --app app.web.dev:create_app bom_split cleanup-uploads
```

V portálu použijte jeho běžný parametr `--app`. Pro místní náhled stačí nastavit `BOM_SPLIT_UPLOAD_DIR` podle [README](README.md).

## Seskupování sestav

- **Full BOM Split** potvrdí všechny jednoznačné kořeny v pořadí TSV a pokračuje rovnou do Validation. Podmínkou je, aby každý řádek patřil do některé sestavy Level 1. Režim sdílí zámek, kontrolu vlastníka, CSRF, verzování a expiraci se skupinovým výběrem. Vytvoří jeden XLSX s krátkým identifikátorem uploadu. Dosavadní ruční rozpracování je možné znovu potvrdit přes **Split by groups**.

- **Continue to validation** ověří skupiny, uloží jejich výběr a rovnou otevře Validation. Krok vyžaduje stejného vlastníka a platný upload. Všechny změny používají stávající ochranu CSRF. Návrat přes **Back to Groups** zachová výběr.
- Nový výběr začíná se třemi prázdnými skupinami. Přetažení i klávesnicové ovládání používají stejné POST operace serveru. Server ověřuje výběr stávajícím jádrem BOM. Kořen může být ve více skupinách, v každé nejvýše jednou. Potvrzení prázdné skupiny vynechá a vyžaduje alespoň jednu neprázdnou skupinu s platným názvem výstupu. Názvy se nesmí vzájemně překrývat podle pravidel Excel exportu.
- Rozpracované i potvrzené skupiny se ukládají atomicky do `groups.json` vedle příslušného souboru TSV. Změny i úklid používají stejný souborový zámek. Formulář se starší verzí stavu dostane odpověď HTTP 409. Odstranění nebo expirace uploadu odstraní také skupiny a návrat mezi kroky životnost uploadu neprodlužuje.

## Databáze

`BOM_SPLIT_DATABASE_PATH` musí být absolutní cesta k existující SQLite databázi v2 na trvalém úložišti. Uložte ji mimo adresář s aplikací, kořen nasazení, statické složky a prostor pro uploady. `BOM_SPLIT_DEPLOYMENT_ROOT` může vymezit společný kořen všech verzí portálu. Výchozí hranicí je `portal_app.root_path`.

Web při startu databázi nezakládá ani nemigruje. Pro editaci potřebuje účet služby zápis do databáze i jejího nadřazeného adresáře pro soubory žurnálu. V režimu čtení přístup k modulu zůstává, pokud účet může databázi číst. Pro produkci a testy zřiďte různé úložné kořeny. Používejte místní svazek s ověřeným zamykáním SQLite a atomickými operacemi pro pracovní soubory. Sdílení mezi více hostiteli vyžaduje samostatné ověření konkrétního úložiště.

### Inicializace a import

- Webový **Import Excel** je dostupný jen s oprávněním k editaci sourcingu a funkční ochranou CSRF. Používá existující zapisovatelnou SQLite v2. Náhled je pouze pro čtení. Potvrzení ověří hash uloženého sešitu a v jedné transakci porovná relevantní záznamy se snímkem z náhledu. Audit obsahuje ověřeného autora, původní jméno sešitu a list. Konflikty a neplatné řádky blokují dávku.
- XLSX se ukládá do soukromé složky `.sourcing-imports` pod `BOM_SPLIT_UPLOAD_DIR` s jeho TTL. Limity jsou 8 MiB na soubor, 64 MiB po rozbalení, 256 částí archivu, 200 000 buněk a 16 777 216 znaků v importovaných hodnotách vybraného listu. Limit portálu nebo proxy může být nižší. Dokončení i zrušení soubor odstraní. Příkaz `cleanup-uploads` odstraňuje expirované a osiřelé soubory.

1. Správce vytvoří neveřejné trvalé složky pro databázi a pro zálohy. Přidělí přístup jen účtu služby a schváleným správcům. Dočasným uploadům vyhradí samostatnou zapisovatelnou složku s omezeným přístupem.
2. Pro nový zdroj spusťte import níže s novou cílovou cestou. Import založí SQLite v2 a uloží validovanou dávku s auditní identitou. Samostatnou inicializaci prázdné databáze a pravidla migrace popisuje [README](README.md).
3. Před připojením ověřte návratový kód a počty vložených, neplatných a konfliktních položek. Konflikt nebo neplatný řádek blokuje zápis dávky. Opakované odlišné importy řešte podle schváleného postupu správy databáze.

```powershell
python -m scripts.import_sourcing_db 'D:\ExampleInput\sourcing.xlsx' 'D:\ExampleData\BOMSplit\sourcing.sqlite3' --author 'verified-operator-id'
```

### Kontrola před vydáním

Na čistém checkoutu instalujte závislosti do nového virtuálního prostředí z `requirements.txt` a spusťte `python -m pip check` a `python -m pytest -q`. Běhové prostředí portálu ověřte proti stejným omezením verzí. Na cílovém serveru prověřte atomické přejmenování adresáře, zámky mezi nezávislými WSGI procesy, limit uploadu na proxy a úklid při stahování. Flask vývojový server patří do lokálního náhledu. Pro provoz použijte spravovaný WSGI server stávajícího portálu.

### Záloha, ověření obnovy a aktualizace

1. Zálohujte do nového souboru v neveřejném úložišti podle politiky portálu. Příkaz používá SQLite Backup API, takže zahrne potvrzené transakce dostupné v žurnálu WAL. Ověří SQLite v2 a integritu a odmítne existující cíl. Nespouštějte prosté kopírování samotného živého souboru databáze.
2. Obnovu nacvičte jako vytvoření nového kandidáta stejným příkazem ze zálohy. Ověřte schéma, čitelnost katalogu a historii v izolovaném režimu čtení. Pro ostrou obnovu nejprve zastavte zápisy a zazálohujte aktuální databázi. Přepněte konfiguraci na novou ověřenou cestu s nastavenými oprávněními. Původní databázi a její doprovodné soubory uchovejte podle politiky správce.
3. Před aktualizací zaznamenejte hash původní verze a konfiguraci, vyzkoušejte obnovu a připravte ověřenou zálohu. Aktualizaci nejprve ověřte v odděleném testovacím prostředí. Adresář vydání vyměňujte odděleně od SQLite a uploadů. Po startu zkontrolujte přístup povolených i zakázaných rolí, katalog, audit, jeden syntetický export a příkaz úklidu.
4. Pro návrat spusťte předchozí ověřenou verzi programu se stejnou databází, pokud podporuje její schéma. Pokud schéma nesouhlasí, zvolte správnou ověřenou zálohu a schvalte dopad na zápisy od jejího vytvoření. Migrace se nespouštějí automaticky.

```powershell
python -m scripts.backup_sourcing_db 'D:\ExampleData\BOMSplit\sourcing.sqlite3' 'D:\ExampleBackups\sourcing-before-release.sqlite3'
python -m scripts.backup_sourcing_db 'D:\ExampleBackups\sourcing-before-release.sqlite3' 'D:\ExampleRestore\sourcing-candidate.sqlite3'
```

Před přidáním souborů do Gitu zkontrolujte `git status --short` a `git diff --cached --name-only`. Do repozitáře patří zdrojový kód a testy generující syntetické vstupy. Zálohy, auditní výpisy, firemní data, hesla a soubory s provozní konfigurací ukládejte mimo checkout. `.gitignore` chrání běžné datové přípony a pracovní adresáře při běžném přidávání souborů a nenahrazuje kontrolu obsahu commitu.

## Validace sourcingu

- **Save all** používá pro nový split i revizi stejný dávkový zápis. Server ověří příslušnost položek k aktuální diagnostice a pod zapisovacím zámkem SQLite zkontroluje všechny očekávané verze. Položky a jednotlivé auditní události potvrdí v jedné transakci. Při chybě nebo konfliktu vrátí celou transakci zpět. Po úspěchu znovu ověří celou dávku.

- **Continue to validation** vyžaduje neexpirovaný upload ověřeného vlastníka a potvrzené skupiny. Data se čtou z existující databáze SQLite v2. Názvy kategorií a materiálový typ ověřují stejná pravidla jako export. Počty zahrnují unikátní normalizované Item napříč skupinami. Podrobnosti zachovávají všechny dotčené skupiny, kořeny a původní řádky TSV.
- Validace se řídí stejným pořadím jako export. Nejprve odfiltruje dokumentaci a HSBT, pak ověří sourcing položek potřebných pro hierarchický split včetně pravidel Assemble Secheron a Noble parts.
- Pro editaci musí `has_sourcing_edit_permission(actor)` výslovně vrátit `True`. Bez adaptéru zůstává stránka pro čtení. Jména oprávnění v příkladu registrace jsou syntetická. Zápis i audit proběhnou v jedné transakci a používají ověřeného autora portálu, aktuální verzi skupin a verzi konkrétního sourcingového záznamu. Souběžná změna vrací HTTP 409.
- Po opravě se znovu načte aktuální SQLite a zkontrolují se všechny potvrzené skupiny. Akce **Continue** ověří data na serveru těsně před exportem. Pokud je sourcing neúplný, ponechá uživatele ve Validation s aktuální diagnostikou.
- Potvrzení bezchybného výsledku v prohlížeči vyžaduje aktuální stav z validace na serveru. Při nevyřešeném konfliktu nebo nepotvrzeném zápisu zůstane otevřená tabulka s rozepsanými hodnotami a **Continue** je zablokované.
- Při založení položky s více variantami Description a Type musí uživatel vybrat dvojici z konkrétního řádku Oracle TSV. Server ověří výběr proti aktuální diagnostice. Při opravě existující položky se Description a Type v databázi zachovají.

## Webový export a stahování

- Export používá stejnou funkci jako CLI. Validace a export pracují se stejným čtecím snímkem zdrojových záznamů SQLite. Ceny se čtou z nahraného Oracle TSV. Chybná cena zastaví celou dávku.
- Výstup je uložený vedle TSV v soukromém adresáři příslušného uploadu. Stávající souborový zámek brání souběžnému generování a publikace celého adresáře zpřístupní XLSX i případný ZIP najednou. Opakované požadavky se stejnou verzí skupin a stejným sourcingem znovu použijí dokončenou dávku.
- Zobrazení výsledků i stažení vždy vyžaduje oprávnění k modulu, platný upload aktuálního vlastníka a odpovídající verzi skupin. Změna skupin zneplatní předchozí odkazy. Expirace, odstranění a výměna uploadu odstraní i jeho výstupy a pracovní soubory.
- Generování probíhá v jednom požadavku. Na cílovém hardwaru změřte největší běžný TSV, počet souběžných skupin, paměť a dobu exportu. Podle toho nastavte limit těla požadavku, časové limity aplikačního serveru i proxy a kapacitu pracovní složky. Počítejte s místem na pracovní XLSX, finální soubory a ZIP. Intervalu úklidu a TTL přizpůsobte reálnou délku zpracování a stahování. Příkaz `cleanup-uploads` uklízí oba pracovní postupy při pravidelném spouštění plánovačem portálu. U revize plánujte prostor i na soukromé kopie vstupů, mezisoubory, výstup a samostatný ZIP.

## Katalog sourcingu a audit

- Záložky **Database** (`/sourcing`) a **Audit history** (`/sourcing/audit`) pod prefixem Blueprintu vyžadují oprávnění k modulu. Čtení používá existující SQLite v2 bez inicializace nebo migrace. Katalog i audit načítají výsledky po stránkách na serveru. Počet v auditu uvádí počet událostí, jedna událost může zobrazit více změněných polí.
- Přidání a editace vyžadují `has_sourcing_edit_permission(actor)`, platný CSRF token a zapisovatelnou databázi. Zápisy používají `SourcingEditor` a stejný transakční audit jako **Sourcing Validation**. Audit autora převezme z identity portálu. Editace kontroluje verzi `updated_at` uvnitř transakce. Zastaralá verze vrací HTTP 409 a aktuální hodnoty pro porovnání.
- V lokálním náhledu `BOM_SPLIT_DEV_ALLOW_SOURCING_EDIT=0` povolí čtení katalogu a auditu a blokuje zápisy. Pro ruční testy editace používejte syntetickou databázi a samostatné nastavení na portu 5000. Časy auditu a hranice kalendářních filtrů jsou v UTC. U auditních zdrojů z importu se zobrazí jméno sešitu a list, absolutní cesta zůstává jen v databázi.

## Co musí potvrdit správce portálu

- Místo registrace, importní název modulu, URL prefix včetně případného prefixu proxy a položku navigace TPS.
- Zdroj ověřené identity, formát stabilního auditního identifikátoru, skutečná oprávnění pro přístup a editaci, chování při odebrání role a vlastníka přidělování oprávnění.
- Portálovou ochranu CSRF včetně názvu pole, vydání tokenu a jeho ověřování vůči relaci ve všech workerech. Dále šablonu, její bloky, motiv, CSP a pravidla pro servírování statických souborů stejného původu.
- Cílové verze Pythonu, SQLite a Flasku, typ WSGI serveru, počet procesů a vláken, limity uploadu a časové limity serveru i proxy. Potvrdit měřením povolenou velikost TSV, dávky a souběh na cílovém systému.
- Oddělené cesty databáze, uploadů, případných dočasných souborů WSGI/proxy a záloh pro produkci a testy. Potvrdit typ svazku, zámky mezi procesy, atomické operace, volné místo, vlastníka, přístupová práva a vyloučení z veřejného servírování.
- Účet provozu a plánovače, interval a monitoring úklidu, TTL, retenční pravidla, četnost a umístění záloh. Potvrdit vlastníka obnovy, termín zkoušky obnovy a schvalování návratu k předchozí verzi.
- Schválený release postup, testovací prostředí, výchozí schéma databáze a importní zdroj, provozní kontakty a způsob ověření po aktualizaci. Před nasazením potvrdit zacházení s firemními soubory v logování, zálohách a repozitáři.

Adaptéry a šablona byly ověřeny se syntetickou Flask aplikací. Interní konfigurace portálu nebyla k dispozici. Automatickou simulaci lze zopakovat příkazem `python -m pytest -q -s tests/test_portal_integration.py`. Pokrývá oddělené relace, CSRF hostitele, vlastníka uploadu, souběh exportu a změn sourcingu, úklid při stahování a obnovu ze snímku SQLite. Menší ruční test v prohlížeči lze spustit po nastavení syntetické databáze v2 a soukromé složky pro uploady:

```powershell
$env:BOM_SPLIT_DATABASE_PATH = 'D:\ExampleQA\synthetic.sqlite3'
$env:BOM_SPLIT_UPLOAD_DIR = 'D:\ExampleQA\uploads'
$env:PYTHONPATH = Join-Path (Get-Location) 'tests'
python -m flask --app portal_simulation:create_browser_app run --host 127.0.0.1 --port 5002
```

Simulace je dostupná na `http://127.0.0.1:5002/tps/tools/oracle-bom/`. Pro ruční práci poskytuje syntetickou identitu s právem editace pouze na loopbacku.
