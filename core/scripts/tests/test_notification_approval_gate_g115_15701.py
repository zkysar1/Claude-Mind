"""notification_approval_gate.py -- the owner-ask half of notify-user Step 1.5, in code ().

On 2026-11-23 two notices asked the owner for things grant-036 says never route to the owner: to permit
a sudo shim for a billed run's guard units (category blocker) and to allow a merge command or to merge a
pull request (category decision-needed). Step 1.5 is prose; its list held neither text's
wording, and blocker is exempt from it. These tests pin the code gate that now covers both:

  * the two notices are refused, through the dispatcher's --dry-run path as well;
  * a benign completion or info notice that mentions a merge is not;
  * the capability register is the second leg, and a gate that cannot answer fails OPEN and LOUD;
  * the three places that list the phrases (this module, SKILL.md's approval_patterns, the
    capability-routing.md framings table) agree (guard-1076: a table edited alone registers nothing).

The capability register is injected, never run: a hermetic suite must not read the live register or
write the live gate-firings store. The live call is the evidence deposit's job, not the suite's.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import _gate_log  # noqa: E402
import notification_approval_gate as nag  # noqa: E402
import notify_dispatch as nd  # noqa: E402

AGENT = "hunit-approval"

# The two notices of 2026-11-23: the subjects are the outreach ledger's own; the ask sentences are the
# owner-facing posts' own, minus the machine account name.
SUDO_SUBJECT = "Box A cannot arm the billed run cost guards: one step needs you (2 goals blocked)"
SUDO_BODY = (
    "The three cost guards of a billed run cannot be armed on box A in this session.\n\n"
    "WHAT ONLY YOU CAN DO (either one):\n"
    "(a) Permit the sudo shim for a billed run's guard units on box A again. No standing grant covers it, "
    "and I may not edit your permission settings.\n"
    "(b) Once, on box A: sudo loginctl enable-linger <user>.\n")
SUDO_BODY_POST_WORDS = (
    "I found no standing grant for it in the register, so say yes here, or add an allow rule in your "
    "permission settings (I may not edit those).")
MERGE_SUBJECT = "PR 423 merge refused on box A: allow the command, or merge it yourself"
MERGE_BODY = (
    "The permission layer on box A refused the merge call and I did not retry it.\n\n"
    "WHAT IT NEEDS FROM YOU, either one. (a) Allow the gh pr merge call for this repo on box A, and tell "
    "the sequencer seat, so a new turn can run. (b) Merge PR 423 yourself, or name who should.")
BENIGN_SUBJECT = "Completion report: g-115-9999 shipped, PR 512 merged"
BENIGN_BODY = ("I merged PR 512 after CI went green and pushed main. The deploy finished at 14:02Z and the "
               "smoke test passed. Nothing is needed from you.")


def _register(would_block=True):
    """A stand-in for capability-gate.py that records what it was asked."""
    calls = []

    def capability(text, agent=""):
        calls.append((text, agent))
        return would_block, {"would_block": would_block, "matches": 1, "matched_skill": "stub-row", "matched_kw": "merge"}
    capability.calls = calls
    return capability


def _never_asked(text, agent=""):
    raise AssertionError("the capability register was consulted for text that must not reach it")


def _gate_unable(text, agent=""):
    raise OSError("capability-gate.py is unavailable")


# --------------------------------------------------------------------------- #
# The two 2026-11-23 notices
# --------------------------------------------------------------------------- #

def test_sudo_notice_is_refused_even_though_it_is_a_blocker():
    cap = _register()
    v = nag.check("blocker", SUDO_SUBJECT, SUDO_BODY, agent=AGENT, record=False, capability=cap)
    assert v.decision == "refuse" and v.path == "refused"
    assert v.pattern in nag.OWNER_ASK_PATTERNS
    assert "REFUSED (exit 9)" in v.message and "grant-036" in v.message and "participants:[agent]" in v.message
    assert len(cap.calls) == 1, "the register is the second leg: it must be asked exactly once"
    asked, agent = cap.calls[0]
    assert agent == AGENT and "permit the sudo" in asked and asked == asked.lower(), \
        "the gate must pass the lower-cased subject + body, as Step 1.5 does"


def test_merge_notice_is_refused_as_decision_needed():
    v = nag.check("decision-needed", MERGE_SUBJECT, MERGE_BODY, agent=AGENT, record=False, capability=_register())
    assert v.decision == "refuse" and v.path == "refused" and v.pattern in nag.OWNER_ASK_PATTERNS


def test_the_ask_in_the_decisions_post_wording_is_refused_too():
    v = nag.check("info", "Guards", SUDO_BODY_POST_WORDS, record=False, capability=_register())
    assert v.decision == "refuse" and v.pattern == "add an allow rule"


def test_subject_alone_is_enough():
    """The merge notice's subject carries the ask; a benign body must not hide it."""
    v = nag.check("decision-needed", MERGE_SUBJECT, "Details are on the board.", record=False, capability=_register())
    assert v.decision == "refuse" and v.pattern == "allow the command"


