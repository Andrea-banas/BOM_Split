# Ověření v1.1.1 – úkol 1.08a a navazující 1.08b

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

## Navazující úkol 1.08b – Soft Delete

Výchozí commit `d0b453f`, stejná větev a PR #24. Vývoj, migrace a všechny
zápisové testy používají výhradně syntetická data. Skutečná databáze v2
nebyla migrována ani upravena; její integrita se kontroluje porovnáním hashe.

### Rozsah a pravidla

Následující body zachycují původní předání `ba67fe8`; navazující úpravy
rozhraní a aktuální chování jsou v závěrečném oddílu tohoto protokolu.

- Schéma v3 doplňuje stav odstranění, čas a autora. Operace delete/reactivate
  rozšiřují audit; existující ID a přesné JSON snímky v2 zůstávají zachované.
- Aktivní katalog, vyhledávání a sourcingové kontroly vynechávají odstraněné
  položky. Data a historie zůstávají přístupné v Deleted a Audit history.
- Individuální checkboxy a Select all vybírají aktuální stránku. Počet je
  na Delete selected / Reactivate selected. Zápis následuje po jediné
  serverové potvrzovací stránce. Zachovávají se CSRF, oprávnění a verze.
- Všechny položky a verze se ověří pod write lockem před změnami; položky
  i jejich audit se uloží celé, nebo se celá transakce vrátí.
- Import odmítne odstraněný Item i se shodnými údaji či --update-existing.
  Vyžaduje samostatnou potvrzenou reaktivaci a nový importní náhled.
- Web nepřevádí existující v2 automaticky. Explicitní migrace vyžaduje
  novou ověřenou zálohu a --confirm-v3; cizí auditní objekty se nepřepíší.

