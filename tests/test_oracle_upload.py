import csv
import io
import re
import subprocess
import sys
from pathlib import Path
from time import monotonic, sleep
from uuid import UUID

import pytest
from flask import Flask, request
from werkzeug.datastructures import MultiDict

from app.web import upload_storage
from app.web.bom_split import create_blueprint
from app.web.dev import create_app

URL = "/bom-split/new/upload"
TOKEN = "synthetic-csrf-token"


def oracle_tsv(
    encoding: str = "utf-8", *, header_edit=None, level: str = "1", quantity: str = "1.50",
    items: tuple[str, ...] = (" - 0007", "COMPONENT", "0004"),
) -> bytes:
    headers = [f"Column {index}" for index in range(19)]
    for index, name in (
        (0, "Level"), (1, "Item"), (2, "Description"), (4, "Type"),
        (14, "Quantity"), (17, "Extended Quantity"), (18, "Unit Cost"),
    ):
        headers[index] = name
    if header_edit:
        index, name = header_edit
        headers[index] = name
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, delimiter="\t")
    writer.writerow(headers)
    for index, item in enumerate(items):
        row = [""] * len(headers)
        row[0], row[1], row[14], row[17] = ("2" if index == 1 else level), item, quantity, "3.00"
        writer.writerow(row)
    return stream.getvalue().encode(encoding)


@pytest.fixture
def portal(tmp_path: Path) -> Flask:
    app = Flask(__name__)
    app.config.update(TESTING=True, BOM_SPLIT_UPLOAD_DIR=tmp_path)
    # Hlavička simuluje autentizační kontext výhradně v testu.
    app.register_blueprint(create_blueprint(
        resolve_identity=lambda: request.headers.get("Synthetic-Actor"),
        has_permission=lambda actor: actor in ("user-a", "user-b"),
        issue_csrf_token=lambda: TOKEN,
        validate_csrf_token=lambda token: token == TOKEN,
    ))
    return app


def upload(client, content: bytes, filename="synthetic.tsv", actor="user-a", token=TOKEN):
    data = {"oracle_tsv": (io.BytesIO(content), filename)}
    if token is not None:
        data["csrf_token"] = token
    return client.post(URL, data=data, headers={"Synthetic-Actor": actor})


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "utf-16-be"])
def test_upload_receipt_and_source_bytes(portal, tmp_path, encoding):
    client = portal.test_client()
    content = oracle_tsv(encoding)
    form = client.get(URL, headers={"Synthetic-Actor": "user-a"})
    assert form.status_code == 200
    for label in ("Upload", "Groups", "Validation", "Export", "Back", "Remove file", "Continue"):
        assert label in form.text
    assert 'accept=".tsv" required' in form.text
    assert client.get("/bom-split/bom-split-assets/upload.js", headers={"Synthetic-Actor": "user-a"}).status_code == 200
    response = upload(client, content, "Syntetický kusovník.TSV")
    assert response.status_code == 303
    upload_id = UUID(response.location.rsplit("/", 1)[1])
    assert upload_id.version == 4

    receipt = client.get(response.location, headers={"Synthetic-Actor": "user-a"})
    assert receipt.status_code == 200
    assert receipt.headers["Cache-Control"] == "no-store"
    assert f"Syntetický kusovník.TSV ({len(content)} bytes)" in receipt.text
    assert "Total BOM rows</dt><dd>3" in receipt.text
    assert re.search(r"Root assemblies</dt>\s*<dd>\s*<span>2</span>", receipt.text)
    assert "<li>0007</li><li>0004</li>" in receipt.text
    assert "COMPONENT" not in receipt.text
    assert "Validation status" in receipt.text and "Passed" in receipt.text
    stored, = tmp_path.glob("*/*/oracle.tsv")
    assert stored.parent.name == str(upload_id)
    assert stored.read_bytes() == content


@pytest.mark.parametrize(("content", "message"), [
    (b"", "The TSV is empty"),
    (b"secret\xff", "Invalid Oracle TSV at line 1"),
    (b"not a TSV", "Invalid Oracle TSV at line 1"),
    (oracle_tsv(level="secret"), "Invalid Oracle TSV at line 2"),
    (oracle_tsv(quantity="secret"), "Invalid Oracle TSV at line 2"),
    (oracle_tsv(level="2"), "at least one Level 1 root assembly"),
    (oracle_tsv(header_edit=(2, "")), "Description header in column C"),
    (oracle_tsv(header_edit=(4, "Item Type")), "Type header in column E"),
    (oracle_tsv(header_edit=(14, "Other")), "Quantity header in column O"),
    (oracle_tsv(header_edit=(18, "Other")), "exactly one Unit Cost column"),
    (oracle_tsv(header_edit=(10, "Unit Cost ")), "exactly one Unit Cost column"),
])
def test_invalid_files_are_removed(portal, tmp_path, content, message):
    response = upload(portal.test_client(), content)
    assert response.status_code == 400
    assert message in response.text
    assert str(tmp_path) not in response.text and "secret" not in response.text
    assert not list(tmp_path.glob("*/*"))


