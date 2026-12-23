"""agent-watchdog worker-Body role filtering ().

Until this landed, `agent-watchdog.py --tick` had exactly ONE caller in the
tree — iteration-close.sh:2554 — and the worker loop deliberately skips
iteration-close. So no watchdog probe had ever executed on a worker box. The
fix is a wiring change plus a role filter, and the filter is the part that
needs pinning: five of the ten probes read reducer-shaped state that a worker
deliberately does not have, so enabling the whole set would install probes that
are structurally incapable of firing — coverage in appearance only.

The load-bearing test here is `test_healthy_worker_tick_emits_no_critical_event`
(verify criterion (c)). A worker is IDLE+autonomous by design, and that exact
tuple has already fooled two other gates; a filter that let HeartbeatProbe run
would report a healthy worker as dead on every single tick.
"""

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    from _paths import PROJECT_ROOT
except Exception:
    PROJECT_ROOT = Path(__file__).resolve().parents[3]

WD_PATH = PROJECT_ROOT / "core" / "scripts" / "agent-watchdog.py"


def _load():
    spec = importlib.util.spec_from_file_location("agent_watchdog_under_test", WD_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


wd = _load()


@pytest.fixture(autouse=True)
def _isolated_world(tmp_path, monkeypatch):
    """Point WORLD_DIR at an empty tmp world for every test in this file.

    WHY, stated as observed fact rather than inferred: FreshnessProbe._world_dir()
    ignores the WatchdogContext entirely and does a deferred
    `from _paths import WORLD_DIR`, so it scans the LIVE world no matter what tmp
    tree a test builds. Measured on this fleet, that live world carries a REAL
    finding -- world/conventions/cross-repo-lodestar.md points at a Windows
    canonical (`C:/Users/...`) that cannot exist on a Linux box -- so the probe
    correctly emits `freshness/canonical_missing` (severity info) and it lands in
    the WORKER set, because `freshness` is legitimately WORKER_SAFE.

    So neither reading the goal offered was right. The emitter is NOT buggy and
    must NOT be scoped: suppressing it would hide a genuine world-level finding
    on every worker box. And the assertion is NOT too strict -- it is measuring
    something it never meant to. This file asks what the ROLE FILTER admits about
    a worker-shaped TREE; the world is out of that scope, so it is ISOLATED here
    rather than filtered at the assertion (which is what the severity filter did
    the first time, and what this goal forbids repeating).

    SHAPE IS LOAD-BEARING (guard-1415). `import _paths` INSIDE the fixture body is
    shape (ii): it resolves sys.modules at RUN time, immune by construction to the
    sibling-suite purge that would otherwise leave setattr patching a stale module
    object while the deferred import above reads a fresh one still holding live
    repo paths. The setitem pin holds that module identity for the same reason.
    monkeypatch throughout, never a module-level stub, so teardown is an unwind
    and not a re-init (guard-1165).
    """
    import _paths

    world = tmp_path / "_isolated_world"
    (world / "conventions").mkdir(parents=True)
    monkeypatch.setitem(sys.modules, "_paths", _paths)
    monkeypatch.setattr(_paths, "WORLD_DIR", world)
    return world


def _ctx(role, agent_dir):
    return wd.WatchdogContext(
        agent_name="testagent",
        agent_dir=Path(agent_dir),
        project_root_path=PROJECT_ROOT,
        body_role=role,
    )


# Every probe build_probes registers on a reducer.
#
# EXHAUSTIVE BY DESIGN — do not relax this to a count or a floor. A new probe
# MUST fail these tests, because "can a worker Body run this?" is a decision
# someone has to make deliberately; a self-updating assertion would let a
# reducer-shaped probe reach workers silently, which is the whole defect
#  exists to prevent.
#
# It has already earned that TWICE. WorkerStallProbe landed from the peer-side half
# of this same goal and reddened three tests here, forcing the classification below.
# ClaimHeartbeatProbe () then reddened the same three, and was classified
# reducer-shaped: its marker is written by heartbeat-tick.sh only when renewal of the
# cross-machine runner CLAIM lease fails, and a worker Body never holds that lease —
# so on a worker the marker is always absent and the probe is inert by construction.
# Note that probe shipped WITH a passing worker-inertness test of its own; that test
# asserted the worker side and said nothing about the reducer roster, which is exactly
# the gap this exhaustive pin covers.
#
# THIRD earning (): GitDriftProbe reddened the same three and was
# classified WORKER-SAFE — the first probe since the filter landed to be added to
# WORKER_SAFE_PROBES rather than excluded. The decision rests on measurement, not
# on the probe reading box-level state alone: the boxes that actually forked were
# cc-07 (342 ahead since 2026-08-08) and cc-08 (223 unpushed commits in 3 days),
# and NEITHER was the reducer. A worker Body has the same checkout, the same host
# disk, and pushes its own refs/workers/<agent>/<sid> carrier, so this is not
# merely a probe a worker CAN run — it is the role where the condition it detects
# accumulates. Excluding it would have left the measured incident undetected.
#
# FOURTH earning (): SleepChildProbe reddened the same three and was
# classified WORKER-SAFE, for git-drift's reason and on measurement: the shell it
# reports is ANOTHER pane's (a wedged pane cannot tick its own watchdog), and /proc
# is box-level, so the reader has to be any Body on the box, workers included. It
# writes nothing and keeps no fleet lease, so no exclusion bucket's reason is true
# of it.
#
# FIFTH earning (): LockStaleBreakProbe reddened the same three and was
# classified WORKER-SAFE, on mirror-wedge's reasoning. It reads the BOX-local
# spawn.log and keeps a box-scoped goal lease, and the lost lock it counts is
# suffered by whichever Body held it.
#
# SIXTH earning (): HookExpiryProbe reddened the same three and was classified
# WORKER-SAFE, on lock-stale-break's reasoning. It reads the BOX-local dispatcher log and
# keeps only a byte offset as tick state; the hook that fails open when a dispatcher child
# expires is skipped for whichever Body made the call, reducer or not.
#
# SEVENTH earning (): GitIndexLockProbe is WORKER-SAFE, on git-drift's
# reasoning. It reads the BOX-local .git/index.lock and process table, and the box
# where such a lock sits unnoticed is one whose Bodies do not commit.
#
# EIGHTH earning (): PointerLossProbe is WORKER-SAFE, on
# lock-stale-break's reasoning. It reads the BOX-local daemon.log (where
# PointerWatch writes its pointer-repair events) and keeps a box-scoped goal
# lease, and a lost pointer file is suffered by whichever Body holds the daemon
# on this box, reducer or not.
ALL_REDUCER_PROBES = {
    "git-index-lock",
    "worker-stall", "running-sid", "heartbeat", "stalled", "background-job",
    "stop-hook-block", "daemon-health", "clock-skew", "freshness",
    "mirror-wedge", "pointer-loss", "lock-stale-break", "memory-headroom", "claim-heartbeat",
    "git-drift", "sleep-child", "hook-expiry", "infra-component", "dependency-funnel", "retrieval-index",
    "peer-liveness", "store-overcap", "release-train", "body-hold-cap",
    "capability-alert",
    "evolution-collision", "cold-snapshot",
}

# Excluded from workers because they read REDUCER-SHAPED STATE a worker
# deliberately does not keep: agent-state RUNNING, running-session-id,
# runner-heartbeat, the cross-machine runner CLAIM lease. On a worker these
# cannot fire, or fire falsely.
EXCLUDED_REDUCER_SHAPED = {
    "running-sid", "heartbeat", "stalled", "background-job", "stop-hook-block",
    "claim-heartbeat",
}

# Excluded for a DIFFERENT reason, kept separate so the distinction survives.
# worker-stall is the PEER-side probe: it watches OTHER boxes and belongs on the
# reducer. It is not "reducer-shaped state" — it would run fine on a worker and
# still be wrong there, because the faults it catches (process death, lost auth)
# kill the in-loop tick along with the loop. Folding it into the set above would
# lose that, and the next reader would think it was excluded for state reasons.
# body-hold-cap () joins it: it watches OTHER Bodies' claims (a Body that
# heartbeats but never finishes), so a worker is not the observer of its own stall.
EXCLUDED_PEER_SIDE = {"worker-stall", "peer-liveness", "body-hold-cap"}

# The THIRD bucket the accounting test below invited someone to name.
# infra-component fits NEITHER of the two above, and forcing it into either
# would record a false reason. It reads no reducer-shaped state (so not the
# first), and its targets are external infrastructure rather than peer Bodies
# (so not the second) — it would run perfectly well on a worker and report
# exactly the right thing.
#
# It is excluded because it would report the right thing TWICE. Two Bodies of
# one agent polling the same endpoint on the same cadence produce two alerts
# for one fault, and a duplicated alert erodes trust in the signal faster than
# a late one does. One poller per agent, and the reducer is the Body that is
# always present. The cost of the exclusion is bounded and known: on a box
# running only a worker, external components go unpolled until a reducer ticks.
# retrieval-index () joins this bucket for the same reason, and the
# match is exact rather than approximate: it censuses a FLEET condition — every
# agent's published index model against the configured one — so N Bodies running
# it on the same cadence produce N alerts for one drifted box. One reader per
# agent, the reducer.
#
# Note the deliberate asymmetry with its own DATA leg, which is NOT excluded from
# anything: heartbeat-tick publishes each box's block from EVERY box, above the
# agent-state gate, precisely because a cross-box worker is the Body least likely
# to be noticed. PUBLISHING must be everywhere; REPORTING must be one place.
# Reading this exclusion as "the retrieval-index feature is reducer-only" would
# invert that and is the misreading to guard against.
#
# evolution-collision () joins for the same reason, and the match is
# exact (guard-6875): it censuses a FLEET store -- the merge-registered evolution
# streams every box shares -- so N Bodies ticking it would report one collision N
# times. It reads no reducer-shaped state (not bucket 1), watches rows rather than
# peer Bodies (not bucket 2), and the goal it files is deduped by an open goal, with
# no retire lease to race (not bucket 4), nor a per-box state log (not bucket 5).
#
# cold-snapshot () joins for the same reason, and the match is exact
# (guard-6875): it reads ONE marker object the whole fleet shares, so N Bodies
# polling it on one cadence would report one late backup N times. It reads no
# reducer-shaped state (not bucket 1), watches an object rather than peer Bodies
# (not bucket 2), and files through a dedup keyed on origin_signal with no retire
# lease to race (not bucket 4) and no single-writer per-box state to corrupt (not
# bucket 5). Its call site is the reducer's watchdog tick, so the cost is the same
# stated one: a worker-only box takes no reading, and any reducer's poll reads the
# same marker.
EXCLUDED_DUPLICATE_SUPPRESSED = {"infra-component", "retrieval-index", "evolution-collision",
                                 "cold-snapshot"}

# The FOURTH bucket. dependency-funnel reads the shared QUEUES (world + agent
# aspirations), which a worker holds a copy of, so it is not reducer-shaped
# state (bucket 1); it watches goals, not peer boxes (not bucket 2); and it
# would not merely alert twice — it FILES and RETIRES goals, and two Bodies
# racing that lease is a correctness problem, not a trust one (not bucket 3).
# It is excluded because the queue has one owner: the reducer runs
# iteration-close, which is the only caller of the tick, and files the goals
# every Body then claims. A worker never reaches this tick at all; registering
# the probe there would be coverage in appearance only (the  shape).
#
# release-train () joins because this bucket's reason is TRUE of it,
# not because the bucket is nearest (guard-6875): it keeps a fleet-wide lease IN
# THE GOAL QUEUE -- files one investigate:release-train-stalled-past-<tag> goal
# and retires it when a newer tag lands -- so two Bodies ticking it would race
# that file/retire lease exactly as they would the funnel's. It reads no
# reducer-shaped state (not bucket 1), watches the tag train rather than peer
# Bodies (not bucket 2), and a second runner costs a raced lease, not a
# duplicated alert (not bucket 3).
#
# capability-alert () joins for the same TRUE reason: it keeps one
# lease per (box, feature) in the goal queue, filing a drift_detected goal when a
# box reports a feature off and retiring it when the box reports it on, so two
# Bodies ticking it would race those leases. It also mails, so a second runner
# would duplicate the alert too, but the raced lease is the correctness problem
# and the reason recorded here. Its DATA leg runs everywhere: every Body's
# heartbeat publishes its own box's capability line (the retrieval-index note in
# bucket 3 applies word for word).
EXCLUDED_QUEUE_OWNER = {"dependency-funnel", "release-train", "capability-alert"}

# The FIFTH bucket (), named rather than forced into bucket 4 above.
# store-overcap shares bucket 4's CLASS — a correctness problem, not a trust one
# — but not its reason, and recording it as "the queue has one owner" would be
# false of it: it never touches the goal queue.
#
# It is not bucket 1 (the store registry and its log are perfectly readable on a
# worker), not bucket 2 (it watches this box's own stores, not peer Bodies), and
# not bucket 3 (the cost of a second runner is not a duplicated alert).
#
# It is excluded because its detector WRITES, and its write is a single-writer
# per-box state machine. detect_overcap fires only on a store that was over cap
# on the PREVIOUS RECORDED RUN, and the ratchet that keeps known debt quiet is
# carried forward through those same records. Two Bodies on one box ticking it
# would interleave their runs into one consecutive-run history, so "the previous
# run" would sometimes be the other Body's — silently corrupting the comparison
# BOTH the fire rule and the ratchet are computed from. That is a wrong answer,
# not a noisy one. One writer per box, and the reducer is the Body that is
# always present.
#
# The cost is bounded, known, and stated rather than papered over: on a box
# running only a worker, no reading is taken at all, because the worker loop
# skips iteration-close and never reaches the tick (the  shape).
EXCLUDED_SINGLE_WRITER_STATE = {"store-overcap"}


# ---------------------------------------------------------------------------
# Role detection
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "env,expected",
    [
        ({"BODY_ROLE": "worker"}, True),
        ({"BODY_ROLE": "WORKER"}, True),      # hook writes lowercase; be tolerant
        ({"BODY_ROLE": " worker "}, True),
        ({"BODY_ROLE": "reducer"}, False),
        ({"BODY_ROLE": ""}, False),
        ({}, False),                          # absent => reducer, the safe default
    ],
)
def test_is_worker_body_reads_body_role(env, expected):
    assert wd.is_worker_body(env) is expected


