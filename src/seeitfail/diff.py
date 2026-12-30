"""What a change did to the files, read from git.

``from-commit`` undoes a commit's changes to the code, and ``suggest`` breaks
the lines a change wrote.  Both ask the same first: which files did it touch,
which of them are code and which are tests, and which lines are its own.
"""

from __future__ import annotations

import dataclasses
import pathlib
import re
import subprocess
from collections.abc import Callable

from seeitfail import spec

# How many unchanged lines may be added on each side of a piece of code to
# make it appear exactly once in its file.
MOST_CONTEXT = 10

_TEST_FOLDERS = frozenset({"test", "tests", "__tests__", "spec", "specs", "testdata"})
_TEST_NAME = re.compile(
    r"^(?:test_.+\.py|.+_test\.py|conftest\.py|.+_test\.go|(?:.+_)?tests\.rs|.+\.(?:test|spec)\.[cm]?[jt]sx?"
    r"|.+_spec\.rb|.+_test\.dart|.+Tests?\.(?:java|kt|cs|swift|php))$"
)
_DOCS = (".md", ".rst", ".adoc")
# What sets a project, its tools or its CI up; no test reads a failure from it.
_SETUP_FOLDERS = frozenset({".github", ".gitlab", ".circleci"})
# The tools whose settings are a file such as jest.config.js or vite.lib.config.ts.  Any
# other name, such as auth.config.ts, is code of the project's own.
_TOOLS = (
    "astro|babel|commitlint|cypress|drizzle|esbuild|eslint|jest|karma|knip|lint-staged|metro|next"
    "|nuxt|oxlint|playwright|postcss|prettier|release|rolldown|rollup|rspack|stylelint|svelte"
    "|tailwind|taze|tsdown|tsup|unocss|vite|vitest|vue|webpack|wdio"
)
_SETUP_NAME = re.compile(
    r"^(?:pyproject\.toml|setup\.cfg|tox\.ini|pytest\.ini|package\.json|[jt]sconfig[\w.-]*\.json"
    rf"|(?:{_TOOLS})(?:\.[\w-]+)*\.config(?:\.[\w-]+)*\.(?:[cm]?[jt]s|json)|go\.(?:mod|sum)|Cargo\.toml|pubspec\.yaml"
    r"|.+\.lock|.+-lock\.(?:json|yaml)|\.[\w.-]+\.(?:ya?ml|json|toml|[cm]?js))$"
)

Range = tuple[int, int, int, int]
"""A changed range as git shows it: lines i1 to i2 before the change became lines j1 to j2
after it, counted from 0."""


class ChangeError(Exception):
    """The change cannot be read, or nothing can be made of it."""


@dataclasses.dataclass(frozen=True)
class Change:
    """One file a change touched: its path below the root, and its text before and after."""

    path: str
    before: str | None
    after: str | None
    text: bool = True
    ranges: tuple[Range, ...] = ()


def kind(path: str) -> str:
    """Whether [path] is a test file, documentation, a seeitfail spec, setup, or code."""
    parts = pathlib.PurePosixPath(path).parts
    name = parts[-1]
    if _TEST_NAME.match(name) or any(part in _TEST_FOLDERS for part in parts[:-1]):
        return "test"
    if name.lower().endswith(_DOCS) or name.split(".")[0].upper() in ("README", "CHANGELOG"):
        return "docs"
    if parts[0] == spec.DEFAULT_FOLDER and name.endswith(spec.SPEC_SUFFIXES):
        return "spec"
    if parts[0] in _SETUP_FOLDERS or _SETUP_NAME.match(name):
        return "setup"
    return "code"


def commit(root: pathlib.Path, name: str, *, merges: bool = False) -> tuple[str, str, str]:
    """The full and short hash of the commit [name], and its subject.

    One parent is required, or with [merges] at least one: a merge's change is
    then what it brought to its first.
    """
    sha = _git(root, "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}").strip()
    if not sha:
        raise ChangeError(f"{name} is not a commit in {root}")
    parents = _git(root, "rev-list", "--parents", "-n", "1", sha).split()[1:]
    if len(parents) != 1 and not (merges and parents):
        what = "has no parent" if not parents else f"is a merge of {len(parents)} commits"
        raise ChangeError(f"commit {sha[:7]} {what}; only a change against one parent can be read")
    short = _git(root, "rev-parse", "--short", sha).strip()
    subject = _git(root, "log", "-1", "--format=%s", sha).strip()
    return sha, short, subject


def of_commit(root: pathlib.Path, sha: str, *, renames: bool = False) -> list[Change]:
    """Every file [sha] changed below [root], with its text before and after.

    With [renames], a file that moved is one change, from its old path to its
    new one, rather than one file deleted and another added.
    """
    return _changes(root, f"{sha}^", sha, renames)


def since(root: pathlib.Path, name: str | None = None) -> list[Change]:
    """Every file below [root] that the working copy changed since its branch left [name].

    Without [name], since the last commit.  A file git does not track yet,
    and does not ignore, counts as added.
    """
    start = _git(root, "rev-parse", "--verify", "--quiet", f"{name or 'HEAD'}^{{commit}}").strip()
    if not start:
        raise ChangeError(f"{name or 'HEAD'} is not a commit in {root}")
    if name is not None:
        start = _git(root, "merge-base", start, "HEAD").strip()
    changes = _changes(root, start, None, renames=True)
    for path in _git(root, "ls-files", "-z", "--others", "--exclude-standard").split("\0"):
        # git lists a repository inside this one as a folder.
        if path and not path.endswith("/"):
            after = now(root, path)
            lines = len((after or "").splitlines())
            changes.append(
                Change(path, None, after, text=after is not None, ranges=((0, 0, 0, lines),))
            )
    return changes


