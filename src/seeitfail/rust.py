"""Reading Rust: the tests in a file, which may be the file they test, and what runs them."""

from __future__ import annotations

import dataclasses
import pathlib
import re
import tomllib
from collections.abc import Sequence

from seeitfail import breaks
from seeitfail.diff import Range


@dataclasses.dataclass(frozen=True)
class Test:
    """A test function: its first and last line, counted from 0, and its path in the file.

    The path holds the modules around it, such as ``tests::caps_the_payment``.
    """

    first: int
    last: int
    path: str


# What makes a function a test: test itself, tokio::test, rstest, test_case(…)
# and their like, or cfg_attr(…, test).
_TEST_ATTRIBUTE = re.compile(
    r"(?:\w+::)*(?:\w*test\w*|quickcheck)\b(?!\s*::)|cfg_attr\b.*\btest\s*\)$", re.S
)
_ONLY_FOR_TESTS = re.compile(
    r"cfg\s*\(\s*(?:test\s*\)|all\s*\((?!.*\b(?:any|not)\b).*\btest\b)", re.S
)
_FUNCTION = re.compile(r'(?:\w+(?:\s*\([^)]*\))?\s+|"+\s+)*?fn\s+(\w+)')
_MODULE = re.compile(r"\bmod\s+(\w+)\s*\{")
# A macro whose functions are tests with no attribute of their own.
_PROPERTIES = re.compile(r"\bquickcheck!\s*[{(]")
_FN = re.compile(r"\bfn\s+(\w+)")
# A test in a macro_rules!, whose name is what the macro is given.
_NAMED_BY_MACRO = re.compile(r"#\[[^\]]*\btest\b[^\]]*\]\s*(?:#\[[^\]]*\]\s*)*(?:\w+\s+)*fn\s+\$")
_BRACKET = re.compile(r"[()\[\]{}]")


def tests(text: str) -> list[Test]:
    """Every test the Rust file holding [text] declares."""
    return _read(text)[0]


def test_lines(text: str) -> frozenset[int]:
    """The lines of [text] that are there only for its tests: they, and what ``cfg(test)`` marks."""
    return _read(text)[1]


def names(text: str) -> frozenset[str]:
    """The names of the tests in [text], with an empty one when a macro there makes up names."""
    found = {test.path.rpartition("::")[2] for test in tests(text)}
    return frozenset(found | ({""} if _NAMED_BY_MACRO.search(text) else set()))


def without_tests(
    before: str, after: str, ranges: Sequence[Range]
) -> tuple[str, tuple[Range, ...]]:
    """What a change to a file did to its code alone, its tests left as [after] has them.

    Returns the text before that change, and the ranges in which it differs
    from [after].
    """
    old, new = before.split("\n"), after.split("\n")
    old_tests, new_tests = test_lines(before), test_lines(after)
    lines: list[str] = []
    changed: list[Range] = []
    at = 0
    for i1, i2, j1, j2 in ranges:
        lines += old[at:i1]
        at = i2
        removed = [old[line] for line in range(i1, i2) if line not in old_tests]
        code = [line for line in range(j1, j2) if line not in new_tests]
        if not "".join([*removed, *(new[line] for line in code)]).strip():
            lines += new[j1:j2]
            continue
        # Where the code stood: with the first of the new code, or else on its side of the tests.
        place = code[0] if code else (j2 if i1 in old_tests else j1)
        line = j1
        while line < j2 or removed:
            if line == place or (line < j2 and line not in new_tests):
                end = line
                while end < j2 and end not in new_tests:
                    end += 1
                changed.append((len(lines), len(lines) + len(removed), line, end))
                lines += removed
                removed, line, place = [], end, -1
            else:
                lines.append(new[line])
                line += 1
    return "\n".join([*lines, *old[at:]]), tuple(changed)


