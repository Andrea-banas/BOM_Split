# Integrace modulu BOM Split do Flask portálu

BOM Split se registruje jako Blueprint `bom_split` do existující Flask aplikace. Úvodní stránka obsahuje karty **New BOM Split**, **BOM Revision**, **BOM Inspection** a **Sourcing Database**. **New BOM Split** otevírá nahrávání Oracle TSV a **Sourcing Database** otevírá katalog a audit. **BOM Revision** a **BOM Inspection** mají stav **Not available yet**.

## Instalace a místní náhled

Projekt vyžaduje Python 3.11 nebo novější. Podporovaná větev je Flask 3.1.x. Jinja2 dodává Flask jako svou závislost. Z adresáře projektu spusťte:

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

## Registrace v portálu

V místě, kde portál registruje své Blueprinty, přidejte následující volání. Názvy služeb identity a oprávnění v příkladu jsou syntetické. Nahraďte je skutečnými adaptéry portálu.

```python
from app.web.bom_split import create_blueprint

portal_app.config.update(
    BOM_SPLIT_DATABASE_PATH=r"D:\ExampleData\BOMSplit\sourcing.sqlite3",
    BOM_SPLIT_UPLOAD_DIR=r"D:\ExampleData\BOMSplit\uploads",
    BOM_SPLIT_UPLOAD_MAX_BYTES=25 * 1024 * 1024,
    BOM_SPLIT_UPLOAD_TTL_SECONDS=3600,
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

## Šablona a styl

`BOM_SPLIT_BASE_TEMPLATE` označuje šablonu dostupnou v Jinja prostředí portálu. Musí poskytnout tři bloky:

- `title` pro titulek dokumentu.
- `head` pro metadatovou a stylovou část. Modul zachovává obsah tohoto bloku a připojuje svůj lokální CSS soubor.
- `content` pro hlavní obsah uvnitř stávajícího rozložení portálu.

Pokud portál používá jiné názvy bloků, připojte tenkou nadřazenou šablonu, která je namapuje. Samostatná šablona `bom_split/local_base.html` slouží jako výchozí jednoduchý obal. Navigaci, sidebar, přihlášení a přepínání motivu zajišťuje portál.

Styly jsou omezené na namespace `.bom-split`. Modul respektuje `data-theme="light"` a `data-theme="dark"` na nadřazeném prvku. Bez této volby se řídí systémovým motivem. Portál může na svém obalu nastavit vlastní hodnoty proměnných `--bom-split-background`, `--bom-split-surface`, `--bom-split-text`, `--bom-split-muted`, `--bom-split-border`, `--bom-split-accent`, `--bom-split-accent-background`, `--bom-split-font` a `--bom-split-radius`.

## Nahrávání Oracle TSV

- `BOM_SPLIT_UPLOAD_DIR` nastavte na existující absolutní cestu k soukromé zapisovatelné složce mimo kořen nasazení a veřejné složky. Přístup k ní má mít pouze účet služby a správce. Při použití více procesů stejné instance musí mít přístup ke stejnému adresáři.
- `BOM_SPLIT_UPLOAD_MAX_BYTES` omezuje samotný TSV, výchozí hodnota je 25 MiB. Modul omezuje také velikost požadavku před načtením multipart formuláře. Pokud je limit portálu nebo proxy přísnější, uplatní se i ten.
- `BOM_SPLIT_UPLOAD_TTL_SECONDS` udává životnost potvrzeného uploadu od uložení, výchozí hodnota je 3 600 sekund. Při otevření expirovaného uploadu se soubor odstraní. Pro úklid souborů, ke kterým se uživatel nevrátí, naplánujte pod účtem služby pravidelný běh příkazu níže se stejnou Flask konfigurací.
- `issue_csrf_token()` vrací token svázaný s aktuální relací. `validate_csrf_token(token)` vrací `True` po jeho ověření proti téže relaci. Modul používá formulářové pole `csrf_token` a vyžaduje oba adaptéry. Pokud portál validuje token i globálně, připojte adaptéry k téže ochraně a zachovejte její nastavení. Lokální náhled má vlastní vývojovou relaci.
- Po validaci upload přesměruje do Groups se serverem vygenerovaným ID. V záhlaví Groups je původní jméno. Uložený soubor má pevný interní název a původní bajty. Při výměně server ověří vlastníka a verzi skupin. Původní upload včetně skupin vyřadí až po úspěšné validaci nového TSV.
- Upload ověřuje také hlavičky `Description` ve sloupci C a `Type` ve sloupci E. Pokud normalizovaný Item označuje více kořenů s `Level = 1`, souhrn označí všechny jeho výskyty jako **Ambiguous**. Upload pokračuje, pokud existuje alespoň jeden jednoznačný kořen. Krok Groups výběr nejednoznačného Item odmítne.
- Příkaz úklidu odstraňuje i osiřelé adresáře `.pending-<UUID>`. Běžící upload drží zámek operačního systému od vytvoření do zveřejnění nebo odstranění adresáře. Ukončením procesu se zámek uvolní. Úložiště musí podporovat souborové zámky mezi procesy. Případné adresáře se starším formátem jména `.pending-*` bez UUID správce uklidí až po zastavení všech procesů starého sestavení, protože tato sestavení zámek nepoužívají.

```powershell
python -m flask --app app.web.dev:create_app bom_split cleanup-uploads
```

V portálu použijte jeho běžný parametr `--app`. Pro místní náhled stačí nastavit `BOM_SPLIT_UPLOAD_DIR` podle [README](README.md).

## Seskupování sestav

- **Continue to validation** ověří skupiny, uloží jejich výběr a rovnou otevře Validation. Krok vyžaduje stejného vlastníka a platný upload. Všechny změny používají stávající ochranu CSRF. Návrat přes **Back to Groups** zachová výběr.
- Nový výběr začíná se třemi prázdnými skupinami. Přetažení i klávesnicové ovládání používají stejné POST operace serveru. Server ověřuje výběr stávajícím jádrem BOM. Kořen může být ve více skupinách, v každé nejvýše jednou. Potvrzení prázdné skupiny vynechá a vyžaduje alespoň jednu neprázdnou skupinu s platným názvem výstupu. Názvy se nesmí vzájemně překrývat podle pravidel Excel exportu.
- Rozpracované i potvrzené skupiny se ukládají atomicky do `groups.json` vedle příslušného souboru TSV. Změny i úklid používají stejný souborový zámek. Formulář se starší verzí stavu dostane odpověď HTTP 409. Odstranění nebo expirace uploadu odstraní také skupiny a návrat mezi kroky životnost uploadu neprodlužuje.

## Databáze

`BOM_SPLIT_DATABASE_PATH` musí být absolutní cesta k existující SQLite databázi v2 na trvalém zapisovatelném úložišti. Uložte ji mimo adresář s aplikací a mimo kořen nasazení. `BOM_SPLIT_DEPLOYMENT_ROOT` může vymezit společný kořen všech verzí portálu. Výchozí hranicí je `portal_app.root_path`.

Načtení stránky pouze ověří schéma v režimu čtení. Vytvoření a migraci databáze provádí správce samostatně podle [README](README.md). Databázový soubor i rodičovská složka musí umožnit zápis budoucímu procesu portálu. Složka musí přežít výměnu nasazené verze a mít nastavené zálohování. Chybná konfigurace se zobrazí jako obecná diagnostika bez cesty, obsahu databáze nebo výpisu výjimky.

## Validace sourcingu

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
- Generování probíhá v jednom požadavku. Při nastavení časových limitů aplikačního serveru a reverzní proxy počítejte s velikostí dávky. Úložiště musí mít volné místo na pracovní XLSX, finální soubory a ZIP. Stávající příkaz `cleanup-uploads` uklízí expirované dávky.

## Katalog sourcingu a audit

- Záložky **Database** (`/sourcing`) a **Audit history** (`/sourcing/audit`) pod prefixem Blueprintu vyžadují oprávnění k modulu. Čtení používá existující SQLite v2 bez inicializace nebo migrace. Katalog i audit načítají výsledky po stránkách na serveru. Počet v auditu uvádí počet událostí, jedna událost může zobrazit více změněných polí.
- Přidání a editace vyžadují `has_sourcing_edit_permission(actor)`, platný CSRF token a zapisovatelnou databázi. Zápisy používají `SourcingEditor` a stejný transakční audit jako **Sourcing Validation**. Audit autora převezme z identity portálu. Editace kontroluje verzi `updated_at` uvnitř transakce. Zastaralá verze vrací HTTP 409 a aktuální hodnoty pro porovnání.
- V lokálním náhledu `BOM_SPLIT_DEV_ALLOW_SOURCING_EDIT=0` povolí čtení katalogu a auditu a blokuje zápisy. Pro ruční testy editace používejte syntetickou databázi a samostatné nastavení na portu 5000. Časy auditu a hranice kalendářních filtrů jsou v UTC. U auditních zdrojů z importu se zobrazí jméno sešitu a list, absolutní cesta zůstává jen v databázi.

## Co musí potvrdit správce portálu

- Místo registrace Blueprintu, finální URL prefix a zařazení do navigace TPS.
- Zdroj ověřené identity a stabilní auditní identifikátor uživatele.
- Skutečný název oprávnění pro přístup k modulu a způsob vyhodnocování politiky.
- Skutečnou šablonu portálu, názvy jejích bloků, způsob předání motivu a případná omezení načítání lokálního CSS.
- Kompatibilitu portálového prostředí s Pythonem a Flaskem, cestu mimo adresář nasazení, práva účtu služby a režim zálohování SQLite.

Adaptéry a šablona byly ověřeny se syntetickou Flask aplikací. Interní konfigurace portálu nebyla k dispozici.

## Potvrzená pravidla budoucích revizí BOM

- Vstupem je právě jeden nový Oracle TSV a jeden nebo více předchozích sešitů BOM Split XLSX. Počet sešitů v dávce není pevně stanoven.
- Každý vstupní XLSX se zpracuje samostatně proti stejnému TSV. Kořenové sestavy se automaticky převezmou z příslušného vstupního sešitu.
- Pro každý vstupní XLSX vznikne nový BOM Split včetně COST. Revize v názvu každého výstupu se zvýší o jednu oproti jeho vlastnímu vstupu. Původní soubory se nepřepisují.
- Každý výstupní sešit zachová všechny revizní listy ze svého vstupu a přidá vlastní list `Revision_Axx` s jedinou anglickou tabulkou.
- Tabulka porovnává výhradně výsledné listy `Sourcing` příslušného předchozího a nového exportu. Uvádí pouze `ADD` pro novou položku, `DISABLE` pro odstraněnou položku a `CHANGE` pro změnu celkového množství ve výsledném Splitu. Nezměněné položky ani změny odstraněných podstromů se v tabulce nezobrazují.
- Ceny se aktualizují v rámci COST. Cenové změny nedostávají samostatný záznam v revizní tabulce.

### Revision Report Generator

- Report vychází ze skutečných změn výsledného Splitu. Uživatel nastaví **Destination** na **Prague**, **USA** nebo **Both**, vybere jednu, více nebo všechny skupiny sestav a může filtrovat akce **ADD**, **DISABLE** a **CHANGE**. Náhled se automaticky aktualizuje podle výběru. Přesné přiřazení sourcingových kategorií k lokalitám bude ještě potvrzeno.
- Report začíná anglickým úvodem e-mailu. Každá skupina má vlastní nadpis s čísly kořenových sestav, čísla původní a nové revize a samostatnou tabulku se sloupci **Action**, **Item**, **Description** a **Qty**.
- **ADD** je zeleně a uvádí nové množství. **DISABLE** je červeně a buňka **Qty** zůstává prázdná. **CHANGE** je žlutě a uvádí pouze nové množství ve formátu `→ 15`.
- **Copy report** zkopíruje formátovaný HTML report s tabulkami pro vložení do Outlooku. K dispozici bude také záložní textová varianta.
- Report neobsahuje ceny. Filtry ovlivňují pouze náhled a kopírovaný report. Obsah výsledných Excelů zůstává stejný.
