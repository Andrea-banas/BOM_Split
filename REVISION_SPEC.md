# BOM Revision – technická specifikace 4.01

Tento dokument nahrazuje předchozí specifikaci revizí. Zahrnuje rozhodnutí potvrzená zadáním 4.02. Zbývající technické otázky jsou uvedeny samostatně. Etapa 4.02 pokrývá načtení a validaci vstupů.

## Potvrzené požadavky

**Vstup dávky.** Právě jeden aktuální Oracle TSV, jeden nebo více existujících sešitů `BOM_Sourcing_Split` a existující sourcing SQLite v2. Každý sešit obsahuje jednu nebo více kořenových sestav. Kořeny se převezmou automaticky z příslušného sešitu. Pro všechny vstupy platí tentýž nový TSV.

**Výstup dávky.** Pro každý vstup vznikne aktualizovaný `BOM_Sourcing_Split` se zvýšenou vlastní revizí. Dávka má jeden společný `Revision_Report.xlsx`. Tři vstupy tedy dávají tři oceněné kusovníky a jeden společný report. Při chybě kteréhokoliv vstupu se celá dávka zastaví a nezveřejní se žádný dílčí výsledek. Původní sešity a TSV se nepřepisují.

**Revize souboru.** Zachová se základ původního názvu i písmeno revize. Zvýší se pouze dvoumístná číselná část revizní přípony. Příklady jsou `A00 → A01`, `A01 → A02`, `C00 → C01`, `C09 → C10` a `A98 → A99`. Vstup s revizí `99` se odmítne a písmeno se automaticky nemění. U vstupů se přijímá i přípona opakovaného stažení před `.xlsx`, například `rev.C01 (15).xlsx`. Výstup ji nepřebírá. Kolize plánovaných výstupů zastaví celou dávku.

**Podklad porovnání.** Oracle Revision se porovnává pro všechny původní řádky v listu `BOMs` a odpovídající řádky aktuálního Oracle TSV před Splitem. Každý historický kořen se vyhodnocuje samostatně v rámci svého vstupního sešitu. Nové nesouvisející kořeny se nevybírají. Běžné přidání, odstranění a změna množství dál vycházejí ze skutečných ponechaných výskytů.

**Akce.** Ponechané výskyty mají akce `Add`, `Disable`, `Quantity change`, `Description change`, `Type change`, `Sourcing change`, `Material type change` a `Unit Cost change`. Úplný BOM má akce `Revision change`, `Document revision change`, `Document add` a `Document disable`. Dokumentace je typ `S-Drawing-Doc` bez ohledu na množství. Běžná položka mimo Split při pouhém přidání nebo odstranění událost nevytváří. Každý změněný parametr tvoří samostatný řádek. Dokumentační přidání a odstranění má přednost před odpovídajícím `Add` či `Disable`, pokud obě události vyjadřují tutéž změnu přítomnosti. Změněná nová revize je označena červeným tučným písmem.

**Příklad oddělení sestav.** Syntetický `DEMO-0001` v `ROOT-01` se změní z 2 na 3 a dostane `Quantity change`. V `ROOT-02` stejný Item zmizí a dostane `Disable` s novým množstvím 0. Obě události musí zůstat samostatnými řádky v detailu i společném reportu.

**Nový BOM Split + COST.** Osm základních listů vznikne z aktuálního TSV a aktuálního sourcingu stávajícím jádrem, včetně hierarchie, normalizace, filtrování, agregace, kategorií, vzhledu a vzorců. Ceny pocházejí z nového TSV. Nulová cena je platná, chybějící cena zůstává prázdná a konfliktní ceny se odmítnou existující validací. `Total cost` odpovídá aktuální `Unit cost` a souhrnnému `Total`. Starší sešit bez COST nesmí být odmítnut pouze kvůli absenci cenových sloupců.

## Přesný formát výstupů

Oba reporty mají anglická záhlaví. AutoFilter pokrývá všechny sloupce reportu, první řádek je zamražený a šířky jsou čitelné. `Item` a `Assembly` jsou text včetně počátečních nul. Známá množství a ceny jsou numerické buňky i ve sloupcích `Old value` a `New value`. `Add` a `Document add` mají zelený text, `Disable` a `Document disable` červený a `Quantity change` tmavě oranžový. Pozadí buněk zůstává stejné. Řádky jsou seřazené podle `Assembly`, změny jednotkové ceny následují za ostatními změnami stejné sestavy. Rozlišení Full BOM a BOM Split zůstává interní.

