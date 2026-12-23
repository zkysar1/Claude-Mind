"""Regression pins for spark_capture write-time key normalization ().

WHY THIS EXISTS. Worker Bodies append their observations to the `spark_capture`
WM slot; the reducer's aspirations-spark Phase 6.5 replays them. Schema, writer
instruction and reader ALL name the key `observation` -- so a deviant entry is
not a reader/writer disagreement, it is WRITE-TIME IMPROVISATION by an LLM
worker that reached for `lesson` / `insight` / `summary` instead. Such an entry
reads as EMPTY and its learning is dropped with no error anywhere.

The fix normalizes at the WRITE CHOKEPOINT rather than adding a reader-side
fallback chain, because a fallback list is an ENUMERATION CLAIM (guard-3970):
it asserts those are all the names, and an LLM is free to invent an 11th one
tomorrow. Enumerating the CLOSED METADATA set the schema owns holds against a
new CONTENT-key name -- an invented key is promoted, never dropped -- but that
is not immunity: an unknown METADATA key (schema growth the enumeration does
not see) is promoted INTO `observation` and CORRUPTS the entry, the dual of
the guard-3970 fallback it replaced (g-115-7812 F2). `test_promotes_an_invented_key`
discriminates the two designs against invented content keys;
`test_live_producer_keys_are_enumerated` trips a test instead when the live
producer key set diverges from the enumeration, so schema growth is caught at
CI, not at the first corrupted observation.

BOTH TWINS ARE PINNED (guard-742). `core/scripts/wm.py` is the CLI fallback;
`mind_api/src/endpoints/wm_write.py` is the LIVE daemon path. Patching one
alone is inert in production, so every fixture below runs against BOTH, and
the daemon half is executed from ITS OWN SOURCE (AST-extracted) rather than
asserted to merely exist -- a same-named function with drifted logic passes a
presence check and fails these.

Run:
  STORAGE_BACKEND=local python3 -m pytest core/scripts/tests/test_spark_capture_normalize.py -q
"""
from __future__ import annotations

import ast
import copy
import importlib.util
import re
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import wm  # noqa: E402

DAEMON_TWIN = PROJECT_ROOT / "mind_api" / "src" / "endpoints" / "wm_write.py"
WANTED = {
    "_SPARK_CAPTURE_META_KEYS",
    "_SPARK_CAPTURE_MIN_CONTENT",
    "UNATTRIBUTED_GOAL_ID",
    "_normalize_spark_capture_entry",
}


def _load_daemon_normalizer():
    """Exec the daemon twin's normalizer from its own source.

    wm_write.py cannot be imported standalone (FastAPI + per-request ctx), so
    lift exactly the three nodes under test out of its AST and exec them in a
    bare namespace. This runs the daemon's REAL logic -- drift between the
    twins shows up as a behavioural failure, not a missing-name failure.
    """
    tree = ast.parse(DAEMON_TWIN.read_text(encoding="utf-8"))
    picked = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in WANTED:
            picked.append(node)
        elif isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id in WANTED:
                    picked.append(node)
    ns: dict = {"frozenset": frozenset}
    exec(compile(ast.Module(body=picked, type_ignores=[]), str(DAEMON_TWIN), "exec"), ns)
    missing = WANTED - set(ns)
    assert not missing, (
        f"daemon twin {DAEMON_TWIN} is missing {sorted(missing)} -- the CLI twin "
        f"core/scripts/wm.py has them. Patching one twin alone is inert in "
        f"production (guard-742)."
    )
    return ns["_normalize_spark_capture_entry"]


DAEMON_NORMALIZE = _load_daemon_normalizer()
IMPLS = pytest.mark.parametrize(
    "normalize",
    [pytest.param(wm._normalize_spark_capture_entry, id="cli-wm.py"),
     pytest.param(DAEMON_NORMALIZE, id="daemon-wm_write.py")],
)

LONG = "a genuine worker observation that is comfortably past the minimum"
assert len(LONG) >= wm._SPARK_CAPTURE_MIN_CONTENT  # fixture sanity


