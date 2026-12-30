"""The small edits that break a line of code, in any language seeitfail knows a test runner for.

There is no parser here.  A line is read with its comments and strings
blanked out, and each edit takes away one thing the line does, the way a
person would by hand to see whether a test notices: a guard, a branch, one
side of an ``and``, the value it returns, the exact limit it checks.  An edit
is written to leave the code valid as far as its lines can tell; where it does
not, the compiler or the run says so, and it proves nothing.
"""

from __future__ import annotations

import ast
import dataclasses
import itertools
import pathlib
import re
import warnings
from collections.abc import Collection, Iterator
from dataclasses import dataclass

# How telling an edit is when no test notices it, the most telling first: a
# branch or a guard that can go; a returned value that can be another; a branch
# that can always be taken; a comparison that can give the opposite answer; one
# side of an "and" or an "or" that can go; a true that can be false; and a limit
# no test tries.  Last comes an edit that the compiler will most likely refuse.
BRANCH, VALUE, ALWAYS, COMPARISON, CLAUSE, TRUTH, LIMIT, REFUSED = range(8)

# How far a guard's exit may stand from its condition for the two to be shown together.
_NEAR = 5
# How much of one side of an "and" names the edit that takes it away.
_MOST_NAMED = 60


@dataclass(frozen=True)
class Break:
    """One edit: the lines from [first] to [last], counted from 0, become [new]."""

    first: int
    last: int
    new: str
    weight: int
    what: str
    """What the edit does, such as ``> becomes >=``."""
    means: str
    """What it says about the tests when none of them fails."""
    shown: tuple[int, int]
    """The first and last line a reader needs to see: a condition with what it decides."""
    span: tuple[int, int]
    """Where on line [first] the code it is about starts and ends."""
    settles: frozenset[int] = frozenset()
    """The lines of which no other edit is worth a run when this one is missed."""


@dataclass(frozen=True)
class _Language:
    """What has to be known about a language to break a line of it."""

    non_code: re.Pattern[str]
    """Its comments, as the group ``comment``, and its strings, as the group ``string``."""
    condition: str = "("
    """What an ``if``'s condition stands in or ends at: brackets, the block's ``{`` or a ``:``."""
    exits: str = "return|throw|continue"
    nothing: str = ""
    """What stands in for any returned value; empty where that depends on its type."""
    returns: str = ""
    """The type a function's header says it returns, as the pattern's one group."""
    absent: str = "null"
    """What a type that may be left empty holds then."""
    truth: tuple[str, str] = ("false", "true")
    uses_all: bool = False
    """Whether a variable nothing uses is an error, so that an edit has to go on using it."""
    learns: bool = False
    """Whether the compiler learns from a condition what a variable holds where it is true or
    false, so that a condition made always true or never has to go on asking it."""
    refuses: bool = False
    """Whether it refuses the code that relies on what a condition gone would have told it."""
    joins: tuple[str, ...] = ("&&", "||")
    """What joins two conditions.  Where a word does not, ``or`` is a name, as in ``a.or(b)``."""


_SLASHES = r"//[^\n]*|/\*.*?(?:\*/|\Z)"
_DOUBLE = r'"(?:\\.|[^"\\\n])*"?'
_SINGLE = r"'(?:\\.|[^'\\\n])*'?"
_TRIPLE = r'"""(?:\\.|[^\\])*?(?:"""|\Z)'
_TRIPLE_SINGLE = r"'''(?:\\.|[^\\])*?(?:'''|\Z)"
# One character in quotes.  A lone quote is code where this is used: a Rust lifetime has one.
_CHARACTER = r"'(?:\\[^\n][^'\n]*|[^'\\\n])'"
_HEREDOC = r"<<[<~-]?(?P<q>['\"]?)(?P<end>[A-Z_]\w*)(?P=q)[^\n]*\n.*?(?:\n\s*(?P=end)\b|\Z)"
# A template string may hold code that holds a template string; one inside another is read.
_TEMPLATE = r"`(?:\\.|\$\{(?:[^`{}]|`(?:\\.|[^`\\])*`|\{[^`{}]*\})*\}|[^`\\])*(?:`|\Z)"
# A slash starts a pattern, not a division, where a value may start.
_JS_PATTERN = (
    r"(?:(?<=[(,=:\[!&|?{};])|(?<=[(,=:\[!&|?{};] )|(?<=return )|^[ \t]*)"
    r"/(?![*/>])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\[\n])+/"
)


def _non_code(comment: str, *strings: str) -> re.Pattern[str]:
    return re.compile(f"(?P<comment>{comment})|(?P<string>{'|'.join(strings)})", re.M | re.S)


