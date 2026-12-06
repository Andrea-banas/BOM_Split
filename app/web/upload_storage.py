"""Soukromé souborové úložiště dočasných Oracle TSV uploadů."""

import json
import re
import sys
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from errno import EACCES, EAGAIN
from hashlib import sha256
from pathlib import Path
from shutil import rmtree
from time import time
from typing import BinaryIO, Generic, Iterator, Protocol, TypeVar
from uuid import UUID, uuid4

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

from ..core.bom_import import BomImportError, import_bom
from ..core.cost_lookup import UnitCostLookupError, find_unit_cost_column
from ..core.item_normalization import normalize_item
from .diagnostics import input_error


class UploadError(ValueError):
    """Zpráva o uploadu bezpečná pro uživatelské rozhraní."""


class UploadTooLarge(UploadError):
    pass


class UploadBusy(UploadError):
    pass


@dataclass(frozen=True)
class UploadReceipt:
    filename: str
    size: int
    total_rows: int
    roots: tuple[str, ...]
    expires_at: float

    @property
    def ambiguous_roots(self) -> frozenset[str]:
        return frozenset(item for item, count in Counter(self.roots).items() if count > 1)


class _ExpiringReceipt(Protocol):
    @property
    def expires_at(self) -> float: ...


_Receipt = TypeVar("_Receipt", bound=_ExpiringReceipt)


class UploadDirectoryStore(Generic[_Receipt]):
    """Sdílené oddíly uživatelů, souborové zámky a životnost uploadů."""

    def __init__(self, directory: Path, ttl_seconds: int) -> None:
        self.directory = directory
        self.ttl_seconds = ttl_seconds

    def _owner_directory(self, actor: str) -> Path:
        # Identita z portálu určuje oddíl úložiště, nikdy se nepoužije přímo jako cesta.
        return self.directory / sha256(actor.encode("utf-8")).hexdigest()

    @contextmanager
    def _upload_lock(self, upload_id: UUID) -> Iterator[bool]:
        # Pevné soubory zámků se nemažou. Stejný oddíl vždy používá tentýž OS zámek.
        path = self.directory / f".upload-lock-{upload_id.hex[:2]}"
        with path.open("a+b") as handle:
            handle.seek(0)
            try:
                if sys.platform == "win32":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                if error.errno not in (EACCES, EAGAIN):
                    raise
                yield False
            else:
                # Zavření deskriptoru nebo ukončení procesu zámek uvolní.
                yield True

    @staticmethod
    def _read_receipt(directory: Path) -> _Receipt | None:
        raise NotImplementedError

    @contextmanager
    def open_upload(self, actor: str, upload_id: UUID) -> Iterator[tuple[Path, _Receipt] | None]:
        owner = self._owner_directory(actor)
        directory = owner / str(upload_id)
        if owner.is_symlink() or directory.is_symlink() or not directory.is_dir():
            yield None
            return
        with self._upload_lock(upload_id) as acquired:
            if not acquired:
                raise UploadBusy("This upload is busy. Please try again.")
            receipt = self._read_receipt(directory)
            if receipt is not None and receipt.expires_at <= time():
                self._delete(directory)
                receipt = None
            yield (directory, receipt) if receipt is not None else None

    def remove(self, actor: str, upload_id: UUID) -> bool:
        with self.open_upload(actor, upload_id) as opened:
            return opened is not None and self._delete(opened[0])

    def retire_replaced_upload(self, directory: Path) -> None:
        # Volající drží zámek původního uploadu. Přejmenování odpojí i jeho skupiny.
        retired = directory.rename(directory.with_name(f".pending-{directory.name}"))
        try:
            self._delete(retired)
        except OSError:
            # Neúspěšný fyzický úklid zopakuje stávající cleanup-uploads.
            pass

    @staticmethod
    def _delete(directory: Path) -> bool:
        try:
            rmtree(directory)
        except FileNotFoundError:
            return False
        return True

    def cleanup(self) -> int:
        now = time()
        removed = 0
        for owner in self.directory.iterdir():
            if owner.is_symlink() or not owner.is_dir() or not re.fullmatch(r"[a-f0-9]{64}", owner.name):
                continue
            for directory in list(owner.iterdir()):
                upload_name = directory.name.removeprefix(".pending-")
                if not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", upload_name):
                    continue
                with self._upload_lock(UUID(upload_name)) as acquired:
                    if not acquired or not directory.is_dir() or directory.is_symlink():
                        continue
                    if directory.name != upload_name:
                        removed += self._delete(directory)
                    else:
                        receipt = self._read_receipt(directory)
                        if receipt is None or receipt.expires_at <= now:
                            removed += self._delete(directory)
        return removed