def _entry(**extra) -> dict:
    """Production shape: the append endpoint stamps `_item_ts` on every dict
    item, so a fixture without it exercises a shape production never emits
    (guard-920)."""
    base = {
        "goal_id": "g-306-999",
        "category": "cross-box-bodies",
        "sq_trigger": None,
        "_item_ts": "2026-08-25T00:00:00",
    }
    base.update(extra)
    return base


# --- DIRECTION 1: a deviant content key IS read -----------------------------

@IMPLS
@pytest.mark.parametrize("key", ["lesson", "insight", "summary", "finding", "note"])
def test_promotes_a_deviant_content_key(normalize, key):
    item = _entry(**{key: LONG})
    assert normalize(item) == key
    assert item["observation"] == LONG
    assert item["observation_normalized_from"] == key


@IMPLS
def test_promotes_an_invented_key(normalize):
    """The property a reader-side fallback chain CANNOT have.

    `takeaway` is in no enumeration anywhere. A fallback implementation would
    return None here and drop the observation; normalizing against the closed
    METADATA set promotes it. This fixture is the design discriminator.
    """
    item = _entry(takeaway=LONG)
    assert normalize(item) == "takeaway"
    assert item["observation"] == LONG


@IMPLS
def test_promotes_the_longest_when_several_compete(normalize):
    short_but_valid = "x" * (wm._SPARK_CAPTURE_MIN_CONTENT + 1)
    item = _entry(note=short_but_valid, lesson=LONG + " and then some more text")
    assert normalize(item) == "lesson"
    assert item["observation"].startswith("a genuine worker observation")


@IMPLS
def test_promotes_when_observation_is_present_but_blank(normalize):
    """Blank-but-present must behave like absent -- it reads as empty too."""
    item = _entry(observation="   ", lesson=LONG)
    assert normalize(item) == "lesson"
    assert item["observation"] == LONG


# --- DIRECTION 2: a genuinely empty entry STAYS empty -----------------------

@IMPLS
def test_metadata_only_entry_is_left_alone(normalize):
    item = _entry()
    before = copy.deepcopy(item)
    assert normalize(item) is None
    assert item == before, "a genuinely empty entry must not be mutated"
    assert "observation" not in item


@IMPLS
def test_canonical_entry_is_a_noop(normalize):
    item = _entry(observation=LONG)
    before = copy.deepcopy(item)
    assert normalize(item) is None, "already canonical -- nothing to promote"
    assert item == before
    assert "observation_normalized_from" not in item


@IMPLS
def test_below_threshold_string_is_not_promoted(normalize):
    """Guards against promoting an incidental short scalar into content."""
    item = _entry(lesson="too short")
    assert normalize(item) is None
    assert "observation" not in item


@IMPLS
def test_metadata_keys_are_never_promoted(normalize):
    """A long metadata value must not become the observation."""
    item = _entry(category="x" * 200)
    assert normalize(item) is None
    assert "observation" not in item


@IMPLS
def test_non_dict_item_is_ignored(normalize):
    for junk in ("a bare string", 42, None, ["a", "list"]):
        assert normalize(junk) is None


# ---  F2: the key-set DIVERGENCE PIN ------------------------------
# F2's probe showed the overclaim: an unknown METADATA key (a schema growth the
# enumeration does not see) is PROMOTED INTO `observation` and corrupts the
# entry -- the dual of the guard-3970 fallback it replaced, not its absence.
# The enumeration is still the right trade (content keys are LLM-invented and
# open; metadata is schema-owned and closed), but "right trade" is not
# "immune": schema growth used to corrupt an observation silently. THIS test
# is the tripwire: it pins the key set of the LIVE producer against
# _SPARK_CAPTURE_META_KEYS (both twins) union {observation}, so the divergence
# fails a test instead of a worker's entry.
#
# The pin's own literal is the spec -- but a spec that is never checked drifts
# too, so the literal is cross-checked against the producer's OWN documented
# shape (worker-loop SKILL.md Phase 3.5's echo line) plus the one documented
# optional key (load_bearing, worker-loop SKILL.md "load_bearing" section),
# both read from disk here, never from memory.
#
# `source_goal` ( fourth finding, progress note 2026-10-15): a live
# relay keyed its routing field `source_goal` instead of `goal_id`/`goal`,
# sitting undrainable for 7 days (six hand replays on record). The twins now
# alias it into `goal_id` and enumerate it here; both are pinned below.

