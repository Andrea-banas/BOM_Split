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

from app.core.bom_import import import_bom
from app.core.bom_selection import select_assembly_groups
from app.core.export_naming import ExportProject
from app.web import upload_storage
from app.web.assembly_groups import GroupDraft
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
        row[2] = f"Synthetic description {index + 1}"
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
def test_upload_opens_split_options_and_keeps_source_bytes(portal, tmp_path, encoding):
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
    assert response.location.endswith("/groups")
    upload_id = UUID(response.location.removesuffix("/groups").rsplit("/", 1)[1])
    assert upload_id.version == 4

    receipt = client.get(response.location, headers={"Synthetic-Actor": "user-a"})
    assert receipt.status_code == 200
    assert receipt.headers["Cache-Control"] == "no-store"
    assert "Syntetický kusovník.TSV · 3 BOM rows · 2 root assemblies" in receipt.text
    assert 'data-assembly-item=' not in receipt.text
    groups = client.get(response.location + "?mode=groups", headers={"Synthetic-Actor": "user-a"})
    assert re.findall(r'data-assembly-item="([^"]+)"', groups.text) == ["0007", "0004"]
    assert "COMPONENT" not in groups.text
    assert "Upload summary" not in receipt.text and "Change file" in receipt.text
    stored, = tmp_path.glob("*/*/oracle.tsv")
    assert stored.parent.name == str(upload_id)
    assert stored.read_bytes() == content


