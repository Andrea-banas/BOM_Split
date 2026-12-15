# BOM Split – technická rozhodnutí

Přehled platných rozhodnutí po vydání v1.1.1 dne 15. 12. 2026. Podrobnosti jsou v odkazovaných dokumentech.

| Rozhodnutí | Důvod a důsledek | Zdroj |
|---|---|---|
| Práce navazuje v jediné určené pracovní kopii s existující `.venv` a ověřeným Git stavem. Rozsah změn se kontroluje a diff se předkládá ke schválení před commitem a pushem. | Zachovat kontinuitu a dohledatelnost schválených změn. | [AGENTS](AGENTS.md#kontinuita-rozsah-a-schvalování-změn) |
| Vývoj v1.1.1 je uzavřen. Podkladem pro předání správci je publikovaný tag `v1.1.1`. | Správce zajišťuje provozní ověření, schválení migrace a připravenost návratu. | [STATUS](STATUS.md#předání-správci-k-nasazení), [INTEGRATION](INTEGRATION.md) |
| Flask Blueprint v existujícím portálu; identita, oprávnění a CSRF z portálu. | Nedublovat autentizaci; oddělit lokální náhled od produkční integrace. | [INTEGRATION](INTEGRATION.md) |
| Skutečná sourcingová DB mimo checkout a při vývoji pouze pro čtení; automatické testy pouze syntetické. | Ochrana firemních dat a reprodukovatelnost. Schéma se nemigruje automaticky. | [AGENTS](AGENTS.md), [INTEGRATION](INTEGRATION.md) |
| Item je textový identifikátor; počáteční nuly a vnitřní znaky jsou významné. | Zabránit záměně různých položek. Normalizace odstraňuje jen úvodní mezery a pomlčky; ztracené nuly se nesmějí odhadovat. | [REVISION_SPEC](REVISION_SPEC.md), `app/core/item_normalization.py` |
| Numerický Item v XLSX vyžaduje bezpečnou nulovou masku a hodnotu v rozsahu 15 číslic. | Jednotná kontrola v revizi, sourcingovém importu a COST zastaví nejednoznačné párování, zápis či ocenění. | [Identita Item v XLSX](REVISION_SPEC.md#identita-item-v-xlsx) |
| Výpočty používají Decimal a jednoznačné vstupy; nula je platná hodnota. | Zachovat přesnost a nepřepisovat konfliktní ceny odhadem. Excelová reprezentace má samostatná přesně vymezená pravidla. | [REVISION_SPEC](REVISION_SPEC.md) |
| Full BOM export nese CostScope; označená revize zachovává rozsah zahrnutých podstromů. | Vyřazené podstromy nesmějí ovlivnit ceny. Staré neoznačené sešity a skupiny zachovávají historickou politiku. | [CostScope](docs/COST_SCOPE_REVISION_PROPOSAL_v1.1.1.md), [REVISION_SPEC](REVISION_SPEC.md) |
| Nové projektové exporty mají projektová metadata; historický legacy formát zůstává podporovaný. | Bezpečné názvy, identita projektu a nezávislé navýšení revize sešitu. Neplatná či rozporná metadata blokují zpracování. | [REVISION_SPEC](REVISION_SPEC.md) |
| Revize porovnává úplný Oracle BOM a ponechané položky Splitu odděleně; jeden změněný parametr = jeden řádek. | Zachovat sledování výkresů i mimo Split a úplnou historii změn. | [REVISION_SPEC](REVISION_SPEC.md) |
| First Item Record pouze ve společném reportu; první výskyt Item v konečném pořadí je Yes. | Umožňuje odfiltrovat opakované Item. Filtr Yes může skrýt jiné změny téhož Item; detailní reporty zůstávají úplné. | [REVISION_SPEC](REVISION_SPEC.md) |
| Sourcing v3 používá soft delete, reaktivaci a transakční audit. | Historie položky se neztrácí; import nesmí automaticky oživovat odstraněný Item. Migrace vyžaduje ověřenou zálohu a schválení. | [INTEGRATION](INTEGRATION.md) |
| Historické XLSX se validují přísně a dávka se zveřejňuje atomicky. | Zabránit ztrátě historie, aktivnímu obsahu a dílčím nekonzistentním výsledkům. Podpora Excel Save není všeobecné povolení doplňků. | [REVISION_SPEC](REVISION_SPEC.md), [INTEGRATION](INTEGRATION.md) |

## Údržba
Nová schválená rozhodnutí zaznamenej stručně: pravidlo, důvod, dopad a odkaz na autoritativní specifikaci. Nahrazené rozhodnutí označ nebo odstraň z aktuálního přehledu; historii zachová Git. Nezapisuj sem testovací logy ani rozpracované hypotézy jako hotová pravidla.