def test_default_role_is_reducer(tmp_path):
    """An unset role must not silently narrow the reducer's probe set.

    Asserted as "default set == explicit-reducer set" rather than against a
    literal count: the invariant is that omitting the role changes NOTHING, and
    stating it that way keeps this test about the default while
    ALL_REDUCER_PROBES carries the roster.
    """
    ctx = wd.WatchdogContext(
        agent_name="a", agent_dir=tmp_path, project_root_path=PROJECT_ROOT
    )
    assert ctx.body_role == "reducer"
    default_names = {p.name for p in wd.build_probes(ctx)}
    explicit_names = {p.name for p in wd.build_probes(_ctx("reducer", tmp_path))}
    assert default_names == explicit_names
    assert default_names == ALL_REDUCER_PROBES


# ---------------------------------------------------------------------------
# The filter
# ---------------------------------------------------------------------------

def test_worker_registers_exactly_the_box_level_probes(tmp_path):
    names = {p.name for p in wd.build_probes(_ctx("worker", tmp_path))}
    assert names == set(wd.WORKER_SAFE_PROBES)
    # Literal, never len(WORKER_SAFE_PROBES) — the equality above already pins the
    # set, so a self-derived count would assert nothing. This number is the second
    # signature required when a probe joins the worker roster (git-drift, 2026-08-14;
    # sleep-child, ; lock-stale-break, 2026-11-01; hook-expiry, ;
    # git-index-lock, ; pointer-loss, ).
    assert len(names) == 11


