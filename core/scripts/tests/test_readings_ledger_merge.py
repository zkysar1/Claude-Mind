"""test_readings_ledger_merge.py — the base-less tail-append union for the six
world/readings dated-entry ledgers (g-115-13304).

g-115-10047 moved six evidence ledgers out of core/config and dropped their
``merge=ayoai-append-ledger`` git routing. Under own-cloud the equivalent is a
coordination_merge handler and there was none, so the first concurrent pair of
appends froze a mirror (2026-10-25: 65 sweeps; again 10-28, 10-29, 10-31).

Pinned here, against the goal's three outcomes:
  1. merge_handler_for resolves each of the six, and only those (controls).
  2. The 2026-10-25 case on EVERY ledger shape: a base plus two different appended
     entries merges to both, oldest opener first, no line lost, byte-commutative.
     The goal assumed "### " entries; the six ledgers do not share a shape, so each
     gets its own fixture. A same-opener divergence still declines.
  3. A concurrent-append pair converges through the sweep's real merge lane and
     leaves no CONFLICT-PERSISTENT line — against a control with the handler
     removed, which reproduces the wedge. A control that cannot fail proves nothing.

The refusals are tested as hard as the merge: a handler that merges everything is
the rb-3683 corruption, not a cure.
"""
from __future__ import annotations

import datetime as dt
import random
import sys
from collections import Counter
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR.parent))
sys.path.insert(0, str(SCRIPT_DIR))

pytest.importorskip("boto3")  # optional: only the own-cloud storage backend (STORAGE_BACKEND=own-cloud) uses it
import coordination_merge as cm  # noqa: E402
import _readings_ledger_merge as rl  # noqa: E402
import strategic_scan_world as ssw  # noqa: E402
import owncloud_sync as _mod  # noqa: E402
from test_owncloud_sync import _md5, _new_stats  # noqa: E402
from test_owncloud_sync_merge_lanes import MergeBackend  # noqa: E402
from test_strategic_scan_world import NOW as SSW_NOW, snap_for  # noqa: E402

HOSTS = {"alpha": "cc-04", "echo": "cc-03", "bravo": "cc-05",
         "zeta": "cc-02", "foxtrot": "laptop-host"}
# A formulaic line that recurs across entries, as real boilerplate does. Longer
# than the version-detection line floor, so it is a live check on the calibration.
BOILERPLATE = "NOT DONE, stated so it is not read as clean: nothing outside the lanes."


def _paras(tag):
    """Six lines of an entry's own text and one formulaic line. Real entries carry
    8 to 54 long lines (median, per ledger); a four-line fixture would sit on the
    50% version threshold by construction and test the fixture, not the handler."""
    return [f"Lane {i} of {tag}: the close list holds {i} rows against a gate diff of {80 + i}."
            for i in range(1, 7)] + [BOILERPLATE]


def _heading_entry(opener, tag, sub=False):
    body = "\n\n".join(_paras(tag))
    if sub:
        body += "\n\n### Own-row finding and belief (2.6, 2.6c)\n\n" + f"Belief of {tag}: held."
    return f"{opener}\n\n{body}\n"


