import os
import socket
import sqlite3
import stat
from contextlib import contextmanager, closing
from threading import Event

import pytest

from app.core.database import ItemData, ItemDatabase
from app.web.sourcing_validation import sourcing_database_is_writable
from scripts import windows_launcher as launcher


def test_default_configuration_stays_outside_project(tmp_path):
    project = tmp_path / "BOM Split project"
    data = tmp_path / "user data"
    settings = launcher.load_settings(project, data)
    assert settings == launcher.Settings(data / "data/sourcing.sqlite3", data / "uploads", False)
    assert not data.exists()


def test_explicit_database_uses_separate_uploads_and_permissions(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    data = tmp_path / "user"
    database = tmp_path / "sample.sqlite3"
    uploads = tmp_path / "sample uploads"
    config = project / launcher.CONFIG_NAME
    config.write_text(f"database_path = '{database}'\nallow_sourcing_edit = true\n", encoding="utf-8")
    with pytest.raises(launcher.LaunchError, match="samostatný upload_dir"):
        launcher.load_settings(project, data)
    with config.open("a", encoding="utf-8") as file:
        file.write(f"upload_dir = '{uploads}'\n")
    assert launcher.load_settings(project, data) == launcher.Settings(database, uploads, True)
    assert launcher.upload_path(uploads) == ("\\\\?\\" + str(uploads) if os.name == "nt" else str(uploads))
    launcher._prepare_uploads(uploads)
    assert uploads.is_dir() and not list(uploads.iterdir())


@pytest.mark.parametrize("config", [
    "allow_sourcing_edit = 'true'", "database_path = 'relative.sqlite3'", "unknown_option = true", "upload_dir = [",
])
def test_invalid_local_configuration_is_rejected(tmp_path, config):
    (tmp_path / launcher.CONFIG_NAME).write_text(config, encoding="utf-8")
    with pytest.raises(launcher.LaunchError):
        launcher.load_settings(tmp_path, tmp_path.parent / "local")


def test_database_check_never_initializes_and_accepts_existing_read_only_v2(tmp_path):
    path = tmp_path / "sourcing.sqlite3"
    with pytest.raises(launcher.LaunchError, match="neexistuje"):
        launcher.check_database(path)
    assert not path.exists()
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA user_version=1")
    original = path.read_bytes()
    with pytest.raises(launcher.LaunchError, match="SQLite v3"):
        launcher.check_database(path)
    assert path.read_bytes() == original

    real_path = tmp_path / "v2.sqlite3"
    database = ItemDatabase(real_path)
    database.initialize()
    database.insert(ItemData("SYNTH-0001", sourcing="Buy America", material_type="Synthetic"))
    original = real_path.read_bytes()
    real_path.chmod(stat.S_IREAD)
    try:
        launcher.check_database(real_path)
        assert real_path.read_bytes() == original
        if os.name == "nt":
            assert not sourcing_database_is_writable(real_path)
    finally:
        real_path.chmod(stat.S_IREAD | stat.S_IWRITE)


@pytest.mark.parametrize(("case", "message"), [
    ("matching", None), ("other_configuration", "jiné místní nastavení"), ("older", "starší nebo jiná verze"),
    ("draining", "dokončuje"), ("legacy", "bez podpory bezpečného Stop"), ("foreign", "obsazená"),
])
def test_occupied_port_only_reuses_verified_matching_instance(tmp_path, monkeypatch, case, message):
    @contextmanager
    def lock(runtime):
        yield

    settings = launcher.Settings(tmp_path / "db.sqlite3", tmp_path / "uploads", False)
    project, latest, session = launcher._project_id(), "1" * 64, "2" * 32
    responses = {
        "matching": launcher.Instance(project, settings.fingerprint, latest, session),
        "other_configuration": launcher.Instance(project, "3" * 64, latest, session),
        "older": launcher.Instance(project, settings.fingerprint, "4" * 64, session),
        "draining": launcher.Instance(project, settings.fingerprint, latest, session, True),
        "legacy": settings.fingerprint,
        "foreign": None,
    }
    monkeypatch.setattr(launcher, "_startup_lock", lock)
    monkeypatch.setattr(launcher, "_key", lambda *args, **kwargs: bytes(32))
    monkeypatch.setattr(launcher, "_port_in_use", lambda: True)
    monkeypatch.setattr(launcher, "_running_instance", lambda key: responses[case])
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("Unexpected process start"))
    if message is None:
        launcher._ensure_server(settings, tmp_path, latest)
    else:
        with pytest.raises(launcher.LaunchError, match=message):
            launcher._ensure_server(settings, tmp_path, latest)