def test_reducer_still_registers_every_probe(tmp_path):
    """The filter must not change the reducer path — this is the regression half."""
    names = {p.name for p in wd.build_probes(_ctx("reducer", tmp_path))}
    assert names == ALL_REDUCER_PROBES
    assert set(wd.WORKER_SAFE_PROBES) < names


def test_worker_safe_probe_names_all_exist(tmp_path):
    """Every name in the allowlist must resolve to a real probe.

    This exists because the first draft wrote the names with UNDERSCORES while
    Probe.name uses HYPHENS. Only "freshness" matched, so a worker silently
    registered 1 probe instead of 5 — and the wiring looked entirely correct
    from the call site. A typo'd allowlist and a working one are
    indistinguishable without this assertion.
    """
    real = {p.name for p in wd.build_probes(_ctx("reducer", tmp_path))}
    unknown = set(wd.WORKER_SAFE_PROBES) - real
    assert unknown == set(), f"allowlist names match no probe: {sorted(unknown)}"


def test_excluded_probes_are_accounted_for_by_reason(tmp_path):
    """Every exclusion must have a STATED reason, and the reasons differ.

    Asserting the union alone would let a future probe be dropped from workers
    for no recorded reason — the exclusion list would still balance. Splitting
    it forces each new exclusion into one of the buckets, or into a new one
    someone has to name. That invitation has now been taken up once:
    infra-component arrived fitting neither original bucket and added
    EXCLUDED_DUPLICATE_SUPPRESSED rather than being filed under a reason that
    was not true of it.
    """
    all_names = {p.name for p in wd.build_probes(_ctx("reducer", tmp_path))}
    excluded = all_names - set(wd.WORKER_SAFE_PROBES)
    buckets = (EXCLUDED_REDUCER_SHAPED, EXCLUDED_PEER_SIDE,
               EXCLUDED_DUPLICATE_SUPPRESSED, EXCLUDED_QUEUE_OWNER,
               EXCLUDED_SINGLE_WRITER_STATE)
    assert excluded == set().union(*buckets)
    # The buckets are genuinely disjoint — a probe excluded for two reasons
    # would mean one of the rationales is wrong about it.
    assert sum(len(b) for b in buckets) == len(set().union(*buckets))


