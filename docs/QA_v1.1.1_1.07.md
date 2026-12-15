# Ověření v1.1.1 – úkol 1.07

Datum: 12. 12. 2026. Existující větev
`feature/v1.1.1-full-bom-exclusions`, [PR #24](https://github.com/Andrea-banas/BOM_Split/pull/24).
Základ backendu/COST: `b361dfaed3c6165cdb4f1ad1ea49d8c815679f0e`.
Změny tohoto úkolu doplňují vysvětlení nejednoznačných kořenů v UI,
dva automatické testy, tento záznam a samostatný návrh oceňování revizí.

## Kompletní regrese a kompatibilita

Příkaz z kořene prověřovaného klonu používá existující virtuální prostředí
v nadřazené pracovní složce a **oficiální verzovaný runner projektu**:

```powershell
& '..\.venv\Scripts\python.exe' -B scripts\run_tests.py -q
& '..\.venv\Scripts\python.exe' -B -m pip check
```

- První úplný běh: **445 testů a 47 podtestů prošlo, 0 selhání**,
  189,61 s. Podadresář `C:\BST\rgtyk4r5c` byl runnerem uklizen.
- Finální úplný běh po převedení přípravy přehledu duplicit na jeden
  průchod: **445 testů a 47 podtestů prošlo, 0 selhání**, 181,24 s.
  Podadresář `C:\BST\resxvqqvd` byl runnerem uklizen. Oba běhy skončily
  s exit code 0, bez přeskočených testů nebo očekávaných selhání.
- `pip check`: `No broken requirements found.`, exit code 0.
- Prostředí: Windows, Python 3.13.17, pytest 9.2.0, Flask 3.1.3,
  openpyxl 3.1.5. Hodnoty odpovídají rozsahům v requirements.txt.
- `PYTEST_ADDOPTS`, `PYTEST_PLUGINS` a `PYTEST_DISABLE_PLUGIN_AUTOLOAD`
  nebyly nastavené. Spuštěna celá sada bez `-k`, `-m` nebo výběru souborů;
  runner vypíná pouze pytest cacheprovider a přiděluje basetemp.
- Testy a prohlížečové ověření běžely postupně, bez souběžných regresních
  běhů. Všechna vstupní data, SQLite a výstupy byly syntetické.

Kompletní sada pokrývá dosavadní funkce v1.1.0:

| Oblast | Ověřené chování |
|---|---|
| Oracle a výběr | Kódování, počáteční nuly, fyzické sloupce, přesné desetinné hodnoty, kořeny a původní hierarchie. |
| BOM Split | Full BOM bez vyřazení, skupiny, dokumentace, HSBT a Noble parts, zachované podstromy a agregace. |
| XLSX a COST | Osm listů, názvy, formát a přesná numerická XML; prázdné/nulové ceny, konflikty, měna a jednotka, Total cost a atomické zveřejnění. |
| Sourcing | SQLite v2, import a konflikty, editace, hromadné Save all, metadata, audit a oprávnění. |
| BOM Revision | Validace dávek, úplný BOM i Split, změny parametrů a dokumentace, historie, revizní reporty, First Item Record a A00 → A01 → A02. |
| Web a provoz | Portálové adaptéry, CSRF, vlastnictví, souběh/verze, expirované uploady, CLI, launcher, krátké testovací úložiště a dlouhé cesty. |

Záměrné rozdíly v1.1.1 z úkolu 1.06 zůstávají platné: Full BOM vyžaduje
výslovný výběr, původní POST `action=full` je odmítnut a jeho COST je
omezen na zahrnuté podstromy. Názvy a obsah osmi výstupních listů bez
vyřazení zůstávají kompatibilní. Implementace BOM Revision ani schéma
databáze se v tomto úkolu nemění.

## Duplicitní kořeny v rozhraní

Původní frontend Full BOM před odesláním nevysvětloval, že opakovaný
normalizovaný Item na Level 1 nelze jednoznačně vybrat. Doplněno:

- Předem viditelné upozornění **Ambiguous root assemblies**, dotčené Item
  a skutečné řádky TSV; každý výskyt má značku **Ambiguous**.
- Continue je blokováno, dokud některý takový výskyt zůstává v Included.
  Filtr blokaci neobchází. Vyřazení jen jednoho ze dvou výskytů nestačí.
- Výskyty lze přesunout do Excluded. Po vyřazení všech a ponechání
  jednoznačného kořene lze výběr potvrdit; serverová kontrola zůstává
  nezávislá na JavaScriptu.
- Každý fyzický kořen má vlastní původní pořadí, i když sdílí Item.
  Split by groups dál zobrazuje nejednoznačné kořeny jako nevolitelné.

Chrome se syntetickými kořeny `000007`, `KEEP`, `---000007` ověřil
vysvětlení, filtrování, blokaci při jednom i dvou zahrnutých výskytech,
vyřazení obou, serverové potvrzení, návrat z validace a opětovné zahrnutí
nejednoznačného výskytu. Kontrola zahrnovala také nezměněný skupinový
režim. Výsledek: prošlo, 0 chyb JavaScriptu; syntetická SQLite zůstala
beze změny. Vlastní běh `C:\BST\f107-1doyzgat` i prohlížeč byly uklizeny.
Screenshoty byly předány uživateli samostatně mimo Git.

## Audit místního runneru a důvěryhodnosti výsledků

Oficiální `scripts/run_tests.py` nebyl upraven. Jeho obsah na disku
odpovídá Gitu po sjednocení CRLF/LF; SHA-256 obsahu z Gitu je
`527a414a7fa32e0a7b21fe925e875565fd1b94a96c203921aed2f869e103382f`.

Místní `C:\BST\Run-Pytest.py` je jiný, neverzovaný pomocný skript.
Jeho aktuální SHA-256 je
`16d19d7249aa7a23db29a85348a001967ba0d203c6dd689c662e169909b07030`.
Zaznamenaný postup opravy v úkolu 1.06 odstranil dva koncové bajty:
zpětné lomítko následované písmenem n. Tento zápis způsoboval SyntaxError;
opětovné přidání těchto bajtů do současného obsahu chybu reprodukuje.
Nejde o vypnutí testu, změnu assertion ani změnu návratového kódu pytestu.
Původní nezávislý hash před opravou však není uložen, takže samotný dnešní
hash nemůže prokázat úplnou historii souboru.

Při revizi místního skriptu nebylo nalezeno potlačení výsledků ani
automatické filtrování testů: argumenty předává pytest.main a vrací jeho
návratový kód. Jeho fixture upravuje pouze cesty testovacích uploadů.
Oficiální runner má důkladnější kontroly kořene/markeru, používá vyřešené
cesty a navíc obnovuje prostředí v finally; místní varianta to v této míře
nedělá. V samostatném procesu nezmění prostředí rodiče, přesto ji nelze
považovat za identickou náhradu oficiálního runneru.

Výsledky tohoto úkolu jsou proto nově pořízené přímo oficiálním runnerem
a místní skript při nich nebyl spuštěn. Na jeho dřívější úpravě nezávisí.
Žádný z obou runnerů nebyl během úkolu 1.07 změněn.

## Návrh pro budoucí revize

Samostatný [technický návrh](COST_SCOPE_REVISION_PROPOSAL_v1.1.1.md)
doporučuje jednu verzovanou vlastnost XLSX s politikou oceňování a seznamem
zahrnutých kořenů. Starší sešity a skupiny bez manifestu zachovají chování;
neplatný přítomný manifest zpracování zastaví. Návrh výslovně řeší přenos
do dalších revizí, smíšené dávky a hranici detekce odstraněných metadat.
Změna exportních metadat ani BOM Revision zatím implementována není.