# Each shape is (preamble, opener(agent, day, hm, n) -> line, entry(opener, tag) -> text).
# The openers are the real ones, down to the ten-minute bucket and the level.
def _shapes():
    def strategic(agent, day, hm, n):
        return f"### {day}T{hm[:2]}:{hm[2]}x ({agent}, `hostname` {HOSTS[agent]}, S1 from the FULL compact)"

    def felt(agent, day, hm, n):
        return (f"### {day}T{hm[:2]}:{hm[2]}x — {agent}, `hostname` {HOSTS[agent]}, "
                f"`uname -r` 6.8.0-142-generic, own-cloud, reducer")

    def fresh(agent, day, hm, n):
        return f"## {day} ({agent} N={n}, hostname {HOSTS[agent]}, run inline)"

    def replay(agent, day, hm, n):
        return f"## Run {n} (seed {n}, agent {agent}, hostname {HOSTS[agent]}, {day}; occurrence)"

    def baseline(agent, day, hm, n):
        return (f"### {day}T{hm[:2]}:{hm[2:]}Z–{hm[:2]}:59Z (chunked half) — {agent} "
                f"WORKER BODY (reducer live on {HOSTS[agent]})")

    def bullets(agent, day, hm, n):
        return f"- **{day} · {agent} · {HOSTS[agent]} (6.8.0-142-generic) · window 11.4h: 4 of 4 = 100%.**"

    def bullet_entry(opener, tag):
        return opener + "\n" + "".join(f"  - {p}\n" for p in _paras(tag))

    return {
        "strategic-scan-readings.md": ("# Strategic-Scan Readings Ledger\n\nDated readings.\n",
                                       strategic, _heading_entry),
        "felt-sense-readings.md": ("# Felt-Sense Phase 2 Reading Ledger\n\nExtracted.\n",
                                   felt, _heading_entry),
        "fresh-eyes-shard-readings.md": ("# Fresh-Eyes Shard-Ordering Readings\n\nExtracted.\n",
                                         fresh, lambda o, t: _heading_entry(o, t, sub=True)),
        "replay-instrument-readings.md": ("# /replay Instrument Readings\n\nExtracted.\n",
                                          replay, lambda o, t: _heading_entry(o, t, sub=True)),
        "run-full-suite-baselines.md": ("# Run-Full-Suite Baseline Ledger\n\nExtracted.\n",
                                        baseline, _heading_entry),
        "completion-report-coverage-readings.md": ("# Completion-Report Coverage Readings\n\nExtracted.\n",
                                                   bullets, bullet_entry),
    }


SHAPES = _shapes()
NAMES = sorted(SHAPES)


def make_entry(name, agent, day, hm, n=1, tag=None):
    _, opener, entry = SHAPES[name]
    return entry(opener(agent, day, hm, n), tag or f"{agent}-{day}-{hm}")


def make_base(name):
    """A ledger with a preamble and two settled entries, as a box mirror holds it."""
    pre = SHAPES[name][0]
    e1 = make_entry(name, "zeta", "2026-10-20", "0710", 1)
    e2 = make_entry(name, "foxtrot", "2026-10-24", "1805", 2)
    return pre + "\n" + e1 + "\n" + e2


def append(base, *entries):
    out = base
    for e in entries:
        out += "\n" + e
    return out


def merged(a, b):
    ab = cm.merge_readings_ledger(a.encode(), b.encode())
    ba = cm.merge_readings_ledger(b.encode(), a.encode())
    assert ab == ba, "guard-907: merge(a, b) and merge(b, a) must be byte-identical"
    return None if ab is None else ab.decode()


def content_lines(text):
    return [ln for ln in text.splitlines() if ln.strip()]


# ── outcome 1: registration ──────────────────────────────────────────────────

@pytest.mark.parametrize("name", NAMES)
def test_readings_ledger_merge_is_registered_for_each_of_the_six(name):
    assert cm.merge_handler_for(f"/srv/world/readings/{name}") is rl.merge_readings_ledger
    assert cm._HANDLERS[name] is rl.merge_readings_ledger


def test_readings_ledger_merge_registration_does_not_widen():
    """Controls: the registry answers None for the neighbours it must not claim."""
    for path in ("/srv/world/readings/burn-meter.jsonl",       # class (b), decided fence-only
                 "/srv/world/readings/notes.md",
                 "/srv/world/readings/felt-sense-readings.md.tmp.2022087.62245ad66c31",
                 "/srv/world/readings/felt-sense-readings.md.bak"):
        assert cm.merge_handler_for(path) is None, path
    # The six lived under core/config until ; the immutable-config
    # exclusion still answers None for a twin there.
    for name in NAMES:
        assert cm.merge_handler_for(f"core/config/{name}") is None, name
    # And the neighbours that DO have handlers keep them.
    assert cm.merge_handler_for("/srv/world/reasoning-bank.jsonl") is cm.merge_reasoning_bank


# ── outcome 2: the 2026-10-25 case, on every ledger shape ───────────────────

@pytest.mark.parametrize("name", NAMES)
def test_readings_ledger_merge_two_appended_entries_union_oldest_opener_first(name):
    base = make_base(name)
    early = make_entry(name, "alpha", "2026-10-25", "0835", 3)
    late = make_entry(name, "echo", "2026-10-26", "0845", 4)
    a, b = append(base, early), append(base, late)
    out = merged(a, b)
    assert out == append(base, early, late)
    # No line of either side lost, none invented, counting repeats (the boilerplate
    # line recurs in every entry): lines(out) == lines(a) + lines(b) - lines(base).
    assert Counter(content_lines(out)) == (Counter(content_lines(a)) + Counter(content_lines(b))
                                           - Counter(content_lines(base)))
    assert out.index(early.splitlines()[0]) < out.index(late.splitlines()[0])


