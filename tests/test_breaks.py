"""The edits that break a line of code: which ones each line gets, in each language."""

from __future__ import annotations

import pytest

from seeitfail import breaks


def edits(name: str, text: str, *lines: int) -> dict[str, str]:
    """Each edit of [lines] of [text], counted from 1 (every line without any): what, and new."""
    wanted = {line - 1 for line in lines} or set(range(text.count("\n") + 1))
    return {item.what: item.new.strip() for item in breaks.find(name, text, wanted)}


def of_line(name: str, line: str) -> dict[str, str]:
    """Each edit of [line], alone in a file."""
    return edits(name, line)


GUARD = """\
def refund(amount, paid):
    if amount > paid:
        raise RefundError("more than was paid")
    return amount
"""


def test_a_guard_can_go_and_can_always_fire():
    assert edits("a.py", GUARD, 2) == {
        "the condition is never true": "if False:",
        "the condition is always true": "if True:",
        "> becomes >=": "if amount >= paid:",
    }
    # Its exit is the same edit as its condition, so it is not tried twice.
    assert edits("a.py", GUARD, 2, 3) == edits("a.py", GUARD, 2)


def test_a_guard_whose_condition_did_not_change_loses_its_exit():
    (item,) = breaks.find("a.py", GUARD, {2})
    assert (item.what, item.new) == ("the raise is gone", "        pass")
    # Its condition is shown with it, and settled with it.
    assert item.shown == (1, 2)
    assert item.settles == {1, 2}


def test_what_a_condition_decides_is_shown_with_it():
    long = GUARD.replace('("more than was paid")', '(\n            "more than was paid"\n        )')
    assert breaks.find("a.py", long, {1})[0].shown == (1, 4)
    longer = GUARD.replace('("more than was paid")', "(" + "\n            x," * 9 + "\n        )")
    assert breaks.find("a.py", longer, {1})[0].shown == (1, 2)


def test_a_condition_far_above_an_exit_is_not_shown_with_it():
    text = "if a:\n" + "    b()\n" * 9 + "    raise X\n"
    (gone,) = breaks.find("a.py", text, {10})
    assert gone.shown == (10, 10)


def test_an_exit_after_other_statements_is_an_edit_of_its_own():
    text = "for x in y:\n    if x in seen:\n        count += 1\n        continue\n    use(x)\n"
    found = breaks.find("a.py", text, set(range(5)))
    (gone,) = [item for item in found if item.what == "the continue is gone"]
    assert (gone.first, gone.new, gone.settles) == (3, "        pass", {3})


def test_an_exit_over_several_lines_goes_whole():
    text = (
        "try:\n    go()\nexcept OSError as exc:\n"
        '    raise RefundError(\n        "no refund"\n    ) from exc\nmore()\n'
    )
    (item,) = breaks.find("a.py", text, {3})
    assert (item.first, item.last, item.new) == (3, 5, "    pass")


def test_a_condition_over_several_lines_is_known_by_its_exit():
    text = "def f():\n    if (\n        a\n        and b\n    ):\n        return 1\n    return 2\n"
    found = {item.what: item for item in breaks.find("a.py", text, set(range(7)))}
    assert found["the return is gone"].shown == (1, 5)
    assert found["without b"].new == ""
    assert "the condition is never true" not in found


