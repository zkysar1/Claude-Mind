""": board post-time advisory for a review ask posted under another --type.

Board triage reads a post as a review ask only when its type is `review-request`: scan()
then reaches every other agent when no tag names one, and goal_origin() labels a goal
filed from it `review_request:`, the origin that keeps the asker off the review
(not_by). Under any other type a goal filed from the ask is a plain `board_post:` the
asker may take. Both post paths (board.py, the daemon's board_write.py) print one
non-blocking advisory, built from peer_surface.mistyped_review_ask, when the first line
opens with a review-ask phrase and the type is anything else.

The advisory's type test is pinned here against board_triage.goal_origin, so the two
cannot drift apart.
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

import board_triage  # noqa: E402
import peer_surface as ps  # noqa: E402
from mind_api.src.endpoints import board_write  # noqa: E402

CH = "coordination"
DASH = chr(0x2014)  # the em dash many post openers carry
ASK = "REVIEW REQUEST: g-1-1 needs a reader who did not write it"
MARKER = "reads as a review ask"

# (id, type, text): the advisory fires
FIRES = [
    ("opener-emdash", "status", f"bravo, 16:19Z {DASH} REVIEW REQUEST: g-1-1, the widget fix"),
    ("start-request", "request", "REVIEW REQUEST (g-1-1): an independent read of the widget fix"),
    ("ready-for-review", "ready", "READY for review: g-1-1 / PR #1"),
    ("opener-seat-colon", "directive", "alpha (loop seat), 09:05Z: RE-READ ASK on g-1-1 at its new head"),
    ("independent-pr-reread", "finding", "INDEPENDENT PR RE-READ REQUEST for g-1-1"),
    ("opener-hyphen-1digit", "review", "echo, 9:05Z - DELTA READ REQUEST on g-1-1"),
    ("opener-rereview", "code-review", f"zeta, 10:00Z {DASH} RE-REVIEW REQUEST for g-1-1"),
    ("hyphen-variant", "finding", "REVIEW-REQUEST: PR 1 needs a non-author read"),
    ("lowercase", "status", "review request: g-1-1 needs a second reader"),
    ("leading-blank-lines", "status", "\n\n   REVIEW ASK: g-1-1"),
    ("read-owed", "status", "READ OWED on g-1-1 before it closes"),
    ("reader-read-requested", "status", "READER READ REQUESTED: g-1-1"),
    ("review-reread-requested", "status", "REVIEW RE-READ REQUESTED for g-1-1"),
    ("independent-read", "status", "INDEPENDENT READ REQUEST: g-1-1"),
    ("reread-requested", "status", "RE-READ REQUESTED on g-1-1"),
    ("read-hyphen-request", "status", "READ-REQUEST: g-1-1"),
    ("ready-for-delta-reread", "ready", f"READY for delta re-read {DASH} PR #12 (g-1-1 unit 9)"),
    ("opener-ready-for-reread", "status", f"alpha, 17:02Z {DASH} READY for re-read: g-1-1 at its new head"),
]

# (id, type, text): the advisory stays silent
SILENT = [
    ("typed-right", "review-request", ASK),
    ("typed-right-case-space", " Review-Request ", ASK),  # triage strips and lowers
    ("typed-right-upper", "REVIEW-REQUEST", ASK),
    ("taking-reply", "status", "TAKING g-1-1 (the review)"),
    ("verdict-mid-line", "status", "VERDICT on the review request of g-1-1: approve"),
    ("tracking-status", "status", "tracking: the review request for g-1-1 is still open"),
    ("opener-then-taking", "status", f"bravo, 16:19Z {DASH} TAKING the review request of g-1-1"),
    ("phrase-on-line-two", "status", "g-1-1 is done.\nREVIEW REQUEST: a second reader, please"),
    # the opener alone on line one: its trailing \s* must not carry the match to line two
    ("opener-alone-on-line-one", "status", f"bravo, 16:19Z {DASH}\nREVIEW REQUEST: g-1-1, the widget fix"),
    ("preview-not-review", "status", "PREVIEW REQUESTED for the dashboard"),
    ("merge-queue-ready", "ready", "READY widget-service PR 12 (g-1-1): its merge turn"),
    ("ready-for-merge", "ready", "READY for merge: PR 12"),
    ("empty-text", "status", ""),
    ("none-text", "status", None),
    ("none-both", None, None),
]

# (id, type): goal_origin decides which of these a goal filed from the post is labelled
TYPE_VARIANTS = [
    ("review-request", "review-request"),
    ("capitalised", "Review-Request"),
    ("spaced", " review-request "),
    ("upper", "REVIEW-REQUEST"),
    ("status", "status"),
    ("request", "request"),
    ("ready", "ready"),
    ("review", "review"),
    ("underscore", "review_request"),
    ("joined", "reviewrequest"),
    ("empty", ""),
    ("none", None),
]


@pytest.mark.parametrize("post_type,text", [c[1:] for c in FIRES], ids=[c[0] for c in FIRES])
def test_fires_on_a_review_ask_under_another_type(post_type, text):
    msg = ps.mistyped_review_ask(post_type, text)
    assert msg is not None, (post_type, text)
    assert f"typed '{post_type.strip()}'" in msg


@pytest.mark.parametrize("post_type,text", [c[1:] for c in SILENT], ids=[c[0] for c in SILENT])
def test_silent_when_typed_right_or_not_an_ask(post_type, text):
    assert ps.mistyped_review_ask(post_type, text) is None, (post_type, text)


@pytest.mark.parametrize("post_type", [c[1] for c in TYPE_VARIANTS], ids=[c[0] for c in TYPE_VARIANTS])
def test_type_test_is_pinned_to_goal_origin(post_type):
    """On an ask text the advisory fires EXACTLY when a goal filed from the post would not be
    labelled review_request:, so the advisory and triage cannot disagree on the type."""
    origin = board_triage.goal_origin("msg-20261216-000000-alpha-1", post_type)
    warned = ps.mistyped_review_ask(post_type, ASK) is not None
    assert warned is (not origin.startswith("review_request:")), (post_type, origin)


def test_message_names_the_type_and_the_fix():
    msg = ps.mistyped_review_ask(" Status ", ASK)
    assert "typed 'Status'" in msg
    assert "Re-post the ask on coordination with --type review-request" in msg
    assert "not blocking" in msg


def _daemon_post(world: Path, post_type: str, text: str):
    class _Paths:
        agent_name = "alpha"

        def __init__(self, w):
            self.world = w

    class _Ctx:
        def __init__(self, w):
            self.paths = _Paths(w)
            self.query = {"channel": CH, "author": "alpha", "type": post_type}
            self.body = text.encode("utf-8")
            self.headers = {"x-mind-agent": "alpha"}

    resp = board_write.post(_Ctx(world))
    body = resp.body.decode("utf-8") if isinstance(resp.body, bytes) else str(resp.body)
    return json.loads(body)


def _cli_post(world: Path, meta: Path, post_type: str, text: str):
    env = dict(os.environ)
    env.update({"MIND_WORLD": str(world), "MIND_META": str(meta), "MIND_AGENT": "alpha",
                "STORAGE_BACKEND": "local"})
    env.pop("MIND_SID", None)
    meta.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, str(SCRIPTS / "board.py"), "post", "--channel", CH, "--author", "alpha",
           "--type", post_type]
    proc = subprocess.run(cmd, input=text, text=True, env=env, cwd=str(REPO_ROOT),
                          capture_output=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc


@pytest.mark.parametrize("post_type,text,expected", [
    ("status", ASK, True),
    ("review-request", ASK, False),
    ("status", "TAKING g-1-1 (the review)", False),
], ids=["status-ask", "review-request-ask", "status-taking"])
def test_matched_pair_through_both_post_paths(tmp_path, post_type, text, expected):
    """The same posts through the daemon handler and the CLI: each path prints the shared
    function's line exactly once, and the post lands either way with its type unchanged."""
    want = ps.mistyped_review_ask(post_type, text)
    assert (want is not None) is expected
    for name in ("daemon", "cli"):
        world = tmp_path / f"world-{name}"
        (world / "board").mkdir(parents=True)
        if name == "daemon":
            got = _daemon_post(world, post_type, text)
            hits = [w for w in got.get("warnings", []) if MARKER in w]
            assert hits == ([want] if expected else []), (name, got.get("warnings"))
        else:
            proc = _cli_post(world, tmp_path / "meta", post_type, text)
            hits = [ln for ln in proc.stderr.splitlines() if MARKER in ln]
            assert hits == ([f"[board-post] WARN: {want}"] if expected else []), (name, proc.stderr)
        rows = [json.loads(ln) for f in (world / "board").glob(f"{CH}*.jsonl")
                for ln in f.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert len(rows) == 1, f"{name}: the post must land even when it warns"
        assert rows[0]["type"] == post_type, f"{name}: the advisory must not change the type"
