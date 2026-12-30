"""Putting back the files a killed run left changed, from the copies it kept.

``edit.applied`` keeps a copy of each file's original in the temp folder, with
a record of the file and of what was written over it, until the file reads
back right.  A run killed outright (SIGKILL, a power cut) leaves both behind,
and the file may still hold the mutation.  Each record is checked before
anything is written: the file must still hold exactly what the run wrote, and
the copy exactly what the record says the original was.
"""

from __future__ import annotations

import contextlib
import json
import pathlib
import tempfile
from dataclasses import dataclass
from typing import BinaryIO

from seeitfail import edit

RESTORED = "RESTORED"
ALREADY_BACK = "ALREADY BACK"
REFUSED = "REFUSED"
NOT_RESTORED = "NOT RESTORED"
IN_USE = "IN USE"


@dataclass(frozen=True)
class Result:
    """What became of one copy: [what] is the file, or the copy when the file is not known."""

    kind: str
    what: str
    detail: str = ""

    def __str__(self) -> str:
        return f"{self.kind} {self.what}" + (f": {self.detail}" if self.detail else "")


@dataclass(frozen=True)
class _Record:
    file: pathlib.Path
    original: str
    written: str


def folder() -> pathlib.Path:
    """The temp folder, where ``edit.applied`` keeps its copies."""
    return pathlib.Path(tempfile.gettempdir())


def restore_all(where: pathlib.Path | None = None) -> list[Result]:
    """Put back every file whose copy a stopped run left in [where] (the temp folder).

    Every record is opened and locked first.  A record a run still holds names
    a file that run is changing, and no copy is written to that file, even one
    a stopped run left that still matches it.  The free records go newest
    first: a file a second killed run changed again goes back to what the
    first run found.
    """
    where = where or folder()
    records, copies = _found(where)
    results: list[Result] = []
    finished: list[pathlib.Path] = []
    with contextlib.ExitStack() as stack:
        free: list[tuple[pathlib.Path, BinaryIO]] = []
        busy: set[str] = set()
        for record in records:
            try:
                handle = stack.enter_context(record.open("rb"))
            except OSError as exc:
                copy = edit.copy_of(record)
                results.append(
                    Result(NOT_RESTORED, str(copy), f"its record cannot be read ({_why(exc)})")
                )
                continue
            if edit.lock(handle):
                free.append((record, handle))
                continue
            copy = edit.copy_of(record)
            results.append(
                Result(IN_USE, str(copy), "a run that is still going holds it; left alone")
            )
            with contextlib.suppress(ValueError):
                busy.add(str(_read(handle.read()).file))
        free.sort(key=lambda pair: _age(pair[0]), reverse=True)
        for record, handle in free:
            result, done = _restore_one(record, handle, busy)
            results.append(result)
            if done:
                finished.append(record)
    # Deleted once every record is closed: Windows deletes no open file.  The
    # copy goes before the record, as in edit.applied: a record left alone is
    # cleared next time, once its file reads as the original.
    for record in finished:
        edit.copy_of(record).unlink(missing_ok=True)
        record.unlink(missing_ok=True)
    claimed = {edit.copy_of(record) for record in records}
    results += [
        Result(
            NOT_RESTORED,
            str(copy),
            "it has no record, so the file it came from is not known; nothing was changed",
        )
        for copy in copies
        if copy not in claimed
    ]
    return results


def waiting(where: pathlib.Path | None = None) -> int:
    """How many copies a stopped run left in [where]: records nobody holds, and lone copies."""
    records, copies = _found(where or folder())
    free = [record for record in records if _free(record)]
    claimed = {edit.copy_of(record) for record in records}
    return len(free) + sum(copy not in claimed for copy in copies)