@pytest.mark.parametrize(("content", "message"), [
    (b"", "The TSV is empty"),
    (b"secret\xff", "Invalid Oracle TSV at line 1"),
    (b"not a TSV", "Invalid Oracle TSV at line 1"),
    (oracle_tsv(level="invalid-level"), "Invalid Oracle TSV at line 2"),
    (oracle_tsv(quantity="invalid-quantity"), "Invalid Oracle TSV at line 2"),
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
    assert response.location is None and 'name="oracle_tsv"' in response.text
    assert message in response.text
    assert str(tmp_path) not in response.text and "secret" not in response.text
    assert not list(tmp_path.glob("*/*"))


def test_ambiguous_normalized_roots_are_marked_when_a_unique_root_exists(portal, tmp_path):
    content = oracle_tsv(items=(" - 0007", "COMPONENT", "---0007", "0004"))
    client = portal.test_client()
    result = upload(client, content)
    assert result.status_code == 303
    receipt = client.get(result.location + "?mode=groups", headers={"Synthetic-Actor": "user-a"}).text
    assert "Ambiguous root Items occur more than once" in receipt
    assert "3 root assemblies" in receipt
    assert receipt.count('<span class="bom-split__status">Ambiguous</span>') == 2
    assert 'data-assembly-item="0007"' not in receipt
    assert 'data-assembly-item="0004"' in receipt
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
    receipt = client.get(result.location + "?mode=groups", headers={"Synthetic-Actor": "user-a"})
    assert re.findall(r'data-assembly-item="([^"]+)"', receipt.text) == ["0007", "0004"]
    assert "Ambiguous root Items" not in receipt.text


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
    assert client.post(first.removesuffix("/groups") + "/remove", data={"csrf_token": TOKEN}, headers=other_user).status_code == 404
    assert client.get(second, headers=other_user).status_code == 200
    assert len(list(tmp_path.glob("*/*/oracle.tsv"))) == 2


def test_csrf_and_owner_can_remove_upload(portal, tmp_path):
    client = portal.test_client()
    for token in (None, "invalid"):
        assert upload(client, oracle_tsv(), token=token).status_code == 403
    assert not list(tmp_path.iterdir())
    receipt = upload(client, oracle_tsv()).location.removesuffix("/groups")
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


def new_group_page(client, *, items=(" - 0007", "COMPONENT", "0004", "0009")):
    groups_url = upload(client, oracle_tsv(items=items)).location
    assert groups_url.endswith("/groups")
    return groups_url.removesuffix("/groups"), groups_url


def edit(client, url, action, version, *, actor="user-a", token=TOKEN, **fields):
    if action in {"confirm", "confirm_full"}:
        fields = {"project_id": "DEMO", "oracle_revision": "C00", **fields}
    return client.post(
        url, data=dict(action=action, version=str(version), csrf_token=token, **fields),
        headers={"Synthetic-Actor": actor},
    )


def test_assembly_groups_start_with_three_and_confirm_only_nonempty_groups(portal, tmp_path):
    client = portal.test_client()
    receipt, groups = new_group_page(client)
    owner = {"Synthetic-Actor": "user-a"}
    options = client.get(groups, headers=owner)
    assert 'aria-current="step">Split Options' in options.text
    assert 'data-assembly-board' not in options.text and 'Continue to validation' not in options.text
    editor_url = groups + "?mode=groups"
    assert f'href="{editor_url}">Split by groups</a>' in options.text
    page = client.get(editor_url, headers=owner)
    assert page.status_code == 200 and page.cache_control.no_store
    assert 'aria-current="step">Groups' in page.text
    assert "Search Item or Description" in page.text and "Synthetic description 1" in page.text
    assert client.get("/bom-split/bom-split-assets/groups.js", headers=owner).status_code == 200
    assert "COMPONENT" not in page.text
    assert re.findall(r"Group (\d) · 0 assemblies", page.text) == ["1", "2", "3"]
    assert page.text.count('draggable="true"') == 3
    assert 'aria-label="Place in Group 3" disabled' in page.text and "Return here" in page.text
    assert "<select" not in page.text
    assert '<details class="bom-split__output-preview">' in page.text
    assert 'value="confirm" disabled>Continue to validation' in page.text

    assigned = edit(client, editor_url, "assign", 0, target="1", item=["0004", " --0007"])
    assert assigned.status_code == 303 and assigned.location == editor_url
    assert edit(client, groups, "assign", 1, target="3", item="0007").status_code == 303
    assert edit(client, groups, "confirm", 2).status_code == 303

    assert client.get(receipt, headers=owner).status_code == 200
    page = client.get(editor_url, headers=owner).text
    assert 'value="confirm">Continue to validation' in page
    assert "Group 1 · 2 assemblies" in page and "Group 2 · 1 assembly" in page
    assert "Expected output:</strong> 2 XLSX files" in page
    assert "DEMO_BOM_SPLIT_0004_0007_rev.C00.xlsx" in page
    assert "DEMO_BOM_SPLIT_0007_rev.C00.xlsx" in page
    assert "DEMO_BOM_SPLIT_0009_rev.C00.xlsx" not in page

    source, = tmp_path.glob("*/*/oracle.tsv")
    draft = GroupDraft.read(source.parent)
    assert draft.confirmed and draft.groups == (("0004", "0007"), ("0007",))
    selected = select_assembly_groups(import_bom(source), draft.to_assembly_groups())
    assert [row.item for row in selected[0].bom.rows] == [" - 0007", "COMPONENT", "0004"]
    assert [row.item for row in selected[1].bom.rows] == [" - 0007", "COMPONENT"]
    assert source.read_bytes() == oracle_tsv(items=(" - 0007", "COMPONENT", "0004", "0009"))
    assert not list(tmp_path.rglob("*.xlsx"))


def test_group_move_remove_delete_and_stale_request(portal, tmp_path):
    client = portal.test_client()
    _, groups = new_group_page(client)
    assert edit(client, groups, "new", 0).status_code == 303
    assert "Group 4 · 0 assemblies" in client.get(groups + "?mode=groups", headers={"Synthetic-Actor": "user-a"}).text
    assert edit(client, groups, "new", 0).status_code == 409
    assert edit(client, groups, "new", 1).status_code == 303
    assert edit(client, groups, "assign", 2, target="1", item=["0004", "0007"]).status_code == 303
    assert edit(client, groups, "move", 3, source="1", target="2", item="0007").status_code == 303
    assert edit(client, groups, "confirm", 4).status_code == 303
    assert edit(client, groups, "remove", 5, source="1", item="0004").status_code == 303
    assert edit(client, groups, "delete", 6, source="1").status_code == 303
    path, = tmp_path.glob("*/*/groups.json")
    assert GroupDraft.read(path.parent) == GroupDraft(7, (("0007",),), False, project=ExportProject("DEMO", "C00"))


def test_group_catalog_labels_memberships_and_keeps_actions_in_toolbar(portal):
    client = portal.test_client()
    long_item = "0007" + "SYNTHETIC" * 10
    _, groups = new_group_page(client, items=(long_item, "COMPONENT", "0004", "0009"))
    assert edit(client, groups, "assign", 0, target="1", item=long_item).status_code == 303
    assert edit(client, groups, "assign", 1, target="3", item=[long_item, "0004"]).status_code == 303
    page = client.get(groups + "?mode=groups", headers={"Synthetic-Actor": "user-a"}).text
    rows = re.findall(r"<li data-assembly-row>(.*?)</li>", page, re.S)
    assert f'title="{long_item}">{long_item}</strong>' in rows[0]
    assert 'title="Synthetic description 1"' in rows[0]
    assert ">Group 1</span>" in rows[0] and ">Group 3</span>" in rows[0]
    assert ">Group 3</span>" in rows[1] and ">Group 1</span>" not in rows[1]
    assert "bom-split__assembly-memberships" not in rows[2]
    toolbar = page.split('class="bom-split__group-toolbar"', 1)[1].split("</form>", 1)[0]
    assert all(text in toolbar for text in (">Change split mode</a>", "Expected output:", ">Continue to validation</button>"))


def test_change_file_is_validated_and_retires_only_old_owned_upload(portal, tmp_path):
    client = portal.test_client()
    receipt, groups = new_group_page(client)
    owner = {"Synthetic-Actor": "user-a"}
    other_owner = {"Synthetic-Actor": "user-b"}
    url = receipt + "/change"
    original, = tmp_path.glob("*/*/oracle.tsv")
    other = upload(client, oracle_tsv(), actor="user-b").location
    assert client.get(url, headers=other_owner).status_code == 404
    assert "clears the saved assembly groups" not in client.get(url, headers=owner).text
    assert edit(client, groups, "assign", 0, target="1", item="0007").status_code == 303
    assert "clears the saved assembly groups" in client.get(url, headers=owner).text

    def replace_file(content, version="1", token=TOKEN, headers=owner):
        return client.post(url, headers=headers, data={
            "version": version, "csrf_token": token, "oracle_tsv": (io.BytesIO(content), "replacement.tsv"),
        })

    replacement = oracle_tsv(items=("0008", "COMPONENT", "0006"))
    assert replace_file(replacement, headers=other_owner).status_code == 404
    assert replace_file(replacement, token="invalid").status_code == 403
    assert replace_file(replacement, version="0").status_code == 409
    invalid = replace_file(b"invalid")
    assert invalid.status_code == 400 and "Invalid Oracle TSV" in invalid.text
    assert invalid.location is None and "clears the saved assembly groups" in invalid.text
    assert original.is_file() and GroupDraft.read(original.parent).groups[0] == ("0007",)

    result = replace_file(replacement)
    assert result.status_code == 303 and result.location.endswith("/groups") and result.location != groups
    page = client.get(result.location, headers=owner).text
    assert "replacement.tsv · 3 BOM rows · 2 root assemblies" in page
    assert "Group 1 · 0 assemblies" not in page
    assert "Group 1 · 0 assemblies" in client.get(result.location + "?mode=groups", headers=owner).text
    assert not original.parent.exists()
    assert client.get(groups, headers=owner).status_code == 404
    assert client.get(other, headers=other_owner).status_code == 200
    assert len(list(tmp_path.glob("*/*/oracle.tsv"))) == 2


def test_server_rejects_invalid_ambiguous_duplicate_and_empty_groups(portal, tmp_path):
    client = portal.test_client()
    _, groups = new_group_page(client, items=(" --0007", "COMPONENT", "0007", "0004", "0009"))
    assert edit(client, groups, "confirm", 0).status_code == 400
    page = client.get(groups + "?mode=groups", headers={"Synthetic-Actor": "user-a"}).text
    assert page.count('<span class="bom-split__status">Ambiguous</span>') == 2
    assert 'data-assembly-item="0007"' not in page
    assert 'data-assembly-item="0004"' in page
    for items in (["0009", "absent"], ["0007"], ["0004", "--0004"], []):
        assert edit(client, groups, "assign", 0, target="1", item=items).status_code == 400
    assert edit(client, groups, "assign", 0, target="1", item="0004").status_code == 303
    assert edit(client, groups, "assign", 1, target="1", item="0004").status_code == 400
    assert edit(client, groups, "assign", 1, target="2", item="0004").status_code == 303
    assert "same XLSX file name" in edit(client, groups, "confirm", 2).text
    path, = tmp_path.glob("*/*/groups.json")
    assert GroupDraft.read(path.parent) == GroupDraft(2, (("0004",), ("0004",), ()), False)


def test_deleting_all_initial_groups_does_not_restore_them(portal):
    client = portal.test_client()
    _, groups = new_group_page(client)
    for version in range(3):
        assert edit(client, groups, "delete", version, source="1").status_code == 303
    page = client.get(groups + "?mode=groups", headers={"Synthetic-Actor": "user-a"}).text
    assert "Drop assemblies here" not in page
    assert "New group" in page
    assert edit(client, groups, "confirm", 3).status_code == 400
    assert edit(client, groups, "new", 3).status_code == 303
    page = client.get(groups + "?mode=groups", headers={"Synthetic-Actor": "user-a"}).text
    assert re.findall(r"Group (\d) · 0 assemblies", page) == ["1"]


def test_groups_require_owner_csrf_and_live_upload(portal, tmp_path, monkeypatch):
    portal.config["BOM_SPLIT_UPLOAD_TTL_SECONDS"] = 10
    now = 100
    monkeypatch.setattr(upload_storage, "time", lambda: now)
    client = portal.test_client()
    receipt, groups = new_group_page(client)
    upload_id = UUID(receipt.rsplit("/", 1)[1])
    owner = {"Synthetic-Actor": "user-a"}
    assert client.get(groups).status_code == 403
    assert client.get(groups, headers={"Synthetic-Actor": "user-b"}).status_code == 404
    assert edit(client, groups, "new", 0, actor="user-b").status_code == 404
    assert edit(client, groups, "new", 0, token="invalid").status_code == 403
    assert edit(client, groups, "new", 0).status_code == 303
    store = upload_storage.UploadStore(tmp_path, 1024, 10)
    with store.open_upload("user-a", upload_id):
        assert edit(client, groups, "new", 1).status_code == 409
        assert client.post(receipt + "/remove", data={"csrf_token": TOKEN}, headers=owner).status_code == 409
        now = 110
        assert store.cleanup() == 0
        assert list(tmp_path.glob("*/*/groups.json"))
    assert client.get(groups, headers=owner).status_code == 404
    assert edit(client, groups, "new", 1).status_code == 404
    assert not list(tmp_path.glob("*/*/groups.json"))

def test_upload_diagnostic_reports_original_filename_cell_item_and_repair(portal):
    response = upload(portal.test_client(), oracle_tsv(quantity="<invalid>"), "user-bom.tsv")
    assert response.status_code == 400
    for part in ("user-bom.tsv", "O2", "0007", "&lt;invalid&gt;", "A finite decimal number", "export the TSV again"):
        assert part in response.text
    assert "<invalid>" not in response.text and "oracle.tsv:" not in response.text
