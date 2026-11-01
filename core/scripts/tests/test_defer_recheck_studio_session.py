""": defer-recheck clears a session-requirement defer on a runner that
provides the studio-session capability, and leaves it in place everywhere else.

THE DEFECT. _try_precon_studio matched only the long spelling of the token and
returned a fixed "user-action gate" skip, so a session-requirement defer had no
automatic exit. A live session is not a user action on the one box that holds it
(a standing agent lane), so the defer cleared only when that box's owner
re-derived it by hand at precheck; the bare spelling that the capability gate
registry uses was not matched at all. Five live defers carried the token when the
goal was filed.

WHAT IS PINNED, through the PRODUCTION functions, on BOTH box shapes:
  * a runner whose capability set holds studio-session CLEARS the defer, for both
    spellings, and asks for the requires_capability stamp that keeps the goal off
    every runner that cannot execute it;
  * a runner without it (and a caller that supplies no set) keeps the defer, and
    the skip reason SAYS the runner lacks the capability, so a read from that box
    is not mistaken for a stuck goal;
  * a defer naming a keystroke / player-input gate stays user-only on a studio
    runner, and that split is READ FROM gates.capability: patching the gate's
    marker list moves this handler, so g-115-12250 retires the split in one place;
  * the domain-neutral token has no capability behind it and never clears;
  * main() stamps BEFORE it clears, so a failed stamp leaves the defer in place.

THE PAIRS ARE THE POINT. The studio-box flow alone passes against a mutant that
clears everything; the plain-box flow alone passes against one that clears
nothing; the keystroke case is asserted next to its marker-free twin.

The long spelling is built from two pieces on purpose: seed-manifest rule G12
rewrites the full literal in core test files, which would turn a clear case into
the domain token in the seeded base.

Run: py -3 -m pytest core/scripts/tests/test_defer_recheck_studio_session.py -v
"""
import contextlib
import importlib
import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