@pytest.mark.parametrize("pattern", nag.OWNER_ASK_PATTERNS)
def test_every_pattern_is_live_and_case_insensitive(pattern):
    v = nag.check("info", "A question", f"Hello. {pattern.upper()} when you can.", record=False, capability=_register())
    assert v.decision == "refuse" and v.pattern == pattern


def test_patterns_are_lowercase_substrings_with_no_duplicates():
    assert all(p == p.lower() and p.strip() == p and p for p in nag.OWNER_ASK_PATTERNS)
    assert len(set(nag.OWNER_ASK_PATTERNS)) == len(nag.OWNER_ASK_PATTERNS)


# --------------------------------------------------------------------------- #
# What must NOT be refused
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("category", ["completion", "info", "update", "decision-needed", "reply", "blocker"])
def test_benign_notice_that_mentions_a_merge_is_not_refused_and_never_reaches_the_register(category):
    v = nag.check(category, BENIGN_SUBJECT, BENIGN_BODY, record=False, capability=_never_asked)
    assert v.decision == "allow" and not v.message
    assert v.path == ("exempt_category" if category == "completion" else "no_pattern")


@pytest.mark.parametrize("category", ["completion", "user-digest", " Completion ", "USER-DIGEST"])
def test_quoting_categories_are_exempt(category):
    """A digest quotes goal descriptions verbatim and a completion report names remaining manual steps:
    a refusal there would wedge the lane on a quotation."""
    v = nag.check(category, SUDO_SUBJECT, SUDO_BODY, record=False, capability=_never_asked)
    assert v.decision == "allow" and v.path == "exempt_category"


@pytest.mark.parametrize("category", ["blocker", "reply", "decision-needed", "info", "update", "cost-report", ""])
def test_every_other_category_is_gated(category):
    """The control for the test above: with the same text, only the quoting categories pass."""
    v = nag.check(category, SUDO_SUBJECT, SUDO_BODY, record=False, capability=_register())
    assert v.decision == "refuse", category


@pytest.mark.parametrize("text", [
    "Please merge nothing to the integration repo's main between START and END.",
    "Please merge nothing else to main and dispatch no deploy run until my END post.",
])
def test_a_freeze_request_is_not_an_ask_to_merge(text):
    """11 distinct board messages hold 'please merge'; 5 are this shape (a freeze request to peers). The bare
    phrase would refuse a heads-up about a run window, so the list carries 'please merge pr' only."""
    v = nag.check("info", "Run window heads-up", text, record=False, capability=_never_asked)
    assert v.decision == "allow" and v.path == "no_pattern"


def test_a_request_to_merge_a_named_pr_is_still_refused():
    v = nag.check("info", "Next step", "Please merge PR 424 when CI is green.", record=False, capability=_register())
    assert v.decision == "refuse" and v.pattern == "please merge pr"


def test_a_phrase_the_register_does_not_list_is_a_human_decision_and_passes():
    v = nag.check("decision-needed", "Your call", "Can you merge the roadmap into one page?", record=False,
                  capability=_register(would_block=False))
    assert v.decision == "allow" and v.path == "no_register_match" and v.pattern == "can you merge"


# --------------------------------------------------------------------------- #
# Fail OPEN and LOUD
# --------------------------------------------------------------------------- #

def test_a_capability_gate_that_cannot_answer_fails_open_and_says_so():
    v = nag.check("blocker", SUDO_SUBJECT, SUDO_BODY, record=False, capability=_gate_unable)
    assert v.decision == "unavailable" and v.path == "gate_unavailable" and not v.message
    assert v.notes and "UNCHECKED" in v.notes[0] and "OSError" in v.notes[0]


