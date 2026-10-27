"""Pins for store-cutover-check.py ( item 3).

The decision core (evaluate_roster) is pure — every fleet verdict class is
pinned here, plus the fail-closed branches that make an error unmistakable
for permission. The git-facing derive_proof is exercised only for its
error-shape contract (proven=False with a reason), not against a live repo:
the live discriminations were validated by hand on real fleet data at build
time (alpha/echo derived-proven, bravo/zeta/foxtrot correctly unproven —
2026-08-17), and a tmp-repo harness would re-test git, not this script.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

_spec = importlib.util.spec_from_file_location(
    "store_cutover_check", SCRIPTS / "store-cutover-check.py")
scc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(scc)

NOW = datetime(2026, 8, 17, 12, 0, 0)
FIELD = "utilization_seam"


def _row(**kw):
    base = {"last_active": "2026-08-17T11:00:00"}
    base.update(kw)
    return base


def fresh_stamp(days_old=1):
    return {"attested_at": (NOW - timedelta(days=days_old)).isoformat(),
            "commit": "abc123def"}


def test_derived_proof_attests_without_stamp():
    roster = {"alpha": _row()}
    proofs = {"alpha": {"proven": True, "commit": "abc123def",
                        "committed_at": "2026-08-17T10:00:00", "age_days": 0.1}}
    r = scc.evaluate_roster(roster, proofs, FIELD, NOW)
    assert r["verdict"] == "SAFE"
    assert r["attested"][0]["basis"] == "derived"


def test_stamp_rescues_unproven_box():
    roster = {"bravo": _row(**{FIELD: fresh_stamp()})}
    proofs = {"bravo": {"proven": False, "reason": "seam_not_ancestor"}}
    r = scc.evaluate_roster(roster, proofs, FIELD, NOW)
    assert r["verdict"] == "SAFE"
    assert r["attested"][0]["basis"] == "stamp"


def test_no_proof_no_stamp_is_unsafe():
    roster = {"zeta": _row()}
    proofs = {"zeta": {"proven": False, "reason": "no_iteration_commit"}}
    r = scc.evaluate_roster(roster, proofs, FIELD, NOW)
    assert r["verdict"] == "UNSAFE"
    assert r["reason"] == "unattested_or_stale_boxes"
    assert r["unattested"][0]["derivation"] == "no_iteration_commit"


def test_one_unproven_box_blocks_the_fleet():
    roster = {"alpha": _row(), "zeta": _row()}
    proofs = {"alpha": {"proven": True, "commit": "abc", "age_days": 0.1},
              "zeta": {"proven": False, "reason": "seam_not_ancestor"}}
    r = scc.evaluate_roster(roster, proofs, FIELD, NOW)
    assert r["verdict"] == "UNSAFE"
    assert len(r["attested"]) == 1 and len(r["unattested"]) == 1


def test_stale_stamp_is_unsafe():
    roster = {"echo": _row(**{FIELD: fresh_stamp(days_old=45)})}
    proofs = {"echo": {"proven": False, "reason": "iteration_commit_stale"}}
    r = scc.evaluate_roster(roster, proofs, FIELD, NOW)
    assert r["verdict"] == "UNSAFE"
    assert r["stale"][0]["age_days"] > scc.ATTESTATION_MAX_AGE_DAYS


def test_unparseable_stamp_is_unsafe():
    roster = {"echo": _row(**{FIELD: {"attested_at": "not-a-date"}})}
    proofs = {"echo": {"proven": False, "reason": "x"}}
    r = scc.evaluate_roster(roster, proofs, FIELD, NOW)
    assert r["verdict"] == "UNSAFE"
    assert r["unattested"][0]["reason"] == "unparseable attested_at"


def test_empty_roster_is_unsafe_not_vacuous_safe():
    r = scc.evaluate_roster({}, {}, FIELD, NOW)
    assert r["verdict"] == "UNSAFE"
    assert r["reason"] == "empty_roster"


def test_retired_agent_skipped_not_blocking():
    roster = {"alpha": _row(),
              "ghost": _row(retired_at="2026-07-01T00:00:00")}
    proofs = {"alpha": {"proven": True, "commit": "abc", "age_days": 0.1}}
    r = scc.evaluate_roster(roster, proofs, FIELD, NOW)
    assert r["verdict"] == "SAFE"
    assert r["retired_skipped"] == ["ghost"]


def test_unreadable_shard_is_unsafe():
    roster = {"alpha": "corrupt-string-not-dict"}
    r = scc.evaluate_roster(roster, {}, FIELD, NOW)
    assert r["verdict"] == "UNSAFE"
    assert r["unattested"][0]["reason"] == "unreadable shard"


def test_derived_outranks_stamp_when_both_present():
    roster = {"alpha": _row(**{FIELD: fresh_stamp()})}
    proofs = {"alpha": {"proven": True, "commit": "def456", "age_days": 0.2}}
    r = scc.evaluate_roster(roster, proofs, FIELD, NOW)
    assert r["attested"][0]["basis"] == "derived"


def test_registry_carries_the_utilization_cutover():
    cfg = scc.STORES["utilization"]
    assert cfg["seam_commit"].startswith("0c0bb0073")
    assert cfg["field"] == "utilization_seam"
    assert "core/scripts/retrieve.py" in cfg["consumers"]
    assert "mind_api/src/world/reasoning_bank.py" in cfg["consumers"]
    assert not any("tests/" in c for c in cfg["consumers"])


def test_registry_carries_the_gzip_cutover():
    """: the transport-gzip seam. Consumers are the READER files (the
    backend, the sync layer, the codec, and every raw get_object reader routed
    through it) — the writer flag names env-ids, so the flag field is reporting
    only, exactly like the utilization entry."""
    cfg = scc.STORES["gzip"]
    assert cfg["seam_commit"].startswith("ad2ae3207")
    assert cfg["field"] == "owncloud_gzip_seam"
    assert cfg["flag"] == "OWNCLOUD_GZIP_STORES"
    for c in ("core/scripts/_owncloud_codec.py", "core/scripts/owncloud_backend.py",
              "core/scripts/owncloud_sync.py",
              "mind_api/src/endpoints/aspirations_write.py"):
        assert c in cfg["consumers"], c
    assert not any("tests/" in c for c in cfg["consumers"])
    # Every consumer path exists in the tree — a renamed reader would silently
    # make the byte-identity diff vacuous.
    from _paths import PROJECT_ROOT
    for c in cfg["consumers"]:
        assert (PROJECT_ROOT / c).is_file(), c


def test_registry_carries_the_composite_cutover():
    """ U4a: the composite layout of world/aspirations.jsonl. Consumers are the
    READER files (the backend's join, the two raw readers of the queue key, the sync
    layer's `.composite` exclusion and the composite module itself). The writer flag
    names env-ids, so `flag` is reporting only, exactly like the gzip entry; it is pinned
    to the name the WRITER reads, because a typo here would report a flag nothing
    consults. The sha is a 40-char literal and the entry declares seam_symbols, which is
    what lets a downstream repository prove on routing alone (g-358-226)."""
    import _owncloud_composite as composite
    cfg = scc.STORES["composite"]
    seam = cfg["seam_commit"]
    assert seam.startswith("0913fcd2c5")
    assert len(seam) == 40 and all(c in "0123456789abcdef" for c in seam)
    assert cfg["field"] == "owncloud_composite_seam"
    assert cfg["flag"] == composite.FLAG_ENV == "OWNCLOUD_COMPOSITE_STORES"
    assert cfg["seam_symbols"]
    for c in ("core/scripts/_owncloud_composite.py", "core/scripts/owncloud_backend.py",
              "core/scripts/owncloud_sync.py", "core/scripts/worker_stall.py",
              "mind_api/src/endpoints/aspirations_write.py"):
        assert c in cfg["consumers"], c
    assert not any("tests/" in c for c in cfg["consumers"])
    from _paths import PROJECT_ROOT
    for c in cfg["consumers"]:
        assert (PROJECT_ROOT / c).is_file(), c


def _composite_texts():
    from _paths import PROJECT_ROOT
    return {c: (PROJECT_ROOT / c).read_text(encoding="utf-8")
            for c in scc.STORES["composite"]["consumers"]}


def test_composite_seam_symbols_route_every_consumer_and_say_which_symbol():
    """Positive control over the files as they sit in the tree. Every consumer routes to a
    declared symbol, and WHICH symbol carries each file is the one that file really uses,
    so a verdict is attributable and a symbol that matched by accident would show here."""
    specs = scc._symbol_specs(scc.STORES["composite"]["seam_symbols"])
    got = {c: scc._calls_any_symbol(t, specs, c) for c, t in _composite_texts().items()}
    assert got == {
        "core/scripts/_owncloud_composite.py": "read_whole",
        "core/scripts/owncloud_backend.py": "read_whole",
        "core/scripts/owncloud_sync.py": ".composite",
        "core/scripts/worker_stall.py": "decode_whole",
        "mind_api/src/endpoints/aspirations_write.py": "decode_whole",
    }


def test_composite_seam_goes_red_when_any_one_reader_is_reverted():
    """Injected defects, one per consumer (guard-6244: a gate that cannot go red on a revert is
    a permanent pass). Each edit reverts exactly the seam in one file and must leave that file
    unrouted; the control edit leaves the seam alone and must still route."""
    specs = scc._symbol_specs(scc.STORES["composite"]["seam_symbols"])
    texts = _composite_texts()

    def routes(path, *edits):
        text = texts[path]
        for old, new in edits:
            assert text.count(old) >= 1, (path, old)   # the defect must really change the file
            text = text.replace(old, new)
        assert text != texts[path]
        return scc._calls_any_symbol(text, specs, path)

    # the backend join every mirror-routed consumer reaches
    assert routes("core/scripts/owncloud_backend.py",
                  ("_composite.read_whole(", "_composite.legacy_whole(")) is None
    # the two raw readers of the queue key (the second binds the seam through an alias)
    assert routes("core/scripts/worker_stall.py",
                  ("decode_whole(", "decode_response(")) is None
    assert routes("mind_api/src/endpoints/aspirations_write.py",
                  ("_decode_whole(", "_codec_decode_response(")) is None
    # the sync layer carries its half as a literal, and the exclusion is a line of a set
    sync_line = '    ".composite",\n'
    assert texts["core/scripts/owncloud_sync.py"].count(sync_line) == 1
    assert routes("core/scripts/owncloud_sync.py", (sync_line, "")) is None
    # the module that defines both joins
    assert routes("core/scripts/_owncloud_composite.py",
                  ("def read_whole(", "def read_all("),
                  ("def decode_whole(", "def decode_all(")) is None
    # control: an edit that leaves the seam alone still routes
    assert routes("core/scripts/worker_stall.py",
                  ("def _read_queue_lines(", "def _read_queue_lines_x(")) == "decode_whole"


def test_registry_carries_the_deletion_record_cutover():
    """Tree-conservation plan, Phase 3 item 3b. world-delete.sh --apply waits for this store
    and names it by string, so a rename here would leave --apply refused with argparse's
    'invalid choice' as its only clue. The seam is the commit where owncloud_sync.py CALLS
    the record's reader: one call-kind symbol, and no name-kind spec (guard-6244)."""
    from _paths import PROJECT_ROOT
    cfg = scc.STORES["deletion_record"]
    seam = cfg["seam_commit"]
    assert seam.startswith("4113607360")
    assert len(seam) == 40 and all(c in "0123456789abcdef" for c in seam)
    assert cfg["field"] == "deletion_record_seam"
    assert cfg["per_body_carriers"] is True
    assert scc._symbol_specs(cfg["seam_symbols"]) == [("withhold_push", "call", None)]
    assert cfg["consumers"] == ["core/scripts/owncloud_sync.py"]
    for c in cfg["consumers"]:
        assert (PROJECT_ROOT / c).is_file(), c
    wd = (PROJECT_ROOT / "core/scripts/world_delete.py").read_text(encoding="utf-8")
    assert '"--store", "deletion_record"' in wd


def test_deletion_record_seam_goes_red_when_the_withhold_call_is_reverted():
    """Why the reader moved to _deletion_record.py: the call predicate also matches a def
    line, so with the def beside the call a reverted call still read as routed. Positive
    control on the file as it sits; reverting the call must leave it unrouted (a def moved
    back into the file fails here too); an edit beside the call must still route."""
    from _paths import PROJECT_ROOT
    path = "core/scripts/owncloud_sync.py"
    specs = scc._symbol_specs(scc.STORES["deletion_record"]["seam_symbols"])
    text = (PROJECT_ROOT / path).read_text(encoding="utf-8")
    assert scc._calls_any_symbol(text, specs, path) == "withhold_push"
    call = "_deletion_record.withhold_push("
    assert text.count(call) == 1
    assert scc._calls_any_symbol(text.replace(call, "_deletion_record.legacy_push("),
                                 specs, path) is None
    control = text.replace("HONORS_DELETION_RECORD = True", "HONORS_DELETION_RECORD = 1")
    assert control != text
    assert scc._calls_any_symbol(control, specs, path) == "withhold_push"


def test_gzip_still_routes_the_raw_reader_that_swapped_to_decode_whole():
    """ U3 swapped aspirations_write's raw decode_response call for decode_whole (the
    codec's decode plus the composite join). Without a scoped spec for it the gzip entry loses
    that consumer the moment U3 reaches origin/main, and the fleet-level veto then reads UNSAFE
    for a seam nothing reverted (measured at HEAD before the fix: the file matched no gzip
    symbol). The spec is scoped to that one file so it cannot soften another consumer, and a
    revert of the swap must still go red."""
    from _paths import PROJECT_ROOT
    cfg = scc.STORES["gzip"]
    path = "mind_api/src/endpoints/aspirations_write.py"
    specs = scc._symbol_specs(cfg["seam_symbols"])
    assert ("decode_whole", "call", frozenset({path})) in specs
    text = (PROJECT_ROOT / path).read_text(encoding="utf-8")
    assert scc._calls_any_symbol(text, specs, path) == "decode_whole"
    # revert: the raw read comes back with no codec decode at all
    assert "_decode_whole(" in text
    assert scc._calls_any_symbol(text.replace("_decode_whole(", "_plain_read("), specs, path) is None
    # the exemption is that file's alone
    assert scc._calls_any_symbol("x = decode_whole(be, k, o)\n", specs,
                                 "core/scripts/owncloud_sync.py") is None


def test_local_box_veto_blocks_an_otherwise_safe_fleet():
    """The defect  closed on 2026-08-18: every roster proof is
    AGENT-keyed, so a Body on a box that is behind reads SAFE off a sibling
    Body's commit. Measured on cc-07 (27 behind, alpha 'proven' by a cc-04
    commit). The local box now vetoes."""
    roster = {"alpha": _row()}
    proofs = {"alpha": {"proven": True, "commit": "abc", "age_days": 0.1}}
    r = scc.evaluate_roster(roster, proofs, FIELD, NOW,
                            local={"seam_present": False,
                                   "reason": "seam_not_ancestor_of_HEAD"})
    assert r["verdict"] == "UNSAFE"
    assert r["reason"] == "local_box_not_reader_capable"
    assert r["local_box"]["reason"] == "seam_not_ancestor_of_HEAD"


def test_local_box_present_keeps_safe_and_is_surfaced():
    roster = {"alpha": _row()}
    proofs = {"alpha": {"proven": True, "commit": "abc", "age_days": 0.1}}
    r = scc.evaluate_roster(roster, proofs, FIELD, NOW,
                            local={"seam_present": True, "hostname": "cc-07"})
    assert r["verdict"] == "SAFE"
    assert r["local_box"]["hostname"] == "cc-07"


def test_local_omitted_preserves_the_roster_only_shape():
    """Backward compatibility: local=None is the pre-wiring contract, and the
    key must be ABSENT rather than null so a caller cannot mistake 'not
    checked' for 'checked and empty'."""
    roster = {"alpha": _row()}
    proofs = {"alpha": {"proven": True, "commit": "abc", "age_days": 0.1}}
    r = scc.evaluate_roster(roster, proofs, FIELD, NOW)
    assert r["verdict"] == "SAFE"
    assert "local_box" not in r


def test_local_veto_does_not_mask_a_peer_failure():
    roster = {"alpha": _row(), "zeta": _row()}
    proofs = {"alpha": {"proven": True, "commit": "abc", "age_days": 0.1},
              "zeta": {"proven": False, "reason": "seam_not_ancestor"}}
    r = scc.evaluate_roster(roster, proofs, FIELD, NOW,
                            local={"seam_present": False})
    assert r["verdict"] == "UNSAFE"
    assert r["reason"] == "unattested_or_stale_boxes"


def test_local_veto_does_not_mask_empty_roster():
    r = scc.evaluate_roster({}, {}, FIELD, NOW, local={"seam_present": False})
    assert r["verdict"] == "UNSAFE"
    assert r["reason"] == "empty_roster"


def test_cmd_check_actually_wires_the_local_report(monkeypatch, capsys):
    """The defect was a WIRING gap, not a missing capability: _local_report()
    was correct and complete from day one and cmd_check never called it
    (guard-1943 — pinning the writer says nothing about the wiring). This test
    fails if the call site is removed even though every pure test above still
    passes."""
    calls = []

    def fake_local(seam, consumers, symbol=None):
        calls.append((seam, tuple(consumers), symbol))
        return {"seam_present": False, "reason": "seam_not_ancestor_of_HEAD"}

    monkeypatch.setattr(scc, "_local_report", fake_local)
    monkeypatch.setattr(scc, "_fetch_origin_main", lambda: True)
    monkeypatch.setattr(scc, "_read_team_state",
                        lambda: ({"agent_status": {"alpha": _row()}}, None))
    monkeypatch.setattr(scc, "derive_proof",
                        lambda a, s, c, **kw: {"proven": True, "commit": "abc",
                                               "committed_at": "2026-08-18T00:00:00",
                                               "age_days": 0.1})
    monkeypatch.setattr(scc, "_fetch_worker_refs", lambda: True)
    monkeypatch.setattr(scc, "_head_commit", lambda: "deadbee")

    rc = scc.cmd_check(scc.STORES["utilization"])
    out = json.loads(capsys.readouterr().out)

    assert calls, "_local_report was never called — the veto is unwired"
    assert rc == 2, "a non-reader-capable local box must exit UNSAFE"
    assert out["verdict"] == "UNSAFE"
    assert out["reason"] == "local_box_not_reader_capable"
    assert out["local_box"]["head"] == "deadbee"
    assert out["local_box"]["hostname"]


def test_derive_proof_error_shape_on_bogus_agent():
    # An agent dir that has never existed on origin/main must come back
    # proven=False with a reason, never an exception (fail-closed contract).
    out = scc.derive_proof("no-such-agent-zzz",
                           scc.STORES["utilization"]["seam_commit"],
                           ["core/scripts/retrieve.py"])
    assert out["proven"] is False
    assert "reason" in out


# --- seam_symbol: the content predicate absorbed from gate-firings ---------
#
# These pins came over WITH the gate-firings cutover when  folded its
# 279-line implementation into this engine (). They are kept verbatim
# in intent because the two marked MUTATION PROOFs are the reason the predicate
# is shaped the way it is — both describe states in which a cheaper check
# reports the hazard as resolved, which is the false all-clear this whole gate
# exists to prevent. Deleting the old file without carrying these forward would
# have retired the evidence and kept the code.

GF = "gate_firings"
SYM = "firings_paths"
# The PRODUCTION arg shape (guard-920): every real call site passes
# cfg.get("seam_symbols"), which is a LIST. A bare string still normalizes —
# pinned separately below — but the pins that stand in for production must use
# the shape production actually uses.
SYMS = [SYM]


class _Proc:
    def __init__(self, rc=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = rc, stdout, stderr


def _tmp_consumers(tmp_path, monkeypatch, body_for):
    """Lay the store's consumers down under a tmp PROJECT_ROOT.

    Also stubs _git so ancestry and the origin/main byte-diff both pass — the
    point of these tests is the symbol predicate, so the two git gates before
    it must not be what decides the outcome.
    """
    cfg = scc.STORES[GF]
    for rel in cfg["consumers"]:
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body_for(rel), encoding="utf-8")
    monkeypatch.setattr(scc, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(scc, "_git", lambda *a, **k: _Proc(0, ""))
    return cfg


def test_symbol_check_requires_a_CALL_not_merely_an_import(tmp_path, monkeypatch):
    """MUTATION PROOF: fails if the check greps for the bare symbol.

    An `import firings_paths` that nothing calls leaves the consumer reading
    the legacy filename -- pre-seam behavior -- while a symbol grep still
    succeeds. That is the precise state this gate exists to detect, so a naive
    `SYM in text` implementation reports the hazard as resolved.
    """
    cfg = _tmp_consumers(
        tmp_path, monkeypatch,
        lambda rel: f"from _gate_log import {SYM}\n"
                    "rows = read(META / 'gate-firings.jsonl')\n")
    r = scc._local_report(cfg["seam_commit"], cfg["consumers"], SYMS)
    assert r["seam_present"] is False
    assert r["reason"] == "consumers_do_not_route_to_any_seam_symbol"
    assert set(r["missing"]) == set(cfg["consumers"])


def test_a_comment_mentioning_the_symbol_does_not_count_as_a_call(tmp_path, monkeypatch):
    """MUTATION PROOF: fails if comments are not stripped before the call check.

    Not hypothetical: two of the three real consumers carry a comment
    containing `firings_paths(` to explain the seam above the call. Revert the
    call and leave the comment -- a plausible bad refactor -- and an
    uncommented check reports the seam present. Same referent trap as
    guard-1685: the token survives its own removal.
    """
    cfg = _tmp_consumers(
        tmp_path, monkeypatch,
        lambda rel: f"# resolved via {SYM}() rather than a hardcoded filename\n"
                    "rows = read(META / 'gate-firings.jsonl')\n")
    r = scc._local_report(cfg["seam_commit"], cfg["consumers"], SYMS)
    assert r["seam_present"] is False
    assert set(r["missing"]) == set(cfg["consumers"])


def test_symbol_check_passes_when_consumers_call_it(tmp_path, monkeypatch):
    cfg = _tmp_consumers(
        tmp_path, monkeypatch,
        lambda rel: f"from _gate_log import {SYM}\n"
                    f"rows = [r for p in {SYM}(META) for r in parse(p)]\n")
    r = scc._local_report(cfg["seam_commit"], cfg["consumers"], SYMS)
    assert r["seam_present"] is True


def test_missing_consumer_file_is_unreadable_not_silently_ok(tmp_path, monkeypatch):
    cfg = scc.STORES[GF]
    monkeypatch.setattr(scc, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(scc, "_git", lambda *a, **k: _Proc(0, ""))
    r = scc._local_report(cfg["seam_commit"], cfg["consumers"], SYMS)
    assert r["seam_present"] is False
    assert {u["consumer"] for u in r["unreadable"]} == set(cfg["consumers"])


def _local_ancestry_git(rc):
    """Stub _git so ONLY `merge-base --is-ancestor` carries the code under test.

    The local lane needs the same two-code discrimination as `_prove_commit`
    (g-358-190): an operator standing on a downstream box whose repository
    lacks this world's hardcoded seam sha was told the seam was 'not an
    ancestor of HEAD' — i.e. to pull something that does not exist.
    """
    def fake(*args, **kw):
        if args[0] == "merge-base":
            return _Proc(rc, "",
                         "" if rc in (0, 1)
                         else f"fatal: Not a valid commit name {args[2]}")
        return _Proc(0, "")
    return fake


def test_local_lane_rc1_keeps_the_original_HEAD_reason(tmp_path, monkeypatch):
    """POSITIVE CONTROL. A genuine 'not an ancestor of HEAD' is actionable
    (pull) and its reason must be unchanged by the discrimination."""
    cfg = scc.STORES[GF]
    monkeypatch.setattr(scc, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(scc, "_git", _local_ancestry_git(1))
    r = scc._local_report(cfg["seam_commit"], cfg["consumers"], SYMS)
    assert r["seam_present"] is False
    assert r["reason"] == "seam_not_ancestor_of_HEAD"
    assert "git_rc" not in r


def test_local_lane_rc128_reports_the_seam_object_as_absent(tmp_path, monkeypatch):
    """The downstream case. Same defect as _prove_commit's, same file — fixing
    only the remote lane would leave the identical misreport on the box the
    operator is actually standing on (guard-3080: fix the property, not the
    instance)."""
    cfg = scc.STORES[GF]
    monkeypatch.setattr(scc, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(scc, "_git", _local_ancestry_git(128))
    r = scc._local_report(cfg["seam_commit"], cfg["consumers"], SYMS)
    assert r["seam_present"] is False
    assert r["reason"] == "seam_object_absent"
    assert r["git_rc"] == 128
    assert r["seam"] == cfg["seam_commit"][:9]
    assert "Not a valid commit name" in r["git_error"]


def test_a_store_without_seam_symbols_is_unaffected(tmp_path, monkeypatch):
    """The predicate is OPT-IN: a store declaring no seam_symbols keeps
    byte-identity as its SOLE predicate and must not start being gated by the
    symbol check — a silent tightening of an unrelated cutover would be exactly
    the drift this migration must avoid.

    SUBJECT HISTORY — read before re-pointing this again. It was `utilization`
    until g-358-28, then `gzip` until g-358-95; both re-points happened because
    the store then DECLARED symbols, which each time was the point of the
    change. As of g-358-95 EVERY store in the registry declares symbols, so
    there is no real exemplar left and the subject is now a SYNTHETIC fixture.
    That is deliberate: the fail-closed opt-in default is a property of the
    CODE, not of whichever store happens not to have opted in yet, and pinning
    it to a live store is what made this test need re-pointing twice. Do not
    delete it for want of a real subject — a registry with no un-opted store is
    precisely when nothing else covers this path."""
    monkeypatch.setattr(scc, "PROJECT_ROOT", tmp_path)   # no consumer files
    monkeypatch.setattr(scc, "_git", lambda *a, **k: _Proc(0, ""))
    cfg = {"seam_commit": "0" * 40,
           "consumers": ["core/scripts/does-not-matter.py"]}
    assert "seam_symbols" not in cfg
    r = scc._local_report(cfg["seam_commit"], cfg["consumers"],
                          cfg.get("seam_symbols"))
    # seam_present despite the consumer file being absent from PROJECT_ROOT:
    # with no symbols declared the symbol loop never runs, which IS the opt-in
    # default under test. A store that HAD declared symbols would fail here on
    # the unreadable consumer.
    assert r["seam_present"] is True


def test_every_registry_store_declares_seam_symbols():
    """Companion to the pin above (). The synthetic fixture proves the
    CODE path; this proves the REGISTRY has in fact fully opted in, so a future
    store added without symbols is a deliberate choice someone must make rather
    than an oversight this suite stays silent about."""
    missing = [k for k, v in scc.STORES.items() if not v.get("seam_symbols")]
    assert missing == [], (
        f"stores without seam_symbols: {missing} — byte-identity across every "
        f"consumer is their sole predicate, which is unsatisfiable on a tier "
        f"that moves (guard-5488). Declare symbols, or record why not.")


def test_registry_carries_the_gate_firings_cutover():
    cfg = scc.STORES[GF]
    assert cfg["field"] == "gate_firings_seam"
    assert cfg["flag"] == "GATE_FIRINGS_SEGMENTED"
    assert cfg["seam_symbols"] == SYMS
    assert len(cfg["seam_commit"]) == 40
    assert [Path(c).name for c in cfg["consumers"]] == [
        "gate-stats.py", "gate-retirement-eval.py", "override-ledger-consume.py"]


def test_the_real_consumers_still_call_the_seam_on_this_tree():
    """Regression floor against the LIVE tree, carried over unchanged.

    The three consumers genuinely call the seam AND carry prose about it, so
    this fails if comment-stripping ever eats the call itself. This is the one
    pin here that reads real files rather than fixtures, deliberately.
    """
    cfg = scc.STORES[GF]
    r = scc._local_report(cfg["seam_commit"], cfg["consumers"], SYMS)
    assert r["seam_present"] is True, r


def test_origin_main_losing_the_symbol_vetoes_an_otherwise_SAFE_fleet(monkeypatch, capsys):
    """The hole byte-identity CANNOT see, and the reason _symbol_report exists.

    derive_proof proves an agent matches origin/main; _local_report proves this
    box matches origin/main. Both are RELATIVE. If main itself reverted the
    call, every box matches a broken main and the whole fleet reports proven —
    and ancestry cannot notice, because the seam commit stays an ancestor of a
    commit that reverts it. Without the fleet-level veto this run is SAFE.
    """
    monkeypatch.setattr(scc, "_fetch_origin_main", lambda: True)
    monkeypatch.setattr(scc, "_read_team_state",
                        lambda: ({"agent_status": {"alpha": _row()}}, None))
    monkeypatch.setattr(scc, "derive_proof",
                        lambda a, s, c, **kw: {"proven": True, "commit": "abc",
                                               "committed_at": "2026-08-18T00:00:00",
                                               "age_days": 0.1})
    monkeypatch.setattr(scc, "_fetch_worker_refs", lambda: True)
    monkeypatch.setattr(scc, "_local_report",
                        lambda s, c, sym=None: {"seam_present": True})
    monkeypatch.setattr(scc, "_head_commit", lambda: "deadbee")
    monkeypatch.setattr(scc, "_symbol_report",
                        lambda sym, cons, ref: {"symbol_present": False,
                                                "symbol": sym, "ref": ref,
                                                "ok": [], "missing": list(cons),
                                                "unreadable": []})
    rc = scc.cmd_check(scc.STORES[GF])
    out = json.loads(capsys.readouterr().out)
    assert rc == 2
    assert out["verdict"] == "UNSAFE"
    assert out["reason"] == "origin_main_does_not_call_the_seam_symbols"
    assert out["seam_symbols"]["missing"]


def test_unattested_entry_surfaces_which_consumer_diverged():
    """The verdict must say WHICH consumer diverged, not just that one did.

    derive_proof computes diff_files and the examined commit; the roster verdict
    dropped both and reported only the reason. Measured on the utilization
    cutover (2026-08-18): three agents came back `consumers_diverge_from_main`
    and identifying that all three diverged on the SAME single file required a
    hand-run `git diff <agent-commit> origin/main -- <17 consumers>` per agent.
    The evidence was already in the proof dict.
    """
    roster = {"bravo": _row()}
    proofs = {"bravo": {"proven": False, "reason": "consumers_diverge_from_main",
                        "commit": "5a9f656c4",
                        "diff_files": ["core/scripts/_utilization_store.py"]}}
    r = scc.evaluate_roster(roster, proofs, FIELD, NOW)
    entry = r["unattested"][0]
    assert entry["derivation"] == "consumers_diverge_from_main"
    assert entry["derivation_diff_files"] == ["core/scripts/_utilization_store.py"]
    assert entry["derivation_commit"] == "5a9f656c4"


def test_stale_stamp_entry_keeps_both_ages_distinct():
    """The stamp's age and the examined commit's age are different quantities.

    They would silently collide on one `age_days` key; the derivation copy is
    prefixed so a reader cannot mistake 'your stamp is 40 days old' for 'the
    commit I looked at is 40 days old'.
    """
    roster = {"zeta": _row(**{FIELD: fresh_stamp(days_old=99)})}
    proofs = {"zeta": {"proven": False, "reason": "iteration_commit_stale",
                       "commit": "deadbeef1", "age_days": 42.0}}
    r = scc.evaluate_roster(roster, proofs, FIELD, NOW)
    entry = r["stale"][0]
    assert entry["age_days"] == 99.0
    assert entry["derivation_age_days"] == 42.0


def test_derivation_detail_is_absent_when_the_proof_carries_none():
    """No invented keys: a proof with only a reason yields only a reason."""
    roster = {"echo": _row()}
    proofs = {"echo": {"proven": False, "reason": "no_iteration_commit"}}
    r = scc.evaluate_roster(roster, proofs, FIELD, NOW)
    entry = r["unattested"][0]
    assert entry["derivation"] == "no_iteration_commit"
    assert not [k for k in entry if k.startswith("derivation_")]


def _proof_git(monkeypatch, *, commit="feedfacecafe", ancestor_rc=0,
               diff_out="", days_old=1):
    """Drive derive_proof's three git calls independently of a real repo."""
    when = (datetime.now() - timedelta(days=days_old)).isoformat()

    def fake_git(*args, **kw):
        if args[0] == "log":
            return _Proc(0, f"{commit}|{when}\n")
        if args[0] == "merge-base":
            return _Proc(ancestor_rc, "")
        if args[0] == "diff":
            return _Proc(0, diff_out)
        return _Proc(0, "")

    monkeypatch.setattr(scc, "_git", fake_git)


def test_derived_proof_needs_ancestry_AND_consumer_identity(monkeypatch):
    """The third fixture pin outcome (a) names: CONSUMER-MISMATCH.

    Ancestry alone is not proof. A box can carry the seam commit and still be
    running different consumer bytes — an uncommitted revert, a cherry-pick, a
    half-applied merge. Ancestry says "you HAVE the commit", never "you are
    RUNNING what it landed", so proof requires both and this pin fails if the
    identity half is ever dropped for the cheaper ancestry check.
    """
    cfg = scc.STORES[GF]
    _proof_git(monkeypatch, diff_out="core/scripts/gate-stats.py\n")
    out = scc.derive_proof("alpha", cfg["seam_commit"], cfg["consumers"])
    assert out["proven"] is False
    assert out["reason"] == "consumers_diverge_from_main"
    assert out["diff_files"] == ["core/scripts/gate-stats.py"]


def test_derived_proof_refuses_when_the_seam_is_not_an_ancestor(monkeypatch):
    cfg = scc.STORES[GF]
    _proof_git(monkeypatch, ancestor_rc=1)
    out = scc.derive_proof("alpha", cfg["seam_commit"], cfg["consumers"])
    assert out["proven"] is False
    assert out["reason"] == "seam_not_ancestor"


def test_derived_proof_attests_with_ancestry_and_identity(monkeypatch):
    """The happy path outcome (a) calls 'attests with ZERO agent action'."""
    cfg = scc.STORES[GF]
    _proof_git(monkeypatch)
    out = scc.derive_proof("alpha", cfg["seam_commit"], cfg["consumers"])
    assert out["proven"] is True
    assert out["commit"] == "feedfacec"


def test_derived_proof_expires_with_the_commit_it_cites(monkeypatch):
    """A proof is only as fresh as the commit it cites (ATTESTATION_MAX_AGE_DAYS).

    Without this a box that pulled the seam once and went dormant a year ago
    still reads proven, which is the same permanent-permission defect the stale
    STAMP check exists to prevent — the derived path must not reintroduce it.
    """
    cfg = scc.STORES[GF]
    _proof_git(monkeypatch, days_old=scc.ATTESTATION_MAX_AGE_DAYS + 1)
    out = scc.derive_proof("alpha", cfg["seam_commit"], cfg["consumers"])
    assert out["proven"] is False
    assert out["reason"] == "iteration_commit_stale"


def test_unreadable_roster_is_unsafe(monkeypatch, capsys):
    """Fail-CLOSED. A read that errored has not shown the fleet carries the seam.

    Carried over from the gate-firings file: this branch lives in cmd_check
    (not in the pure evaluate_roster core), so none of the pure tests above
    reach it. It was the second of the two 'natural implementation returns SAFE
    having checked nothing' traps that file was written around.
    """
    monkeypatch.setattr(scc, "_fetch_origin_main", lambda: True)
    monkeypatch.setattr(scc, "_read_team_state",
                        lambda: ({}, "daemon unreachable"))
    rc = scc.cmd_check(scc.STORES[GF])
    out = json.loads(capsys.readouterr().out)
    assert rc == 2
    assert out["verdict"] == "UNSAFE"
    assert out["reason"] == "roster_unreadable"
    assert "daemon unreachable" in out["detail"]


def test_attest_refuses_when_the_local_seam_is_absent(monkeypatch, capsys):
    """Attesting is a claim about THIS box. It must not be assertable falsely.

    The assertion that matters is `wrote == []`: a refusal that still wrote the
    stamp would record the very precondition the gate exists to verify.
    """
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.setattr(scc, "_local_report",
                        lambda s, c, sym=None: {"seam_present": False,
                                                "reason": "seam_not_ancestor_of_HEAD"})
    wrote = []
    monkeypatch.setattr(scc.subprocess, "run",
                        lambda *a, **k: wrote.append(a) or _Proc(0, ""))
    rc = scc.cmd_attest(scc.STORES[GF])
    out = json.loads(capsys.readouterr().out)
    assert rc == 2
    assert out["verdict"] == "refused"
    assert wrote == [], "attest wrote to team-state despite a missing seam"


def test_attest_without_agent_binding_errors_rather_than_guessing(monkeypatch, capsys):
    monkeypatch.delenv("MIND_AGENT", raising=False)
    rc = scc.cmd_attest(scc.STORES[GF])
    out = json.loads(capsys.readouterr().out)
    assert rc == 3
    assert out["verdict"] == "error"


def test_symbol_report_reads_the_named_ref_and_fails_closed_on_unreadable(monkeypatch):
    """An unreadable blob is UNSAFE, never 'nothing to object to'."""
    def fake_git(*args, **kw):
        if args[0] == "show" and args[1].endswith("gate-stats.py"):
            return _Proc(128, "", "fatal: path does not exist")
        return _Proc(0, f"rows = {SYM}(META)\n")
    monkeypatch.setattr(scc, "_git", fake_git)
    cfg = scc.STORES[GF]
    r = scc._symbol_report(SYM, cfg["consumers"], "origin/main")
    assert r["symbol_present"] is False
    assert r["ref"] == "origin/main"
    assert [u["consumer"] for u in r["unreadable"]] == [
        "core/scripts/gate-stats.py"]


# ── worker-carrier proof lane () ───────────────────────────────────
# A Body is a checkout too. The agent_namespace lane proves whichever Body
# committed agents/<agent>/ last and says nothing about the others, so an agent
# whose other Bodies run elsewhere falls to the hand-stamp this file exists to
# delete. These pin the second lane, its liveness join, and — the half most
# likely to rot — that the verdict NAMES which candidate proved the agent.

SEAM = "seamseamseamseamseamseamseamseamseamseam"
REF_SID = "cd5fd3b9-5b97-439a-9914-196c1c8f5c00"


def _bodies(sid=REF_SID, hours_ago=0.5, **extra):
    """An in_flight_bodies map with one row, aged `hours_ago`."""
    return {sid: {"claimed_at": (datetime.now()
                                 - timedelta(hours=hours_ago)).isoformat(),
                  "goal_id": "g-x", "phase": "4", **extra}}


def _lane_git(monkeypatch, *, agent_commit=None, ref_commit=None,
              ancestors=("*",), diff_for=None, days_old=1):
    """Drive BOTH proof lanes independently of a real repo.

    agent_commit=None  -> the agents/<agent>/ lane finds no commit (rc=1), which
                          is exactly the dormant-Body case the carrier lane
                          exists to rescue.
    ancestors          -> commits the seam is an ancestor of ('*' = all).
    diff_for           -> {commit: "path\n"} making that commit's consumers
                          diverge from origin/main.
    """
    when = (datetime.now() - timedelta(days=days_old)).isoformat()
    diff_for = diff_for or {}

    def fake_git(*args, **kw):
        if args[0] == "log":
            if "origin/main" in args:                    # agent_namespace lane
                return (_Proc(0, f"{agent_commit}|{when}\n") if agent_commit
                        else _Proc(1, ""))
            return (_Proc(0, f"{ref_commit}|{when}\n") if ref_commit
                    else _Proc(1, ""))                   # carrier lane
        if args[0] == "merge-base":
            hit = "*" in ancestors or args[3] in ancestors
            return _Proc(0 if hit else 1, "")
        if args[0] == "diff":
            return _Proc(0, diff_for.get(args[2], ""))
        return _Proc(0, "")

    monkeypatch.setattr(scc, "_git", fake_git)


def test_live_carrier_ref_proves_what_the_namespace_lane_cannot(monkeypatch):
    """Fixture pin 1: no recent agents/<agent>/ commit + a LIVE carrier ref
    carrying the seam -> proven, with the proving ref NAMED."""
    cfg = scc.STORES[GF]
    _lane_git(monkeypatch, agent_commit=None, ref_commit="cafebabe1234")
    out = scc.derive_proof("alpha", SEAM, cfg["consumers"], bodies=_bodies())
    assert out["proven"] is True
    assert out["lane"] == "worker_carrier_ref"
    assert out["ref"] == f"refs/workers/alpha/{REF_SID}"
    assert out["commit"] == "cafebabe1"


def test_a_stale_body_row_carrier_ref_proves_nothing(monkeypatch):
    """Fixture pin 2: the SAME ref, reachable and carrying the seam, proves
    nothing once its Body row is stale — the guard-3660 liveness join is the
    substantive half, so this must fail for the LIVENESS reason and not because
    the content went bad. Content is held identical to the passing test above."""
    cfg = scc.STORES[GF]
    _lane_git(monkeypatch, agent_commit=None, ref_commit="cafebabe1234")
    stale = _bodies(hours_ago=scc.BODY_LIVENESS_MAX_AGE_HOURS + 1)
    out = scc.derive_proof("alpha", SEAM, cfg["consumers"], bodies=stale)
    assert out["proven"] is False
    assert out["reason"] == "no_iteration_commit"      # fell back, unrelabelled
    assert "carrier_candidates" not in out             # never even considered


def test_the_agent_namespace_lane_still_wins_when_it_can_prove(monkeypatch):
    """No regression on the landed lane: when it proves, it proves, and it
    names itself — the carrier lane must not silently take over."""
    cfg = scc.STORES[GF]
    _lane_git(monkeypatch, agent_commit="aaaa1111bbbb", ref_commit="cafebabe1234")
    out = scc.derive_proof("alpha", SEAM, cfg["consumers"], bodies=_bodies())
    assert out["proven"] is True
    assert out["lane"] == "agent_namespace"
    assert out["commit"] == "aaaa1111b"
    assert "ref" not in out


def test_omitting_bodies_keeps_the_single_lane_behaviour(monkeypatch):
    """The default is byte-identical to before: no bodies -> no carrier lane,
    so every pre-existing caller and test is unaffected."""
    cfg = scc.STORES[GF]
    _lane_git(monkeypatch, agent_commit=None, ref_commit="cafebabe1234")
    out = scc.derive_proof("alpha", SEAM, cfg["consumers"])
    assert out["proven"] is False
    assert out["reason"] == "no_iteration_commit"
    assert "carrier_candidates" not in out


def test_a_live_ref_that_lacks_the_seam_is_reported_not_swallowed(monkeypatch):
    """A live Body whose ref does NOT carry the seam must not prove, and the
    attempt must be visible — a proof lane that fails silently is unauditable."""
    cfg = scc.STORES[GF]
    _lane_git(monkeypatch, agent_commit=None, ref_commit="cafebabe1234",
              ancestors=())                                # seam ancestor of nothing
    out = scc.derive_proof("alpha", SEAM, cfg["consumers"], bodies=_bodies())
    assert out["proven"] is False
    assert out["reason"] == "no_iteration_commit"
    assert out["carrier_candidates"][0]["reason"] == "seam_not_ancestor"
    assert out["carrier_candidates"][0]["ref"].endswith(REF_SID)


def test_a_live_ref_whose_consumers_diverge_names_the_file(monkeypatch):
    """Ancestry is not identity on the carrier lane either (the guard the
    agent lane already carries) — and the diverging file is surfaced."""
    cfg = scc.STORES[GF]
    _lane_git(monkeypatch, agent_commit=None, ref_commit="cafebabe1234",
              diff_for={"cafebabe1234": "core/scripts/gate-stats.py\n"})
    out = scc.derive_proof("alpha", SEAM, cfg["consumers"], bodies=_bodies())
    assert out["proven"] is False
    c = out["carrier_candidates"][0]
    assert c["reason"] == "consumers_diverge_from_main"
    assert c["diff_files"] == ["core/scripts/gate-stats.py"]


def test_an_unreadable_carrier_ref_is_reported_not_proven(monkeypatch):
    """A live body row whose ref is not fetched locally must not prove. This is
    the failure _fetch_worker_refs exists to prevent, and it must be legible."""
    cfg = scc.STORES[GF]
    _lane_git(monkeypatch, agent_commit=None, ref_commit=None)
    out = scc.derive_proof("alpha", SEAM, cfg["consumers"], bodies=_bodies())
    assert out["proven"] is False
    assert out["carrier_candidates"][0]["reason"] == "carrier_ref_unreadable"


def test_live_body_sids_drops_every_uncertain_row():
    """The liveness join fails CLOSED on anything it cannot read, and accepts a
    future stamp (clock skew between boxes is not staleness)."""
    now = datetime.now()
    fresh = (now - timedelta(hours=1)).isoformat()
    old = (now - timedelta(hours=scc.BODY_LIVENESS_MAX_AGE_HOURS + 1)).isoformat()
    future = (now + timedelta(minutes=5)).isoformat()
    bodies = {"live": {"claimed_at": fresh}, "old": {"claimed_at": old},
              "skewed": {"claimed_at": future}, "junk": {"claimed_at": "nope"},
              "missing": {}, "notadict": "x"}
    assert scc._live_body_sids(bodies, now) == ["live", "skewed"]
    assert scc._live_body_sids(None, now) == []
    assert scc._live_body_sids({}, now) == []


def test_the_verdict_names_the_lane_that_proved_each_agent():
    """evaluate_roster must carry lane/ref through — without them a derived
    attestation cannot be audited once more than one lane exists."""
    roster = {"alpha": _row()}
    proofs = {"alpha": {"proven": True, "commit": "abc123def",
                        "committed_at": "2026-08-19T00:00:00", "age_days": 0.1,
                        "lane": "worker_carrier_ref",
                        "ref": f"refs/workers/alpha/{REF_SID}"}}
    r = scc.evaluate_roster(roster, proofs, FIELD, NOW)
    assert r["verdict"] == "SAFE"
    entry = r["attested"][0]
    assert entry["lane"] == "worker_carrier_ref"
    assert entry["ref"].endswith(REF_SID)


def test_cmd_check_fetches_worker_refs_and_passes_the_body_rows(monkeypatch, capsys):
    """The wiring pin. derive_proof gaining a bodies= parameter is inert unless
    cmd_check FETCHES the refs and actually passes each agent's rows — the
    'built but never called' failure this file has hit before."""
    seen = {}
    monkeypatch.setattr(scc, "_fetch_origin_main", lambda: True)
    monkeypatch.setattr(scc, "_fetch_worker_refs",
                        lambda: seen.setdefault("fetched", True))
    row = _row()
    row["in_flight_bodies"] = _bodies()
    monkeypatch.setattr(scc, "_read_team_state",
                        lambda: ({"agent_status": {"alpha": row}}, None))

    def spy(agent, seam, consumers, bodies=None, seam_symbols=None):
        seen["bodies"] = bodies
        seen["seam_symbols"] = seam_symbols
        return {"proven": True, "commit": "abc", "lane": "agent_namespace"}

    monkeypatch.setattr(scc, "derive_proof", spy)
    monkeypatch.setattr(scc, "_local_report",
                        lambda s, c, sym=None: {"seam_present": True})
    monkeypatch.setattr(scc, "_head_commit", lambda: "deadbee")
    monkeypatch.setattr(scc, "_symbol_report",
                        lambda sym, cons, ref: {"symbol_present": True})
    scc.cmd_check(dict(scc.STORES[GF]))
    out = json.loads(capsys.readouterr().out)
    assert seen.get("fetched") is True
    assert REF_SID in (seen.get("bodies") or {})
    assert out["worker_refs_fetch_ok"] is True
    # Same wiring class, second parameter (): _prove_commit's tier 2 is
    # unreachable unless cmd_check threads the store's declared symbols all the
    # way down. An unthreaded seam_symbols makes the tier structurally dead
    # while every unit test of the tier itself still passes.
    assert seen.get("seam_symbols") == SYMS


# ---------------------------------------------------------------- 
# _calls_symbol's three measured defects. Each test below FAILS against the
# pre-fix `f"{symbol}(" in _strip_comments(text).replace(f"import {symbol}","")`
# and passes after — that discrimination is the point (guard-385: prove a regex
# guard by injecting the defect, not by asserting the happy path).
#
# The two ORIGINAL protections are re-pinned first. They are what a careless
# widening would destroy, and both failure directions are live here: the
# false-NEGATIVE tests below want the predicate LOOSER, the false-ALL-CLEAR
# tests want it TIGHTER, so a fix that only moves one way reddens the other.


def test_calls_symbol_keeps_the_import_only_false_all_clear_closed():
    """An `import symbol` nothing calls is the pre-seam state, not the seam."""
    assert scc._calls_symbol("import firings_paths\n", "firings_paths") is False


def test_calls_symbol_keeps_the_comment_false_all_clear_closed():
    """guard-1685 referent trap: the token survives its own removal."""
    src = "# firings_paths(x) is called below\npass\n"
    assert scc._calls_symbol(src, "firings_paths") is False


def test_calls_symbol_resolves_an_aliased_deferred_import():
    """Defect (a), measured on core/scripts/_curation_predicate.py.

    `from M import N as A` then `A()` is a genuine call to N with no literal N
    at the call site. The old predicate stripped the file's one `import N` and
    reported MISSING — the sole zero-token consumer of 17 was an artifact of
    the checker, not a consumer off the seam.
    """
    src = ("from _utilization_store import utilization_of as _uo\n"
           "def f(rec, counters):\n"
           "    return _uo(rec, counters)\n")
    assert scc._calls_symbol(src, "utilization_of") is True


def test_calls_symbol_rejects_a_suffix_collision():
    """Defect (c), the false-ALL-CLEAR direction: no left word boundary.

    A revert renaming a public call to a private `_`-prefixed sibling used to
    still report symbol_present, defeating _symbol_report's stated purpose.
    """
    for src in ("x = _get_backend(cfg)\n",
                "x = maybe_get_backend(1)\n",
                "x = mod._get_backend()\n"):
        assert scc._calls_symbol(src, "get_backend") is False, src


def test_calls_symbol_accepts_a_pep8_legal_space_before_the_paren():
    """Defect (d): `\\s*` — same one-line fix as (c), opposite direction."""
    assert scc._calls_symbol("x = get_backend (1)\n", "get_backend") is True


def test_calls_symbol_accepts_attribute_access_on_the_real_name():
    """`mod.get_backend()` IS a call to get_backend; only a NAME-prefix collision
    is rejected. Pins that the left anchor did not over-tighten into (c)'s
    mirror — the failure a suffix-collision fix invites."""
    assert scc._calls_symbol("import mod\nmod.get_backend()\n",
                             "get_backend") is True


def test_name_mode_makes_a_bare_constant_testable():
    """Defect (b): a module CONSTANT is never called, so a call-only predicate
    makes a flag-named seam permanently unsatisfiable."""
    src = ("from x import UTILIZATION_COUNTERS_SPOOLED\n"
           "if UTILIZATION_COUNTERS_SPOOLED:\n    pass\n")
    assert scc._calls_symbol(src, "UTILIZATION_COUNTERS_SPOOLED",
                             "name") is True
    assert scc._calls_symbol(src, "UTILIZATION_COUNTERS_SPOOLED") is False


def test_name_mode_does_not_count_a_bare_import_as_use():
    """The import-only false all-clear, one layer over into NAME mode."""
    assert scc._calls_symbol("from x import FLAG\n", "FLAG", "name") is False


def test_calls_symbol_refuses_an_unknown_kind():
    import pytest
    with pytest.raises(ValueError):
        scc._calls_symbol("pass\n", "x", "bogus")


def test_symbol_spec_normalizes_both_declaration_forms():
    """Third element is the consumer SCOPE (); None == every consumer,
    which is what both historical declaration forms still yield."""
    assert scc._symbol_spec("firings_paths") == ("firings_paths", "call", None)
    assert scc._symbol_spec(
        {"name": "FLAG", "kind": "name"}) == ("FLAG", "name", None)
    assert scc._symbol_spec({"name": "FLAG"}) == ("FLAG", "call", None)


def test_symbol_spec_normalizes_a_scoped_declaration():
    name, kind, scope = scc._symbol_spec(
        {"name": "plain_md5", "kind": "name", "consumers": ["a/b.py"]})
    assert (name, kind) == ("plain_md5", "name")
    assert scope == frozenset({"a/b.py"})


def test_symbol_spec_refuses_a_malformed_consumer_scope():
    import pytest
    # A bare string is the tempting shorthand and is REFUSED: frozenset("a.py")
    # would silently become a set of CHARACTERS, matching nothing, and a scope
    # that matches nothing makes its spec permanently inert.
    with pytest.raises(ValueError):
        scc._symbol_spec({"name": "F", "kind": "name", "consumers": "a/b.py"})
    with pytest.raises(ValueError):
        scc._symbol_spec({"name": "F", "kind": "name", "consumers": []})


def test_a_scoped_symbol_does_not_leak_onto_other_consumers():
    """The whole point of scoping (, guard-6244).

    A `name`-kind spec is the WEAKER predicate. Declared store-wide it matched
    a consumer whose CALL had been reverted — the token survived as the
    argument to the very call that was removed — so the widened bucket could
    not go red on an injected defect. Scoped, it applies only where declared.
    """
    specs = scc._symbol_specs(
        [{"name": "plain_md5", "kind": "name",
          "consumers": ["core/scripts/storage_backend.py"]}])
    src = "x = compare(st.plain_md5, other)\n"
    # Inside the scope: matches.
    assert scc._calls_any_symbol(
        src, specs, "core/scripts/storage_backend.py") == "plain_md5"
    # Outside the scope: does NOT match, even though the token is present.
    assert scc._calls_any_symbol(
        src, specs, "core/scripts/owncloud_sync.py") is None
    # No path at all: fail-closed — a caller that cannot name the file gets no
    # file-specific exemption.
    assert scc._calls_any_symbol(src, specs, None) is None


def test_symbol_spec_refuses_a_malformed_entry():
    import pytest
    for bad in ({"name": "x", "kind": "bogus"}, {"kind": "call"}, "", None):
        with pytest.raises(ValueError):
            scc._symbol_spec(bad)


def test_calls_symbol_degrades_on_unparseable_source():
    """A consumer's syntax error is not this predicate's problem — it must not
    raise out of the gate. Falls back to the literal name."""
    assert scc._calls_symbol("def (\n", "firings_paths") is False
    assert scc._calls_symbol("firings_paths(1)\ndef (\n",
                             "firings_paths") is True


def test_curation_predicate_now_reads_as_calling_utilization_of():
    """The live 17-consumer table row that motivated this goal (step 4)."""
    text = (SCRIPTS / "_curation_predicate.py").read_text(encoding="utf-8")
    assert scc._calls_symbol(text, "utilization_of") is True


# ---------------------------------------------------------------- 
# The two-tier _prove_commit predicate (decision: , rationale doc
# core/config/rationale/store-cutover-attestation-predicate.md).
#
# Tier 1 = byte-identity to origin/main. Tier 2 = per-file seam routing, reached
# ONLY on divergence, scoped to the DIVERGING files only, opt-in per store.
# Every branch below asserts the REASON rather than a coarse truthiness signal
# (guard-1082): "refused" and "refused for the right cause" are different
# claims, and only the second one pins a fail-closed gate.

T2_SEAM = "0c0bb0073a37d8eef1a69849d3965ebab7f0d004"
T2_COMMIT = "f" * 40
T2_CISO = "2026-08-17T09:00:00"
T2_CONSUMERS = ["core/scripts/a.py", "core/scripts/b.py"]


def _t2_git(changed, blobs, ancestor_rc=0):
    """Drive _prove_commit's three git calls without a real repo.

    `blobs` maps a consumer path to its source AT THE PROOF COMMIT; a path
    absent from the map is unreadable there (`git show` rc!=0), which is the
    guard-487 branch.

    `ancestor_rc` is the SPECIFIC exit code of `merge-base --is-ancestor`, not
    a boolean (g-358-190, guard-2066): 0 = is an ancestor, 1 = genuinely is
    not, 128 = the seam object does not resolve in this repository at all. A
    bool could only express the first two, which is the very collapse the
    branch under test exists to undo.
    """
    def fake(*args, **kw):
        if args[0] == "merge-base":
            return _Proc(ancestor_rc, "",
                         "" if ancestor_rc in (0, 1)
                         else f"fatal: Not a valid commit name {args[2]}")
        if args[0] == "diff":
            return _Proc(0, "\n".join(changed))
        if args[0] == "show":
            path = args[1].split(":", 1)[1]
            if path in blobs:
                return _Proc(0, blobs[path])
            return _Proc(128, "", f"fatal: path '{path}' does not exist")
        return _Proc(0, "")
    return fake


def _prove(monkeypatch, changed, blobs, seam_symbols, ancestor_rc=0):
    monkeypatch.setattr(scc, "_git", _t2_git(changed, blobs, ancestor_rc))
    return scc._prove_commit(T2_COMMIT, T2_CISO, T2_SEAM, T2_CONSUMERS, NOW,
                             seam_symbols)


def test_tier1_byte_identity_still_wins_and_carries_no_tier2_reason(monkeypatch):
    """Tier 1 is tried FIRST and is strictly stronger. Its proven shape must
    stay reason-less so the two tiers remain distinguishable at a glance."""
    r = _prove(monkeypatch, [], {}, ["load_counters"])
    assert r["proven"] is True
    assert "reason" not in r
    assert "routed" not in r


def test_a_store_without_seam_symbols_still_refuses_on_divergence(monkeypatch):
    """THE FAIL-CLOSED PIN (decision part 4, and the test the goal names).

    The narrower tier is opt-in per store: a store whose seam nobody has
    characterised cannot reach it, so divergence refuses exactly as before.
    Asserting the REASON matters here — a store that reached tier 2 and passed
    would also be 'not refused', and only the reason separates the two."""
    r = _prove(monkeypatch, ["core/scripts/a.py"],
               {"core/scripts/a.py": "load_counters(x)\n"}, None)
    assert r["proven"] is False
    assert r["reason"] == "consumers_diverge_from_main"
    assert r["diff_files"] == ["core/scripts/a.py"]
    # It never even looked at the routing, despite the file plainly routing.
    assert "missing" not in r and "routed" not in r


def test_tier2_proves_a_diverging_consumer_that_still_routes(monkeypatch):
    """The whole point: 62 unrelated insertions must not break a proof when the
    consumer still calls the seam. Reported under its OWN reason."""
    r = _prove(monkeypatch, ["core/scripts/a.py"],
               {"core/scripts/a.py": "import x\nrows = load_counters(META)\n"},
               ["load_counters", "utilization_of"])
    assert r["proven"] is True
    assert r["reason"] == "seam_routed_despite_divergence"
    assert r["routed"] == [{"consumer": "core/scripts/a.py",
                            "symbol": "load_counters"}]


def test_tier2_refuses_a_diverging_consumer_that_lost_the_call(monkeypatch):
    """The residual-risk boundary. A diverging file off the seam is the pre-seam
    state this gate exists to catch, and tier 2 must still catch it."""
    r = _prove(monkeypatch, ["core/scripts/a.py"],
               {"core/scripts/a.py": "rows = read(LEGACY_PATH)\n"},
               ["load_counters"])
    assert r["proven"] is False
    assert r["reason"] == "diverging_consumers_do_not_route_to_seam"
    assert r["missing"] == ["core/scripts/a.py"]


def test_tier2_fails_closed_on_a_consumer_unreadable_at_the_proof_commit(monkeypatch):
    """guard-487. A consumer missing at the box's own commit is indistinguishable
    from the pre-seam state, so unreadable REFUSES — it is never skipped."""
    r = _prove(monkeypatch, ["core/scripts/a.py"], {}, ["load_counters"])
    assert r["proven"] is False
    assert r["reason"] == "diverging_consumers_do_not_route_to_seam"
    assert [u["consumer"] for u in r["unreadable"]] == ["core/scripts/a.py"]


def test_tier2_is_scoped_to_the_DIVERGING_files_only(monkeypatch):
    """Scoping claim, stated as a discrimination rather than asserted in prose.

    b.py does NOT route to the seam, but it did not diverge either — tier 1
    already settled it against origin/main. If tier 2 ever widened to all
    consumers this proof would flip to refused."""
    r = _prove(monkeypatch, ["core/scripts/a.py"],
               {"core/scripts/a.py": "load_counters(META)\n",
                "core/scripts/b.py": "rows = read(LEGACY_PATH)\n"},
               ["load_counters"])
    assert r["proven"] is True
    assert r["reason"] == "seam_routed_despite_divergence"
    assert [e["consumer"] for e in r["routed"]] == ["core/scripts/a.py"]


def test_tier2_is_never_reached_when_ancestry_fails(monkeypatch):
    """Ordering pin: seam-ancestry runs FIRST, so a box that does not contain
    the seam commit cannot be rescued by routing evidence."""
    r = _prove(monkeypatch, ["core/scripts/a.py"],
               {"core/scripts/a.py": "load_counters(META)\n"},
               ["load_counters"], ancestor_rc=1)
    assert r["proven"] is False
    assert r["reason"] == "seam_not_ancestor"


# --- the two ancestry exit codes carry OPPOSITE instructions () ---
#
# `git merge-base --is-ancestor` returns 1 for "A is not an ancestor of B" and
# 128 when an argument does not resolve to an object. A bare `!= 0` reported
# both as `seam_not_ancestor`, which reads as the first — so every downstream
# deployment, whose repository legitimately lacks this world's hardcoded seam
# sha, was told to pull a commit it can never contain.
#
# These two tests assert the SPECIFIC codes separately (guard-2066): a single
# `assert rc != 0` would pass on either branch and pin neither. The POSITIVE
# CONTROL is the pair — rc=1 must still produce the unchanged reason, or a
# "fix" that renamed every refusal would also go green.


def test_rc1_genuinely_not_an_ancestor_keeps_the_original_reason(monkeypatch):
    """POSITIVE CONTROL for the discrimination. The real rc=1 case is the one
    where `pull` IS the right instruction, and it must be untouched."""
    r = _prove(monkeypatch, [], {}, ["load_counters"], ancestor_rc=1)
    assert r["proven"] is False
    assert r["reason"] == "seam_not_ancestor"
    assert "git_rc" not in r          # no error decoration on a real answer
    assert "git_error" not in r


def test_rc128_absent_seam_object_reports_its_own_reason(monkeypatch):
    """The defect. A repository that does not contain the seam object at all
    must never be told it is merely 'not an ancestor' — there is nothing to
    pull, ever. Measured downstream on ZDS-Mind (omni, cc-06): all three
    STORES seam shas return `fatal: could not get object info`."""
    r = _prove(monkeypatch, [], {}, ["load_counters"], ancestor_rc=128)
    assert r["proven"] is False
    assert r["reason"] == "seam_object_absent"
    assert r["git_rc"] == 128
    assert "Not a valid commit name" in r["git_error"]
    assert r["seam"] == T2_SEAM[:9]


def test_an_unexpected_ancestry_error_code_fails_toward_absent_not_answered(monkeypatch):
    """Robustness direction. Exit codes vary by git version (rb-3541), so the
    branch keys on rc==1 — the documented ANSWER code — rather than rc==128.
    Any other nonzero is an ERROR and must route to the error branch, never be
    mistaken for a verdict of 'not an ancestor'."""
    r = _prove(monkeypatch, [], {}, ["load_counters"], ancestor_rc=129)
    assert r["reason"] == "seam_object_absent"
    assert r["git_rc"] == 129


def test_all_three_stores_carry_a_hardcoded_sha_so_the_class_is_all_three(monkeypatch):
    """SCOPE IS THE CLASS, NOT THE gzip INSTANCE (guard-3080). The verdict is
    produced by one shared `_prove_commit`, so the registry pin is what proves
    the fix reaches all three: each entry declares a 40-char literal sha, which
    is exactly the property that makes it unresolvable in a foreign repo."""
    assert set(scc.STORES) >= {"gzip", "gate_firings", "utilization"}
    for name in ("gzip", "gate_firings", "utilization"):
        seam = scc.STORES[name]["seam_commit"]
        assert len(seam) == 40 and all(c in "0123456789abcdef" for c in seam), name
        r = _prove(monkeypatch, [], {}, None, ancestor_rc=128)
        assert r["reason"] == "seam_object_absent", name


def test_tier2_matches_a_bare_CONSTANT_via_kind_name(monkeypatch):
    """The cutover FLAG is the most seam-defining token a store has, and a
    constant is never called — so a call-only predicate would make a
    flag-declaring store permanently unsatisfiable (g-358-27 defect b)."""
    src = "if UTILIZATION_COUNTERS_SPOOLED:\n    rows = spooled()\n"
    r = _prove(monkeypatch, ["core/scripts/a.py"], {"core/scripts/a.py": src},
               [{"name": "UTILIZATION_COUNTERS_SPOOLED", "kind": "name"}])
    assert r["proven"] is True
    assert r["routed"][0]["symbol"] == "UTILIZATION_COUNTERS_SPOOLED"


# --- the set normalizer and "calls >= 1" ----------------------------------

def test_symbol_specs_normalizes_every_declared_shape():
    assert scc._symbol_specs(None) == []
    assert scc._symbol_specs([]) == []
    # Third element is the consumer SCOPE (); None == every consumer.
    assert scc._symbol_specs("f") == [("f", "call", None)]      # historical form
    assert scc._symbol_specs(["f", "g"]) == [("f", "call", None),
                                             ("g", "call", None)]
    assert scc._symbol_specs(
        [{"name": "C", "kind": "name"}]) == [("C", "name", None)]
    assert scc._symbol_specs(
        [{"name": "C", "kind": "name", "consumers": ["a.py"]}]) == [
            ("C", "name", frozenset({"a.py"}))]


def test_calls_any_symbol_is_calls_AT_LEAST_ONE_not_calls_all():
    """Measured: no single utilization symbol exceeds 12 of 17 consumers, so
    'calls ALL' would be unsatisfiable BY DESIGN. Returns WHICH symbol matched
    so a verdict is always attributable."""
    specs = scc._symbol_specs(["load_counters", "utilization_of"])
    assert scc._calls_any_symbol("x = utilization_of(r)\n", specs) == "utilization_of"
    assert scc._calls_any_symbol("x = load_counters(p)\n", specs) == "load_counters"
    assert scc._calls_any_symbol("x = read(LEGACY)\n", specs) is None


def test_utilization_declares_the_seven_measured_reader_symbols():
    """Registry pin (step 2). The flag is kind=name; the other six are calls."""
    specs = scc._symbol_specs(scc.STORES["utilization"]["seam_symbols"])
    assert len(specs) == 7
    assert {n: k for n, k, _ in specs}["UTILIZATION_COUNTERS_SPOOLED"] == "name"
    assert {n for n, k, _ in specs if k == "call"} == {
        "load_counters", "utilization_of", "store_paths",
        "load_all_counters", "counters_path", "segment_name"}
    # This store is UNSCOPED — every spec applies to every consumer. Scoping
    # () is opt-in per SPEC, and nothing here opted in.
    assert all(s is None for _, _, s in specs)


# ---------------------------------------------------------------- 
# The DOWNSTREAM fall-through. This world's seam shas never exist in a
# downstream repository (measured on ZDS-Mind: git rc=128), so both lanes used
# to refuse `seam_object_absent` BEFORE any routing read, and SAFE was
# unreachable on every downstream deployment. A store that declares
# seam_symbols now proves on routing alone, over EVERY consumer (identity to
# that repository's origin/main proves nothing without ancestry), under its own
# reason. Refusals keep `seam_object_absent`, which is why the  pins
# above hold unchanged.

DOWN = "seam_routed_without_seam_object"


def test_downstream_absent_seam_with_symbols_yields_a_routing_verdict(monkeypatch):
    """THE OUTCOME-3 PIN: seam object absent plus seam_symbols declared yields a
    routing verdict, under a reason distinct from both tiers."""
    r = _prove(monkeypatch, [], {"core/scripts/a.py": "load_counters(x)\n",
                                 "core/scripts/b.py": "utilization_of(r)\n"},
               ["load_counters", "utilization_of"], ancestor_rc=128)
    assert r["proven"] is True
    assert r["reason"] == DOWN
    assert r["routed"] == [
        {"consumer": "core/scripts/a.py", "symbol": "load_counters"},
        {"consumer": "core/scripts/b.py", "symbol": "utilization_of"}]


def test_downstream_routing_reads_EVERY_consumer_not_only_the_diverging(monkeypatch):
    """Mirror of test_tier2_is_scoped_to_the_DIVERGING_files_only. Nothing
    diverges from this repository's origin/main (changed == []), yet b.py does
    not route and must refuse: identity to a main with no ancestry link to the
    seam proves nothing, so the downstream read may not stop at divergence."""
    r = _prove(monkeypatch, [], {"core/scripts/a.py": "load_counters(x)\n",
                                 "core/scripts/b.py": "rows = read(LEGACY)\n"},
               ["load_counters"], ancestor_rc=128)
    assert r["proven"] is False
    assert r["reason"] == "seam_object_absent"
    assert r["missing"] == ["core/scripts/b.py"]
    assert r["git_rc"] == 128


def test_downstream_routing_fails_closed_on_an_unreadable_consumer(monkeypatch):
    """guard-487 (outcome 2). A consumer unreadable at the box's commit is
    indistinguishable from the pre-seam state, so it REFUSES: one readable,
    routing consumer must not carry the verdict."""
    r = _prove(monkeypatch, [], {"core/scripts/a.py": "load_counters(x)\n"},
               ["load_counters"], ancestor_rc=128)
    assert r["proven"] is False
    assert r["reason"] == "seam_object_absent"
    assert [u["consumer"] for u in r["unreadable"]] == ["core/scripts/b.py"]


def test_downstream_fall_through_is_opt_in_per_store(monkeypatch):
    """Decision part 4 still holds: a store declaring no seam_symbols keeps the
    refusal and never reads a consumer, even when every one would route."""
    r = _prove(monkeypatch, [], {"core/scripts/a.py": "load_counters(x)\n",
                                 "core/scripts/b.py": "load_counters(y)\n"},
               None, ancestor_rc=128)
    assert r["proven"] is False
    assert r["reason"] == "seam_object_absent"
    assert "missing" not in r and "routed" not in r


def test_rc1_is_never_rescued_by_the_downstream_fall_through(monkeypatch):
    """The fall-through fires on an ABSENT seam only. rc=1 means the seam
    exists and this commit lacks it (the pull-first state), and every consumer
    routing does not change that."""
    r = _prove(monkeypatch, [], {"core/scripts/a.py": "load_counters(x)\n",
                                 "core/scripts/b.py": "load_counters(y)\n"},
               ["load_counters"], ancestor_rc=1)
    assert r["proven"] is False
    assert r["reason"] == "seam_not_ancestor"


def test_local_lane_downstream_proves_when_every_consumer_routes(tmp_path, monkeypatch):
    """The local half. evaluate_roster gives the box running the check a veto,
    so the remote lane alone could never read SAFE on a downstream box."""
    cfg = _tmp_consumers(tmp_path, monkeypatch,
                         lambda rel: f"rows = {SYM}(META)\n")
    monkeypatch.setattr(scc, "_git", _local_ancestry_git(128))
    r = scc._local_report(cfg["seam_commit"], cfg["consumers"], SYMS)
    assert r == {"seam_present": True, "reason": DOWN}


def test_local_lane_downstream_still_refuses_local_drift(tmp_path, monkeypatch):
    """Decision part 2 holds downstream too: this lane has no divergence tier,
    so uncommitted drift refuses even when every consumer routes. The refusal
    keeps the root reason and nests the tree report that decided it."""
    cfg = _tmp_consumers(tmp_path, monkeypatch,
                         lambda rel: f"rows = {SYM}(META)\n")
    drifted = cfg["consumers"][0]

    def fake(*args, **kw):
        if args[0] == "merge-base":
            return _Proc(128, "", f"fatal: Not a valid commit name {args[2]}")
        if args[0] == "diff":
            return _Proc(0, drifted + "\n")
        return _Proc(0, "")
    monkeypatch.setattr(scc, "_git", fake)
    r = scc._local_report(cfg["seam_commit"], cfg["consumers"], SYMS)
    assert r["seam_present"] is False
    assert r["reason"] == "seam_object_absent"
    assert r["downstream"]["reason"] == "consumers_differ_from_origin_main"
    assert r["downstream"]["diff_files"] == [drifted]
