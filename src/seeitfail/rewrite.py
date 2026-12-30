"""Writing new "old" and "new" texts into a spec, and changing nothing else.

A spec is the user's file: its layout, its comments and its line breaks are
theirs.  Only the two texts of each mutation being fixed are replaced, where
they stand; then the file is read back, and put back as it was unless it is
exactly the expected bytes and reads as the same spec with only those texts
changed.
"""

from __future__ import annotations

import dataclasses
import json
import pathlib
from collections.abc import Mapping

from seeitfail import spec as spec_module
from seeitfail.spec import SpecError

Texts = tuple[str, str]
"""A mutation's new "old" and "new" texts."""


def write(path: pathlib.Path, fixes: Mapping[int, Texts], root: pathlib.Path | None) -> None:
    """Replace the old and new texts of the mutations at [fixes]' positions in the spec at [path].

    Positions count the spec's mutations from 0, and [root] is what the spec
    was loaded with.  Raises SpecError, with the file as it was, when the
    texts cannot be written there exactly.
    """
    original = path.read_bytes()
    try:
        text = original.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SpecError(f"{path} is not UTF-8 text") from exc
    if path.suffix.lower() == ".txt":
        changed = _in_text(path, text, fixes)
    else:
        changed = _in_json(path, text, fixes)
    expected = changed.encode("utf-8")
    before = spec_module.load(path, root)
    path.write_bytes(expected)
    try:
        after = spec_module.load(path, root)
        problem = _differs(before, after, fixes)
        if path.read_bytes() != expected:
            problem = "it reads back different"
    except SpecError as exc:
        problem = str(exc)
    if problem:
        path.write_bytes(original)
        raise SpecError(f"{path} was not fixed, and is as it was: {problem}")


def _differs(before: spec_module.Spec, after: spec_module.Spec, fixes: Mapping[int, Texts]) -> str:
    """Why [after] is not [before] with exactly [fixes] made; empty when it is."""
    if (before.root, before.about) != (after.root, after.about) or len(before.mutations) != len(
        after.mutations
    ):
        return "it reads back as a different spec"
    for index, (was, now) in enumerate(zip(before.mutations, after.mutations, strict=True)):
        old, new = fixes.get(index, (was.old, was.new))
        if now != dataclasses.replace(was, old=old, new=new):
            return f'mutation "{was.name}" reads back other than it was written'
    return ""


def _in_json(path: pathlib.Path, text: str, fixes: Mapping[int, Texts]) -> str:
    """[text], a JSON spec, with the "old" and "new" strings of the fixed mutations replaced."""
    places = _json_texts(path, text)
    pieces = []
    done = 0
    for (index, key), (start, end) in sorted(places.items(), key=lambda item: item[1]):
        if index not in fixes:
            continue
        value = fixes[index][0 if key == "old" else 1]
        pieces += [text[done:start], json.dumps(value, ensure_ascii=False)]
        done = end
    return "".join([*pieces, text[done:]])


def _json_texts(path: pathlib.Path, text: str) -> dict[tuple[int, str], tuple[int, int]]:
    """Where each mutation's "old" and "new" strings stand in [text], quotes included.

    Keyed by the mutation's position and the field.  Only the fields of the
    objects in the top-level "mutations" list are counted.
    """
    decoder = json.JSONDecoder()
    places: dict[tuple[int, str], tuple[int, int]] = {}
    stack: list[str] = []  # "{" or "[" for each open container
    keys: list[str | None] = []  # the key each open container is the value of
    key: str | None = None
    index = -1
    at = 1 if text.startswith("\ufeff") else 0
    while at < len(text):
        char = text[at]
        if char in "{[":
            stack.append(char)
            keys.append(key)
            if char == "{" and len(stack) == 3 and keys[1] == "mutations":
                index += 1
            key = None
            at += 1
        elif char in "}]":
            stack.pop()
            keys.pop()
            key = None
            at += 1
        elif char == '"':
            value, end = json.decoder.scanstring(text, at + 1)
            rest = text[end:].lstrip()
            if rest.startswith(":"):
                key = value
            else:
                if len(stack) == 3 and keys[1] == "mutations" and key in ("old", "new"):
                    places[(index, key)] = (at, end)
                key = None
            at = end
        elif char.isspace() or char in ",:":
            at += 1
        else:
            # A number, true, false or null.
            _, at = decoder.raw_decode(text, at)
            key = None
    return places


def _in_text(path: pathlib.Path, text: str, fixes: Mapping[int, Texts]) -> str:
    """[text], a plain-text spec, with the old and new blocks of the fixed mutations replaced."""
    newline = "\r\n" if "\r\n" in text else "\n"
    for old, new in fixes.values():
        for value in (old, new):
            lines = value.split("\n")
            if any(line.rstrip() in ("--- old", "--- new", "--- end") for line in lines) or any(
                len(line.splitlines()) > 1 for line in lines
            ):
                raise SpecError(
                    f"{path} was not fixed: a text spec cannot hold the new text, "
                    "which has a marker line or a line break of another kind"
                )
    out: list[str] = []
    index = -1
    stage = "fields"
    for line in text.splitlines(keepends=True):
        marker = line.rstrip()
        if stage in ("old", "new"):
            if marker == ("--- new" if stage == "old" else "--- end"):
                if index in fixes:
                    value = fixes[index][0 if stage == "old" else 1]
                    out += [part + newline for part in value.split("\n")]
                stage = "new" if stage == "old" else "fields"
                out.append(line)
            elif index not in fixes:
                out.append(line)
            continue
        if marker.strip().startswith("==="):
            index += 1
        elif marker.strip() == "--- old":
            stage = "old"
        out.append(line)
    return "".join(out)