_PYTHON = _Language(
    _non_code(r"#[^\n]*", _TRIPLE, _TRIPLE_SINGLE, _DOUBLE, _SINGLE),
    condition=":",
    exits="return|raise|continue",
    nothing="None",
    truth=("False", "True"),
    joins=("and", "or"),
)
_RUBY = _Language(
    _non_code(r"#[^\n]*|^=begin\b.*?^=end\b", _HEREDOC, _DOUBLE, _SINGLE),
    condition="",
    exits="return|raise|next",
    nothing="nil",
    joins=("&&", "||", "and", "or"),
)
_JAVASCRIPT = _Language(
    _non_code(_SLASHES, _TEMPLATE, _DOUBLE, _SINGLE, _JS_PATTERN), nothing="null"
)
_PHP = _Language(
    _non_code(rf"{_SLASHES}|#(?!\[)[^\n]*", _HEREDOC, _DOUBLE, _SINGLE),
    nothing="null",
    joins=("&&", "||", "and", "or"),
)
# int refund(int amount) {   and   fun refund(amount: Int): Int {
_TYPE_BEFORE, _TYPE_AFTER = r"(\S+)\s+\w+\s*\(", r"\)\s*:\s*([^{=]+?)\s*\{$"
_ARROW = r"->\s*([^{]+?)\s*\{$"
_GO = _Language(
    _non_code(_SLASHES, r"`[^`]*(?:`|\Z)", _DOUBLE, _CHARACTER),
    condition="{",
    exits="return|continue|panic",
    returns=r"\bfunc\b.*\)\s*(\([^()]*\)|[^\s(){}][^(){}]*?)\s*\{$",
    uses_all=True,
)
_RUST = _Language(
    _non_code(
        _SLASHES, r'\bb?r(?P<hashes>#*)".*?"(?P=hashes)', r'"(?:\\.|[^"\\])*(?:"|\Z)', _CHARACTER
    ),
    condition="{",
    exits="return|continue|panic!",
    returns=_ARROW,
)
_SWIFT = _Language(
    _non_code(_SLASHES, _TRIPLE, _DOUBLE), condition="{", returns=_ARROW, absent="nil"
)
_DART = _Language(
    _non_code(
        _SLASHES, r"\br'[^'\n]*'", r'\br"[^"\n]*"', _TRIPLE, _TRIPLE_SINGLE, _DOUBLE, _SINGLE
    ),
    returns=_TYPE_BEFORE,
    learns=True,
    refuses=True,
)
_C_SHARP = _Language(
    _non_code(_SLASHES, r'@"(?:""|[^"])*"', _TRIPLE, _DOUBLE, _CHARACTER),
    returns=_TYPE_BEFORE,
    learns=True,
)
_JAVA = _Language(
    _non_code(_SLASHES, _TRIPLE, _DOUBLE, _CHARACTER), returns=_TYPE_BEFORE, learns=True
)
_KOTLIN = dataclasses.replace(_JAVA, returns=_TYPE_AFTER, refuses=True)
# C had no true or false of its own before C23.
_C = _Language(_non_code(_SLASHES, _DOUBLE, _CHARACTER), truth=("0", "1"), returns=_TYPE_BEFORE)

_LANGUAGES = {
    suffix: language
    for suffixes, language in (
        (".py .pyw", _PYTHON),
        (".rb", _RUBY),
        (".js .mjs .cjs .jsx .ts .mts .cts .tsx", _JAVASCRIPT),
        (".php", _PHP),
        (".go", _GO),
        (".rs", _RUST),
        (".swift", _SWIFT),
        (".dart", _DART),
        (".cs", _C_SHARP),
        (".java", _JAVA),
        (".kt .kts", _KOTLIN),
        (".c .h .cc .cpp .cxx .hh .hpp", _C),
    )
    for suffix in suffixes.split()
}

_TOKEN = re.compile(
    r'[A-Za-z]{0,2}"+|[A-Za-z_$][\w$]*|\d[\w.]*'
    r"|<=>|===|!==|<<=|>>=|&&=|\|\|=|\?\?=|==|!=|<=|>=|=>|->|<-|<<|>>|&&|\|\||\?\?|\?\.|::|:=|=~|!~"
    r"|\S"
)
_TURNED = {
    "==": "!=",
    "!=": "==",
    "===": "!==",
    "!==": "===",
    "<": ">=",
    ">=": "<",
    ">": "<=",
    "<=": ">",
    # Python's alone: _tokens leaves these words out of other languages.
    "is": "is not",
    "is not": "is",
    "in": "not in",
    "not in": "in",
}
_MOVED = {"<": "<=", "<=": "<", ">": ">=", ">=": ">"}
_AND, _OR = ("and", "&&"), ("or", "||")
_JOINS = (*_AND, *_OR)
_TRUTH = {"True": "False", "False": "True", "true": "false", "false": "true"}
# What an expression starts after and ends before, on its own level of brackets.
_STOP = "\0"
_EDGE = re.compile(
    rf"{_STOP}|=|:=|=>|->|[,;:?]|return|raise|throw|yield|if|elif|elsif|elseif|unless|else|while|until|for"
    r"|guard|then|do|lambda|case|when"
)
# What makes the word after it a name: a member's, or that of a function being defined.
_NAMES = (".", "?.", "::", "def", "fn", "func", "fun", "function")
# What cannot come after a comparison: a type's bracket stands before it, as in "Array< T > = x".
_AFTER_TYPE = ("=", "{", "}", ")", "]", ",", ";", ">", "extends", "implements", "where", "for")
# What an operator at the start of a line may stand before; a "> (" there ends a type.
_OPERAND = re.compile(r'[\w$"]')
# What the bars of a Rust closure or a Ruby block stand after, on their line or the one above.
_CLOSURE = re.compile(r"(?:^|[(\[{,;=]|=>|&&|\|\||\b(?:return|move|do))\s*$")
# What a block that gives a value starts with, so that the "{" after it opens no branch.
_GIVES = ("unsafe", "const", "match", "loop", "async", "func", "do", "try")
# What starts the declaration of a type in TypeScript, and what goes on with it on a later line.
_TYPE = re.compile(
    r"\s*(?:export\s+)?(?:declare\s+)?(?:type\s+[\w$]+\s*(?:[=<]|$)|interface\s+[\w$]|declare\b)"
)
_TYPED = re.compile(r"\.[cm]?tsx?$", re.I)
_TYPE_GOES_ON = re.compile(r"\s*[>|&=?:)\]}]")

