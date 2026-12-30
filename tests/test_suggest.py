"""suggest: the lines a change wrote, broken one edit at a time, and what no test noticed."""

from __future__ import annotations

import pathlib
import re
import sys

import pytest

from seeitfail import breaks, cli, run, runners, spec, suggest, trial
from seeitfail.diff import ChangeError

from support import commit, git, guarded, mutation, python

# Stands in for pytest, which takes a second to start: `python -m pytest` run in
# the folder imports this file before the real one.  It counts its runs beside
# the repository.
PYTEST = """\
import importlib, pathlib, sys
runs = pathlib.Path(__file__).resolve().parent.parent / "runs.txt"
runs.write_text(str(int(runs.read_text()) + 1 if runs.exists() else 1))
sys.path[:0] = [str(pathlib.Path(__file__).resolve().parent), "tests"]
try:
    tests = importlib.import_module("test_refunds")
except Exception as exc:
    print("ERROR collecting tests/test_refunds.py", exc)
    sys.exit(2)
failed = 0
for name in dir(tests):
    if name.startswith("test_"):
        try:
            getattr(tests, name)()
        except Exception as exc:
            print(f"FAILED tests/test_refunds.py::{name} - {exc!r}")
            failed = 1
sys.exit(failed)
"""
CMD = f'"{sys.executable}" -m pytest'

BEFORE = "def refund(amount, paid):\n    return amount\n"
AFTER = """\
def refund(amount, paid, approved=True):
    if not approved:
        raise ValueError("needs approval")
    if amount > paid:
        return paid
    return amount
"""
TESTS = """\
from refunds import refund


def test_part():
    assert refund(5, 10) == 5


def test_capped():
    assert refund(15, 10) == 10
"""


def repo(tmp_path: pathlib.Path, after: str | bytes | None = AFTER) -> pathlib.Path:
    """A repository of refunds and their tests, with [after] in refunds.py, not committed yet."""
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    commit(
        root, {"refunds.py": BEFORE, "tests/test_refunds.py": TESTS, "pytest.py": PYTEST}, "refunds"
    )
    if after is not None:
        (root / "refunds.py").write_bytes(after if isinstance(after, bytes) else after.encode())
    return root


def runs(root: pathlib.Path) -> int:
    counted = root.parent / "runs.txt"
    return int(counted.read_text()) if counted.exists() else 0


def names(plan: suggest.Plan) -> list[str]:
    return [edit.mutation.name for edit in plan.edits]


def test_it_lists_what_no_test_notices_and_puts_the_code_back(tmp_path, capsys):
    root = repo(tmp_path)

    assert cli.main(["suggest", "--root", str(root), "--cmd", CMD]) == 1

    out, err = capsys.readouterr()
    assert "passes on the untouched code" in err and "6 edits to try" in err
    assert "MISSED refunds.py, line 2: the condition is never true\n" in err
    assert (
        "CAUGHT refunds.py, line 4: the condition is never true: "
        "FAILED tests/test_refunds.py::test_capped" in err
    )
    assert (
        "MISSED refunds.py, line 2: no test fails when this condition is never true\n"
        "    old |     if not approved:\n"
        '        |         raise ValueError("needs approval")\n'
        "    new |     if False:\n"
        '        |         raise ValueError("needs approval")\n'
    ) in out
    assert "MISSED refunds.py, line 4: no test tries the value exactly at this limit\n" in out
    assert "3 of 5 edits caught, 2 missed\n" in out
    # That the guard always fires says no more once it can go unnoticed.
    assert "1 more edit not tried: a missed one covers what it changes\n" in out
    assert (root / "refunds.py").read_text(encoding="utf-8") == AFTER
    assert runs(root) == 6


def test_the_status_is_a_pass_only_when_every_edit_was_caught(tmp_path, capsys):
    root = repo(tmp_path)
    command = ["suggest", "--root", str(root), "--cmd", CMD, "--only", "line 4: the condition"]
    assert cli.main(command) == 0
    assert "2 of 2 edits caught, 0 missed\n" in capsys.readouterr().out


