# BOM Split v1.1.1

BOM Split zpracovává Oracle kusovníky, vytváří oceněné sešity BOM Split + COST,
porovnává jejich revize a spravuje sourcingovou SQLite databázi. Webové
rozhraní je v angličtině; uživatelský návod je v
[USER_GUIDE.md](USER_GUIDE.md).

[Vydání v1.1.1](https://github.com/Andrea-banas/BOM_Split/releases/tag/v1.1.1)
je publikované. Vývoj této verze je uzavřen. Stav ověření, známá omezení
a předání správci k nasazení eviduje [STATUS.md](STATUS.md).

## Požadavky a příprava

Projekt vyžaduje Python 3.11 nebo novější. Z kořene repozitáře spusťte
v PowerShellu:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Spuštění ve Windows

Použijte jediného desktopového zástupce **BOM Split**. Otevře aplikaci na
`http://127.0.0.1:5000/bom-split/`; stisknutím **Enter** v jeho konzolovém
okně požádáte aplikaci o bezpečné ukončení. Servisní skripty
`Start_BOM_Split.cmd` a `Stop_BOM_Split.cmd` nejsou další zástupci na ploše.
Postup vytvoření jediného zástupce na novém počítači je v
[USER_GUIDE.md](USER_GUIDE.md#spuštění-a-ukončení).

Launcher používá existující SQLite v3; databázi nezakládá ani nemigruje.
Přechod z v2 je výslovný administrátorský krok se zálohou popsaný v
[INTEGRATION.md](INTEGRATION.md#migrace-sourcingu-v2--v3).
Výchozí cesta je `%LOCALAPPDATA%\BOM_Split\data\sourcing.sqlite3`,
editace sourcingu je vypnutá a uploady se ukládají soukromě mimo projekt.
Konfiguraci databáze, oprávnění a spuštění v portálu popisuje
[INTEGRATION.md](INTEGRATION.md).

## Místní vývojový náhled

Po přípravě `.venv` lze spustit Flask pouze na loopbacku:

```powershell
.\.venv\Scripts\python.exe -m flask --app app.web.dev:create_app run --host 127.0.0.1 --port 5000
```

Otevřete `http://127.0.0.1:5000/bom-split/`. Pro použití databáze nastavte
před spuštěním Flasku `BOM_SPLIT_DATABASE_PATH` na existující testovací
SQLite v3 a `BOM_SPLIT_UPLOAD_DIR` na soukromou zapisovatelnou složku mimo
projekt. Pro místní práci nastavte upload cestu s prefixem `\\?\` ve
Windows; samotnou SQLite cestu ponechte bez prefixu. Vývojový server není
určený pro produkční provoz.

## Testy a další dokumentace

Testy používají syntetická data. Celou sadu spusťte vyhrazeným runnerem;
podrobnosti o krátké testovací cestě a bezpečném úklidu jsou v
[AGENTS.md](AGENTS.md):

```powershell
.\.venv\Scripts\python.exe -B scripts\run_tests.py -q
.\.venv\Scripts\python.exe -m pip check
```

- [USER_GUIDE.md](USER_GUIDE.md) – pracovní postupy a použití aplikace.
- [INTEGRATION.md](INTEGRATION.md) – technické nasazení, bezpečnost a provoz.
- [REVISION_SPEC.md](REVISION_SPEC.md) – přesná pravidla revizního porovnání.
- [AGENTS.md](AGENTS.md) – závazná pravidla vývoje a testování.
- [docs/ROADMAP_v1.1.0.md](docs/ROADMAP_v1.1.0.md) – stav vydání v1.1.0.