@pytest.mark.parametrize(
    ("name", "line", "never", "always"),
    [
        ("a.js", "if (!ok) {", "if (false) {", "if (true) {"),
        ("a.js", "} else if (a > b) {", "} else if (false) {", "} else if (true) {"),
        ("a.go", "if !ok {", "if !ok && false {", "if !ok || true {"),
        (
            "a.go",
            "if v, ok := seen[k]; ok || late {",
            "if v, ok := seen[k]; (ok || late) && false {",
            "if v, ok := seen[k]; (ok || late) || true {",
        ),
        ("a.rs", "if amount > paid {", "if false {", "if true {"),
        ("a.rs", "[d] if d > 3 && ok => {", "[d] if false => {", "[d] if true => {"),
        ("a.swift", "if amount > paid {", "if false {", "if true {"),
        ("a.kt", "if (amount in 1..3) {", "if (false) {", "if (true) {"),
        ("a.java", "if (amount > paid) {", "if (false) {", "if (true) {"),
        ("a.c", "if (amount > paid) {", "if (0) {", "if (1) {"),
        ("a.php", "} elseif ($amount > $paid) {", "} elseif (false) {", "} elseif (true) {"),
        ("a.rb", "if amount > paid", "if false", "if true"),
        ("a.py", "elif (m := match(x)):", "elif (m := match(x)) and False:", None),
        ("a.js", "if ((m = match(x))) {", "if ((m = match(x)) && false) {", None),
        ("a.py", "elif same(a, strict=True):", "elif False:", None),
        # The end of a type is the condition's as well.
        ("a.cc", "if (this == Keys<T>) {", "if (0) {", "if (1) {"),
        # What a compiler learns from a condition, it goes on learning.
        (
            "a.dart",
            "if (x is Keys<T>) {",
            "if (x is Keys<T> && false) {",
            "if (x is Keys<T> || true) {",
        ),
        ("a.kt", "if (x == null) {", "if (x == null && false) {", "if (x == null || true) {"),
        (
            "a.java",
            "if (x instanceof Key k && k.a()) {",
            "if ((x instanceof Key k && k.a()) && false) {",
            "if ((x instanceof Key k && k.a()) || true) {",
        ),
        ("a.java", "while (a < b) {", "while (a < b && false) {", None),
    ],
)
def test_a_condition_is_made_never_true_and_always_true(name, line, never, always):
    found = of_line(name, line)
    assert found["the condition is never true"] == never
    if always:
        assert found["the condition is always true"] == always


def test_what_happens_unless_a_condition_holds_is_turned_the_other_way():
    # Ruby's unless and Swift's guard act when the condition is false, so the
    # telling edit, the guard gone, makes it always true.
    ruby = breaks.find("a.rb", 'raise RefundError, "approval" unless approved', {0})
    assert [(item.weight, item.new) for item in ruby] == [
        (breaks.BRANCH, 'raise RefundError, "approval" unless true'),
        (breaks.ALWAYS, 'raise RefundError, "approval" unless false'),
    ]
    swift = breaks.find("a.swift", "guard approved else {", {0})
    assert [(item.weight, item.new) for item in swift] == [
        (breaks.BRANCH, "guard true else {"),
        (breaks.ALWAYS, "guard false else {"),
    ]


@pytest.mark.parametrize(
    ("name", "line"),
    [
        ("a.rs", "if let Some(x) = y {"),
        ("a.swift", "guard let user = current, amount > 3 else {"),
        ("a.py", "while True:"),
        ("a.js", "while (true) {"),
        ("a.py", "if foo(a,"),
        ("a.js", "if (a &&"),
        ("a.js", "const x = { if: a(b) };"),
        ("a.rs", "if unsafe { (*shared).is_unique() } {"),
        ("a.rs", "let base = if length == unsafe { self.capacity() } {"),
        ("a.rs", "let mut guard = DropGuard {"),
        ("a.ts", "type A<T> = T extends B ? C : D;"),
        ("a.ts", "  [k in keyof T]: undefined extends T[k] ? never : k;"),
        ("a.dart", "    if (dart.library.js_interop) 'web.dart';"),
        ("a.dart", "if (x case Known(:final label) when label == y) {"),
    ],
)
def test_what_is_no_plain_condition_is_not_made_one(name, line):
    assert not [what for what in of_line(name, line) if what.startswith("the condition")]


def test_a_loop_is_only_made_never_to_run():
    # One that never ends proves nothing, so its comparison is not turned round either.
    assert of_line("a.py", "while at < size:") == {
        "the condition is never true": "while False:",
        "< becomes <=": "while at <= size:",
    }
    assert of_line("a.js", "for (let i = 0; i < n; i++) {") == {
        "< becomes <=": "for (let i = 0; i <= n; i++) {"
    }