def test_nothing_is_broken_while_the_untouched_code_fails(tmp_path, capsys):
    root = repo(tmp_path, AFTER.replace("return paid", "return 0"))

    assert cli.main(["suggest", "--root", str(root), "--cmd", CMD]) == 2

    out, err = capsys.readouterr()
    assert "fails on the untouched code" in err and "test_capped" in err
    assert out == ""
    assert runs(root) == 1


def test_a_change_with_nothing_to_try_runs_nothing(tmp_path, capsys):
    root = repo(tmp_path, None)
    (root / "notes.md").write_text("Refunds are capped.\n", encoding="utf-8")

    assert cli.main(["suggest", "--root", str(root), "--cmd", CMD]) == 0

    err = capsys.readouterr().err
    assert "left alone notes.md: not code" in err
    assert "nothing to try in a change not committed yet: no edit fits a line of code" in err
    assert runs(root) == 0


def test_only_the_lines_the_change_wrote_are_broken(tmp_path):
    root = repo(tmp_path)
    assert {edit.line for edit in suggest.plan(root).edits} == {1, 2, 4}


def test_tests_and_docs_and_files_it_cannot_read_are_left_alone(tmp_path):
    root = repo(tmp_path)
    for name, content in {
        "tests/test_more.py": b"def test_more():\n    assert 1 > 0\n",
        "README.md": b"if a > b: return\n",
        "seeitfail/refunds.txt": b"about: refunds\n",
        "main.tf": b"count = a > b ? 1 : 0\n",
        "names.py": b"CAFE = 'caf\xe9' > ''\n",
        "made.py": b"# Generated by a tool, do not edit.\nLATE = 30 > 3\n",
    }.items():
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_bytes(content)

    plan = suggest.plan(root)

    assert {edit.mutation.file for edit in plan.edits} == {"refunds.py"}
    assert sorted(plan.skipped) == [
        "README.md: not code",
        "made.py: generated code",
        "main.tf: not in a language suggest reads",
        "names.py: not UTF-8 text",
        "seeitfail/refunds.txt: not code",
        "tests/test_more.py: a test file",
    ]


def test_the_tests_in_a_rust_file_are_never_broken(tmp_path):
    tests = (
        "\n#[cfg(test)]\nmod tests {\n"
        "    #[test]\n    fn caps() {\n        assert!(1 > 0);\n    }\n}\n"
    )
    root = repo(tmp_path, after=None)
    commit(root, {"src/paid.rs": "fn paid() -> bool {\n    1 > 0\n}\n"}, "paid")
    (root / "src/paid.rs").write_text(
        "fn paid() -> bool {\n    1 > 0\n}\n" + tests, encoding="utf-8"
    )
    (root / "src/due.rs").write_text("fn due() -> bool {\n    1 > 0\n}\n" + tests, encoding="utf-8")

    plan = suggest.plan(root)

    assert {edit.line for edit in plan.edits} == {2}
    assert {edit.mutation.file for edit in plan.edits} == {"src/due.rs"}
    assert plan.skipped == ["src/paid.rs: only its tests changed"]


def test_a_link_is_left_alone(tmp_path):
    # What it leads to may be outside the repository, where nothing is this change's to break.
    root = repo(tmp_path, None)
    outside = tmp_path / "outside.py"
    outside.write_text(AFTER, encoding="utf-8")
    try:
        (root / "linked.py").symlink_to(outside)
        (root / "gone.py").symlink_to(tmp_path / "nowhere.py")
    except OSError:
        pytest.skip("this machine makes no links")
    plan = suggest.plan(root)
    assert plan.edits == []
    assert sorted(plan.skipped) == [
        "gone.py: a link to another file",
        "linked.py: a link to another file",
    ]


