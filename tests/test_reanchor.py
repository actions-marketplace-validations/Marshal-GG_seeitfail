"""Re-anchoring: offering a stale mutation where its code moved, and writing it only when asked."""

from __future__ import annotations

import json
import pathlib

import pytest

from seeitfail import cli, reanchor, rewrite
from seeitfail.spec import SpecError

# Real code from seeitfail's history (commit 17cccf3): the line a mutation
# broke, before and after a name in it changed.
BEFORE = (
    "    if proc.returncode in _NOT_FOUND_CODES or any(text in output for text in _NOT_FOUND_TEXT):"
)
AFTER = (
    "    output = _COLOUR.sub('', stdout + stderr)\n"
    "    first = next((line.strip() for line in output.splitlines() if line.strip()), '')\n"
    "    if proc.returncode in _NOT_FOUND_CODES or any(text in first for text in _NOT_FOUND_TEXT)"
    ":\n"
    "        return Outcome(None, output, seconds, f'the command did not start: {first[:100]}')\n"
    "    return Outcome(proc.returncode, output, seconds)\n"
)

REFUND = (
    "def refund(amount, approved):\n"
    "    if not approved:\n"
    '        raise ValueError("needs approval")\n'
    "    return amount\n"
)
REFUND_MOVED = (
    "class Refunds:\n"
    "    def refund(self, amount, approved):\n"
    "        if not approved:\n"
    '            raise ValueError("needs approval")\n'
    "        return amount\n"
)
OLD = '    if not approved:\n        raise ValueError("needs approval")'
NEW = '    if False:\n        raise ValueError("needs approval")'


def test_a_real_move_is_offered_as_the_maintainer_fixed_it():
    offer = reanchor.offer(AFTER, BEFORE, "    if False:")
    assert isinstance(offer, reanchor.Offer)
    assert offer.old == AFTER.splitlines()[2]
    assert offer.new == "    if False:"
    assert offer.line == 3


def test_moved_code_is_offered_with_new_changed_the_same_way():
    offer = reanchor.offer(REFUND_MOVED, OLD, NEW)
    assert isinstance(offer, reanchor.Offer)
    assert offer.old == '        if not approved:\n            raise ValueError("needs approval")'
    assert offer.new == '        if False:\n            raise ValueError("needs approval")'
    assert offer.line == 3


def test_an_old_text_inside_a_line_is_offered_as_a_part_of_a_line():
    text = "limits = {'refund': 3500, 'transfer': 9000}\n"
    offer = reanchor.offer(text, "'refund': 2500", "'refund': 0")
    assert isinstance(offer, reanchor.Offer)
    assert (offer.old, offer.new) == ("'refund': 3500", "'refund': 0")


def test_nothing_is_offered_where_the_code_truly_changed():
    text = "def refund(amount, approver):\n    approver.check(amount)\n    return amount\n"
    assert reanchor.offer(text, OLD, NEW) == ""
    # A condition that gained a clause: 85% alike, just short of the threshold.
    text = "def refund(amount, limit, rush):\n    if amount > limit or rush:\n        raise Held\n"
    assert reanchor.offer(text, "    if amount > limit:", "    if False:") == ""


def test_two_places_that_match_about_as_well_are_both_refused():
    # One of a list of similar calls was deleted: each that is left looks alike.
    text = (
        "        + runners.cargo_stale_names(mutation, root)\n"
        "        + runners.node_stale_names(mutation, root)\n"
    )
    found = reanchor.offer(text, "        + runners.go_stale_names(mutation, root)", "")
    assert found == "lines 1 and 2 match it about as well, so neither is offered"


def test_a_match_that_changed_where_the_mutation_changes_it_is_refused():
    # The mutation adds to the end of the condition, where the code has changed.
    found = reanchor.offer(
        "    if ready and allowed_now:\n",
        "    if ready and allowed:",
        "    if ready and allowed and False:",
    )
    assert found == "the closest match, line 1, has changed in the text this mutation changes"


def test_a_match_found_twice_is_not_offered(monkeypatch):
    text = "limit = 30\nlimit = 30\n"
    place = reanchor._Place(0, 0, "limit = 30", 0.9)
    monkeypatch.setattr(reanchor, "_closest", lambda text, old: (place, None))
    found = reanchor.offer(text, "limit = 3", "limit = 4")
    assert found == "the closest match, line 1, appears 2 times in the file"


def _spec(root: pathlib.Path, old: str = OLD, new: str = NEW) -> pathlib.Path:
    (root / "app.py").write_text(REFUND_MOVED, encoding="utf-8")
    (root / "seeitfail").mkdir()
    path = root / "seeitfail" / "billing.json"
    entries = [
        {"name": "a refund needs approval", "file": "app.py", "old": old, "new": new, "cmd": "x"},
        {
            "name": "the amount is returned",
            "file": "app.py",
            "old": "return amount",
            "new": "return 0",
            "cmd": "x",
        },
    ]
    # A layout of the user's own: two spaces, a byte order mark, a field order
    # of their choosing and an escape json.dumps would not write.
    text = json.dumps({"about": "caf\\u00e9", "mutations": entries}, indent=2)
    path.write_text("\ufeff" + text.replace("caf\\\\u00e9", "caf\\u00e9") + "\n", encoding="utf-8")
    return path


