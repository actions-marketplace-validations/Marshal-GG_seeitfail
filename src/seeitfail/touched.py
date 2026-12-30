"""Which tests a change belongs to: the ones whose own lines it added or changed."""

from __future__ import annotations

import ast
import dataclasses
import re
import warnings

from seeitfail import breaks, runners, rust
from seeitfail.diff import Change


@dataclasses.dataclass(frozen=True)
class Test:
    """A test in a file: its first and last line, counted from 0, and the name its runner gives it.

    The name is pytest's own form for pytest, such as ``TestRefunds::test_capped``.
    It is empty when the test's title is worked out as it runs.
    """

    first: int
    last: int
    name: str


def names(change: Change, runner: str) -> list[str]:
    """The tests [change] added or changed; an empty name for one whose title is worked out.

    There are none when the file is new, and when only lines outside every
    test changed, such as a table the tests read.
    """
    assert change.after is not None
    if change.before is None:
        return []
    after = change.after.split("\n")
    lines: set[int] = set()
    for _, _, j1, j2 in change.ranges:
        lines.update(range(j1, max(j2, j1 + 1)))
    declared = tests(change.path, change.after, runner)
    found: list[str] = []
    for line in sorted(lines):
        line = min(line, len(after) - 1)
        around = [test for test in declared if test.first <= line <= test.last]
        # A blank line between two tests belongs to neither.
        if after[line].strip() and around:
            # The innermost: a test may hold tests of its own.
            name = max(around, key=lambda test: test.first).name
            if name not in found:
                found.append(name)
    return found


def tests(path: str, text: str, runner: str) -> list[Test]:
    """Every test the file at [path], which holds [text], declares for [runner]."""
    if runner == runners.PYTEST:
        return _python(text)
    if runner == runners.GO:
        return _go(text)
    if runner == runners.CARGO:
        return [Test(test.first, test.last, test.path) for test in rust.tests(text)]
    if runner in (runners.DART, runners.FLUTTER):
        return _dart(text)
    return _javascript(path, text)


def _python(text: str) -> list[Test]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            # A byte order mark, which some editors on Windows write, is no code.
            tree = ast.parse(text.removeprefix("\ufeff"))
    except (SyntaxError, ValueError):
        return []
    found: list[Test] = []

    def read(body: list[ast.stmt], within: str) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef) and _holds_tests(node):
                read(node.body, f"{within}{node.name}::")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
                "test"
            ):
                # A parametrised test's cases stand in its decorators.
                first = min([node.lineno, *(item.lineno for item in node.decorator_list)])
                found.append(Test(first - 1, (node.end_lineno or first) - 1, within + node.name))

    read(tree.body, "")
    return found


def _holds_tests(node: ast.ClassDef) -> bool:
    """Whether pytest looks for tests in a class: by its name, or as one of unittest's."""
    return node.name.startswith("Test") or any(
        ast.unparse(base).endswith("TestCase") for base in node.bases
    )


_GO_FUNC = re.compile(r"func ((?:Test|Fuzz|Example)\w*)\(")


def _go(text: str) -> list[Test]:
    """The tests of a Go file, laid out as gofmt does: a function ends at a ``}`` with no indent.

    A test suite's methods are left out, since ``-run`` does not know them.
    """
    found: list[Test] = []
    lines = text.split("\n")
    for number, line in enumerate(lines):
        match = _GO_FUNC.match(line)
        if match:
            ends = (at for at in range(number, len(lines)) if lines[at].startswith("}"))
            last = number if line.rstrip().endswith("}") else next(ends, len(lines) - 1)
            found.append(Test(number, last, match[1]))
    return found


# A call that declares a test, in code whose strings are made of quotes only.
_JS_CALL = re.compile(r'(?<![\w$])(?:test|it|fit|xit|xtest)((?:\s*\.\s*\w+)*)\s*("[\s"]*)?\(')
_JS_PLAIN = frozenset({"only", "skip", "todo", "concurrent", "sequential", "fails", "failing"})
# Those called twice, with a table or a condition before the title.
_JS_TWICE = frozenset({"each", "for", "skipIf", "runIf"})
_JS_TITLE = re.compile(r'\s*("+)\s*([,)])')


def _javascript(path: str, text: str) -> list[Test]:
    code = breaks.blanked(path, text)
    found: list[Test] = []
    for match in _JS_CALL.finditer(code):
        words = set(re.findall(r"\w+", match[1]))
        if not words <= _JS_PLAIN | _JS_TWICE:
            continue  # such as test.describe
        start, end = match.end() - 1, _closing(code, match.end() - 1)
        # A table written as a template stands before the only bracket.
        if words & _JS_TWICE and not match[2]:
            again = re.compile(r"\s*\(").match(code, end + 1)
            if again:
                start, end = again.end() - 1, _closing(code, again.end() - 1)
        title = _JS_TITLE.match(code, start + 1)
        name = _title(text[title.start(1) : title.end(1)]) if title else ""
        if words & _JS_TWICE and re.search(r"[%$]", name):
            name = ""
        if code[: match.start()].endswith(".") and not (title and title[2] == ","):
            continue  # a pattern's own test(), rather than one of node's t.test()
        first = code.count("\n", 0, match.start())
        found.append(Test(first, first + code.count("\n", match.start(), end), name))
    return found


_DART_ALONE = re.compile(r'[\sr"]*"\s*[,)]')
_DART_CALL = re.compile(
    r"(?<![\w$.])(?:test|testWidgets|blocTest|testGoldens|(group))\s*(?:<[^()]*?>)?\s*\("
)


def _dart(text: str) -> list[Test]:
    """The tests of a Dart file, each named as it is printed: its groups' names, then its own.

    The groups up to one whose name is worked out as it runs are left out, as
    ``trial`` asks only for the end of the name printed.
    """
    code = breaks.blanked("a.dart", text)
    found: list[Test] = []
    groups: list[tuple[int, str | None]] = []
    for match in _DART_CALL.finditer(code):
        start, end = match.end() - 1, _closing(code, match.end() - 1)
        groups = [group for group in groups if group[0] > match.start()]
        # A literal with more after it, such as 'a' + b, is not the whole title.
        title = runners.dart_title(text[start + 1 : end])
        if title is not None and not _DART_ALONE.match(code, start + 1):
            title = None
        if match[1]:
            groups.append((end, title))
            continue
        first = code.count("\n", 0, match.start())
        last = first + code.count("\n", match.start(), end)
        if title is None:
            found.append(Test(first, last, ""))
            continue
        parts = [title]
        for _, group in reversed(groups):
            if group is None:
                break
            parts.append(group)
        found.append(Test(first, last, " ".join(reversed(parts))))
    return found


def _closing(code: str, start: int) -> int:
    """Where the bracket that opens at [start] closes, or the end of [code]."""
    depth = 0
    for match in re.compile(r"[()]").finditer(code, start):
        depth += 1 if match[0] == "(" else -1
        if depth == 0:
            return match.start()
    return len(code)


def _title(literal: str) -> str:
    """What a JavaScript string says, or nothing when only running it can tell."""
    if literal[0] == "`" and "${" in literal:
        return ""
    if re.search(r"\\[^'\"`\\$]", literal):
        return ""
    return re.sub(r"\\(.)", r"\1", literal[1:-1])