@pytest.mark.parametrize(
    ("name", "line", "never", "always"),
    [
        ("a.py", "c = a if b else d", "c = a if False else d", "c = a if True else d"),
        ("a.js", "return b ? a : d;", "return false ? a : d;", "return true ? a : d;"),
        (
            "a.kt",
            "val c = if (b) a else d",
            "val c = if (false) a else d",
            "val c = if (true) a else d",
        ),
        (
            "a.rs",
            "let c = if b { a } else { d };",
            "let c = if false { a } else { d };",
            "let c = if true { a } else { d };",
        ),
    ],
)
def test_a_choice_of_two_values_takes_each_in_turn(name, line, never, always):
    found = breaks.find(name, line, {0})
    assert [(item.weight, item.new) for item in found] == [
        (breaks.BRANCH, never),
        (breaks.BRANCH, always),
    ]


@pytest.mark.parametrize(
    ("name", "text", "line", "never"),
    [
        ("a.dart", "  return a > 3\n      ? b\n      : c;\n", 1, "return false"),
        ("a.ts", "const x =\n  a && f(b)\n    ? b\n    : c;\n", 2, "false"),
        ("a.js", "f(a, b > 3\n  ? b\n  : c);\n", 1, "f(a, false"),
    ],
)
def test_a_choice_whose_question_mark_starts_a_line_takes_each_value(name, text, line, never):
    found = edits(name, text, line)
    assert found["the condition is never true"] == never
    assert "the condition is always true" in found
    # What it decides between is returned, not the condition.
    assert not [what for what in found if what.startswith("returns")]


def test_half_a_condition_before_a_question_mark_is_none():
    assert "the condition is never true" not in edits("a.js", "x = a &&\n  b\n  ? c\n  : d;\n", 2)
    assert "the condition is never true" not in edits("a.js", "x = f(a,\n  b)\n  ? c\n  : d;\n", 2)
    assert edits("a.ts", "function f(): A extends B\n    ? C\n    : D {\n", 1) == {}
    assert edits("a.dart", "x = a is Map<B, C>\n    ? d\n    : e;\n", 1) == {}
    assert "returns False" in edits("a.py", "def f():\n    return a == b\n\n\nif x:\n    y()\n", 2)


@pytest.mark.parametrize(
    ("name", "line", "last"),
    [
        ("a.dart", "if (x == null) return a;", ["the condition is never true"]),
        ("a.kt", "if (x !is Key) return a", ["the condition is never true"]),
        ("a.dart", "if (x is Key) {", ["the condition is always true"]),
        (
            "a.dart",
            "if (x != null && x.a) {",
            ["the condition is always true", "without x != null"],
        ),
        ("a.java", "if (x instanceof Key k && k.a) {", ["without x instanceof Key k"]),
        ("a.java", "if (x == null || y) {", []),
        # A member teaches nothing, and JavaScript has no compiler to refuse it.
        ("a.dart", "if (x.a != null && x.a.b) {", []),
        ("a.js", "if (x != null && x.a) {", []),
    ],
)
def test_an_edit_the_compiler_will_most_likely_refuse_comes_last(name, line, last):
    found = breaks.find(name, line, {0})
    assert [item.what for item in found if item.weight == breaks.REFUSED] == last


def test_a_choice_over_several_lines_is_known_by_the_line_below_its_condition():
    split = "cost = (\n    low\n    if member\n    else full\n)\n"
    found = breaks.find("a.py", split, {2})
    assert [(item.weight, item.new.strip()) for item in found] == [
        (breaks.BRANCH, "if False"),
        (breaks.BRANCH, "if True"),
    ]
    # Half of a condition is none.
    assert edits("a.py", split.replace("    else", "    and late\n    else"), 3) == {}


def test_a_filter_is_taken_away_first():
    found = breaks.find("a.py", "big = [x for x in xs if x.size]", {0})
    assert [(item.weight, item.new) for item in found] == [
        (breaks.BRANCH, "big = [x for x in xs if True]"),
        (breaks.ALWAYS, "big = [x for x in xs if False]"),
    ]