`New Revision` vychází z aktuálního úplného Oracle BOMu pro danou sestavu i u položek vyřazených pouze ze Splitu. U chybějící položky nebo revize je buňka prázdná. Při `Revision change` a `Document revision change` má `New Revision` červené tučné písmo a původní revize je v `Old value`.

### Aktualizovaný BOM_Sourcing_Split

Osm základních listů zůstává v pořadí `Buy America`, `Assembly in America`, `Noble part`, `Buy Secheron USA`, `Assemble + Buy Secheron`, `Sourcing`, `BOMs`, `BOMs_Split`. Všechny dřívější revizní listy se zachovají se svými názvy, obsahem, formátováním a vzorci. Přidá se jeden detailní list `Revision_<nová revize>`, například `Revision_C01`. Záhlaví obsahuje těchto 15 sloupců:

```text
Assembly | Sourcing | Action | Item | Description | New Revision | Type | Item Seq | Quantity | Extended Quantity | Unit Cost | Old Qty | New Qty | Old value | New value
```

I při nulovém počtu událostí se revize zvýší, základní listy a ceny se aktualizují a nový detailní list obsahuje text `No changes detected`.

### Společný Revision Report

`Revision_Report.xlsx` obsahuje jediný list `Revision Report` s událostmi všech vstupních sešitů. Záhlaví obsahuje těchto jedenáct sloupců:

```text
Assembly | Sourcing | Action | Item | Description | New Revision | Old Qty | New Qty | Old value | New value | First Item Record
```

`First Item Record` má hodnotu `Yes` u prvního řádku daného Item ve finálním seřazení celého reportu a `No` u dalších řádků stejné položky. Pořadí reportu zůstává řazené podle `Assembly`, přičemž změny jednotkové ceny jsou na konci příslušné sestavy. Filtrování pouze na `Yes` skryje další události stejného Item, včetně odlišných typů změn; pro kontrolu všech změn ponechte zobrazené také `No`.

Při nulovém počtu změn vznikne společný list se záhlavím a filtrem. Detail i souhrn se generují ze stejných událostí.

## Co poskytuje současné jádro

- `app/core/bom_import.py` zachovává fyzická data TSV a pořadí. `BomRow` poskytuje `Level` z A, `Item` z B, `Quantity` z O a `Extended Quantity` z R jako `Decimal`. `Revision` a `Item Seq` jsou případná pole v původních hodnotách, které přesné názvy a pozice musí potvrdit profil vstupu.
- `app/core/bom_selection.py` odvozuje rozsahy kořenů z `Level = 1`, ukončuje je při `Level <= 1` a odmítá chybějící nebo duplicitní normalizované kořeny. `app/core/bom_split.py` zachovává u ponechaných výskytů původní čísla řádků. To umožní na nové straně přiřadit výskyt ke kořeni pomocí původního rozsahu i v případě, že kořenový řádek filtrem neprošel.
- `app/core/bom_export.py` zapisuje do `BOMs` původní vybrané řádky a do `BOMs_Split` ponechané řádky v pořadí zdroje, s normalizovaným Item a numerickými hodnotami O a R. Číslo zdrojového řádku se do XLSX samostatně neukládá. `BOMs_Split` také nemusí obsahovat všechny původní kořenové řádky.
- `app/core/bom_aggregation.py` agreguje list `Sourcing` po klíči `(Item, Description, Type)` za celou skupinu sešitu. `Sourcing` může poskytnout historickou kategorii a cenu, pokud je shoda přesná a jednoznačná. Příslušnost ke kořeni z něj nelze spolehlivě zjistit. Identita revizní události se použije pouze při revizním porovnání.
- `app/core/combined_export.py` kombinuje `export_bom_workbooks()` a `export_cost_workbook()` a publikuje oceněnou dávku bez přepsání existujících souborů. `app/core/excel_numeric_xml.py` chrání přesný zápis numerických konstant. Pro revize je třeba doplnit orchestrace a zachování historie kolem stejných výpočtů.

## Datový model a návrh architektury

Názvy jsou pracovní návrh typovaných datových struktur, bez požadavku na změnu databázového schématu.