def test_ambiguous_normalized_roots_are_marked_when_a_unique_root_exists(portal, tmp_path):
    content = oracle_tsv(items=(" - 0007", "COMPONENT", "---0007", "0004"))
    client = portal.test_client()
    result = upload(client, content)
    assert result.status_code == 303
    receipt = client.get(result.location, headers={"Synthetic-Actor": "user-a"}).text
    assert "Passed with warnings" in receipt
    assert "<span>3</span>" in receipt
    assert receipt.count("<li>0007 · <strong>Ambiguous</strong></li>") == 2
    assert "<li>0004</li>" in receipt
    stored, = tmp_path.glob("*/*/oracle.tsv")
    assert stored.read_bytes() == content


def test_all_ambiguous_roots_are_rejected(portal, tmp_path):
    response = upload(portal.test_client(), oracle_tsv(items=(" - 0007", "COMPONENT", "---0007")))
    assert response.status_code == 400
    assert "All Level 1 root Items are ambiguous" in response.text
    assert not list(tmp_path.glob("*/*/oracle.tsv"))


def test_matching_non_root_does_not_make_root_ambiguous(portal):
    client = portal.test_client()
    result = upload(client, oracle_tsv(items=(" - 0007", " ---0007", "0004")))
    assert result.status_code == 303
    receipt = client.get(result.location, headers={"Synthetic-Actor": "user-a"})
    assert "<li>0007</li><li>0004</li>" in receipt.text
    assert "Passed with warnings" not in receipt.text


# Dvojité lomítko v multipart hlavičce reprezentuje jedno zpětné lomítko v názvu.
@pytest.mark.parametrize("filename", ["../outside.tsv", r"..\\outside.tsv", "C:/file.tsv", "file.tsv.exe", "script<.tsv"])
def test_rejects_unsafe_names(portal, tmp_path, filename):
    assert upload(portal.test_client(), oracle_tsv(), filename).status_code == 400
    assert not list(tmp_path.iterdir())


def test_upload_limits_apply_to_file_and_request(portal, tmp_path):
    content = oracle_tsv()
    portal.config["BOM_SPLIT_UPLOAD_MAX_BYTES"] = len(content) - 1
    client = portal.test_client()
    assert upload(client, content).status_code == 413
    assert upload(client, b"x" * (100 * 1024)).status_code == 413
    portal.config["MAX_CONTENT_LENGTH"] = 100
    assert upload(client, content).status_code == 413
    assert portal.config["MAX_CONTENT_LENGTH"] == 100
    assert not list(tmp_path.glob("*/*"))


def test_exactly_one_file_required(portal, tmp_path):
    client = portal.test_client()
    headers = {"Synthetic-Actor": "user-a"}
    assert client.post(URL, data={"csrf_token": TOKEN}, headers=headers).status_code == 400
    response = client.post(URL, data=MultiDict([
        ("csrf_token", TOKEN), ("oracle_tsv", (io.BytesIO(oracle_tsv()), "first.tsv")),
        ("oracle_tsv", (io.BytesIO(oracle_tsv()), "second.tsv")),
    ]), headers=headers)
    assert response.status_code == 400 and "exactly one" in response.text
    assert not list(tmp_path.iterdir())


def test_authorization_and_owner_isolation(portal, tmp_path):
    client = portal.test_client()
    assert upload(client, oracle_tsv(), actor="denied").status_code == 403
    assert client.get(URL).status_code == 403
    first = upload(client, oracle_tsv(), actor="user-a").location
    second = upload(client, oracle_tsv(), actor="user-b").location
    assert first != second
    paths = list(tmp_path.glob("*/*/oracle.tsv"))
    assert len({path.parent.parent for path in paths}) == 2
    other_user = {"Synthetic-Actor": "user-b"}
    assert client.get(first, headers=other_user).status_code == 404
    assert client.get(first).status_code == 403
    assert client.post(first + "/remove", data={"csrf_token": TOKEN}, headers=other_user).status_code == 404
    assert client.get(second, headers=other_user).status_code == 200
    assert len(list(tmp_path.glob("*/*/oracle.tsv"))) == 2


