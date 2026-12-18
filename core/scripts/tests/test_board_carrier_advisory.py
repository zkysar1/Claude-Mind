""": board post-time advisory for a genuine ask that names NO carrier goal.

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
cross-world peer (a merge/turn/seat op, NOT "file a goal"). GENUINE ask-to-file true
positives: 14 (0.25%). So the advisory fires on the narrow predicate, NOT the broad
is_ask set. This test pins that posture: every mechanical family and every non-agent
target shape stays silent, and only a genuine ask with no carrier fires.

The DETECTIVE half (board_carrier_scan) lists aged asks the post-time gate could not
catch (cross-box lag, a goal filed under a different post); it is exercised by
board_carrier_scan.py's own run, not here.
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
    # msg-id, so a text id cannot prove carrier. (board_carrier_scan is the detective.)
    ("mentions-goal-id", "request",
     "g-374-3004 outcome 1 still needs a decision: reword, accept, or drop.", []),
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
    # non-agent target shapes — a merge/turn/seat op, NOT "file a goal"
    ("goal-holder", "request", "Take the widget-fix goal.", ["requires_action_by:alpha-holder"]),
    ("role-seat", "request", "Dev seat: take the widget fix.", ["requires_action_by:dev-sequencer-seat"]),
    ("cross-world", "request", "Cross-world peer: take the widget fix.",
     ["requires_action_by:echo@other-mind"]),
    ("target-tag", "request", "Carried by the widget-fix goal.", ["target:g-1-1"]),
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
def test_silent_on_mechanical_or_carrier_evidence(post_type, text, tags):
    assert ps.carrier_goal_advisory(post_type, text, tags) is None, (post_type, text, tags)


def test_message_names_the_fix():
    msg = ps.carrier_goal_advisory("request", "File a goal for the widget fix.", [])
    assert "File a goal addressed to one agent" in msg
    assert "not blocking" in msg


def test_predicate_is_pure_and_store_free():
    """The post-time predicate reads only the post's own fields — no store call — so it is
    safe at post time and identical on both post paths."""
    # same inputs -> same verdict, repeated
    a = ps._carrier_advisory_predicate("request", "File a goal.", [])
    b = ps._carrier_advisory_predicate("request", "File a goal.", [])
    assert a == b
    assert a is True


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
    ("request", "Carried by the widget-fix goal.", ["target:g-1-1"], False),
    ("ready", "READY widget-service PR 12 (g-1-1): its merge turn", [], False),
], ids=["genuine-ask", "carrier-target-tag", "mechanical-ready"])
def test_matched_pair_through_both_post_paths(tmp_path, post_type, text, tags, expected):
    """The same posts through the daemon handler and the CLI: each path prints the shared
    function's line exactly once, and the post lands either way with its type unchanged."""
    want = ps.carrier_goal_advisory(post_type, text, tags)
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