@pytest.mark.parametrize("name", NAMES)
def test_readings_ledger_merge_orders_by_the_opener_not_by_which_side_is_which(name):
    """The side holding the NEWER entry is ours in one call and theirs in the
    other. Order follows the opener's stamp, never the role."""
    base = make_base(name)
    early = make_entry(name, "alpha", "2026-10-25", "0835", 3)
    late = make_entry(name, "echo", "2026-10-26", "0845", 4)
    one = cm.merge_readings_ledger(append(base, late).encode(), append(base, early).encode())
    two = cm.merge_readings_ledger(append(base, early).encode(), append(base, late).encode())
    assert one == two == append(base, early, late).encode()


def test_readings_ledger_merge_same_day_orders_by_the_ten_minute_bucket_not_the_text():
    """The 2026-10-25 shape itself: two entries on one day, 08:3x and 08:4x. The
    older felt-sense openers put the AGENT before the time ("## zeta — 2026-10-30T23:0x"),
    so here the text order is the reverse of the time order and only the stamp
    key puts them right."""
    name = "felt-sense-readings.md"
    base = make_base(name)

    def old_opener(agent, hm):
        return f"## {agent} — 2026-10-25T{hm[:2]}:{hm[2]}x (gate: current 17855, last 17776)"
    early = _heading_entry(old_opener("zeta", "0835"), "early")
    late = _heading_entry(old_opener("alpha", "0845"), "late")
    assert early.splitlines()[0] > late.splitlines()[0]        # by text, alpha sorts first
    assert merged(append(base, late), append(base, early)) == append(base, early, late)


@pytest.mark.parametrize("name", NAMES)
def test_readings_ledger_merge_same_opener_with_different_bodies_declines(name):
    """Never coalesced: a same-opener divergence has no right answer without a base."""
    base = make_base(name)
    mine = make_entry(name, "alpha", "2026-10-25", "0835", 3, tag="mine")
    theirs = make_entry(name, "alpha", "2026-10-25", "0835", 3, tag="theirs")
    assert mine.splitlines()[0] == theirs.splitlines()[0] and mine != theirs
    assert merged(append(base, mine), append(base, theirs)) is None


@pytest.mark.parametrize("name", NAMES)
def test_readings_ledger_merge_same_opener_deeper_in_the_tails_still_declines(name):
    """The case above is refused by a different rule: the identical opener line is
    swallowed by the shared line prefix, so the tail starts INSIDE an entry. Put a
    differing entry first and the two copies of the opener survive into the tails,
    where the opener check itself is what refuses (mutation proof m2: with it
    disabled nothing else in the suite went red)."""
    base = make_base(name)
    first_a = make_entry(name, "alpha", "2026-10-25", "0835", 3, tag="first-a")
    first_b = make_entry(name, "bravo", "2026-10-26", "0835", 4, tag="first-b")
    clash_a = make_entry(name, "echo", "2026-10-27", "0845", 5, tag="clash-a")
    clash_b = make_entry(name, "echo", "2026-10-27", "0845", 5, tag="clash-b")
    assert clash_a.splitlines()[0] == clash_b.splitlines()[0] and clash_a != clash_b
    assert merged(append(base, first_a, clash_a), append(base, first_b, clash_b)) is None


@pytest.mark.parametrize("name", NAMES)
def test_readings_ledger_merge_blank_line_precedes_every_appended_opener(name):
    """bravo's input (2026-10-28): each side's tail starts AFTER the shared blank
    line, so a plain concatenation glues the next opener onto the previous entry's
    last line. Pinned for a base that ends with a blank line and one that does not."""
    early = make_entry(name, "alpha", "2026-10-25", "0835", 3)
    late = make_entry(name, "echo", "2026-10-26", "0845", 4)
    for base in (make_base(name), make_base(name) + "\n"):
        a, b = base + early, base + late      # tails open straight after the shared text
        out = merged(a, b)
        assert out is not None
        for entry in (early, late):
            opener = entry.splitlines()[0]
            before = out[:out.index(opener)]
            assert before.endswith("\n\n"), f"{opener!r} is glued to the line above it"


