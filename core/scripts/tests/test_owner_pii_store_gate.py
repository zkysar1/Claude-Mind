"""owner_pii_store_gate.py -- the store-write owner-address gate (, guard-4061).

owner_pii_write_gate (g-306-572) refuses a Write / Edit / MultiEdit that adds the owner's personal address and
says so itself: a record written through the store scripts is not seen. This file pins chokepoint 2, the JSONL
store-write path in _fileops: a refusal per write primitive, the net-increase rule that lets a cleanup through,
the scope that keeps the movers of derived rows from ever meeting a refusal, and every fail-open path.

BOTH DIRECTIONS ARE PINNED (rb-8987): a fence that only proves it REFUSES has not been shown to still ADMIT the
work it must not block.

Fixtures use the reserved example.com and example.org domains only. The real owner address appears nowhere in this file.
"""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

import _fileops  # noqa: E402
import outbound_data_class as odc  # noqa: E402
import owner_pii_store_gate as gate  # noqa: E402

OWNER = "operator@example.com"
SHAPED = "o***@e***.com"
OTHER = "ops@example.org"       # a work/role address: guard-4061 permits it in full

IN_SCOPE = ["aspirations.jsonl", "pipeline.jsonl", "guardrails.jsonl", "reasoning-bank.jsonl",
            "pattern-signatures.jsonl"]
# Stores that carried the address when this gate was designed (counts-only census, 2026-11-24): every one is
# written by a mover copying rows that already exist, so none may ever meet a refusal.
OUT_OF_SCOPE = ["capture-evictions-archive.jsonl", "coordination-archive.jsonl", "findings-archive.jsonl",
                "aspirations-archive.jsonl", "guardrails-archive.jsonl", "pipeline-archive.jsonl",
                "journal.jsonl", "experience.jsonl", "notifications-sent.jsonl", "gate-firings.jsonl"]

PRIMS = {
    "append": lambda p, t: _fileops.locked_append_jsonl(p, {"id": "x-1", "note": t}),
    "append_many": lambda p, t: _fileops.locked_append_jsonl_many(p, [{"id": "x-0"}, {"id": "x-1", "note": t}]),
    "allocator": lambda p, t: _fileops.locked_append_jsonl_with_allocator(p, lambda items: {"id": "x-1", "note": t}),
    "write": lambda p, t: _fileops.locked_write_jsonl(p, [{"id": "x-1", "note": t}]),
    "modify": lambda p, t: _fileops.locked_modify_jsonl(p, lambda items: items + [{"id": "x-1", "note": t}]),
    "atomic": lambda p, t: _fileops._atomic_write_with_fallback(
        p, lambda h: h.write(json.dumps({"id": "x-1", "note": t}) + "\n")),
}
# The op name a firing row carries: the primitive's own name, or the fallback_counter_key it passed.
OP = {"append": "locked_append_jsonl", "append_many": "locked_append_jsonl_many",
      "allocator": "locked_append_jsonl_with_allocator", "write": "locked_write_jsonl",
      "modify": "locked_modify_jsonl", "atomic": "rewrite"}


@pytest.fixture(autouse=True)
def _owner_env(monkeypatch):
    monkeypatch.setenv("USER_EMAIL", OWNER)
    monkeypatch.setattr(_fileops, "_OWNER_PII_GATE", None)      # resolve the module afresh in each test
    # _gate_log is silent under pytest, but test_candidate_transition_gate.py sets GATE_LOG_ALLOW_PYTEST=1 at import,
    # which lifts that for every test collected in the same session (): this file's refusals then land in
    # the production firings store (23 rows on 2026-11-24, ). Keep every test here out of it.
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST", raising=False)
    gate._last_row.clear()


@pytest.fixture
def rows(monkeypatch):
    """Every gate-firings row the gate leaves (the real log is a no-op under pytest)."""
    import _gate_log
    seen = []

    def _spy(gate_id, decision, **kw):
        seen.append(dict(kw, gate_id=gate_id, decision=decision))

    monkeypatch.setattr(_gate_log, "log", _spy)
    return seen


