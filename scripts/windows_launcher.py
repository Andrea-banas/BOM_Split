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
from threading import Condition, Thread
from time import monotonic, sleep
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

PROJECT = Path(__file__).resolve().parents[1]
CONFIG_NAME = "bom-split.local.toml"
HOST, PORT = "127.0.0.1", 5000
READY_PATH = "/_bom_split_launcher_ready"
STOP_PATH = "/_bom_split_launcher_stop"
NONCE_HEADER = "X-BOM-Split-Nonce"
PROOF_HEADER = "X-BOM-Split-Proof"
START_TIMEOUT = 30
STOP_TIMEOUT = 60
_NONCE = re.compile(r"[0-9a-f]{32}")
_DIGEST = re.compile(r"[0-9a-f]{64}")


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


@dataclass(frozen=True)
class Instance:
    project: str
    settings: str
    version: str
    session: str
    stopping: bool = False

    @property
    def payload(self) -> str:
        return ":".join((self.project, self.settings, self.version, self.session, str(int(self.stopping))))


def _project_id() -> str:
    return sha256(os.path.normcase(str(PROJECT)).encode()).hexdigest()


def source_version(project: Path) -> str:
    app = project / "app"
    paths = {project / "scripts/windows_launcher.py"}
    console_launcher = project / "scripts/windows_console_launcher.ps1"
    if console_launcher.is_file():
        paths.add(console_launcher)
    paths.update(app.rglob("*.py"))
    for folder in (app / "web/templates", app / "web/static"):
        paths.update(path for path in folder.rglob("*") if path.is_file() and "__pycache__" not in path.parts)
    digest = sha256()
    for path in sorted(paths):
        digest.update(path.relative_to(project).as_posix().encode() + b"\0")
        digest.update(sha256(path.read_bytes()).digest())
    return digest.hexdigest()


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
        raise LaunchError(f"Databáze není platná BOM Split SQLite v3: {database}. {error}") from error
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
                    raise LaunchError("Jiný launcher právě spouští nebo ukončuje aplikaci. Zkuste to znovu.") from None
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


def _proof(key: bytes, action: str, nonce: str, value: str) -> str:
    return hmac.digest(key, f"{action}:{nonce}:{value}".encode("ascii"), "sha256").hex()


def _control_response(request: Request, status: int) -> str | None:
    try:
        with PROBE.open(request, timeout=1) as response:
            if response.geturl() != request.full_url or response.status != status:
                return None
            return response.read(320).decode("ascii")
    except (OSError, HTTPException, UnicodeError):
        return None


def _running_instance(key: bytes) -> Instance | str | None:
    nonce = token_hex(16)
    request = Request(f"http://{HOST}:{PORT}{READY_PATH}", headers={NONCE_HEADER: nonce})
    data = _control_response(request, 200)
    if data is None:
        return None
    fields = data.split(":")
    if len(fields) == 2 and all(_DIGEST.fullmatch(field) for field in fields):
        fingerprint, signature = fields
        legacy = hmac.digest(key, f"{nonce}:{fingerprint}".encode("ascii"), "sha256").hex()
        return fingerprint if hmac.compare_digest(signature, legacy) else None
    if (len(fields) != 6 or not all(_DIGEST.fullmatch(field) for field in (*fields[:3], fields[5]))
            or not _NONCE.fullmatch(fields[3]) or fields[4] not in {"0", "1"}):
        return None
    instance = Instance(*fields[:4], fields[4] == "1")
    if hmac.compare_digest(fields[5], _proof(key, "ready", nonce, instance.payload)):
        return instance
    return None


def _port_in_use() -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind((HOST, PORT))
        except OSError:
            return True
    return False


def _check_running(running: Instance | str | None, settings: Settings, version: str) -> None:
    if isinstance(running, Instance) and running.project == _project_id():
        if running.stopping:
            raise LaunchError("BOM Split právě dokončuje práci a ukončuje se. Potom znovu použijte Start_BOM_Split.cmd.")
        if running.version != version or running.settings != settings.fingerprint:
            reason = "starší nebo jiná verze kódu" if running.version != version else "jiné místní nastavení"
            raise LaunchError(f"Už běží {reason}. Uložte rozpracovaný formulář, spusťte Stop_BOM_Split.cmd "
                              "a po potvrzení ukončení spusťte Start_BOM_Split.cmd.")
        return
    if isinstance(running, str) and running == settings.fingerprint:
        raise LaunchError("Běží starší launcher bez podpory bezpečného Stop. Dokončete rozpracované úlohy, "
                          "ukončete původní ověřený server jeho vlastním ovládáním a znovu použijte Start_BOM_Split.cmd.")
    raise LaunchError(f"Adresa {HOST}:{PORT} je obsazená jinou aplikací nebo neověřenou instancí BOM Split.")