# Lines whose edits say nothing about the tests: what the code asserts of
# itself, a preprocessor's line or an attribute, the header of a class, whose
# ``<`` may name its parent, and what runs only as a script or for a type
# checker.
_LEFT_ALONE = re.compile(
    r"\s*(?:(?:debug_)?assert\w*\b|#|(?:\w+\s+)*?(?:class|interface|struct)\s+\w"
    r"|if\s+(?:__name__\b|(?:\w+\.)?TYPE_CHECKING\b|\(dart\.library\.))"
)
_DECORATOR = re.compile(r"\s*@")
# What the tools that write code put at its top, so that nobody edits it by hand.
_GENERATED = re.compile(r"@generated\b|(?i:\bgenerated\b[^\n]*\bdo not (?:edit|modify)\b)")
# What opens a block that runs only sometimes, so an exit in it is a guard's.
_SOMETIMES = re.compile(
    r"(?:\}\s*)?(?:if|elif|elsif|elseif|else|unless|case|when|default|except|catch|rescue)\b"
)
_OTHERWISE = re.compile(r"(?:\}\s*)?(?:elif|elsif|elseif|else)\b")
# What opens a block inside a function, rather than the function itself.
_INSIDE = re.compile(
    rf"{_SOMETIMES.pattern}|(?:for|foreach|while|do|loop|switch|match|select|try|finally|using"
    r"|lock|synchronized|unsafe|guard)\b"
)
# What stands in for a returned value of a type, by the type's name.
_BY_TYPE = (
    (re.compile(r"(?i:bool(?:ean)?)"), ("false", "true")),
    (re.compile(r"f\d+|Double|Float"), ("0.0",)),
    (
        re.compile(
            r"(?i:u?int\d*|long|short|byte)|[iu](?:\d+|size)|float\d*|double|decimal|Integer|rune|num"
            r"|size_t"
        ),
        ("0",),
    ),
    (re.compile(r"[sS]tring|std::string"), ('""',)),
    (re.compile(r".*\?"), ("null",)),
    (re.compile(r"error|any|(?:\*|\[\]|map\[|func\b|interface\b).*"), ("nil",)),
)


def reads(path: str) -> bool:
    """Whether the file at [path] is in a language this module can break."""
    return pathlib.PurePosixPath(path).suffix.lower() in _LANGUAGES


def blanked(path: str, text: str) -> str:
    """[text], from the file at [path], with only its code left, each character where it was."""
    return _code(text, _LANGUAGES[pathlib.PurePosixPath(path).suffix.lower()])


def generated(path: str, text: str) -> bool:
    """Whether a program wrote the file at [path], as its name or its first lines say."""
    head = "\n".join(text.split("\n", 20)[:20])
    return path.endswith(".min.js") or _GENERATED.search(head) is not None


def find(path: str, text: str, lines: Collection[int]) -> list[Break]:
    """The edits that break [lines], counted from 0, of the file at [path], which holds [text]."""
    language = _LANGUAGES[pathlib.PurePosixPath(path).suffix.lower()]
    code = _code(text, language).split("\n")
    types = _type_lines(code) if _TYPED.search(path) else frozenset()
    strings = _string_lines(text, language)
    source = _Source(text.split("\n"), code, language, frozenset(lines), types, strings)
    found: list[Break] = []
    for number in sorted(lines):
        if number < len(code) and code[number].strip():
            found += source.breaks(number)
    return found


def _type_lines(code: list[str]) -> frozenset[int]:
    """The lines of TypeScript's ``type``, ``interface`` and ``declare`` declarations."""
    found: set[int] = set()
    number = 0
    while number < len(code):
        if not _TYPE.match(code[number]):
            number += 1
            continue
        indent, depth = _indent(code[number]), 0
        first = number
        while number < len(code):
            line = code[number]
            goes_on = depth > 0 or _indent(line) > indent or _TYPE_GOES_ON.match(line)
            if number > first and line.strip() and not goes_on:
                break
            found.add(number)
            depth += len(re.findall(r"[(\[{]", line)) - len(re.findall(r"[)\]}]", line))
            number += 1
            if depth <= 0 and line.rstrip().endswith(";"):
                break
    return frozenset(found)


def parses(path: str, text: str) -> bool:
    """False when [text] cannot be the content of the file at [path].

    Only Python's own parser is at hand, so any other file is taken to parse.
    """
    if _LANGUAGES.get(pathlib.PurePosixPath(path).suffix.lower()) is not _PYTHON:
        return True
    with warnings.catch_warnings():
        # Such as "is" with a literal, which a comparison turned round can write.
        warnings.simplefilter("ignore")
        try:
            # A byte order mark, which some editors on Windows write, is no code.
            ast.parse(text.removeprefix("\ufeff"), path)
        except (SyntaxError, ValueError):
            return False
    return True


def _string_lines(text: str, language: _Language) -> frozenset[int]:
    """The lines of [text] that start inside a string over several lines."""
    found: set[int] = set()
    line = at = 0
    for match in language.non_code.finditer(text):
        line, at = line + text.count("\n", at, match.start()), match.start()
        if match.lastgroup != "comment":
            found.update(range(line + 1, line + 1 + match[0].count("\n")))
    return frozenset(found)


