"""POST /v1/store/append designated-minter refusal ().

A deployment can name ONE box that mints reasoning-bank and guardrail ids
(MIND_API_DESIGNATED_MINTER = that box's MACHINE_ID). Two boxes that each mint
the next number clash at a cross-box merge, and the merge renumbers the loser,
so every citation of the loser then names a different record. This suite pins
the refusal at the one handler every add path shares:

  * on any other box the append returns 403 designated_minter_only BEFORE an id
    is allocated, and the store is byte-identical afterwards;
  * a body that carries its own id meets the same refusal (the handler has a
    second way to mint, and it must not be the way around);
  * the override body field lands the write ONLY where the gate would have
    refused, never reaches the stored record, and leaves one single-gate ledger
    row (override-bypass-ledger.jsonl, `gate` set, no slots_filled) naming the
    persisted id;
  * unset, blank or unresolvable settings change nothing: an unreadable value
    must not become a lockout.

The daemon runs IN-PROCESS (running_daemon), so monkeypatch.setenv reaches the
handler on the next request.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

MINTER_ENV = "MIND_API_DESIGNATED_MINTER"
GATE_ID = "designated-minter-gate"


def _post(port: int, path: str, query: dict = None, body: bytes = b"",
          *, agent: str = "alpha"):
    qs = urllib.parse.urlencode(query) if query else ""
    url = (f"http://127.0.0.1:{port}{path}?{qs}" if qs
           else f"http://127.0.0.1:{port}{path}")
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    if agent:
        req.add_header("X-Mind-Agent", agent)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _append(port, store, rec):
    return _post(port, "/v1/store/append", {"store": store},
                 json.dumps(rec).encode("utf-8"))


def _read_jsonl(path: Path):
    if not path.exists():
        return []
    return [json.loads(line) for line in
            path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _store_path(project_root: Path, store: str) -> Path:
    name = {"guardrails": "guardrails.jsonl",
            "reasoning-bank": "reasoning-bank.jsonl"}[store]
    return project_root / "world" / name


def _ledger_path(project_root: Path) -> Path:
    return project_root / "world" / "override-bypass-ledger.jsonl"


def _next_id(path: Path, prefix: str) -> str:
    """The id the allocator would hand out now (the allocator itself, not a copy)."""
    from _fileops import next_id_for_prefix
    return next_id_for_prefix(_read_jsonl(path), prefix)


# Made-up vocabulary: the near-duplicate refusal must not be what stops a record.
def _guard_rec(tag: str, **kw) -> dict:
    base = {
        "rule": f"before the {tag} zorblax manifold is quindled always bleed "
                f"the {tag} wumpus line and record the {tag} gauge reading",
        "category": "test-guard",
        "trigger_condition": f"before any {tag} quindle",
        "source": "g-115-14785-test",
        "tags": ["minter-test"],
    }
    base.update(kw)
    return base


def _rb_rec(tag: str, **kw) -> dict:
    base = {
        "title": f"The {tag} zorblax manifold needs its wumpus line bled first",
        "type": "success",
        "category": "test-cat",
        "content": f"A {tag} quindle run skipped the bleed and the gauge drifted.",
        "applies_to": "framework",
        "tags": ["minter-test"],
    }
    base.update(kw)
    return base


STORES = [
    pytest.param("guardrails", _guard_rec, "guard", id="guardrails"),
    pytest.param("reasoning-bank", _rb_rec, "rb", id="reasoning-bank"),
]


@pytest.fixture
def as_box(monkeypatch):
    """Make this process answer to a chosen MACHINE_ID and designated minter.

    _session_telemetry._machine_id() memoises its answer in a module global, so
    the cache is reset through monkeypatch (restored at teardown)."""
    import _session_telemetry

    def _set(machine_id, minter):
        monkeypatch.setenv("MACHINE_ID", machine_id)
        monkeypatch.setattr(_session_telemetry, "_MACHINE_ID", None)
        if minter is None:
            monkeypatch.delenv(MINTER_ENV, raising=False)
        else:
            monkeypatch.setenv(MINTER_ENV, minter)
    return _set


@pytest.fixture
def gate_firings(monkeypatch):
    """Record every _gate_log.log call the handler makes (decision per gate id)."""
    import _gate_log
    calls = []
    real = _gate_log.log

    def _spy(gate_id, decision, *a, **kw):
        calls.append((gate_id, decision, kw.get("extra") or {}))
        return real(gate_id, decision, *a, **kw)

    monkeypatch.setattr(_gate_log, "log", _spy)
    return calls


# ---------------------------------------------------------------------------
# The refusal
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("store,make,prefix", STORES)
def test_non_minter_is_refused_before_an_id_is_allocated(
        running_daemon, as_box, gate_firings, store, make, prefix):
    root, port = running_daemon
    path = _store_path(root, store)
    as_box("box-two", "box-one")
    before_bytes = path.read_bytes()
    before_count = len(_read_jsonl(path))
    expected_id = _next_id(path, prefix)

    status, body = _append(port, store, make("alpha"))

    assert status == 403, f"non-minter write was not refused: {body}"
    resp = json.loads(body)
    assert resp["error"] == "designated_minter_only"
    # guard-1661 / guard-5593: the refusal carries the machine-checkable facts
    assert resp["store"] == store
    assert resp["machine_id"] == "box-two"
    assert resp["designated_minter"] == "box-one"
    assert "record" not in resp, "a refused write must not echo a record"
    # one line, naming the route a non-minter body has
    assert "\n" not in resp["detail"]
    assert "Encode goal" in resp["detail"] and "wm-append.sh" in resp["detail"]
    # guard-5502 / rb-9686: the deny text does not teach its own bypass
    assert "override" not in body.lower()

    # the store is unchanged by BYTES as well as by record count
    assert path.read_bytes() == before_bytes
    assert len(_read_jsonl(path)) == before_count
    assert not _ledger_path(root).exists(), "a refusal is not an override"
    assert [(g, d) for g, d, _ in gate_firings if g == GATE_ID] == [(GATE_ID, "block")]

    # no id was consumed: with the gate off, the next write gets the id the
    # refused one would have had
    as_box("box-two", None)
    status, body = _append(port, store, make("beta"))
    assert status == 200, body
    assert json.loads(body)["record"]["id"] == expected_id


@pytest.mark.parametrize("store,make,prefix", STORES)
def test_a_caller_supplied_id_meets_the_same_refusal(
        running_daemon, as_box, store, make, prefix):
    """The handler has a second way to mint: a body that carries its own id skips
    the allocator. The refusal sits above both branches."""
    root, port = running_daemon
    path = _store_path(root, store)
    own_id = f"{prefix}-9999"
    rec = make("gamma", id=own_id)
    as_box("box-two", "box-one")
    before_bytes = path.read_bytes()

    status, body = _append(port, store, rec)

    assert status == 403, f"a caller-supplied id got past the gate: {body}"
    assert json.loads(body)["error"] == "designated_minter_only"
    assert path.read_bytes() == before_bytes

    # positive control: with the gate off the same body lands under its own id,
    # so it was the gate, not validation, that stopped it
    as_box("box-two", None)
    status, body = _append(port, store, rec)
    assert status == 200, body
    assert json.loads(body)["record"]["id"] == own_id


@pytest.mark.parametrize("store,make,prefix", STORES)
def test_the_designated_minter_writes_as_today(
        running_daemon, as_box, store, make, prefix):
    root, port = running_daemon
    path = _store_path(root, store)
    expected_id = _next_id(path, prefix)
    # case and surrounding whitespace do not make a box a stranger
    as_box("BOX-One", "  box-one ")

    status, body = _append(port, store, make("delta"))

    assert status == 200, body
    assert json.loads(body)["record"]["id"] == expected_id
    assert not _ledger_path(root).exists()


@pytest.mark.parametrize("setting", [None, "", "   "], ids=["unset", "empty", "blank"])
@pytest.mark.parametrize("store,make,prefix", STORES)
def test_an_unset_setting_behaves_exactly_as_today(
        running_daemon, as_box, gate_firings, store, make, prefix, setting):
    root, port = running_daemon
    path = _store_path(root, store)
    expected_id = _next_id(path, prefix)
    as_box("box-two", setting)

    status, body = _append(port, store, make("epsilon"))

    assert status == 200, body
    assert json.loads(body)["record"]["id"] == expected_id
    assert not _ledger_path(root).exists()
    assert [g for g, _, _ in gate_firings if g == GATE_ID] == []


@pytest.mark.parametrize("failure", ["unknown", "raises"])
def test_an_unresolvable_identity_is_not_a_lockout(
        running_daemon, as_box, monkeypatch, failure):
    """A box whose own identity cannot be read must keep minting: the gate refuses
    on one condition only, a resolved identity that differs from a set minter."""
    import _session_telemetry
    root, port = running_daemon
    as_box("box-two", "box-one")

    def _boom():
        raise OSError("identity unreadable")

    monkeypatch.setattr(_session_telemetry, "_machine_id",
                        (lambda: "unknown") if failure == "unknown" else _boom)

    status, body = _append(port, "guardrails", _guard_rec("zeta"))

    assert status == 200, f"an unreadable identity locked the box out: {body}"


def test_other_stores_are_outside_the_gate(running_daemon, as_box):
    """Scope: only reasoning-bank and guardrails are gated."""
    _, port = running_daemon
    as_box("box-two", "box-one")
    rec = {"name": "minter scope probe pattern",
           "description": "a pattern signature the gate must leave alone",
           "conditions": ["quindle-a", "quindle-b"],
           "expected_outcome": "outcome-wumpus"}

    status, body = _append(port, "pattern-signatures", rec)

    assert status == 200, f"the gate leaked onto another store: {body}"


# ---------------------------------------------------------------------------
# The override
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("store,make,prefix", STORES)
def test_the_override_lands_the_write_and_logs_it(
        running_daemon, as_box, gate_firings, store, make, prefix):
    root, port = running_daemon
    path = _store_path(root, store)
    as_box("box-two", "box-one")
    why = "the operator asked this box to mint the vendor lesson by hand"

    status, body = _append(port, store, make("eta", override_minter=why))

    assert status == 200, f"the override did not land the write: {body}"
    # guard-1000: cite the PERSISTED id, read back from the store, not the echo
    echoed = json.loads(body)["record"]["id"]
    persisted = [r for r in _read_jsonl(path) if r["id"] == echoed]
    assert len(persisted) == 1
    assert "override_minter" not in persisted[0], "transport field leaked into the record"
    assert "override_minter" not in json.loads(body)["record"]

    rows = _read_jsonl(_ledger_path(root))
    assert len(rows) == 1, f"expected one ledger row, found {len(rows)}"
    row = rows[0]
    # a daemon-side single gate writes the cross-lane shape: its own `gate`, and
    # no slots_filled (nothing was slot-filled; gate-overrides.md)
    assert row["gate"] == GATE_ID
    assert "slots_filled" not in row and "gate_ids" not in row
    assert row["justification"] == why
    assert row["agent"] == "alpha"
    assert re.fullmatch(r"[0-9a-f]{12}", row["override_token"])
    ctx = row["context"]
    assert ctx["store"] == store
    assert ctx["machine_id"] == "box-two"
    assert ctx["designated_minter"] == "box-one"
    assert ctx["record_id"] == persisted[0]["id"]
    assert [(g, d) for g, d, _ in gate_firings if g == GATE_ID] == [(GATE_ID, "override")]


@pytest.mark.parametrize("bad", ["", "   ", True, 1, ["why"]],
                         ids=["empty", "blank", "true", "int", "list"])
def test_an_override_without_a_justification_does_not_override(
        running_daemon, as_box, bad):
    root, port = running_daemon
    path = _store_path(root, "guardrails")
    as_box("box-two", "box-one")
    before_bytes = path.read_bytes()

    status, body = _append(port, "guardrails", _guard_rec("theta", override_minter=bad))

    assert status == 403, f"a non-justification overrode the gate: {body}"
    assert path.read_bytes() == before_bytes
    assert not _ledger_path(root).exists()


@pytest.mark.parametrize("me,minter", [("box-one", "box-one"), ("box-two", None)],
                         ids=["on-the-minter", "gate-off"])
def test_the_override_is_inert_where_nothing_is_refused(
        running_daemon, as_box, me, minter):
    """Nothing was bypassed, so nothing is logged, and the flag is still not stored."""
    root, port = running_daemon
    path = _store_path(root, "guardrails")
    as_box(me, minter)

    status, body = _append(port, "guardrails",
                           _guard_rec("iota", override_minter="belt and braces"))

    assert status == 200, body
    echoed = json.loads(body)["record"]["id"]
    persisted = next(r for r in _read_jsonl(path) if r["id"] == echoed)
    assert "override_minter" not in persisted
    assert not _ledger_path(root).exists(), "an unused override was logged as a bypass"


def test_an_override_whose_write_fails_is_not_logged_as_a_bypass(running_daemon, as_box):
    """A 409 near-duplicate lands nothing, so there is no bypass to record."""
    root, port = running_daemon
    as_box("box-two", None)
    status, _ = _append(port, "guardrails", _guard_rec("kappa"))
    assert status == 200
    as_box("box-two", "box-one")

    status, body = _append(port, "guardrails",
                           _guard_rec("kappa", override_minter="seeded twin"))

    assert status == 409, f"expected the near-duplicate refusal: {body}"
    assert not _ledger_path(root).exists()


# ---------------------------------------------------------------------------
# The setting must reach the daemon
# ---------------------------------------------------------------------------

def test_the_setting_reaches_the_gate_through_env_local(tmp_path, monkeypatch, as_box):
    """The daemon loads ONLY an exact allowlist of keys from .env.local. A key the
    handler reads but the loader skips is a control that silently does nothing
    (guard-3485; six earlier keys went inert this way), and a fence over a token that
    never arrives verifies green against its own logic (rb-8570). So this drives the
    REAL loader against a real .env.local and then asks the gate what it sees.
    Mutation proof: delete the key from _N3_ALLOWED_EXACT and this fails."""
    from mind_api.src.__main__ import _load_env_local
    from mind_api.src.endpoints import store

    as_box("box-two", None)
    monkeypatch.delenv("NOT_ON_THE_ALLOWLIST", raising=False)
    (tmp_path / ".env.local").write_text(
        f"{MINTER_ENV}=box-one\nNOT_ON_THE_ALLOWLIST=leaked\n", encoding="utf-8")
    saved = dict(os.environ)
    try:
        _load_env_local(tmp_path)
        loaded = os.environ.get(MINTER_ENV)
        control = os.environ.get("NOT_ON_THE_ALLOWLIST")
        verdict = store._minter_verdict("guardrails")
    finally:
        os.environ.clear()
        os.environ.update(saved)

    # the control key proves the loader filters, so "loaded" below means "allowlisted"
    assert control is None, "the loader took a key that is not on its allowlist"
    assert loaded == "box-one", "the loader skipped the designated-minter key"
    assert verdict == {"store": "guardrails", "machine_id": "box-two",
                       "designated_minter": "box-one"}


def test_the_handler_reads_the_key_in_the_form_the_read_loadable_pin_scans():
    """test_owncloud_sync_controls.py scans endpoint modules for the literal
    os.environ.get("MIND_API_...") and fails a key the loader cannot load. Reading
    the key through a constant would hide it from that pin."""
    handler = (Path(__file__).resolve().parents[2] / "mind_api" / "src" / "endpoints"
               / "store.py").read_text(encoding="utf-8")
    assert f'os.environ.get("{MINTER_ENV}"' in handler