def test_a_question_mark_that_makes_no_choice_is_left_alone():
    assert of_line("a.ts", "function f(a?: string, b = a?.length ?? 3) {") == {}
    assert of_line("a.cs", "int? x = y?.Size;") == {}


@pytest.mark.parametrize(
    ("name", "line", "expected"),
    [
        ("a.py", "x = a and b", {"without a": "x = b", "without b": "x = a"}),
        ("a.py", "x = name or 'nobody'", {"without name": "x = 'nobody'"}),
        ("a.py", "use(a and b(c, d), e)", {"without a": "use(b(c, d), e)"}),
        # An "and" ties closer than an "or", on either side of it.
        ("a.py", "x = a or b and c", {"without b": "x = a or c", "without a": "x = b and c"}),
        ("a.py", "x = a and b or c", {"without b": "x = a or c", "without c": "x = a and b"}),
        ("a.js", "const x = a && b;", {"without a": "const x = b;", "without b": "const x = a;"}),
        ("a.js", "<p>{big && <b>x</b>}</p>", {"without <b>x</b>": "<p>{big}</p>"}),
        ("a.go", "x := a && b", {"without a": "x := (a || true) && b"}),
        ("a.go", "x := a || b", {"without b": "x := a || (b && false)"}),
        # A line that starts or ends with the word loses the side it holds.
        ("a.py", "        and b):", {"without b": "):"}),
        ("a.js", "    a &&", {"without a": ""}),
        # A member is no part to cut at.
        ("a.php", "$x = $this->a && $b;", {"without $this->a": "$x = $b;"}),
        ("a.c", "x = p->a && b;", {"without p->a": "x = b;"}),
        ("a.py", "for x in a or b:", {"without a": "for x in b:"}),
        ("a.js", "for (const x of a || b) {", {"without b": "for (const x of a) {"}),
    ],
)
def test_each_side_of_an_and_or_an_or_goes_in_turn(name, line, expected):
    found = of_line(name, line)
    assert expected.items() <= found.items(), found


def test_a_side_that_goes_on_over_the_next_line_is_left_alone():
    assert of_line("a.js", "const x = a && b(") == {"without a": "const x = b("}


def test_an_element_whose_attributes_look_like_settings_stays():
    assert set(of_line("a.jsx", '{big && <b id="x">y</b>}')) == {"without big"}


def test_a_side_that_takes_a_value_apart_stays_and_so_do_those_beside_it():
    assert "without a" not in of_line("a.rs", "if a && let Some(b) = c && d {")
    assert of_line("a.rs", "    && let Some(b) = c") == {}
    assert "without a" in of_line("a.rs", "let x = a && b;")


def test_the_word_of_a_case_is_no_part_of_its_first_side():
    assert "without a > 1" in of_line("a.go", "case a > 1 && b:")


def test_a_rust_closure_is_no_or():
    assert of_line("a.rs", "let x = y.or_else(|| None).map(move || 3);") == {}
    # Nor is one on a line of its own, though an "or" may start a line too.
    assert edits("a.rs", "x.get(\n    || y(),\n)\n", 2) == {}
    assert "without y()" in edits("a.rs", "let z = x\n    || y();\n", 2)


@pytest.mark.parametrize(
    ("name", "line", "expected"),
    [
        ("a.rs", "x.retain(|a, b| a > 1 && b);", "x.retain(|a, b| b);"),
        ("a.rs", "x.any(|| a > 1 && b);", "x.any(|| b);"),
        ("a.rb", "x.any? { |a, b| a > 1 && b }", "x.any? { |a, b| b }"),
    ],
)
def test_what_a_closure_takes_is_no_part_of_its_first_side(name, line, expected):
    assert of_line(name, line)["without a > 1"] == expected


