""": monitor-finding-convert files a tripped probe by the LIVENESS of its target_asp.

core/config/monitor-probes.yaml shipped a deployment-specific probe row (until g-306-916) whose
target_asp named one deployment's aspiration. A world that has a probe's script but not the
aspiration its row names used to file the trip under the literal id, answer aspiration_not_found and lose the escalation.
convert_finding now keeps the probe's own target_asp while it is a LIVE aspiration in the queue
it files into, and otherwise resolves through _escalation_target (the module every framework
canary uses) and records which: `target_asp`, `resolved_via`, `rerouted_from`.

Hermetic: scratch deployments under tmp_path, an injected `goals` corpus and `filer`, no daemon,
no real queue. `_Daemon` knows only what the real add-goal knows here: whether the id is PRESENT
in the named store. It accepts a retired or archived record, so a goal that must not land in a
dead aspiration is asserted on the target the converter CHOSE, never on a refusal.
"""
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent


def _load(modname, filename):
    spec = importlib.util.spec_from_file_location(modname, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


CONV = _load("monitor_finding_convert_target", "monitor-finding-convert.py")
import _escalation_target as ET  # noqa: E402  (the converter put SCRIPTS on sys.path)

PROBE = {"id": "settlement-tick", "script": "world/scripts/probe-x.sh", "on_trip": "file_goal",
         "target_asp": "asp-369", "origin_signal_prefix": "monitor-probe", "priority": "HIGH"}
HOME = ("asp-900", "Operating Rhythm")        # a title the resolver's heuristic reads as the home


def _queue(path, *records):
    """One aspirations.jsonl. A record is (id, title) or (id, title, status[, archived])."""
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for aid, title, *rest in records:
        row = {"id": aid, "title": title, "status": rest[0] if rest else "active", "goals": []}
        if len(rest) > 1:
            row["archived"] = rest[1]
        rows.append(json.dumps(row))
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")


class _Daemon:
    """The add-goal contract as far as the converter meets it: the id must be PRESENT in the
    store `source` names (any status), else aspiration_not_found."""

    def __init__(self, dep):
        self.dep, self.calls, self.filed = dep, [], []

    def __call__(self, target_asp, record, source, osig):
        self.calls.append((target_asp, source))
        store = (self.dep.agent if source == "agent" else self.dep.world) / "aspirations.jsonl"
        present = set()
        if store.is_file():
            present = {json.loads(ln)["id"] for ln in store.read_text(encoding="utf-8").splitlines()
                       if ln.strip()}
        if target_asp not in present:
            raise RuntimeError('{"error": "aspiration_not_found", "detail": '
                               '"Aspiration %s not found in %s"}' % (target_asp, source))
        self.filed.append((target_asp, source, record))
        return "g-900-%d" % len(self.filed)


class _Deployment:
    """A scratch deployment: core/ (no config override), world/ and agent/ queues."""

    def __init__(self, tmp_path, world=(), agent=()):
        self.core, self.world, self.agent = tmp_path / "core", tmp_path / "world", tmp_path / "agent"
        self.core.mkdir()
        if world:
            _queue(self.world / "aspirations.jsonl", *world)
        if agent:
            _queue(self.agent / "aspirations.jsonl", *agent)
        self.daemon = _Daemon(self)

    def trip(self, probe=PROBE, **kw):
        return CONV.convert_finding(probe, "trip evidence", goals=[], filer=self.daemon,
                                    core_root=self.core, world_dir=self.world,
                                    agent_dir=self.agent, **kw)

    def routing(self, asp_id):
        """A deployment-routing.md in the documented shape: this world's own catch-all row first."""
        conv = self.world / "conventions"
        conv.mkdir(parents=True, exist_ok=True)
        (conv / "deployment-routing.md").write_text(
            "# Deployment Routing\n\n| Purpose | Target | `--source` |\n|---|---|---|\n"
            "| Framework-hygiene / maintenance catch-all | **%s** | `world` |\n" % asp_id,
            encoding="utf-8")


# ---- the live arm: a deployment that owns the aspiration is unchanged -------

def test_a_live_target_keeps_its_id_and_its_record(tmp_path):
    dep = _Deployment(tmp_path, world=[("asp-369", "Settlement"), HOME])
    res = dep.trip()
    assert res["filed"] is True and res["error"] is None
    assert dep.daemon.calls == [("asp-369", "world")]
    assert (res["target_asp"], res["resolved_via"]) == ("asp-369", "probe:target_asp")
    assert "rerouted_from" not in res
    # byte-identical to what the converter always built for this probe
    assert dep.daemon.filed[0][2] == CONV.build_record(PROBE, "trip evidence")


# ---- the absent arm: resolved, filed, recorded ------------------------------

def test_an_absent_target_resolves_to_the_worlds_home_instead_of_a_404(tmp_path):
    dep = _Deployment(tmp_path, world=[HOME, ("asp-007", "Domain work")])
    # control: the scratch world REPRODUCES the bug for the literal id (same fake daemon shape)
    with pytest.raises(RuntimeError, match="aspiration_not_found"):
        _Daemon(dep)(PROBE["target_asp"], {}, "world", "x")
    res = dep.trip()
    assert res["filed"] is True and res["error"] is None
    assert dep.daemon.calls == [("asp-900", "world")]          # the id the world HAS
    assert res["target_asp"] == "asp-900" and res["rerouted_from"] == "asp-369"
    assert res["resolved_via"].startswith("resolved:title-heuristic")
    desc = dep.daemon.filed[0][2]["description"]
    assert "Routing: filed into asp-900" in desc and "asp-369" in desc and res["resolved_via"] in desc


@pytest.mark.parametrize("dead", [("retired", False), ("archived", False), ("completed", False),
                                  ("active", True)])
def test_a_dead_target_is_as_absent_as_a_missing_one(tmp_path, dead):
    """The daemon PRESENCE-checks, so it would accept a goal into the dead record. The
    converter must not send it there: nothing selects from a retired or archived queue."""
    dep = _Deployment(tmp_path, world=[("asp-369", "Settlement", *dead), HOME])
    res = dep.trip()
    assert dep.daemon.calls == [("asp-900", "world")], dead
    assert res["rerouted_from"] == "asp-369"


def test_the_deployments_routing_convention_names_the_home_not_the_first_live_id(tmp_path):
    dep = _Deployment(tmp_path, world=[("asp-115", "Recurring Infrastructure Monitoring"),
                                       ("asp-901", "Catch-all home")])
    dep.routing("asp-901")
    res = dep.trip()
    assert dep.daemon.calls == [("asp-901", "world")]
    assert res["resolved_via"] == "resolved:deployment-routing.md"


def test_the_deployments_config_override_wins_even_when_absent_and_says_so(tmp_path):
    """An explicit operator statement is never replaced by a guess (), but an absent
    one announces itself in the finding instead of failing mutely at add time."""
    dep = _Deployment(tmp_path, world=[HOME])
    (dep.core / "config").mkdir()
    (dep.core / "config" / "aspirations.yaml").write_text(
        "stale_cadence:\n  escalation_aspiration: asp-777\n", encoding="utf-8")
    res = dep.trip()
    assert dep.daemon.calls == [("asp-777", "world")] and res["filed"] is False
    assert "WARNING: not present" in res["resolved_via"]


def test_a_probe_with_no_target_resolves_the_same_way_and_reroutes_from_nothing(tmp_path):
    dep = _Deployment(tmp_path, world=[HOME])
    probe = {k: v for k, v in PROBE.items() if k != "target_asp"}
    res = dep.trip(probe)
    assert dep.daemon.calls == [("asp-900", "world")]
    assert "rerouted_from" not in res and res["resolved_via"].startswith("resolved:")
    assert "Routing:" not in dep.daemon.filed[0][2]["description"]


# ---- the queue the add writes to -------------------------------------------

def test_a_target_live_in_the_agent_queue_is_filed_there_when_asked_for_that_queue(tmp_path):
    dep = _Deployment(tmp_path, world=[HOME], agent=[("asp-369", "Agent-side")])
    res = dep.trip(source="agent")
    assert dep.daemon.calls == [("asp-369", "agent")] and res["filed"] is True


def test_a_target_live_only_in_the_other_queue_is_not_live_for_this_one(tmp_path):
    dep = _Deployment(tmp_path, world=[HOME], agent=[("asp-369", "Agent-side")])
    res = dep.trip()                                           # source defaults to the world queue
    assert dep.daemon.calls == [("asp-900", "world")] and res["rerouted_from"] == "asp-369"


def test_a_resolved_home_in_the_agent_queue_is_filed_with_the_agent_source(tmp_path):
    """Filing a resolved id with the wrong --source reproduces the 404 in a new costume."""
    dep = _Deployment(tmp_path, world=[("asp-007", "Domain work")],
                      agent=[("asp-001", "Maintain Agent Health")])
    res = dep.trip()
    assert dep.daemon.calls == [("asp-001", "agent")] and res["filed"] is True


# ---- the loud arm: nothing live is a visible failure, never a drop ---------

def test_a_world_with_no_live_aspiration_fails_visibly_after_one_real_attempt(tmp_path):
    dep = _Deployment(tmp_path)
    res = dep.trip()
    assert dep.daemon.calls == [(ET.DEFAULT_CANDIDATES[0], "world")]    # attempted, not skipped
    assert res["filed"] is False and res["goal_id"] is None and res["deduped"] is False
    assert "aspiration_not_found" in (res["error"] or "")
    assert res["resolved_via"] == "fallback:none-exist" and res["rerouted_from"] == "asp-369"


def test_only_dead_aspirations_is_the_same_loud_failure(tmp_path):
    dep = _Deployment(tmp_path, world=[("asp-369", "Settlement", "archived", True)],
                      agent=[("asp-001", "Maintain Agent Health", "retired")])
    res = dep.trip()
    assert res["filed"] is False and "aspiration_not_found" in (res["error"] or "")
    assert res["resolved_via"] == "fallback:none-exist"


# ---- dry run, ordering, fail-open ------------------------------------------

def test_dry_run_reports_the_resolved_target_and_files_nothing(tmp_path):
    dep = _Deployment(tmp_path, world=[HOME])
    res = dep.trip(dry_run=True)
    assert dep.daemon.calls == [] and res["filed"] is False
    assert res["target_asp"] == "asp-900" and res["rerouted_from"] == "asp-369"
    assert "Routing: filed into asp-900" in res["record"]["description"]


def test_a_duplicate_never_reads_the_queues(tmp_path, monkeypatch):
    """Resolved AFTER the dedup: a probe that trips on every tick until fixed must not
    re-parse two aspiration stores each time just to learn it was already filed."""
    dep = _Deployment(tmp_path, world=[HOME])
    seen = []
    real_resolve, real_ids = CONV._resolve_asp, CONV._live_asp_ids
    monkeypatch.setattr(CONV, "_resolve_asp", lambda *a: seen.append("resolve") or real_resolve(*a))
    monkeypatch.setattr(CONV, "_live_asp_ids", lambda *a: seen.append("ids") or real_ids(*a))
    open_goal = {"status": "pending", "origin_signal": "monitor-probe:settlement-tick"}
    res = CONV.convert_finding(PROBE, "ev", goals=[open_goal], filer=dep.daemon,
                               core_root=dep.core, world_dir=dep.world, agent_dir=dep.agent)
    assert res["deduped"] is True and seen == [] and dep.daemon.calls == []
    dep.trip()                                                 # control: a fresh trip does read them
    assert seen, "the instrument saw nothing: the spies are not wired to the resolution path"


def test_a_resolver_that_raises_falls_back_to_the_literal_target_and_says_so(tmp_path, monkeypatch):
    dep = _Deployment(tmp_path, world=[HOME])

    def boom(*a):
        raise OSError("queue unreadable")
    monkeypatch.setattr(CONV, "_resolve_asp", boom)
    res = dep.trip()                                           # must not raise
    assert dep.daemon.calls == [("asp-369", "world")]          # the escalation is attempted, not lost
    assert res["resolved_via"] == "unchecked:queue unreadable" and "rerouted_from" not in res
    assert res["filed"] is False and "aspiration_not_found" in (res["error"] or "")


def test_a_missing_resolver_import_is_unchecked_not_a_crash(tmp_path, monkeypatch):
    dep = _Deployment(tmp_path, world=[HOME])
    monkeypatch.setattr(CONV, "_resolve_asp", None)            # what the import-failed arm leaves
    res = dep.trip()
    assert dep.daemon.calls == [("asp-369", "world")]
    assert res["resolved_via"].startswith("unchecked:") and "import failed" in res["resolved_via"]