def _read(text: str) -> tuple[list[Test], frozenset[int]]:
    code = breaks.blanked("a.rs", text)
    modules = [
        (match.start(), _closing(code, match.end() - 1), match[1])
        for match in _MODULE.finditer(code)
    ]
    found: dict[int, tuple[int, int, str]] = {}
    spans: list[tuple[int, int]] = []

    def path(at: int, name: str) -> str:
        return "::".join([*(name for start, end, name in modules if start < at < end), name])

    at = code.find("#[")
    while at >= 0:
        start, attributes = at, []
        while code.startswith("#[", at):
            end = _closing(code, at + 1)
            attributes.append(code[at + 2 : end].strip())
            at = end + 1
            at += len(code[at:]) - len(code[at:].lstrip())
        function = _FUNCTION.match(code, at)
        if function and any(_TEST_ATTRIBUTE.match(item) for item in attributes):
            end = _item_end(code, function.end())
            found[function.start(1)] = (start, end, path(start, function[1]))
            spans.append((start, end))
        elif any(_ONLY_FOR_TESTS.match(item) for item in attributes):
            spans.append((start, _item_end(code, at)))
        at = code.find("#[", at)
    for match in _PROPERTIES.finditer(code):
        close = _closing(code, match.end() - 1)
        spans.append((match.start(), close))
        inside = _FN.search(code, match.end(), close)
        while inside:
            end = _item_end(code, inside.end())
            found.setdefault(
                inside.start(1), (inside.start(), end, path(inside.start(), inside[1]))
            )
            inside = _FN.search(code, end, close)

    def line(at: int) -> int:
        return code.count("\n", 0, at)

    declared = [Test(line(start), line(end), name) for start, end, name in found.values()]
    lines = {number for start, end in spans for number in range(line(start), line(end) + 1)}
    return sorted(declared, key=lambda test: test.first), frozenset(lines)


def _closing(code: str, start: int) -> int:
    """Where the bracket that opens at [start] closes, or the end of [code]."""
    depth = 0
    for match in _BRACKET.finditer(code, start):
        depth += 1 if match[0] in "([{" else -1
        if depth == 0:
            return match.start()
    return len(code)


def _item_end(code: str, start: int) -> int:
    """Where the item that goes on at [start] ends: at its body's ``}``, or at a ``;``."""
    depth = 0
    for match in re.compile(r"[()\[\]{};]").finditer(code, start):
        if match[0] == ";":
            if depth == 0:
                return match.start()
            continue
        depth += 1 if match[0] in "([{" else -1
        if depth < 0 or (depth == 0 and match[0] == "}"):
            return match.start()
    return len(code)


def target(package: pathlib.Path, path: str) -> tuple[list[str], str]:
    """What has cargo test run the tests of the file at [path] in [package], and its module there.

    A file in ``src`` belongs to the library, the programs, or both.  One in
    ``tests`` is a program of its own, or a module of one.  There are no words
    for a file cargo test runs nothing of.
    """
    try:
        manifest = tomllib.loads((package / "Cargo.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = {}
    named = {
        entry.get("path", f"tests/{entry['name']}.rs"): entry["name"]
        for entry in manifest.get("test", [])
        if "name" in entry
    }
    if path in named:
        return [f"--test={named[path]}"], ""
    folder, *rest = pathlib.PurePosixPath(path).with_suffix("").parts
    if not rest:
        return [], ""
    if folder == "tests":
        if manifest.get("package", {}).get("autotests") is False:
            # Only the programs the manifest names are built, and the file is a part of one.
            return [f"--test={name}" for name in named.values()], _module(rest)
        if len(rest) == 1:
            return [f"--test={rest[0]}"], ""
        if (package / "tests" / rest[0] / "main.rs").is_file():
            return [f"--test={rest[0]}"], _module(rest[1:])
        return [], ""
    if folder != "src":
        return [], ""
    if rest[0] == "bin" and rest[1:]:
        return ["--bins"], _module(rest[2:])
    library = "lib" in manifest or (package / "src" / "lib.rs").is_file()
    programs = "bin" in manifest or (package / "src" / "main.rs").is_file()
    if library and rest == ["lib"]:
        programs = False
    elif programs and rest == ["main"]:
        library = False
    return ["--lib"] * library + ["--bins"] * programs, _module(rest)


def _module(parts: Sequence[str]) -> str:
    """The module that the file at [parts], below its crate's first file, holds."""
    last = parts[-1:] and parts[-1] in ("mod", "main", "lib")
    return "::".join(parts[:-1] if last else parts)
