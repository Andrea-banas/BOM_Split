"""Run pytest in the marked short-path directory reserved for BOM Split tests."""

from __future__ import annotations

import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
MARKER = ".bom-split-test-root"
OWNER = "BOM Split Codex test root v1"
REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _is_reparse_point(path_stat: os.stat_result) -> bool:
    return stat.S_ISLNK(path_stat.st_mode) or bool(
        getattr(path_stat, "st_file_attributes", 0) & REPARSE
    )


def _verify_existing_root(root: Path) -> Path:
    try:
        root_stat = root.lstat()
    except OSError as error:
        raise RuntimeError(f"Cannot verify the dedicated test root {root}: {error}") from error
    try:
        marker = root / MARKER
        marker_stat = marker.lstat()
        marker_value = marker.read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise RuntimeError(
            f"Test root is missing its ownership marker and will not be used: {root}"
        ) from error
    except (OSError, UnicodeError) as error:
        raise RuntimeError(f"Cannot verify the dedicated test root {root}: {error}") from error
    if (
        not stat.S_ISDIR(root_stat.st_mode)
        or _is_reparse_point(root_stat)
        or root.resolve(strict=True) != root
        or not stat.S_ISREG(marker_stat.st_mode)
        or _is_reparse_point(marker_stat)
        or marker_value != OWNER
    ):
        raise RuntimeError(f"Test root is not the verified BOM Split directory: {root}")
    return root


def _ensure_root(root: Path) -> Path:
    try:
        root.mkdir()
    except FileExistsError:
        pass
    else:
        marker = root / MARKER
        try:
            with marker.open("x", encoding="utf-8") as marker_file:
                marker_file.write(OWNER)
        except OSError as error:
            raise RuntimeError(
                f"Could not initialize the new test root {root}; it was left untouched: {error}"
            ) from error
    return _verify_existing_root(root)


def _verify_root() -> Path:
    if os.name == "nt":
        root = Path(PROJECT.anchor) / "BST"
    else:
        root = Path(tempfile.gettempdir()) / "BST"
    return _ensure_root(root)


def _test_upload_path(path: Path, run: Path) -> Path:
    resolved = path.resolve()
    if os.name == "nt" and resolved.is_relative_to(run.resolve()):
        return Path("\\\\?\\" + str(resolved))
    return path


def _run_pytest(arguments: list[str], run: Path) -> int:
    temporary = run / "t"
    temporary.mkdir()
    environment_names = (
        "TEMP", "TMP", "TMPDIR", "BOM_SPLIT_DATABASE_PATH", "BOM_SPLIT_UPLOAD_DIR",
        "BOM_SPLIT_DEV_ALLOW_SOURCING_EDIT",
    )
    previous_environment = {name: os.environ.get(name) for name in environment_names}
    previous_tempdir = tempfile.tempdir
    project_entry = str(PROJECT)
    sys.path.insert(0, project_entry)
    try:
        for name in ("TEMP", "TMP", "TMPDIR"):
            os.environ[name] = str(temporary)
        tempfile.tempdir = str(temporary)
        for name in environment_names[3:]:
            os.environ.pop(name, None)

        import pytest

        from app.web.upload_storage import UploadDirectoryStore

        class TestUploads:
            @pytest.fixture(autouse=True)
            def use_extended_paths_for_test_uploads(self, monkeypatch):
                original = UploadDirectoryStore.__init__

                def initialize(store, directory, ttl_seconds):
                    directory = _test_upload_path(Path(directory), run)
                    original(store, directory, ttl_seconds)

                monkeypatch.setattr(UploadDirectoryStore, "__init__", initialize)

        return int(pytest.main([
            *arguments, "-p", "no:cacheprovider", "--basetemp", str(run / "p"),
        ], plugins=[TestUploads()]))
    finally:
        if sys.path and sys.path[0] == project_entry:
            del sys.path[0]
        for name, value in previous_environment.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        tempfile.tempdir = previous_tempdir


def _cleanup_run(run: Path, root: Path) -> None:
    if os.name != "nt":
        if run.parent != root or run.is_symlink() or run.resolve(strict=True) != run:
            raise RuntimeError(f"Cannot verify owned test directory: {run}")
        shutil.rmtree(run)
        return

    _verify_existing_root(root)
    if (run.parent != root or run.lstat().st_file_attributes & REPARSE
            or run.resolve(strict=True) != run):
        raise RuntimeError(f"Cannot verify owned test directory: {run}")

    def retry(operation, entry, error):
        attributes = os.lstat(entry).st_file_attributes
        if not isinstance(error[1], PermissionError) or attributes & REPARSE:
            raise error[1]
        if not Path(entry).resolve(strict=True).is_relative_to(Path("\\\\?\\" + str(run))):
            raise error[1]
        os.chmod(entry, stat.S_IREAD | stat.S_IWRITE)
        operation(entry)

    shutil.rmtree("\\\\?\\" + str(run), onerror=retry)


def main(arguments: list[str] | None = None) -> int:
    pytest_arguments = list(sys.argv[1:] if arguments is None else arguments)
    if any(argument == "--basetemp" or argument.startswith("--basetemp=")
           for argument in pytest_arguments):
        raise SystemExit("The runner owns --basetemp; do not override it.")

    root = _verify_root()
    run = Path(tempfile.mkdtemp(prefix="r", dir=root))
    print(f"Test run directory: {run}", flush=True)
    try:
        return _run_pytest(pytest_arguments, run)
    finally:
        _cleanup_run(run, root)
        print(f"Test run directory cleaned: {run}", flush=True)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError) as error:
        print(f"Test runner: {error}", file=sys.stderr)
        sys.exit(1)