LIVE_PRODUCER_KEYS = {
    "goal_id",        # REQUIRED -- body-merge dedups on content hash without it
    "category",
    "observation",
    "sq_trigger",     # ROUTING key on the reducer side, never content
    "premise_carry",  # origin goal id whose defer premise this carry names ()
    "load_bearing",   # the ONE documented optional field ()
    "_item_ts",       # stamped by BOTH append endpoints, not by the writer
    "goal",           # improvised alias enumerated by  (measured)
    "source_goal",    # improvised alias enumerated by  (measured)
    "unattributed",   # : the flag stamped beside the sentinel goal_id on
                      # a key-less entry, so the missing key stays visible
}
# The two ALIAS keys are the pin's teeth against regression to the
# pre- behavior: they are absent from the producer's documented
# shape, so only the measured deviations (, this goal's fourth
# finding) explain their presence -- if the enumeration ever loses one, the
# twin-parity and alias tests below fail as well.
_ALIASES = frozenset({"goal", "source_goal"})


def _documented_producer_keys():
    """Read the live producer's own documented key set, so this test's literal
    cannot drift from the spec silently. worker-loop SKILL.md Phase 3.5 calls
    worker-capture.sh, documenting the content keys in the call's comment; the
    script fills goal_id and category itself and checks the same lane shape."""
    skill = (PROJECT_ROOT / ".claude" / "skills" / "worker-loop" / "SKILL.md").read_text(encoding="utf-8")
    m = re.search(r"worker-capture\.sh --lane spark .*?# (\{.*\})", skill)
    assert m, ("worker-loop SKILL.md's Phase 3.5 worker-capture.sh spark line moved or "
               "was removed -- update _documented_producer_keys() with the new "
               "shape deliberately")
    doc_keys = set(re.findall(r'"([A-Za-z_][A-Za-z0-9_]*)"\s*:', m.group(1)))
    spec = importlib.util.spec_from_file_location(
        "worker_capture", PROJECT_ROOT / "core" / "scripts" / "worker-capture.py")
    wc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wc)
    assert doc_keys == set(wc.LANES["spark"][1]), (
        f"the skill's documented spark keys {sorted(doc_keys)} and worker-capture.py's "
        f"lane shape {sorted(wc.LANES['spark'][1])} disagree")
    written = set(wc.build_entry("spark", "g-1-01", "c", {"observation": "x"}))
    assert "goal_id" in written, (
        f"worker-capture.py's spark entry lost its REQUIRED goal_id: {sorted(written)}")
    # goal_id is REQUIRED (see the set comment above): a producer that stops
    # writing it is a spec change this pin must be updated for, not pass.
    return written | doc_keys