def test_a_commits_lines_are_broken_where_they_are_now(tmp_path):
    root = repo(tmp_path, None)
    commit(root, {"refunds.py": AFTER}, "refunds: approval and the cap")
    moved = '"""Refunds."""\n\n' + AFTER.replace("amount > paid", "amount > max(paid, 0)")
    commit(root, {"refunds.py": moved}, "refunds: a line changed, the others moved")

    plan = suggest.plan(root, commit="HEAD~1")

    # Line 4, the cap, is the later commit's now.
    assert names(plan) == [
        "refunds.py, line 4: the condition is never true",
        "refunds.py, line 7: the return is gone",
        "refunds.py, line 4: the condition is always true",
        "refunds.py, line 3: True becomes False",
    ]
    assert plan.change.startswith("commit ")


def test_a_merge_is_what_it_brought_in(tmp_path):
    root = repo(tmp_path, None)
    git(root, "checkout", "-q", "-b", "topic")
    commit(root, {"refunds.py": AFTER}, "refunds: approval and the cap")
    git(root, "checkout", "-q", "main")
    commit(root, {"fees.py": "LATE = 30 > 3\n"}, "fees")
    git(root, "merge", "-q", "--no-ff", "-m", "merge", "topic")
    assert {edit.mutation.file for edit in suggest.plan(root, commit="HEAD").edits} == {
        "refunds.py"
    }


def test_the_first_commit_of_all_is_refused(tmp_path):
    root = repo(tmp_path, None)
    with pytest.raises(ChangeError, match="has no parent"):
        suggest.plan(root, commit="HEAD")


def test_a_commit_whose_file_is_gone_says_so(tmp_path):
    root = repo(tmp_path, None)
    commit(root, {"refunds.py": AFTER}, "refunds: approval and the cap")
    commit(root, {"refunds.py": None}, "no refunds")
    plan = suggest.plan(root, commit="HEAD~1")
    assert (plan.edits, plan.skipped) == ([], ["refunds.py: the file is no longer there"])
    # The commit that deleted it left no line to break, and nothing to say.
    assert suggest.plan(root, commit="HEAD").skipped == []


def test_a_commit_whose_lines_have_all_changed_since_is_said_to_be(tmp_path):
    root = repo(tmp_path)
    commit(root, {"refunds.py": AFTER}, "cap")
    (root / "refunds.py").write_text(BEFORE, encoding="utf-8")

    plan = suggest.plan(root, "HEAD")

    assert not plan.edits
    assert plan.skipped == ["refunds.py: every line it wrote there has changed since"]


def test_a_change_since_a_branch_takes_committed_and_uncommitted_lines(tmp_path):
    root = repo(tmp_path, None)
    git(root, "checkout", "-q", "-b", "topic")
    commit(root, {"refunds.py": AFTER}, "refunds: approval and the cap")
    (root / "fees.py").write_text("LATE = 30 > 3\n", encoding="utf-8")
    plan = suggest.plan(root, since="main")
    assert plan.change == "the change since main"
    assert {edit.mutation.file for edit in plan.edits} == {"refunds.py", "fees.py"}


def test_the_limit_takes_the_most_telling_edits_and_says_what_it_left(tmp_path, capsys):
    root = repo(tmp_path)

    assert cli.main(["suggest", "--root", str(root), "--cmd", CMD, "--limit", "2"]) == 1

    out, err = capsys.readouterr()
    assert "1 of 2 edits caught, 1 missed\n" in out
    # The two conditions that can go, though line 1 has an edit as well.
    assert re.findall(r"^(\w+) refunds.py, line (\d): the condition is never", err, re.M) == [
        ("MISSED", "2"),
        ("CAUGHT", "4"),
    ]
    assert "3 more edits not tried: --limit 6 takes them all\n" in out
    assert runs(root) == 3