- `RevisionBatch` drží jeden validovaný import Oracle, čtecí snímek sourcingu SQLite v2 a uspořádaný seznam vstupních sešitů. `PreviousWorkbook` identifikuje konkrétní vstup v dávce a drží `FileRevision(letter, number)`, kořeny v původním pořadí, profil historického formátu a seznam historických listů. Číselná část `FileRevision` má rozsah 0–99 a na výstupu se formátuje na dvě číslice.
- `AssemblySnapshot` představuje jednu stranu porovnání v konkrétním sešitu a u konkrétního kořene. Obsahuje ponechané `ItemOccurrence` s původním a normalizovaným Item, zdrojovým řádkem, cestou předků, Oracle Revision, Item Seq, O a R jako `Decimal` a dostupnými metadaty. Chybějící hodnota je odlišná od nuly i od nepotvrzeného přiřazení.
- `RevisionEvent` uchovává sešit, kořen, Item, konkrétní akci, interní rozsah Full BOM nebo BOM Split, starou a novou hodnotu a dostupné snímky výskytů a množství. `RevisionIssue` uchovává zdrojové řádky, nalezené hodnoty, sestavu, Item, důvod a nápravu. `WorkbookRevisionResult` váže události k jednomu vstupu.

Navržené zpracování:

1. Validátor předem ověří strukturu, názvy, limit revizí, kořeny, výstupní kolize a podporovaný profil každého XLSX. Vstupy otevře jen pro čtení, s omezením velikosti rozbaleného sešitu a počtu čtených buněk podle provozní konfigurace. Výpočet revizí nevyhodnocuje vzorce a nepřipojuje externí zdroje sešitu. Soukromá pracovní složka oddělí vstupy, mezisoubory a hotové výstupy.
2. Na staré straně se kořeny a původní hierarchie přečtou z `BOMs`. Řádky `BOMs_Split` se přiřadí k řádkům původního listu v pořadí. Porovnání zohlední převod Item, číselné O a R, přejmenování prázdných a duplicitních záhlaví a přesnost XLSX. Při více přípustných přiřazeních vznikne blokující diagnostika s kandidátními řádky. Starý `BOMs` se znovu nefiltruje současným sourcingem.
3. Na nové straně se jednou načte aktuální TSV a konzistentní snímek SQLite v2. Pro každý sešit existující jádro vybere jeho kořeny, aplikuje filtry a sourcing a vytvoří aktuální BOM Split + COST. Ponechané výskyty převzaté z jádra se přiřadí podle původních rozsahů kořenů. Výpočet reportu nepoužívá hodnotu Excel vzorce ani nepřepočítává cenová pravidla.
4. Porovnávací služba pracuje s typovanými snímky a vrátí události a diagnostiku. Dva zapisovače XLSX převezmou stejnou sadu událostí a uplatní přesné hlavičky, pravidla pro formáty a archivaci historie. Pracuje se s `Decimal`, bez převodu přes binární `float` při rozhodování o změně. Podporovaný historický XLSX může poskytovat pouze dříve uloženou přesnost. Pokud lze z jednoznačně přiřazeného `BOMs` použít původní desetinný text R, má pro porovnání přednost. Rozdíl způsobený pouze dřívějším zaokrouhlením nelze bez potvrzené politiky automaticky označit jako změnu.
5. Publikace zpřístupní až ověřené sešity a společný report. Zdrojové sešity, TSV ani SQLite se při exportu nemění. Pozdější Flask integrace převezme soukromé úložiště, oprávnění, ochranu CSRF a úklid z New BOM Split.

## Potvrzená pravidla identity a reportování

- Množství se porovnává jako přesný součet fyzického R za kořen a Item. Samotný sloupec O a Item Seq událost nevytvářejí. Obě strany přítomné s nulovým množstvím zůstávají přítomné.
- Description a Type vycházejí z odpovídajících řádků Oracle. Historický Sourcing a Material type vycházejí z listu `Sourcing` a aktuální hodnoty ze stejného čtecího snímku SQLite, který používá nový Split. Unit Cost se porovnává jako `Decimal` podle stávajících historických pravidel a aktuální COST logiky. Změna Total Cost se samostatně nehlásí.
- Prázdná textová buňka známého historického záznamu je porovnatelná. Chybějící historický záznam v listu `Sourcing` původní hodnoty neposkytuje. Nedostupná cena na kterékoli straně cenovou změnu nevytváří. Nula je platná cena.
- U opakovaných výskytů se pro každý parametr porovnají množiny známých hodnot. Shodné množiny jsou beze změny bez ohledu na pořadí a násobnost výskytů. Rozdílné jednočlenné množiny dávají jednu událost. Rozdíl s více možnými hodnotami zablokuje celou dávku a uvede historické i aktuální hodnoty a řádky. Pokud historické údaje pro daný parametr některého výskytu chybějí, parametr zůstane nepotvrzený.

