"""Pins merge_note_archive_md, merge_handler_for's twelfth path-pattern branch ().

The goal-note archive sinks (world/audit-reports/goal-note-archive/<goal>.<field>.md)
take append-only chunks from two code writers: goal-field-append.py rotate_oversize
(a "rotated" header) and closure-note-archive.py (a "superseded" header). Agents
also hand-append "archived" chunks. Before this branch the path returned None, so a
sink appended on two boxes froze: measured 2026-12-18 on g-391-127.progress_note.md,
diverged_skipped for 29+ consecutive sweeps until a hand repair whose bytes this
handler reproduces exactly.

The governing invariant is BYTE commutativity (guard-907): every merge below goes
through ``both``, which asserts merge(a, b) == merge(b, a) byte for byte. The two
writer tests at the bottom run the REAL writers (rb-5493): a resolver keyed on a
header format is a no-op if no writer emits that format, and a test that builds its
own headers cannot notice a writer that changed.
"""
import importlib.util
import os
import random
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
sys.path.insert(0, str(SCRIPTS))
import coordination_merge as cm  # noqa: E402

SINK_DIR = Path("audit-reports") / "goal-note-archive"


def chunk(stamp, body, kind="rotated", nl="\n"):
    header = {
        "rotated": f"<!-- rotated {stamp} from g-1-01.progress_note: 1 block(s), {len(body)} bytes -->",
        "superseded": (f"<!-- superseded {stamp} from g-1-01.outcome_note: {len(body)} chars, "
                       f"sha256 ab12; replaced at occurrence achievedCount=2 by "
                       f"closure-evidence-write.sh (g-115-9996) -->"),
        "archived": f"<!-- archived {stamp} from g-1-01.outcome_note: hand trim -->",
    }[kind]
    return (nl + nl + header + nl + body + nl).encode("utf-8")


def both(a, b):
    """merge(a, b), asserting merge(b, a) is byte-identical (guard-907)."""
    ab, ba = cm.merge_note_archive_md(a, b), cm.merge_note_archive_md(b, a)
    assert ab == ba, "merge is not byte-commutative"
    return ab


# --- registration: one lookup, never a dict grep (guard-1733) ---

def test_registered_for_sinks_in_every_path_form():
    for path in ("world/audit-reports/goal-note-archive/g-1-01.progress_note.md",
                 "audit-reports/goal-note-archive/g-1-01.description.md",
                 "/srv/mind/.mind-data/world/audit-reports/goal-note-archive/g-1-01.outcome_note.md",
                 "C:\\mind\\world\\audit-reports\\goal-note-archive\\g-1-01.progress_note.md"):
        assert cm.merge_handler_for(path) is cm.merge_note_archive_md, path


def test_history_copies_and_neighbours_stay_unregistered():
    for path in ("world/.history/snapshots/audit-reports/goal-note-archive/g-1-01.progress_note.md",
                 "world/audit-reports/goal-note-archive/notes.txt",
                 "world/other/goal-note-archive/g-1-01.progress_note.md",
                 "world/audit-reports/README.md",
                 "world/audit-reports/g-1-01/README.md"):
        assert cm.merge_handler_for(path) is None, path


# --- the merge rules ---

def test_two_boxes_appending_on_one_base_union_in_stamp_order():
    """The measured wedge: the store took a peer's rotation (15:20:15, then
    16:33:28) while this box rotated onto its stale copy (15:30:38)."""
    base = chunk("2026-12-18T10:00:00", "old block")
    a = base + chunk("2026-12-18T15:30:38", "local rotation")
    b = (base + chunk("2026-12-18T15:20:15", "peer rotation")
         + chunk("2026-12-18T16:33:28", "later peer rotation"))
    assert both(a, b) == (base + chunk("2026-12-18T15:20:15", "peer rotation")
                          + chunk("2026-12-18T15:30:38", "local rotation")
                          + chunk("2026-12-18T16:33:28", "later peer rotation"))


def test_a_side_that_is_a_prefix_fast_forwards():
    """The longer side comes back verbatim, never re-sorted: the last case holds
    its chunks out of stamp order, which the general path would sort into a
    version neither box wrote."""
    base = chunk("2026-12-18T10:00:00", "old")
    longer = base + chunk("2026-12-18T11:00:00", "new")
    assert both(base, longer) == longer
    assert both(longer, longer) == longer
    assert both(b"", longer) == longer
    out_of_order = base + chunk("2026-12-18T12:00:00", "later") + chunk("2026-12-18T11:00:00", "earlier")
    assert both(base, out_of_order) == out_of_order


def test_all_three_header_kinds_split_and_sort_by_stamp_not_bytes():
    """The earlier stamp is the "superseded" chunk, whose bytes sort AFTER the
    "archived" one: only a stamp-first key puts it first. Same-kind headers
    cannot tell the two keys apart, because the stamp sits at one offset."""
    base = chunk("2026-12-18T10:00:00", "old")
    a = base + chunk("2026-12-18T11:00:00", "replaced closure note", kind="superseded")
    b = base + chunk("2026-12-18T12:00:00", "hand trim", kind="archived")
    assert both(a, b) == (base + chunk("2026-12-18T11:00:00", "replaced closure note", kind="superseded")
                          + chunk("2026-12-18T12:00:00", "hand trim", kind="archived"))


