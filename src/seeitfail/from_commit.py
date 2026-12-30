"""Writing the spec that keeps a bug fix guarded, from the commit that made the fix.

A commit that fixes a bug and adds or changes a test already says what a spec
needs: the fix is the text to break, and the commit's test is the one that
must notice.  Each hunk of the commit's code is undone in the working copy,
one at a time, the commit's tests run once against it, and the file is put
back byte for byte, exactly as ``seeitfail run`` does it.  The failing tests'
lines become the ``expect`` texts.

Nothing here is applied: the spec is printed, or written to a new file, for a
person to read.  A hunk is written only when ``run.judge``, the same judge
``seeitfail run`` uses, calls its run CAUGHT by a failing test of the commit.
"""

from __future__ import annotations

import collections
import dataclasses
import json
import pathlib
import re
from collections.abc import Callable, Sequence, Set

from seeitfail import diff, process, run, runners, rust, touched, trial
from seeitfail.diff import Change, ChangeError
from seeitfail.spec import Mutation

# Changes no more than this many unchanged lines apart are one hunk, as git
# shows them with its usual three lines of context on each side.
_JOIN = 6

# The runners from-commit can point at single tests, and the files each runs.
_JS = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx")
_LANGUAGE = {
    runners.PYTEST: (".py",),
    runners.GO: (".go",),
    runners.CARGO: (".rs",),
    runners.DART: (".dart",),
    runners.FLUTTER: (".dart",),
    runners.JEST: _JS,
    runners.VITEST: _JS,
    runners.NODE: _JS,
}

# What marks the folder a runner starts in; pytest starts in the root.
_PROJECT = {
    runners.GO: "go.mod",
    runners.CARGO: "Cargo.toml",
    runners.DART: "pubspec.yaml",
    runners.FLUTTER: "pubspec.yaml",
    runners.JEST: "package.json",
    runners.VITEST: "package.json",
    runners.NODE: "package.json",
}

# A line of pubspec.yaml that only a Flutter package has.
_FLUTTER_PACKAGE = re.compile(r"^\s+sdk:\s*flutter\s*$", re.M)

_CHOOSES = (
    "from-commit can choose single tests for pytest, go test, cargo test, dart test, "
    "flutter test, Jest, Vitest and node --test"
)
# The clean run built whatever most runners need, so an undone hunk that runs
# this many seconds, or ``run.HANG_FACTOR`` times as long, hangs.  Those that
# compile each hunk anew get the longer time ``seeitfail run`` gives.
_HANG_FLOOR = 60.0


_NO_TEST_RAN = "with this hunk alone undone the code does not compile, so no test ran"


@dataclasses.dataclass(frozen=True)
class Hunk:
    """One piece of the fix: [old] is the fixed text, [new] the text before the fix."""

    file: str
    line: int  # of the first changed line, in the file as it is now
    old: str
    new: str


@dataclasses.dataclass(frozen=True)
class Outcome:
    """What became of one hunk: a mutation to write, or the reason it was not written."""

    file: str
    line: int
    mutation: Mutation | None = None
    reason: str = ""

    def __str__(self) -> str:
        if self.mutation is not None:
            return f"WRITTEN {self.file}, line {self.line}: " + " | ".join(self.mutation.expect)
        return f"NOT WRITTEN {self.file}, line {self.line}: {self.reason}"


@dataclasses.dataclass(frozen=True)
class Result:
    """Everything from-commit found in one commit."""

    about: str
    outcomes: list[Outcome]
    skipped: list[str]

    @property
    def mutations(self) -> list[Mutation]:
        return [item.mutation for item in self.outcomes if item.mutation is not None]


@dataclasses.dataclass(frozen=True)
class _Tests:
    runner: str
    cmd: tuple[str, ...]
    cwd: str
    # The tests the commit added or changed, to tell their failures from
    # others in the same file; empty when any failure in the file counts.
    names: tuple[str, ...]
    # Those the commit added or changed that are not in their file any more.
    gone: tuple[str, ...] = ()
    # Every word of the test files: a name a test asks for by itself is its own business.
    asks: frozenset[str] = frozenset()