- Klíč porovnání je (vstupní sešit, normalizovaná Assembly, normalizovaný Item). Extended Quantity z fyzického R se sčítá samostatně za každý takový klíč. Přítomnost položky se určuje podle skutečných ponechaných výskytů a zahrnuje i nulové množství.
- Přesun uvnitř jedné Assembly při shodném součtu a shodné Oracle Revision nevytváří revizní událost. Při přesunu do jiného kořene vznikne Disable pro původní kořen a Add pro nový. Výsledky různých kořenů i výsledky stejné Assembly z různých vstupních sešitů zůstávají samostatné v obou reportech.
- Add má Old Qty = 0 a Disable má New Qty = 0. Při více rozdílných hodnotách Item Seq, Quantity, Description nebo Type zůstane příslušná buňka prázdná. Chybějící historická cena zůstane prázdná, dostupná nulová cena zůstane nulou.
- Nejednoznačné párování a nejednoznačná Oracle Revision blokují dávku. Opakované výskyty jedné revize v rámci kořene představují jednu identitu. Validace úplného BOMu uvádí sešit, sestavu, Item, zdrojové řádky, nalezené hodnoty a nápravu. Přechody mezi prázdnou a neprázdnou hodnotou jsou změny revize.
- Chybějící nebo duplicitní kořen v novém TSV je chyba vstupu, nikoli hromadné odebrání položek sestavy. Kontrola musí oddělit skutečně prázdnou revizi existující buňky od chybějícího sloupce nebo nedoloženého profilu sešitu.
- Historické revizní listy se zachovají s hodnotami, formátováním a vzorci. Případy bez prokazatelně bezpečného zachování historického významu, například vzorec odkazující na přepisovaný list Sourcing, se označí jako nevyřešené. Ztrátový převod se neprovede.

## Zbývající technické otázky

- Podpora dalších historických aliasů či rozložení se přidá až po doložení jejich struktury. Starší sešit bez COST musí splnit povinný profil, sešit bez identifikovatelného sloupce Oracle Revision zatím není podporovaný.
- Události se řadí podle vstupního sešitu, původního pořadí kořenů a prvního aktuálního výskytu Item v úplném BOMu. Položky, které chybí v aktuálním úplném BOMu, následují v historickém pořadí. Při porovnání se žádné toleranční zaokrouhlení nepoužívá.
- Přenos formátů a vzorců mezi sešity musí být ověřen v etapě 4.04. Samotné zachování textu vzorce ještě nezaručuje stejný výsledek po aktualizaci základních listů.

## Podpora vstupů v etapě 4.02

Sešit z **Full BOM Split** je podporovaný vstup. Kořeny se čtou v původním pořadí z řádků Level 1 listu `BOMs`. Identifikátor TSV a přípona `_FULL` v názvu sešitu se při zvýšení revize zachovají.

