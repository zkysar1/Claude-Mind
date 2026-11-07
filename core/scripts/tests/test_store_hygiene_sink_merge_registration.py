""" -- every archive sink core/config/store-hygiene.yaml can create is
merge-registered, or is named here with the reason it is not.

WHY THIS EXISTS. A rotate or compact entry in store-hygiene.yaml moves records into a
sibling <stem>-archive<suffix> file that does not exist until the first sweep creates
it. The sink is a NEW shared store, and a shared store whose basename has no entry in
coordination_merge freezes permanently at its first both-diverged 412 (guard-1055).
g-358-64 registered the script archive in the same commit as its rotation entry for
that reason. The skill stream's entry (g-333-11) shipped without one, and the sink its
first rotation created answered merge_handler_for(...) is None until g-115-13767.
Checking every sink the registry can create found seven more in that state (the six
metrics streams' sinks and the evolution log's), registered together with this test.

THE CONTRACT. A sink is accounted for when merge_handler_for resolves it, or when it
sits in INTENTIONALLY_UNREGISTERED with a reason that is true of it. Adding a rotate
entry breaks this test on purpose; the fix is a handler (guard-1816: only for a sink
that nothing but the rotation writes) or a new honest line below, never the nearest
existing reason (guard-6875). A line below that no longer matches an unregistered sink
is red too: a stale exception is a false fact the next reader inherits.

The negative half is the load-bearing half. test_the_detector_* plant the failure the
real registry does not have today, so a helper that silently matched nothing could not
keep the first test green.
"""
import copy
import fnmatch
import sys
from pathlib import Path

# parents[1] IS core/scripts: one hop, no re-descent (see
# test_telemetry_merge_registration.py for the path bug that costs).
SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import coordination_merge as cm  # noqa: E402
import jsonl_hygiene as jh  # noqa: E402


# Sinks a rotate or compact entry can create that deliberately have no handler, each with
# its reason. Keyed by the sink path the registry yields; a '*' stands for every file the
# entry's glob matches. Counts are from 2026-11-01 on one box, so re-measure before
# relying on one.
INTENTIONALLY_UNREGISTERED = {
    "world/board/*-archive.jsonl": (
        "Rotation destinations of the board channels. guard-6883 (g-358-129) records that "
        "these archives have no handler, that their only protection is locked_modify_jsonl's "
        "in-cycle refresh plus its If-Match fence, and that a handler for a rotation "
        "DESTINATION must be designed as one rather than copied from "
        "merge_rotated_board_jsonl, which takes the rotated-out slice OUT of the live file. "
        "That design is open; this line keeps the gap named."
    ),
    "agents/*/journal-archive.jsonl": (
        "The live journal is refused with evidence (g-306-118-d, the DELIBERATELY NOT "
        "REGISTERED block in coordination_merge.py: a removal path exists and the index "
        "record is mutated in place), and no journal archive exists yet (each journal held "
        "510 to 652 lines against max_lines 5000, and the measuring box had no archive "
        "file), so there is nothing to freeze. Whether a row stays unchanged once archived "
        "was not measured; the handler choice belongs to the first rotation."
    ),
}


def _sinks(registry):
    """{sink path: [registry paths that create it]} for every rotate or compact entry.

    Disabled entries count: an owner goal flips `enabled`, and the sink must already be
    handled by then. `cap` creates no archive. The sink name comes from jsonl_hygiene's
    own `_default_archive`, so the suffix has one definition.
    """
    defaults = registry.get("defaults") or {}
    sinks = {}
    for entry in registry.get("stores") or []:
        if not isinstance(entry, dict):
            continue
        cfg = {**defaults, **entry}
        if cfg.get("mode", "rotate") not in ("rotate", "compact"):
            continue
        sink = cfg.get("archive_path") or jh._default_archive(Path(cfg["path"])).as_posix()
        sinks.setdefault(sink, []).append(cfg["path"])
    return sinks


def _resolves(sink):
    # A glob sink is asked about one concrete member: the resolver never sees a '*'.
    return cm.merge_handler_for(sink.replace("*", "probe")) is not None


def _named(sink, key):
    return sink == key or ("*" in key and fnmatch.fnmatchcase(sink, key))


def _unaccounted(registry, named):
    """(sinks with neither a handler nor a name, names that cover no unhandled sink)."""
    unresolved = [s for s in _sinks(registry) if not _resolves(s)]
    missing = sorted(s for s in unresolved if not any(_named(s, k) for k in named))
    stale = sorted(k for k in named if not any(_named(s, k) for s in unresolved))
    return missing, stale


