"""Finding where a mutation's "old" text went, when the code around it moved.

A mutation goes stale when its "old" text is no longer in its file.  Often
the code is still there, moved or re-indented or with a name changed beside
it.  The closest match in the file, line by line, is offered as the
mutation's new "old" text, with its "new" text changed the same way, but only
when the match is close, when no other place matches about as well, and when
the text the mutation changes is itself still there.  An offer is unproved
until it runs.
"""

from __future__ import annotations

import collections
import difflib
from dataclasses import dataclass

THRESHOLD = 0.85
"""How alike the closest match must be to be offered, as difflib's ratio.

Measured on seeitfail's own history: of 18 lines that only moved (the same
words, re-indented, re-wrapped or with one name changed), the lowest scored
0.869.  Code that is gone often leaves a look-alike behind, such as one of a
list of similar calls, which can score as high as a real move; the rival
check and running the offered mutation are what catch those."""

MARGIN = 0.02
"""Two places whose ratios are this close match about as well: neither is offered.

Measured with the threshold: in the history, the right place led the next one
by at least 0.02 in every move but three, and those three had a twin line
beside them."""


@dataclass(frozen=True)
class Offer:
    """The mutation as it would fit the code now."""

    old: str
    new: str
    line: int
    """The line the new "old" text starts on, counting from 1."""
    alike: float
    """How alike the old and new "old" texts are, from 0 to 1."""


@dataclass(frozen=True)
class _Place:
    first: int
    last: int
    """The lines the match is on, first to last, counting from 0."""
    text: str
    """The match: the part of a window of lines that the old text stands for."""
    alike: float


def offer(text: str, old: str, new: str) -> Offer | str:
    """Where [old] went in [text], and [new] changed to fit it; or why nothing is offered.

    [text] is the file's content now, in which [old] is not found.  The
    reason is an empty string when nothing in the file comes close.
    """
    text = text.replace("\r\n", "\n")
    old = old.replace("\r\n", "\n")
    new = new.replace("\r\n", "\n")
    best, rival = _closest(text, old)
    if best is None or best.alike < THRESHOLD:
        return ""
    if rival is not None and rival.alike >= best.alike - MARGIN:
        return (
            f"lines {best.first + 1} and {rival.first + 1} match it about as well, "
            "so neither is offered"
        )
    count = text.count(best.text)
    if count != 1:
        return f"the closest match, line {best.first + 1}, appears {count} times in the file"
    moved = _moved(old, new, best.text)
    if moved is None:
        return (
            f"the closest match, line {best.first + 1}, has changed in the text this "
            "mutation changes"
        )
    if moved == best.text:
        return ""
    start = text.index(best.text)
    return Offer(best.text, moved, text[:start].count("\n") + 1, best.alike)


def _closest(text: str, old: str) -> tuple[_Place | None, _Place | None]:
    """The best match for [old] among the windows of [text]'s lines, and the best
    one elsewhere, on lines that do not overlap it."""
    lines = text.split("\n")
    size = old.count("\n") + 1
    spare = 1 + size // 3
    places: list[_Place] = []
    wanted = collections.Counter(old)
    for width in range(max(1, size - spare), size + spare + 1):
        for first in range(len(lines) - width + 1):
            window = "\n".join(lines[first : first + width])
            # Skip a window that cannot come close, cheaply: no part of it
            # matches more characters than it shares with [old].
            shared = sum((collections.Counter(window) & wanted).values())
            if 2 * shared / (len(old) + shared or 1) < THRESHOLD - MARGIN:
                continue
            start, end = _trimmed(old, window)
            trimmed = window[start:end]
            alike = difflib.SequenceMatcher(None, old, trimmed, autojunk=False).ratio()
            top = first + window.count("\n", 0, start)
            places.append(_Place(top, top + trimmed.count("\n"), trimmed, alike))
    if not places:
        return None, None
    best = max(places, key=lambda place: (place.alike, -place.first))
    others = [p for p in places if p.last < best.first or p.first > best.last]
    return best, max(others, key=lambda place: place.alike, default=None)


def _trimmed(old: str, window: str) -> tuple[int, int]:
    """Where the part of [window] that [old] stands for starts and ends.

    An old text often starts or ends inside a line.  Where its first or last
    character is found in the window, the window is cut there; where it is
    not, the window's line is kept whole.
    """
    blocks = [
        block
        for block in difflib.SequenceMatcher(
            None, old, window, autojunk=False
        ).get_matching_blocks()
        if block.size
    ]
    if not blocks:
        return 0, len(window)
    first, last = blocks[0], blocks[-1]
    start = first.b if first.a == 0 else 0
    # An old text that starts with indentation takes the line's whole
    # indentation, not the part of it that happens to match.
    line = window.rfind("\n", 0, start) + 1
    if old[:1].isspace() and window[line:start].isspace():
        start = line
    end = last.b + last.size if last.a + last.size == len(old) else len(window)
    return start, end


def _moved(old: str, new: str, now: str) -> str | None:
    """[new] changed the way [old] changed into [now]; None when that cannot be told.

    The mutation changes one stretch of [old]: what lies between the start
    and end that [old] and [new] share.  That stretch is replaced in [now],
    so the edges of the stretch must still be there, unchanged; whatever
    changed outside it is kept, and whatever changed inside it is replaced
    anyway.
    """
    prefix = 0
    while prefix < min(len(old), len(new)) and old[prefix] == new[prefix]:
        prefix += 1
    suffix = 0
    while (
        suffix < min(len(old), len(new)) - prefix
        and old[len(old) - 1 - suffix] == new[len(new) - 1 - suffix]
    ):
        suffix += 1
    begin, end = prefix, len(old) - suffix
    blocks = difflib.SequenceMatcher(None, old, now, autojunk=False).get_matching_blocks()

    def before(position: int) -> int | None:
        # Where in [now] the character before [position] of [old] ends.
        if position == 0:
            return 0
        for block in blocks:
            if block.a < position <= block.a + block.size:
                return block.b + position - block.a
        return None

    def after(position: int) -> int | None:
        # Where in [now] the character at [position] of [old] starts.
        if position == len(old):
            return len(now)
        for block in blocks:
            if block.a <= position < block.a + block.size:
                return block.b + position - block.a
        return None

    start, stop = before(begin), after(end)
    if start is None or stop is None or stop < start or (begin == end and start != stop):
        return None
    return now[:start] + new[begin : len(new) - suffix] + now[stop:]
