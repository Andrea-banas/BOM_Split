# Project development rules

- Preserve the behavior and constraints in `docs/ROADMAP_v1.1.0.md`,
  `REVISION_SPEC.md`, `README.md`, and `INTEGRATION.md`. Update relevant
  documentation when behavior changes.
- Keep all test and QA inputs synthetic. Never use tests to write to the real
  sourcing database, and never commit real business data, local configuration,
  credentials, uploads, exports, or database files.
- Treat the configured production or personal sourcing database as read-only
  during development. Do not initialize, migrate, or modify it. Database
  schema changes require an explicit migration and synthetic database tests.
- Run the full suite with
  `.\.venv\Scripts\python.exe -B scripts\run_tests.py -q`, then run
  `.\.venv\Scripts\python.exe -m pip check`. The runner creates `C:\BST` on
  Windows (or `BST` under the system temporary directory elsewhere) only when
  that path is absent, and writes its ownership marker before use. Never adopt,
  alter, or delete an existing unverified directory; stop and report it instead.
  Each run gets one unique directory, and cleanup removes only that directory
  with Windows extended paths, including when pytest fails. Do not replace it
  with a shared or manually cleaned test path.
- The test runner applies the launcher's `\\?\` extended-path prefix to
  Windows upload directories under its owned run directory. Keep SQLite paths
  unprefixed so `Path.as_uri()` and SQLite URI handling remain valid.
- Keep filesystem and upload paths private. Preserve authentication, CSRF,
  ownership checks, safe upload handling, and atomic export behavior.
- Keep the web UI in English. Follow the existing Python style and support
  Python 3.11 or newer.
- Work on the requested existing branch and PR. Do not force-push or merge a PR
  unless explicitly requested.