def _seed(path, note="clean"):
    path.write_text(json.dumps({"id": "seed-1", "note": note}) + "\n", encoding="utf-8")
    return path.read_bytes()


# --- refusals: one per primitive, on the store, with the store left byte-identical -------------------------

@pytest.mark.parametrize("prim", sorted(PRIMS))
def test_each_primitive_refuses_and_leaves_the_store_untouched(prim, tmp_path, rows):
    p = tmp_path / "guardrails.jsonl"
    before = _seed(p)
    with pytest.raises(gate.OwnerPiiRefused) as caught:
        PRIMS[prim](p, "ping " + OWNER)
    msg = str(caught.value)
    assert SHAPED in msg and "guardrails.jsonl" in msg and "guard-4061" in msg
    assert OWNER not in msg and OWNER.upper() not in msg
    assert p.read_bytes() == before
    assert not list(tmp_path.glob("*.tmp"))
    assert [r["decision"] for r in rows] == ["block"]
    assert rows[0]["caller"] == OP[prim] and rows[0]["trigger_matched"] == "owner-email"
    assert rows[0]["extra"]["store"] == "guardrails.jsonl" and rows[0]["extra"]["added"] == 1
    assert OWNER not in json.dumps(rows)


@pytest.mark.parametrize("store", IN_SCOPE)
def test_every_authored_store_is_judged_on_the_append_and_the_rewrite(store, tmp_path):
    for prim in ("append", "write"):
        with pytest.raises(gate.OwnerPiiRefused):
            PRIMS[prim](tmp_path / store, OWNER)
    assert not (tmp_path / store).exists()


def test_the_refusal_is_a_value_error_so_a_caller_that_handles_a_bad_payload_handles_it(tmp_path):
    with pytest.raises(ValueError):
        PRIMS["append"](tmp_path / "pipeline.jsonl", OWNER)


@pytest.mark.parametrize("text", [OWNER.upper(), "<" + OWNER + ">", "mailto:" + OWNER, "x" + OWNER + "y",
                                  "a " + OWNER + " b " + OWNER])
def test_the_match_is_case_insensitive_and_unanchored(text, tmp_path):
    with pytest.raises(gate.OwnerPiiRefused):
        PRIMS["append"](tmp_path / "aspirations.jsonl", text)


def test_a_record_carrying_the_address_in_a_nested_field_is_refused(tmp_path):
    with pytest.raises(gate.OwnerPiiRefused):
        _fileops.locked_append_jsonl(tmp_path / "reasoning-bank.jsonl",
                                     {"id": "rb-1", "meta": {"notes": ["fine", {"deep": OWNER}]}})


def test_the_refusal_locates_the_record_in_a_batch_and_the_line_in_a_rewrite(tmp_path):
    with pytest.raises(gate.OwnerPiiRefused) as caught:
        _fileops.locked_append_jsonl_many(
            tmp_path / "pipeline.jsonl", [{"id": "h-1"}, {"id": "h-2", "note": OWNER}, {"id": "h-3"}])
    assert "record 2 of 3, id h-2" in str(caught.value)
    with pytest.raises(gate.OwnerPiiRefused) as caught:
        _fileops.locked_write_jsonl(tmp_path / "pipeline.jsonl",
                                    [{"id": "h-1"}, {"id": "h-2"}, {"id": "h-3", "note": OWNER}])
    assert "line 3 of the text being written" in str(caught.value)


# --- admits: the remedy, other addresses, other stores, other formats -----------------------------------

@pytest.mark.parametrize("prim", sorted(PRIMS))
@pytest.mark.parametrize("text", [SHAPED, OTHER, "user@host", "a@b", "no address here", ""])
def test_the_shaped_form_and_other_addresses_pass_every_primitive(prim, text, tmp_path, rows):
    p = tmp_path / "pipeline.jsonl"
    PRIMS[prim](p, text)
    assert json.loads(p.read_text(encoding="utf-8").splitlines()[-1])["note"] == text
    assert rows == []           # a scan that finds nothing leaves no row: the cost is not paid per write