def test_check_offers_and_writes_nothing_without_fix(tmp_path, capsys):
    path = _spec(tmp_path)
    before = path.read_bytes()
    assert cli.main(["check", "--root", str(tmp_path), str(path)]) == 1
    out = capsys.readouterr().out
    assert (
        "it moved to line 3 (94% alike); this mutation would fit it, unproved until it runs:" in out
    )
    assert "check --fix writes it into the specs" in out
    assert path.read_bytes() == before


def test_check_fix_writes_only_the_offered_texts(tmp_path, capsys):
    path = _spec(tmp_path)
    before = path.read_text(encoding="utf-8")
    assert cli.main(["check", "--fix", "--root", str(tmp_path), str(path)]) == 0
    out = capsys.readouterr().out
    assert '--only "a refund needs approval"' in out
    assert "unproved until it runs" in out
    expected = before.replace(
        json.dumps(OLD),
        json.dumps('        if not approved:\n            raise ValueError("needs approval")'),
    ).replace(
        json.dumps(NEW),
        json.dumps('        if False:\n            raise ValueError("needs approval")'),
    )
    assert path.read_text(encoding="utf-8") == expected
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")
    assert cli.main(["check", "--root", str(tmp_path), str(path)]) == 0


def test_a_fixed_mutation_still_stale_is_not_counted_up_to_date(tmp_path, capsys):
    path = _spec(tmp_path)
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    data["mutations"][0]["cmd"] = ["python", "-m", "pytest", "test_app.py::test_gone"]
    data["mutations"][0]["expect"] = ["FAILED test_app.py::test_gone"]
    path.write_text(json.dumps(data), encoding="utf-8")
    (tmp_path / "test_app.py").write_text("def test_other():\n    pass\n", encoding="utf-8")
    assert cli.main(["check", "--fix", "--root", str(tmp_path), str(path)]) == 1
    out = capsys.readouterr().out
    assert "STALE a refund needs approval, as fixed:" in out
    assert "1 of 2 mutations up to date" in out


def test_an_old_text_found_twice_gets_no_offer(tmp_path, capsys):
    path = _spec(tmp_path, old="amount", new="0")
    assert cli.main(["check", "--root", str(tmp_path), str(path)]) == 1
    out = capsys.readouterr().out
    assert "appears 2 times" in out
    assert "nothing offered" not in out and "moved" not in out


TEXT_SPEC = (
    "about: refunds\r\n"
    "\r\n"
    "# the one that matters\r\n"
    "=== a refund needs approval\r\n"
    "file: app.py\r\n"
    "cmd: python -c pass\r\n"
    "--- old\r\n"
    "    if not approved:\r\n"
    '        raise ValueError("needs approval")\r\n'
    "--- new\r\n"
    "    if False:\r\n"
    '        raise ValueError("needs approval")\r\n'
    "--- end\r\n"
    "\r\n"
    "=== the amount is returned\r\n"
    "file: app.py\r\n"
    "cmd: python -c pass\r\n"
    "--- old\r\n"
    "return amount\r\n"
    "--- new\r\n"
    "return 0\r\n"
    "--- end\r\n"
)


def test_a_text_spec_keeps_its_layout_and_line_breaks(tmp_path):
    (tmp_path / "app.py").write_text(REFUND_MOVED, encoding="utf-8")
    path = tmp_path / "billing.txt"
    path.write_bytes(TEXT_SPEC.encode("utf-8"))
    offer = ('        if not approved:\n            raise ValueError("x")', "        if False:")
    rewrite.write(path, {0: offer}, tmp_path)
    expected = TEXT_SPEC.replace(
        '    if not approved:\r\n        raise ValueError("needs approval")\r\n--- new\r\n'
        '    if False:\r\n        raise ValueError("needs approval")\r\n',
        '        if not approved:\r\n            raise ValueError("x")\r\n--- new\r\n'
        "        if False:\r\n",
    )
    assert path.read_bytes() == expected.encode("utf-8")


def test_a_text_spec_cannot_take_a_marker_line(tmp_path):
    (tmp_path / "app.py").write_text(REFUND_MOVED, encoding="utf-8")
    path = tmp_path / "billing.txt"
    path.write_bytes(TEXT_SPEC.encode("utf-8"))
    with pytest.raises(SpecError, match="a text spec cannot hold the new text"):
        rewrite.write(path, {1: ("return amount\n--- end", "return 0")}, tmp_path)
    assert path.read_bytes() == TEXT_SPEC.encode("utf-8")


def test_a_spec_that_reads_back_wrong_is_put_back(tmp_path, monkeypatch):
    path = _spec(tmp_path)
    before = path.read_bytes()
    monkeypatch.setattr(rewrite, "_in_json", lambda path, text, fixes: text.replace("x", "y"))
    with pytest.raises(SpecError, match="was not fixed, and is as it was"):
        rewrite.write(path, {0: ("a", "b")}, tmp_path)
    assert path.read_bytes() == before
