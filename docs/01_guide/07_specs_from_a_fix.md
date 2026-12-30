# Specs from a fix

<!-- atlasx: describes src/seeitfail/from_commit.py -->

When you fix a bug and add a test for it, the commit already holds a spec:
the fix is the code to break, and the new test is the one that must notice.
`seeitfail from-commit` writes that spec for you, so every bug you fix can
stay guarded.

Here the commit capped a refund at what was paid, added a test for it, and
reworded the module's first line:

```console
$ seeitfail from-commit 966f50a --out seeitfail/refunds-cap.txt
`pytest tests/test_refunds.py::test_refund_capped_at_payment` passes with the fix in place
NOT WRITTEN billing/refunds.py, line 1: undoing it fails none of the commit's tests
WRITTEN billing/refunds.py, line 15: FAILED tests/test_refunds.py::test_refund_capped_at_payment
left alone tests/test_refunds.py: a test file
1 of 2 code hunks guarded, in seeitfail/refunds-cap.txt; review the spec before you keep it
```

The spec it wrote:

```text
about: Guards the fix in commit 966f50a: Never refund more than was paid

=== undo 966f50a in billing/refunds.py, line 15
file: billing/refunds.py
cmd: pytest tests/test_refunds.py::test_refund_capped_at_payment
expect: FAILED tests/test_refunds.py::test_refund_capped_at_payment
--- old
    return min(amount, paid)
--- new
    return amount
--- end
```

## What it does

1. It reads the commit's changes. Test files are left alone: files named
   as tests, such as `test_refunds.py`, `refunds_test.go`, `refunds.test.js`
   or `refunds_tests.rs`, and every file in a folder named `test`, `tests`,
   `__tests__`, `spec`, `specs` or `testdata`. So are docs (`.md`, `.rst`,
   `.adoc`, the README and the changelog), the specs in your `seeitfail`
   folder, and the files that set the project up: `pyproject.toml`,
   `package.json` and their like, lock files, the settings of well-known tools
   (`jest.config.js`, but not your own `auth.config.ts`), and the `.github`
   folder. Everything else is code. In a Rust file that holds its own tests,
   the tests and what stands under `#[cfg(test)]` are left alone, and the rest
   is code.
2. It runs the tests the commit added or changed, once, with the fix in
   place. They must pass: a test that already fails would make every
   undone hunk look caught.
3. For each hunk of the code, one at a time, it undoes the fix in your
   working copy, runs those tests, and puts the file back byte for byte,
   exactly as `seeitfail run` does.
4. A hunk becomes a mutation only when the run fails the way `seeitfail run`
   counts as CAUGHT, and a test the commit touched is among the failures.
   Its `old` text is the fixed code, its `new` text the code before the fix,
   and its `expect` lines are the failures that run printed.

The spec is printed, or written to a new file with `--out`. Nothing is
added to your specs until you read it and decide to keep it.

## A hunk it does not write

Each hunk it leaves out is listed with the reason, and `from-commit` then
exits with status 1:

- **Undoing it fails none of the commit's tests.** A comment, a rename or a
  log message often changes alongside a fix. If the hunk is part of the fix,
  the test does not reach it: treat it like a MISSED verdict.
- **With this hunk alone undone the code does not compile.** A run in which
  no test ran proves nothing about the test. When the hunks of a fix need
  each other, write one mutation by hand that undoes them together.
- **Undoing it alone leaves the code without a name.** The hunk holds an
  import or a helper that the rest of the fix uses, and the tests failed on
  the missing name, which says little about the fix. The hunk that uses the
  name is the one to guard. If each needs the other, write one mutation by
  hand that undoes them together.
- **The run failed, only in tests the commit did not change.** The
  reason names the first of them. If that test is right to fail, write the
  mutation by hand and expect it.
- **The run failed, but named no failing test.** Something else broke, such
  as an import, before the tests ran.
- **Still running after 60 seconds.** Without the fix the code may loop for
  ever, or only be slow, and a run that was stopped has not failed. The limit
  is five times as long as the run with the fix when that is more, and at
  least five minutes for Go, Rust and Dart, which compile the code again for
  each hunk.
- **The fixed text is not in the file any more.** The code has changed since
  the commit. `from-commit` reads the commit's change, and breaks the code
  as it is now in your working copy.
- **The commit added or deleted the whole file.** A spec replaces text in a
  file; it cannot remove one.

## The command it runs

The runner is chosen from the commit's test files:

| Test files | Command |
|---|---|
| Python | `pytest` with each changed test's id, such as `tests/test_refunds.py::test_capped` |
| Go (`_test.go`) | `go test` with each package, and `-run` with the changed tests' names |
| Rust (`.rs`) | `cargo test` in the nearest crate, with `--lib`, `--bins` or `--test=<name>` for the files, and the changed tests' paths, such as `refunds::tests::capped` |
| Dart (`_test.dart`) | `dart test -r expanded`, or `flutter test -r expanded` in a Flutter package, from the nearest `pubspec.yaml`, with each test file |
| JavaScript or TypeScript | `npx jest`, `npx vitest run` or `node --test`, from the nearest `package.json`, with each test file |

A Rust test is any function marked `#[test]`, `#[tokio::test]`, `#[rstest]`
or the like, or one inside `quickcheck!`. A test that a macro of your own
writes has no name to read, so every test of its file counts. Documentation
tests are not read.

For Dart, Jest, Vitest and node --test the whole test file runs, and only the
failures of the tests the commit changed, each matched by its whole name,
become `expect` lines. Some changes belong to no test with a name: a table
the tests read, a helper beside them, or a test whose title is worked out as
it runs, such as one from `test.each`, or one named `'caps $amount'` in Dart.
When a file holds such a change, any failure in the commit's test files
counts.

To start the runner your own way, give `--cmd`. The tests are added after
it:

```sh
seeitfail from-commit 966f50a --cmd "python -m pytest -q -p no:cacheprovider"
seeitfail from-commit 966f50a --cmd "go test -count=1"
seeitfail from-commit 966f50a --cmd "cargo test --all-features"
```

`--cmd` must run pytest, go test, cargo test, dart test, flutter test, Jest,
Vitest or node --test: those are the runners it can point at single tests. If
the command may build something on the way, such as `cargo test` or
`uv run pytest`, it runs once more after the last hunk, on the restored code,
and must pass again.

## What it refuses

- A merge commit, or the first commit of a repository: it reads one change
  at a time, against its one parent.
- A commit that changes no test file, or no code.
- A commit whose tests are not there any more: renamed or moved since, or in
  a file that is gone. When only some of them are, the others run, and those
  left out are listed.
- Tests that none of those runners runs, such as Ruby's or Java's.
- Tests from more than one runner in one commit, unless `--cmd` chooses one.
- An `--out` file that already exists.

## Before you keep it

Read each mutation as you would one you wrote. Give it a name that says
what breaks, rather than the commit and line it starts with, and check that
the `expect` lines name the tests you meant. Then run it:

```sh
seeitfail run seeitfail/refunds-cap.txt
```

A spec holding a line that a text spec cannot, such as `--- end`, is
printed as JSON. With `--out` it goes to a `.json` file beside the one you
asked for, with a number added when that name is taken, and the last line says
which.
