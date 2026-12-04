# BOM Revision – technická specifikace 4.01

Tento dokument nahrazuje předchozí specifikaci revizí. Požadavky v první části vycházejí ze zadání 4.01. Doporučená pravidla označená `R1` až `R8` čekají na schválení. Tato etapa dodává specifikaci. Implementace začíná až v dalších etapách.

## Potvrzené požadavky

**Vstup dávky.** Právě jeden aktuální Oracle TSV, jeden nebo více existujících sešitů `BOM_Sourcing_Split` a existující sourcing SQLite v2. Každý sešit obsahuje jednu nebo více kořenových sestav. Kořeny se převezmou automaticky z příslušného sešitu. Pro všechny vstupy platí tentýž nový TSV.

**Výstup dávky.** Pro každý úspěšně zpracovaný vstup vznikne aktualizovaný `BOM_Sourcing_Split` se zvýšenou vlastní revizí. Dávka má jeden společný `Revision_Report.xlsx`. Tři úspěšné vstupy tedy dávají tři oceněné kusovníky a jeden společný report. Původní sešity a TSV se nepřepisují.

**Revize souboru.** Písmeno revize se zachová a dvoumístná číselná část se zvýší o jedna. Příklady jsou `A00 → A01`, `A01 → A02`, `C00 → C01` a `C09 → C10`. Soubor na limitu `99` zastaví vlastní zpracování s chybou a písmeno se automaticky nemění. Hraniční přechod a chování dávky při dílčí chybě popisuje návrh `R5`.

**Podklad porovnání.** Porovnávají se pouze položky ponechané po existujících pravidlech BOM Split. Každý kořen se vyhodnocuje samostatně v rámci svého vstupního sešitu. Stejný Item ve dvou sestavách tvoří dvě nezávislá porovnání. Stejné výsledné množství za celý sešit může stále znamenat změnu v jednotlivých sestavách.

**Akce a Oracle Revision.** `Add` označuje novou položku, `Disable` odstraněnou položku a `Change` změnu množství existující položky. Cenová změna ani samotná změna Description, Type, Sourcing nebo Material type revizní událost nevytváří. Pokud se u položky zachované na obou stranách změnila Oracle Revision, patří do obou reportů. Při shodném množství zůstává Action prázdné, při změně množství je `Change`. Do `Revision` se v těchto případech zapisuje nová Oracle hodnota a text buňky je červený a tučný. `Add` nemá starou revizi k porovnání. `Disable` používá dostupné původní údaje. Revize souboru, například `C01`, je od Oracle Revision položky oddělená hodnota.

**Příklad oddělení sestav.** Syntetický `DEMO-0001` v `ROOT-01` se změní z 2 na 3 a dostane `Change`. V `ROOT-02` stejný Item zmizí a dostane `Disable` s novým množstvím 0. Obě události musí zůstat samostatnými řádky v detailu i společném reportu.

**Nový BOM Split + COST.** Osm základních listů vznikne z aktuálního TSV a aktuálního sourcingu stávajícím jádrem, včetně hierarchie, normalizace, filtrování, agregace, kategorií, vzhledu a vzorců. Ceny pocházejí z nového TSV. Nulová cena je platná, chybějící cena zůstává prázdná a konfliktní ceny se odmítnou existující validací. `Total cost` odpovídá aktuální `Unit cost` a souhrnnému `Total`. Starší sešit bez COST nesmí být odmítnut pouze kvůli absenci cenových sloupců.

## Přesný formát výstupů

Oba reporty mají anglická záhlaví. AutoFilter pokrývá všechny sloupce reportu, první řádek je zamražený a šířky jsou čitelné. `Item` a `Assembly` jsou text včetně počátečních nul. Známá množství a ceny jsou numerické buňky. `Add` má zelený text, `Disable` červený a `Change` tmavě oranžový. Pozadí buňky Action odpovídá zbytku řádku. Změněná Oracle Revision má červený tučný text při stejném pozadí jako ostatní buňky řádku.