def test_an_internal_error_fails_open_and_says_so(monkeypatch):
    def boom(subject, body):
        raise RuntimeError("pattern scan exploded")
    monkeypatch.setattr(nag, "matched_pattern", boom)
    v = nag.check("blocker", SUDO_SUBJECT, SUDO_BODY, record=False, capability=_register())
    assert v.decision == "unavailable" and v.path == "internal_error"
    assert v.notes and "UNCHECKED" in v.notes[0] and "RuntimeError" in v.notes[0]


# --------------------------------------------------------------------------- #
# One firing row per verdict, none when the caller does not record
# --------------------------------------------------------------------------- #

@pytest.fixture
def firings(monkeypatch):
    rows = []

    def fake_log(gate_id, decision, **kw):
        rows.append({"gate_id": gate_id, "decision": decision, **kw})
    monkeypatch.setattr(_gate_log, "log", fake_log)
    return rows


@pytest.mark.parametrize("category,subject,body,capability,decision", [
    ("blocker", SUDO_SUBJECT, SUDO_BODY, _register(True), "block"),
    ("blocker", BENIGN_SUBJECT, BENIGN_BODY, _never_asked, "noop"),
    ("completion", SUDO_SUBJECT, SUDO_BODY, _never_asked, "noop"),
    ("decision-needed", "Your call", "Can you merge the roadmap into one page?", _register(False), "pass"),
    ("blocker", SUDO_SUBJECT, SUDO_BODY, _gate_unable, "fail_open"),
])
def test_one_firing_row_per_verdict_under_the_id_step_1_5_always_used(firings, category, subject, body, capability, decision):
    nag.check(category, subject, body, record=True, capability=capability)
    assert len(firings) == 1
    row = firings[0]
    assert row["gate_id"] == "notify-user-approval-gate" and row["decision"] == decision and row["caller"] == "notify_dispatch.py"
    assert row["extra"]["category"] == category


def test_a_refusal_row_names_the_phrase_and_the_register_answer(firings):
    nag.check("blocker", SUDO_SUBJECT, SUDO_BODY, record=True, capability=_register())
    row = firings[0]
    assert row["trigger_matched"] in nag.OWNER_ASK_PATTERNS
    assert row["extra"]["decision_path"] == "refused" and row["extra"]["would_block"] is True


def test_nothing_is_recorded_when_the_caller_does_not_record(firings):
    nag.check("blocker", SUDO_SUBJECT, SUDO_BODY, record=False, capability=_register())
    assert firings == []


# --------------------------------------------------------------------------- #
# The dispatcher seam (in-process, --dry-run): the verdict IS the point of a dry run
# --------------------------------------------------------------------------- #

@pytest.fixture
def world(tmp_path, monkeypatch):
    (tmp_path / "board").mkdir()
    (tmp_path / "scripts").mkdir()
    d = tmp_path / "agents" / AGENT
    d.mkdir(parents=True)
    (d / "self.md").write_text("# Self\n\nI am hunit-approval, a test identity written by the approval-gate fixture.\n")
    monkeypatch.setenv("MIND_WORLD", str(tmp_path))
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("USER_EMAIL", "operator@example.com")
    monkeypatch.delenv("EMAIL_SEND_ALLOW_DUPLICATE", raising=False)
    monkeypatch.setattr(nd, "route_check", lambda category, subject, body: (False, "", None))
    return tmp_path


def _dry_run(world, category, subject, body):
    return nd.dispatch(agent=AGENT, category=category, subject=subject, message=body, dry_run=True,
                       world=world, mirror_peers=False, builder_args=["--project-root", str(world)])


def test_dry_run_refuses_the_sudo_notice_with_exit_9(world, monkeypatch, capsys):
    monkeypatch.setattr(nag, "capability_verdict", _register())
    rc = _dry_run(world, "blocker", SUDO_SUBJECT, SUDO_BODY)
    out = capsys.readouterr()
    assert rc == nd.RC_APPROVAL == 9
    assert "REFUSED (exit 9)" in out.err and "would_send" not in out.out


def test_dry_run_refuses_the_merge_notice_with_exit_9(world, monkeypatch, capsys):
    monkeypatch.setattr(nag, "capability_verdict", _register())
    rc = _dry_run(world, "decision-needed", MERGE_SUBJECT, MERGE_BODY)
    out = capsys.readouterr()
    assert rc == nd.RC_APPROVAL and "would_send" not in out.out


