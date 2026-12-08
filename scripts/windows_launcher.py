"""Spuštění samostatné místní aplikace z existujícího virtuálního prostředí."""

from __future__ import annotations

import hmac
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import webbrowser
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from http.client import HTTPException
from importlib import import_module
from pathlib import Path
from secrets import token_bytes, token_hex
from time import monotonic, sleep
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

PROJECT = Path(__file__).resolve().parents[1]
CONFIG_NAME = "bom-split.local.toml"
HOST, PORT = "127.0.0.1", 5000
READY_PATH = "/_bom_split_launcher_ready"
NONCE_HEADER = "X-BOM-Split-Nonce"
START_TIMEOUT = 30


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


PROBE = build_opener(ProxyHandler({}), _NoRedirect())


class LaunchError(Exception):
    pass


@dataclass(frozen=True)
class Settings:
    database: Path
    uploads: Path
    allow_edit: bool

    @property
    def fingerprint(self) -> str:
        paths = [os.path.normcase(str(path)) for path in (PROJECT, self.database, self.uploads)]
        return sha256(json.dumps([*paths, self.allow_edit]).encode()).hexdigest()


def _local_path(value: object, key: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise LaunchError(f"{key} musí obsahovat absolutní místní cestu.")
    path = Path(value)
    if not path.is_absolute() or (os.name == "nt" and not re.fullmatch(r"[A-Za-z]:", path.drive)):
        raise LaunchError(f"{key} musí obsahovat běžnou absolutní cestu na místním disku.")
    return path.resolve()


def _overlap(first: Path, second: Path) -> bool:
    return first.is_relative_to(second) or second.is_relative_to(first)


def load_settings(project: Path, data: Path) -> Settings:
    import tomllib

    local_config = project / CONFIG_NAME
    try:
        with local_config.open("rb") as stream:
            config = tomllib.load(stream)
    except FileNotFoundError:
        config = {}
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as error:
        raise LaunchError(f"Místní konfiguraci {local_config} nelze načíst. {error}") from error
    if config.keys() - {"database_path", "upload_dir", "allow_sourcing_edit"}:
        raise LaunchError(f"Neznámé nastavení v {local_config}.")
    default_db = (data / "data" / "sourcing.sqlite3").resolve()
    default_uploads = (data / "uploads").resolve()
    database = _local_path(config.get("database_path", str(default_db)), "database_path")
    uploads = _local_path(config.get("upload_dir", str(default_uploads)), "upload_dir")
    allow_edit = config.get("allow_sourcing_edit", False)
    if type(allow_edit) is not bool:
        raise LaunchError("allow_sourcing_edit musí být true nebo false.")
    if database != default_db and _overlap(uploads, default_uploads):
        raise LaunchError("Jiná databáze vyžaduje samostatný upload_dir mimo výchozí složku uploadů.")
    if database.is_relative_to(project) or _overlap(uploads, project) or _overlap(database, uploads):
        raise LaunchError("Databáze a soukromé uploady musí být mimo projekt a nesmí se překrývat.")
    runtime = (data / "launcher").resolve()
    if _overlap(runtime, project) or _overlap(runtime, uploads) or _overlap(runtime, database):
        raise LaunchError("Složka launcheru musí být oddělená od projektu, databáze a uploadů.")
    return Settings(database, uploads, allow_edit)


def check_database(database: Path) -> None:
    from app.core.database import DatabaseSchemaError, ItemDatabase

    if not database.is_file():
        raise LaunchError(f"Databáze neexistuje: {database}")
    try:
        ItemDatabase(database).check_schema()
    except DatabaseSchemaError as error:
        raise LaunchError(f"Databáze není platná BOM Split SQLite v2: {database}. {error}") from error
    except (OSError, sqlite3.Error) as error:
        raise LaunchError(f"Databázi nelze přečíst: {database}. {error}") from error


def upload_path(path: Path) -> str:
    return "\\\\?\\" + str(path) if os.name == "nt" else str(path)


def _prepare_uploads(path: Path) -> None:
    from tempfile import TemporaryFile

    target = Path(upload_path(path))
    try:
        target.mkdir(parents=True, exist_ok=True)
        with TemporaryFile(dir=target):
            pass
    except OSError as error:
        raise LaunchError(f"Soukromá složka pro uploady není zapisovatelná: {path}. {error}") from error


@contextmanager
def _startup_lock(runtime: Path):
    import msvcrt

    runtime.mkdir(parents=True, exist_ok=True)
    deadline = monotonic() + START_TIMEOUT + 5
    with (runtime / "startup.lock").open("a+b") as stream:
        while True:
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                if monotonic() >= deadline:
                    raise LaunchError("Jiný launcher právě spouští aplikaci. Zkuste to znovu.") from None
                sleep(0.15)
            else:
                break
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def _key(runtime: Path, *, create: bool = False) -> bytes:
    file = runtime / "ready.key"
    if create and not file.exists():
        temporary = file.with_suffix(".tmp")
        temporary.write_bytes(token_bytes(32))
        temporary.replace(file)
    key = file.read_bytes()
    if len(key) != 32:
        raise LaunchError(f"Ověřovací klíč launcheru je poškozený: {file}")
    return key


def _signature(key: bytes, nonce: str, fingerprint: str) -> str:
    return hmac.digest(key, f"{nonce}:{fingerprint}".encode("ascii"), "sha256").hex()


def _running_fingerprint(key: bytes) -> str | None:
    nonce = token_hex(16)
    request = Request(f"http://{HOST}:{PORT}{READY_PATH}", headers={NONCE_HEADER: nonce})
    try:
        with PROBE.open(request, timeout=1) as response:
            if response.geturl() != request.full_url or response.status != 200:
                return None
            data = response.read(130).decode("ascii")
    except (OSError, HTTPException, UnicodeError):
        return None
    match = re.fullmatch(r"([0-9a-f]{64}):([0-9a-f]{64})", data)
    if match is None:
        return None
    fingerprint, signature = match.groups()
    return fingerprint if hmac.compare_digest(signature, _signature(key, nonce, fingerprint)) else None


def _port_in_use() -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind((HOST, PORT))
        except OSError:
            return True
    return False


def _ensure_server(settings: Settings, runtime: Path) -> None:
    with _startup_lock(runtime):
        key = _key(runtime, create=True)
        if _port_in_use():
            running = _running_fingerprint(key)
            if running == settings.fingerprint:
                return
            if running:
                raise LaunchError(f"Na {HOST}:{PORT} už běží BOM Split s jiným projektem nebo nastavením.")
            raise LaunchError(f"Adresa {HOST}:{PORT} je obsazená jinou aplikací nebo starší instancí BOM Split.")

        _prepare_uploads(settings.uploads)
        log_path = runtime / "server.log"
        with log_path.open("ab") as log:
            server = subprocess.Popen(
                [sys.executable, "-I", "-B", "-X", "utf8", __file__, "--serve"], cwd=PROJECT,
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
            )
        deadline = monotonic() + START_TIMEOUT
        try:
            while server.poll() is None and monotonic() < deadline:
                if _running_fingerprint(key) == settings.fingerprint:
                    return
                sleep(0.2)
        except BaseException:
            if server.poll() is None:
                server.terminate()
            raise
        if server.poll() is None:
            server.terminate()
        raise LaunchError(f"Server se nepodařilo spustit na {HOST}:{PORT}. Podrobnosti: {log_path}")


def _serve(settings: Settings, key: bytes) -> None:
    from flask import Response, abort, request
    from werkzeug.serving import ThreadedWSGIServer

    from app.web.dev import create_app

    os.environ.update(
        BOM_SPLIT_DATABASE_PATH=str(settings.database), BOM_SPLIT_UPLOAD_DIR=upload_path(settings.uploads),
        BOM_SPLIT_DEV_ALLOW_SOURCING_EDIT="1" if settings.allow_edit else "0", FLASK_DEBUG="0",
    )
    app = create_app()
    app.debug = False
    fingerprint = settings.fingerprint

    @app.get(READY_PATH)
    def launcher_ready() -> Response:
        nonce = request.headers.get(NONCE_HEADER, "")
        if request.remote_addr != HOST or not re.fullmatch(r"[0-9a-f]{32}", nonce):
            abort(404)
        return Response(f"{fingerprint}:{_signature(key, nonce, fingerprint)}", mimetype="text/plain",
                        headers={"Cache-Control": "no-store"})

    class LocalServer(ThreadedWSGIServer):
        allow_reuse_address = False
        allow_reuse_port = False

        def server_bind(self) -> None:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()

    with LocalServer(HOST, PORT, app) as server:
        server.serve_forever()


def main() -> int:
    try:
        if os.name != "nt" or sys.version_info < (3, 11):
            raise LaunchError("Launcher vyžaduje Windows a Python 3.11 nebo novější.")
        data_dir = os.environ.get("LOCALAPPDATA")
        if not data_dir:
            raise LaunchError("Proměnná LOCALAPPDATA není dostupná.")
        if sys.argv[1:] not in ([], ["--serve"]):
            raise LaunchError("Spusťte soubor Start_BOM_Split.cmd bez parametrů.")
        sys.path.insert(0, str(PROJECT))
        try:
            import_module("app.web.dev")  # ověří také běhové importy Flask a openpyxl
        except ImportError as error:
            raise LaunchError(f"Ve virtuálním prostředí chybí funkční závislost. {error}") from error

        data = _local_path(data_dir, "LOCALAPPDATA") / "BOM_Split"
        settings = load_settings(PROJECT, data)
        check_database(settings.database)
        runtime = data / "launcher"
        if sys.argv[1:]:
            _serve(settings, _key(runtime))
            return 0
        _ensure_server(settings, runtime)
        url = f"http://{HOST}:{PORT}/bom-split/"
        if not webbrowser.open(url):
            raise LaunchError(f"Aplikace běží, prohlížeč se nepodařilo otevřít. Otevřete ručně {url}")
        return 0
    except (LaunchError, OSError, RuntimeError, ValueError) as error:
        print(f"BOM Split: {error}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