### Aktualizovaný BOM_Sourcing_Split

Osm základních listů zůstává v pořadí `Buy America`, `Assembly in America`, `Noble part`, `Buy Secheron USA`, `Assemble + Buy Secheron`, `Sourcing`, `BOMs`, `BOMs_Split`. Všechny dřívější revizní listy se zachovají se svými názvy, obsahem, formátováním a vzorci. Přidá se jeden detailní list `Revision_<nová revize>`, například `Revision_C01`. Záhlaví obsahuje přesně těchto 13 sloupců:

```text
Assembly | Sourcing | Action | Item | Description | Revision | Type | Item Seq | Quantity | Extended Quantity | Unit Cost | Old Qty | New Qty
```

I při nulovém počtu událostí se revize zvýší, základní listy a ceny se aktualizují a nový detailní list obsahuje text `No changes detected`.

### Společný Revision Report

`Revision_Report.xlsx` obsahuje jeden list s událostmi všech úspěšně zpracovaných sešitů. Záhlaví obsahuje přesně těchto osm sloupců:

```text
Assembly | Sourcing | Action | Item | Description | Revision | Old Qty | New Qty
```

Souhrn vzniká i při nulovém počtu změn. Detail i souhrn se generují ze stejných událostí. Pořadí řádků, jméno jediného společného listu a zobrazení stavu bez událostí v souhrnu řeší návrh `R8`.

## Co poskytuje současné jádro

- `app/core/bom_import.py` zachovává fyzická data TSV a pořadí. `BomRow` poskytuje `Level` z A, `Item` z B, `Quantity` z O a `Extended Quantity` z R jako `Decimal`. `Revision` a `Item Seq` jsou případná pole v původních hodnotách, které přesné názvy a pozice musí potvrdit profil vstupu.
- `app/core/bom_selection.py` odvozuje rozsahy kořenů z `Level = 1`, ukončuje je při `Level <= 1` a odmítá chybějící nebo duplicitní normalizované kořeny. `app/core/bom_split.py` zachovává u ponechaných výskytů původní čísla řádků. To umožní na nové straně přiřadit výskyt ke kořeni pomocí původního rozsahu i v případě, že kořenový řádek filtrem neprošel.
- `app/core/bom_export.py` zapisuje do `BOMs` původní vybrané řádky a do `BOMs_Split` ponechané řádky v pořadí zdroje, s normalizovaným Item a numerickými hodnotami O a R. Číslo zdrojového řádku se do XLSX samostatně neukládá. `BOMs_Split` také nemusí obsahovat všechny původní kořenové řádky.
- `app/core/bom_aggregation.py` agreguje list `Sourcing` po klíči `(Item, Description, Type)` za celou skupinu sešitu. `Sourcing` může poskytnout historickou kategorii a cenu, pokud je shoda přesná a jednoznačná. Příslušnost ke kořeni z něj nelze spolehlivě zjistit. Návrh identity události v `R1` je samostatná otázka a nemění klíč stávajícího výstupu New BOM Split.
- `app/core/combined_export.py` kombinuje `export_bom_workbooks()` a `export_cost_workbook()` a publikuje oceněnou dávku bez přepsání existujících souborů. `app/core/excel_numeric_xml.py` chrání přesný zápis numerických konstant. Pro revize je třeba doplnit orchestrace a zachování historie kolem stejných výpočtů.

## Datový model a návrh architektury

Názvy jsou pracovní návrh typovaných datových struktur, bez požadavku na změnu databázového schématu.