def test_the_time_is_a_lower_bound_where_every_edit_is_built_first(tmp_path, capsys, monkeypatch):
    root = repo(tmp_path)
    command = ["suggest", "--root", str(root), "--cmd", CMD, "--limit", "1"]
    cli.main(command)
    assert re.search(r"1 edit to try, a run each: about [\d.]+ s\n", capsys.readouterr().err)
    monkeypatch.setattr(runners, "builds", lambda cmd: True)
    cli.main(command)
    assert re.search(r"1 edit to try, a run each: at least [\d.]+ s\n", capsys.readouterr().err)


def test_an_edit_that_stops_the_code_loading_proves_nothing(tmp_path, capsys):
    guard = "LIMIT = 3\nif LIMIT < 1:\n    raise RuntimeError('no limit')\n"
    root = repo(tmp_path, guard + AFTER)

    only = ["--only", "line 2: the condition is always true"]
    assert cli.main(["suggest", "--root", str(root), "--cmd", CMD, *only]) == 1

    out, err = capsys.readouterr()
    assert (
        "SKIP refunds.py, line 2: the condition is always true: "
        "the code does not compile with it, so no test ran\n" in err
    )
    assert "0 of 1 edit caught, 0 missed, 1 proved nothing\n" in out


def test_a_failure_that_names_no_test_proves_nothing(tmp_path, capsys):
    root = repo(tmp_path)
    silent = tmp_path / "silent.py"
    silent.write_text(
        "from refunds import refund\nraise SystemExit('no good' if refund(15, 10) != 10 else 0)\n",
        encoding="utf-8",
    )
    (root / "refunds_run.py").write_text(silent.read_text(encoding="utf-8"), encoding="utf-8")
    command = f'"{sys.executable}" refunds_run.py'

    only = ["--only", "line 4: the condition is never true"]
    assert cli.main(["suggest", "--root", str(root), "--cmd", command, *only]) == 1

    assert (
        "SKIP refunds.py, line 4: the condition is never true: "
        "the command failed, but named no failing test: no good\n" in capsys.readouterr().err
    )


def test_an_edit_that_would_not_parse_is_never_tried(tmp_path):
    # A backslash carries the condition on to the next line, so what makes it
    # end here leaves that line hanging.
    code = "def f(a, b):\n    if a and \\\n            b:\n        return 1\n    return 2\n"
    root = repo(tmp_path, code)
    assert {item.what for item in breaks.find("refunds.py", code, {1})} == {
        "the condition is never true",
        "the condition is always true",
        "without a",
        "without \\",
    }
    on_line_2 = [name for name in names(suggest.plan(root)) if "line 2" in name]
    assert on_line_2 == ["refunds.py, line 2: without a"]


def test_the_old_text_takes_in_lines_until_it_appears_once(tmp_path):
    twice = "def {}(a, b):\n    if a > b:\n        return b\n    return a\n"
    root = repo(tmp_path, twice.format("one") + twice.format("two"))
    edits = [edit for edit in suggest.plan(root).edits if edit.mutation.name.endswith("never true")]
    assert [edit.mutation.old for edit in edits] == [
        "def one(a, b):\n    if a > b:",
        "def two(a, b):\n    if a > b:",
    ]
    # What is shown is the condition with what it decides, however much the text took in.
    assert edits[1].old == "    if a > b:\n        return b"


def test_a_line_found_twice_whatever_is_around_it_is_left_out(tmp_path):
    block = "".join(f"x{number} = {number}\n" for number in range(15))
    root = repo(tmp_path, (block + "late = days > 3\n" + block) * 2)
    assert not [name for name in names(suggest.plan(root)) if "becomes" in name]


def test_two_edits_of_the_same_kind_on_one_line_have_names_of_their_own(tmp_path):
    root = repo(tmp_path, "late = (days > 3, weeks > 1)\n")
    assert names(suggest.plan(root)) == [
        "refunds.py, line 1: > becomes <=",
        "refunds.py, line 1: > becomes <= (2)",
        "refunds.py, line 1: > becomes >=",
        "refunds.py, line 1: > becomes >= (2)",
    ]


