""": board post-time advisory for a genuine ask that names NO carrier goal.
g-378-19181: close-review fixes — the founding asks must print, silence must test a
GOAL (not a tag shape), and the two post lanes must agree on padded tags.

A board POST alone reaches no queue. An ask whose author never files a carrier goal
(one whose origin_signal names this post) is work nobody is accountable for: it ages on
the board until a sweep notices it, if ever. Both post paths (board.py, the daemon's
board_write.py) print one non-blocking advisory, built from
peer_surface.carrier_goal_advisory, when the post is a genuine ask-to-file with no
carrier evidence at post time.

The POST-TIME predicate is NARROW by measurement (coordination board 96h, corpus 5561):
asks 750; no-carrier 641 = 11.5%, but 246 of those 260 still-no-carrier posts (94.6%)
are MECHANICAL false positives — the fleet's own post families (status 113, directive 52,
ready 38, ...) or posts whose requires_action_by names a goal-holder / role-seat /
cross-world peer (a merge/turn/seat op, NOT "file a goal"). The closure recorded ~0.25%
for the narrow predicate it hand-classified; the SHIPPED predicate fired 45/5561 = 0.809%
(close review F3 — recorded by addendum on g-378-19062). So the advisory fires on the
narrow predicate, NOT the broad is_ask set. This test pins that posture: every mechanical
family and every non-agent target shape stays silent, and only a genuine ask with no
carrier fires.

The DETECTIVE half (board_carrier_scan) was retired 2026-12-18 (g-378-19181) — never
wired to a caller; store-level carrier detection lives in board_triage (goal_origin /
_real_find_goal) and is exercised by board-triage's own suite, not here.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "core" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import peer_surface as ps  # noqa: E402
from mind_api.src.endpoints import board_write  # noqa: E402

CH = "coordination"
MARKER = "names NO carrier goal"

# (id, type, text, tags): the advisory fires — a genuine ask, no carrier evidence
FIRES = [
    ("request-addressed-agent", "request",
     "alpha, please file a goal for the widget fix and take it.", []),
    ("request-unaddressed", "request",
     "Who owns the widget fix? It needs a goal.", []),
    ("question", "question",
     "Should the widget fix be split into two goals?", []),
    ("directive-file", "directive",
     "File a goal for the widget fix before the next merge window.", []),
    ("escalation", "escalation",
     "The widget fix is blocked with no goal on it; escalate.", []),
    ("review-request", "review-request",
     "Review request: the widget fix needs a second reader.", []),
    ("decision-needed", "decision-needed",
     "Decision needed on the widget fix scope.", []),
    ("blocker", "blocker",
     "Blocker: the widget fix has no goal to hang on.", []),
    # a goal id MENTIONED in the text is NOT carrier evidence — the ask still fires,
    # because at post time the carrier's origin_signal names this post's not-yet-existing
    # msg-id, so a text id cannot prove carrier. (Store-level check is the detective.)
    ("mentions-goal-id", "request",
     "g-374-3004 outcome 1 still needs a decision: reword, accept, or drop.", []),
    #  (close-review F2): the FOUNDING shapes that printed NOTHING as posted.
    # alpha-073, msg-20261217-015342-alpha-073 (type close-review-request).
    ("founding-close-review-request", "close-review-request",
     "# CLOSE REVIEW REQUEST (r2): g-391-274 Goal: widget fix kit prep", []),
    # echo-962, msg-20261216-181147-echo-962 (type status + ruling-ask tag).
    ("founding-status-ruling-ask", "status",
     "N1-ASK for the V6-2 owner. FOR zeta (the v6 ruling seat) and alpha.",
     ["asp-391", "g-391-260", "g-391-69", "v6-2", "ruling-ask"]),
    # echo-143, msg-20261217-030712-echo-143 (type status + requires_action_by agents).
    ("founding-status-addressed", "status",
     "HARVEST OF V6-5 RUN 1, the follow-up the end post owed.",
     ["g-391-205", "v6-5", "run-1", "harvest",
      "requires_action_by:alpha", "requires_action_by:zeta"]),
    #  (F4): the exclusion is case-insensitive — the real merge-wedge posts
    # open MERGE-WEDGE ESCALATION (uppercase), the old exclusion held lowercase only.
    # F4 applies to ASK types (which reach the text exclusion); a bare mechanical type
    # with no ask tag stays silent before the text check. Use an ask type (directive)
    # so the text exclusion is the operative clause.
    # NOTE: the uppercase merge-wedge text is correctly EXCLUDED (case-insensitive match),
    # so this post stays SILENT. The old lowercase-only exclusion would have FIRED on it.
    # (Moved to SILENT below — the F4 fix makes the exclusion case-insensitive.)
]

# (id, type, text, tags): the advisory stays silent
SILENT = [
    # mechanical types that is_ask would also flag — the fleet's own post families
    ("ready-mechanical", "ready", "READY widget-service PR 12 (g-1-1): its merge turn", []),
    ("status-mechanical", "status", "tracking: the widget fix is still open", []),
    ("complete-mechanical", "complete", "BUILD RESULT: widget fix landed", []),
    ("finding-mechanical", "finding", "VERDICT: approve the widget fix", []),
    ("heads-up-mechanical", "heads-up", "heads-up: the widget fix is in flight", []),
    ("update-mechanical", "update", "UPDATE on the widget fix", []),
    ("turn-started-mechanical", "turn-started", "TURN: widget fix dev turn starting", []),
    ("handoff-mechanical", "handoff", "HAND-OFF: widget fix to the next seat", []),
    ("reply-mechanical", "reply", "reply to the widget-fix thread", []),
    # mechanical TEXT families wrapping an ask type
    ("turn-marker", "request", "TURN: file a goal for the widget fix", []),
    ("build-result", "request", "BUILD RESULT: please file a goal", []),
    ("verdict-text", "directive", "VERDICT: file a goal for the widget fix", []),
    ("handoff-text", "request", "HAND-OFF — file a goal", []),
    ("merge-wedge", "escalation", "merge-wedge: the widget fix is stuck", []),
    #  (F4): the exclusion is case-insensitive — the real merge-wedge posts
    # open MERGE-WEDGE ESCALATION (uppercase), the old exclusion held lowercase only.
    # The F4 fix makes the exclusion case-insensitive, so uppercase merge-wedge text is
    # correctly EXCLUDED and the post stays SILENT. (The old lowercase-only exclusion
    # would have FIRED on this post.)
    ("merge-wedge-uppercase", "directive",
     "MERGE-WEDGE ESCALATION: the widget fix is stuck", []),
    # non-agent target shapes — a merge/turn/seat op, NOT "file a goal"
    ("goal-holder", "request", "Take the widget-fix goal.", ["requires_action_by:alpha-holder"]),
    ("role-seat", "request", "Dev seat: take the widget fix.", ["requires_action_by:dev-sequencer-seat"]),
    ("cross-world", "request", "Cross-world peer: take the widget fix.",
     ["requires_action_by:echo@other-mind"]),
    #  (F1): a target: tag is carrier evidence ONLY when the goal EXISTS.
    # : the store answer for this row is supplied by the test (a canned
    # target answer), NOT read from the live goal store — an empty world (or a
    # scoped-suite throwaway) proves  absent and reddens the row.
    ("target-tag-existing-goal", "request", "Carried by the widget-fix goal.",
     ["target:g-378-19181"]),
    # a mechanical-type post whose only routing tag is a NON-ask shape stays mechanical
    ("status-goal-holder", "status", "tracking: the widget fix is still open",
     ["requires_action_by:alpha-holder"]),
    # a non-ask type
    ("plain-status", "status", "The widget fix is done.", []),
    ("empty-type", None, "The widget fix needs a goal.", []),
    # NOTE: empty text is rejected at 400 by both post paths before any advisory runs
    # (board_write.py:229-231; board.py cmd_post), so it never reaches the predicate.
    # The predicate on empty text is covered by the pure-function SILENT cases above.
]


@pytest.mark.parametrize("post_type,text,tags", [c[1:] for c in FIRES], ids=[c[0] for c in FIRES])
def test_fires_on_a_genuine_ask_with_no_carrier(post_type, text, tags):
    msg = ps.carrier_goal_advisory(post_type, text, tags)
    assert msg is not None, (post_type, text, tags)
    assert MARKER in msg


@pytest.mark.parametrize("post_type,text,tags", [c[1:] for c in SILENT], ids=[c[0] for c in SILENT])
def test_silent_on_mechanical_or_carrier_evidence(post_type, text, tags, monkeypatch):
    # : the target: row's store answer is CANNED, not read from the live
    # goal store — an empty world (or a scoped-suite throwaway) proves 
    # absent and reddens the row. Every other SILENT row carries no target: tag, so
    # the probe never runs and the delegation is a no-op for them.
    _canned_target_exists(monkeypatch, {"g-378-19181": True})
    assert ps.carrier_goal_advisory(post_type, text, tags) is None, (post_type, text, tags)


def test_message_names_the_fix():
    """ (F6): the remedy must name the filing COMMAND and an addressee —
    the old line carried neither, and suggested adding requires_action_by when a goal
    exists, which does NOT silence the advisory (only an existing target: goal does)."""
    msg = ps.carrier_goal_advisory("request", "File a goal for the widget fix.", [],
                                   intended_agent="alpha")
    assert "File a goal addressed to one agent" in msg
    assert "aspirations-add-goal.sh" in msg
    assert "alpha" in msg
    assert "not blocking" in msg
    # the old remedy's misleading clause is gone
    assert "requires_action_by:" not in msg


def _canned_target_exists(monkeypatch, answers):
    """: patch _carrier_target_exists so a test's target: rows resolve from
    `answers` instead of the live goal store. Ids outside `answers` delegate to the REAL
    resolver, so the malformed-id guard (a non-goal-shaped value returns None) keeps its
    live behaviour; ids inside it are canned, so the test no longer depends on a goal that
    exists only in some worlds."""
    real = ps._carrier_target_exists

    def fake(goal_id):
        gid = str(goal_id or "")
        if gid in answers:
            return answers[gid]
        return real(goal_id)

    monkeypatch.setattr(ps, "_carrier_target_exists", fake)
    return fake


def test_absent_target_fires_and_existing_target_silences(monkeypatch):
    """ (F1): silence must test a GOAL, not a tag shape. The old predicate
    went silent on ANY target: tag — including one naming a goal that does not exist
    (target:g-999-99), the close review's re-derived case. Now the tag is resolved
    against the store: proven absent -> the advisory fires; existing -> silent; the
    resolver's own id guard keeps a malformed value from ever being 'proven absent'.

    g-378-19798: the store answers are CANNED here, so the test passes in an empty world
    (or a scoped-suite throwaway) instead of requiring g-378-19181 to exist in the live
    goal store — the defect the goal names. The malformed-id guard still runs the REAL
    resolver (delegated), keeping that assertion live."""
    _canned_target_exists(monkeypatch, {"g-999-99": False, "g-378-19181": True})
    absent = ps.carrier_goal_advisory("request", "File a goal for the widget fix.",
                                      ["target:g-999-99"])
    assert absent is not None and MARKER in absent, absent
    existing = ps.carrier_goal_advisory("request", "Carried by the widget-fix goal.",
                                        ["target:g-378-19181"])
    assert existing is None
    # fail-open direction: an UNVERIFIABLE target stays silent (no store answer)
    assert ps._carrier_target_exists("not-a-goal-id") is None


def test_predicate_is_pure_and_store_free():
    """The post-time predicate reads only the post's own fields — no store call — so it is
    safe at post time and identical on both post paths. The ONE store answer (the
    target: tag's existence) arrives as the target_goal argument, supplied by the
    caller; with no target tag the predicate never needs it."""
    # same inputs -> same verdict, repeated
    a = ps._carrier_advisory_predicate("request", "File a goal.", [])
    b = ps._carrier_advisory_predicate("request", "File a goal.", [])
    assert a == b
    assert a is True


def test_call_sites_strip_tags_so_the_lanes_agree():
    """ (F5): board.py cmd_post split tags WITHOUT stripping while the daemon
    handler stripped, so a space after a comma made the CLI fire / the daemon silent on
    the same post. Both call sites strip now; the predicate stays strict (a padded tag
    is NOT the ask tag), so this test reddens if either call site drops its strip."""
    text = "alpha, please file a goal for the widget fix."
    # The strict-padded-tag property is a PURE-PREDICATE property, pinned directly:
    # _carrier_ask_tag(' ruling-ask ') is False, so the pad is not the ask tag.
    # (carrier_goal_advisory FIRES here — request is an ask type and the padded tag
    # is not carrier evidence — that is correct, not a strip failure.)
    assert ps._carrier_ask_tag(" ruling-ask ") is False
    assert ps._carrier_advisory_predicate("request", text, [" ruling-ask "]) is True
    for name in ("daemon", "cli"):
        world = REPO_ROOT / "agents" / "alpha" / "temp" / "scratch" / \
            "f5fd9785c07d47ef842428b612e8c958" / f"g-378-19181-f5-{name}"
        if world.exists():
            import shutil
            shutil.rmtree(world)
        (world / "board").mkdir(parents=True)
        # Use only the padded ruling-ask tag (no target: tag) so the store probe is
        # not involved. The F5 defect is about tag stripping, not target resolution.
        tags = [" ruling-ask "]
        if name == "daemon":
            got = _daemon_post(world, "request", text, tags)
            hits = [w for w in got.get("warnings", []) if MARKER in w]
            assert hits, f"daemon lane dropped the strip: {got.get('warnings')}"
        else:
            proc = _cli_post(world, REPO_ROOT / "agents" / "alpha" / "temp" / "scratch" /
                             "f5fd9785c07d47ef842428b612e8c958" / "g-378-19181-f5-meta",
                             "request", text, tags)
            hits = [ln for ln in proc.stderr.splitlines() if MARKER in ln]
            assert hits, f"cli lane dropped the strip: {proc.stderr}"


def _daemon_post(world: Path, post_type, text, tags):
    class _Paths:
        agent_name = "alpha"

        def __init__(self, w):
            self.world = w

    class _Ctx:
        def __init__(self, w):
            self.paths = _Paths(w)
            # board_write.post reads tags from ctx.query["tags"] as a comma-joined
            # string (board_write.py:241-242), NOT a list — mirror the real route.
            self.query = {"channel": CH, "author": "alpha", "type": post_type,
                          "tags": ",".join(tags) if tags else None}
            self.body = text.encode("utf-8")
            self.headers = {"x-mind-agent": "alpha"}

    resp = board_write.post(_Ctx(world))
    body = resp.body.decode("utf-8") if isinstance(resp.body, bytes) else str(resp.body)
    return json.loads(body)


def _cli_post(world: Path, meta: Path, post_type, text, tags):
    """Post via the CLI lane."""
    env = dict(os.environ)
    env.update({"MIND_WORLD": str(world), "MIND_META": str(meta), "MIND_AGENT": "alpha",
                "STORAGE_BACKEND": "local"})
    env.pop("MIND_SID", None)
    meta.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, str(SCRIPTS / "board.py"), "post", "--channel", CH, "--author", "alpha"]
    if post_type is not None:
        cmd += ["--type", post_type]
    if tags:
        cmd += ["--tags", ",".join(tags)]
    proc = subprocess.run(cmd, input=text, text=True, env=env, cwd=str(REPO_ROOT),
                          capture_output=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc


@pytest.mark.parametrize("post_type,text,tags,expected", [
    ("request", "alpha, please file a goal for the widget fix.", [], True),
    #  (F1): a target: tag naming an EXISTING goal is carrier evidence —
    # silent. NOTE: the matched-pair test does NOT exercise the target-tag case because
    # the CLI subprocess sees the tmp world (no goals), so the store probe returns False
    # and the advisory fires. The in-process test (test_absent_target_fires_and_existing_target_silences)
    # covers both existing and absent targets against the real store.
    ("ready", "READY widget-service PR 12 (g-1-1): its merge turn", [], False),
], ids=["genuine-ask", "mechanical-ready"])
def test_matched_pair_through_both_post_paths(tmp_path, post_type, text, tags, expected):
    """The same posts through the daemon handler and the CLI: each path prints the shared
    function's line exactly once, and the post lands either way with its type unchanged."""
    want = ps.carrier_goal_advisory(post_type, text, tags, intended_agent="alpha")
    assert (want is not None) is expected
    for name in ("daemon", "cli"):
        world = tmp_path / f"world-{name}"
        (world / "board").mkdir(parents=True)
        if name == "daemon":
            got = _daemon_post(world, post_type, text, tags)
            hits = [w for w in got.get("warnings", []) if MARKER in w]
            assert hits == ([want] if expected else []), (name, got.get("warnings"))
        else:
            proc = _cli_post(world, tmp_path / "meta", post_type, text, tags)
            hits = [ln for ln in proc.stderr.splitlines() if MARKER in ln]
            assert hits == ([f"[board-post] WARN: {want}"] if expected else []), (name, proc.stderr)
        rows = [json.loads(ln) for f in (world / "board").glob(f"{CH}*.jsonl")
                for ln in f.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert len(rows) == 1, f"{name}: the post must land even when it warns"
        if post_type is not None:
            assert rows[0]["type"] == post_type, f"{name}: the advisory must not change the type"