def _code(text: str, language: _Language) -> str:
    """[text] with its comments blanked out and its strings made of quotes only.

    Every character left is where it was, so what is found in the code can be
    changed in the text.
    """

    def blank(match: re.Match[str]) -> str:
        text = match[0].lstrip(" \t")
        beside = match[0][: len(match[0]) - len(text)]
        return beside + re.sub(r"[^\n]", " " if match.lastgroup == "comment" else '"', text)

    return language.non_code.sub(blank, text)


@dataclass(frozen=True)
class _Token:
    text: str
    start: int
    end: int
    depth: int
    """How many brackets are open around it, of those on its line."""


def _tokens(code: str, language: _Language, above: str = "") -> list[_Token]:
    """The words, operators and brackets of a line of [code], with the line [above] it.

    A ``<`` or ``>`` with no space beside it is a type's bracket, not a
    comparison, and is left out; so is one with nothing on a side to compare.
    So is what ``in`` and ``is`` mean outside Python.  ``not in`` and
    ``is not`` are one word each.  An expression stops at the ``in`` of a
    ``for`` and at what a Rust closure takes.
    """
    tokens: list[_Token] = []
    depth = 0
    looping = 0
    for match in _TOKEN.finditer(code):
        text = match[0]
        if text in (")", "]", "}"):
            depth -= 1
        beside = (code[: match.start()][-1:] or " ") + (code[match.end() :][:1] or " ")
        if text in ("<", ">", "&&", "||", "?") and beside.strip():
            continue
        if text == "===" and language is _RUBY:
            continue  # what a case asks, which has no opposite
        before = tokens[-1] if tokens else None
        if text == "->" and language in (_PHP, _C):
            text = "."  # a member's there, not what a function gives
        if before and before.text in _NAMES and text != "operator" and re.match(r"[A-Za-z_]", text):
            text = "x"
        if looping and (text == "in" or (text == "of" and language is _JAVASCRIPT)):
            looping -= 1
            text = _STOP
        elif text in ("in", "is") and language is not _PYTHON:
            continue
        looping += text == "for"
        if before and before.text == "operator":
            continue  # C++ names a function so
        if before and (before.text, text) in (("not", "in"), ("is", "not")):
            tokens[-1] = _Token(f"{before.text} {text}", before.start, match.end(), before.depth)
        else:
            tokens.append(_Token(text, match.start(), match.end(), depth))
        if text in ("(", "[", "{"):
            depth += 1
    if language in (_RUST, _RUBY):
        tokens = _closures(tokens, code, above)
    return [token for at, token in enumerate(tokens) if not _is_bracket(tokens, at)]


def _is_bracket(tokens: list[_Token], at: int) -> bool:
    """Whether the ``<`` or ``>`` at [at] is a type's bracket, by what stands beside it."""
    if tokens[at].text not in ("<", ">"):
        return False
    after = tokens[at + 1].text if at + 1 < len(tokens) else ""
    if at == 0:
        return after in _AFTER_TYPE or not _OPERAND.match(after)
    return after in _AFTER_TYPE


def _closures(tokens: list[_Token], code: str, above: str) -> list[_Token]:
    """[tokens] of a line of Rust or Ruby, with an edge in place of the bar that ends what a
    closure or a block takes, and of the two bars of one that takes nothing."""
    result = list(tokens)
    opened = None
    for at, token in enumerate(tokens):
        if token.text not in ("|", "||"):
            continue
        before = code[: token.start].rstrip() or above.rstrip()
        if token.text == "|" and opened == token.depth:
            result[at] = dataclasses.replace(token, text=_STOP)
            opened = None
        elif opened is None and _CLOSURE.search(before):
            if token.text == "||":
                result[at] = dataclasses.replace(token, text=_STOP)
            else:
                opened = token.depth
    return result


@dataclass(frozen=True)
class _Condition:
    """A condition that starts and ends on one line."""

    start: int
    end: int
    decides: str
    """What it decides: a "block", a "loop", a "choice" of two values, or what a "filter" keeps."""
    turned: bool = False
    """Whether that happens when it is false, as after Ruby's ``unless`` or Swift's ``guard``."""