def test_readiness_proves_identity_and_edit_configuration(tmp_path, monkeypatch):
    settings = launcher.Settings(tmp_path / "db.sqlite3", tmp_path / "uploads", False)
    editable = launcher.Settings(settings.database, settings.uploads, True)
    assert settings.fingerprint != editable.fingerprint
    key = bytes(32)
    instance = launcher.Instance(launcher._project_id(), settings.fingerprint, "1" * 64, "2" * 32)

    class Response:
        status = 200

        def __init__(self, request, signer):
            self.request = request
            self.signer = signer

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def geturl(self):
            return self.request.full_url

        def read(self, length):
            nonce = self.request.get_header(launcher.NONCE_HEADER.capitalize())
            digest = launcher._proof(self.signer, "ready", nonce, instance.payload)
            return f"{instance.payload}:{digest}".encode()

    monkeypatch.setattr(launcher.PROBE, "open", lambda request, timeout: Response(request, key))
    assert launcher._running_instance(key) == instance
    assert launcher._running_instance(bytes([1]) * 32) is None


def test_version_detects_local_edits_even_with_same_file_size_and_timestamp(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/windows_launcher.py").write_bytes(b"launcher")
    console_launcher = tmp_path / "scripts/windows_console_launcher.ps1"
    console_launcher.write_bytes(b"console launcher")
    code = tmp_path / "app/main.py"
    code.parent.mkdir()
    code.write_bytes(b"value = 1")
    style = tmp_path / "app/web/static/style.css"
    style.parent.mkdir(parents=True)
    style.write_bytes(b"body {}")
    original = launcher.source_version(tmp_path)
    (tmp_path / launcher.CONFIG_NAME).write_text("allow_sourcing_edit = true", encoding="utf-8")
    assert launcher.source_version(tmp_path) == original
    metadata = code.stat()
    code.write_bytes(b"value = 2")
    os.utime(code, ns=(metadata.st_atime_ns, metadata.st_mtime_ns))
    changed = launcher.source_version(tmp_path)
    assert changed != original
    style.unlink()
    after_delete = launcher.source_version(tmp_path)
    assert after_delete != changed
    console_launcher.write_bytes(b"updated console launcher")
    assert launcher.source_version(tmp_path) != after_delete


@pytest.mark.parametrize("case", ["unverified", "legacy", "different_project"])
def test_stop_refuses_to_send_any_request_to_stop_unverified_instance(tmp_path, monkeypatch, case):
    @contextmanager
    def lock(runtime):
        yield

    responses = {"unverified": None, "legacy": "1" * 64,
                 "different_project": launcher.Instance("2" * 64, "3" * 64, "4" * 64, "5" * 32)}
    monkeypatch.setattr(launcher, "_startup_lock", lock)
    monkeypatch.setattr(launcher, "_key", lambda runtime: bytes(32))
    monkeypatch.setattr(launcher, "_port_in_use", lambda: True)
    monkeypatch.setattr(launcher, "_running_instance", lambda key: responses[case])
    monkeypatch.setattr(launcher, "_control_response", lambda *args: pytest.fail("Unexpected stop command"))
    with pytest.raises(launcher.LaunchError, match="nelze ověřit"):
        launcher._stop_server(tmp_path)


def test_stop_is_bound_to_the_verified_session_even_if_listener_changes(tmp_path, monkeypatch):
    @contextmanager
    def lock(runtime):
        yield

    key = bytes(32)
    old = launcher.Instance(launcher._project_id(), "1" * 64, "2" * 64, "3" * 32)
    replacement = launcher.Instance(old.project, old.settings, old.version, "4" * 32)
    monkeypatch.setattr(launcher, "_startup_lock", lock)
    monkeypatch.setattr(launcher, "_key", lambda runtime: key)
    monkeypatch.setattr(launcher, "_port_in_use", lambda: True)
    monkeypatch.setattr(launcher, "_running_instance", lambda secret: old)

    def replacement_response(request, status):
        nonce = request.get_header(launcher.NONCE_HEADER.capitalize())
        proof = request.get_header(launcher.PROOF_HEADER.capitalize())
        assert request.get_method() == "POST" and status == 202
        assert proof == launcher._proof(key, "stop", nonce, old.session)
        assert proof != launcher._proof(key, "stop", nonce, replacement.session)
        return None

    monkeypatch.setattr(launcher, "_control_response", replacement_response)
    with pytest.raises(launcher.LaunchError, match="nebylo ověřeno"):
        launcher._stop_server(tmp_path)


def test_shutdown_waits_for_stream_and_refuses_new_work():
    closed, stopped = Event(), Event()
    status = []

    def streaming_app(environ, start):
        start("200 OK", [])
        try:
            yield b"report"
        finally:
            closed.set()

    gate = launcher.DrainGate(streaming_app)
    start = lambda result, headers: status.append(result)
    response = gate({"PATH_INFO": "/export"}, start)
    assert next(response) == b"report"
    gate.stop(stopped.set)
    assert gate.active == 1 and not stopped.is_set()
    assert list(gate({"PATH_INFO": "/new-work"}, start))
    assert status == ["200 OK", "503 Service Unavailable"]
    assert list(response) == []
    assert closed.is_set() and stopped.wait(2)


@pytest.mark.skipif(os.name != "nt", reason="Windows exclusive socket binding")
def test_exclusive_port_probe_detects_listeners_and_allows_restart(monkeypatch):
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind((launcher.HOST, 0))
        listener.listen()
        monkeypatch.setattr(launcher, "PORT", listener.getsockname()[1])
        assert launcher._port_in_use()
    assert not launcher._port_in_use()