def test_peer_side_probe_is_not_offered_to_workers(tmp_path):
    """worker-stall must never register on a worker.

    Pinned separately from the accounting test above because this is the
    behavioural claim: a worker running the peer-side stall probe would be
    watching itself with a detector whose premise is out-of-process
    observation, and it would look like coverage.
    """
    worker_names = {p.name for p in wd.build_probes(_ctx("worker", tmp_path))}
    assert EXCLUDED_PEER_SIDE.isdisjoint(worker_names)
    # Positive control: it IS registered on the reducer, so the assertion above
    # is about the filter and not about the probe having quietly disappeared.
    reducer_names = {p.name for p in wd.build_probes(_ctx("reducer", tmp_path))}
    assert EXCLUDED_PEER_SIDE <= reducer_names


# ---------------------------------------------------------------------------
# WHY those five are excluded — pinned, not asserted in prose only
# ---------------------------------------------------------------------------

def test_classify_stalled_is_dead_on_worker_shape():
    """A worker is IDLE by design, so the stall classifier returns None.

    Both guards fail independently, which is why StalledProbe is excluded
    rather than taught the worker shape: even given a RUNNING state it would
    read `runner-heartbeat`, which a worker never writes.
    """
    # IDLE + perfectly fresh heartbeat + very stale diary — the shape that WOULD
    # be a wedge on a reducer. On a worker it must not classify at all.
    assert wd.classify_stalled("IDLE", 5.0, 99999.0, 600.0, 3600.0) is None
    # And with no heartbeat file at all (hb age None), which is the real worker case.
    assert wd.classify_stalled("IDLE", None, 99999.0, 600.0, 3600.0) is None
    # Positive control: the same inputs on a RUNNING reducer DO classify, so the
    # None above is the worker shape and not a broken classifier.
    assert wd.classify_stalled("RUNNING", 5.0, 99999.0, 600.0, 3600.0) == "stalled"