- `RevisionBatch` drží jeden validovaný import Oracle, čtecí snímek sourcingu SQLite v2 a uspořádaný seznam vstupních sešitů. `PreviousWorkbook` identifikuje konkrétní vstup v dávce a drží `FileRevision(letter, number)`, kořeny v původním pořadí, profil historického formátu a seznam historických listů. Číselná část `FileRevision` má rozsah 0–99 a na výstupu se formátuje na dvě číslice.
- `AssemblySnapshot` představuje jednu stranu porovnání v konkrétním sešitu a u konkrétního kořene. Obsahuje ponechané `ItemOccurrence` s původním a normalizovaným Item, zdrojovým řádkem, cestou předků, Oracle Revision, Item Seq, O a R jako `Decimal` a dostupnými metadaty. Chybějící hodnota je odlišná od nuly i od nepotvrzeného přiřazení.
- `RevisionEvent` obsahuje identifikaci vstupního sešitu pro diagnostiku, kořen, Item, starý a nový stav, případnou akci, příznak změny Oracle Revision a zdrojové výskyty. `RevisionIssue` uchovává sešit, list a řádky, sestavu, důvod a závažnost. `WorkbookRevisionResult` váže přijaté události a případné chyby k jednomu vstupu. Identifikátory a diagnostika nejsou dalšími sloupci reportu.

Navržené zpracování:

1. Validátor předem ověří strukturu, názvy, limit revizí, kořeny, výstupní kolize a podporovaný profil každého XLSX. Vstupy otevře jen pro čtení, s omezením velikosti rozbaleného sešitu a počtu čtených buněk podle provozní konfigurace. Výpočet revizí nevyhodnocuje vzorce a nepřipojuje externí zdroje sešitu. Soukromá pracovní složka oddělí vstupy, mezisoubory a hotové výstupy.
2. Na staré straně se kořeny a původní hierarchie přečtou z `BOMs`. Řádky `BOMs_Split` se přiřadí k řádkům původního listu v pořadí. Porovnání zohlední převod Item, číselné O a R, přejmenování prázdných a duplicitních záhlaví a přesnost XLSX. Při více kandidátech lze přijmout jen shodu, u níž všechny přípustné varianty dávají shodný kořen a stejné hodnoty důležité pro porovnání. Jinak vznikne diagnostika s kandidátními řádky. Starý `BOMs` se znovu nefiltruje současným sourcingem.
3. Na nové straně se jednou načte aktuální TSV a konzistentní snímek SQLite v2. Pro každý sešit existující jádro vybere jeho kořeny, aplikuje filtry a sourcing a vytvoří aktuální BOM Split + COST. Ponechané výskyty převzaté z jádra se přiřadí podle původních rozsahů kořenů. Výpočet reportu nepoužívá hodnotu Excel vzorce ani nepřepočítává cenová pravidla.
4. Porovnávací služba pracuje s typovanými snímky a vrátí události a diagnostiku. Dva zapisovače XLSX převezmou stejnou sadu událostí a uplatní přesné hlavičky, pravidla pro formáty a archivaci historie. Pracuje se s `Decimal`, bez převodu přes binární `float` při rozhodování o změně. Podporovaný historický XLSX může poskytovat pouze dříve uloženou přesnost. Pokud lze z jednoznačně přiřazeného `BOMs` použít původní desetinný text R, má pro porovnání přednost. Rozdíl způsobený pouze dřívějším zaokrouhlením nelze bez potvrzené politiky automaticky označit jako změnu.
5. Publikace zpřístupní až ověřené sešity a společný report. Zdrojové sešity, TSV ani SQLite se při exportu nemění. Pozdější Flask integrace převezme soukromé úložiště, oprávnění, ochranu CSRF a úklid z New BOM Split.

## Doporučení ke schválení

### R1 – Identita, opakování a přesuny

Doporučuji jednu porovnávací skupinu pro klíč `(vstupní sešit, normalizovaný kořen, normalizovaný Item)`. Použije se stávající normalizace Item, která odstraní počáteční bílé znaky a pomlčky a zachová počáteční nuly. Pro každou stranu se sečte `Extended Quantity` z fyzického R výskytů ponechaných ve Splitu. Přítomnost položky se určuje podle výskytů. Položka s množstvím 0 může být přítomná.

