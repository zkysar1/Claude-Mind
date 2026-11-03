"""test_paid_probe_daemon_parity.py -- guard-7798 wired at every door that writes a selector gate ().

gates.paid_probe is the single module; the daemon is the live write path (guard-547), so a gate that only
the CLI called would pass its own tests and refuse nothing. This file proves the wiring on the real daemon
handlers, one door at a time:

  add_goal                       refuse an uncached registered gate (preconditions, fire_when); accept a cached one
  add (aspiration, embedded)     the bulk path _validate_aspiration
  update_goal field=verification refuse an INTRODUCED offender; never block a write over a legacy one
  update_goal field=fire_when    same
  update_goal_fields             CANNOT write verification or fire_when (the door the gate relies on being closed)
  CLI validate_aspiration        the same refusal

Pattern: DaemonFixture + direct HTTP (hermetic in-process daemon, NOT daemon_integration-marked), as in
test_prose_verification_drift_daemon_parity.py. The registry is a tmp world's config overlay; commands are
fictional.
"""
from __future__ import annotations

import json
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import pytest  # noqa: E402
from _daemon_fixture import DaemonFixture  # noqa: E402
import aspirations  # noqa: E402

PAID = "bash world/scripts/acme-billing-probe.sh"
FREE = "bash core/scripts/plain-local-check.sh"
REGISTRY = "patterns:\n  - id: acme\n    regex: 'acme-billing-probe'\n    min_ttl_minutes: 60\n"


def _gate(command=PAID, **extra):
    return {"id": "pc-acme", "type": "command_succeeds", "command": command, **extra}


def _goal(gid, preconditions=None, fire_when=None):
    g = {"id": gid, "title": f"Seed {gid}", "description": "Seed goal with no verification prose.",
         "status": "pending", "priority": "MEDIUM", "blocked_by": [],
         "verification": {"outcomes": ["x"], "checks": [], "preconditions": preconditions or []},
         "origin_signal": "user_directive", "participants": ["agent"]}
    if fire_when is not None:
        g["fire_when"] = fire_when
    return g


