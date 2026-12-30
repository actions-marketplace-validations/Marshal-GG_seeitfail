"""Finding the weak tests in a change: breaking the lines it wrote, one small edit at a time.

Each line of code a change added or altered is broken the ways ``breaks``
finds for it, exactly as ``seeitfail run`` breaks code for a mutation in a
spec.  An edit no test notices is a guard, a limit or a value the tests do not
check, for a person to judge: there is no score.
"""

from __future__ import annotations

import collections
import dataclasses
import pathlib
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from seeitfail import breaks, diff, run, runners, rust, trial
from seeitfail.breaks import Break
from seeitfail.diff import Change
from seeitfail.spec import Mutation

LIMIT = 30
"""How many edits are tried unless the command line says otherwise."""

# Once an edit's run has ended by itself, a later one may take this many
# seconds, or ``run.HANG_FACTOR`` times as long as the slowest so far.  Until
# then the limit is the one ``seeitfail run`` gives, because the first run may
# be the first to build anything.
_HANG_FLOOR = 60.0

# How many failing tests a written mutation expects.  A break deep in the code
# can fail hundreds, and each one named is one more that can be renamed.
_MOST_EXPECTED = 3


@dataclass(frozen=True)
class Edit:
    """One break of a line the change wrote, as the mutation that makes it."""

    mutation: Mutation
    line: int
    """The first line it changes, counted from 1."""
    old: str
    new: str
    """The lines to show, before and after: those it changes, and what a reader needs beside."""
    means: str
    span: tuple[int, int]
    """Where on its line the code it is about starts and ends."""
    settles: frozenset[int]
    """The lines of which no other edit is worth a run when this one is missed."""

    def covers(self, other: Edit) -> bool:
        """Whether [other] needs no run once no test has noticed this one.

        Tests that notice nothing when a branch never runs notice nothing
        changed inside it, and tests that do without one side of an ``and``
        do not look at the limit that side checks.
        """
        if self.mutation.file != other.mutation.file:
            return False
        inside = self.span[0] <= other.span[0] and other.span[1] <= self.span[1]
        return other.line in self.settles or (other.line == self.line and inside)


@dataclass(frozen=True)
class Plan:
    """What there is to try in a change."""

    change: str
    """The change, in words."""
    edits: list[Edit]
    """The edits, the most telling first."""
    skipped: list[str]
    """The files left alone, each with the reason."""


@dataclass(frozen=True)
class Tried:
    """What one edit came to: caught, missed, or nothing proved."""

    edit: Edit
    kind: str
    detail: str = ""
    kept: Mutation | None = None
    """For a caught edit whose failing test has a name: the mutation to keep."""

    def __str__(self) -> str:
        return str(run.Verdict(self.kind, self.edit.mutation.name, self.detail))


def plan(root: pathlib.Path, commit: str | None = None, since: str | None = None) -> Plan:
    """The edits that fit the lines a change wrote.

    The change is one [commit], or what a merge brought in; or everything
    after the branch left [since], committed or not; or, with neither,
    whatever is not committed yet.
    """
    sha = None
    if commit is not None:
        sha, short, _ = diff.commit(root, commit, merges=True)
        said, changes = f"commit {short}", diff.of_commit(root, sha, renames=True)
    else:
        said = "a change not committed yet" if since is None else f"the change since {since}"
        changes = diff.since(root, since)
    skipped: list[str] = []
    found: list[tuple[int, Edit]] = []
    for change in changes:
        if change.text and change.after is None:
            continue  # deleted: there is no line of it to break
        text = diff.now(root, change.path)
        why = _left_alone(root, change, text)
        if why or text is None:
            skipped.append(f"{change.path}: {why}")
            continue
        lines = diff.written(change)
        if sha is not None and lines:
            lines = diff.still_there(root, sha, change.path, lines)
            if not lines:
                skipped.append(f"{change.path}: every line it wrote there has changed since")
                continue
        if change.path.endswith(".rs"):
            # A Rust file can hold the tests of its own code.
            tests = lines & rust.test_lines(text)
            lines -= tests
            if tests and not "".join(text.split("\n")[line] for line in lines).strip():
                skipped.append(f"{change.path}: only its tests changed")
                continue
        # A file that does not parse as it is may be in a newer Python than this one.
        parsed = breaks.parses(change.path, text)
        for item in breaks.find(change.path, text, lines):
            edit = _edit(change.path, text, item)
            if edit and (not parsed or breaks.parses(change.path, _broken(text, edit))):
                found.append((item.weight, edit))
    found.sort(key=lambda entry: entry[0])
    return Plan(said, _named_apart([edit for _, edit in found]), skipped)