def test_crlf_written_chunks_split():
    """Some live sinks were written on a Windows box, CRLF throughout."""
    base = chunk("2026-11-19T19:19:52", "old", nl="\r\n")
    a = base + chunk("2026-12-18T12:00:00", "a", nl="\r\n")
    b = base + chunk("2026-12-18T11:00:00", "b")
    head, chunks = cm._split_note_archive(a)
    assert head == b"" and len(chunks) == 2
    assert both(a, b) == base + chunk("2026-12-18T11:00:00", "b") + chunk(
        "2026-12-18T12:00:00", "a", nl="\r\n")


def test_same_chunk_appended_on_both_sides_appears_once():
    base = chunk("2026-12-18T10:00:00", "old")
    same = chunk("2026-12-18T11:00:00", "same bytes")
    a = base + same + chunk("2026-12-18T12:00:00", "a only")
    b = base + chunk("2026-12-18T11:30:00", "b only") + same
    merged = both(a, b)
    assert merged.count(same) == 1
    assert merged == (base + same + chunk("2026-12-18T11:30:00", "b only")
                      + chunk("2026-12-18T12:00:00", "a only"))


def test_a_chunk_already_in_the_shared_history_is_not_appended_again():
    """A retry that re-archived an old chunk on one box (its idempotence check
    read a stale copy) adds nothing the shared history does not already hold."""
    first, second = chunk("2026-12-18T10:00:00", "first"), chunk("2026-12-18T11:00:00", "second")
    a = first + second + chunk("2026-12-18T12:00:00", "a only")
    b = first + second + chunk("2026-12-18T12:30:00", "b only") + first
    merged = both(a, b)
    assert merged.count(first) == 1
    assert merged == a + chunk("2026-12-18T12:30:00", "b only")


def test_shared_history_is_kept_byte_for_byte_even_out_of_stamp_order():
    """Only the divergent tail is sorted. History both sides already agree on
    stays exactly as written, even when its own stamps are out of order (a
    hand-archived chunk, or a box whose clock ran behind)."""
    base = chunk("2026-12-18T12:00:00", "written first") + chunk("2026-12-18T11:00:00", "clock behind")
    a = base + chunk("2026-12-18T13:00:00", "a")
    b = base + chunk("2026-12-18T14:00:00", "b")
    assert both(a, b) == a + chunk("2026-12-18T14:00:00", "b")


def test_a_shared_chunk_extended_by_an_unrecognised_note_is_not_duplicated():
    """A hand note whose header the pattern cannot read (here a stamp like
    05:2x) sticks to the chunk before it. The other side still holds that chunk
    bare; keeping both would print the shared chunk twice."""
    base = chunk("2026-12-18T10:00:00", "old")
    last = chunk("2026-12-18T11:00:00", "shared last")
    glue = b"\n\n<!-- archived 2026-09-26T05:2x hand note -->\nqq\n"
    a = base + last + glue
    b = base + last + chunk("2026-12-18T12:00:00", "peer")
    merged = both(a, b)
    assert merged.count(last) == 1
    assert merged == a + chunk("2026-12-18T12:00:00", "peer")


def test_a_header_less_file_takes_the_longer_head():
    receipt = b"# RECEIPT: hand-written, no chunk headers\n"
    a = receipt + b"a hand addition with no header\n"
    b = receipt + chunk("2026-12-18T12:00:00", "a writer's rotation")
    assert both(a, b) == a + chunk("2026-12-18T12:00:00", "a writer's rotation")


def test_unrelated_heads_refuse():
    """Not two appends to one file: None keeps the backend's safe-freeze, and
    the refusal must not depend on argument order either."""
    a = b"# version one\n" + chunk("2026-12-18T12:00:00", "x")
    b = b"# version two\n" + chunk("2026-12-18T12:00:00", "x")
    assert cm.merge_note_archive_md(a, b) is None
    assert cm.merge_note_archive_md(b, a) is None


def test_merge_result_is_a_fixpoint():
    """Re-merging the result with either input changes nothing, so a box that
    pulls the merged copy and merges again does not PUT a new version."""
    base = chunk("2026-12-18T10:00:00", "old")
    a = base + chunk("2026-12-18T15:30:38", "local")
    b = base + chunk("2026-12-18T15:20:15", "peer") + chunk("2026-12-18T16:33:28", "peer 2")
    m = both(a, b)
    assert both(m, a) == m and both(m, b) == m and both(m, m) == m