def _make_world(tmp: Path, registry: str | None = REGISTRY) -> Path:
    """asp-100 holds four goals: a clean one, a LEGACY offender, a cached one, and a legacy fire_when offender."""
    world = tmp / "world"
    (world / "config").mkdir(parents=True)
    if registry is not None:
        (world / "config" / "paid-probe-patterns.yaml").write_text(registry, encoding="utf-8")
    asp = {"id": "asp-100", "title": "paid-probe wiring", "motivation": "Test the daemon doors",
           "scope": "project", "priority": "MEDIUM", "status": "active", "created": "2026-05-01T00:00:00",
           "goals": [_goal("g-100-01"),
                     _goal("g-100-02", [_gate()]),
                     _goal("g-100-03", [_gate(cache_ttl_minutes=60)]),
                     _goal("g-100-04", fire_when=_gate())]}
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    agent_dir = tmp / "alpha"
    (agent_dir / "session").mkdir(parents=True)
    (agent_dir / "aspirations.jsonl").write_text("", encoding="utf-8")
    (agent_dir / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


MARK = "matches paid-probe pattern 'acme'"   # only this gate's refusal carries it (not the field allowlist's)


def _post(port: int, path: str, query: dict, body, override_all: bool = False,
          allow_new_field: bool = False) -> tuple[int, str]:
    url = f"http://127.0.0.1:{port}{path}?{urllib.parse.urlencode(query)}"
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", "alpha")
    if override_all:
        req.add_header("X-Mind-Override-All", "test-fixture")
    if allow_new_field:   # fire_when is not in GOAL_KNOWN_FIELDS: the audited override is its only door
        req.add_header("X-Mind-Allow-New-Field", "test-fixture")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _add_goal(port, preconditions=None, fire_when=None):
    body = {k: v for k, v in _goal("g-ignored", preconditions, fire_when).items() if k != "id"}
    body["title"] = "New goal"
    return _post(port, "/v1/aspirations/add-goal", {"asp_id": "asp-100", "source": "world"}, body,
                 override_all=True, allow_new_field=fire_when is not None)


def _update(port, goal_id, field, value):
    return _post(port, "/v1/aspirations/update-goal",
                 {"id": goal_id, "field": field, "source": "world"}, value,
                 allow_new_field=(field == "fire_when"))


def _stored(world: Path, goal_id: str) -> dict:
    for line in (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        for g in json.loads(line).get("goals", []):
            if g["id"] == goal_id:
                return g
    raise AssertionError(f"{goal_id} not on disk")


def _goal_count(world: Path) -> int:
    return sum(len(json.loads(l).get("goals", []))
               for l in (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines() if l.strip())


@pytest.fixture(autouse=True)
def _no_gate_firings(monkeypatch):
    """Keep this file's CLI call out of the production firings store whichever module the session collected.

    _gate_log is silent under pytest, but test_candidate_transition_gate.py sets GATE_LOG_ALLOW_PYTEST=1 at
    import, which lifts that for every test collected in the same session; the CLI test would then log into the
    production META_DIR."""
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST", raising=False)


@pytest.fixture()
def daemon():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            yield df.port, world


# -- add_goal ---------------------------------------------------------------

def test_add_goal_refuses_an_uncached_registered_precondition(daemon):
    port, world = daemon
    before = _goal_count(world)
    status, out = _add_goal(port, [_gate()])
    assert status == 400 and MARK in out, out
    assert "cache_ttl_minutes" in out
    assert _goal_count(world) == before, "a refused goal must not persist"


def test_add_goal_refuses_an_uncached_registered_fire_when(daemon):
    port, world = daemon
    before = _goal_count(world)
    status, out = _add_goal(port, fire_when=_gate())
    assert status == 400 and MARK in out and "fire_when" in out, out
    assert _goal_count(world) == before


def test_add_goal_refuses_a_ttl_below_the_floor(daemon):
    port, _ = daemon
    status, out = _add_goal(port, [_gate(cache_ttl_minutes=5)])
    assert status == 400 and MARK in out and "below the floor" in out, out


def test_add_goal_accepts_a_cached_registered_precondition(daemon):
    port, world = daemon
    before = _goal_count(world)
    status, out = _add_goal(port, [_gate(cache_ttl_minutes=60)])
    assert status == 200, out
    assert _goal_count(world) == before + 1


def test_add_goal_accepts_an_unregistered_command_with_no_ttl(daemon):
    """LOAD-BEARING NEGATIVE: the daemon gate is not 'every command_succeeds needs a cache'."""
    port, _ = daemon
    status, out = _add_goal(port, [_gate(FREE)])
    assert status == 200, out


def test_add_goal_is_unaffected_when_the_world_has_no_registry():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), registry=None)
        with DaemonFixture(world) as df:
            status, out = _add_goal(df.port, [_gate()])
            assert status == 200, out


# -- add (aspiration with embedded goals: _validate_aspiration) ---------------

def test_aspiration_add_refuses_an_embedded_uncached_registered_gate(daemon):
    port, _ = daemon
    goal = {k: v for k, v in _goal("g-ignored", [_gate()]).items() if k != "id"}
    asp = {"title": "Bulk path", "motivation": "bulk", "scope": "project", "priority": "MEDIUM",
           "status": "active", "created": "2026-05-01T00:00:00", "goals": [goal]}
    status, out = _post(port, "/v1/aspirations/add", {"source": "world"}, asp, override_all=True)
    assert status == 400 and MARK in out, (status, out)


# -- update_goal field=verification: introduced-only ----------------------------

def test_a_verification_edit_that_introduces_an_uncached_registered_gate_is_refused(daemon):
    port, world = daemon
    before = _stored(world, "g-100-01")["verification"]
    status, out = _update(port, "g-100-01", "verification",
                          {"outcomes": ["x"], "checks": [], "preconditions": [_gate()]})
    assert status == 400 and MARK in out, out
    assert "edit refused" in out
    assert _stored(world, "g-100-01")["verification"] == before, "a refused edit must not persist"


def test_a_verification_edit_that_adds_a_cached_registered_gate_is_accepted(daemon):
    port, world = daemon
    status, out = _update(port, "g-100-01", "verification",
                          {"outcomes": ["x"], "checks": [], "preconditions": [_gate(cache_ttl_minutes=90)]})
    assert status == 200, out
    assert _stored(world, "g-100-01")["verification"]["preconditions"][0]["cache_ttl_minutes"] == 90


def test_a_verification_edit_stripping_the_cache_from_a_good_gate_is_refused(daemon):
    port, world = daemon
    status, out = _update(port, "g-100-03", "verification",
                          {"outcomes": ["x"], "checks": [], "preconditions": [_gate()]})
    assert status == 400 and MARK in out, out
    assert _stored(world, "g-100-03")["verification"]["preconditions"][0]["cache_ttl_minutes"] == 60


def test_a_defer_write_over_a_legacy_offender_still_lands(daemon):
    """The release path writes the WHOLE verification object.  already holds an uncached registered
    gate; a write that only adds an after_time wait and keeps that gate must not be wedged (retroactive wedge)."""
    port, world = daemon
    wait = {"id": "pc-wait", "type": "after_time", "anchor": "2026-11-01T00:00:00", "delay_seconds": 3600}
    status, out = _update(port, "g-100-02", "verification",
                          {"outcomes": ["x"], "checks": [], "preconditions": [wait, _gate()]})
    assert status == 200, out
    assert [p["id"] for p in _stored(world, "g-100-02")["verification"]["preconditions"]] == ["pc-wait", "pc-acme"]


def test_an_edit_that_adds_a_second_offender_beside_a_legacy_one_is_refused(daemon):
    port, _ = daemon
    other = _gate("bash world/scripts/acme-billing-probe.sh --other")
    status, out = _update(port, "g-100-02", "verification",
                          {"outcomes": ["x"], "checks": [], "preconditions": [_gate(), other]})
    assert status == 400 and MARK in out and "--other" in out, out


# -- update_goal field=fire_when -------------------------------------------------

def test_a_fire_when_edit_that_introduces_an_uncached_registered_gate_is_refused(daemon):
    port, world = daemon
    status, out = _update(port, "g-100-01", "fire_when", _gate())
    assert status == 400 and MARK in out and "fire_when" in out, out
    assert "fire_when" not in _stored(world, "g-100-01")


def test_a_fire_when_edit_with_a_cache_is_accepted(daemon):
    port, world = daemon
    status, out = _update(port, "g-100-01", "fire_when", _gate(cache_ttl_minutes=60))
    assert status == 200, out
    assert _stored(world, "g-100-01")["fire_when"]["cache_ttl_minutes"] == 60


def test_rewriting_a_legacy_fire_when_unchanged_is_not_blocked(daemon):
    port, _ = daemon
    status, out = _update(port, "g-100-04", "fire_when", _gate())
    assert status == 200, out


@pytest.mark.parametrize("field,value", [
    ("verification", {"outcomes": ["x"], "checks": [], "preconditions": [_gate(cache_ttl_minutes=90)]}),
    ("fire_when", _gate(cache_ttl_minutes=90)),
])
def test_a_skipped_registry_entry_is_reported_on_the_edit_path_not_read_as_clean(capfd, field, value):
    """The gate fails open on a typo in the world file; it must say so on EVERY door, or an edit passes
    unchecked in silence."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), registry=REGISTRY + "  - id: typo\n    regex: '('\n")
        with DaemonFixture(world) as df:
            status, out = _update(df.port, "g-100-01", field, value)
            assert status == 200, out
    assert "typo" in capfd.readouterr().err


# -- the door this gate relies on being closed -------------------------------------

@pytest.mark.parametrize("field,value", [
    ("verification", {"outcomes": ["x"], "preconditions": [_gate()]}),
    ("fire_when", _gate()),
])
def test_update_goal_fields_cannot_write_a_selector_gate(daemon, field, value):
    """update-goal-fields applies fields BENEATH every per-field gate. It is narrow on purpose, so it refuses
    these two by name. If it is ever widened to admit them, this gate has a hole: this test is the tripwire."""
    port, world = daemon
    before = _stored(world, "g-100-01")
    status, out = _post(port, "/v1/aspirations/update-goal-fields", {"id": "g-100-01", "source": "world"},
                        {"fields": {field: value}})
    assert status == 400 and "invalid_fields" in out, (status, out)
    assert _stored(world, "g-100-01") == before


# -- CLI half -------------------------------------------------------------------

def _asp(preconditions):
    return {"id": "asp-100", "title": "t", "status": "active", "priority": "MEDIUM", "archived": False,
            "goals": [{"id": "g-100-09", "title": "cli", "status": "pending", "description": "d",
                       "verification": {"outcomes": ["x"], "checks": [], "preconditions": preconditions}}]}


def test_cli_validate_aspiration_refuses_and_accepts_like_the_daemon(tmp_path, monkeypatch):
    world = _make_world(tmp_path)
    monkeypatch.setenv("MIND_WORLD", str(world))
    with pytest.raises(ValueError, match="acme"):
        aspirations.validate_aspiration(_asp([_gate()]))
    aspirations.validate_aspiration(_asp([_gate(cache_ttl_minutes=60)]))
    aspirations.validate_aspiration(_asp([_gate(FREE)]))