Příklad: `0007` na Item Seq `10` a `20` má R `2 + 3`. Nově je na Item Seq `30` pod jiným rodičem s R `5`. V téže Assembly a při stejné Oracle Revision doporučuji žádnou událost. Při novém R `6` vznikne jeden `Change` z 5 na 6. Přesun do jiného kořene znamená `Disable` v původním kořeni a `Add` v novém. `Description`, `Type`, Item Seq a cesta předků slouží jako metadata a doklady, jejich samostatná změna nevytváří událost. **Potvrdit** jednu událost za Item a kořen a zda se přesuny mezi podsestavami nebo změny Item Seq při shodných součtech mají pouze diagnostikovat.

### R2 – Více Oracle Revision a párování výskytů

Pokud mají všechny výskyty na každé straně jednu stejnou Oracle Revision, stačí porovnat starou a novou hodnotu. Pokud má Item ve stejném kořeni více revizí, párovat jednotlivé výskyty jen podle dostupných dokladů. Jednoznačná shoda cesty předků a Item Seq může pomoci uvnitř již určeného kořene, samotné pořadí řádků, Item Seq bez kontextu nebo podobnost popisu či revize shodu neurčují. Případ `R1` lze zpracovat bez párování, pokud revize a rozhodné údaje výskytů shodně dokládají výsledek.

Příklad: `0007` má dříve revize `A` a `B` ve dvou větvích, nově `B` a `C`, obě větve se přesunuly a Item Seq změnil. Doporučuji nahlásit nejednoznačnost a příslušný sešit nezveřejnit, dokud není potvrzen model detailu. Ani jednoznačně spárované přechody `A → C` a `B → D` nelze vyjádřit jedinou hodnotou `Revision` bez dalšího pravidla. **Potvrdit** blokování těchto případů nebo schválit více řádků za Item s přesnou interpretací množství. Schválit také, zda změna `prázdná → A` a `A → prázdná` znamená změnu Oracle Revision u podporovaného profilu. Chybějící sloupec v historickém formátu se posuzuje podle `R6`.

### R3 – Význam čísel a metadat v reportu

Doporučuji `Old Qty` a `New Qty` jako součty R z `R1`. Pro `Disable` je `New Qty = 0`, pro `Add` doporučuji `Old Qty = 0`. Chybějící Unit Cost zůstává prázdná. Pro `Add`, `Change` a událost pouze z Oracle Revision se detail naplní z nového stavu, pro `Disable` z historického stavu. Detailní `Extended Quantity` by byl součet R ze strany, z níž se zapisují metadata. `Quantity` z O a `Item Seq` se vyplní jen při shodné jediné hodnotě ve všech dotčených výskytech. Stejné pravidlo doporučuji pro více variant Description či Type. Pro historické metainformace ze `Sourcing` vyžaduji jednoznačný původní klíč. Starou chybějící cenu nelze doplnit aktuální cenou jako údaj o původním stavu.

Příklad: dva nové výskyty mají O `1` a `4`, Item Seq `0010` a `0020` a R `2` a `8`. Ve skupině je detailní `Extended Quantity = 10`. `Quantity` a `Item Seq` doporučuji nechat prázdné a uvést rozpor v diagnostice. **Potvrdit** tyto významy, povolené prázdné buňky, zdroj historické Unit Cost u starého sešitu bez COST a zda má množství z omezené historické přesnosti stanovenou toleranci. Bez schválení nelze použít libovolnou reprezentativní hodnotu ani zavést libovolné zaokrouhlení.

### R4 – Stejná Assembly ve více vstupech a výstupní názvy

