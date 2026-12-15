# Pravidla vývoje projektu

## Kontinuita, rozsah a schvalování změn

- Před prací načti `STATUS.md`, `PROJECT.md` a relevantní rozhodnutí v
  `DECISIONS.md`. Navaž na poslední ověřený stav. Po dokončení práce, která
  mění stav projektu, zapiš do `STATUS.md` ověřený commit, výsledky ověření,
  otevřené body a nejbližší úkol.
- Používej jedinou pracovní kopii určenou pro projekt a její existující
  `.venv`.
  Bez výslovného schválení nevytvářej další klon, worktree ani prostředí.
  Pracuj na zadané větvi a v existujícím PR, pokud k úkolu patří.
- Omez změny na zadaný účel a před předáním projdi celý diff. U
  dokumentačního úkolu upravuj jen zadanou nebo výslovně schválenou
  dokumentaci. Změnu rozsahu nejprve předlož uživateli ke schválení.
  Rozpracované změny uživatele zachovej.
- Na začátku ověř pracovní strom, větev, `HEAD`, upstream a jejich vztah
  ke vzdálené větvi. Před pushem znovu ověř, že vzdálená větev odpovídá
  očekávanému stavu. Odchylku vyřeš před zápisem do vzdáleného repozitáře
  a zachovej existující historii. Po pushi ověř čistotu pracovního stromu
  a shodu lokálního a vzdáleného commitu.
- Před commitem a pushem předlož uživateli ke schválení diff, rozsah změn,
  výsledek ověření a cílovou větev. Vyčkej na výslovné schválení, které
  může pokrýt obě operace. Pokud se schválený diff nebo cíl
  změní, předlož změnu znovu. Force-push, sloučení PR, odstranění větve
  a vytvoření, změna či odstranění tagu nebo GitHub Release vyžadují
  samostatné výslovné schválení.

## Chování, testování a bezpečnost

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