def test_commutative_lossless_and_idempotent_over_seeded_divergences():
    """The oracle is the generator's own record of what each side wrote, never a
    re-split by the function under test (a broken splitter would agree with itself)."""
    rng = random.Random(15006)
    for case in range(300):
        nl = rng.choice(["\n", "\r\n"])
        head = rng.choice([b"", b"# RECEIPT head\n"])
        base = head + b"".join(
            chunk(f"2026-12-{10 + i:02d}T0{rng.randint(0, 9)}:00:00", f"base {case} {i}",
                  kind=rng.choice(["rotated", "superseded", "archived"]), nl=nl)
            for i in range(rng.randint(0, 3)))
        pool = [chunk(f"2026-12-18T{rng.randint(10, 23)}:{rng.randint(10, 59)}:00",
                      f"extra {case} {j}", kind=rng.choice(["rotated", "superseded"]),
                      nl=rng.choice(["\n", "\r\n"]))
                for j in range(4)]
        a_extra = rng.sample(pool, rng.randint(0, 3))
        b_extra = rng.sample(pool, rng.randint(0, 3))
        a, b = base + b"".join(a_extra), base + b"".join(b_extra)
        if rng.random() < 0.3:
            a += b"\n\nhand note with no header " + str(case).encode() + b"\n"
        m = both(a, b)
        assert m is not None and m.startswith(base), case
        assert all(c in m for c in a_extra + b_extra), case
        assert len(m) <= len(a) + len(b) - len(base), case  # nothing printed twice
        assert both(m, a) == m and both(b, m) == m, case


# --- writer contract (rb-5493): the REAL writers' headers must split ---

def _load_rotation_writer():
    spec = importlib.util.spec_from_file_location(
        "gfa_for_note_archive_merge", SCRIPTS / "goal-field-append.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Refused:
    returncode, stdout, stderr = 1, "", ""


def _rotate_into(world, gfa, monkeypatch, tag):
    """Run the real rotate_oversize against ``world``. It appends the sink and
    reads it back BEFORE its first store call, so a refusing runner still
    leaves the real writer's chunk on disk. The refused store re-read then exits
    rc 3 (read_goal's _die), which is caught here; if a later change moved the
    append after that call, the sink would be absent and the caller's read fails."""
    import _paths
    monkeypatch.setattr(_paths, "WORLD_DIR", str(world))
    monkeypatch.setattr(gfa, "ROTATE_DISABLED", False)
    monkeypatch.setattr(gfa, "ROTATE_AT_BYTES", 200)
    monkeypatch.setattr(gfa, "ROTATE_KEEP_BYTES", 150)
    monkeypatch.setattr(gfa, "_run", lambda *a, **k: _Refused())
    pre = "\n\n".join(f"{tag}-block-{i} " + "x" * 90 + "\n" + gfa.sentinel_for(f"{tag}{i}")
                      for i in range(6))
    try:
        gfa.rotate_oversize("g-1-01", "outcome_note", "world", pre)
    except SystemExit:
        pass
    return Path(world) / SINK_DIR / "g-1-01.outcome_note.md"


def _seed(world, data):
    d = Path(world) / SINK_DIR
    d.mkdir(parents=True)
    (d / "g-1-01.outcome_note.md").write_bytes(data)


def test_the_rotation_writer_header_splits_and_two_real_rotations_merge(tmp_path, monkeypatch):
    gfa = _load_rotation_writer()
    base = _rotate_into(tmp_path / "base", gfa, monkeypatch, "base").read_bytes()
    head, chunks = cm._split_note_archive(base)
    assert head == b"" and len(chunks) == 1, (
        "goal-field-append's rotation header no longer matches _NOTE_ARCHIVE_HEADER")
    for side in ("a", "b"):
        _seed(tmp_path / side, base)
    a = _rotate_into(tmp_path / "a", gfa, monkeypatch, "a").read_bytes()
    b = _rotate_into(tmp_path / "b", gfa, monkeypatch, "b").read_bytes()
    assert a.startswith(base) and b.startswith(base) and a != b
    merged = both(a, b)
    assert merged.startswith(base) and a[len(base):] in merged and b[len(base):] in merged
    assert len(merged) == len(a) + len(b) - len(base)


def _supersede_into(world, note):
    env = {**os.environ, "MIND_WORLD": str(world)}
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / "closure-note-archive.py"), "--goal", "g-1-01",
         "--achieved", "3"],
        input=note.encode("utf-8"), capture_output=True, env=env, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return (Path(world) / SINK_DIR / "g-1-01.outcome_note.md").read_bytes()


def test_the_superseded_writer_header_splits_and_two_real_archives_merge(tmp_path):
    base = _supersede_into(tmp_path / "base", "the first closure note")
    head, chunks = cm._split_note_archive(base)
    assert head == b"" and len(chunks) == 1, (
        "closure-note-archive's header no longer matches _NOTE_ARCHIVE_HEADER")
    for side in ("a", "b"):
        _seed(tmp_path / side, base)
    a = _supersede_into(tmp_path / "a", "a second note, archived on box a")
    b = _supersede_into(tmp_path / "b", "a different note, archived on box b")
    merged = both(a, b)
    assert merged.startswith(base) and a[len(base):] in merged and b[len(base):] in merged
    assert len(merged) == len(a) + len(b) - len(base)