# ---------------------------------------------------------------------------
# Verify criterion (c) — the load-bearing negative
# ---------------------------------------------------------------------------

def _worker_shaped_tree(tmp_path):
    """IDLE + autonomous, body-heartbeat present, NO runner-heartbeat, NO running-sid."""
    agent_dir = tmp_path / "agents" / "testagent"
    (agent_dir / "session").mkdir(parents=True)
    (agent_dir / "session" / "agent-state").write_text("IDLE", encoding="utf-8")
    (agent_dir / "session" / "agent-mode").write_text("autonomous", encoding="utf-8")
    (agent_dir / "session" / "body-heartbeat-sid.json").write_text("{}", encoding="utf-8")
    (agent_dir / "session" / "execution-diary.jsonl").write_text(
        json.dumps({"goal_id": "g-1"}) + "\n", encoding="utf-8"
    )
    return agent_dir


def _events_for_role(agent_dir, role):
    """Every event the role's probe set emits against this tree, any severity."""
    out = []
    for probe in wd.build_probes(_ctx(role, agent_dir)):
        try:
            for ev in probe.check() or []:
                out.append((probe.name, ev.event, ev.severity))
        except Exception:
            # A probe raising on a worker-shaped tree is a separate finding; the
            # watchdog already wraps probe errors, and it is not a spurious event.
            continue
    return out