def build(
    root: pathlib.Path,
    commit: str,
    *,
    prefix: Sequence[str] | None = None,
    report: Callable[[str], None] | None = None,
) -> Result:
    """The spec that guards the fix in [commit], from undoing each of its code hunks in [root].

    [prefix] is the command that starts the test runner, to which the
    commit's tests are added; without it the runner is chosen from the test
    files.  [report] receives each line of progress.
    """
    say = report or (lambda line: None)
    sha, short, subject = diff.commit(root, commit)
    changes = diff.of_commit(root, sha)
    # A Rust file can hold the tests of its own code: it is both.
    inside = {change.path for change in changes if _tests_inside(change)}
    alone = [_code_alone(change) if change.path in inside else change for change in changes]
    if not any(
        diff.kind(change.path) == "code" and (change.ranges or change.path not in inside)
        for change in alone
    ):
        raise ChangeError(f"commit {short} changes no code, so there is no fix to undo")
    tests = [
        change
        for change in changes
        if change.text and (diff.kind(change.path) == "test" or change.path in inside)
    ]
    if not tests:
        raise ChangeError(
            f"commit {short} changes no test file, so there is no test to read a failure from"
        )
    there = [change for change in tests if (root / change.path).is_file()]
    if not there:
        raise ChangeError(
            f"none of the test files commit {short} changed is there any more: "
            f"{_few([change.path for change in tests])}"
        )
    chosen = _tests(root, there, prefix)

    shown = f"`{' '.join(chosen.cmd)}`"
    clean = process.run(chosen.cmd, root / chosen.cwd)
    if clean.code != 0:
        raise ChangeError(
            f"{shown} fails even with the fix in place, so its failures cannot be told "
            f"apart from the fix's: {runners.why(chosen.cmd, clean)}"
        )
    if not runners.ran_a_test(chosen.cmd, clean.output):
        raise ChangeError(f"{shown} runs no test, so there is no failure to read")
    say(f"{shown} passes with the fix in place")
    timeout = run.hang_limit(clean.seconds)
    if not runners.builds(chosen.cmd):
        timeout = max(_HANG_FLOOR, run.HANG_FACTOR * clean.seconds)

    shared = _shared(alone) - chosen.asks
    skipped = [f"{name}: a test that is not there any more" for name in chosen.gone]
    outcomes: list[Outcome] = []
    for change in alone:
        kind = diff.kind(change.path)
        if not change.text:
            skipped.append(f"{change.path}: not UTF-8 text")
            continue
        if kind != "code":
            gone = " that is not there any more" if change in tests and change not in there else ""
            what = {"test": f"a test file{gone}", "setup": "it sets the project up"}
            skipped.append(f"{change.path}: {what.get(kind, 'not code')}")
            continue
        if change.before is None or change.after is None:
            made = "added" if change.before is None else "deleted"
            outcome = Outcome(
                change.path, 1, reason=f"the commit {made} the whole file, which no spec can undo"
            )
            outcomes.append(outcome)
            say(str(outcome))
            continue
        if change.path in inside and not change.ranges:
            skipped.append(f"{change.path}: only its tests changed")
            continue
        undone: list[Hunk | Outcome] = []
        for item in _hunks(change, diff.now(root, change.path)):
            if isinstance(item, Hunk) and item in undone:
                # Two places the commit fixed alike have become one since.
                skipped.append(f"{item.file}, line {item.line}: a second hunk of the same text")
                continue
            undone.append(item)
            outcome = (
                item
                if isinstance(item, Outcome)
                else _try(root, item, chosen, short, timeout, shared)
            )
            outcomes.append(outcome)
            say(str(outcome))

    if any(item.mutation for item in outcomes) and runners.restore_run_needed(chosen.cmd):
        again = process.run(chosen.cmd, root / chosen.cwd)
        if again.code != 0:
            said = runners.why(chosen.cmd, again)
            raise ChangeError(f"{shown} fails on the restored code: {said}")
    return Result(f"Guards the fix in commit {short}: {subject}", outcomes, skipped)


