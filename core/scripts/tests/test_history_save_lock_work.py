"""The work _history_store.save() does inside a store's write lock stays linear ().

save() runs inside the lock that every writer of the file queues on, and for a
shared store that lock is fleet-wide. Two steps did far more work than the save
needed (long-hold samples of two boxes, read 2026-12-22): sorting every manifest
of the file to use the newest one (40% and 45% of the goal store's samples), and
difflib on the 4 MB tree index, whose few repeated lines make difflib quadratic
(57% of that store's samples, 12 to 44 s per write).
"""

import random
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import _history_store as hs  # noqa: E402


def _rebuild(a, b, opcodes):
    """Apply opcodes to a, checking that they cover both sides once, in order."""
    out, i, j, last = [], 0, 0, None
    for op, i1, i2, j1, j2 in opcodes:
        assert (i1, j1) == (i, j), f"{op} leaves a hole or overlaps at {i, j}"
        assert (op == "equal") != (last == "equal") or last is None, "two runs that should be one"
        assert (op == "equal") == (i2 > i1 and a[i1:i2] == b[j1:j2])
        out += a[i1:i2] if op == "equal" else b[j1:j2]
        i, j, last = i2, j2, op
    assert (i, j) == (len(a), len(b))
    return out


def test_line_opcodes_rebuild_b_from_a_for_random_edits():
    rng = random.Random(7)
    for _ in range(5000):
        vocabulary = rng.choice([1, 2, 3, 5, 12])
        a = [str(rng.randrange(vocabulary)) for _ in range(rng.randrange(14))]
        b = list(a)
        for _ in range(rng.randrange(5)):
            at = rng.randrange(len(b) + 1)
            edit = rng.choice(["insert", "delete", "replace"])
            b[at:at + (edit != "insert")] = [] if edit == "delete" else [str(rng.randrange(vocabulary + 2))]
        if rng.random() < 0.1:
            rng.shuffle(b)
        assert _rebuild(a, b, hs._line_opcodes(a, b)) == b


def _index(nodes=5000, bumped=()):
    """A YAML index: one line per node is unique, the other nineteen repeat in every node."""
    lines = []
    for n in range(nodes):
        lines.append(f"  node-{n}:\n")
        lines += [f"    field_{k}: {'new' if k == 7 and n in bumped else 'same'}\n" for k in range(19)]
    return lines


def test_scattered_edits_in_a_repetitive_index_cost_a_linear_match():
    bumped = set(range(3, 5000, 25))
    old, new = _index(), _index(bumped=bumped)
    started = time.process_time()  # this process's CPU, so a loaded box does not count
    opcodes = hs._line_opcodes(old, new)
    spent = time.process_time() - started
    assert _rebuild(old, new, opcodes) == new
    assert sum(op[4] - op[3] for op in opcodes if op[0] != "equal") == len(bumped), (
        "only the bumped lines are stored")
    assert spent < 5, f"{len(new)} lines took {spent:.1f} s (difflib: over a minute)"


def test_a_match_that_finds_one_anchor_per_pass_stops_at_the_bound(monkeypatch):
    # Every line but the last pair occurs twice, so each pass finds one anchor at the
    # end of the gap and leaves the rest: without a bound that is n passes over n lines.
    n = 3000
    a = [str(x) for k in range(2, n) for x in (k, k - 1)]
    b = [line for k, x in enumerate(a) for line in (f"new-{k}", x)] + ["new"]
    counted = []
    real = hs.Counter
    monkeypatch.setattr(hs, "Counter", lambda lines: counted.append(len(lines)) or real(lines))
    assert _rebuild(a, b, hs._line_opcodes(a, b)) == b
    assert sum(counted) <= hs.LINE_MATCH_PASSES * (len(a) + len(b))


def _store(tmp_path):
    base = tmp_path / "world"
    base.mkdir()
    return base, base / "index.yaml"


def test_newest_manifest_is_the_first_of_the_full_listing(tmp_path):
    base, target = _store(tmp_path)
    assert hs._newest_manifest(base, target) is None, "a file never saved"
    mdir = hs._manifest_dir(base, target)
    mdir.mkdir(parents=True)
    (mdir / "notes.txt").write_text("x", encoding="utf-8")
    (mdir / "2099-01-01T00-00-00.000000_dir.yaml").mkdir()
    assert hs._newest_manifest(base, target) is None, "no manifest, only a stray file and a directory"
    for name in ("2026-11-22T01-00-00.000001_b.yaml", "2026-11-23T12-46-12.392901_a.yaml",
                 "2026-11-23T12-40-34.577206_c.yaml"):
        (mdir / name).write_text("hash: x\n", encoding="utf-8")
    assert hs._newest_manifest(base, target) == hs._list_manifest_files(base, target)[0]
    assert hs._newest_manifest(base, target).name == "2026-11-23T12-46-12.392901_a.yaml"


def test_a_save_never_builds_the_whole_listing(tmp_path, monkeypatch):
    base, target = _store(tmp_path)
    versions = ["".join(_index(nodes=60, bumped=set(range(k)))).encode() for k in range(4)]
    versions.append(versions[-1])  # an identical save takes the fast path

    def refuse(*_args):
        raise AssertionError("save() listed every manifest inside the write lock")

    with monkeypatch.context() as patched:
        patched.setattr(hs, "_list_manifest_files", refuse)
        for k, content in enumerate(versions):
            hs.save(target, content, base, agent="a", timestamp=f"2026-12-22T10-00-0{k}.000000")
    snapshots = hs.list_snapshots(target, base)[::-1]
    assert [s["encoding"] for s in snapshots] == ["full"] + ["delta"] * 4
    assert [hs.restore(target, s["snapshot_id"], base) for s in snapshots] == versions


def test_saves_within_one_step_of_the_clock_all_stay(tmp_path):
    base, target = _store(tmp_path)
    for content in (b"one", b"two", b"three"):
        hs.save(target, content, base, agent="a", timestamp="2026-12-22T10-00-00.000000")
    assert [hs.restore(target, s["snapshot_id"], base) for s in hs.list_snapshots(target, base)] == [b"three", b"two", b"one"]


def test_a_line_delta_that_does_not_rebuild_is_never_stored(tmp_path, monkeypatch, capsys):
    base, target = _store(tmp_path)
    old, new = "".join(_index(nodes=60)).encode(), "".join(_index(nodes=60, bumped={9})).encode()
    with pytest.raises(ValueError):
        with monkeypatch.context() as patched:
            patched.setattr(hs, "_line_opcodes", lambda a, b: [("equal", 0, len(a), 0, len(b))])
            hs._encode_delta(old, new)
    hs.save(target, old, base, agent="a", timestamp="2026-12-22T10-00-00.000000")
    monkeypatch.setattr(hs, "_line_opcodes", lambda a, b: [("equal", 0, len(a), 0, len(b))])
    hs.save(target, new, base, agent="a", timestamp="2026-12-22T10-00-01.000000")
    newest = hs.list_snapshots(target, base)[0]
    assert newest["encoding"] == "full"
    assert hs.restore(target, newest["snapshot_id"], base) == new
    assert "does not rebuild" in capsys.readouterr().err
