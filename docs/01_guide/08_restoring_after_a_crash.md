# Restoring after a crash

<!-- atlasx: describes src/seeitfail/restore.py -->

seeitfail puts every file back when a run ends, even when you stop it with
Ctrl+C or a CI service cancels it. A run killed outright, by `kill -9`, a
crash or a power cut, gets no chance to: the file it was mutating can stay
broken. `seeitfail restore` puts it back.

```console
$ seeitfail restore
RESTORED /home/you/shop/billing/refunds.py

1 of 1 file put back
```

With nothing to put back, it says so:

```console
$ seeitfail restore
nothing to restore: no run left a copy in /tmp
```

## How it knows

Before a run changes a file, it saves a copy of the original in your temp
folder, and beside it a record: which file it is, and a fingerprint (a
SHA-256) of the original and of what the run is about to write. Both reach
the disk before the file is changed. Once the file is put back and reads
back byte for byte, the copy and its record are deleted. So a copy in the
temp folder means a run stopped before its file was proved back.

While a run lasts, it holds a lock on each record it is using. The system
lets go of the lock when the run ends, however it ends, so `seeitfail
restore` can tell a copy a stopped run left from one a run still going is
using.

When a file was changed by two runs that were both killed, the newest copy
goes back first, so the file ends as it was before the first run.

## What it puts back, and what it refuses

For each copy, `restore` checks before it writes anything:

| What it finds | What it does |
|---|---|
| The file holds exactly what the run wrote | RESTORED: the original is written back, read back, and the copy deleted |
| The file already holds its original | ALREADY BACK: the copy is deleted |
| The file has changed since the run wrote it | REFUSED: something else saved it, so it is not seeitfail's to overwrite |
| The file is gone | NOT RESTORED |
| The record cannot be read, or the copy does not match it | NOT RESTORED: nothing is guessed |
| A copy with no record | NOT RESTORED: which file it came from is not known |
| A run that is still going holds it, or is changing the same file | IN USE: left alone, and not counted |

A copy it does not use stays in the temp folder, and the line says where, so
you can compare it with the file yourself:

```console
$ seeitfail restore
REFUSED /home/you/shop/billing/refunds.py: it has changed since the run wrote it, so it is not seeitfail's to overwrite; its original is in /tmp/seeitfail-4rfhlqh2-refunds.py

0 of 1 file put back
```

The exit status is 0 when every file is back, or there was nothing to put
back, and 1 when any was not.

## A run warns you

`seeitfail run` looks for copies a stopped run left before it starts:

```console
$ seeitfail run
seeitfail: a run that was stopped left 1 copy of an original in /tmp; seeitfail restore puts its file back
```

It warns and goes on, rather than stopping, because the copies may belong to
another project, and putting a file back is for you to decide. A file left
broken would otherwise show up only as a SKIP, since its command now fails
even without a mutation.

`restore` works on the whole temp folder, not only your project: it puts back
every file a stopped run left, wherever it is. The paths it prints tell you
which.