@dataclass(frozen=True)
class _Source:
    """A file's lines as they are, and as code: comments blank, strings made of quotes."""

    raw: list[str]
    code: list[str]
    language: _Language
    changed: frozenset[int]
    types: frozenset[int] = frozenset()
    """The lines that only declare a type: no run of the code reads them."""
    strings: frozenset[int] = frozenset()
    """The lines that start inside a string: how far they are indented says nothing."""

    def _read(self, number: int) -> list[_Token]:
        """The tokens of line [number]."""
        above = next((self.code[n] for n in range(number - 1, -1, -1) if self.code[n].strip()), "")
        return _tokens(self.code[number], self.language, above)

    def breaks(self, number: int) -> Iterator[Break]:
        """Every edit of line [number]."""
        code = self.code[number]
        if number in self.types or _LEFT_ALONE.match(code):
            return
        if self.language is not _RUBY and _DECORATOR.match(code):
            return
        tokens = self._read(number)
        if not tokens:
            return  # nothing but a type's bracket
        conditions = self._conditions(number, tokens)
        for condition in conditions:
            yield from self._decided(number, condition)
        yield from self._exit(number, tokens)
        # What an edit above already turns both ways needs no turning of its own.
        covered = [(condition.start, condition.end) for condition in conditions]
        for start, end, breaks in self._sides(number, tokens):
            covered.append((start, end))
            yield from breaks
        value = self._boolean_return(number, tokens)
        if value:
            covered.append(value)
        loops = tokens[0].text in ("for", "while")  # one turned round may never end
        for token in tokens:
            inside = any(start <= token.start < end for start, end in covered)
            if token.text in _TURNED and not inside and not loops:
                turned = _TURNED[token.text]
                means = "no test fails when this comparison gives the opposite answer"
                yield self._replaced(number, token, turned, COMPARISON, means)
            if token.text in _TRUTH and (token.start, token.end) not in covered:
                other = _TRUTH[token.text]
                means = f"no test fails when this is {other}"
                yield self._replaced(number, token, other, TRUTH, means)
            if token.text in _MOVED:
                means = "no test tries the value exactly at this limit"
                yield self._replaced(number, token, _MOVED[token.text], LIMIT, means)

    def _replaced(self, number: int, token: _Token, new: str, weight: int, means: str) -> Break:
        line = self.raw[number]
        text = line[: token.start] + new + line[token.end :]
        what = f"{token.text} becomes {new}"
        return _on_line(number, text, weight, what, means, (token.start, token.end))

    # What a condition decides, made never to happen, and always.

    def _conditions(self, number: int, tokens: list[_Token]) -> list[_Condition]:
        """The conditions that start and end on line [number]."""
        words = ["if", "elif", "elsif", "elseif", "while"]
        words += ["unless"] if self.language is _RUBY else []
        words += ["guard"] if self.language is _SWIFT else []
        found = []
        for at, token in enumerate(tokens):
            if token.text in words:
                condition = self._after_word(number, tokens, at)
            elif token.text == "?":
                condition = _before_choice(tokens, at, self.code[number])
            else:
                continue
            if condition:
                found.append(condition)
        condition = self._before_choice_below(number, tokens)
        return [*found, condition] if condition else found

    def _before_choice_below(self, number: int, tokens: list[_Token]) -> _Condition | None:
        """The condition that ends line [number], when the ``?`` that asks it starts the next."""
        if self._next_word(number) != "?" or min(token.depth for token in tokens) < 0:
            return None
        if self.code[number].rstrip().endswith(">"):
            return None  # it ends in a type, whose commas look like the edge of a value
        depth = tokens[-1].depth
        first = len(tokens)
        while first and not _is_edge(tokens[first - 1], depth):
            first -= 1
        if first == len(tokens) or any(token.text == "extends" for token in tokens[first:]):
            return None
        above = next((self.code[n] for n in range(number - 1, -1, -1) if self.code[n].strip()), "")
        if first == 0 and not re.search(r"(?:[=(,:{\[;?]|=>|\breturn)\s*$", above):
            return None  # it goes on from the line above
        return _Condition(tokens[first].start, len(self.code[number].rstrip()), "choice")

    def _after_word(self, number: int, tokens: list[_Token], at: int) -> _Condition | None:
        """The condition after the ``if`` or the like at [at], when it ends on line [number]."""
        word, depth = tokens[at].text, tokens[at].depth
        heads = all(token.text in ("}", "else") for token in tokens[:at])
        rest = tokens[at + 1 :]
        ends = self.language.condition
        stops = {
            "(": (")",),
            "{": ("{", "else", "=>"),
            ":": (":", "else", "for", "if"),
            "": ("then", ";"),
        }[ends]
        if ends == "(":
            if not rest or rest[0].text != "(":
                return None
            rest = rest[1:]
        stop = next(
            (
                index
                for index, token in enumerate(rest)
                if token.depth < depth or (token.depth == depth and token.text in stops)
            ),
            None,
        )
        after = rest[stop].text if stop is not None else ""
        # Up to where it stops, not to its last token: the end of a type is none.
        code = self.code[number]
        end = len(code[: rest[stop].start if stop is not None else len(code)].rstrip())
        if stop is None:
            # Ruby's ends with its line.  Python's may, inside brackets opened above it.
            opened = sum(t.text in ("(", "[", "{") for t in rest)
            if ends not in (":", "") or opened > sum(t.text in (")", "]", "}") for t in rest):
                return None
            stop = len(rest)
            after = self._next_word(number)
            if after in self.language.joins:
                return None
        inner = rest[:stop]
        if ends == "{":
            # Go may set a variable first.  Rust and Swift may take a value
            # apart instead, which is never simply true.
            for index, token in enumerate(inner):
                if token.text == ";" and token.depth == depth:
                    inner = inner[index + 1 :]
                    break
            apart = ("let", "var", "case", ",", *_GIVES)
            if any(token.depth == depth and token.text in apart for token in inner):
                return None
        if self.language is _DART and any(token.text == "case" for token in inner):
            return None  # it takes a value apart
        if not inner or (word == "while" and len(inner) == 1 and inner[0].text in _TRUTH):
            return None
        decides = "block"
        if word == "while":
            decides = "loop"
        elif ends == ":" and after != ":":
            decides = "choice" if after == "else" else "filter"
        elif ends in ("(", "{") and not heads:
            decides = "choice"
        return _Condition(inner[0].start, end, decides, word in ("unless", "guard"))

    def _next_word(self, number: int) -> str:
        """The first word or sign of the next line of code below line [number]."""
        for line in self.code[number + 1 :]:
            found = _TOKEN.search(line)
            if found:
                return found[0]
        return ""

    def _decided(self, number: int, condition: _Condition) -> Iterator[Break]:
        """What [condition] decides made never to happen, then always, the more telling first."""
        body = chain = number
        if condition.decides in ("block", "loop"):
            body, chain = self._block(number)
        within = frozenset(range(number, body + 1))
        otherwise = frozenset({number, *range(body + 1, chain + 1)})
        if condition.decides == "loop":
            # Only never: a loop that never ends proves nothing.
            yield self._forced(number, condition, condition.turned, BRANCH, within)
        elif condition.decides == "filter":
            yield self._forced(number, condition, True, BRANCH, otherwise)
            yield self._forced(number, condition, False, ALWAYS, within)
        else:
            yield self._forced(number, condition, condition.turned, BRANCH, within)
            # With another branch to take, never taking that one is as telling.
            other = condition.decides == "choice" or chain > body
            weight = BRANCH if other else ALWAYS
            yield self._forced(number, condition, not condition.turned, weight, otherwise)

    def _forced(
        self, number: int, condition: _Condition, truth: bool, weight: int, settles: frozenset[int]
    ) -> Break:
        """Line [number] with [condition] made always true, or never."""
        line = self.raw[number]
        text = line[condition.start : condition.end]
        inner = _tokens(self.code[number][condition.start : condition.end], self.language)
        new = self.language.truth[truth]
        # Python's "=" inside a condition names an argument; elsewhere it sets a variable.
        sets = (":=",) if self.language is _PYTHON else ("=", ":=")
        keeps = self.language.uses_all or (self.language.learns and _learnt(text))
        # Java refuses the body of a loop that plainly never runs.
        keeps = keeps or (condition.decides == "loop" and self.language is _JAVA)
        if keeps or any(token.text in sets for token in inner):
            new = self._held(text, inner, truth)
        if self.language.refuses and _unlearnt(text, truth):
            weight = REFUSED
        said = "always" if truth else "never"
        return dataclasses.replace(
            _on_line(
                number,
                line[: condition.start] + new + line[condition.end :],
                weight,
                f"the condition is {said} true",
                f"no test fails when this condition is {said} true",
                (condition.start, condition.end),
            ),
            shown=(number, self._glimpse(number)),
            settles=settles,
        )

    def _held(self, text: str, tokens: list[_Token], truth: bool) -> str:
        """[text], made always true or never, still using and setting what it did."""
        joiner = (_OR if truth else _AND)[self.language is not _PYTHON]
        loose = (*_JOINS, "=", ":=", "?")
        if any(token.depth == 0 and token.text in loose for token in tokens):
            text = f"({text})"
        return f"{text} {joiner} {self.language.truth[truth]}"

    def _glimpse(self, number: int) -> int:
        """The last line to show with a condition on line [number]: the first of its block."""
        body, _ = self._block(number)
        for below in range(number + 1, body + 1):
            if self.code[below].strip() not in ("", "{"):
                end = self._statement_end(below)
                return end if end - number <= _NEAR else below
        return number

    # A guard's exit removed, and a returned value replaced.

    def _exit(self, number: int, tokens: list[_Token]) -> Iterator[Break]:
        """The exit on line [number] removed when it is a guard's, or else its value replaced."""
        exits = rf"(?:{self.language.exits})(?![\w$!])"
        word = re.compile(exits).match(self.code[number], tokens[0].start)
        if not word or (self.language is _RUBY and self._conditions(number, tokens)):
            return
        last = self._statement_end(number)
        indent = self.raw[number][: tokens[0].start]
        opens, closes = self._header(number)
        if opens < number and _SOMETIMES.match(self.code[opens].strip()):
            alone = all(self.code[n].strip() in ("", "{") for n in range(closes + 1, number))
            if alone and opens in self.changed and self._heads(opens):
                return  # the same as its condition never being true, which is tried
            empty = ""
            if self.language is _PYTHON:
                empty = f"{indent}pass"
            elif self.language.condition == "(" and self.code[closes].rstrip()[-1] not in "{:":
                empty = f"{indent}{{}}"  # the only statement of an if with no block
            shown = opens if number - opens <= _NEAR else number
            yield Break(
                number,
                last,
                empty,
                BRANCH,
                f"the {word[0]} is gone",
                f"no test fails when this {word[0]} is gone",
                (shown, last),
                word.span(),
                frozenset(range(opens if alone else number, last + 1)),
            )
        elif word[0] == "return" and (last == number or not self.language.uses_all):
            ending = ";" if self.code[last].rstrip().endswith(";") else ""
            for value in self._values(number, tokens):
                yield Break(
                    number,
                    last,
                    f"{indent}return {value}{ending}",
                    VALUE,
                    f"returns {value}",
                    f"no test fails when this returns {value}",
                    (number, last),
                    word.span(),
                    frozenset(range(number, last + 1)),
                )

    def _heads(self, number: int) -> bool:
        """Whether line [number] opens a block with a condition that ends on that line."""
        conditions = self._conditions(number, self._read(number))
        return any(condition.decides == "block" for condition in conditions)

    def _values(self, number: int, tokens: list[_Token]) -> list[str]:
        """What the ``return`` of [tokens], on line [number], can return instead, if anything."""
        value = [token for token in tokens[1:] if token.text != ";"]
        if not value:
            return []
        if self._boolean_return(number, tokens):
            return self._others(
                self.raw[number][value[0].start : value[-1].end], self.language.truth
            )
        first, last = value[0].text, value[-1].text
        if len(value) == 1 and first.endswith('"'):
            # A string, prefix and all: an empty one becomes another, any other an empty one.
            return ['""' if first.count('"') > 2 else '"x"']
        if last[0].isdigit() and (len(value) == 1 or (len(value) == 2 and first == "-")):
            zero, one = ("0.0", "1.0") if "." in last else ("0", "1")
            return [zero if re.search(r"[1-9]", last) else one]
        # A condition or a truth value has edits of its own, which say more.
        if first in _TRUTH or any(token.text in ("if", "?") for token in value):
            return []
        if self._statement_end(number) > number and self._next_word(number) in ("?", "if"):
            return []
        nothing = self.language.nothing
        if nothing:
            return [nothing] if first != nothing else []
        return self._by_type(number, value)

    def _by_type(self, number: int, value: list[_Token]) -> list[str]:
        """What to return in place of [value] where the function's header says its type.

        Go may return several values: the first that can be another is.
        """
        declared = self._declared(number)
        depth = value[0].depth
        commas = [token for token in value if token.text == "," and token.depth == depth]
        types = declared.strip("()").split(",") if declared.startswith("(") else [declared]
        if len(types) != len(commas) + 1:
            return []
        starts = [value[0].start, *(comma.end for comma in commas)]
        ends = [*(comma.start for comma in commas), value[-1].end]
        parts = [self.raw[number][a:b].strip() for a, b in zip(starts, ends, strict=True)]
        for index, words in enumerate(type_.split() for type_ in types):
            for pattern, others in _BY_TYPE:
                # A result may have a name before its type.
                if words and pattern.fullmatch(words[-1]) and parts[index] not in others:
                    before, after = parts[:index], parts[index + 1 :]
                    return [
                        ", ".join([*before, other, *after])
                        for other in self._others(parts[index], others)
                    ]
        return []

    def _others(self, text: str, others: tuple[str, ...]) -> list[str]:
        """[others], to return in place of [text]; written to go on using it where it must."""
        others = tuple(self.language.absent if other == "null" else other for other in others)
        if not self.language.uses_all:
            return list(others)
        if not re.fullmatch(r"[\w.]+", text):
            text = f"({text})"
        kept = {"false": f"{text} && false", "true": f"{text} || true", "0": f"0 * {text}"}
        return [kept.get(other, other) for other in others]

    def _declared(self, number: int) -> str:
        """The type that the function around line [number] says it returns, or an empty string."""
        opens, closes = self._header(number)
        while opens < number:
            header = " ".join(line.strip() for line in self.code[opens : closes + 1]).strip()
            if not _INSIDE.match(header):
                found = re.search(self.language.returns, header) if self.language.returns else None
                return found[1] if found else ""
            number = opens
            opens, closes = self._header(number)
        return ""

    def _boolean_return(self, number: int, tokens: list[_Token]) -> tuple[int, int] | None:
        """Where the value of a ``return`` that gives true or false stands, as in ``return a == b``.

        None for any other line, and for a ``true`` on its own.
        """
        value = [token for token in tokens[1:] if token.text != ";"]
        if tokens[0].text != "return" or len(value) < 2:
            return None
        top = [token.text for token in value if token.depth == tokens[0].depth]
        if any(text in ("?", "if", "lambda", ",", "=>", "{") for text in top):
            return None
        if self._statement_end(number) > number and self._next_word(number) in ("?", "if"):
            return None  # a choice, whose condition this is
        # Where any value can stand for true, "a or b" may give back either.
        strict = not self.language.nothing and any(text in self.language.joins for text in top)
        if strict or top[0] in ("not", "!") or any(text in _TURNED for text in top):
            return value[0].start, value[-1].end
        return None

    # The sides of an "and" or an "or", each gone in turn.

    def _sides(self, number: int, tokens: list[_Token]) -> Iterator[tuple[int, int, list[Break]]]:
        """Each expression ``and`` or ``or`` joins on line [number]: where it starts and ends, and
        the edits that take one side of it away."""
        if self.language.condition == "{" and any(token.text == "let" for token in tokens[1:]):
            return  # Rust takes a value apart in one side, and the others may use what it holds
        done: set[int] = set()
        for at, token in enumerate(tokens):
            if at in done or token.text not in self.language.joins:
                continue
            first, last = self._reach(tokens, at, -1), self._reach(tokens, at, 1)
            joins = [
                index
                for index in range(first, last + 1)
                if tokens[index].depth == token.depth and tokens[index].text in self.language.joins
            ]
            done.update(joins)
            breaks = []
            for index, (one, other) in enumerate(itertools.pairwise([first - 1, *joins, last + 1])):
                before = tokens[joins[index - 1]] if index else None
                after = tokens[joins[index]] if index < len(joins) else None
                if other > one + 1:  # a line may start or end with the word itself
                    start = before.end if before else tokens[one + 1].start
                    end = tokens[other].start if other < len(tokens) else len(self.code[number])
                    breaks += self._without(number, start, end, before, after)
            yield tokens[first].start, tokens[last].end, breaks

    def _without(
        self, number: int, start: int, end: int, before: _Token | None, after: _Token | None
    ) -> Iterator[Break]:
        """Line [number] without what stands from [start] to [end], and without the ``and`` or
        ``or`` that ties it closest: the one [before] it, or the one [after]."""
        line, code = self.raw[number], self.code[number]
        end = start + len(code[start:end].rstrip())
        start = end - len(code[start:end].lstrip())
        text = line[start:end]
        if any(code[start:end].count(a) != code[start:end].count(b) for a, b in ("()", "[]", "{}")):
            return  # it goes on over other lines
        if self.language is _JAVASCRIPT and text.startswith("<") and not text.endswith(">"):
            return  # an element, whose attributes look like settings of a variable
        # An "and" ties closer than an "or".
        tie = (
            after
            if before is None or (after and before.text in _OR and after.text in _AND)
            else before
        )
        assert tie is not None
        if self.language.uses_all:
            held = self._held(text, _tokens(code[start:end], self.language), tie.text in _AND)
            new = f"{line[:start]}({held}){line[end:]}"
        elif tie is after:
            new = line[:start] + line[tie.end :].lstrip()
        else:
            new = line[: tie.start].rstrip() + line[end:]
            if not line[: tie.start].strip():
                new = line[: tie.start] + line[end:].lstrip()
        weight = CLAUSE
        rest = f"{line[:start]} {line[end:]}"
        if self.language.learns and any(
            re.search(rf"(?<![.\w]){re.escape(name)}\b", rest) for name in _learnt(text)
        ):
            weight = REFUSED
        side = " ".join(text.split())
        what = f"without {side if len(side) <= _MOST_NAMED else side[: _MOST_NAMED - 3] + '...'}"
        yield _on_line(number, new, weight, what, f"no test fails without `{side}`", (start, end))

    def _reach(self, tokens: list[_Token], at: int, step: int) -> int:
        """The last token of the expression around [at], going left or right from it."""
        depth = tokens[at].depth
        block = "{" if self.language.condition == "{" else ""
        found = at
        while 0 <= found + step < len(tokens):
            token = tokens[found + step]
            if _is_edge(token, depth) or (token.depth == depth and token.text == block):
                break
            found += step
        return found

    # Blocks and statements, read from their indentation and brackets.

    def _statement_end(self, first: int) -> int:
        """The last line of the statement that starts on line [first]."""
        indent = _indent(self.code[first])
        depth = 0
        last = first
        for number in range(first, len(self.code)):
            line = self.code[number]
            if not line.strip():
                continue
            nested = number in self.strings or _indent(line) > indent
            if number > first and depth <= 0 and not nested:
                break
            depth += len(re.findall(r"[(\[{]", line)) - len(re.findall(r"[)\]}]", line))
            last = number
        return last

    def _block(self, number: int) -> tuple[int, int]:
        """The last line of the block line [number] opens, and of the branches that follow it."""
        indent = _indent(self.code[number])
        body = chain = number
        otherwise = False
        for below in range(number + 1, len(self.code)):
            line = self.code[below]
            if not line.strip():
                continue
            depth = indent + 1 if below in self.strings else _indent(line)
            if depth == indent and _OTHERWISE.match(line.strip()):
                otherwise = True
            elif depth < indent or (depth == indent and line.strip()[0] not in "{})]"):
                break
            elif depth == indent:
                continue
            chain = below
            if not otherwise:
                body = below
        return body, chain

    def _header(self, number: int) -> tuple[int, int]:
        """The first and last line of what opens the block that line [number] is in.

        The nearest line above that is indented less.  When it only closes a
        header written over several lines, or is a brace on a line of its own,
        the header starts at the nearest line above it that is indented as
        little.  A line in no block is its own.
        """
        indent = _indent(self.code[number])
        closes = None
        for above in range(number - 1, -1, -1):
            line = self.code[above]
            if not line.strip() or above in self.strings or _indent(line) >= indent:
                continue
            closes = above if closes is None else closes
            text = line.strip()
            if text[0] in ")]" or text == "{" or (text[0] == "}" and not _SOMETIMES.match(text)):
                indent = _indent(line) + 1
                continue
            return above, closes
        return number, number