def test_every_rotation_sink_is_registered_or_named():
    missing, stale = _unaccounted(jh._load_registry(), INTENTIONALLY_UNREGISTERED)
    assert not missing, (
        "store-hygiene.yaml can create these sinks and coordination_merge has no handler "
        "for them, so each freezes at its first both-diverged 412 (guard-1055): %s. If only "
        "the rotation writes the sink, register its basename in coordination_merge._HANDLERS "
        "in the same commit as the entry (guard-1816); otherwise add a line to "
        "INTENTIONALLY_UNREGISTERED whose reason is true of that sink." % missing)
    assert not stale, (
        "INTENTIONALLY_UNREGISTERED names sinks that no rotate/compact entry leaves "
        "unhandled: %s. Delete the line; a stale reason is a false fact." % stale)
    assert all(reason.strip() for reason in INTENTIONALLY_UNREGISTERED.values())


def test_the_helper_sees_the_entries_it_must():
    # Positive control: a helper that yielded no sinks would pass the test above vacuously.
    sinks = _sinks(jh._load_registry())
    for expected in ("world/skill-evolution-archive.jsonl",
                     "world/script-evolution-archive.jsonl",
                     "world/telemetry/changelog/{machine}-{month}-archive.jsonl"):
        assert expected in sinks, expected
    assert "meta/gate-firings-archive.jsonl" not in sinks  # a `cap` entry creates no archive
    assert sinks["world/board/*-archive.jsonl"] == ["world/board/*.jsonl"]


def test_the_detector_fires_on_a_new_unhandled_entry():
    reg = copy.deepcopy(jh._load_registry())
    reg["stores"] += [
        {"path": "world/brand-new-stream.jsonl", "mode": "rotate", "enabled": True},
        {"path": "world/another-new-store.jsonl", "mode": "compact", "enabled": False},
        {"path": "world/default-mode-stream.jsonl"},  # mode comes from `defaults`: rotate
        {"path": "world/capped-only.jsonl", "mode": "cap", "enabled": True},
    ]
    missing, stale = _unaccounted(reg, INTENTIONALLY_UNREGISTERED)
    assert missing == ["world/another-new-store-archive.jsonl",
                       "world/brand-new-stream-archive.jsonl",
                       "world/default-mode-stream-archive.jsonl"]
    assert stale == []


def test_the_detector_reports_a_stale_exception():
    named = dict(INTENTIONALLY_UNREGISTERED)
    named["world/no-entry-creates-this-archive.jsonl"] = "no registry entry creates it"
    named["world/changelog-archive.jsonl"] = "this one has a handler"
    missing, stale = _unaccounted(jh._load_registry(), named)
    assert missing == []
    assert stale == ["world/changelog-archive.jsonl",
                     "world/no-entry-creates-this-archive.jsonl"]


def test_removing_the_skill_archive_registration_is_caught(monkeypatch):
    # The original omission, replayed against the real registry.
    monkeypatch.delitem(cm._HANDLERS, "skill-evolution-archive.jsonl")
    missing, stale = _unaccounted(jh._load_registry(), INTENTIONALLY_UNREGISTERED)
    assert missing == ["world/skill-evolution-archive.jsonl"]
    assert stale == []


def test_skill_archive_takes_the_handler_its_sibling_takes():
    skill = cm.merge_handler_for("world/skill-evolution-archive.jsonl")
    script = cm.merge_handler_for("world/script-evolution-archive.jsonl")
    assert skill is script
    assert skill is cm.merge_evolution_stream
    # Controls, in the same test: the live streams resolve to it and a made-up name does not.
    assert cm.merge_handler_for("world/skill-evolution.jsonl") is cm.merge_evolution_stream
    assert cm.merge_handler_for("world/script-evolution.jsonl") is cm.merge_evolution_stream
    assert cm.merge_handler_for("world/no-such-store.jsonl") is None


def test_an_evolution_sink_takes_its_live_streams_handler():
    # A rotation moves a record between the live file and its sink at an arbitrary moment,
    # so the revision-keyed handler has to follow it. The live streams' rewriters (stub
    # expiry, completion) change records in place, and a line-union would keep both states.
    checked = []
    for sink, lives in _sinks(jh._load_registry()).items():
        for live in lives:
            if live.endswith("-evolution.jsonl"):
                assert cm.merge_handler_for(sink) is cm.merge_handler_for(live), (sink, live)
                checked.append(live)
    assert {"world/script-evolution.jsonl", "world/skill-evolution.jsonl"} <= set(checked)