def test_live_producer_keys_are_enumerated():
    """Outcome 2, literally: a test FAILS when the live producer key set
    diverges from _SPARK_CAPTURE_META_KEYS union {observation}."""
    # Both twins carry the set (guard-742): a divergence on EITHER twin
    # corrupts an observation -- the daemon one in production. The daemon
    # carries `frozenset({...})` at module level: lift the SET literal (arg 0
    # of the call), never the call itself.
    daemon_set = set(next(
        ast.literal_eval(node.value.args[0])
        for node in ast.parse(DAEMON_TWIN.read_text(encoding="utf-8")).body
        if isinstance(node, ast.Assign)
        and any(getattr(t, "id", None) == "_SPARK_CAPTURE_META_KEYS" for t in node.targets)
    ))
    cli_set = set(wm._SPARK_CAPTURE_META_KEYS)
    assert daemon_set == cli_set, (
        f"twin sets disagree: daemon={sorted(daemon_set)} cli={sorted(cli_set)}")
    allowed = LIVE_PRODUCER_KEYS
    extra = daemon_set - allowed
    missing = allowed - daemon_set - {"observation"}
    assert not extra and not missing, (
        f"live producer key set diverged from the enumeration. "
        f"daemon extra (would be CORRUPTED if written): {sorted(extra)}; "
        f"producer keys not enumerated (would be PROMOTED into observation "
        f"if written without observation): {sorted(missing)}. "
        f"If this is a SCHEMA GROWTH, add the key to "
        f"_SPARK_CAPTURE_META_KEYS in BOTH twins and to LIVE_PRODUCER_KEYS "
        f"above, deliberately.")
    # The literal is cross-checked against the spec, so the spec can't drift
    # out from under it either. The documented template names the keys the
    # WRITER emits; `load_bearing` is the one documented OPTIONAL key
    # (worker-loop SKILL.md "load_bearing" section) the template does not
    # carry; `_item_ts` and `unattributed` are stamped by the append endpoints /
    # normalizer, not the writer; and the two improvised ALIASES are measured
    # deviations, not documented producer keys. Everything else must match the
    # literal exactly.
    doc = _documented_producer_keys()
    derived = doc | {"load_bearing"} | set(_ALIASES)
    assert derived == allowed - {"_item_ts", "unattributed"}, (
        f"this test's literal drifted from worker-loop SKILL.md's documented "
        f"shape: documented+optional+aliases={sorted(derived)}, "
        f"literal minus endpoint-stamped={sorted(allowed - {'_item_ts', 'unattributed'})}. "
        f"Update LIVE_PRODUCER_KEYS deliberately.")


def test_unenumerated_metadata_key_is_the_known_hazard():
    """F2's probe, pinned as a KNOWN behavior so the hazard is on the record
    instead of rediscovered: an unenumerated metadata-looking key IS promoted.
    The enumeration is the right trade, not immunity -- this documents which
    side the miss falls on, and test_live_producer_keys_are_enumerated is the
    tripwire that keeps the miss from being live."""
    item = _entry(body_id="x" * 70)
    for impl in (wm._normalize_spark_capture_entry, DAEMON_NORMALIZE):
        case = copy.deepcopy(item)
        assert impl(case) == "body_id", (
            "unenumerated metadata key must be PROMOTED -- that is the known "
            "hazard this pin exists to keep out of the live producer shape")
        assert case["observation"] == "x" * 70
        assert case["observation_normalized_from"] == "body_id"


# --- ROUTING KEY: `goal` is metadata, and it aliases into `goal_id` ---------
# . Measured 2026-09-19/20 (zeta cc-02, alpha cc-04): 35 live
# spark_capture entries carried `goal` in place of `goal_id`, 4 of them with no
# `observation`. Two defects, one edit: (1) with `goal` outside
# _SPARK_CAPTURE_META_KEYS a long `goal` value on an observation-less entry was
# promoted INTO `observation` as content; (2) the goal_id-keyed drain and the
# Phase 6.5 batch selector never saw those entries at all.

GOAL_LIKE_LONG = "g-115-10421 a goal TITLE written under the routing key by mistake"
assert len(GOAL_LIKE_LONG) >= wm._SPARK_CAPTURE_MIN_CONTENT  # the hazard shape


def _goal_keyed(**extra) -> dict:
    """Production shape of the 35 measured entries: `goal`, no `goal_id`."""
    item = _entry()
    del item["goal_id"]
    item["goal"] = "g-306-777"
    item.update(extra)
    return item


@IMPLS
def test_goal_key_is_never_promoted_into_observation(normalize):
    """The mis-promotion hazard, literally: observation absent, `goal` long."""
    item = _goal_keyed(goal=GOAL_LIKE_LONG)
    assert normalize(item) is None
    assert "observation" not in item, "routing key promoted as CONTENT"
    assert "observation_normalized_from" not in item