def _on_line(
    number: int, new: str, weight: int, what: str, means: str, span: tuple[int, int]
) -> Break:
    """An edit that makes line [number] read [new], and touches nothing else."""
    return Break(number, number, new.rstrip(), weight, what, means, (number, number), span)


# A question whose answer tells a compiler what a variable holds: what it asks about, or the name
# it gives the answer.
_ASKED = re.compile(
    r"(?<![.\w])(\w+) (?:[!=]= null|(?=!?is!? |instanceof ))|\bnull [!=]= (\w+)"
    r"|\b(?:is|instanceof) [\w.<>?]+ (\w+)"
)


def _learnt(text: str) -> set[str]:
    """The variables that [text], a condition, tells a compiler about."""
    return {name for found in _ASKED.findall(text) for name in found if name}


def _unlearnt(text: str, truth: bool) -> bool:
    """Whether [text], made [truth], tells nothing any more to the code that relies on it.

    Made always true it says no longer that a value is of a type, and made
    never true no longer that the code after a guard has one.
    """
    if truth:
        return re.search(r"(?<![.\w])\w+ (?:!= null|is )", text) is not None
    return re.search(r"(?<![.\w])\w+ (?:== null|is! |!is )", text) is not None


def _before_choice(tokens: list[_Token], at: int, code: str) -> _Condition | None:
    """The condition before the ``?`` at [at], when its two values are on the line too.

    None for a choice between two types, as in TypeScript's ``A extends B ? C : D``.
    """
    depth = tokens[at].depth
    first = at
    while first and not _is_edge(tokens[first - 1], depth):
        first -= 1
    if first == at or not any(t.text == ":" and t.depth == depth for t in tokens[at + 1 :]):
        return None
    if any(token.text == "extends" for token in tokens[first:at]):
        return None
    return _Condition(tokens[first].start, len(code[: tokens[at].start].rstrip()), "choice")


def _is_edge(token: _Token, depth: int) -> bool:
    """Whether an expression [depth] brackets deep ends at [token]."""
    return token.depth < depth or (token.depth == depth and bool(_EDGE.fullmatch(token.text)))


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())
