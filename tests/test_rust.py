"""Reading Rust: which tests a file holds, what is there only for them, and what runs them."""

from __future__ import annotations

import pytest

from seeitfail import rust


def paths(text: str) -> list[str]:
    return [test.path for test in rust.tests(text)]


LIB = """\
pub fn refund(amount: u32, paid: u32) -> u32 {
    amount
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn part() {
        assert_eq!(refund(5, 10), 5);
    }
}
"""


def test_a_test_is_named_by_the_modules_around_it():
    text = (
        "#[test]\nfn part() {}\n\n"
        "mod refunds {\n    mod caps {\n        #[test]\n        fn all() {}\n    }\n}\n"
    )

    assert rust.tests(text) == [
        rust.Test(0, 1, "part"),
        rust.Test(5, 6, "refunds::caps::all"),
    ]


@pytest.mark.parametrize(
    "attributes",
    [
        "#[test]",
        "#[tokio::test]",
        '#[tokio::test(flavor = "multi_thread")]',
        "#[rstest]\n#[case(1)]\n#[case(2)]",
        "#[test_case(1; 2)]",
        '#[test]\n#[should_panic(expected = "]")]',
        "#[cfg_attr(not(miri), test)]",
        "#[ignore]\n// Slow.\n#[test]",
    ],
)
def test_every_attribute_that_makes_a_test_is_known(attributes):
    assert paths(f"{attributes}\npub(crate) async fn caps() {{}}\n") == ["caps"]


def test_a_function_that_is_no_test_is_none():
    text = "#[inline]\nfn refund() {}\n\n#[cfg(test)]\nfn paid() {}\n\n// #[test]\nfn say() {}\n"

    assert paths(text) == []


def test_a_property_in_quickcheck_is_a_test():
    text = (
        "quickcheck! {\n    fn caps(a: u32) -> bool {\n        a > 1\n    }\n"
        "    fn part(a: u32) -> bool { true }\n}\n"
    )

    assert rust.tests(text) == [rust.Test(1, 3, "caps"), rust.Test(4, 4, "part")]


def test_a_brace_in_a_string_ends_no_test():
    text = "#[test]\nfn caps() {\n    say(\"}\", '}');\n    HERE\n}\n"

    assert rust.tests(text) == [rust.Test(0, 4, "caps")]


def test_what_is_only_for_tests_is_told_from_the_code():
    lines = LIB.split("\n")

    assert rust.test_lines(LIB) == frozenset(range(lines.index("#[cfg(test)]"), 13))


@pytest.mark.parametrize(
    ("marked", "only"),
    [
        ("#[cfg(test)]\nuse a::B;\n", True),
        ('#[cfg(all(test, feature = "std"))]\nuse a::B;\n', True),
        ("#[cfg(not(test))]\nuse a::B;\n", False),
        ('#[cfg(any(test, feature = "std"))]\nuse a::B;\n', False),
        ("#[cfg(all(unix, not(test)))]\nuse a::B;\n", False),
        ("#[cfg(unix)]\nuse a::B;\n", False),
    ],
)
def test_only_what_is_built_for_tests_alone_belongs_to_them(marked, only):
    assert bool(rust.test_lines(marked)) == only


def _alone(before: str, after: str) -> str:
    """The text without_tests gives for one change from [before] to [after]."""
    old, new = before.split("\n"), after.split("\n")
    first = next(n for n, (a, b) in enumerate(zip(old, new, strict=False)) if a != b)
    last = next(n for n, (a, b) in enumerate(zip(old[::-1], new[::-1], strict=False)) if a != b)
    last = min(last, len(old) - first, len(new) - first)
    span = (first, len(old) - last, first, len(new) - last)
    text, ranges = rust.without_tests(before, after, [span])
    # What it says differs is all that differs.
    back = text.split("\n")
    for i1, i2, j1, j2 in reversed(ranges):
        back[i1:i2] = new[j1:j2]
    assert back == new
    return text