@IMPLS
def test_goal_key_aliases_into_goal_id(normalize):
    item = _goal_keyed(observation=LONG)
    assert normalize(item) is None  # observation present: no content promotion
    assert item["goal_id"] == "g-306-777"
    assert item["goal_id_normalized_from"] == "goal"
    assert item["goal"] == "g-306-777", "a writer's key must be copied, not dropped"


@IMPLS
def test_goal_id_wins_when_both_keys_are_present(normalize):
    item = _entry(goal="g-306-777", observation=LONG)  # goal_id  too
    before = copy.deepcopy(item)
    assert normalize(item) is None
    assert item == before, "an entry that already carries goal_id must not be touched"


@IMPLS
def test_goal_alias_and_content_promotion_compose(normalize):
    item = _goal_keyed(lesson=LONG)
    assert normalize(item) == "lesson"
    assert item["observation"] == LONG
    assert item["goal_id"] == "g-306-777"
    assert item["goal_id_normalized_from"] == "goal"


@IMPLS
def test_blank_goal_key_is_not_aliased(normalize):
    item = _goal_keyed(goal="   ", observation=LONG)
    assert normalize(item) is None
    # : a blank `goal` is NOT a routing key, so the entry is still
    # key-less and the sentinel is stamped. The alias path must not fire.
    assert item["goal_id"] == wm.UNATTRIBUTED_GOAL_ID
    assert item["unattributed"] is True
    assert "goal_id_normalized_from" not in item


# --- : the UNATTRIBUTED sentinel on a key-less entry ---------------
# The bounded drain subtracts by goal id inside the write lock (guard-3881), so
# an entry carrying NEITHER `goal_id` NOR `goal` belongs to no replay batch and
# is never subtracted — measured live 2026-12-21 (alpha): 6 entries, none
# subtractable, aged to 206 h, and load_bearing entries are eviction-exempt so
# the cap cannot remove them either. The producer side stamps the sentinel at
# the write chokepoint: it is an ORDINARY goal id, so the replay batch selects
# it and the drain subtracts it with NO change to the in-lock predicate. It is a
# constant, never a guess — no g-token is ever inferred from prose (the measured
# residue holds 2 entries with no token and 1 with three distinct tokens, so a
# text rule attributes at most 3 of 6; only a stamp reaches all of them).

SENTINEL = wm.UNATTRIBUTED_GOAL_ID
assert SENTINEL == "UNATTRIBUTED"


def _keyless(**extra) -> dict:
    """The residue shape: no `goal_id`, no `goal`, no `source_goal`."""
    item = _entry()
    del item["goal_id"]
    item.update(extra)
    return item


@IMPLS
def test_keyless_entry_is_stamped_with_the_sentinel(normalize):
    """Outcome 1's first disjunct, literally: a key-less entry is GIVEN a goal
    key at append time — the sentinel — and flagged so provenance survives."""
    item = _keyless(observation=LONG)
    assert normalize(item) is None  # observation present: no content promotion
    assert item["goal_id"] == SENTINEL
    assert item["unattributed"] is True
    assert item["observation"] == LONG


@IMPLS
def test_keyless_entry_is_stamped_even_without_observation(normalize):
    """The stamp runs BEFORE the observation early-return, so a key-less entry
    with no content is stamped too (the shape the cap could never evict)."""
    item = _keyless()
    assert normalize(item) is None
    assert item["goal_id"] == SENTINEL
    assert item["unattributed"] is True
    assert "observation" not in item


@IMPLS
def test_stamp_never_shadows_a_real_routing_key(normalize):
    """The stamp runs AFTER aliasing: a real `goal`/`source_goal` value wins and
    is NOT replaced by the sentinel, and the entry is NOT flagged unattributed."""
    for key in ("goal", "source_goal"):
        item = _keyless(**{key: "g-306-777", "observation": LONG})
        assert normalize(item) is None
        assert item["goal_id"] == "g-306-777", f"sentinel shadowed a real {key}"
        assert "unattributed" not in item
        assert item[key] == "g-306-777", "a writer's key must be copied, not dropped"