def _try(
    root: pathlib.Path,
    hunk: Hunk,
    tests: _Tests,
    short: str,
    timeout: float | None,
    shared: Set[str] = frozenset(),
) -> Outcome:
    """Undo [hunk], run the commit's tests once, put the file back, and judge the run.

    [shared] holds the names on the changed lines of more than one hunk of the fix.
    """
    undone = Mutation(
        name=f"undo {short} in {hunk.file}, line {hunk.line}",
        file=hunk.file,
        old=hunk.old,
        new=hunk.new,
        cmd=tests.cmd,
        cwd=tests.cwd,
    )
    tried = trial.attempt(undone, root, names=tests.names, timeout=timeout)
    if tried.verdict.kind != run.CAUGHT:
        reason = (
            "undoing it fails none of the commit's tests"
            if tried.verdict.kind == run.MISSED
            else tried.verdict.detail
        )
        return Outcome(hunk.file, hunk.line, reason=reason)
    # A run that never reached the tests proves nothing about them.
    if not tried.compiled:
        return Outcome(hunk.file, hunk.line, reason=_NO_TEST_RAN)
    if not tried.mutation.expect:
        others = "only in tests the commit did not change"
        said = others if tried.verdict.failures else "but named no failing test"
        return Outcome(hunk.file, hunk.line, reason=f"the run failed, {said}: {tried.summary}")
    # Code that names what is not there fails wherever a test reaches it, as code
    # that does not compile would, and shows nothing of what the fix does.  Unless
    # the name is this hunk's alone: then its absence was the bug.
    if tried.missing and tried.missing <= (_words(hunk.old) ^ _words(hunk.new)) & shared:
        reason = (
            f"undoing it alone leaves the code without {_few(sorted(tried.missing))}, "
            "and the tests failed on the missing name"
        )
        return Outcome(hunk.file, hunk.line, reason=reason)
    return Outcome(hunk.file, hunk.line, mutation=tried.mutation)


def _tests_inside(change: Change) -> bool:
    """Whether [change] added or changed tests that stand in a file of code, as Rust's may."""
    if not change.path.endswith(".rs") or diff.kind(change.path) != "code" or not change.after:
        return False
    return not diff.written(change).isdisjoint(rust.test_lines(change.after))


def _code_alone(change: Change) -> Change:
    """[change] without what it did to the tests in its file, so that they stay as they are."""
    if change.before is None or change.after is None:
        return change
    before, ranges = rust.without_tests(change.before, change.after, change.ranges)
    return dataclasses.replace(change, before=before, ranges=ranges)


def _words(text: str) -> set[str]:
    return set(re.findall(r"[\w$]+", text))


def _shared(changes: Sequence[Change]) -> set[str]:
    """The words on the changed lines of more than one hunk of the code in [changes]."""
    hunks: collections.Counter[str] = collections.Counter()
    for change in changes:
        if diff.kind(change.path) != "code":
            continue
        before, after = (change.before or "").split("\n"), (change.after or "").split("\n")
        for i1, i2, j1, j2 in _groups(change):
            hunks.update(_words("\n".join(before[i1:i2] + after[j1:j2])))
    return {word for word, count in hunks.items() if count > 1}


def _few(names: Sequence[str]) -> str:
    """The first of [names], and how many more there are."""
    more = f" and {len(names) - 3} more" if len(names) > 3 else ""
    return ", ".join(names[:3]) + more


def _groups(change: Change) -> list[list[int]]:
    """The changed ranges of [change], those a few lines apart as one."""
    groups: list[list[int]] = []
    for i1, i2, j1, j2 in change.ranges:
        if groups and i1 - groups[-1][1] <= _JOIN:
            groups[-1][1], groups[-1][3] = i2, j2
        else:
            groups.append([i1, i2, j1, j2])
    return groups