# ── the refusals ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", NAMES)
def test_readings_ledger_merge_zeta_finalization_declines_instead_of_duplicating(name):
    """zeta's 2026-10-29 specimen: a peer finalised the section it had appended, so
    the heading's time field changed and a STAMPTIME placeholder became a stamp. A
    union keyed on the heading alone emits the section twice."""
    base = make_base(name)
    prelim = make_entry(name, "foxtrot", "2026-10-29", "2045", 5, tag="foxtrot-section")
    final = prelim.replace("T20:4x", "T20:3x", 1)
    lead = "  - " if name.startswith("completion") else "\n"
    prelim += lead + "stamp: STAMPTIME placeholder written\n"
    final += lead + "stamp: 2026-10-29T20:38:12 read back equal\n"
    # The opener changes in the final form, as zeta saw (its time fields moved).
    # Not every shape carries a time in its opener, so mark it the same way for all.
    final = final.replace("\n", " [finalised]\n", 1)
    assert prelim.splitlines()[0] != final.splitlines()[0], "fixture must change the opener"
    zeta = make_entry(name, "zeta", "2026-10-29", "2047", 6)
    assert merged(append(base, final), append(base, prelim, zeta)) is None


@pytest.mark.parametrize("name", NAMES)
def test_readings_ledger_merge_append_inside_an_existing_entry_declines(name):
    base = make_base(name)
    new = make_entry(name, "echo", "2026-10-26", "0845", 4)
    one_side_extends = base + "an extra line appended to the last settled entry\n"
    assert merged(one_side_extends, append(base, new)) is None
    both_extend = (base + "a line from the first box, added to the last settled entry\n",
                   base + "a line from the second box, added to the last settled entry\n")
    assert merged(*both_extend) is None


def test_readings_ledger_merge_preamble_divergence_declines():
    name = "felt-sense-readings.md"
    base = make_base(name)
    edited = base.replace("Extracted.", "Extracted and edited.", 1)
    new = make_entry(name, "echo", "2026-10-26", "0845", 4)
    assert merged(edited, append(base, new)) is None


def test_readings_ledger_merge_an_undecodable_side_is_refused_not_read_as_empty():
    name = "felt-sense-readings.md"
    doc = make_base(name).encode()
    assert cm.merge_readings_ledger(b"\xff\xfe bad", doc) is None
    assert cm.merge_readings_ledger(doc, b"\xff\xfe bad") is None


def test_readings_ledger_merge_entries_sharing_boilerplate_still_merge_but_versions_decline():
    """The calibration, pinned. Distinct entries top out at 24% shared long lines
    across the real ledgers; one entry in two versions shares nearly all of them."""
    name = "strategic-scan-readings.md"
    base = make_base(name)

    def entry(hm, lines):
        return f"### 2026-10-25T{hm}:0x (alpha, `hostname` cc-04)\n\n" + "\n\n".join(lines) + "\n"

    uniq = lambda tag, n: [f"A long unique line number {i} of {tag}, well over forty characters." for i in range(n)]
    shared = [f"A long shared line number {i}, repeated verbatim in both entries, well over forty." for i in range(4)]

    one_shared = (entry("08", uniq("one", 5) + shared[:1]), entry("09", uniq("two", 5) + shared[:1]))
    assert merged(append(base, one_shared[0]), append(base, one_shared[1])) is not None

    third_shared = (entry("08", uniq("one", 4) + shared[:2]), entry("09", uniq("two", 4) + shared[:2]))
    assert merged(append(base, third_shared[0]), append(base, third_shared[1])) is not None   # 2 of 6

    half_shared = (entry("08", uniq("one", 2) + shared[:2]), entry("09", uniq("two", 2) + shared[:2]))
    assert merged(append(base, half_shared[0]), append(base, half_shared[1])) is None         # 2 of 4

    one_of_two = (entry("08", uniq("one", 1) + shared[:1]), entry("09", uniq("two", 1) + shared[:1]))
    assert merged(append(base, one_of_two[0]), append(base, one_of_two[1])) is not None       # below the floor of 2