def test_a_missed_side_covers_only_what_it_says(tmp_path):
    code = "x = [a for a in b if a > 3 and c]\n"
    root = repo(tmp_path, code)
    (root / "other.py").write_text(code, encoding="utf-8")
    edits = {edit.mutation.name: edit for edit in suggest.plan(root).edits}
    side = edits["refunds.py, line 1: without a > 3"]
    limit = edits["refunds.py, line 1: > becomes >="]
    assert side.covers(limit)
    assert not side.covers(edits["refunds.py, line 1: without c"])
    assert not limit.covers(side)
    # A condition covers everything on its line, and nothing in another file.
    whole = edits["refunds.py, line 1: the condition is always true"]
    assert whole.covers(limit)
    assert not whole.covers(edits["other.py, line 1: > becomes >="])


def test_a_run_that_hangs_proves_nothing_and_later_ones_get_less_time(tmp_path, monkeypatch):
    root = repo(tmp_path)
    given = []

    def attempt(mutation, root, *, timeout=None):
        given.append(timeout)
        hung = run.Verdict(run.SKIP, mutation.name, "still running")
        missed = run.Verdict(run.MISSED, mutation.name)
        return trial.Trial(mutation, hung if len(given) == 1 else missed, seconds=20.0)

    monkeypatch.setattr(trial, "attempt", attempt)
    found = list(suggest.search(root, suggest.plan(root).edits, ("x",), "", clean_seconds=2.0))

    assert (found[0].kind, found[0].detail) == (run.SKIP, "still running")
    # Five minutes until one has ended by itself; then five times the slowest.
    assert given[:2] == [300.0, 300.0]
    assert set(given[2:]) == {100.0}


def test_the_caught_edits_are_written_as_a_spec_and_the_missed_ones_never(tmp_path, capsys):
    root = repo(tmp_path)
    out = tmp_path / "a folder that is not there yet" / "kept.txt"

    assert cli.main(["suggest", "--root", str(root), "--cmd", CMD, "--out", str(out)]) == 1

    assert "3 caught edits written to " in capsys.readouterr().out
    loaded = spec.load(out, root)
    assert sorted(mutation.name for mutation in loaded.mutations) == [
        "refunds.py, line 1: True becomes False",
        "refunds.py, line 4: the condition is always true",
        "refunds.py, line 4: the condition is never true",
    ]
    assert cli.main(["run", str(out), "--root", str(root)]) == 0
    assert "3 of 3 caught" in capsys.readouterr().out


def test_with_nothing_caught_no_spec_is_written(tmp_path, capsys):
    root = repo(tmp_path)
    out = tmp_path / "kept.txt"
    only = ["--only", "line 2"]
    assert cli.main(["suggest", "--root", str(root), "--cmd", CMD, "--out", str(out), *only]) == 1
    assert "nothing written to " in capsys.readouterr().out
    assert not out.exists()


def test_a_written_mutation_expects_a_few_failures_and_the_marker_they_need():
    edit = suggest.Edit(mutation(), 1, "a", "b", "", (0, 1), frozenset())
    failures = tuple(f"not ok {number} - {name}" for number, name in enumerate("abcd", 1))
    verdict = run.Verdict(run.CAUGHT, "limit", "", failures)
    caught = mutation(expect=("a", "b", "c", "d", "not ok"))
    tried = suggest._judged(edit, trial.Trial(caught, verdict))
    assert tried.kept is not None and tried.kept.expect == ("not ok", "a", "b", "c")
    assert tried.detail == "not ok 1 - a and 3 more"


def test_out_never_replaces_a_file(tmp_path, capsys):
    root = repo(tmp_path)
    out = tmp_path / "reviewed.txt"
    out.write_text("a spec someone reviewed\n", encoding="utf-8")
    assert cli.main(["suggest", "--root", str(root), "--cmd", CMD, "--out", str(out)]) == 2
    assert "already exists" in capsys.readouterr().err
    assert out.read_text(encoding="utf-8") == "a spec someone reviewed\n"
    assert runs(root) == 0