def _found(where: pathlib.Path) -> tuple[list[pathlib.Path], list[pathlib.Path]]:
    """The records and the copies in [where], each sorted by name."""
    records: list[pathlib.Path] = []
    copies: list[pathlib.Path] = []
    try:
        entries = sorted(where.iterdir())
    except OSError:
        return [], []
    for entry in entries:
        name = entry.name
        if not name.startswith(edit.COPY_PREFIX) or not entry.is_file():
            continue
        if name.startswith(edit.RECORD_PREFIX):
            if name.endswith(edit.RECORD_SUFFIX):
                records.append(entry)
        else:
            copies.append(entry)
    return records, copies


def _free(record: pathlib.Path) -> bool:
    """True when no running process holds [record]."""
    try:
        with record.open("rb") as handle:
            return edit.lock(handle)
    except OSError:
        return True


def _age(record: pathlib.Path) -> int:
    try:
        return record.stat().st_mtime_ns
    except OSError:
        return 0


def _restore_one(record: pathlib.Path, handle: BinaryIO, busy: set[str]) -> tuple[Result, bool]:
    """Put back the file of the locked [record]: the result, and whether its copy may go."""
    copy = edit.copy_of(record)
    try:
        read = _read(handle.read())
    except ValueError as exc:
        return Result(
            NOT_RESTORED, str(copy), f"its record cannot be read ({exc}); nothing was changed"
        ), False
    if str(read.file) in busy:
        return Result(
            IN_USE, str(read.file), "a run that is still going is changing it; left alone"
        ), False
    return _put_back(read, copy)


def _read(content: bytes) -> _Record:
    """The record in [content], or ValueError saying what is wrong with it."""
    try:
        data = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("it is not JSON") from None
    if not isinstance(data, dict) or data.get("seeitfail") != edit.RECORD_FORMAT:
        raise ValueError("it is not a record this version of seeitfail writes")
    fields = [data.get(key) for key in ("file", "original", "written")]
    if not all(isinstance(field, str) and field for field in fields):
        raise ValueError("it lacks the file, or what was in it")
    return _Record(pathlib.Path(fields[0]), fields[1], fields[2])


def _put_back(record: _Record, copy: pathlib.Path) -> tuple[Result, bool]:
    """Put [record]'s file back from [copy]: the result, and whether both may now go."""
    path = record.file
    kept = f"its original is in {copy}"
    try:
        now = path.read_bytes() if path.is_file() else None
    except OSError as exc:
        return Result(NOT_RESTORED, str(path), f"it cannot be read ({_why(exc)}); {kept}"), False
    try:
        original = copy.read_bytes()
    except FileNotFoundError:
        if now is not None and edit.digest(now) == record.original:
            return Result(ALREADY_BACK, str(path), "it already holds its original"), True
        return Result(
            NOT_RESTORED,
            str(path),
            f"the copy of its original is gone; its record is {edit.record_of(copy)}",
        ), False
    except OSError as exc:
        return Result(NOT_RESTORED, str(path), f"the copy cannot be read ({_why(exc)})"), False
    if edit.digest(original) != record.original:
        return Result(
            NOT_RESTORED,
            str(path),
            f"the copy is not what its record says the original was, so it was not used; {kept}",
        ), False
    if now is None:
        return Result(NOT_RESTORED, str(path), f"the file is gone; {kept}"), False
    if now == original:
        return Result(ALREADY_BACK, str(path), "it already holds its original"), True
    if edit.digest(now) != record.written:
        return Result(
            REFUSED,
            str(path),
            "it has changed since the run wrote it, so it is not seeitfail's to overwrite; " + kept,
        ), False
    try:
        path.write_bytes(original)
        back = path.read_bytes() == original
    except OSError as exc:
        return Result(
            NOT_RESTORED, str(path), f"it could not be written ({_why(exc)}); {kept}"
        ), False
    if not back:
        return Result(NOT_RESTORED, str(path), f"it reads back different; {kept}"), False
    return Result(RESTORED, str(path)), True


def _why(exc: OSError) -> str:
    return exc.strerror or str(exc)