def test_healthy_worker_tick_reports_nothing_about_worker_shaped_state(tmp_path):
    """A HEALTHY worker must not report events about state it does not keep.

    Verify criterion (c), and the goal calls it load-bearing: a worker is IDLE +
    autonomous by design, and that exact tuple has already fooled two other
    gates this week.

    Asserted on EVENTS OF ANY SEVERITY, not on criticals. The first draft
    filtered `severity == "critical"` and passed trivially — the spurious
    heartbeat event is severity `info`, so the assertion was true for a reason
    that had nothing to do with the filter under test. Its paired control
    (below) is what exposed that, which is the entire reason the control exists.

    NARROWED 2026-08-29 (g-368-60) FROM `events == []` TO PROVENANCE — and NOT
    back to a severity filter, which is what hid the first draft. `== []` asserted
    a property of AMBIENT STATE THIS FIXTURE DOES NOT OWN (guard-4425). Every
    WORKER_SAFE probe is BOX-level by construction — the tick's own banner lists
    them as "clock-skew, daemon-health, freshness, git-drift, memory-headroom,
    mirror-wedge" — and they read the real world, not `tmp_path`. `_ctx` redirects
    only `agent_dir`; `project_root_path` is the REAL PROJECT_ROOT. So any real
    box condition reddens this test for reasons that have nothing to do with a
    worker.

    MEASURED, which is what settles it between "scope the emitter" and "narrow the
    assertion": with an EMPTY agent dir the worker set emits the IDENTICAL
    ('freshness', 'canonical_missing', 'info'), so the event does not depend on
    worker-shaped state at all. Pointing project_root_path at tmp_path does NOT
    suppress it either (the pointer scan resolves the world independently) and
    adds a critical daemon_unreachable. The emitter is right; it reports a real
    pointer-doc condition, and scoping it by ROLE would suppress a genuine
    box-level finding.

    So the property actually worth pinning is the one the docstring already names
    — a worker must not report about state it does NOT KEEP — i.e. no
    reducer-shaped probe leaked into the worker set. Ambient box events from
    worker-SAFE probes are legitimate and are not this test's business.

    This is a coverage-shaped assertion, which has zero power against OVER-matching
    on its own (guard-1836): if WORKER_SAFE_PROBES contained every probe it would
    pass vacuously. What rules that out is the paired control below, which asserts
    the reducer set reports probes OUTSIDE WORKER_SAFE_PROBES on this same tree.
    DO NOT DELETE THAT CONTROL — without it this assertion is hollow.
    """
    agent_dir = _worker_shaped_tree(tmp_path)
    events = _events_for_role(agent_dir, "worker")
    leaked = {name for name, _, _ in events} - set(wd.WORKER_SAFE_PROBES)
    assert not leaked, (
        "reducer-shaped probe(s) reached a worker Body: %r (all events: %r)"
        % (sorted(leaked), events)
    )


def test_unfiltered_set_does_report_on_the_same_worker_tree(tmp_path):
    """Positive control: the filter is what makes the test above meaningful.

    Same tree, reducer probe set. If this were empty, the assertion above would
    be proving that nothing fires anywhere rather than that the filter works —
    a green that means nothing (rb-245 / guard-2421, with the sign flipped).

    Measured on the live cc-08 worker before the filter existed: a reducer-mode
    tick emitted `heartbeat: heartbeat_missing (state=IDLE age=-s)` against a
    perfectly healthy worker.
    """
    agent_dir = _worker_shaped_tree(tmp_path)
    events = _events_for_role(agent_dir, "reducer")
    assert events, (
        "expected the unfiltered reducer set to report on a worker-shaped tree; "
        "an empty result here would make the filter test above vacuous"
    )
    reported = {name for name, _, _ in events}
    assert reported - set(wd.WORKER_SAFE_PROBES), (
        "the reducer-only events should come from the EXCLUDED probes; got %r" % (events,)
    )


# ---------------------------------------------------------------------------
# Verify criterion (b) — "induce a stall on a worker and show the probe fires"
# ---------------------------------------------------------------------------

