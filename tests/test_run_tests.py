from pathlib import Path
import pytest

from scripts import run_tests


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