Doporučuji porovnat každý vstup s jeho vlastní historií. Například `ROOT-01` v `rev.A00` má dříve 2 a v `rev.C09` má dříve 4. Nové množství 3 dává dva samostatné řádky `2 → 3` a `4 → 3`. Totéž platí, pokud jsou oba řádky vizuálně shodné. Oba záznamy mají interní identifikaci vstupu. Ve společném reportu podle zadaných osmi sloupců nemusí být původ sešitu z viditelného řádku určitelný.

Pro název výstupu doporučuji zachovat bezpečný identifikační základ původního souboru a změnit pouze revizní příponu na kanonický tvar `_rev.<písmeno><NN>.xlsx`. Kořeny se dál čtou ze sešitu. Dva výstupy se stejnou cílovou cestou, včetně shody bez ohledu na velikost písmen, se mají ozvat před zápisem, stejně jako kolize s existujícím `Revision_Report.xlsx` nebo novým názvem revizního listu. **Potvrdit** ponechání duplicitních viditelných řádků bez dalšího sloupce o zdroji, postup při kolizi a požadovaný název pro starší varianty vstupů.

### R5 – Chybějící kořen, limit 99 a částečná dávka

Doporučuji, aby chybějící nebo duplicitní kořen v novém TSV zastavil příslušný sešit s výslovnou diagnostikou. Například starý sešit s `ROOT-01` a `ROOT-02` nesmí ohlásit hromadný `Disable` pro `ROOT-02` jen proto, že kořen chybí v dodaném TSV. Doporučený výklad limitu je `A98 → A99` a odmítnutí vstupu už označeného `A99`.

**Potvrdit** hranici 99 a zda při chybě jednoho sešitu dokončit ostatní. Doporučuji oddělit chybu společného vstupu, která zastaví dávku, od chyby konkrétního sešitu. Pokud schválíte dílčí výsledek, společný report smí zahrnout pouze skutečně zveřejněné sešity a seznam odmítnutých bude samostatná diagnostika. Dávka bez úspěšného sešitu se odlišuje od úspěšné dávky s nulou událostí.

### R6 – Podporované profily starších sešitů

Doporučuji seznam explicitně schválených profilů založených na syntetických protějšcích skutečných formátů. Samostatně ověřit standardní formát, starší `Sourcing` jen se sloupci A–F a případnou historickou příponu `_COST`. Každý profil stanoví způsob rozpoznání `Level`, `Item`, `Revision`, `Item Seq`, O a R v `BOMs` a `BOMs_Split`, včetně duplicitních záhlaví a podpory textových Item. Absence COST sama o sobě neblokuje platný starý sešit. Počáteční nuly u historického numerického Item lze potvrdit například z jednoznačné číselné masky a shodného textového zdroje.

Příklad: historický `BOMs_Split` neobsahuje kořen a dva totožné výskyty z `BOMs` leží pod různými kořeny. Jestliže oba dávají přípustné zarovnání, součet skupiny ani název souboru neurčí skutečný kořen. **Potvrdit** které skutečné profily a aliasy Oracle záhlaví se mají podporovat, zda zpracovat sešit bez sloupce Oracle Revision s výslovným omezením na množstevní revize, a zda odmítnout nebo předat k ruční kontrole nejednoznačně přiřaditelné sešity.

### R7 – Přenos dřívějších revizních listů

openpyxl neumí `copy_worksheet()` mezi dvěma sešity. Doporučuji vyzkoušet přenos podporovaných listů do nově vytvořeného, oceněného sešitu v oddělené vrstvě. Přenášet hodnoty a typy buněk, vzorce jako vzorce, styly, formáty čísel, rozměry, filtry, zamrazení, sloučené buňky i pořadí listů. Přesnost numerických konstant se ověří v XML. Je třeba zachovat i závislosti podporovaných vzorců a nahlásit nepodporované objekty nebo vztahy, například externí odkazy a prvky bez ověřeného přenosu.