@IMPLS
def test_a_keyed_entry_is_never_stamped(normalize):
    """An entry that already carries a routing key is never given the sentinel —
    the stamp only reaches the key-less residue. An alias rewrite (`goal` ->
    `goal_id`) is a SEPARATE normalizer step and is allowed; what this pins is
    that the sentinel goal_id and the unattributed flag never appear on a keyed
    entry."""
    for extra in ({"goal_id": "g-306-999"}, {"goal": "g-306-777"}, {"source_goal": "g-306-888"}):
        item = _keyless(**extra, observation=LONG)
        assert normalize(item) is None
        assert item["goal_id"] != SENTINEL, f"sentinel stamped on a keyed entry: {extra}"
        assert "unattributed" not in item, f"unattributed flag on a keyed entry: {extra}"


@IMPLS
@pytest.mark.parametrize("shape", ["sq_trigger_text_only", "insight_title", "content_tags"])
def test_the_three_measured_residue_shapes_are_all_given_a_key(normalize, shape):
    """Outcome 1, all three measured shapes, shape-agnostic. Each is a real
    residue shape from the live slot; none carries a routing key; after the
    normalizer every one is given the sentinel goal key. The producing goal id
    hides in the text/title/tags of each — the stamp never reads it."""
    if shape == "sq_trigger_text_only":
        # (a) sq_trigger relay, producing goal id only inside the observation
        item = _keyless(sq_trigger="sq-013", observation="found work: g-378-9999 needs an unblock")
    elif shape == "insight_title":
        # (b) normalised insight with a title, goal id at the start of the title
        item = _keyless(title="g-378-8888 lesson about detector rows", observation=LONG)
    else:
        # (c) normalised content with tags, goal id in the tags and at text start
        item = _keyless(tags=["g-374-7777", "spark"], observation="g-374-7777 relay text " + LONG)
    assert normalize(item) is None
    assert item["goal_id"] == SENTINEL, f"shape {shape} was not given a key"
    assert item["unattributed"] is True


# --- Anti-vacuity: the fixtures must actually discriminate ------------------

@IMPLS
def test_fixtures_discriminate_both_directions(normalize):
    """Per forge-skill Step 3.6 / guard-1793: assert the PER-CASE split, not a
    bare aggregate. A suite where every fixture returned the same verdict would
    have no discriminating power at all."""
    promoted = normalize(_entry(lesson=LONG))
    refused = normalize(_entry())
    assert promoted == "lesson" and refused is None, (
        "normalizer is VACUOUS -- promote and refuse produced the same verdict"
    )


def test_twins_agree_on_every_fixture():
    """Byte-level parity is owned elsewhere; this pins BEHAVIOURAL parity."""
    cases = [
        _entry(observation=LONG), _entry(lesson=LONG), _entry(takeaway=LONG),
        _entry(), _entry(lesson="short"), _entry(category="x" * 200),
        _entry(observation="  ", insight=LONG),
        #  routing-key cases
        _goal_keyed(observation=LONG), _goal_keyed(lesson=LONG),
        _goal_keyed(goal=GOAL_LIKE_LONG), _goal_keyed(goal="   ", observation=LONG),
        _entry(goal="g-306-777", observation=LONG),
        #  sentinel cases: key-less (stamped), keyed (untouched), and
        # each real routing alias (never shadowed by the sentinel)
        _keyless(observation=LONG), _keyless(), _keyless(sq_trigger="sq-013"),
        _keyless(goal="g-306-777", observation=LONG),
        _keyless(source_goal="g-306-888", observation=LONG),
    ]
    for case in cases:
        a, b = copy.deepcopy(case), copy.deepcopy(case)
        assert wm._normalize_spark_capture_entry(a) == DAEMON_NORMALIZE(b), (
            f"twins disagree on {case!r} -- one of the two is inert in production"
        )
        assert a == b, f"twins mutated {case!r} differently"