@pytest.mark.parametrize(
    ("arguments", "said"),
    [
        (["HEAD", "--since", "main"], "give a SHA, or --since REV, but not both"),
        (["--limit", "0"], "at least one edit has to be tried"),
        (["--only", "no such edit"], 'no edit\'s name contains "no such edit"'),
        (["no-such-commit"], "no-such-commit is not a commit"),
        (["--since", "no-such-branch"], "no-such-branch is not a commit"),
    ],
)
def test_what_cannot_be_done_is_refused_before_anything_runs(tmp_path, capsys, arguments, said):
    root = repo(tmp_path)
    assert cli.main(["suggest", *arguments, "--root", str(root), "--cmd", CMD]) == 2
    assert said in capsys.readouterr().err
    assert runs(root) == 0


@pytest.mark.parametrize("command", ['pytest "tests', "  "])
def test_a_command_that_is_none_is_refused(tmp_path, command):
    assert cli.main(["suggest", "--root", str(repo(tmp_path)), "--cmd", command]) == 2


@pytest.mark.parametrize("command", ["make && pytest", "pytest | tail -1", "TZ=UTC pytest"])
def test_a_command_that_needs_a_shell_is_refused_and_says_so(tmp_path, capsys, command):
    root = repo(tmp_path)
    assert cli.main(["suggest", "--root", str(root), "--cmd", command]) == 2
    assert "runs one program, without a shell" in capsys.readouterr().err
    assert runs(root) == 0


def test_the_command_is_shown_as_you_typed_it(tmp_path, capsys):
    typed = f'"{sys.executable}" -c "import refunds; print(1)"'
    cli.main(["suggest", "--root", str(repo(tmp_path)), "--cmd", typed, "--limit", "1"])
    assert f"`{typed}` passes on the untouched code" in capsys.readouterr().err


def test_a_file_that_cannot_be_written_proves_nothing(tmp_path, capsys, monkeypatch):
    root = repo(tmp_path)
    written = pathlib.Path.write_bytes

    def refused(path, data):
        if path.name == "refunds.py" and b"False" in data:
            raise PermissionError(13, "Permission denied")
        return written(path, data)

    monkeypatch.setattr(pathlib.Path, "write_bytes", refused)
    only = ["--only", "never true"]
    assert cli.main(["suggest", "--root", str(root), "--cmd", CMD, *only]) == 1
    out, err = capsys.readouterr()
    assert "never true: refunds.py could not be changed: Permission denied\n" in err
    assert "0 of 2 edits caught, 0 missed, 2 proved nothing\n" in out
    assert (root / "refunds.py").read_text(encoding="utf-8") == AFTER