Příklad: `Revision_A01` obsahuje `=Sourcing!D2`. Zachování stejného vzorce může změnit jeho výsledek, protože nový list `Sourcing` dostane nové množství. **Potvrdit** zda mají zůstat dynamické odkazy na nový základ, zda má takový sešit zůstat k ručnímu rozhodnutí, nebo jak uživatel požaduje zachovat historickou hodnotu při zachování vzorce. Schválit profily historických prvků a odmítnutí ztrátového přenosu. Vzorce se nemají tiše nahrazovat uloženými hodnotami.

### R8 – Pořadí a prázdný společný report

Doporučuji jediný list `Revision Report`. Řádky se seřadí podle pořadí vstupních sešitů a kořenů, uvnitř sestavy podle prvního výskytu v novém Splitu a poté podle prvního výskytu položek pouze ve starém Splitu. Pro nulový počet událostí doporučuji společný list se záhlavím a filtrem bez datových řádků. Text `No changes detected` je potvrzený pro detailní list. **Potvrdit** jméno listu, pořadí a podobu prázdného společného reportu.

## Testovací scénáře

- Jeden vstup i dávka tří sešitů, nezávisle `A00 → A01`, `C00 → C01`, `C09 → C10`. Po schválení `R5` přidat obě hranice 98 a 99 a scénář směsi úspěšných a neúspěšných souborů.
- Více kořenů v sešitu, stejný Item ve více kořenech, stejný kořen ve více vstupních sešitech. Ověřit samostatné řádky i při nulové změně součtu za celý sešit. Pokrýt chybějící a nejednoznačný kořen, nejednoznačné přiřazení starého výskytu a kolizi souboru nebo listu.
- `Add`, `Disable`, `Change`, nulové množství přítomné položky a různé desetinné hodnoty. Samostatná změna Oracle Revision, současná změna Oracle Revision a množství, více revizí při shodných i různých Item Seq, přesun a změna pořadí výskytů. Ověřit přesnou reakci na rozhodnutí `R1` až `R3`.
- Změna pouze ceny, Description, Type, sourcingu nebo materiálového typu nevytvoří událost. Starší sešit bez COST, nulová a chybějící cena, konfliktní cena a neplatný sourcing. Ověřit shodu osmilistového výsledku s výstupem stávajícího BOM Split + COST pro stejný TSV, sestavy a snímek sourcingu.
- Přesné názvy a pořadí sloupců, počet listů a událostí, anglické akce, styl textu Action a Revision, neměnné pozadí, filter a freeze. Testovat počáteční nuly, numerické typy a vzorce v XLSX. Revize bez změn má nový detailní list s `No changes detected` a společný report podle `R8`.
- Historie s více listy včetně formátů, vzorců, číselných konstant a odkazů na další listy. Zkontrolovat neměnnost vstupních souborů a SQLite, odmítnutí nebezpečného názvu a chování při selhání publikace a opakovaném spuštění. Testy používají pouze syntetická data.

## Navržené etapy 4.02–4.07

1. **4.02 – Čtení historie a validace vstupů.** Schválené profily sešitů, revizní přípona, kořeny, zpětné přiřazení výskytů a diagnostika nejednoznačnosti.
2. **4.03 – Porovnání po kořenech.** Typované staré a nové snímky, schválená identita, množství, Oracle Revision a testy mezních případů.
3. **4.04 – Aktualizovaný sešit.** Opětovné použití BOM Split + COST, zachování předchozích revizních listů a nový detailní list se schválenými formáty.
4. **4.05 – Společný report a dávka.** Projekce událostí, výstup `Revision_Report.xlsx`, kolize a bezpečná publikace podle schválené politiky.
5. **4.06 – Zapojení do Flask portálu.** Nahrání TSV a XLSX, přehled automaticky rozpoznaných kořenů, diagnostika a stahování výsledků s existujícími adaptéry zabezpečení.
6. **4.07 – Integrační kontrola.** Regrese New BOM Split, kompatibilita schválených XLSX profilů, obě cesty reportování a portálový provoz na syntetických datech.