def _left_alone(root: pathlib.Path, change: Change, text: str | None) -> str:
    """Why the file of [change] is not broken; empty when it is."""
    if (root / change.path).is_symlink():
        # What it leads to may be outside the repository, and no line of it is the change's.
        return "a link to another file"
    if not change.text:
        return "not UTF-8 text"
    kind = diff.kind(change.path)
    if kind != "code":
        return "a test file" if kind == "test" else "not code"
    if not breaks.reads(change.path):
        return "not in a language suggest reads"
    if text is None:
        return "the file is no longer there"
    if breaks.generated(change.path, text):
        return "generated code"
    return ""


def _edit(path: str, text: str, item: Break) -> Edit | None:
    """[item] as a mutation of the file at [path], which holds [text].

    Its old text takes in the lines around it until it appears once; None
    when even the most lines are not enough.
    """
    lines = text.split("\n")
    first, last = item.first, item.last

    def texts(above: int, below: int) -> tuple[str, str]:
        before, after = lines[first - above : first], lines[last + 1 : last + 1 + below]
        return (
            "\n".join([*before, *lines[first : last + 1], *after]),
            "\n".join([*before, item.new, *after]),
        )

    above, below, count = diff.widened(text, texts, (0, 0), (first, len(lines) - 1 - last))
    if count != 1:
        return None
    mutation = Mutation(f"{path}, line {first + 1}: {item.what}", path, *texts(above, below), ())
    settles = frozenset(line + 1 for line in item.settles)
    shown = texts(first - item.shown[0], item.shown[1] - last)
    return Edit(mutation, first + 1, *shown, item.means, item.span, settles)


def _broken(text: str, edit: Edit) -> str:
    return text.replace(edit.mutation.old, edit.mutation.new)


def _named_apart(edits: list[Edit]) -> list[Edit]:
    """[edits] with a number after each name an earlier one has: a spec's names are unique."""
    seen: collections.Counter[str] = collections.Counter()
    result = []
    for edit in edits:
        name = edit.mutation.name
        seen[name] += 1
        if seen[name] > 1:
            mutation = dataclasses.replace(edit.mutation, name=f"{name} ({seen[name]})")
            edit = dataclasses.replace(edit, mutation=mutation)
        result.append(edit)
    return result


def search(
    root: pathlib.Path,
    edits: Sequence[Edit],
    cmd: tuple[str, ...],
    cwd: str,
    *,
    limit: int = LIMIT,
    clean_seconds: float | None = None,
) -> Iterator[Tried]:
    """Try [edits] in turn with [cmd], at most [limit] of them, and yield what each came to.

    One that a missed edit covers is passed over.
    """
    timeout = run.hang_limit(clean_seconds)
    slowest = clean_seconds or 0.0
    missed: list[Edit] = []
    tried = 0
    for edit in edits:
        if tried == limit:
            return
        if any(other.covers(edit) for other in missed):
            continue
        tried += 1
        mutation = dataclasses.replace(edit.mutation, cmd=cmd, cwd=cwd)
        attempt = trial.attempt(mutation, root, timeout=timeout)
        if attempt.verdict.kind != run.SKIP:
            slowest = max(slowest, attempt.seconds)
            timeout = max(_HANG_FLOOR, run.HANG_FACTOR * slowest)
        found = _judged(edit, attempt)
        if found.kind == run.MISSED:
            missed.append(edit)
        yield found


def _judged(edit: Edit, attempt: trial.Trial) -> Tried:
    """What [attempt] says about the tests: only a failing test counts as caught."""
    verdict = attempt.verdict
    if verdict.kind != run.CAUGHT:
        return Tried(edit, verdict.kind, verdict.detail)
    if not attempt.compiled:
        return Tried(edit, run.SKIP, "the code does not compile with it, so no test ran")
    if not verdict.failures:
        said = f"the command failed, but named no failing test: {attempt.summary}"
        return Tried(edit, run.SKIP, said)
    names = sorted(set(verdict.failures))
    more = f" and {len(names) - 1} more" if len(names) > 1 else ""
    kept = None
    if attempt.mutation.expect:
        # A marker only says that the names beside it have to be on a failing line.
        marks = [text for text in attempt.mutation.expect if text in runners.FAILURE_MARKERS]
        named = [text for text in attempt.mutation.expect if text not in marks]
        kept = dataclasses.replace(attempt.mutation, expect=(*marks, *named[:_MOST_EXPECTED]))
    return Tried(edit, run.CAUGHT, names[0][:90] + more, kept)


def untried(edits: Sequence[Edit], found: Sequence[Tried]) -> tuple[int, int]:
    """How many of [edits] had no run in [found]: those a missed one covers, and the others."""
    missed = [tried.edit for tried in found if tried.kind == run.MISSED]
    names = {tried.edit.mutation.name for tried in found}
    rest = [edit for edit in edits if edit.mutation.name not in names]
    covered = sum(any(other.covers(edit) for other in missed) for edit in rest)
    return covered, len(rest) - covered