def test_readings_ledger_merge_a_full_rewrite_is_kept_beside_the_old_copy():
    """The stated residual, pinned so a change to it is a decision: an entry
    rewritten from heading to last line, sharing no long line with its old copy,
    cannot be told from a second entry."""
    name = "strategic-scan-readings.md"
    base = make_base(name)
    old = make_entry(name, "foxtrot", "2026-10-29", "2045", 5, tag="first-draft")
    new = make_entry(name, "foxtrot", "2026-10-29", "2038", 5, tag="rewritten")
    new = new.replace(BOILERPLATE, "A different closing line that shares nothing with the old copy at all.")
    out = merged(append(base, new), append(base, old))
    assert out is not None and out.count("foxtrot") >= 2 and "first-draft" in out and "rewritten" in out


# ── convergence: the shapes a SECOND sweep sees ───────────────────────────

@pytest.mark.parametrize("name", NAMES)
def test_readings_ledger_merge_re_merging_a_merged_ledger_converges(name):
    """After box 1 merges, box 2 still holds its own append and sees the merged
    store: both tails then CONTAIN entries the other has. They must collapse, not
    freeze (a rule that declined on any shared entry would wedge here)."""
    base = make_base(name)
    a_new = make_entry(name, "alpha", "2026-10-25", "0835", 3)
    b_new = make_entry(name, "echo", "2026-10-26", "0845", 4)
    c_new = make_entry(name, "bravo", "2026-10-27", "0850", 5)
    m = merged(append(base, a_new), append(base, b_new))
    assert m == append(base, a_new, b_new)
    # box 1 appends again while box 2 is still on the old store
    assert merged(append(m, c_new), append(base, b_new)) == append(base, a_new, b_new, c_new)
    # the merged text is a fixed point, and a line-prefix of the next state
    assert merged(m, m) == m
    assert merged(append(base, a_new), m) == m


def test_readings_ledger_merge_a_merged_tail_opening_shallower_does_not_swallow_the_next_entry():
    """Regression for the real-data replay: a merged tail that opens on a '## '
    entry followed by a '### ' one was split at '## ' only, gluing the second into
    the first, and the next sweep refused it against its twin."""
    name = "strategic-scan-readings.md"
    base = make_base(name)
    e1 = "## 2026-10-25T08:3x S3 fold (alpha, cc-04)\n\n" + "\n\n".join(_paras("fold")) + "\n"
    e2 = make_entry(name, "echo", "2026-10-26", "0845", 4)
    both = append(base, e1, e2)
    assert merged(both, append(base, e2)) == both
    assert merged(append(base, e2), both) == both


def test_readings_ledger_merge_converges_over_random_overlapping_tails():
    """Property: any two overlapping, shuffled appends union to the stamp-sorted
    set, byte-identical in both argument orders."""
    name = "felt-sense-readings.md"
    base = make_base(name)
    rng = random.Random(13304)
    pool = [make_entry(name, rng.choice(sorted(HOSTS)), f"2026-10-{25 + i // 6:02d}",
                       f"{rng.randrange(24):02d}{rng.randrange(6)}0", i, tag=f"t{i}") for i in range(12)]
    for _ in range(60):
        k = rng.randrange(1, 6)
        mine, theirs = rng.sample(pool, k), rng.sample(pool, rng.randrange(1, 6))
        opener = lambda es: {e.splitlines()[0] for e in es}
        if (opener(mine) & opener(theirs)) - opener(set(mine) & set(theirs)):
            continue            # a same-opener clash with different bodies: its own test
        a, b = append(base, *mine), append(base, *theirs)
        out = merged(a, b)
        assert out is not None
        want = append(base, *sorted(set(mine) | set(theirs), key=rl._ledger_order))
        # One side already holding the other's entries is a fast-forward to it,
        # untouched; anything else is the stamp-sorted union.
        assert out in (want, a, b)
        if out in (a, b):
            assert set(mine) | set(theirs) <= set(mine) or set(mine) | set(theirs) <= set(theirs)


# ── what the git union driver got wrong, and fences ────────────────────────

def test_readings_ledger_merge_blocks_sharing_a_fence_and_a_rule_stay_whole():
    """merge 10069ea4c0 (merge=union) left 19 fences where two appends held 20:
    xdiff collapsed the lines the blocks shared and interleaved them. A tail is
    carried whole here, so shared lines are never merged line by line."""
    name = "strategic-scan-readings.md"
    base = make_base(name)

    def block(hm, tag):
        return (f"### 2026-10-25T{hm}:0x (alpha, `hostname` cc-04, {tag})\n\n"
                f"Unique opening line of {tag}, long enough to count as its own text.\n\n"
                "```\n" f"command output of {tag}\n" "```\n\n---\n\n### Net\n\nverdict of " + tag + "\n")
    a, b = block("08", "first"), block("09", "second")
    out = merged(append(base, a), append(base, b))
    assert out == append(base, a, b)
    assert out.count("```") == base.count("```") + 4 and out.count("### Net") == 2


