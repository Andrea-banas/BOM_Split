# BOM Split + COST

Začátek interní aplikace pro zpracování kusovníků Oracle. První úkol pokrývá import TSV. Jádro v `app/core` používá standardní knihovnu Pythonu a funguje samostatně. Flask, SQLite a openpyxl jsou plánované pro pozdější úkoly.

## Příprava a testování

V adresáři projektu spusťte v PowerShellu následující příkazy. Projekt vyžaduje Python 3.11 nebo novější.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -q
```

Stejné testy lze spustit bez instalace balíčků příkazem `python -m unittest discover -s tests -v`. Testovací TSV vznikají ze syntetických dat v dočasné složce.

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
