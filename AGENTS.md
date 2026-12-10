# Pravidla vývoje projektu

- Zachovávej chování a omezení uvedená v `docs/ROADMAP_v1.1.0.md`,
  `REVISION_SPEC.md`, `README.md` a `INTEGRATION.md`. Při změně chování
  aktualizuj související dokumentaci.
- Pro testy a QA používej výhradně syntetická data. Testy nesmějí zapisovat
  do skutečné sourcingové databáze. Do Gitu nikdy nepřidávej skutečná firemní
  data, místní konfiguraci, přihlašovací údaje, uploady, exporty ani databáze.
- Skutečnou osobní nebo produkční sourcingovou databázi považuj při vývoji
  pouze za zdroj pro čtení. Neinicializuj ji, nemigruj ani neupravuj. Změny
  schématu vyžadují výslovnou migraci a testy nad syntetickou databází.
- Spusť celou sadu příkazem
  `.\.venv\Scripts\python.exe -B scripts\run_tests.py -q` a poté spusť
  `.\.venv\Scripts\python.exe -m pip check`. Runner ve Windows vytvoří
  `C:\BST` (jinde `BST` v systémovém dočasném adresáři) pouze tehdy, když
  cesta neexistuje, a před použitím zapíše značku vlastnictví. Existující
  neověřenou složku nikdy nepřebírej, neupravuj ani nemaž; zastav se a oznam
  problém. Každý běh používá jedinečný podadresář a úklid odstraní pouze jej,
  včetně případů, kdy pytest selže; ve Windows použije rozšířené cesty.
  Nenahrazuj tento postup sdílenou ani ručně uklízenou testovací cestou.
- Runner přidává prefix `\\?\` k cestám testovacích uploadů uvnitř vlastního
  běhu ve Windows, stejně jako launcher. Cesty SQLite ponechá bez prefixu,
  aby fungovalo `Path.as_uri()` i zpracování SQLite URI.
- Cesty k souborům a uploadům udržuj soukromé. Zachovávej autentizaci, CSRF,
  kontroly vlastnictví, bezpečné zpracování uploadů a atomický export.
- Webové rozhraní udržuj v angličtině. Dodržuj zavedený styl Pythonu
  a podporuj Python 3.11 nebo novější.
- Projektovou dokumentaci piš česky; přesné anglické názvy ovládacích prvků,
  příkazů, polí a formátů souborů ponechávej beze změny. Účel souborů
  README, uživatelského návodu, integrace, revizní specifikace, vývojových
  pravidel a roadmapy nezaměňuj. Podrobnosti neopakuj, odkazuj na jejich
  autoritativní dokument.
- Ověřuj popsané příkazy, konfigurační klíče, cesty, názvy ovládacích prvků
  a pravidla výstupů podle aktuálního zdrojového kódu a šablon. Udržuj
  roadmapu v souladu se skutečným stavem GitHub PR a jeho sloučení.
- Pracuj na zadané existující větvi a PR. Bez výslovného požadavku
  neprováděj force-push ani neslučuj PR.