@pytest.mark.parametrize(
    ("name", "line"),
    [
        ("a.rs", "let mine = self.wanted.or(theirs);"),
        ("a.rs", "    .or(theirs)"),
        ("a.rs", "pub fn or(self, other: Self) -> Self {"),
        ("a.ts", "this.and = this.and.bind(this);"),
        ("a.jsx", "    this or that, here and there"),
        ("a.rb", "User.where(a).or(User.where(b))"),
    ],
)
def test_a_name_is_no_word_that_joins_two_conditions(name, line):
    assert of_line(name, line) == {}


def test_a_member_named_like_a_keyword_ends_no_expression():
    assert "without 1 + a.then" in of_line("a.js", "const x = 1 + a.then && b;")


@pytest.mark.parametrize(
    ("name", "line", "expected"),
    [
        ("a.py", "return total(x)", ["return None"]),
        ("a.py", "return None", []),
        ("a.py", "return", []),
        ("a.py", "return 0", ["return 1"]),
        ("a.py", "return -1", ["return 0"]),
        ("a.py", "return 2.5", ["return 0.0"]),
        ("a.py", 'return ""', ['return "x"']),
        ("a.py", 'return f"{x} left"', ['return ""']),
        ("a.py", "return a == b", ["return False", "return True"]),
        ("a.py", "return not a", ["return False", "return True"]),
        ("a.py", "return 0  # none", ["return 1"]),
        ("a.js", "return;", []),
        ("a.js", "return 0;", ["return 1;"]),
        ("a.js", "return total(x);", ["return null;"]),
        ("a.js", "return a === b;", ["return false;", "return true;"]),
        ("a.java", "return a && b;", ["return false;", "return true;"]),
        ("a.rb", "return total", ["return nil"]),
    ],
)
def test_a_returned_value_is_replaced(name, line, expected):
    found = breaks.find(name, line, {0})
    assert [item.new for item in found if item.weight == breaks.VALUE] == expected


@pytest.mark.parametrize(
    ("name", "header", "expected"),
    [
        ("a.go", "func Fee(a int) int {", ["0 * x.y"]),
        ("a.go", "func Name() string {", ['""']),
        ("a.go", "func (r *Repo) Find(id int) *Item {", ["nil"]),
        ("a.go", "func Known(id int) bool {", ["x.y && false", "x.y || true"]),
        ("a.go", "func Item() Item {", []),
        ("a.java", "public static int fee(int a) {", ["0;"]),
        ("a.kt", "fun name(id: Int): String {", ['""']),
        ("a.kt", "fun name(id: Int): String? {", ["null"]),
        ("a.swift", "func name(id: Int) -> String? {", ["nil"]),
        ("a.dart", "bool known(int id) {", ["false;", "true;"]),
        ("a.cs", "private double Rate(int a) {", ["0;"]),
        ("a.c", "int fee(int a) {", ["0;"]),
        ("a.java", "public Item item(int a) {", []),
    ],
)
def test_a_returned_value_is_replaced_by_its_declared_type(name, header, expected):
    ending = ";" if expected and expected[0].endswith(";") else ""
    text = f"{header}\n    for {{\n        return x.y{ending}\n    }}\n}}\n"
    found = [item.new.strip() for item in breaks.find(name, text, {2})]
    assert found == [f"return {value}" for value in expected]


def test_the_first_of_several_returned_values_is_replaced():
    text = "func Refund(a int) (kept int, err error) {\n\treturn a - 1, nil\n}\n"
    assert edits("a.go", text, 2) == {"returns 0 * (a - 1), nil": "return 0 * (a - 1), nil"}


def test_a_comparison_outside_a_condition_gives_the_opposite_answer():
    assert of_line("a.py", "late = days > 30") == {
        "> becomes <=": "late = days <= 30",
        "> becomes >=": "late = days >= 30",
    }
    assert of_line("a.py", "same = a is not b") == {"is not becomes is": "same = a is b"}
    assert of_line("a.py", "new = a not in b") == {"not in becomes in": "new = a in b"}
    # In a condition, or where it is what a function returns, both answers are tried already.
    assert "> becomes <=" not in of_line("a.py", "if days > 30:")
    assert of_line("a.py", "return a == b") == {
        "returns False": "return False",
        "returns True": "return True",
    }