def load_module():
    """Import defer-recheck.py (hyphen in the name blocks a plain import)."""
    spec = importlib.util.spec_from_file_location(
        "defer_recheck_studio_session_module", SCRIPT_DIR / "defer-recheck.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


M = load_module()

CAP = "studio-session"
STUDIO_BOX = {CAP, "git-push"}
PLAIN_BOX = {"aws", "git-push", "ml-deps"}
BARE = "studio_session_required"
LONG = "roblox_" + BARE
TAIL = " — protocol requires user to open the studio application"
KEYSTROKE_TAILS = [
    " — needs an E-press at the proximity prompt",
    " + player_keypress_required",
    " — requires a character spawn in the live place",
]


def _reason(token, tail=TAIL):
    return "precondition_unmet: " + token + tail


# ── handler verdicts, both box shapes ───────────────────────────────────────

@pytest.mark.parametrize("token", [BARE, LONG])
def test_studio_box_clears_both_spellings(token):
    r = M._try_precon_studio(_reason(token), STUDIO_BOX)
    assert r is not None, "both spellings of the token must be recognized"
    assert r["action"] == "clear", r
    assert r["stamp_capability"] == CAP, r
    assert "provides " + CAP in r["reason"], r
    # The dispatcher reaches the same verdict and names the pattern.
    d = M._try_new_patterns(_reason(token), {}, STUDIO_BOX)
    assert d["action"] == "clear" and d["pattern"] == "precon_studio", d


@pytest.mark.parametrize("token", [BARE, LONG])
@pytest.mark.parametrize("caps,have", [
    (PLAIN_BOX, "aws,git-push,ml-deps"),
    (set(), "none"),
    (None, "none"),
])
def test_box_without_the_capability_keeps_the_defer_and_says_why(token, caps, have):
    r = M._try_precon_studio(_reason(token), caps)
    assert r["action"] == "skipped", r
    assert "stamp_capability" not in r, r
    assert "does not provide " + CAP in r["reason"], r
    assert "(runner has: %s)" % have in r["reason"], r
    # The routing wording survives, so the batched-notification count still reads it.
    assert "user-action" in r["reason"] and "batched smoke test" in r["reason"], r


@pytest.mark.parametrize("tail", KEYSTROKE_TAILS)
def test_keystroke_marked_defer_stays_user_only_on_a_studio_box(tail):
    r = M._try_precon_studio(_reason(BARE, tail), STUDIO_BOX)
    assert r["action"] == "skipped", r
    assert "stamp_capability" not in r, r
    assert "keystroke" in r["reason"], r


def test_only_the_marker_separates_clear_from_user_only():
    free = M._try_precon_studio(_reason(BARE, " — needs the live place open"), STUDIO_BOX)
    marked = M._try_precon_studio(
        _reason(BARE, " — needs the live place open and an E-press"), STUDIO_BOX)
    assert free["action"] == "clear", free
    assert marked["action"] == "skipped", marked


def test_keystroke_split_is_read_from_the_gate_not_copied(monkeypatch):
    import gates.capability as gate
    reason = _reason(BARE, KEYSTROKE_TAILS[0])
    assert M._try_precon_studio(reason, STUDIO_BOX)["action"] == "skipped"
    monkeypatch.setattr(gate, "SESSION_REQUIREMENT_KEYSTROKE_MARKERS", [])
    r = M._try_precon_studio(reason, STUDIO_BOX)
    assert r["action"] == "clear", (
        "retiring the gate's marker list must retire this handler's split in the "
        "same edit (g-115-12250); a second list kept here would still hold the "
        "defer: %r" % r)


def test_unavailable_classifier_fails_toward_keeping_the_defer(monkeypatch, capsys):
    import gates.capability as gate

    def boom(*args, **kwargs):
        raise RuntimeError("classifier gone")

    monkeypatch.setattr(gate, "_classify_session_requirement", boom)
    r = M._try_precon_studio(_reason(BARE), STUDIO_BOX)
    assert r["action"] == "skipped", (
        "clearing a user-only gate wrongly is the unsafe direction; a classifier "
        "that cannot run must keep the defer: %r" % r)
    assert "classifier unavailable" in capsys.readouterr().err


def test_domain_token_never_clears_even_on_a_studio_box():
    r = M._try_precon_studio("precondition_unmet: domain_session_required", STUDIO_BOX)
    assert r["action"] == "skipped", r
    assert "stamp_capability" not in r, r


@pytest.mark.parametrize("text", [
    "precondition_unmet: 24h_elapsed_since_g-115-191_deploy",
    "waiting on " + BARE + " from the studio host",   # no precondition_unmet: prefix
    "precondition_unmet: studio_source_at_post_g-115-1_commit",
])
def test_other_defers_are_not_a_studio_match(text):
    assert M._try_precon_studio(text, STUDIO_BOX) is None


# ── main(): the whole sweep, both box shapes ────────────────────────────────

OLD = "2026-01-01T00:00:00"


def _goal(gid, reason, **kw):
    # defer_reason_set_at is the field main() ages against; the literal production
    # name, not a plausible-looking one (guard-920 shape: a fixture that never
    # reaches the code under test).
    g = {"id": gid, "status": "pending", "title": gid, "created": OLD,
         "defer_reason": reason, "defer_reason_set_at": OLD}
    g.update(kw)
    return g


def _world():
    return [
        _goal("g-900-01", _reason(BARE)),                                    # bare, untagged
        _goal("g-900-02", _reason(LONG)),                                    # long, untagged
        _goal("g-900-03", _reason(BARE, " — needs an E-press at the prompt")),  # keystroke
        _goal("g-900-04", _reason(BARE), requires_capability=[CAP]),         # already tagged
        _goal("g-900-05", _reason(BARE), requires_capability="gpu"),         # other token, str shape
        _goal("g-900-06", "precondition_unmet: domain_session_required"),    # no capability behind it
    ]


class _Rt:
    """Stubs _rt for main(): serves one fixture world and records every write, in
    call order. Mirrors the production signatures (aspirations_read(source=...,
    active=..., archive=...), aspirations_update_goal(goal_id, field, value,
    source=...)) so a signature change breaks this test instead of exercising a
    branch production never takes (probe-with-canonical-code-path.md)."""

    class RtError(Exception):
        def __init__(self, body=""):
            self.body = body
            super().__init__(body)

    def __init__(self, goals, fail=()):
        self.goals = goals
        self.fail = set(fail)    # {(goal_id, field)} writes that raise RtError
        self.writes = []         # (goal_id, field, value)

    def aspirations_read(self, source="world", active=False, active_compact=False,
                         asp_id=None, limit=None, archive=False):
        if archive:
            return json.dumps([])
        asps = ([{"id": "asp-test", "status": "active", "goals": self.goals}]
                if source == "world" else [])
        return json.dumps({"aspirations": asps})

    def aspirations_update_goal(self, goal_id, field, value, source="world"):
        if (goal_id, field) in self.fail:
            raise self.RtError("simulated refusal of %s on %s" % (field, goal_id))
        self.writes.append((goal_id, field, value))
        return {}

    @staticmethod
    def tolerant_decode_aggregate(source, raw):
        return importlib.import_module("_rt").tolerant_decode_aggregate(source, raw)


def run_main(goals, caps, apply=True, fail=()):
    """Drive the real main() with this runner's capability set pinned."""
    rt = _Rt(goals, fail)
    saved = (M._rt, M.load_runner_capabilities, sys.argv)
    M._rt, M.load_runner_capabilities = rt, (lambda: set(caps))
    sys.argv = ["defer-recheck.py", "--max-age-hours", "0", "--metrics-log", "",
                "--output", "json"] + (["--apply"] if apply else [])
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            M.main()
    finally:
        M._rt, M.load_runner_capabilities, sys.argv = saved
    return json.loads(out.getvalue()), rt, err.getvalue()


def _detail(res, goal_id):
    for d in res["details"]:
        if d["goal_id"] == goal_id:
            return d
    raise AssertionError("%s absent from details: %r" % (goal_id, res["details"]))


def test_studio_box_stamps_then_clears_exactly_the_clearable_goals():
    res, rt, _ = run_main(_world(), STUDIO_BOX)
    assert sorted(res["would_clear"]) == ["g-900-01", "g-900-02", "g-900-04", "g-900-05"], \
        res["details"]
    assert res["cleared"] == 4, res
    assert rt.writes == [
        ("g-900-01", "requires_capability", [CAP]), ("g-900-01", "defer_reason", None),
        ("g-900-02", "requires_capability", [CAP]), ("g-900-02", "defer_reason", None),
        ("g-900-04", "defer_reason", None),   # already tagged: no stamp write
        ("g-900-05", "requires_capability", ["gpu", CAP]),   # union, not overwrite
        ("g-900-05", "defer_reason", None),
    ], rt.writes
    assert "keystroke" in _detail(res, "g-900-03")["reason"]
    assert _detail(res, "g-900-06")["action"] == "skipped"
    assert res["runner_capabilities"] == sorted(STUDIO_BOX), res["runner_capabilities"]


def test_plain_box_changes_nothing_and_every_skip_names_the_gap():
    res, rt, _ = run_main(_world(), PLAIN_BOX)
    assert rt.writes == [], "a box without the capability must not write anything"
    assert res["cleared"] == 0 and res["would_clear"] == [], res
    for gid in ("g-900-01", "g-900-02", "g-900-03", "g-900-04", "g-900-05"):
        d = _detail(res, gid)
        assert d["action"] == "skipped", d
        assert "does not provide " + CAP in d["reason"], d
    assert CAP not in res["runner_capabilities"], res["runner_capabilities"]


def test_dry_run_reports_the_stamp_it_would_write_and_writes_nothing():
    res, rt, _ = run_main(_world(), STUDIO_BOX, apply=False)
    assert rt.writes == [], "dry-run must not write"
    assert res["cleared"] == 0 and len(res["would_clear"]) == 4, res
    assert _detail(res, "g-900-01")["stamp_capability"] == CAP
    assert "stamp_capability" not in _detail(res, "g-900-04"), \
        "an already-tagged goal has nothing to stamp"


def test_failed_stamp_leaves_the_defer_in_place():
    res, rt, err = run_main(_world(), STUDIO_BOX,
                            fail={("g-900-01", "requires_capability")})
    d = _detail(res, "g-900-01")
    assert d["action"] == "clear_failed", d
    assert "stamp failed" in d["clear_error"], d
    assert ("g-900-01", "defer_reason", None) not in rt.writes, (
        "clearing after a failed stamp would expose the goal to runners that "
        "cannot execute it: %r" % rt.writes)
    # One goal's refusal does not stop the others.
    assert ("g-900-02", "defer_reason", None) in rt.writes
    assert res["cleared"] == 3, res
    assert "g-900-01" in err