FIXED = LIB.replace("    amount\n", "    amount.min(paid)\n")
CAPPED = "\n    #[test]\n    fn capped() {\n        assert_eq!(refund(15, 10), 10);\n    }\n}\n"


def test_a_change_to_the_code_and_its_tests_is_undone_in_the_code_alone():
    after = FIXED.removesuffix("}\n") + CAPPED

    assert _alone(LIB, after) == after.replace("amount.min(paid)", "amount")


def test_a_change_to_the_tests_alone_leaves_nothing_to_undo():
    after = LIB.removesuffix("}\n") + CAPPED

    assert _alone(LIB, after) == after

    first = len(LIB.split("\n")) - 2
    span = (first, first, first, first + CAPPED.count("\n") - 1)
    assert rust.without_tests(LIB, after, [span]) == (after, ())


def test_code_and_the_first_tests_added_in_one_place_are_told_apart():
    before = "fn a() {}\n"
    after = "fn a() {}\n\nfn b() {}\n\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn t() {}\n}\n"

    text, ranges = rust.without_tests(before, after, [(1, 1, 1, 9)])

    assert text == "fn a() {}\n#[cfg(test)]\nmod tests {\n    #[test]\n    fn t() {}\n}\n"
    assert ranges == ((1, 1, 1, 4),)


def test_code_that_was_removed_goes_back_beside_the_tests_that_stay():
    before = "fn a() {}\nfn b() {}\n#[test]\nfn old() {}\n"
    after = "fn a() {}\n#[test]\nfn new() {}\n"

    text, ranges = rust.without_tests(before, after, [(1, 4, 1, 3)])

    assert text == "fn a() {}\nfn b() {}\n#[test]\nfn new() {}\n"
    assert ranges == ((1, 2, 1, 1),)


def _package(root, manifest: str, *files: str):
    for name in files:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    (root / "Cargo.toml").write_text(manifest, encoding="utf-8")
    return root


@pytest.mark.parametrize(
    ("path", "words", "module"),
    [
        ("src/lib.rs", ["--lib"], ""),
        ("src/main.rs", ["--bins"], ""),
        ("src/refunds.rs", ["--lib", "--bins"], "refunds"),
        ("src/refunds/mod.rs", ["--lib", "--bins"], "refunds"),
        ("src/refunds/caps.rs", ["--lib", "--bins"], "refunds::caps"),
        ("src/bin/shop.rs", ["--bins"], ""),
        ("src/bin/shop/main.rs", ["--bins"], ""),
        ("src/bin/shop/till.rs", ["--bins"], "till"),
        ("tests/refunds.rs", ["--test=refunds"], ""),
        ("tests/all/main.rs", ["--test=all"], ""),
        ("tests/all/refunds.rs", ["--test=all"], "refunds"),
        ("tests/common/mod.rs", [], ""),
        ("benches/refunds.rs", [], ""),
        ("build.rs", [], ""),
    ],
)
def test_each_file_is_run_by_what_it_is_part_of(tmp_path, path, words, module):
    root = _package(
        tmp_path, '[package]\nname = "shop"\n', "src/lib.rs", "src/main.rs", "tests/all/main.rs"
    )

    assert rust.target(root, path) == (words, module)


def test_a_program_of_tests_the_manifest_names_is_run_by_that_name(tmp_path):
    manifest = (
        '[package]\nname = "shop"\nautotests = false\n\n'
        '[[test]]\nname = "integration"\npath = "tests/tests.rs"\n'
    )
    root = _package(tmp_path, manifest, "src/main.rs")

    assert rust.target(root, "tests/tests.rs") == (["--test=integration"], "")
    assert rust.target(root, "tests/refunds.rs") == (["--test=integration"], "refunds")
    assert rust.target(root, "src/refunds.rs") == (["--bins"], "refunds")


def test_a_macro_that_makes_up_names_is_told():
    text = (
        "macro_rules! check {\n    ($name:ident) => {\n"
        "        #[test]\n        fn $name() {}\n    };\n}\n"
    )

    assert rust.names(text) == {""}
    assert rust.names(LIB) == {"part"}