- `validate_revision_inputs()` přijímá jeden Oracle TSV a posloupnost názvů nebo cest k předchozím sešitům. Používá stávající parser TSV a rozsahy kořenů. Validační výsledek obsahuje buď celý vstupní snímek, nebo strukturované chyby. Tuto validaci používá exportní služba etap 4.03–4.05.
- Podporovaný sešit má osm základních listů, kanonický název `BOM_Sourcing_Split_<základ>_rev.A00.xlsx` s odpovídající revizí a může obsahovat listy `Revision_<písmeno><NN>`. `Sourcing` může mít A–F nebo A–H s cenami. Ve dvojici `BOMs` a `BOMs_Split` se připouštějí původní nebo stávajícím exportem jednoznačně pojmenovaná duplicitní a prázdná záhlaví. Očekávají se sloupce `Revision` a `Item Seq`. Neznámé aliasy, jiné přípony názvu včetně dřívější varianty `_COST` a nejednoznačně přiřazené řádky se odmítnou.
- Množství se převezme z jednoznačně odpovídajícího `BOMs` podle původního zápisu. Historický sourcing se hledá v listu `Sourcing` podle přesného klíče `(normalizovaný Item, Description, Type)`. Historická cena má přednostně hodnotu ze sloupce `Unit Cost` v listu `Sourcing`. Pokud tam chybí a původní `BOMs` ji obsahuje u potvrzeného výskytu, lze převzít původní hodnotu z něj. Jinak zůstane `None`. Vzorec `Total cost` a vzorce v historických revizních listech se pro validaci nevyhodnocují.
- Validátor ověřuje jednoznačnost Oracle Revision v úplném historickém i aktuálním BOMu ještě před použitím pravidel Splitu. Porovnání úplného BOMu a porovnání ponechaných výskytů se spojí před sestavením obou reportů.
- Výchozí limity v `RevisionInputLimits` jsou 25 MiB pro TSV, 64 MiB pro XLSX, 256 MiB pro rozbalený XLSX, 2 048 částí archivu a 2 500 000 buněk na čtený list. Generované názvy a budoucí revizní list se kontrolují před další etapou. Při zadaném `existing_output_names` se ověřuje i kolize se soubory v cílovém umístění.

## Implementace etap 4.03–4.05

- `export_bom_revision()` připraví vstupy ve stejné privátní pracovní oblasti jako výsledky, validuje jejich snímky a před zveřejněním znovu ověří shodu původního TSV a XLSX pomocí údajů o souboru a SHA-256. Sourcing čte v jedné transakci v režimu SQLite read-only. Všech osm základních listů používá společnou přípravu BOM a stejný zapisovač a cenové ověření jako New BOM Split.
- Porovnání používá přesná množství ze známých ponechaných výskytů. Pokud historický sešit uchovává jen numerickou hodnotu, zdrojem je její uložený desetinný zápis. Původní přesnost, která v sešitu chybí, nelze zpětně určit. Mezivýsledky jsou omezeny konfigurovatelným výpočetním rozsahem 10 000 číslic a překročení limitu se hlásí jako chyba dávky. U numerických buněk obou nových reportů platí běžný rozsah a přesnost Excelu. Varování o konverzi se vracejí odděleně od událostí.
- Detailní Extended Quantity odpovídá součtu strany použité pro metadata. Pokud jsou u historických výskytů položky rozdílné ceny nebo rozdílný sourcing, příslušná souhrnná buňka zůstává prázdná.
- Přenos podporované historie pracuje přímo s XML listů. Zachovává numerické zápisy, uložené výsledky vzorců, text, styly buněk, řádků a sloupců, rozměry, filtry, zamrazení, sloučené buňky i základní nastavení tisku. Kontrolují se i řídké rozsahy deklarované v XML například u sloučení buněk. Sdílené texty se přenášejí jako text buňky.
- Historické vzorce mohou používat statické odkazy A1 na stejný list nebo na přenášené historické listy, běžné operátory a ověřené funkce `ABS`, `AND`, `AVERAGE`, `COUNT`, `COUNTA`, `IF`, `MAX`, `MIN`, `NOT`, `OR`, `ROUND`, `SUM`. Odkaz na obnovený základní list, externí odkaz, dynamický nebo sdílený vzorec, neověřený objekt, závislost na nekompatibilním motivu, paletě či datovém systému nebo nepodporované nastavení výpočtu zastaví dávku. Mezi nepodporované historické objekty patří tabulky, komentáře, grafy, podmíněné formátování, ověřování dat a vlastní pojmenované styly. Externí souborové vztahy a neověřené aktivní prvky se odmítají v celém vstupním sešitu.
- Po úspěchu se zveřejní jediným atomickým přejmenováním nový adresář dávky, který obsahuje všechny aktualizované sešity a společný report. Rodič musí existovat a být vhodný pro soukromé soubory. Cíl má být na podporovaném souborovém systému Windows nebo Linuxu s `renameat2(RENAME_NOREPLACE)`. Kolize zanechá existující adresář beze změny. Flask postup používá stejnou atomickou publikaci ve svém soukromém úložišti.

Historické `Unnamed_48` a exportní `Blank_48` jsou podporovaná záhlaví sloupce AV v listu `BOMs_Split`, pokud má odpovídající původní sloupec v `BOMs` prázdné záhlaví. Na dalších pozicích nebo pro skutečně pojmenovaný zdrojový sloupec platí běžná kontrola záhlaví.