@pytest.mark.parametrize("name", OUT_OF_SCOPE)
@pytest.mark.parametrize("prim", sorted(PRIMS))
def test_a_store_outside_the_scope_is_not_judged(name, prim, tmp_path, rows):
    p = tmp_path / name
    PRIMS[prim](p, "ping " + OWNER)
    assert OWNER in p.read_text(encoding="utf-8")
    assert rows == []


@pytest.mark.parametrize("name", OUT_OF_SCOPE)
def test_a_store_outside_the_scope_gets_its_own_callback_back(name, tmp_path):
    def cb(handle):
        handle.write("x")
    assert gate.guard_rewrite(tmp_path / name, cb) is cb
    assert not gate.in_scope(tmp_path / name)


@pytest.mark.parametrize("name", ["guardrails.json", "guardrails.yaml", "aspirations.jsonl.bak", "notes.md"])
def test_only_a_jsonl_target_is_judged(name, tmp_path):
    p = tmp_path / name
    _fileops._atomic_write_with_fallback(p, lambda h: h.write("ping " + OWNER + "\n"))
    assert OWNER in p.read_text(encoding="utf-8")


def test_the_scope_is_exactly_the_five_authored_stores():
    assert gate.GATED_STORES == frozenset(IN_SCOPE)


# --- the net-increase rule on a rewrite --------------------------------------------------------------------

def _carrying(tmp_path, n=1):
    p = tmp_path / "pipeline.jsonl"
    p.write_text("".join(json.dumps({"id": "h-%d" % i, "note": "old " + OWNER}) + "\n" for i in range(1, n + 1)),
                 encoding="utf-8")
    return p


def test_a_rewrite_that_keeps_the_count_is_never_refused(tmp_path, rows):
    p = _carrying(tmp_path)
    _fileops.locked_modify_jsonl(p, lambda items: [dict(items[0], status="done")])
    _fileops.locked_write_jsonl(p, [{"id": "h-1", "note": "again " + OWNER}])
    assert p.read_text(encoding="utf-8").count(OWNER) == 1
    assert [r["decision"] for r in rows] == ["pass"]           # the second pass inside the interval is not re-logged
    assert rows[0]["extra"]["added"] == 1 and rows[0]["extra"]["baseline"] == 1


def test_a_rewrite_that_adds_one_is_refused_and_one_that_removes_one_is_not(tmp_path):
    p = _carrying(tmp_path)
    before = p.read_bytes()
    with pytest.raises(gate.OwnerPiiRefused):
        _fileops.locked_modify_jsonl(p, lambda items: [dict(items[0], extra=OWNER)])
    assert p.read_bytes() == before
    _fileops.locked_modify_jsonl(p, lambda items: [dict(items[0], note="shaped " + SHAPED)])      # the cleanup
    assert OWNER not in p.read_text(encoding="utf-8")
    with pytest.raises(gate.OwnerPiiRefused):                                                       # 0 -> 1
        _fileops.locked_modify_jsonl(p, lambda items: [dict(items[0], extra=OWNER)])


def test_a_rewrite_of_a_file_that_holds_several_is_judged_against_all_of_them(tmp_path):
    p = _carrying(tmp_path, n=3)
    _fileops.locked_modify_jsonl(p, lambda items: items[:2])                                        # 3 -> 2
    with pytest.raises(gate.OwnerPiiRefused):
        _fileops.locked_modify_jsonl(p, lambda items: items + [{"id": "h-9", "note": OWNER}])       # 2 -> 3
    assert p.read_text(encoding="utf-8").count(OWNER) == 2


def test_the_baseline_is_read_only_when_the_new_text_holds_the_address(tmp_path, monkeypatch):
    p = tmp_path / "aspirations.jsonl"
    _seed(p)
    calls = []
    real = gate._count_in_file
    monkeypatch.setattr(gate, "_count_in_file", lambda *a: calls.append(a) or real(*a))
    _fileops.locked_modify_jsonl(p, lambda items: items + [{"id": "b", "note": OTHER}])
    assert calls == []                                          # a clean rewrite never pays for a baseline read
    with pytest.raises(gate.OwnerPiiRefused):
        _fileops.locked_modify_jsonl(p, lambda items: items + [{"id": "c", "note": OWNER}])
    assert len(calls) == 1