def test_true_and_false_change_places():
    assert of_line("a.py", "def f(strict=True):") == {"True becomes False": "def f(strict=False):"}
    assert of_line("a.dart", "bool late = false;") == {"false becomes true": "bool late = true;"}


@pytest.mark.parametrize(
    ("name", "line"),
    [
        ("a.py", "# if a > b: return True"),
        ("a.py", 'x = "a > b and True"'),
        ("a.py", "from a import (b, c)"),
        ("a.py", "names = [x for x in xs]"),
        ("a.py", "assert a > b and c"),
        ("a.py", "@dataclass(frozen=True)"),
        ("a.py", 'if __name__ == "__main__":'),
        ("a.py", "if typing.TYPE_CHECKING:"),
        ("a.js", "// a > b && c"),
        ("a.js", 'const x = `a > ${b ? `c > ${d}` : "e"} && f`;'),
        ("a.js", "const re = /[\"'`] < a && b/;"),
        ("a.js", 'import { a } from "b";'),
        ("a.ts", "const m: Map<string, Array<number>> = new Map();"),
        ("a.ts", "const f = (a: number) => a;"),
        ("a.js", 'const x = "a" in b;'),
        ("a.kt", "val x = amount in 1..3"),
        ("a.go", 'x := `a > "b`'),
        ("a.go", "x := <-ch"),
        ("a.rs", 'let c = \'"\'; let d: &\'a str = r#"a > "b"#;'),
        ("a.rs", "#[cfg(all(a, not(b == c)))]"),
        ("a.c", "#if A == 1 && B > 2"),
        ("a.cc", "bool operator==(const T& a, const T& b);"),
        ("a.cs", 'var x = @"a ""b"" > c";'),
        ("a.rb", "class Refund < Base"),
        ("a.java", "/* a > b */ private List<List<String>> x;"),
        ("a.tsx", "      >"),
        ("a.ts", "> extends Base<A> {"),
        ("a.ts", "> = Params<A>"),
        ("a.rs", "    > {"),
        ("a.ts", "const x: Array< number > = [];"),
        ("a.rb", "Refund === x"),
    ],
)
def test_what_is_no_code_and_what_only_looks_like_a_comparison_is_left_alone(name, line):
    assert of_line(name, line) == {}


def test_a_string_or_a_comment_over_several_lines_is_left_alone():
    assert edits("a.py", '"""One.\n\nif a > b: True\n"""\nx = 1\n') == {}
    assert edits("a.js", "/*\n a > b\n*/\nx();\n") == {}
    assert edits("a.rb", "x = <<~EOT\n  a if b > c\nEOT\ny\n") == {}


def test_an_operator_that_starts_a_line_is_a_comparison():
    assert "> becomes >=" in of_line("a.py", "    > limit")
    assert "> becomes >=" in of_line("a.rs", "    > 3")


def test_what_only_declares_a_type_is_left_alone():
    # Nothing in it is there when the tests run.
    text = (
        "export type Known<\n  A,\n> = A extends B\n  ? { strict: true }\n  : false;\n"
        "interface C {\n  late: false;\n}\n"
        "const late = days > 30;\n"
    )
    assert {item.first for item in breaks.find("a.ts", text, set(range(9)))} == {8}
    bare = "type A = true\n\nconst late = true\n"
    assert {item.first for item in breaks.find("a.mts", bare, {0, 1, 2})} == {2}
    # JavaScript has no such declarations.
    assert breaks.find("a.js", "declare(true);\n", {0})


def test_a_pattern_that_starts_a_line_is_no_code():
    text = "return x.match(\n  /^(a)=(\\[[^\\]]+\\]|[^:]+)$/,\n) || b;\nc();\n"
    (value, *_) = breaks.find("a.js", text, {0})
    assert (value.first, value.last) == (0, 2)
    # The end of an element is no start of one.
    assert "the condition is never true" in of_line("a.jsx", "{a ? <A x={y} /> : c}</p>")