def _ensure_server(settings: Settings, runtime: Path, version: str) -> None:
    with _startup_lock(runtime):
        key = _key(runtime, create=True)
        if _port_in_use():
            _check_running(_running_instance(key), settings, version)
            return

        _prepare_uploads(settings.uploads)
        log_path = runtime / "server.log"
        session = token_hex(16)
        cache = runtime / f"unused-pycache-{session}"
        with log_path.open("ab") as log:
            server = subprocess.Popen(
                [sys.executable, "-I", "-B", "-X", "utf8", "-X", f"pycache_prefix={cache}", __file__,
                 "--serve", version, settings.fingerprint, session], cwd=PROJECT,
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
            )
        deadline = monotonic() + START_TIMEOUT
        expected = Instance(_project_id(), settings.fingerprint, version, session)
        while server.poll() is None and monotonic() < deadline:
            if _running_instance(key) == expected:
                return
            sleep(0.2)
        raise LaunchError(f"Server se nepodařilo spustit na {HOST}:{PORT}. Podrobnosti: {log_path}")


def _stop_server(runtime: Path) -> None:
    with _startup_lock(runtime):
        if not _port_in_use():
            print("BOM Split neběží.")
            return
        try:
            key = _key(runtime)
        except FileNotFoundError:
            raise LaunchError("Běžící instanci nelze ověřit. Žádný proces nebyl ukončen.") from None
        instance = _running_instance(key)
        if not isinstance(instance, Instance) or instance.project != _project_id():
            raise LaunchError("Běžící instanci nelze ověřit nebo nepodporuje bezpečný Stop. Žádný proces nebyl ukončen.")
        if not instance.stopping:
            nonce = token_hex(16)
            request = Request(f"http://{HOST}:{PORT}{STOP_PATH}", data=b"", headers={
                NONCE_HEADER: nonce, PROOF_HEADER: _proof(key, "stop", nonce, instance.session),
            })
            accepted = _control_response(request, 202)
            if not hmac.compare_digest(accepted or "", _proof(key, "accepted", nonce, instance.session)):
                raise LaunchError("Ukončení nebylo ověřeno. Launcher neukončuje žádný proces násilím.")
        print("BOM Split dokončuje probíhající požadavky…", flush=True)
        deadline = monotonic() + STOP_TIMEOUT
        while _port_in_use():
            if monotonic() >= deadline:
                raise LaunchError("Ukončení stále čeká na rozpracované požadavky nebo je port obsazený. "
                                  "Počkejte a znovu použijte Stop_BOM_Split.cmd.")
            sleep(0.2)
        print("BOM Split je ukončený.")


class DrainGate:
    """Po zastavení přijímá jen ovládací požadavky a dokončí i streamované odpovědi."""

    def __init__(self, app):
        self.app = app
        self.condition = Condition()
        self.active = 0
        self.stopping = False

    def __call__(self, environ, start_response):
        if environ["PATH_INFO"] in {READY_PATH, STOP_PATH}:
            return self.app(environ, start_response)
        return self._request(environ, start_response)

    def _request(self, environ, start_response):
        with self.condition:
            accepted = not self.stopping
            if accepted:
                self.active += 1
        if not accepted:
            start_response("503 Service Unavailable", [("Content-Type", "text/plain; charset=utf-8")])
            yield b"BOM Split is finishing active requests before shutdown."
            return
        try:
            response = self.app(environ, start_response)
            try:
                for block in response:
                    yield block
            finally:
                close = getattr(response, "close", None)
                if close is not None:
                    close()
        finally:
            with self.condition:
                self.active -= 1
                self.condition.notify_all()

    def stop(self, shutdown) -> None:
        with self.condition:
            if self.stopping:
                return
            self.stopping = True

        def finish():
            with self.condition:
                self.condition.wait_for(lambda: self.active == 0)
            shutdown()

        Thread(target=finish, daemon=True).start()