def test_csrf_and_owner_can_remove_upload(portal, tmp_path):
    client = portal.test_client()
    for token in (None, "invalid"):
        assert upload(client, oracle_tsv(), token=token).status_code == 403
    assert not list(tmp_path.iterdir())
    receipt = upload(client, oracle_tsv()).location
    owner = {"Synthetic-Actor": "user-a"}
    assert client.post(receipt + "/remove", headers=owner).status_code == 403
    assert client.get(receipt, headers=owner).status_code == 200
    assert client.post(receipt + "/remove", data={"csrf_token": TOKEN}, headers=owner).status_code == 303
    assert client.get(receipt, headers=owner).status_code == 404
    assert not list(tmp_path.glob("*/*"))


def test_dev_csrf_is_session_bound(tmp_path):
    app = create_app()
    app.config["BOM_SPLIT_UPLOAD_DIR"] = tmp_path
    first, second = app.test_client(), app.test_client()
    page = first.get(URL).text
    token = re.search(r'name="csrf_token" value="([^"]+)"', page)[1]
    assert upload(second, oracle_tsv(), token=token).status_code == 403
    assert upload(first, oracle_tsv(), token=token).status_code == 303


def test_expiration_on_access_and_via_cleanup_cli(portal, tmp_path, monkeypatch):
    portal.config["BOM_SPLIT_UPLOAD_TTL_SECONDS"] = 10
    now = 100
    monkeypatch.setattr(upload_storage, "time", lambda: now)
    client = portal.test_client()
    first = upload(client, oracle_tsv()).location
    upload(client, oracle_tsv(), actor="user-b")
    now = 110
    valid = upload(client, oracle_tsv()).location
    owner = {"Synthetic-Actor": "user-a"}
    assert client.get(first, headers=owner).status_code == 404
    assert len(list(tmp_path.glob("*/*/oracle.tsv"))) == 2
    result = portal.test_cli_runner().invoke(args=["bom_split", "cleanup-uploads"])
    assert result.exit_code == 0 and "Expired or orphaned uploads removed: 1" in result.output
    assert client.get(valid, headers=owner).status_code == 200
    assert len(list(tmp_path.glob("*/*/oracle.tsv"))) == 1


def test_cleanup_skips_active_upload_and_removes_it_after_worker_is_killed(portal, tmp_path):
    worker_code = """
import io
import sys
from pathlib import Path

from app.web.upload_storage import UploadStore

directory = Path(sys.argv[1])

class InterruptedStream(io.BytesIO):
    def read(self, size):
        data = super().read(size)
        if not data:
            (directory / "worker-ready").touch()
            sys.stdin.read()
        return data

UploadStore(directory, 1024, 3600).save("synthetic-worker", "working.tsv", InterruptedStream(b"partial"))
"""
    runner = portal.test_cli_runner()
    worker = subprocess.Popen([sys.executable, "-c", worker_code, str(tmp_path)], stdin=subprocess.PIPE)
    try:
        deadline = monotonic() + 10
        while not (tmp_path / "worker-ready").is_file() and worker.poll() is None and monotonic() < deadline:
            sleep(0.02)
        assert (tmp_path / "worker-ready").is_file()
        staging, = tmp_path.glob("*/.pending-*")
        # Vedle živého uploadu leží osiřelý adresář s jiným zámkem.
        first_digit = "a" if staging.name[9] != "a" else "b"
        orphan = staging.with_name(f".pending-{first_digit}{staging.name[10:]}")
        orphan.mkdir()
        (orphan / "oracle.tsv").write_bytes(b"synthetic remnant")
        result = runner.invoke(args=["bom_split", "cleanup-uploads"])
        assert result.exit_code == 0 and "Expired or orphaned uploads removed: 1" in result.output
        assert (staging / "oracle.tsv").is_file() and not orphan.exists()
    finally:
        worker.kill()
        worker.wait(timeout=10)
        worker.stdin.close()
    result = runner.invoke(args=["bom_split", "cleanup-uploads"])
    assert result.exit_code == 0 and "Expired or orphaned uploads removed: 1" in result.output
    assert not staging.exists()


def test_upload_rejects_deployment_storage_and_missing_csrf_adapter(portal, tmp_path):
    portal.config["BOM_SPLIT_DEPLOYMENT_ROOT"] = tmp_path
    response = upload(portal.test_client(), oracle_tsv())
    assert response.status_code == 503
    assert str(tmp_path) not in response.text and "outside the deployment" in response.text
    app = Flask(__name__)
    app.register_blueprint(create_blueprint(
        resolve_identity=lambda: "user-a", has_permission=lambda _: True,
    ))
    assert upload(app.test_client(), oracle_tsv()).status_code == 403
    assert not list(tmp_path.iterdir())