def test_induced_box_fault_DOES_fire_on_a_worker(tmp_path, monkeypatch):
    """The delivered coverage is not vacuous: a real fault reaches a worker.

    Criterion (b) asks to induce a stall and show a probe fires. The STALL half
    is not satisfiable here and is reported as such in the close — StalledProbe
    is excluded by design, and the measurement behind that (diary gaps of
    34/56/92/28/15 min on cc-08, one entry per goal) says no threshold can
    separate a stall from a long work unit on a worker.

    But the same question applies to the five probes that ARE enabled, and it is
    the exact defect this goal is about: shipping probes that never fire reads as
    coverage and is not. Without this test the suite proves only that a healthy
    worker stays quiet — which a completely inert probe set would also satisfy.
    So: induce a genuine box-level fault and require the WORKER set to report it.

    memory-headroom is the inducible one — it reads no agent state at all, only
    /proc, so it is a pure function of two module helpers and a threshold.
    """
    agent_dir = _worker_shaped_tree(tmp_path)
    # 8 GiB box, one Claude process holding 7 GiB => 87.5%, over the default.
    monkeypatch.setattr(wd, "_mem_total_kb", lambda: 8 * 1024 * 1024)
    monkeypatch.setattr(wd, "_claude_rss_kb", lambda: [(4242, "claude", 7 * 1024 * 1024)])
    # The probe MAILS A HUMAN on a critical event (agent-watchdog.py
    # _notify_critical_memory, added 2026-08-22 c93d8d79e3 -- AFTER this
    # test landed 2026-08-06, so the fixture below never pinned it:
    # guard-2478, the function grew past the seam). Unstubbed, every suite
    # run on every box emailed this FIXTURE payload as if it were a real
    # reading (). The emitter now also refuses under pytest;
    # this stub keeps the test honest independently of that env guard.
    monkeypatch.setattr(wd, "_notify_critical_memory",
                        lambda s, m: {"sent": True, "stub": True})

    events = _events_for_role(agent_dir, "worker")
    assert events, "induced memory pressure produced NO event on a worker"
    names = {name for name, _, _ in events}
    assert "memory-headroom" in names, f"expected memory-headroom; got {events}"
    sev = {ev: s for _, ev, s in events}
    assert sev.get("memory_pressure") == "critical", (
        "the induced fault must reach the operator as critical, not info: %r" % (events,)
    )


def test_that_induced_fault_is_absent_when_the_box_is_healthy(tmp_path, monkeypatch):
    """Negative control for the test above — the fault is induced, not ambient.

    If memory-headroom fired regardless of the reading, the test above would be
    proving nothing about induction. Same tree, same worker set, healthy numbers.

    NARROWED 2026-08-29 (g-368-60) FROM `== []` TO "memory-headroom is absent", for
    the reason in the sibling above: `== []` swept in ambient events from other
    worker-SAFE box probes (measured: ('freshness','canonical_missing','info'),
    which fires even against an EMPTY agent dir) and reddened a control whose
    subject is memory pressure alone. The narrowing is by SUBJECT, not severity —
    the induced event is `critical` and the ambient one is `info`, so a severity
    filter would have "worked" here for exactly the wrong reason and re-created the
    defect this file already fixed once.

    Discriminating power is unchanged: the paired positive above asserts
    memory-headroom IS present at severity critical under induced pressure, and
    this asserts it is ABSENT on healthy numbers. That pair is the induction claim.
    """
    agent_dir = _worker_shaped_tree(tmp_path)
    monkeypatch.setattr(wd, "_mem_total_kb", lambda: 8 * 1024 * 1024)
    monkeypatch.setattr(wd, "_claude_rss_kb", lambda: [(4242, "claude", 256 * 1024)])
    # The other two host readings the probe takes, pinned healthy: left real, a box
    # under memory or swap pressure adds host_available / swap_exhausted and this
    # "healthy numbers" test reads the box instead of the fixture ().
    monkeypatch.setattr(wd, "_mem_available_kb", lambda: 4 * 1024 * 1024)
    monkeypatch.setattr(wd, "_swap_kb", lambda: (8 * 1024 * 1024, 7 * 1024 * 1024))
    # The probe MAILS A HUMAN on a critical event (agent-watchdog.py
    # _notify_critical_memory, added 2026-08-22 c93d8d79e3 -- AFTER this
    # test landed 2026-08-06, so the fixture below never pinned it:
    # guard-2478, the function grew past the seam). Unstubbed, every suite
    # run on every box emailed this FIXTURE payload as if it were a real
    # reading (). The emitter now also refuses under pytest;
    # this stub keeps the test honest independently of that env guard.
    monkeypatch.setattr(wd, "_notify_critical_memory",
                        lambda s, m: {"sent": True, "stub": True})
    names = {name for name, _, _ in _events_for_role(agent_dir, "worker")}
    assert "memory-headroom" not in names, (
        "memory-headroom fired on healthy numbers, so the induction test above "
        "proves nothing; got probes %r" % (sorted(names),)
    )


# ---------------------------------------------------------------------------
# THE WIRING, as opposed to the filter ()
#
# Everything above pins WHICH probes a worker registers. Nothing above pins that
# a worker ever REACHES the tick, and that is a different claim — guard-1943:
# pinning the writer says nothing about the wiring. The gap is not theoretical.
#  was filed against a live box on the premise that "the tick has ONE
# live call site, inside do_productivity_check, a reducer-only phase", i.e. that
# no worker reaches it at all. That premise is false — the worker loop
# carries the call at Phase -0.2 — but nothing in the suite would have said so,
# and nothing would notice if that line were deleted tomorrow.
# Since worker-cycle-preamble.sh the call has two hops: worker-loop/SKILL.md runs
# that script as its one preamble step, and the script runs the tick. The by-hand
# preamble in the rare-branches convention, the script's MANUAL fallback, keeps
# the `Bash:` line.
# ---------------------------------------------------------------------------