def test_a_first_run_that_takes_long_is_told_before_it_starts(tmp_path, capsys, monkeypatch):
    root = repo(tmp_path)

    def stopped(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr("seeitfail.process.run", stopped)
    assert cli.main(["suggest", "--root", str(root), "--cmd", CMD]) == 130
    assert "runs once on the untouched code first\n" in capsys.readouterr().err


def test_a_stopped_search_still_lists_what_it_found(tmp_path, capsys, monkeypatch):
    root = repo(tmp_path)
    attempt = trial.attempt
    tried = []

    def stopped(*args, **kwargs):
        if tried:
            raise KeyboardInterrupt
        tried.append(args)
        return attempt(*args, **kwargs)

    monkeypatch.setattr(trial, "attempt", stopped)

    assert cli.main(["suggest", "--root", str(root), "--cmd", CMD]) == 130

    out, err = capsys.readouterr()
    assert "MISSED refunds.py, line 2: no test fails when this condition is never true\n" in out
    assert "interrupted" in err
    assert (root / "refunds.py").read_text(encoding="utf-8") == AFTER


def test_a_command_that_may_hold_a_build_runs_again_on_the_restored_code(tmp_path, capsys):
    root = guarded(tmp_path)
    git(root, "init", "-q")
    (root / "limit.py").write_text("late = 4 > 3\n", encoding="utf-8")
    git(root, "add", "guard.txt", "check.py")
    git(root, "commit", "-q", "-m", "a guard")
    # Passes on its first run only, as one that kept a build of the broken code would.
    once = root / "once.py"
    once.write_text(
        "import pathlib, sys\n"
        "runs = pathlib.Path(__file__).with_name('runs.txt')\n"
        "n = int(runs.read_text()) + 1 if runs.exists() else 1\n"
        "runs.write_text(str(n))\n"
        "print('FAILED test_limit.py::test_late' if n > 1 else 'ok')\n"
        "sys.exit(n > 1)\n",
        encoding="utf-8",
    )
    command = f'"{sys.executable}" once.py'
    only = ["--only", "limit.py, line 1: > becomes <="]

    assert cli.main(["suggest", "--root", str(root), "--cmd", command, *only]) == 1

    out = capsys.readouterr().out
    assert "1 of 1 edit caught, 0 missed\n" in out
    assert "UNRESTORED " in out and "fails on the restored code" in out


def test_the_command_runs_where_you_typed_it(tmp_path, capsys, monkeypatch):
    root = repo(tmp_path)
    monkeypatch.chdir(root / "tests")
    out = tmp_path / "kept.txt"
    here = f'"{sys.executable}" ../pytest.py'
    command = ["suggest", "--cmd", here, "--out", str(out), "--only", "line 4: the condition"]
    # The stand-in finds its tests in the folder it is started from.
    (root / "tests" / "tests").mkdir()
    (root / "tests" / "tests" / "test_refunds.py").write_text(TESTS, encoding="utf-8")

    assert cli.main(command) == 0, capsys.readouterr()

    assert {mutation.cwd for mutation in spec.load(out, root).mutations} == {"tests"}
    assert {mutation.file for mutation in spec.load(out, root).mutations} == {"refunds.py"}


def test_a_file_with_windows_line_breaks_comes_back_byte_for_byte(tmp_path, capsys):
    crlf = AFTER.replace("\n", "\r\n").encode()
    root = repo(tmp_path, crlf)
    git(root, "config", "core.autocrlf", "true")

    assert cli.main(["suggest", "--root", str(root), "--cmd", CMD]) == 1

    assert "3 of 5 edits caught, 2 missed\n" in capsys.readouterr().out
    assert (root / "refunds.py").read_bytes() == crlf


def test_a_repository_without_a_commit_is_refused(tmp_path):
    git(tmp_path, "init", "-q")
    with pytest.raises(ChangeError, match="HEAD is not a commit"):
        suggest.plan(tmp_path)


def test_copies_a_killed_run_left_are_told_before_it_starts(tmp_path, capsys, monkeypatch):
    root = repo(tmp_path)
    monkeypatch.setattr("seeitfail.restore.waiting", lambda: 1)
    cli.main(["suggest", "--root", str(root), "--cmd", CMD, "--limit", "1"])
    assert "seeitfail restore puts its file back" in capsys.readouterr().err


def test_a_check_in_any_shape_will_do(tmp_path):
    # A command whose runner is not known still counts when its output names a failing test.
    root = repo(tmp_path)
    check = python(
        "import refunds, sys; print('--- FAIL: TestCap'); sys.exit(refunds.refund(9, 5) != 5)"
    )
    (edit,) = [
        e
        for e in suggest.plan(root).edits
        if e.mutation.name.endswith("4: the condition is never true")
    ]
    (found,) = suggest.search(root, [edit], check, "")
    assert (found.kind, found.detail) == (run.CAUGHT, "--- FAIL: TestCap")