def test_readings_ledger_merge_an_opener_shaped_line_inside_a_fence_does_not_split_the_entry():
    name = "strategic-scan-readings.md"
    base = make_base(name)
    quoting = ("### 2026-10-25T08:3x (alpha, `hostname` cc-04, quotes a template)\n\n"
               "Unique prose of the quoting entry, long enough to count as its own text.\n\n"
               "```\n### 2026-01-01T00:0x (template, not an entry)\n```\n\nlast line of the quoting entry\n")
    other = make_entry(name, "echo", "2026-10-26", "0845", 4)
    out = merged(append(base, quoting), append(base, other))
    assert out == append(base, quoting, other)


def test_readings_ledger_merge_an_odd_fence_count_in_the_shared_text_does_not_flip_the_tails():
    """strategic-scan-readings has carried an ODD fence count since 10069ea4c0.
    Fence state is counted from the tail, so the stray fence in the prefix cannot
    turn every later opener into 'inside a fence'."""
    name = "strategic-scan-readings.md"
    base = make_base(name) + "\n```\nan unclosed fence left in the shared text\n"
    a = make_entry(name, "alpha", "2026-10-25", "0835", 3)
    b = make_entry(name, "echo", "2026-10-26", "0845", 4)
    assert merged(append(base, a), append(base, b)) == append(base, a, b)


def test_readings_ledger_merge_one_side_extending_the_other_is_a_fast_forward():
    name = "felt-sense-readings.md"
    base = make_base(name)
    longer = append(base, make_entry(name, "echo", "2026-10-26", "0845", 4))
    assert cm.merge_readings_ledger(base.encode(), longer.encode()) == longer.encode()
    assert cm.merge_readings_ledger(longer.encode(), base.encode()) == longer.encode()
    assert cm.merge_readings_ledger(b"", longer.encode()) == longer.encode()
    assert cm.merge_readings_ledger(longer.encode(), b"") == longer.encode()
    assert cm.merge_readings_ledger(b"", b"") == b""


# ── : the block strategic-scan-world prints opens an entry ───────

def _printed(outcome, snap, **kw):
    """What an agent appends, as strategic-scan-world prints it: the text after the LEDGER
    BLOCK / LEDGER LINE marker. Read from the producer, never copied (rb-7394)."""
    text = ssw.render_report(outcome, snap, age=0.0, ledger_owner=outcome == "COMPUTED", published=True, **kw)
    marker = "LEDGER BLOCK:\n" if outcome == "COMPUTED" else "LEDGER LINE:\n"
    return text.split(marker, 1)[1] + "\n"


def test_readings_ledger_merge_unions_the_printed_strategic_scan_block_and_line_in_bucket_order(tmp_path):
    """Producer meets consumer. One agent appends the LEDGER BLOCK and another the LEDGER LINE on two
    boxes at once; both open at a dated heading, so the union keeps both, the older ten-minute bucket
    first, whichever box is which (merged() runs both orders)."""
    snap = snap_for(tmp_path)                                    # computed 04:0x by zeta
    block = _printed("COMPUTED", snap)
    line = _printed("REUSED", snap, agent="echo", now=SSW_NOW + dt.timedelta(hours=1, minutes=12))   # 05:1x
    assert block.startswith("### 2026-10-27T04:0x (zeta, ") and line.startswith("### 2026-10-27T05:1x (echo, ")
    base = make_base("strategic-scan-readings.md")
    assert merged(append(base, line), append(base, block)) == append(base, block, line)