def test_the_verdict_is_taken_on_the_first_call_only(tmp_path):
    p = tmp_path / "guardrails.jsonl"
    state = {"text": "clean " + OTHER}

    def writer(handle):
        handle.write(json.dumps({"id": "x", "note": state["text"]}) + "\n")

    cb = gate.guard_rewrite(p, writer)
    cb(io.StringIO())                           # the tmp write: judged, clean
    state["text"] = "ping " + OWNER
    cb(io.StringIO())                           # the backend's in-place fallback calls it again: not judged again


def test_the_in_place_fallback_still_writes_through_the_guard(tmp_path, monkeypatch):
    import storage_backend
    p = tmp_path / "guardrails.jsonl"
    calls = []

    def writer(handle):
        calls.append(1)
        handle.write(json.dumps({"id": "x", "note": "fine"}) + "\n")

    never = SimpleNamespace(ok=False, last_err=OSError("locked"), retry_count=1, wall_clock_ms=1)
    monkeypatch.setattr(storage_backend, "replace_with_retry", lambda *a, **k: never)
    monkeypatch.setattr(_fileops, "_record_contention_telemetry", lambda **k: None)   # keep the fixture off the real meta dir
    monkeypatch.setattr(_fileops, "_record_fallback_hit", lambda *a, **k: None)
    _fileops._atomic_write_with_fallback(p, writer, max_retries=1)
    assert len(calls) == 2                                      # the temp write, then the live rewrite
    assert json.loads(p.read_text(encoding="utf-8"))["note"] == "fine"


def test_the_own_cloud_backend_gives_the_callback_text_and_puts_only_after_it_returns(tmp_path, monkeypatch):
    """The production backend (own-cloud) runs the write callback against an io.StringIO and PUTs afterwards. Those
    are the two facts the guard rests on: a text handle it can tally, and a raise inside the callback that no PUT
    follows. The real atomic_write runs with _put replaced by a recorder, so no object store is needed."""
    pytest.importorskip("boto3")  # optional: only the own-cloud storage backend (STORAGE_BACKEND=own-cloud) uses it
    import owncloud_backend
    puts = []
    monkeypatch.setattr(owncloud_backend.OwnCloudBackend, "_put",
                        lambda self, target, data, **kw: puts.append((str(target), data)))
    backend = object.__new__(owncloud_backend.OwnCloudBackend)
    p = tmp_path / "guardrails.jsonl"
    refused = gate.guard_rewrite(p, lambda h: h.write(json.dumps({"id": "x", "note": "ping " + OWNER}) + "\n"))
    with pytest.raises(gate.OwnerPiiRefused):
        backend.atomic_write(p, refused)
    assert puts == []                                           # the refusal came before any PUT
    clean = gate.guard_rewrite(p, lambda h: h.write(json.dumps({"id": "x", "note": "fine " + OTHER}) + "\n"))
    backend.atomic_write(p, clean)
    assert [t for t, _ in puts] == [str(p)] and b"fine " in puts[0][1]


# --- fail-open, loudly -----------------------------------------------------------------------------------

def test_an_unreadable_owner_address_allows_the_write_and_leaves_a_fail_open_row(tmp_path, monkeypatch, rows):
    monkeypatch.setattr(odc, "owner_email", lambda: "")
    for prim in sorted(PRIMS):
        gate._last_row.clear()
        PRIMS[prim](tmp_path / "guardrails.jsonl", "reach " + OTHER)
    assert len(rows) == len(PRIMS) and {r["decision"] for r in rows} == {"fail_open"}
    assert all("user_email_unset" in r["gate_error"] for r in rows)


def test_a_deliberately_empty_user_email_is_not_a_refusal(tmp_path, monkeypatch, rows):
    monkeypatch.setenv("USER_EMAIL", "")
    PRIMS["append"](tmp_path / "guardrails.jsonl", "ping " + OWNER)
    assert OWNER in (tmp_path / "guardrails.jsonl").read_text(encoding="utf-8")
    assert [r["decision"] for r in rows] == ["fail_open"]