def written(change: Change) -> set[int]:
    """The lines [change] added or altered, counted from 0 in the file as it left it."""
    return {line for _, _, j1, j2 in change.ranges for line in range(j1, j2)}


def still_there(root: pathlib.Path, sha: str, path: str, lines: set[int]) -> set[int]:
    """Where [lines] of [path] as [sha] left it stand in the working copy now.

    A line changed or deleted since is left out: it is no longer [sha]'s.
    """
    later = _ranges(root, [sha], [path])
    found = set()
    for line in lines:
        moved = 0
        for i1, i2, j1, j2 in later:
            if i1 <= line < i2:
                break
            if i2 <= line:
                moved += (j2 - j1) - (i2 - i1)
        else:
            found.add(line + moved)
    return found


def _changes(root: pathlib.Path, before: str, after: str | None, renames: bool) -> list[Change]:
    """Every file that differs between two commits, or between one and the working copy."""
    commits = [before] if after is None else [before, after]
    finding = "-M" if renames else "--no-renames"
    listing = iter(
        _git(root, *_DIFF, finding, "-z", "--name-status", "--relative", *commits, "--").split("\0")
    )
    changes = []
    for status in listing:
        if not status:
            continue
        paths = [next(listing)]
        if status[0] in "RC":
            paths.append(next(listing))
        path = paths[-1]
        old = None if status == "A" else _blob(root, before, paths[0])
        new = None
        if status != "D":
            new = now(root, path) if after is None else _blob(root, after, path)
        if (status != "A" and old is None) or (status != "D" and new is None):
            changes.append(Change(path, None, None, text=False))
        else:
            changes.append(Change(path, old, new, ranges=_ranges(root, commits, paths, finding)))
    return changes


def now(root: pathlib.Path, path: str) -> str | None:
    """The text of [path] as it is now, with LF line breaks; None when it cannot be read as text."""
    try:
        return (root / path).read_bytes().decode("utf-8").replace("\r\n", "\n")
    except (OSError, UnicodeDecodeError):
        return None


def widened(
    current: str,
    texts: Callable[[int, int], tuple[str, str]],
    beside: tuple[int, int],
    room: tuple[int, int],
) -> tuple[int, int, int]:
    """How many lines to add on each side of a piece of code to make it appear once in [current].

    [texts] gives the piece and its replacement with a number of the lines
    above and below added, [beside] says how many to start with, and [room]
    how many there are.  Returns the lines above, the lines below, and how
    many times the piece then appears: more than once when even the most lines
    are not enough, and not at all when the lines around it have changed.
    """
    above, below = beside
    most_above, most_below = (min(lines, MOST_CONTEXT) for lines in room)
    count = current.count(texts(above, below)[0])
    while count > 1 and (above < most_above or below < most_below):
        if below >= most_below or (above < most_above and above <= below):
            above += 1
        else:
            below += 1
        count = current.count(texts(above, below)[0])
    return above, below, count


# A submodule is another repository's business, and git's own settings must not
# change what is read here.
_DIFF = ("diff", "--no-color", "--no-ext-diff", "--ignore-submodules")
_HUNK_HEADER = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.M)


def _ranges(
    root: pathlib.Path, commits: list[str], paths: list[str], renames: str = "--no-renames"
) -> tuple[Range, ...]:
    """The ranges of lines that differ between [commits] in one file, read from git's own diff.

    One commit is compared with the working copy.  [paths] are the file's, two
    when it was renamed.  git's diff, not one worked out here, so that a test
    added after another that ends the same way is seen as the new test, as git
    shows it.
    """
    files = [f"./{path}" for path in paths]
    diff = _git_bytes(
        root, *_DIFF, renames, "-U0", "--inter-hunk-context=0", *commits, "--", *files
    )
    ranges = []
    for match in _HUNK_HEADER.finditer(diff):
        start, size = int(match[1]), int(match[2] if match[2] is not None else 1)
        after, length = int(match[3]), int(match[4] if match[4] is not None else 1)
        # git numbers lines from 1, and gives an empty side the line before it.
        i1 = start if size == 0 else start - 1
        j1 = after if length == 0 else after - 1
        ranges.append((i1, i1 + size, j1, j1 + length))
    return tuple(ranges)


def _blob(root: pathlib.Path, rev: str, path: str) -> str | None:
    """The text of [path] at [rev], with LF line breaks; None for a file that is not UTF-8."""
    data = _git_bytes(root, "cat-file", "blob", f"{rev}:./{path}")
    try:
        return data.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return None


def _git(root: pathlib.Path, *args: str) -> str:
    return _git_bytes(root, *args).decode("utf-8", errors="replace")


def _git_bytes(root: pathlib.Path, *args: str) -> bytes:
    try:
        done = subprocess.run(
            # A path is a name, not a pattern: "[id].ts" is not "i.ts" as well.
            ["git", "--literal-pathspecs", "-c", "core.quotePath=false", *args],
            cwd=root,
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise ChangeError(f"git did not start: {exc.strerror or exc}") from exc
    if done.returncode != 0 and args[0] != "rev-parse":
        problem = done.stderr.decode("utf-8", errors="replace").strip().splitlines()
        raise ChangeError(f"git {args[0]} failed: {problem[-1] if problem else done.returncode}")
    return done.stdout
