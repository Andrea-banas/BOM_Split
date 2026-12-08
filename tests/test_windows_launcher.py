import os
import socket
import sqlite3
import stat
from contextlib import contextmanager, closing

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
    with pytest.raises(launcher.LaunchError, match="SQLite v2"):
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


@pytest.mark.parametrize("case", ["matching", "other_configuration", "foreign"])
def test_occupied_port_only_reuses_verified_matching_instance(tmp_path, monkeypatch, case):
    @contextmanager
    def lock(runtime):
        yield

    settings = launcher.Settings(tmp_path / "db.sqlite3", tmp_path / "uploads", False)
    responses = {"matching": settings.fingerprint, "other_configuration": "1" * 64, "foreign": None}
    monkeypatch.setattr(launcher, "_startup_lock", lock)
    monkeypatch.setattr(launcher, "_key", lambda *args, **kwargs: bytes(32))
    monkeypatch.setattr(launcher, "_port_in_use", lambda: True)
    monkeypatch.setattr(launcher, "_running_fingerprint", lambda key: responses[case])
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("Unexpected process start"))
    if case == "matching":
        launcher._ensure_server(settings, tmp_path)
    else:
        with pytest.raises(launcher.LaunchError, match="jiným projektem" if responses[case] else "obsazená"):
            launcher._ensure_server(settings, tmp_path)


def test_readiness_proves_identity_and_edit_configuration(tmp_path, monkeypatch):
    settings = launcher.Settings(tmp_path / "db.sqlite3", tmp_path / "uploads", False)
    editable = launcher.Settings(settings.database, settings.uploads, True)
    assert settings.fingerprint != editable.fingerprint
    key = bytes(32)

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
            digest = launcher._signature(self.signer, nonce, settings.fingerprint)
            return f"{settings.fingerprint}:{digest}".encode()

    monkeypatch.setattr(launcher.PROBE, "open", lambda request, timeout: Response(request, key))
    assert launcher._running_fingerprint(key) == settings.fingerprint
    assert launcher._running_fingerprint(bytes([1]) * 32) is None


@pytest.mark.skipif(os.name != "nt", reason="Windows exclusive socket binding")
def test_exclusive_port_probe_detects_listeners_and_allows_restart(monkeypatch):
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind((launcher.HOST, 0))
        listener.listen()
        monkeypatch.setattr(launcher, "PORT", listener.getsockname()[1])
        assert launcher._port_in_use()
    assert not launcher._port_in_use()