def _serve(settings: Settings, key: bytes, version: str, session: str) -> None:
    from flask import Response, abort, request
    from werkzeug.serving import ThreadedWSGIServer

    from app.web.dev import create_app

    os.environ.update(
        BOM_SPLIT_DATABASE_PATH=str(settings.database), BOM_SPLIT_UPLOAD_DIR=upload_path(settings.uploads),
        BOM_SPLIT_DEV_ALLOW_SOURCING_EDIT="1" if settings.allow_edit else "0", FLASK_DEBUG="0",
    )
    app = create_app()
    app.debug = False
    gate = DrainGate(app)
    if source_version(PROJECT) != version:
        raise LaunchError("Zdrojový kód se během startu změnil. Spusťte launcher znovu.")

    def control_nonce() -> str:
        nonce = request.headers.get(NONCE_HEADER, "")
        if request.remote_addr != HOST or not _NONCE.fullmatch(nonce):
            abort(404)
        return nonce

    @app.get(READY_PATH)
    def launcher_ready() -> Response:
        nonce = control_nonce()
        current = Instance(_project_id(), settings.fingerprint, version, session, gate.stopping)
        return Response(f"{current.payload}:{_proof(key, 'ready', nonce, current.payload)}", mimetype="text/plain",
                        headers={"Cache-Control": "no-store"})

    @app.post(STOP_PATH)
    def launcher_stop() -> Response:
        nonce = control_nonce()
        proof = request.headers.get(PROOF_HEADER, "")
        if not _DIGEST.fullmatch(proof) or not hmac.compare_digest(proof, _proof(key, "stop", nonce, session)):
            abort(404)
        gate.stop(server.shutdown)
        return Response(_proof(key, "accepted", nonce, session), status=202, mimetype="text/plain",
                        headers={"Cache-Control": "no-store"})

    class LocalServer(ThreadedWSGIServer):
        allow_reuse_address = False
        allow_reuse_port = False
        daemon_threads = False

        def server_bind(self) -> None:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()

    with LocalServer(HOST, PORT, gate) as server:
        server.serve_forever()


def main() -> int:
    try:
        if os.name != "nt" or sys.version_info < (3, 11):
            raise LaunchError("Launcher vyžaduje Windows a Python 3.11 nebo novější.")
        data_dir = os.environ.get("LOCALAPPDATA")
        if not data_dir:
            raise LaunchError("Proměnná LOCALAPPDATA není dostupná.")
        args = sys.argv[1:]
        data = _local_path(data_dir, "LOCALAPPDATA") / "BOM_Split"
        runtime = (data / "launcher").resolve()
        if _overlap(runtime, PROJECT):
            raise LaunchError("Složka launcheru musí být mimo projekt.")
        if args == ["--stop"]:
            _stop_server(runtime)
            return 0
        serving = (len(args) == 4 and args[0] == "--serve" and _DIGEST.fullmatch(args[1])
                   and _DIGEST.fullmatch(args[2]) and _NONCE.fullmatch(args[3]))
        if args and not serving:
            raise LaunchError("Spusťte Start_BOM_Split.cmd nebo Stop_BOM_Split.cmd bez parametrů.")
        version = source_version(PROJECT)
        sys.path.insert(0, str(PROJECT))
        try:
            import_module("app.web.dev")  # ověří také běhové importy Flask a openpyxl
        except ImportError as error:
            raise LaunchError(f"Ve virtuálním prostředí chybí funkční závislost. {error}") from error

        settings = load_settings(PROJECT, data)
        check_database(settings.database)
        if serving:
            if args[1:3] != [version, settings.fingerprint]:
                raise LaunchError("Konfigurace nebo zdrojový kód se během startu změnil. Spusťte launcher znovu.")
            _serve(settings, _key(runtime), version, args[3])
            return 0
        _ensure_server(settings, runtime, version)
        url = f"http://{HOST}:{PORT}/bom-split/"
        if not webbrowser.open(url):
            raise LaunchError(f"Aplikace běží, prohlížeč se nepodařilo otevřít. Otevřete ručně {url}")
        return 0
    except (LaunchError, OSError, RuntimeError, ValueError) as error:
        print(f"BOM Split: {error}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
