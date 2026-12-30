"""Reading a change from git: which files, which lines, and where those lines are now."""

from __future__ import annotations

import pathlib

import pytest

from seeitfail import diff
from seeitfail.diff import Change, ChangeError

from support import commit, git


def repo(tmp_path: pathlib.Path, files: dict[str, str | bytes | None]) -> pathlib.Path:
    """A repository whose first commit holds [files]."""
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    commit(root, files, "start")
    return root


def head(root: pathlib.Path) -> str:
    return git(root, "rev-parse", "HEAD").strip()


def changed(changes: list[Change]) -> dict[str, set[int]]:
    """The lines each file's change wrote, counted from 1."""
    return {change.path: {line + 1 for line in diff.written(change)} for change in changes}


def test_what_is_not_committed_yet_is_the_working_copy_against_the_last_commit(tmp_path):
    root = repo(tmp_path, {"a.py": "one\ntwo\nthree\n", "b.py": "one\n", "gone.py": "x\n"})
    (root / "a.py").write_text("one\n2\nthree\nfour\n", encoding="utf-8", newline="")
    (root / "b.py").write_text("one\ntwo\n", encoding="utf-8", newline="")
    git(root, "add", "b.py")  # staged or not, it is not committed
    (root / "gone.py").unlink()

    changes = {change.path: change for change in diff.since(root)}

    assert changed(list(changes.values())) == {"a.py": {2, 4}, "b.py": {2}, "gone.py": set()}
    assert changes["gone.py"].after is None and changes["gone.py"].text


def test_a_file_git_does_not_track_yet_is_new_and_an_ignored_one_is_not_seen(tmp_path):
    root = repo(tmp_path, {"a.py": "one\n", ".gitignore": "*.log\n"})
    (root / "new.py").write_text("one\ntwo\n", encoding="utf-8", newline="")
    (root / "run.log").write_text("one\n", encoding="utf-8", newline="")

    assert changed(diff.since(root)) == {"new.py": {1, 2}}


def test_a_change_since_a_branch_leaves_out_what_that_branch_did_since(tmp_path):
    root = repo(tmp_path, {"a.py": "one\n", "b.py": "one\n"})
    git(root, "checkout", "-q", "-b", "topic")
    commit(root, {"a.py": "one\ntwo\n"}, "topic")
    git(root, "checkout", "-q", "main")
    commit(root, {"b.py": "one\nmain's\n"}, "main moves on")
    git(root, "checkout", "-q", "topic")
    (root / "a.py").write_text("one\ntwo\nthree\n", encoding="utf-8", newline="")

    # Committed on the branch or not yet, but nothing of main's.
    assert changed(diff.since(root, "main")) == {"a.py": {2, 3}}


def test_a_name_that_is_no_commit_is_refused(tmp_path):
    root = repo(tmp_path, {"a.py": "one\n"})
    with pytest.raises(ChangeError, match="no-such-branch is not a commit"):
        diff.since(root, "no-such-branch")


def test_a_renamed_file_wrote_only_the_lines_that_changed_in_it(tmp_path):
    body = "".join(f"line {number}\n" for number in range(20))
    root = repo(tmp_path, {"old.py": body})
    commit(root, {"old.py": None, "new.py": body.replace("line 7\n", "line seven\n")}, "renamed")

    assert changed(diff.of_commit(root, head(root), renames=True)) == {"new.py": {8}}
    # from-commit undoes files one by one, so there it is one file gone and another added.
    apart = {change.path: change for change in diff.of_commit(root, head(root))}
    assert apart["new.py"].before is None and apart["old.py"].after is None


def test_a_commits_lines_are_found_where_they_are_now(tmp_path):
    root = repo(tmp_path, {"a.py": "one\ntwo\nthree\nfour\n"})
    commit(root, {"a.py": "one\n2\nthree\n4\nfive\n"}, "the change")
    sha = head(root)
    (change,) = diff.of_commit(root, sha)
    assert diff.written(change) == {1, 3, 4}
    assert diff.still_there(root, sha, "a.py", {1, 3, 4}) == {1, 3, 4}

    commit(
        root, {"a.py": "zero\none\n2\nthree\nfour again\nfive\n"}, "two lines moved, one changed"
    )

    assert diff.still_there(root, sha, "a.py", {1, 3, 4}) == {2, 5}


def test_a_path_is_a_name_and_no_pattern(tmp_path):
    root = repo(tmp_path, {"[id]/a.py": "one\n", "i/a.py": "one\n"})
    commit(root, {"[id]/a.py": "one\ntwo\n", "i/a.py": "zero\nnil\nnought\none\nfive\n"}, "both")
    assert changed(diff.of_commit(root, head(root))) == {"[id]/a.py": {2}, "i/a.py": {1, 2, 3, 5}}


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("jest.config.js", "setup"),
        ("packages/web/vite.config.mts", "setup"),
        ("vitest.unit.config.ts", "setup"),
        ("webpack.config.prod.js", "setup"),
        ("src/auth.config.ts", "code"),
        ("app.config.ts", "code"),
        ("src/next-steps.config.js", "code"),
        ("feature.config.json", "code"),
    ],
)
def test_a_config_file_is_setup_only_by_a_known_tools_name(path, kind):
    assert diff.kind(path) == kind


def test_a_rust_file_named_as_tests_holds_no_code():
    assert diff.kind("src/refunds/tests.rs") == "test"
    assert diff.kind("src/refunds_tests.rs") == "test"
    assert diff.kind("src/refunds.rs") == "code"


def test_a_file_that_is_not_text_is_told_apart(tmp_path):
    root = repo(tmp_path, {"a.bin": b"\xff\xfe\x00"})
    (root / "a.bin").write_bytes(b"\xff\xfe\x01")
    (change,) = diff.since(root)
    assert not change.text


def test_settings_of_git_do_not_change_what_is_read(tmp_path):
    lines = [f"line {number}" for number in range(9)]
    root = repo(tmp_path, {"a.py": "\n".join([*lines, ""])})
    git(root, "config", "diff.interHunkContext", "9")
    git(root, "config", "diff.renames", "copies")
    git(root, "config", "color.ui", "always")
    lines[1] = lines[5] = "changed"
    (root / "a.py").write_text("\n".join([*lines, ""]), encoding="utf-8", newline="")

    assert changed(diff.since(root)) == {"a.py": {2, 6}}
