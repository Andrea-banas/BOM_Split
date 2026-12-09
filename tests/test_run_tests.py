from pathlib import Path

import pytest

from scripts import run_tests


def test_runner_initializes_missing_test_root(tmp_path):
    root = tmp_path / "BST"

    assert run_tests._ensure_root(root) == root
    assert root.is_dir()
    assert (root / run_tests.MARKER).read_text(encoding="utf-8") == run_tests.OWNER
    assert run_tests._ensure_root(root) == root


def test_runner_does_not_adopt_or_delete_existing_unverified_root(tmp_path):
    root = tmp_path / "BST"
    root.mkdir()
    existing_file = root / "existing.txt"
    existing_file.write_text("not owned by BOM Split", encoding="utf-8")

    with pytest.raises(RuntimeError, match="missing its ownership marker"):
        run_tests._ensure_root(root)

    assert existing_file.read_text(encoding="utf-8") == "not owned by BOM Split"
    assert not (root / run_tests.MARKER).exists()


def test_runner_cleans_its_short_directory_when_pytest_fails(monkeypatch):
    observed = {}

    def failed_pytest(arguments, run):
        test_output = run / "p"
        test_output.mkdir()
        (test_output / "synthetic-output.txt").write_text("synthetic", encoding="utf-8")
        observed["root"] = run
        assert arguments == ["-q"]
        return 1

    monkeypatch.setattr(run_tests, "_run_pytest", failed_pytest)

    assert run_tests.main(["-q"]) == 1
    root = observed["root"]
    assert root.parent == run_tests._verify_root()
    assert root.name.startswith("r")
    assert len(str(root)) < 32
    assert not root.exists()


@pytest.mark.parametrize("argument", ["--basetemp", "--basetemp=C:\\shared"])
def test_runner_rejects_external_basetemp(argument):
    with pytest.raises(SystemExit, match="runner owns"):
        run_tests.main([argument])


def test_test_upload_prefix_is_extended_only_for_paths_owned_by_run(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    inside = run / "uploads"
    outside = tmp_path / "outside"
    upload_path = run_tests._test_upload_path(inside, run)
    outside_path = run_tests._test_upload_path(outside, run)
    if run_tests.os.name == "nt":
        assert str(upload_path).startswith("\\\\?\\")
    else:
        assert upload_path == inside
    assert outside_path == outside