## Flask postup 4.06–4.07

Karta **BOM Revision** používá Blueprint, identitu, oprávnění a CSRF hostitelského portálu. Jeden formulář přijímá aktuální TSV a dřívější XLSX. Modul z nich rozpozná kořeny a zobrazí přechod revizí. Sourcingové opravy používají společnou tabulku a `SourcingEditor`. Autor a zdroj změny jsou součástí auditu. Na export bez úprav sourcingu stačí přístup k modulu.

Export zpracuje konzistentní snímek SQLite a zveřejní dávku jen jako celek. Podle počtu událostí zobrazí souhrn, jednotlivé XLSX, společný report a ZIP se všemi sešity. Odkazy jsou vázané na vlastníka a expiraci uploadu. Stejný požadavek při probíhajícím exportu druhou dávku nespustí. Pozdější opakování vrátí již zveřejněnou dávku. Hodnoty Oracle Revision, které byly vymazány, mají v Excelu prázdnou buňku s předepsaným stylem. Webový souhrn ukáže jejich počet, protože samotná buňka nemá text ke zvýraznění.

Výchozí limity a podmínky úložiště jsou v [INTEGRATION.md](INTEGRATION.md). Produkční schválení vyžaduje ověřit limity, zámky, publikaci a provozní časové limity na konkrétním portálu a cílovém souborovém systému.

## Testovací scénáře

- Jeden vstup i dávka tří sešitů, nezávisle `A00 → A01`, `C00 → C01`, `C09 → C10`. Ověřit hranici 98 a 99 a odmítnutí celé dávky při chybě jediného sešitu.
- Více kořenů v sešitu, stejný Item ve více kořenech, stejný kořen ve více vstupních sešitech. Ověřit samostatné řádky i při nulové změně součtu za celý sešit. Pokrýt chybějící a nejednoznačný kořen, nejednoznačné přiřazení starého výskytu a kolizi souboru nebo listu.
- `Add`, `Disable`, `Quantity change`, nulové množství přítomné položky a různé desetinné hodnoty. Samostatná změna Oracle Revision, současná změna Oracle Revision a množství, více revizí při shodných i různých Item Seq, přesun a změna pořadí výskytů. Ověřit blokování při nejednoznačné revizi a změnu mezi prázdnou a vyplněnou revizí.
- Změna pouze ceny, Description, Type, sourcingu nebo materiálového typu nevytvoří událost. Starší sešit bez COST, nulová a chybějící cena, konfliktní cena a neplatný sourcing. Ověřit shodu osmilistového výsledku s výstupem stávajícího BOM Split + COST pro stejný TSV, sestavy a snímek sourcingu.
- Přesné názvy a pořadí sloupců, počet listů a událostí, anglické akce, styl textu Action a Revision, neměnné pozadí, filter a freeze. Testovat počáteční nuly, numerické typy a vzorce v XLSX. Revize bez změn má nový detailní list s `No changes detected` a společný list se záhlavím a filtrem.
- Historie s více listy včetně formátů, vzorců, číselných konstant a odkazů na další listy. Zkontrolovat neměnnost vstupních souborů a SQLite, odmítnutí nebezpečného názvu a chování při selhání publikace a opakovaném spuštění. Testy používají pouze syntetická data.

## Navržené etapy 4.02–4.07

1. **4.02 – Čtení historie a validace vstupů.** Schválené profily sešitů, revizní přípona, kořeny, zpětné přiřazení výskytů a diagnostika nejednoznačnosti.
2. **4.03 – Porovnání po kořenech.** Typované staré a nové snímky, schválená identita, množství, Oracle Revision a testy mezních případů.
3. **4.04 – Aktualizovaný sešit.** Opětovné použití BOM Split + COST, zachování předchozích revizních listů a nový detailní list se schválenými formáty.
4. **4.05 – Společný report a dávka.** Projekce událostí, výstup `Revision_Report.xlsx`, kolize a bezpečná publikace podle schválené politiky.
5. **4.06 – Zapojení do Flask portálu.** Nahrání TSV a XLSX, přehled automaticky rozpoznaných kořenů, diagnostika a stahování výsledků s existujícími adaptéry zabezpečení.
6. **4.07 – Integrační kontrola.** Regrese New BOM Split, kompatibilita schválených XLSX profilů, obě cesty reportování a portálový provoz na syntetických datech.