@pytest.mark.parametrize("prim", sorted(PRIMS))
def test_an_owner_value_without_an_at_sign_is_not_a_needle(prim, tmp_path, monkeypatch, rows):
    """A USER_EMAIL that is not an address (a bare word) cannot be matched as one: the class is NOT checked, loudly,
    and the write goes on. Matching the bare word would refuse every record that merely mentions it."""
    monkeypatch.setenv("USER_EMAIL", "operator")
    p = tmp_path / "guardrails.jsonl"
    PRIMS[prim](p, "operator mailed " + OTHER)
    assert "operator mailed" in p.read_text(encoding="utf-8")
    assert [r["decision"] for r in rows] == ["fail_open"] and "user_email_unset" in rows[0]["gate_error"]


def test_a_text_with_no_at_sign_needs_no_owner_and_leaves_no_row(tmp_path, monkeypatch, rows):
    monkeypatch.setattr(odc, "owner_email", lambda: "")
    PRIMS["append"](tmp_path / "guardrails.jsonl", "nothing to see")
    PRIMS["write"](tmp_path / "pipeline.jsonl", "nothing to see")
    assert rows == []


def test_the_fail_open_row_repeats_at_most_once_per_interval(tmp_path, monkeypatch, rows):
    monkeypatch.setattr(odc, "owner_email", lambda: "")
    for _ in range(3):
        PRIMS["append"](tmp_path / "guardrails.jsonl", "reach " + OTHER)
    assert len(rows) == 1
    gate._last_row.clear()
    PRIMS["append"](tmp_path / "guardrails.jsonl", "reach " + OTHER)
    assert len(rows) == 2


def test_a_payload_that_is_not_text_is_allowed_and_leaves_a_fail_open_row(tmp_path, rows):
    cb = gate.guard_rewrite(tmp_path / "guardrails.jsonl", lambda h: h.write(b"\x00@\x01 bytes"))
    sink = io.BytesIO()
    cb(sink)                                                    # a binary handle: the tally cannot judge it
    assert sink.getvalue() == b"\x00@\x01 bytes"                # and the bytes still went through unchanged
    assert [r["decision"] for r in rows] == ["fail_open"] and rows[0]["gate_error"] == "TypeError"


def test_an_error_inside_the_gate_allows_the_write_and_leaves_a_fail_open_row(tmp_path, monkeypatch, rows):
    def boom():
        raise RuntimeError("synthetic")
    monkeypatch.setattr(odc, "owner_email", boom)
    PRIMS["append"](tmp_path / "guardrails.jsonl", "ping " + OWNER)
    PRIMS["write"](tmp_path / "pipeline.jsonl", "ping " + OWNER)
    assert (tmp_path / "guardrails.jsonl").exists() and (tmp_path / "pipeline.jsonl").exists()
    assert {r["decision"] for r in rows} == {"fail_open"}


def test_a_failed_baseline_read_allows_the_write_and_leaves_a_fail_open_row(tmp_path, monkeypatch, rows):
    def boom(*a):
        raise OSError("synthetic")
    monkeypatch.setattr(gate, "_count_in_file", boom)
    PRIMS["write"](tmp_path / "guardrails.jsonl", "ping " + OWNER)
    assert OWNER in (tmp_path / "guardrails.jsonl").read_text(encoding="utf-8")
    assert [r["decision"] for r in rows] == ["fail_open"] and rows[0]["gate_error"] == "OSError"


def test_a_record_that_cannot_be_serialised_is_not_a_refusal_of_the_gate(tmp_path, rows):
    gate.check_append(tmp_path / "guardrails.jsonl", [{"x": object()}], op="locked_append_jsonl")
    assert [r["decision"] for r in rows] == ["fail_open"] and rows[0]["gate_error"] == "TypeError"


def test_a_missing_gate_module_never_stops_a_write(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "owner_pii_store_gate", None)      # an import now raises ImportError
    PRIMS["append"](tmp_path / "guardrails.jsonl", "ping " + OWNER)
    PRIMS["write"](tmp_path / "pipeline.jsonl", "ping " + OWNER)
    err = capsys.readouterr().err
    assert err.count("owner-pii-store-gate: UNAVAILABLE") == 1          # said once per process, not per write
    assert OWNER in (tmp_path / "guardrails.jsonl").read_text(encoding="utf-8")