Uživatelský postup je pouze v [USER_GUIDE.md](../USER_GUIDE.md), provozní
migrace a omezení pouze v [INTEGRATION.md](../INTEGRATION.md#migrace-sourcingu-v2--v3).
Pojmenování exportů a mechanismus souhrnné diagnostiky se nemění.

### Testy a průběžná selhání

- Nová cílená sada: **35 testů**, v aktuálním cíleném běhu společně
  s revizními parametry **46 prošlo, 0 selhání**, 9,93 s. Zahrnuje audit,
  rollback při chybě druhého řádku, souběžné zapisovatele, oprávnění/CSRF,
  stavové a verzovací konflikty, Noble parts ve sourcingové kontrole,
  webový import, multipart dávku 50 položek, migraci, WAL zálohu a rollback DDL.
  Stavové operace navíc zachovávají i neplatný legacy sourcing, prázdné
  hodnoty a bílé znaky v auditních snímcích; nepoužívají čištění dat.
- Prvních 45 dosavadních testů databáze/katalogu/importu prošlo.
- V nové testovací fixture byl nejprve chybný název argumentu: 9 selhání,
  19 prošlo. Dva další cílené běhy měly vždy jedno selhání testu importu
  kvůli rozdílným syntetickým metadatům (90, resp. 92 prošlo). Fixture byla
  opravena na skutečně shodné údaje; funkční konflikt importu nebyl oslaben.
- První úplná regrese: **673 prošlo, 2 selhání, 47 podtestů prošlo**.
  Test budoucí nepodporované verze musel po zavedení v3 používat v4.
  Druhé selhání bylo při prvním revizním exportu; test přistoupil k prázdnému
  výsledku bez vypsání issues. Doplněn diagnostický assert, žádný retry ani
  vynechání testu. Příčina tohoto jednorázového selhání nebyla zachycena.
- Následná cílená sada revizního exportu a SQLite exportu: **63 prošlo**,
  37,17 s. Případ prvního exportu se zde neopakoval.
- Další úplný běh před posledním testem legacy hodnot: **675 prošlo,
  0 selhání, 47 podtestů prošlo**, 186,60 s.
- Úplný běh s poslední opravou: **675 prošlo, 1 selhání**, 175,57 s.
  Stávající test `test_each_split_parameter_is_one_event[Sourcing change-…]`
  vrátil `publication_failed`: adresář revizní dávky se nepodařilo atomicky
  zveřejnit. Systémová výjimka se v aplikační diagnostice neuchovává.
  Následný cílený běh 46 testů použil pouze lokální pozorování případného
  OSError, které původní výjimku znovu vyvolá; problém se neopakoval.
  Aplikační publikace, runner, retry ani souhrnná diagnostika se neměnily.
  První pomocný výpis tohoto logu navíc narazil na rozdíl cp1250/UTF-8;
  původní log zůstal zachován, další logování používá explicitně UTF-8.
- Závěrečná úplná regrese nezměněným oficiálním runnerem:
  **676 prošlo, 0 selhání, 47 podtestů prošlo**, 174,27 s.
  Zůstává všech 641 dosavadních testů a přibylo 35 cílených testů soft delete.
  Obě dřívější ojedinělá selhání revizního exportu se zde neopakovala;
  přesná systémová příčina nezdařené publikace zůstává neprokázaná.
- `pip check`: `No broken requirements found.`

Ve skutečném samostatném Chrome byly ověřeny checkboxy, Select all,
počítadlo, hromadné smazání s jedním potvrzením, reaktivace, audit a celý
Import Excel včetně uploadu, read-only náhledu a potvrzeného zápisu.
Zkontrolována i finální šířka checkboxů. První kontrolní CDP klient měl
příliš přísnou kontrolu slovního označení HTTP 101; klient byl opraven,
aplikace se kvůli tomu neměnila. Vlastní procesy a profily byly uklizeny.

### Předané syntetické prostředí

Existující pracovní kopie a venv, loopback port 5002; syntetická editace je
povolená. Prohlížeč má samostatný název session cookie, takže neovlivní
relace ostatních lokálních instancí. Stabilní aplikace ani dosavadní
read-only instance na portu 5001 nebyly přenastaveny nebo migrovány.

Předaný runtime je záměrně ponechán pro uživatele:

```text
C:\BST\r108b-manual-8ilxj_n4\
  synthetic.sqlite3                 syntetická v3 databáze
  uploads\                         soukromé syntetické uploady
  demo-import.xlsx                  nový Item pro ruční import
  demo-deleted-import.xlsx          konflikt s odstraněným Item
  serve_demo.py, config.json        lokální bootstrap a jeho konfigurace
  synthetic-only.marker            označení vlastnictví
  instance.json                    verze a identita běžící aplikace
  real-database-protection.json    neveřejný hash skutečné databáze
  targeted-results.log
  full-regression.log
  full-regression-final.log
  full-regression-verified.log
  full-regression-release.log
  targeted-final.log, pip-check.log
  verification.json                ověření finální instance a úklidu
  cleanup-verification.json        seznam uklizených vlastních běhů
  browser-results.log, visual-results.log
  server.stdout.log, server.stderr.log
  catalog.png, import.png
```

Lokální odkazy:
`http://127.0.0.1:5002/bom-split/sourcing` a
`http://127.0.0.1:5002/bom-split/sourcing/import`.
Bootstrap se při předání restartuje z finálního commitu a ověří se jeho
PID, port, cesta modulu, otisk kódu, schéma a editovací režim.

Ukončení pouze této syntetické instance:

```powershell
& '..\.venv\Scripts\python.exe' -B 'C:\BST\r108b-manual-8ilxj_n4\serve_demo.py' --stop
```

Databáze, logy a předané ukázky se při ukončení automaticky nemažou.
Ostatní jednorázové pytest a browserové podadresáře pod C:\BST byly
uklízeny ve finally, včetně selhání; přesný seznam potvrzuje lokální
ověření předání. V Gitu nejsou databáze, sešity, logy ani skutečná data.

Pro nasazení je nutné administrátorsky schválit a provést migraci v2 → v3;
starší aplikaci v1.1.0 nepřipojovat k migrované databázi. Hromadný výběr
se týká aktuální stránky (50 položek; serverový limit 100 na požadavek).

## Dokončení rozhraní 1.08b po praktickém testování

Výchozí commit `ba67fe8`, stejný checkout, venv, PR #24 a syntetická
instance na portu 5002. Databázové schéma, výpočty a jádro soft delete
se nemění. Aktuální uživatelský postup je v [USER_GUIDE.md](../USER_GUIDE.md).

- Odstraněno duplicitní Back to BOM Split; společné Home zůstává.
  Add item a Import Excel jsou vlevo v jedné liště, destruktivní Delete
  selected vpravo. Deleted obsahuje na stejném místě Reactivate selected;
  nepotřebné přidávání a import jsou skryté. Prázdný výběr je deaktivovaný.
- Samostatná potvrzovací šablona byla odstraněna. POST katalogu provede
  operaci přímo a zobrazí katalog s počtem zpracovaných položek. Zachová
  všechny filtry, řazení i dostupnou stránku; zaniklá poslední stránka se
  omezí na nejbližší existující. Není zavedena nová závislost na Flask session
  ani změna integračního kontraktu. Opakování starého POST chrání verze.
- Staré formuláře s krokem preview/confirm jsou odmítnuté, aby zastaralá
  potvrzovací stránka nemohla po aktualizaci spustit jinou operaci.
  Obě POST adresy zachovávají CSRF, oprávnění, validaci výběru a atomický
  zápis s auditem. Kontext katalogu se ověří ještě před změnami.
- Právě jeden vhodný importní list se při načtení automaticky zkontroluje
  proti databázi a zobrazí. Více vhodných listů vyžaduje výběr a Preview.
  Soukromí, vlastnictví, digest, limity, expirace, konflikty i snapshot před
  konečným Import zůstávají. Reload umožní obnovit zastaralý jedno-listový
  náhled. Náhled nemění databázi; import dál vyžaduje výslovný Import.

### Ověření a průběžné problémy UI

- První cílený běh: **103 prošlo, 1 selhání**. Nový test nesprávně očekával
  HTTP 409 při importu bez výběru listu. Dosavadní validace jej odmítá jako
  HTTP 400; opraveno pouze očekávání. Databáze zůstala beze změny.
- Následující cílený běh: **105 prošlo, 0 selhání**, 12,38 s. Zahrnuje
  oba POST endpointy, CSRF, oprávnění, prázdný/duplicitní/stale výběr,
  starý formulář, zachování filtrů a stránkování, multipart 50 položek,
  automatický náhled, nesouvisející listy, více vhodných listů a zastaralý
  importní snapshot.
- První browserový pokus čekal na aktivní položky, ale uživatel při svém
  praktickém testování mezitím všechny původní syntetické položky odstranil.
  Nebyla to chyba UI. Původní stavy byly ponechány; pro další ověření byly
  přidány čtyři vyhrazené syntetické UI-DEMO položky.
- Skutečný Chrome následně ověřil rozložení, světlý/tmavý režim, checkboxy,
  počet a disabled stav, přímé mazání, reaktivaci, filtry, přesně jeden audit
  na operaci, automatický náhled jediného vhodného listu, konečný Import
  i výběr z více listů a Cancel bez zápisu. Vstupní syntetická XLSX cesta
  přesahovala 260 znaků a používala prefix `\\?\`.
- Závěrečné vizuální měření více-listového importu nejprve nedočkalo na
  úplné načtení stránky. Kontrola po `document.readyState === 'complete'`
  nad stejným kódem prošla: spodní okraje Worksheet a Preview jsou shodně
  314,078125 px, deaktivovaný Import má opacity 0,55. Náhled jediného listu
  běžně zobrazuje pouze Cancel a Import; Reload se nabízí při obnově chyby.
  Nové screenshoty byly znovu vizuálně zkontrolovány.
- `pip check`: `No broken requirements found.`

Nové logy a screenshoty jsou ve stávajícím runtime
`C:\BST\r108b-manual-8ilxj_n4`, mimo Git:

```text
ui-targeted.log, ui-targeted-final.log
ui-full-regression.log, ui-pip-check.log
ui-browser-initial.log, ui-browser.log
ui-browser-final.log, ui-visual-final.log
ui-browser-cleanup-initial.json, ui-browser-cleanup.json
ui-browser-cleanup-final.json, ui-visual-cleanup.json
ui-server*.log, ui-verification.json
ui-catalog-active.png, ui-catalog-dark.png
ui-catalog-deleted.png, ui-catalog-deleted-feedback.png
ui-import-upload.png, ui-import-auto-preview.png
ui-import-multiple-sheets.png
```

Jednorázové testovací adresáře a Chrome profily se uklízejí ve finally.
Předaný runtime, syntetická databáze a screenshoty zůstávají záměrně
k ručnímu testování. Skutečná databáze se nemigruje ani neupravuje.

Závěrečná úplná regrese tohoto UI doplnění přes nezměněný
`C:\BST\Run-Pytest.py -q`: **696 testů a 47 podtestů prošlo, 0 selhání**,
248,02 s. Oproti výchozí sadě přibylo 20 scénářů. Zdrojový kód testovaných
funkcí se po zahájení této regrese neměnil. Finální instance se po commitu
znovu načte ze stejné pracovní kopie a venv; kontrolují se commit, otisk,
PID/port, syntetická SQLite, editace, HTTP, CSRF a nezměněný hash reálné DB.

## 1.08c – Souhrnná diagnostika BOM Revision

Základ `2b2ce11`, PR #24. Validace sbírá chyby bezpečně čitelných souborů a nezávislých
listů i buněk. Po chybě zásadní pro interpretaci dat přeskočí navazující
kontroly. Například po chybě v Level nepoužije neúplnou hierarchii pro
párování. Vyhodnocení cen používá dosavadní rozsah podle CostScope.
Chyby publikace a jejich provozní logování popisuje [INTEGRATION.md](../INTEGRATION.md).

- Cílené ověření po opravě předběžné kontroly motivu a rozšíření cenové
  diagnostiky prošlo se 177 testy a 25 podtesty. Poslední běh dotčených
  testů prošel se 114 testy. Jde o překrývající se výběry.
- První cílený běh při doplnění kontroly historie měl 20 selhání.
  Předběžná kontrola potřebovala stejný výchozí motiv jako uložený
  sešit. Další běh po opravě potvrdil i následnou revizi a přenos historie.
- V Chrome na portu 5002 ukázala kombinace jednoho syntetického TSV
  a dvou XLSX šest chyb ve třech souborech. Kontrola ověřila přesné lokace,
  přeskočené kontroly, společné Home a nedostupnost výsledků.
- Soubory `revision-diagnostics-oracle.tsv`,
  `BOM_Sourcing_Split_Diagnostics_first_rev.A00.xlsx`,
  `BOM_Sourcing_Split_Diagnostics_second_rev.A03.xlsx` a snímek
  `revision-diagnostics-summary.png` jsou v existujícím runtime
  `C:\BST\r108b-manual-8ilxj_n4`. Vlastní kontrolní upload a dočasný
  profil Chrome byly uklizeny. Vstupy i snímek zůstávají pro review.

Předání 14. 12. 2026. Úplná regrese v existujícím venv přes
`C:\BST\Run-Pytest.py -q` prošla se **710 testy a 47 podtesty**, bez
selhání, za 213,44 s. `pip check` vrátil `No broken requirements found.`
Kontrolní běh použil pouze syntetická data. Runner uklidil svůj adresář
`C:\BST\r7ux7upvj`. Kontrolní hash skutečné databáze odpovídá původnímu.
Pomocný skript po skončení běhu kvůli kódování nerozpoznal značku úklidu.
Návratové kódy obou příkazů a úklid byly následně ověřeny přímo z logů.

Výsledky jsou v souborech `revision-diagnostics-full-regression.log`,
`revision-diagnostics-pip-check.log` a `revision-diagnostics-handoff.json`
ve stejném testovacím prostředí. [BOM Revision](http://127.0.0.1:5002/bom-split/revision/upload)
byla ověřena proti otisku testovaného kódu a syntetické SQLite.