def _hunks(change: Change, current: str | None) -> list[Hunk | Outcome]:
    """Each hunk of [change], with enough unchanged lines around it to appear once in [current]."""
    assert change.before is not None and change.after is not None
    before = change.before.split("\n")
    after = change.after.split("\n")
    groups = _groups(change)
    found: list[Hunk | Outcome] = []
    for index, (i1, i2, j1, j2) in enumerate(groups):
        line = j1 + 1
        if current is None:
            found.append(Outcome(change.path, line, reason="the file is no longer there"))
            continue
        # The unchanged lines on each side, up to the next change, are the
        # same before and after the fix, so either can widen the hunk.
        room_above = i1 - (groups[index - 1][1] if index else 0)
        room_below = (groups[index + 1][0] if index + 1 < len(groups) else len(before)) - i2
        above = below = 0
        if i1 == i2 or j1 == j2:
            # Removing or adding whole lines needs a line beside them, so
            # the blank line left behind is not part of the change.
            if room_above:
                above = 1
            elif room_below:
                below = 1

        def texts(above: int, below: int, span: diff.Range = (i1, i2, j1, j2)) -> tuple[str, str]:
            i1, i2, j1, j2 = span
            return (
                "\n".join(after[j1 - above : j2 + below]),
                "\n".join(before[i1 - above : i2 + below]),
            )

        old, _ = texts(above, below)
        if not old or old not in current:
            found.append(
                Outcome(change.path, line, reason="the fixed text is not in the file any more")
            )
            continue
        above, below, count = diff.widened(current, texts, (above, below), (room_above, room_below))
        if count != 1:
            reason = (
                "the code around the fix has changed since the commit"
                if count == 0
                else f"the fixed text appears {count} times, even with the lines around it"
            )
            found.append(Outcome(change.path, line, reason=reason))
            continue
        old, new = texts(above, below)
        # Named by where the change stands now, which is where a reader looks.
        now = current[: current.index(old)].count("\n") + 1 + above
        found.append(Hunk(change.path, now, old, new))
    return found


def _tests(root: pathlib.Path, changes: list[Change], prefix: Sequence[str] | None) -> _Tests:
    """The command that runs the tests [changes] add or change, and where it runs."""
    present = [change for change in changes if change.after is not None]
    if prefix is not None:
        runner = runners.kind(list(prefix))
        if runner not in _LANGUAGE:
            raise ChangeError(f"{_CHOOSES}, and `{' '.join(prefix)}` runs none of those")
    else:
        found = {_runner_for(root, change.path) for change in present} - {""}
        if not found:
            paths = _few([change.path for change in present])
            raise ChangeError(f"{_CHOOSES}, and none of those runs {paths}")
        if len(found) > 1:
            raise ChangeError(
                "the commit changes tests for more than one runner; "
                "choose one with --cmd, such as --cmd pytest"
            )
        runner = found.pop()
    files = [
        change
        for change in present
        if change.path.endswith(_LANGUAGE[runner]) and _runnable(root, change, runner)
    ]
    if not files:
        raise ChangeError(f"the commit changes no test file that {runner} runs")
    cwd = _cwd(root, files, runner)

    selected: list[str] = []
    names: list[str] = []
    gone: list[str] = []
    whole = False
    for change in files:
        local = (
            pathlib.PurePosixPath(change.path).relative_to(cwd).as_posix() if cwd else change.path
        )
        found = touched.names(change, runner)
        left = _still_there(root, change, found, runner)
        gone += [f"{change.path}, {name}" for name in found if name not in left]
        if found and not left:
            continue
        if runner == runners.CARGO:
            words, module = rust.target(root / cwd, local)
            selected += [word for word in words if word not in selected]
            if module:
                # The module is a name for all of the file's tests.
                left = [f"{module}::{name}" for name in left] or [module]
        # A test whose name only its run tells, or a table beside the tests.
        any_of_them = not left or "" in left
        whole = whole or any_of_them
        if runner == runners.PYTEST:
            names += [name.rpartition("::")[2] for name in left]
            selected += [local] if any_of_them else [f"{local}::{name}" for name in left]
            continue
        names += left
        if runner == runners.GO:
            folder = pathlib.PurePosixPath(local).parent.as_posix()
            package = "." if folder == "." else f"./{folder}"
            if package not in selected:
                selected.append(package)
        elif runner != runners.CARGO:
            selected.append(local)
    if not selected:
        raise ChangeError(f"none of the tests the commit changed is there any more: {_few(gone)}")
    if runner == runners.GO and names and not whole:
        selected += ["-run", f"^({'|'.join(sorted(set(names)))})$"]
    if runner == runners.CARGO and names and not whole:
        selected += ["--", *sorted(set(names))]
    default = {
        runners.PYTEST: ("pytest",),
        runners.GO: ("go", "test"),
        runners.CARGO: ("cargo", "test"),
        # The reporter chosen on GitHub's machines marks no failing test by its name.
        runners.DART: ("dart", "test", "-r", "expanded"),
        runners.FLUTTER: ("flutter", "test", "-r", "expanded"),
        runners.JEST: ("npx", "jest"),
        runners.VITEST: ("npx", "vitest", "run"),
        runners.NODE: ("node", "--test"),
    }[runner]
    cmd = (*(prefix if prefix is not None else default), *selected)
    asks = frozenset().union(*(_words(diff.now(root, item.path) or "") for item in files))
    return _Tests(runner, cmd, cwd, () if whole else tuple(sorted(set(names))), tuple(gone), asks)


