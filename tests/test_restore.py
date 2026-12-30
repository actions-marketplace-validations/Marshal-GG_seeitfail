"""Putting back the files a killed run left changed, and refusing what is not seeitfail's."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile

import pytest

from seeitfail import cli, edit, restore

from support import guarded, mutation, write_spec


@pytest.fixture
def temp_folder(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """A temp folder of the test's own, so only the test's copies are found."""
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


# A run of edit.applied in a process of its own, which says when the file is
# changed and then waits to be killed.
_CHILD = """\
import pathlib, sys, tempfile, time
from seeitfail import edit
tempfile.tempdir = sys.argv[1]
path = pathlib.Path(sys.argv[2])
with edit.applied(path, path.read_bytes(), sys.argv[3].encode("utf-8")):
    print("changed", flush=True)
    time.sleep(120)
"""


def killed_mid_run(path: pathlib.Path, changed: str, folder: pathlib.Path) -> None:
    """Change [path] to [changed] in another process, and kill it outright before it restores."""
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    # In a virtual environment on Windows, python.exe only starts the real one,
    # and killing it leaves that one holding the lock a moment longer.
    python = getattr(sys, "_base_executable", None) or sys.executable
    child = subprocess.Popen(
        [python, "-c", _CHILD, str(folder), str(path), changed],
        stdout=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        assert child.stdout is not None
        assert child.stdout.readline() == "changed\n"
    finally:
        child.kill()  # SIGKILL on POSIX, TerminateProcess on Windows: nothing runs after it
        child.wait()
    assert path.read_text(encoding="utf-8") == changed


def left_behind(folder: pathlib.Path) -> list[str]:
    return sorted(entry.name for entry in folder.iterdir())


def the_record(folder: pathlib.Path) -> pathlib.Path:
    (record,) = folder.glob(edit.RECORD_PREFIX + "*")
    return record


def test_a_file_a_killed_run_left_broken_is_put_back_byte_for_byte(tmp_path, temp_folder):
    path = tmp_path / "lib.py"
    path.write_bytes(b"limit = 3\r\nother = 1\r\n\xc2\xa0\n")
    killed_mid_run(path, "limit = 4\n", temp_folder)

    (result,) = restore.restore_all()

    assert result == restore.Result(restore.RESTORED, str(path))
    assert path.read_bytes() == b"limit = 3\r\nother = 1\r\n\xc2\xa0\n"
    assert left_behind(temp_folder) == []


def test_a_file_changed_after_the_kill_is_refused_not_overwritten(tmp_path, temp_folder):
    path = tmp_path / "lib.py"
    path.write_text("limit = 3\n", encoding="utf-8")
    killed_mid_run(path, "limit = 4\n", temp_folder)
    path.write_text("limit = 5\n", encoding="utf-8")

    (result,) = restore.restore_all()

    assert result.kind == restore.REFUSED
    assert "changed since the run wrote it" in result.detail
    assert path.read_text(encoding="utf-8") == "limit = 5\n"
    assert len(left_behind(temp_folder)) == 2


def test_a_file_that_is_gone_is_reported_and_its_copy_kept(tmp_path, temp_folder):
    path = tmp_path / "lib.py"
    path.write_text("limit = 3\n", encoding="utf-8")
    killed_mid_run(path, "limit = 4\n", temp_folder)
    path.unlink()

    (result,) = restore.restore_all()

    assert (result.kind, result.what) == (restore.NOT_RESTORED, str(path))
    assert result.detail.startswith("the file is gone")
    assert not path.exists()
    assert len(left_behind(temp_folder)) == 2


def test_a_record_that_cannot_be_read_is_reported_and_nothing_changes(tmp_path, temp_folder):
    path = tmp_path / "lib.py"
    path.write_text("limit = 3\n", encoding="utf-8")
    killed_mid_run(path, "limit = 4\n", temp_folder)
    the_record(temp_folder).write_text('{"seeitfail": 1, "file": ', encoding="utf-8")

    (result,) = restore.restore_all()

    assert result.kind == restore.NOT_RESTORED
    assert "its record cannot be read (it is not JSON)" in result.detail
    assert path.read_text(encoding="utf-8") == "limit = 4\n"
    assert len(left_behind(temp_folder)) == 2


def test_a_record_without_its_file_or_contents_is_not_guessed(tmp_path, temp_folder):
    path = tmp_path / "lib.py"
    path.write_text("limit = 3\n", encoding="utf-8")
    killed_mid_run(path, "limit = 4\n", temp_folder)
    record = the_record(temp_folder)
    content = json.loads(record.read_bytes())
    del content["written"]
    record.write_text(json.dumps(content), encoding="utf-8")

    (result,) = restore.restore_all()

    assert result.kind == restore.NOT_RESTORED
    assert "it lacks the file, or what was in it" in result.detail
    assert path.read_text(encoding="utf-8") == "limit = 4\n"


def test_a_record_from_another_format_is_not_read(tmp_path, temp_folder):
    path = tmp_path / "lib.py"
    path.write_text("limit = 3\n", encoding="utf-8")
    killed_mid_run(path, "limit = 4\n", temp_folder)
    record = the_record(temp_folder)
    content = json.loads(record.read_bytes())
    content["seeitfail"] = 2
    record.write_text(json.dumps(content), encoding="utf-8")

    (result,) = restore.restore_all()

    assert "not a record this version of seeitfail writes" in result.detail
    assert path.read_text(encoding="utf-8") == "limit = 4\n"


def test_a_copy_that_does_not_match_its_record_is_not_used(tmp_path, temp_folder):
    path = tmp_path / "lib.py"
    path.write_text("limit = 3\n", encoding="utf-8")
    killed_mid_run(path, "limit = 4\n", temp_folder)
    edit.copy_of(the_record(temp_folder)).write_text("limit = 9\n", encoding="utf-8")

    (result,) = restore.restore_all()

    assert result.kind == restore.NOT_RESTORED
    assert "the copy is not what its record says" in result.detail
    assert path.read_text(encoding="utf-8") == "limit = 4\n"


def test_a_copy_without_a_record_is_reported_not_guessed(tmp_path, temp_folder):
    copy = temp_folder / "seeitfail-abcd1234-lib.py"
    copy.write_text("limit = 3\n", encoding="utf-8")

    (result,) = restore.restore_all()

    assert result == restore.Result(
        restore.NOT_RESTORED,
        str(copy),
        "it has no record, so the file it came from is not known; nothing was changed",
    )
    assert copy.exists()


def test_a_file_already_back_has_its_copy_cleared(tmp_path, temp_folder):
    path = tmp_path / "lib.py"
    path.write_text("limit = 3\n", encoding="utf-8")
    killed_mid_run(path, "limit = 4\n", temp_folder)
    path.write_text("limit = 3\n", encoding="utf-8")

    (result,) = restore.restore_all()

    assert result.kind == restore.ALREADY_BACK
    assert left_behind(temp_folder) == []


def test_a_record_whose_copy_is_gone_is_cleared_once_the_file_is_back(tmp_path, temp_folder):
    path = tmp_path / "lib.py"
    path.write_text("limit = 3\n", encoding="utf-8")
    killed_mid_run(path, "limit = 4\n", temp_folder)
    edit.copy_of(the_record(temp_folder)).unlink()
    path.write_text("limit = 3\n", encoding="utf-8")

    (result,) = restore.restore_all()

    assert result.kind == restore.ALREADY_BACK
    assert left_behind(temp_folder) == []


def test_a_record_whose_copy_is_gone_is_kept_while_the_file_is_not_back(tmp_path, temp_folder):
    path = tmp_path / "lib.py"
    path.write_text("limit = 3\n", encoding="utf-8")
    killed_mid_run(path, "limit = 4\n", temp_folder)
    edit.copy_of(the_record(temp_folder)).unlink()

    (result,) = restore.restore_all()

    assert result.kind == restore.NOT_RESTORED
    assert "the copy of its original is gone" in result.detail
    assert path.read_text(encoding="utf-8") == "limit = 4\n"
    assert len(left_behind(temp_folder)) == 1


def test_a_copy_a_run_still_going_holds_is_left_alone(tmp_path, temp_folder):
    path = tmp_path / "lib.py"
    path.write_text("limit = 3\n", encoding="utf-8")
    with edit.applied(path, b"limit = 3\n", b"limit = 4\n"):
        (result,) = restore.restore_all()
        assert result.kind == restore.IN_USE
        assert path.read_text(encoding="utf-8") == "limit = 4\n"
        assert restore.waiting() == 0
    assert path.read_text(encoding="utf-8") == "limit = 3\n"


def test_a_stale_copy_of_a_file_a_run_is_changing_is_left_alone(tmp_path, temp_folder):
    path = tmp_path / "lib.py"
    path.write_text("limit = 3\n", encoding="utf-8")
    killed_mid_run(path, "limit = 4\n", temp_folder)
    path.write_text("limit = 3\n", encoding="utf-8")
    with edit.applied(path, b"limit = 3\n", b"limit = 4\n"):
        results = restore.restore_all()
        assert [result.kind for result in results] == [restore.IN_USE, restore.IN_USE]
        assert path.read_text(encoding="utf-8") == "limit = 4\n"
    assert path.read_text(encoding="utf-8") == "limit = 3\n"


def test_a_file_two_killed_runs_changed_goes_back_to_what_the_first_found(tmp_path, temp_folder):
    path = tmp_path / "lib.py"
    path.write_text("limit = 3\n", encoding="utf-8")
    killed_mid_run(path, "limit = 4\n", temp_folder)
    killed_mid_run(path, "limit = 5\n", temp_folder)

    results = restore.restore_all()

    assert [result.kind for result in results] == [restore.RESTORED, restore.RESTORED]
    assert path.read_text(encoding="utf-8") == "limit = 3\n"
    assert left_behind(temp_folder) == []


def test_a_file_that_reads_back_different_is_reported(tmp_path, temp_folder, monkeypatch):
    path = tmp_path / "lib.py"
    path.write_text("limit = 3\n", encoding="utf-8")
    killed_mid_run(path, "limit = 4\n", temp_folder)
    write = pathlib.Path.write_bytes
    monkeypatch.setattr(pathlib.Path, "write_bytes", lambda self, data: write(self, data + b"!"))

    (result,) = restore.restore_all()

    assert result.kind == restore.NOT_RESTORED
    assert result.detail.startswith("it reads back different")
    assert len(left_behind(temp_folder)) == 2


def test_restore_says_so_when_there_is_nothing_to_restore(temp_folder, capsys):
    assert cli.main(["restore"]) == 0
    assert capsys.readouterr().out == f"nothing to restore: no run left a copy in {temp_folder}\n"


def test_restore_fails_when_any_file_is_not_put_back(tmp_path, temp_folder, capsys):
    back = tmp_path / "back.py"
    back.write_text("limit = 3\n", encoding="utf-8")
    killed_mid_run(back, "limit = 4\n", temp_folder)
    edited = tmp_path / "edited.py"
    edited.write_text("limit = 3\n", encoding="utf-8")
    killed_mid_run(edited, "limit = 4\n", temp_folder)
    edited.write_text("limit = 5\n", encoding="utf-8")

    assert cli.main(["restore"]) == 1

    out = capsys.readouterr().out
    assert f"RESTORED {back}\n" in out
    assert f"REFUSED {edited}: it has changed since the run wrote it" in out
    assert out.endswith("\n1 of 2 files put back\n")


def test_restore_passes_when_every_file_is_put_back(tmp_path, temp_folder, capsys):
    path = tmp_path / "lib.py"
    path.write_text("limit = 3\n", encoding="utf-8")
    killed_mid_run(path, "limit = 4\n", temp_folder)

    assert cli.main(["restore"]) == 0
    assert capsys.readouterr().out == f"RESTORED {path}\n\n1 of 1 file put back\n"


def test_restore_leaves_a_run_still_going_out_of_its_count(tmp_path, temp_folder, capsys):
    stopped = tmp_path / "stopped.py"
    stopped.write_text("limit = 3\n", encoding="utf-8")
    killed_mid_run(stopped, "limit = 4\n", temp_folder)
    going = tmp_path / "going.py"
    going.write_text("limit = 3\n", encoding="utf-8")

    with edit.applied(going, b"limit = 3\n", b"limit = 4\n"):
        assert cli.main(["restore"]) == 0

    out = capsys.readouterr().out
    assert "IN USE" in out
    assert out.endswith("\n1 of 1 file put back\n")


def test_restore_says_when_every_copy_belongs_to_a_run_still_going(tmp_path, temp_folder, capsys):
    path = tmp_path / "going.py"
    path.write_text("limit = 3\n", encoding="utf-8")

    with edit.applied(path, b"limit = 3\n", b"limit = 4\n"):
        assert cli.main(["restore"]) == 0

    out = capsys.readouterr().out
    assert out.startswith("IN USE ")
    assert out.endswith("\nnothing to put back: every copy belongs to a run that is still going\n")


def test_run_warns_when_a_stopped_run_left_a_copy(tmp_path, temp_folder, capsys):
    other = tmp_path / "other.py"
    other.write_text("limit = 3\n", encoding="utf-8")
    killed_mid_run(other, "limit = 4\n", temp_folder)
    root = tmp_path / "project"
    root.mkdir()
    spec = write_spec(guarded(root) / "a.json", mutation("limit"))

    assert cli.main(["run", str(spec), "--root", str(root)]) == 0

    err = capsys.readouterr().err
    assert err == (
        f"seeitfail: a run that was stopped left 1 copy of an original in {temp_folder}; "
        "seeitfail restore puts its file back\n"
    )


def test_run_counts_a_copy_without_a_record_as_left(temp_folder):
    (temp_folder / "seeitfail-abcd1234-lib.py").write_text("limit = 3\n", encoding="utf-8")
    assert restore.waiting() == 1