@pytest.mark.parametrize("opener", [
    "- ZETA 2026-11-03T03:2x (S1 from the FULL compact)",                  # agent-name bullet: the 11-03 freeze
    "- 2026-11-20T19:1x strategic-scan fire: world-scoped phases read",   # date-first bullet: the 11-20 freeze
    None,                                                                 # the printed block without its heading
])
def test_readings_ledger_merge_a_bare_bullet_tail_is_refused_beside_a_headed_one(opener, tmp_path):
    """The documented refusal that  stops the script walking into: a tail whose first line is a
    '- ' bullet reads as an edit inside the previous entry, so the concurrent pair is declined and the
    mirror freezes until a reader reconciles it. None is the shape the script printed before the fix,
    derived from the live printer by dropping its heading line."""
    name = "strategic-scan-readings.md"
    base = make_base(name)
    printed = _printed("COMPUTED", snap_for(tmp_path))
    bullet = printed.split("\n", 1)[1]
    bare = bullet if opener is None else opener + "\n" + bullet
    assert bare.startswith("- ")
    headed = make_entry(name, "alpha", "2026-10-27", "0510", 3)
    assert merged(append(base, bare), append(base, headed)) is None
    assert merged(append(base, bare), append(base, printed)) is None


# ── outcome 3: through the sweep's real merge lane ──────────────────────────

@pytest.fixture
def lane(tmp_path, monkeypatch):
    monkeypatch.delenv("MACHINE_MULTI", raising=False)
    monkeypatch.delenv("OWNERSHIP_STALE_SECONDS", raising=False)
    monkeypatch.delenv("STORAGE_BACKEND", raising=False)
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(_mod, "_merge_events_path", lambda: tmp_path / "owncloud-merge-events.jsonl")
    (tmp_path / "runtime").mkdir()
    return tmp_path


def _three_sweeps(be, f, baseline):
    """Three consecutive sweeps (the persistence threshold) as the daemon runs
    them: each feeds the baseline the previous one returned, then does the streak
    bookkeeping that prints CONFLICT-PERSISTENT."""
    all_stats = []
    for _ in range(_mod._CONFLICT_STREAK_THRESHOLD):
        stats = _new_stats()
        baseline = _mod._sync_one(be, f, dry_run=False, stats=stats,
                                  baseline_md5=baseline, multi_machine=True) or baseline
        _mod._update_conflict_streaks(stats)
        all_stats.append(stats)
    return all_stats


@pytest.mark.parametrize("name", NAMES)
def test_readings_ledger_merge_sweep_lane_converges_with_no_persistent_conflict(name, lane, capsys):
    base = make_base(name)
    mine = make_entry(name, "alpha", "2026-10-25", "0835", 3)
    peer = make_entry(name, "echo", "2026-10-26", "0845", 4)
    be = MergeBackend([(lane, "world")])
    f = lane / "readings" / name
    f.parent.mkdir()
    f.write_bytes(append(base, mine).encode())     # write_text writes CRLF on Windows
    be.s3[str(f)] = append(base, peer).encode()

    stats = _three_sweeps(be, f, _md5(base.encode()))

    assert stats[0].get("diverged_merged") == 1
    assert all("conflict_paths" not in s and not s.get("conflict_persistent") for s in stats)
    assert f.read_bytes() == be.s3[str(f)] == append(base, mine, peer).encode()
    assert "CONFLICT" not in capsys.readouterr().err
    assert be.merge_puts == [str(f)]          # one merge; sweeps 2 and 3 found it in sync


@pytest.mark.parametrize("name", NAMES)
def test_readings_ledger_merge_sweep_lane_control_without_the_handler_reproduces_the_wedge(
        name, lane, capsys, monkeypatch):
    """The matched pair. With the registration removed the same pair freezes the
    way cc-03 did on 2026-10-25: skipped every sweep, then CONFLICT-PERSISTENT.
    If this arm passed with the handler present, the test above would prove nothing."""
    monkeypatch.delitem(cm._HANDLERS, name)
    base = make_base(name)
    mine = make_entry(name, "alpha", "2026-10-25", "0835", 3)
    peer = make_entry(name, "echo", "2026-10-26", "0845", 4)
    be = MergeBackend([(lane, "world")])
    f = lane / "readings" / name
    f.parent.mkdir()
    f.write_bytes(append(base, mine).encode())     # write_text writes CRLF on Windows
    be.s3[str(f)] = append(base, peer).encode()

    stats = _three_sweeps(be, f, _md5(base.encode()))

    assert all(s.get("diverged_skipped") == 1 for s in stats)
    assert stats[0].get("last_merge_na_reason") == "not-merge-registered"
    assert stats[-1].get("conflict_persistent") == [str(f)]
    assert "CONFLICT-PERSISTENT" in capsys.readouterr().err
    assert be.merge_puts == []
    assert f.read_bytes() == append(base, mine).encode()       # neither side touched
    assert be.s3[str(f)] == append(base, peer).encode()