# --- INTEGRATION PATH: the TRIGGER, not just the function -------------------
# Everything above injects at the normalizer itself, which is a silent scope
# declaration: the whole dispatch layer above the injection point is
# structurally unfalsifiable by those fixtures (guard-1462). In both twins the
# normalizer is reached from cmd_append behind
# `root_slot_for_validation == "spark_capture"`. If that gate drifted -- renamed
# slot constant, reordered validation block, an early return above the call site
# -- every fixture above would still pass while the normalizer never fired in
# production. These cases cover the trigger.
#
# Helpers mirror test_wm_append_unknown_slot.py rather than introducing a second
# harness for the same path.

import io  # noqa: E402
import json as _json  # noqa: E402
import os  # noqa: E402
import tempfile  # noqa: E402
from types import SimpleNamespace  # noqa: E402

import yaml  # noqa: E402


def _init_tmp_wm(tmp: Path):
    os.environ["BODY_WM_PATH"] = str(tmp / "working-memory.yaml")
    wm.cmd_init(SimpleNamespace())


def _cli_append(slot: str, item: dict, monkeypatch):
    """Drive wm.cmd_append exactly as the CLI entry point does."""
    monkeypatch.setattr(sys, "stdin", io.StringIO(_json.dumps(item)))
    wm.cmd_append(SimpleNamespace(slot=slot))


def _slot(name: str):
    """Return the stored slot, or raise -- never return a stand-in.

    g-115-7812 F3: as written this helper FAILED SOFT. The walk
    `for part in ("slots", name)` keeps `cur` at whatever object still holds
    when neither part is present, so on a reshaped WM document it returned
    the WHOLE DOCUMENT, and a caller asserting `len(stored) == 1` passed on
    the document itself (a top-level mapping with one or more keys). That is
    tolerance without a floor: the helper swallowed exactly the shape drift
    it exists to see. The fix asserts the resolved object is a list and
    raises naming the document's top-level keys when the walk does not land.
    """
    data = yaml.safe_load(Path(os.environ["BODY_WM_PATH"]).read_text(encoding="utf-8"))
    cur = data
    for part in ("slots", name):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
    if not isinstance(cur, list):
        top_keys = sorted(data.keys()) if isinstance(data, dict) else type(data).__name__
        raise AssertionError(
            f"walk to slot {name!r} did not land on a list: got "
            f"{type(cur).__name__}; document top-level keys: {top_keys!r}. "
            f"Refusing to return a stand-in -- a caller would assert on it "
            f"and pass (g-115-7812 F3)."
        )
    return cur


def test_append_path_normalizes_a_deviant_entry(monkeypatch):
    """Goal outcome 3, literally: an entry keyed `lesson` is READ.

    Asserts the STORED entry -- not the return value -- so this fails if the
    cmd_append gate stops reaching the normalizer.
    """
    original = os.environ.get("BODY_WM_PATH")
    with tempfile.TemporaryDirectory() as tmpd:
        try:
            _init_tmp_wm(Path(tmpd))
            _cli_append("spark_capture", _entry(lesson=LONG), monkeypatch)
            stored = _slot("spark_capture")
            assert isinstance(stored, list) and len(stored) == 1
            assert stored[0]["observation"] == LONG, (
                "the append path did not normalize -- the normalizer is correct "
                "in isolation but is not being REACHED from cmd_append"
            )
            assert stored[0]["observation_normalized_from"] == "lesson"
        finally:
            if original is None:
                os.environ.pop("BODY_WM_PATH", None)
            else:
                os.environ["BODY_WM_PATH"] = original


def test_append_path_leaves_an_empty_entry_empty(monkeypatch):
    """Direction 2 through the real path: no invented observation."""
    original = os.environ.get("BODY_WM_PATH")
    with tempfile.TemporaryDirectory() as tmpd:
        try:
            _init_tmp_wm(Path(tmpd))
            _cli_append("spark_capture", _entry(), monkeypatch)
            stored = _slot("spark_capture")
            assert len(stored) == 1
            assert "observation" not in stored[0]
            assert "observation_normalized_from" not in stored[0]
        finally:
            if original is None:
                os.environ.pop("BODY_WM_PATH", None)
            else:
                os.environ["BODY_WM_PATH"] = original