WORKER_LOOP_SKILL = PROJECT_ROOT / ".claude" / "skills" / "worker-loop" / "SKILL.md"
PREAMBLE_SCRIPT = PROJECT_ROOT / "core" / "scripts" / "worker-cycle-preamble.sh"
RARE_BRANCHES = PROJECT_ROOT / "core" / "config" / "conventions" / "worker-loop-rare-branches.md"


def _by_hand() -> str:
    """The rare-branches convention's "The preamble by hand" section."""
    text = RARE_BRANCHES.read_text(encoding="utf-8")
    start = text.index("## The preamble by hand")
    end = text.find("\n## ", start)
    return text[start:] if end == -1 else text[start:end]


def _tick_invocation_lines(text: str) -> list:
    """Lines that INVOKE the watchdog tick — never lines that merely mention it.

    The discrimination is the whole point. The by-hand preamble discusses
    `agent-watchdog.py --tick` in prose (its Phase -0.2 comment says why the
    call exists), so a bare substring check would stay
    green after someone deleted the actual invocation and left the commentary
    behind — a check satisfied by its own documentation. The skill's executable
    steps are the lines beginning `Bash:`, so that prefix is the discriminator,
    and `_tick_invocation_lines` is mutation-proven below rather than trusted.
    """
    return [
        s for s in (ln.strip() for ln in text.splitlines())
        if s.startswith("Bash:") and "agent-watchdog.py" in s and "--tick" in s
    ]


def test_worker_loop_skill_invokes_the_watchdog_tick():
    """A worker Body reaches the tick — the wiring half of .

    Runtime corroboration when this landed (alpha WORKER Body, hostname cc-09,
    uname -r 6.8.0-138-generic, 2026-09-07): agent-wide
    session/watchdog-prev-state.json carried an mtime minutes old from this
    loop's own Phase -0.2, on a box whose watchdog-<agent>.jsonl was 2.5 days
    stale. Both readings are correct and they are not in tension — see the log
    test below.
    """
    assert WORKER_LOOP_SKILL.is_file(), f"worker-loop SKILL.md missing at {WORKER_LOOP_SKILL}"
    skill_steps = [ln.strip() for ln in WORKER_LOOP_SKILL.read_text(encoding="utf-8").splitlines()]
    script_calls = [s for s in (ln.strip() for ln in PREAMBLE_SCRIPT.read_text(encoding="utf-8").splitlines())
                    if s.startswith("run ") and "agent-watchdog.py" in s and "--tick" in s]
    assert "Bash: bash core/scripts/worker-cycle-preamble.sh" in skill_steps and script_calls, (
        "the worker loop no longer INVOKES agent-watchdog.py --tick (worker-loop/SKILL.md runs "
        "worker-cycle-preamble.sh, which runs the tick). A worker Body skips iteration-close's "
        "do_productivity_check (reducer-only), so this loop is the only path by which any watchdog "
        "probe runs on a worker-only box. Restore the Phase -0.2 call."
    )
    assert _tick_invocation_lines(_by_hand()), (
        "the by-hand preamble, the script's MANUAL fallback, no longer runs agent-watchdog.py --tick")


def test_prose_mention_alone_does_not_satisfy_the_wiring_check():
    """Negative control: delete the call, keep the commentary, expect FAILURE.

    Without this, the test above could be passing on the rationale comments
    rather than on the invocation, and would keep passing through exactly the
    regression it exists to catch. Mutating the REAL file's text (not a
    synthetic fixture) keeps the control honest if the surrounding prose is
    later reworded.
    """
    text = _by_hand()
    mutated = "\n".join(
        ln for ln in text.splitlines() if ln.strip() not in _tick_invocation_lines(text)
    )
    assert "agent-watchdog.py --tick" in mutated, (
        "the mutation removed the prose too, so this control proves nothing about "
        "prose-vs-invocation discrimination"
    )
    assert _tick_invocation_lines(mutated) == [], (
        "the predicate still reports an invocation after every `Bash:` tick line "
        "was removed, so it is matching commentary — it cannot detect the deletion "
        "it exists to detect"
    )