def test_a_string_that_is_indented_less_ends_no_statement_and_no_block():
    text = 'if a:\n    x = """\none\n"""\n    raise B("""\ntwo\n""")\nc()\n'
    never, _ = breaks.find("a.py", text, {0})
    assert never.settles == set(range(7))
    (gone,) = breaks.find("a.py", text, {4})
    assert (gone.first, gone.last, gone.shown) == (4, 6, (0, 6))
    template = "function f() {\n  return `\none (\n`;\n}\n"
    (value,) = breaks.find("a.js", template, {1})
    assert (value.last, value.new) == (3, '  return "x";')


def test_only_the_given_lines_are_broken():
    assert edits("a.py", GUARD, 4) == {"returns None": "return None"}
    assert breaks.find("a.py", GUARD, {99}) == []


def test_a_branch_settles_its_block_and_the_other_one_the_rest():
    text = "if a:\n    b = 1\n    c = 2\nelif d:\n    e = 3\nelse:\n    f = 4\ng = 5\n"
    never, always = (item for item in breaks.find("a.py", text, {0}))
    assert (never.weight, never.settles) == (breaks.BRANCH, {0, 1, 2})
    assert (always.weight, always.settles) == (breaks.BRANCH, {0, 3, 4, 5, 6})
    # With no other branch, always taking this one says less.
    alone = breaks.find("a.py", "if a:\n    b = 1\ng = 5\n", {0})
    assert [item.weight for item in alone] == [breaks.BRANCH, breaks.ALWAYS]


def test_braces_on_lines_of_their_own_are_read_as_blocks():
    text = "if (a > b)\n{\n    throw new X();\n}\nelse\n{\n    c();\n}\nd();\n"
    never, always, _ = breaks.find("a.cs", text, {0})
    assert never.shown == (0, 2)
    assert never.settles == {0, 1, 2}
    assert always.settles == {0, 3, 4, 5, 6}
    (gone,) = breaks.find("a.cs", text, {2})
    assert (gone.what, gone.new, gone.shown) == ("the throw is gone", "", (0, 2))


def test_the_only_statement_of_an_if_with_no_block_leaves_an_empty_one():
    text = "if (a > b)\n    return 1;\nc();\n"
    (gone,) = breaks.find("a.js", text, {1})
    assert gone.new == "    {}"


def test_a_python_file_with_a_byte_order_mark_parses():
    assert breaks.parses("refunds.py", "\ufeffx = 1\n")
    assert not breaks.parses("refunds.py", "\ufeffx = \n")


def test_a_file_that_would_no_longer_parse_is_known_for_python_only():
    assert breaks.parses("a.py", "x = 1\n")
    assert not breaks.parses("a.py", "x = = 1\n")
    assert breaks.parses("a.js", "x = = 1\n")


def test_a_long_side_is_cut_in_the_name_of_its_edit_and_nowhere_else():
    side = "a_very_long_name.of_something(with_an_argument, and_another_one) > 3"
    (item,) = [i for i in breaks.find("a.py", f"x = {side} and b", {0}) if "very" in i.what]
    assert item.what == f"without {side[:57]}..."
    assert item.means == f"no test fails without `{side}`"


@pytest.mark.parametrize(
    ("name", "text", "written"),
    [
        ("a.go", "// Code generated by protoc-gen-go. DO NOT EDIT.\n\npackage a\n", True),
        ("a.g.dart", "// GENERATED CODE - DO NOT MODIFY BY HAND\n\npart of 'a.dart';\n", True),
        ("a.ts", "/* @generated by a tool */\n", True),
        ("a.min.js", "a==b\n", True),
        ("a.py", "# The totals are generated below; edit them there.\n", False),
        ("a.py", "x = 1\n" * 30 + "# generated, do not edit\n", False),
    ],
)
def test_code_a_program_wrote_is_known_by_its_first_lines(name, text, written):
    assert breaks.generated(name, text) is written


def test_a_language_it_does_not_know_is_not_read():
    assert breaks.reads("src/a.tsx") and breaks.reads("A.KT")
    assert not breaks.reads("infra/main.tf") and not breaks.reads("Makefile")