def test_normalization_is_scoped_to_the_spark_capture_slot(monkeypatch):
    """The gate is slot-scoped -- this fails if `== "spark_capture"` is dropped.

    Without this, a change that normalized EVERY array slot would pass both
    cases above. That is the mutation the two positive tests cannot see.
    """
    original = os.environ.get("BODY_WM_PATH")
    with tempfile.TemporaryDirectory() as tmpd:
        try:
            _init_tmp_wm(Path(tmpd))
            _cli_append("sensory_buffer", {"lesson": LONG}, monkeypatch)
            stored = _slot("sensory_buffer")
            assert len(stored) == 1
            assert "observation" not in stored[0], (
                "normalization leaked outside spark_capture -- the cmd_append "
                "gate is no longer slot-scoped"
            )
        finally:
            if original is None:
                os.environ.pop("BODY_WM_PATH", None)
            else:
                os.environ["BODY_WM_PATH"] = original


def test_append_path_aliases_goal_into_goal_id(monkeypatch):
    """ through the real path: the STORED entry carries goal_id.

    Same shape as the deviant-content case above: assert the stored entry, so
    this fails if the cmd_append gate stops reaching the normalizer.
    """
    original = os.environ.get("BODY_WM_PATH")
    with tempfile.TemporaryDirectory() as tmpd:
        try:
            _init_tmp_wm(Path(tmpd))
            _cli_append("spark_capture", _goal_keyed(observation=LONG), monkeypatch)
            stored = _slot("spark_capture")
            assert len(stored) == 1
            assert stored[0]["goal_id"] == "g-306-777", (
                "the append path did not alias `goal` -- the normalizer is "
                "correct in isolation but is not being REACHED from cmd_append"
            )
            assert stored[0]["goal_id_normalized_from"] == "goal"
            assert stored[0]["goal"] == "g-306-777"
        finally:
            if original is None:
                os.environ.pop("BODY_WM_PATH", None)
            else:
                os.environ["BODY_WM_PATH"] = original


@pytest.mark.parametrize("shape", ["sq_trigger_text_only", "insight_title", "content_tags"])
def test_the_three_residue_shapes_are_gived_a_key_through_the_append_path(
        monkeypatch, shape):
    """Outcome 1, end to end through the REAL path: each of the three measured
    residue shapes appended to a scratch slot is given the sentinel goal key at
    append time, and the pre-fix control -- a `goal`-keyed entry appended to the
    same slot -- is NOT given the sentinel. Asserts the STORED entries, so this
    fails if the cmd_append gate stops reaching the normalizer."""
    original = os.environ.get("BODY_WM_PATH")
    with tempfile.TemporaryDirectory() as tmpd:
        try:
            _init_tmp_wm(Path(tmpd))
            if shape == "sq_trigger_text_only":
                # (a) sq_trigger relay, producing goal id only inside the text
                item = _keyless(sq_trigger="sq-013",
                                observation="found work: g-378-9999 needs an unblock")
            elif shape == "insight_title":
                # (b) normalised insight with a title, goal id at the start
                item = _keyless(title="g-378-8888 lesson about detector rows", observation=LONG)
            else:
                # (c) normalised content with tags, goal id in the tags and text
                item = _keyless(tags=["g-374-7777", "spark"],
                                observation="g-374-7777 relay text " + LONG)
            _cli_append("spark_capture", item, monkeypatch)
            # Pre-fix control: a `goal`-keyed entry appended to the same slot.
            _cli_append("spark_capture", _goal_keyed(observation=LONG), monkeypatch)
            stored = _slot("spark_capture")
            assert len(stored) == 2
            residue, control = stored
            assert residue["goal_id"] == SENTINEL, (
                f"shape {shape} was not given a key through the append path")
            assert residue["unattributed"] is True
            assert control["goal_id"] == "g-306-777", (
                "pre-fix control: a goal-keyed entry must NOT be sentinel-stamped")
            assert "unattributed" not in control
        finally:
            if original is None:
                os.environ.pop("BODY_WM_PATH", None)
            else:
                os.environ["BODY_WM_PATH"] = original