@pytest.mark.parametrize("category", ["completion", "info"])
def test_dry_run_lets_a_benign_notice_that_mentions_a_merge_through(world, monkeypatch, capsys, category):
    monkeypatch.setattr(nag, "capability_verdict", _never_asked)
    rc = _dry_run(world, category, BENIGN_SUBJECT, BENIGN_BODY)
    out = capsys.readouterr()
    assert rc == nd.RC_SENT and '"would_send": true' in out.out and "REFUSED" not in out.err


def test_the_gate_runs_after_the_routing_gate_so_a_suppressed_notice_is_rerouted_not_refused(world, monkeypatch, capsys):
    monkeypatch.setattr(nd, "route_check", lambda category, subject, body: (True, "fleet-handleable", "findings board"))
    monkeypatch.setattr(nag, "capability_verdict", _never_asked)
    rc = _dry_run(world, "info", SUDO_SUBJECT, SUDO_BODY)
    assert rc == nd.RC_ROUTED


def test_a_dry_run_records_no_firing_row_for_this_gate(world, monkeypatch, firings):
    monkeypatch.setattr(nag, "capability_verdict", _register())
    _dry_run(world, "blocker", SUDO_SUBJECT, SUDO_BODY)
    assert [r for r in firings if r["gate_id"] == nag.GATE_ID] == []


def test_a_gate_that_raises_inside_the_dispatcher_fails_open_and_loud(world, monkeypatch, capsys):
    def boom(*a, **k):
        raise RuntimeError("module exploded")
    monkeypatch.setattr(nag, "check", boom)
    rc = _dry_run(world, "info", BENIGN_SUBJECT, BENIGN_BODY)
    out = capsys.readouterr()
    assert rc == nd.RC_SENT and "approval-request gate could not run" in out.err and "UNCHECKED" in out.err


# --------------------------------------------------------------------------- #
# Three places list the phrases and must agree (guard-1076)
# --------------------------------------------------------------------------- #

SKILL = SCRIPTS.parent.parent / ".claude" / "skills" / "notify-user" / "SKILL.md"
REGISTER = nd.WORLD_DIR / "conventions" / "capability-routing.md"


def _quoted(block):
    return re.findall(r'"([^"]+)"', re.sub(r"#[^\n]*", "", block))


def _skill_text():
    if not SKILL.exists():
        pytest.skip("notify-user is a forged domain skill; a seed plant does not ship it")
    text = SKILL.read_text(encoding="utf-8")
    if "notification_approval_gate" not in text:
        # A deployment's own forged copy that never names the code gate predates it (): the gate
        # in notify_dispatch.py (step 1b, exit 9) runs whatever the skill text says, so there is no
        # text to hold to the code's phrase list. Refresh the skill's Step 1.5 to put it under this check.
        pytest.skip("this deployment's forged notify-user skill predates the code gate; it is not held to its phrase list")
    return text


def test_skill_md_lists_exactly_these_phrases_as_its_owner_ask_block():
    skill = _skill_text()
    m = re.search(r"# [^\n]*Owner-ask phrasings[^\n]*\n(.*?)\n    \]", skill, re.S)
    assert m, "approval_patterns in notify-user/SKILL.md has no 'Owner-ask phrasings' block"
    assert set(_quoted(m.group(1))) == set(nag.OWNER_ASK_PATTERNS)


def test_skill_md_keeps_its_exempt_tuple_and_names_the_code_gate():
    skill = _skill_text()
    assert 'IF category not in ("blocker", "completion", "user-digest"):' in skill
    assert "notification_approval_gate.py" in skill and "exit 9" in skill


def test_the_framings_table_lists_every_phrase():
    if not REGISTER.exists():
        pytest.skip("this world holds no capability-routing.md")
    text = REGISTER.read_text(encoding="utf-8")
    m = re.search(r"### Forbidden narrative framings\n(.*?)\n### ", text, re.S)
    assert m, "capability-routing.md has no 'Forbidden narrative framings' section"
    section = m.group(1).lower()
    missing = [p for p in nag.OWNER_ASK_PATTERNS if p not in section]
    assert not missing, f"the framings table does not list: {missing}"