def _still_there(root: pathlib.Path, change: Change, names: list[str], runner: str) -> list[str]:
    """Those of [names], which [change] touched, that its file still declares, or its Go package."""
    paths = [change.path]
    if runner == runners.GO:
        folder = pathlib.PurePosixPath(change.path).parent
        beside = (root / folder).glob("*_test.go")
        paths = [(folder / path.name).as_posix() for path in beside]
    declared = {""}
    for path in paths:
        declared.update(
            test.name for test in touched.tests(path, diff.now(root, path) or "", runner)
        )
    return [name for name in names if name in declared]


def _runner_for(root: pathlib.Path, path: str) -> str:
    """The runner that runs the test file at [path], or an empty string."""
    if path.endswith(".py"):
        return runners.PYTEST
    if path.endswith("_test.go"):
        return runners.GO
    if path.endswith(".rs"):
        return runners.CARGO
    if path.endswith("_test.dart"):
        settings = root / _package_folder(root, path, "pubspec.yaml") / "pubspec.yaml"
        try:
            text = settings.read_text(encoding="utf-8")
        except (OSError, ValueError):
            text = ""
        return runners.FLUTTER if _FLUTTER_PACKAGE.search(text) else runners.DART
    if path.endswith(_JS):
        folder = _package_folder(root, path, "package.json")
        try:
            data = json.loads((root / folder / "package.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        known = " ".join(
            [*data.get("dependencies", {}), *data.get("devDependencies", {})]
            + [str(value) for value in data.get("scripts", {}).values()]
        )
        if "vitest" in known:
            return runners.VITEST
        if "jest" in known:
            return runners.JEST
        return runners.NODE
    return ""


def _runnable(root: pathlib.Path, change: Change, runner: str) -> bool:
    """Whether [change] is to a file of tests the runner runs, rather than of helpers for them."""
    path, name = change.path, pathlib.PurePosixPath(change.path).name
    if runner == runners.PYTEST:
        return name.startswith("test_") or name.endswith("_test.py")
    if runner == runners.GO:
        return name.endswith("_test.go")
    if runner in (runners.DART, runners.FLUTTER):
        return name.endswith("_test.dart")
    if runner == runners.CARGO:
        package = _package_folder(root, path, _PROJECT[runner])
        local = pathlib.PurePosixPath(path).relative_to(package or ".").as_posix()
        return bool(rust.target(root / package, local)[0])
    if re.search(r"(?:^|\.)(?:test|spec)\.[cm]?[jt]sx?$", name) or "__tests__" in path:
        return True
    # node --test runs any file it is given; one that declares a test is no helper.
    return runner == runners.NODE and bool(touched.tests(path, change.after or "", runner))


def _cwd(root: pathlib.Path, files: list[Change], runner: str) -> str:
    """The folder the command runs in: the one of the Go module, crate or JS package, or [root]."""
    if runner not in _PROJECT:
        return ""
    folders = {_package_folder(root, change.path, _PROJECT[runner]) for change in files}
    if len(folders) > 1:
        raise ChangeError(
            f"the commit's tests are in {len(folders)} different projects "
            f"({', '.join(sorted(folder or '.' for folder in folders))}); "
            "from-commit runs one command"
        )
    return folders.pop()


def _package_folder(root: pathlib.Path, path: str, marker: str) -> str:
    """The nearest folder above [path], up to [root], that holds [marker]; empty for the root."""
    for folder in pathlib.PurePosixPath(path).parents:
        text = "" if folder.as_posix() == "." else folder.as_posix()
        if (root / text / marker).is_file():
            return text
    return ""