class UploadStore(UploadDirectoryStore[UploadReceipt]):
    def __init__(self, directory: Path, max_bytes: int, ttl_seconds: int) -> None:
        super().__init__(directory, ttl_seconds)
        self.max_bytes = max_bytes

    def save(self, actor: str, filename: str, stream: BinaryIO) -> UUID:
        if not filename or len(filename) > 255 or re.search(r'[<>:"/\\|?*\x00-\x1f\x7f]', filename):
            raise UploadError("Choose a TSV with a valid file name.")
        if Path(filename).suffix.lower() != ".tsv":
            raise UploadError("Choose an Oracle file with the .tsv extension.")

        owner = self._owner_directory(actor)
        owner.mkdir(mode=0o700, exist_ok=True)
        if owner.is_symlink():
            raise OSError("Invalid upload owner directory")
        for _ in range(16):
            upload_id = uuid4()
            with self._upload_lock(upload_id) as acquired:
                if acquired:
                    self._save_locked(owner, upload_id, filename, stream)
                    return upload_id
        raise OSError("No upload lock available")

    def _save_locked(self, owner: Path, upload_id: UUID, filename: str, stream: BinaryIO) -> None:
        staging = owner / f".pending-{upload_id}"
        staging.mkdir(mode=0o700)
        try:
            source = staging / "oracle.tsv"
            size = 0
            with source.open("xb") as target:
                while chunk := stream.read(64 * 1024):
                    size += len(chunk)
                    if size > self.max_bytes:
                        raise UploadTooLarge(input_error("The file exceeds the upload size limit.", file=filename,
                            found=f"At least {size} bytes", expected=f"At most {self.max_bytes} bytes",
                            remedy="Export a smaller Oracle TSV and upload it again."))
                    target.write(chunk)
            if not size:
                raise UploadError(input_error("The TSV is empty.", file=filename, found="0 bytes",
                                              expected="An Oracle header and BOM rows", remedy="Export the BOM again from Oracle."))
            receipt = self._validate(source, filename, size)
            (staging / "receipt.json").write_text(json.dumps(asdict(receipt)), encoding="utf-8")
            # Potvrzení lze otevřít až po uložení a kontrole celého souboru.
            staging.rename(owner / str(upload_id))
        finally:
            self._delete(staging)

    def _validate(self, source: Path, filename: str, size: int) -> UploadReceipt:
        try:
            bom = import_bom(source)
        except BomImportError as error:
            raise UploadError(input_error(
                f"Invalid Oracle TSV at line {error.line_number}. {error.reason}", file=filename, cell=error.cell,
                row=error.line_number, assembly=error.assembly, item=error.item, found=error.found,
                expected=error.expected, remedy="Check the indicated row in Oracle and export the TSV again.",
            )) from None
        required_headers = (
            (0, "Level"), (1, "Item"), (2, "Description"), (4, "Type"),
            (14, "Quantity"), (17, "Extended Quantity"),
        )
        for column, name in required_headers:
            if bom.headers[column].strip() != name:
                letter = chr(ord("A") + column)
                raise UploadError(input_error(
                    f"The TSV must have the {name} header in column {letter}.", file=filename, cell=f"{letter}1",
                    found=bom.headers[column], expected=name, remedy="Export the BOM with its original column order.",
                ))
        try:
            find_unit_cost_column(bom.headers)
        except UnitCostLookupError:
            raise UploadError(input_error(
                "The TSV must have exactly one Unit Cost column, separate from Item.", file=filename, row=1,
                found=sum(name.strip() == "Unit Cost" for name in bom.headers), expected="One Unit Cost heading outside B1",
                remedy="Include Unit Cost exactly once in the Oracle export.",
            )) from None
        roots = tuple(normalize_item(row.item) for row in bom.rows if row.level == 1)
        if not roots:
            raise UploadError(input_error("The TSV must contain at least one Level 1 root assembly.", file=filename,
                                          found=0, expected="At least one Level 1 row",
                                          remedy="Export the BOM with its root assemblies included."))
        if "" in roots:
            root = next(row for row in bom.rows if row.level == 1 and not normalize_item(row.item))
            raise UploadError(input_error("Each Level 1 root assembly must have an Item.", file=filename,
                                          cell=f"B{root.line_number}", found=root.item, expected="A root Item",
                                          remedy="Correct the missing root Item in Oracle and export again."))
        receipt = UploadReceipt(filename, size, len(bom.rows), roots, time() + self.ttl_seconds)
        if receipt.ambiguous_roots == set(roots):
            raise UploadError("All Level 1 root Items are ambiguous after normalization. Provide a TSV with a unique root.")
        return receipt

    @staticmethod
    def _read_receipt(directory: Path) -> UploadReceipt | None:
        metadata = directory / "receipt.json"
        if directory.is_symlink() or metadata.is_symlink():
            return None
        try:
            data = json.loads(metadata.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        return UploadReceipt(
            data["filename"], data["size"], data["total_rows"], tuple(data["roots"]), data["expires_at"],
        )

    def get(self, actor: str, upload_id: UUID) -> UploadReceipt | None:
        with self.open_upload(actor, upload_id) as opened:
            return opened[1] if opened is not None else None
