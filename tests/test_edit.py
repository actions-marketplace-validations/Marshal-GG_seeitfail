"""Changing one exact piece of text, and putting the file back whatever happens."""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import signal
import tempfile
import threading

import pytest

from seeitfail import edit


@pytest.fixture
def temp_folder(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """A temp folder of the test's own, so a copy left behind is cleaned up with it."""
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


def copies(folder: pathlib.Path) -> list[pathlib.Path]:
    """The copies of originals in [folder], without their records."""
    return [
        path
        for path in folder.glob(edit.COPY_PREFIX + "*")
        if not path.name.startswith(edit.RECORD_PREFIX)
    ]


def test_the_old_text_is_replaced_once_in_the_files_own_line_breaks():
    changed, why = edit.mutated(b"a\r\nb\r\n", "a\nb", "a\nc", "f")
    assert (changed, why) == (b"a\r\nc\r\n", "")


def test_old_text_found_twice_or_nowhere_is_refused():
    assert edit.mutated(b"x x", "x", "y", "f.py") == (
        None,
        'the "old" text appears 2 times in f.py; it must appear exactly once',
    )
    assert edit.mutated(b"x", "z", "y", "f.py") == (None, 'the "old" text is not in f.py')


def test_a_file_that_is_not_text_is_refused():
    assert edit.mutated(b"\xff\xfe\x00", "a", "b", "f.bin") == (None, "f.bin is not UTF-8 text")


def test_the_file_is_put_back_when_the_run_raises(tmp_path, temp_folder):
    path = tmp_path / "f.txt"
    path.write_bytes(b"original")
    with pytest.raises(KeyboardInterrupt), edit.applied(path, b"original", b"changed"):
        assert path.read_bytes() == b"changed"
        raise KeyboardInterrupt
    assert path.read_bytes() == b"original"


@pytest.mark.parametrize("when", ["b'changed'", "b'original'"])
@pytest.mark.parametrize("already", [False, True])
def test_an_interrupt_waits_while_the_file_is_changed_or_put_back(
    tmp_path, temp_folder, monkeypatch, when, already
):
    # Ctrl+C pressed twice, or at the worst moment: between a file's opening,
    # which empties it, and its writing.
    path = tmp_path / "f.txt"
    path.write_bytes(b"original")
    write = pathlib.Path.write_bytes

    def interrupted(target, data):
        if repr(data) == when:
            write(target, b"")
            signal.raise_signal(signal.SIGINT)
        return write(target, data)

    monkeypatch.setattr(pathlib.Path, "write_bytes", interrupted)
    before = signal.getsignal(signal.SIGINT)
    started = False
    with pytest.raises(KeyboardInterrupt), edit.applied(path, b"original", b"changed"):
        started = True
        if already:
            signal.raise_signal(signal.SIGINT)
    # One that came before the run is no reason to sit through it.
    assert started is ("original" in when)
    assert path.read_bytes() == b"original"
    assert list(temp_folder.iterdir()) == []
    assert signal.getsignal(signal.SIGINT) is before


def test_only_the_first_interrupt_ends_the_run(tmp_path, temp_folder):
    # The second would stop the clearing up the first began, such as ending the tests.
    path = tmp_path / "f.txt"
    path.write_bytes(b"original")
    cleared = False
    with pytest.raises(KeyboardInterrupt), edit.applied(path, b"original", b"changed"):
        try:
            signal.raise_signal(signal.SIGINT)
        finally:
            signal.raise_signal(signal.SIGINT)
            cleared = True
    assert cleared
    assert path.read_bytes() == b"original"


def test_a_file_is_changed_outside_the_main_thread_too(tmp_path, temp_folder):
    path = tmp_path / "f.txt"
    path.write_bytes(b"original")
    seen = []

    def change():
        with edit.applied(path, b"original", b"changed"):
            seen.append(path.read_bytes())

    thread = threading.Thread(target=change)
    thread.start()
    thread.join()
    assert (seen, path.read_bytes()) == ([b"changed"], b"original")


def test_a_file_something_else_saved_during_the_run_is_left_as_it_is(tmp_path, temp_folder):
    path = tmp_path / "f.txt"
    path.write_bytes(b"original")
    with (
        pytest.raises(edit.RestoreError, match="something else changed it"),
        edit.applied(path, b"original", b"changed"),
    ):
        path.write_bytes(b"an editor's save")
    assert path.read_bytes() == b"an editor's save"
    (copy,) = copies(temp_folder)
    assert copy.read_bytes() == b"original"
    (record,) = temp_folder.glob(edit.RECORD_PREFIX + "*")
    assert json.loads(record.read_bytes())["file"] == str(path)


def test_a_file_already_back_as_it_was_is_left_alone(tmp_path, temp_folder):
    path = tmp_path / "f.txt"
    path.write_bytes(b"original")
    with edit.applied(path, b"original", b"changed"):
        path.write_bytes(b"original")
    assert path.read_bytes() == b"original"
    assert list(temp_folder.glob("seeitfail-*")) == []


def test_the_copy_is_removed_once_the_file_is_back(tmp_path, temp_folder):
    path = tmp_path / "f.txt"
    path.write_bytes(b"original")
    with edit.applied(path, b"original", b"changed"):
        assert len(copies(temp_folder)) == 1
    assert list(temp_folder.glob("seeitfail-*")) == []


def test_a_record_says_which_file_and_what_was_written_before_the_file_changes(
    tmp_path, temp_folder, monkeypatch
):
    path = tmp_path / "f.txt"
    path.write_bytes(b"original")
    seen = []
    write = pathlib.Path.write_bytes

    def watched(self: pathlib.Path, data: bytes) -> int:
        if self == path and data == b"changed":
            seen.append(list(temp_folder.glob(edit.RECORD_PREFIX + "*")))
        return write(self, data)

    monkeypatch.setattr(pathlib.Path, "write_bytes", watched)
    with edit.applied(path, b"original", b"changed"):
        ((record,),) = seen
        content = json.loads(record.read_bytes())
        assert content["file"] == str(path)
        assert content["original"] == hashlib.sha256(b"original").hexdigest()
        assert content["written"] == hashlib.sha256(b"changed").hexdigest()
        assert edit.copy_of(record).read_bytes() == b"original"


def test_a_record_is_held_while_the_file_is_changed(tmp_path, temp_folder):
    path = tmp_path / "f.txt"
    path.write_bytes(b"original")
    with edit.applied(path, b"original", b"changed"):
        (record,) = temp_folder.glob(edit.RECORD_PREFIX + "*")
        with record.open("rb") as handle:
            assert not edit.lock(handle)


def test_the_copy_and_its_record_reach_the_disk_before_the_file_changes(
    tmp_path, temp_folder, monkeypatch
):
    path = tmp_path / "f.txt"
    path.write_bytes(b"original")
    synced = []
    monkeypatch.setattr(os, "fsync", lambda descriptor: synced.append(descriptor))
    write = pathlib.Path.write_bytes
    when_changed = []

    def watched(self: pathlib.Path, data: bytes) -> int:
        if self == path and data == b"changed":
            when_changed.append(len(synced))
        return write(self, data)

    monkeypatch.setattr(pathlib.Path, "write_bytes", watched)
    with edit.applied(path, b"original", b"changed"):
        pass
    assert when_changed == [2]