def test_record_false_leaves_no_row(tmp_path, rows):
    with pytest.raises(gate.OwnerPiiRefused):
        gate.check_append(tmp_path / "guardrails.jsonl", [{"note": OWNER}], op="x", record=False)
    assert rows == []


# --- firing rows ---------------------------------------------------------------------------------------------

def test_a_row_carries_counts_and_names_and_never_the_address(tmp_path, rows):
    p = _carrying(tmp_path)
    _fileops.locked_modify_jsonl(p, lambda items: [dict(items[0], status="done")])
    with pytest.raises(gate.OwnerPiiRefused):
        _fileops.locked_modify_jsonl(p, lambda items: [dict(items[0], a=OWNER, b=OWNER)])
    assert [r["decision"] for r in rows] == ["pass", "block"]
    assert rows[1]["extra"] == {"store": "pipeline.jsonl", "op": "locked_modify_jsonl", "added": 3, "baseline": 1}
    assert OWNER not in json.dumps(rows)


# --- the predicate is outbound_data_class's: same answer, in every chunking ---------------------------------

CORPUS = [OWNER, OWNER.upper(), "a " + OWNER + " b " + OWNER, "x" + OWNER + "y", SHAPED, OTHER, "", "no at here",
          "@", OWNER[:-1], OWNER + OWNER, "line one\nline two " + OWNER + "\nthree " + OWNER.title(),
          "mailto:" + OWNER + "?subject=hi", "\n\n" + OWNER]


@pytest.mark.parametrize("text", CORPUS)
@pytest.mark.parametrize("size", [1, 2, 3, 7, 64, 10 ** 6])
def test_the_tally_agrees_with_the_outbound_predicate_in_every_chunking(text, size):
    found = [f for f in odc.scan(text, user_email=OWNER) if f.cls == odc.CLASS_OWNER_EMAIL]
    tally = gate._Tally(OWNER)
    for i in range(0, len(text), size):
        tally.feed(text[i:i + size])
    assert tally.count == len(found)
    if found:
        assert tally.first_line == found[0].line


# --- the message ----------------------------------------------------------------------------------------------

def test_an_owner_value_that_is_not_a_bare_address_is_never_echoed():
    odd = "Operator <operator@example.com>"
    assert odc.shape_email(odd) == odd                          # the shape function hands it back unchanged
    assert "operator@example.com" not in gate._shape(odd)
    assert gate._shape(OWNER) == SHAPED


def test_a_refusal_names_the_remedy_and_the_exemption(tmp_path):
    with pytest.raises(gate.OwnerPiiRefused) as caught:
        PRIMS["append"](tmp_path / "guardrails.jsonl", OWNER)
    msg = str(caught.value)
    assert "USER_EMAIL" in msg and "Nothing was written" in msg and "never refused here" in msg
    assert "--override" not in msg and "OVERRIDE" not in msg    # no bypass is advertised (there is none)


# --- the registry ---------------------------------------------------------------------------------------------

def test_the_gate_is_registered_like_its_sibling():
    import yaml
    reg = yaml.safe_load((REPO / "core" / "config" / "gates.yaml").read_text(encoding="utf-8"))
    entries = {e["id"]: e for e in reg["gates"] if isinstance(e, dict) and "id" in e}
    entry = entries["owner-pii-store-gate"]
    assert entry["script"] == "core/scripts/owner_pii_store_gate.py" and (REPO / entry["script"]).is_file()
    assert entry["retirement_eligible"] is False and entry["override_flag"] is None
    sites = " ".join(s["file"] for s in entry["sites"])
    assert "core/scripts/_fileops.py" in sites and "mind_api/src/server.py" in sites
    assert set(entries["owner-pii-write-gate"]) <= set(entry) | {"embedded"}
    assert "owner-pii-store-gate" in entries["owner-pii-write-gate"]["fn_description"]
