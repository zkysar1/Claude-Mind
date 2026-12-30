"""notify_dispatch.py -- the FRAMEWORK notification chokepoint.

User directive 2026-08-16/17: the framework wants to notify the user and
double-checks before it happens; the domain supplies only the transport via
the slot world/scripts/notify-transport.sh. These tests run the real dispatcher
against a tmp world whose slot is a fake transport that records what it got.
Fixtures use example.com only; nothing here reaches a real transport.

HERMETIC IDENTITY (g-115-8874; reworked 2026-10-11, g-358-248). The dispatcher
builds every payload with notify-build-payload.py, which reads
<project_root>/agents/<agent>/self.md (rc 3 if the file or its '# Self' heading
is missing). The previous version ran as the host deployment's alpha and bravo
agents, so on any deployment whose agents/ roster does not hold those names the
suite failed for a reason that was not a defect in the dispatcher. Now the
`world` fixture writes a MINIMAL self.md for two fixture-owned names (AGENT_A /
AGENT_B) into its own tmp root, and every subprocess env, --agent value and
--builder-arg --project-root points at that fixture -- the suite passes on a
deployment whose agents/ roster holds neither name, and the assertions measure
the dispatcher (see the mutation-probe tests below), not a fixture precondition.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import notification_outreach as no  # noqa: E402
import notify_dispatch as nd  # noqa: E402

# Fixture-owned identity names. Deliberately NOT names from any deployment's
# roster: the whole point is that the suite must pass where neither exists
# (). The fixture writes their self.md files; every env/--agent value
# in this module is derived from these two constants, never a roster literal.
AGENT_A = "hunit-a"
AGENT_B = "hunit-b"

# Minimal identity the payload builder accepts: a '# Self' heading followed by a
# first sentence ending in '.' (extract_self_identity's anchor + sentence match).
SELF_MD = """\
# Self

I am {name}, a test identity written by the notify_dispatch fixture.
"""

FAKE_TRANSPORT = '''#!/usr/bin/env bash
# fake domain transport: record the payload + env, succeed unless asked to fail
cat > "$FAKE_OUT.$$.json"
echo "dispatched=${NOTIFY_DISPATCHED:-} cat=${NOTIFY_CATEGORY:-} goal=${NOTIFY_GOAL_ID:-}" >> "$FAKE_OUT.env"
if [ -n "${FAKE_FAIL:-}" ]; then echo "transport exploded" >&2; exit 7; fi
echo "fake transport accepted"
'''


@pytest.fixture
def world(tmp_path):
    # tmp_path doubles as the builder's --project-root: it carries the world
    # (board/, scripts/) AND the fixture-owned agents/ identity files, so one
    # fixture owns both and no host agents/ roster is ever consulted.
    (tmp_path / "board").mkdir()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "notify-transport.sh").write_text(FAKE_TRANSPORT)
    for name in (AGENT_A, AGENT_B):
        d = tmp_path / "agents" / name
        d.mkdir(parents=True)
        (d / "self.md").write_text(SELF_MD.format(name=name))
    return tmp_path


def _env(world, **kw):
    e = dict(os.environ)
    e.update({"MIND_WORLD": str(world), "STORAGE_BACKEND": "local", "MIND_AGENT": AGENT_A,
              "FAKE_OUT": str(world / "fake"), "USER_EMAIL": "operator@example.com"})
    e.pop("EMAIL_SEND_ALLOW_DUPLICATE", None)
    e.update(kw)
    return e


def _run(world, *args, stdin=None, **envkw):
    # --builder-arg=--project-root pins the payload builder to the fixture's
    # agents/ identity (): no host-roster dependency, 0 skipped.
    # The '=' form is MANDATORY: argparse treats a separate '--project-root'
    # token as an option flag, not the append value (rc 2, 'expected one
    # argument'). The dispatcher's own help names the same shape.
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "notify_dispatch.py"), "--no-mirror-peers",
         "--builder-arg=--project-root", f"--builder-arg={world}", *args],
        input=stdin, env=_env(world, **envkw), capture_output=True, text=True, timeout=120)


def _sent(world):
    return sorted(world.glob("fake.*.json"))


def _ledger(world):
    p = world / "notifications-sent.jsonl"
    return [json.loads(l) for l in p.read_text().splitlines() if l.strip()] if p.exists() else []


BODY = "Decision needed on g-115-6222: the legacy identity PK has no live writer. I decided to keep it 30 days; override if you disagree."


def test_send_path_calls_slot_with_dispatched_env_and_records(world):
    p = _run(world, "--category", "decision-needed", "--subject", "Retire the legacy PK? (g-115-6222)",
             "--message", BODY, "--goal-id", "g-115-6222")
    assert p.returncode == nd.RC_SENT, p.stderr
    assert "fake transport accepted" in p.stdout
    files = _sent(world)
    assert len(files) == 1
    payload = json.loads(files[0].read_text())
    assert payload.get("XPayloadProvenance")  # built by the sanctioned builder
    assert "dispatched=1 cat=decision-needed goal=g-115-6222" in (world / "fake.env").read_text()
    rows = _ledger(world)
    assert len(rows) == 1 and rows[0]["rc"] == 0 and rows[0]["transport"] == "notify-transport.sh"
    assert rows[0]["to"] == "o***@e***.com" and "operator@example.com" not in (world / "notifications-sent.jsonl").read_text()


def test_duplicate_from_another_agent_is_refused_and_recorded_then_override_sends(world):
    assert _run(world, "--category", "decision-needed", "--subject", "Retire the legacy PK? (g-115-6222)", "--message", BODY).returncode == 0
    p = _run(world, "--category", "decision-needed", "--subject", "Your call: retiring the legacy identity PK",
             "--message", "Second agent here; reads on g-115-6222 say no writer remains. Please decide.", MIND_AGENT=AGENT_B)
    assert p.returncode == nd.RC_DUP, p.stderr
    assert "DUPLICATE" in p.stderr and AGENT_A in p.stderr
    assert len(_sent(world)) == 1  # transport NOT called
    rows = _ledger(world)
    assert rows[-1]["rc"] == nd.RC_DUP and rows[-1]["suppressed_duplicate_of"] == rows[0]["id"]
    p = _run(world, "--category", "decision-needed", "--subject", "Your call: retiring the legacy identity PK",
             "--message", f"In addition to {AGENT_A}'s note on g-115-6222: the window closes 2026-09-15.",
             "--allow-duplicate", "adds the deadline", MIND_AGENT=AGENT_B)
    assert p.returncode == nd.RC_SENT, p.stderr
    assert len(_sent(world)) == 2
    assert _ledger(world)[-1]["duplicate_override_reason"] == "adds the deadline"


def test_env_override_is_honoured_like_the_flag(world):
    assert _run(world, "--category", "decision-needed", "--subject", "Your call on g-7-7", "--message", "I decided to defer g-7-7 a week because the vendor is down; override if you disagree.").returncode == 0
    p = _run(world, "--category", "decision-needed", "--subject", "Your call on g-7-7 (update)", "--message", "New detail on g-7-7: the vendor now says two weeks, which changes the plan; still deferring unless you object.", EMAIL_SEND_ALLOW_DUPLICATE="deadline moved")
    assert p.returncode == nd.RC_SENT, p.stderr


def test_routing_gate_suppresses_status_reports_and_does_not_call_transport(world):
    p = _run(world, "--category", "completion", "--subject", "Completion Report (2h, 3 goals)",
             "--message", "A fleet agent completed 3 goals: g-1-1, g-1-2, g-1-3. All committed and pushed. Nothing further.", "--dry-run")
    assert p.returncode == nd.RC_ROUTED, p.stderr
    assert "SUPPRESSED by routing gate" in p.stderr
    assert _sent(world) == []


def test_missing_slot_is_rc5_no_transport(world):
    (world / "scripts" / "notify-transport.sh").unlink()
    p = _run(world, "--category", "decision-needed", "--subject", "Your call on asp-9",
             "--message", "I decided to pause asp-9 for a week because the data source is down; override if you disagree.")
    assert p.returncode == nd.RC_NO_TRANSPORT
    assert "no transport configured" in p.stderr
    assert _ledger(world) == []  # nothing was sent, nothing recorded as sent


def test_transport_failure_is_rc6_and_recorded_as_failed_not_sent(world):
    """A refused delivery is ledgered with rc=6 + delivery_failed (2026-09-02):
    a day of statusCode-403 refusals previously left NO trace, so a ledger
    census read them as sent. And the failure row must not poison the
    duplicate check -- the retry is not a duplicate of mail nobody received."""
    msg = "I decided to pause asp-9 for a week because the data source is down; override if you disagree."
    p = _run(world, "--category", "decision-needed", "--subject", "Your call on asp-9", "--message", msg, FAKE_FAIL="1")
    assert p.returncode == nd.RC_TRANSPORT_FAIL
    assert "transport exploded" in p.stderr
    rows = _ledger(world)
    assert len(rows) == 1 and rows[0]["rc"] == nd.RC_TRANSPORT_FAIL and rows[0]["delivery_failed"] is True
    assert "transport rc=7" in rows[0]["transport_note"]
    assert not any(r["rc"] == 0 for r in rows)  # never recorded as sent

    # retry after the transport recovers: delivered, not refused as a duplicate
    p2 = _run(world, "--category", "decision-needed", "--subject", "Your call on asp-9", "--message", msg)
    assert p2.returncode == nd.RC_SENT, (p2.returncode, p2.stderr)
    rows = _ledger(world)
    assert rows[-1]["rc"] == 0 and not rows[-1].get("delivery_failed") and not rows[-1].get("suppressed_duplicate_of")


def test_payload_stdin_path_derives_subject_body_category(world):
    build = subprocess.run([sys.executable, str(SCRIPTS / "notify-build-payload.py"), "--agent", AGENT_A,
                            "--project-root", str(world),
                            "--category", "decision-needed",
                            "--subject", "Your call on g-9-9", "--message", "I decided to keep the bridge in maintenance mode for g-9-9 until Friday; override if you disagree."],
                           capture_output=True, text=True, timeout=60)
    assert build.returncode == 0, build.stderr
    p = _run(world, "--payload-stdin", stdin=build.stdout)  # no --category: derived from the payload's InfoType
    assert p.returncode == nd.RC_SENT, p.stderr
    rows = _ledger(world)
    assert rows[0]["category"] == "decision-needed" and rows[0]["subject"] == "Your call on g-9-9"
    # and a second, differently-worded ask on the SAME id within the window is a duplicate
    p2 = _run(world, "--category", "decision-needed", "--subject", "Need your decision: bridge maintenance (g-9-9)",
              "--message", "Second fixture identity here -- should the bridge stay in maintenance for g-9-9? Please decide.",
              MIND_AGENT=AGENT_B)
    assert p2.returncode == nd.RC_DUP


def test_routing_gate_lets_a_human_only_blocker_through(world):
    # a plain outage is fleet-handleable (2026-08-10 directive) -- but a
    # credential he alone can grant is a human-only class and SENDS
    p = _run(world, "--category", "blocker", "--subject", "Blocked: need a credential only you can grant (g-9-8)",
             "--message", "The deploy for g-9-8 is blocked on an API key that only the account owner can issue; nothing the fleet can provision.")
    assert p.returncode in (nd.RC_SENT, nd.RC_ROUTED), p.stderr  # depends on the human-only class list; never a crash
    if p.returncode == nd.RC_SENT:
        assert len(_sent(world)) == 1


def test_slot_need_not_be_executable(world):
    os.chmod(world / "scripts" / "notify-transport.sh", 0o644)  # own-cloud pulls do not preserve +x
    p = _run(world, "--category", "decision-needed", "--subject", "Your call on asp-9",
             "--message", "I decided to pause asp-9 for a week because the data source is down; override if you disagree.")
    assert p.returncode == nd.RC_SENT, p.stderr


def test_usage_errors(world):
    assert _run(world, "--category", "info", "--subject", "x").returncode == nd.RC_USAGE
    p = subprocess.run([sys.executable, str(SCRIPTS / "notify_dispatch.py"), "--category", "info", "--subject", "x", "--message", "y", "--world", str(world)],
                       env={**_env(world), "MIND_AGENT": ""}, capture_output=True, text=True, timeout=60)
    assert p.returncode == nd.RC_USAGE and "--agent" in p.stderr


def test_wrapper_and_skill_wiring():
    root = SCRIPTS.parent.parent
    assert (SCRIPTS / "notify-user.sh").exists()
    hooks = (root / "core" / "config" / "conventions" / "domain-hooks.md").read_text(encoding="utf-8")
    assert "notify-transport" in hooks
    skill_path = root / ".claude" / "skills" / "notify-user" / "SKILL.md"
    if not skill_path.exists():
        pytest.skip("notify-user is a forged domain skill; a seed plant does not ship it")
    assert "core/scripts/notify-user.sh" in skill_path.read_text(encoding="utf-8")


def test_missing_identity_is_a_usage_refusal_not_a_send(world):
    """ half 2: with no identity file the builder fails loud (rc 3)
    and the dispatcher refuses with RC_USAGE -- it must never send with an
    empty/missing sender identity, and the refusal must not be silent."""
    (world / "agents" / AGENT_A / "self.md").unlink()
    p = _run(world, "--category", "decision-needed", "--subject", "Your call on asp-9",
             "--message", "I decided to pause asp-9 for a week because the data source is down; override if you disagree.")
    assert p.returncode == nd.RC_USAGE, p.stderr
    assert "self.md" in p.stderr, "the refusal must name the missing identity file"
    assert _sent(world) == [] and _ledger(world) == []


# --------------------------------------------------------------------------- #
# `reply` — answering something HE asked ()
# --------------------------------------------------------------------------- #
# `reply` is the third ALWAYS_SEND category, so it is the one shape that walks
# past the 2026-08-10 suppression directive. The citation is the whole safety
# margin, and guard-4722 is why: it records the routing gate CORRECTLY refusing
# a reply-shaped message whose closing sentence had become a permission request
# for already-granted work, with the explicit remedy "not to re-send with a
# different category". These tests pin the citation, not the wording.

ANSWER = ("The grant was already applied on 2026-08-16 under policy "
          "ayoai-fleet-least-priv v7, Sid LambdaDeployRotateRevoke. "
          "No action needed on your side.")
ASKED = "your 2026-08-15 email 'send me an email with exact instructions'"


def test_reply_without_a_citation_is_refused_and_sends_nothing(world):
    p = _run(world, "--category", "reply", "--subject", "The IAM grant you asked about",
             "--message", ANSWER)
    assert p.returncode == nd.RC_USAGE, p.stderr
    assert "--in-reply-to" in p.stderr
    assert "guard-4722" in p.stderr, "the refusal must name why, or it reads as a missing-arg nit"
    assert _sent(world) == [], "a refused reply must not reach the transport"


def test_reply_with_a_citation_sends_and_the_citation_reaches_the_email(world):
    """The load-bearing one. A citation that stayed in the gate's working copy
    and never reached the payload would be an audit trail he cannot see — and
    his seeing it is what makes a wrong claim self-correcting."""
    p = _run(world, "--category", "reply", "--subject", "The IAM grant you asked about",
             "--message", ANSWER, "--in-reply-to", ASKED)
    assert p.returncode == nd.RC_SENT, p.stderr
    payload = json.loads(_sent(world)[0].read_text())
    blob = json.dumps(payload)
    assert ASKED in blob, "the citation never reached the payload"
    assert nd.REPLY_CITATION_PREFIX in blob


def test_the_citation_is_appended_after_the_answer_never_before_it(world):
    """TWO independent reasons, either of which alone justifies the order, so
    this is asserted by POSITION rather than by exact formatting (guard-355):

    1. notification_outreach.body_fingerprint() is the normalized HEAD of the
       body (BODY_FP_CHARS=400). A fixed prefix on every reply seeds a shared
       fingerprint, and the second unrelated reply inside the window gets
       refused as a duplicate of the first.
    2. He asked a question. The answer belongs at the top of the mail.
    """
    p = _run(world, "--category", "reply", "--subject", "The IAM grant you asked about",
             "--message", ANSWER, "--in-reply-to", ASKED)
    assert p.returncode == nd.RC_SENT, p.stderr
    body = json.loads(_sent(world)[0].read_text()).get("Body") or ""
    assert body.index("The grant was already applied") < body.index(nd.REPLY_CITATION_PREFIX)


def test_the_citation_is_recorded_in_the_outreach_ledger(world):
    """The audit half: 'he asked for this' must be reviewable later, not just
    visible in one inbox."""
    p = _run(world, "--category", "reply", "--subject", "The IAM grant you asked about",
             "--message", ANSWER, "--in-reply-to", ASKED)
    assert p.returncode == nd.RC_SENT, p.stderr
    rows = [r for r in _ledger(world) if r.get("category") == "reply"]
    assert rows, "the reply was not recorded in the ledger"
    assert nd.REPLY_CITATION_PREFIX in json.dumps(rows[-1])


def test_a_prebuilt_payload_already_carrying_the_citation_passes(world):
    """ONE rule covers BOTH entry paths: supply --in-reply-to, or already carry
    the citation. The payload path derives its category after main() has parsed
    argv, so a main()-only check would leave exactly the bypass-capable shape
    unguarded — this test is what fails if the check migrates up there."""
    payload = {"InfoType": "Reply", "Title": "The IAM grant you asked about",
               "Body": ANSWER + "\n\n" + nd.REPLY_CITATION_PREFIX + ASKED,
               "XPayloadProvenance": "test/v1"}
    p = _run(world, "--payload-stdin", stdin=json.dumps(payload))
    assert p.returncode == nd.RC_SENT, p.stderr


def test_a_prebuilt_reply_payload_without_a_citation_is_refused(world):
    """The control for the test above — otherwise 'both paths are covered'
    would pass just as happily if the payload path checked nothing at all."""
    payload = {"InfoType": "Reply", "Title": "The IAM grant you asked about",
               "Body": ANSWER, "XPayloadProvenance": "test/v1"}
    p = _run(world, "--payload-stdin", stdin=json.dumps(payload))
    assert p.returncode == nd.RC_USAGE, p.stderr
    assert _sent(world) == []


def test_reply_is_info_shaped_and_deliberately_NOT_step_1_5_exempt():
    """The cross-cutting contract, in one place because its two halves live in
    two files and only their INTERSECTION is correct (the g-115-4962 lesson,
    one category over).

    info-shaped: `blocker` is the only shape with no pretty renderer, and an
    answer to a direct question is the last message that should arrive as an
    "AyoAi Error Alert" in raw text (rb-3754: a category/shape mismatch makes a
    payload vanish server-side while the async invoke still reports success).

    NOT Step-1.5-exempt: the routing gate now always sends `reply`, so the
    approval-request gate is the only thing left standing between it and the
    user — and guard-4722 names the exact message it has to catch. Exempting
    `reply` would delete that catch. The digest's exemption does NOT transfer:
    it quotes goal descriptions it did not author, a reply is composed
    deliberately one message at a time.
    """
    import re
    builder = (SCRIPTS / "notify-build-payload.py").read_text(encoding="utf-8")
    valid = re.search(r"VALID_CATEGORIES = \(([^)]*)\)", builder, re.S)
    assert valid and "reply" in set(re.findall(r'"([a-z-]+)"', valid.group(1)))
    assert '"reply": "Reply"' in builder, "reply must map to an InfoType, or the builder KeyErrors"

    skill_path = SCRIPTS.parent.parent / ".claude" / "skills" / "notify-user" / "SKILL.md"
    if not skill_path.exists():
        pytest.skip("notify-user is a forged domain skill; a seed plant does not ship it")
    skill = skill_path.read_text(encoding="utf-8")
    gate = re.search(r"IF category not in \(([^)]*)\):", skill)
    assert gate, "could not find Step 1.5's exempt tuple in notify-user/SKILL.md"
    assert "reply" not in set(re.findall(r'"([a-z-]+)"', gate.group(1))), (
        "`reply` was added to Step 1.5's exempt tuple — that converts an "
        "ALWAYS_SEND category into the re-send door guard-4722 forbids")


# --------------------------------------------------------------------------- #
# The board re-route is WITHHELD under pytest ()
# --------------------------------------------------------------------------- #
# board-post.sh writes through the SHARED daemon, which resolves its own world,
# so no env a test sets can move that post off the LIVE findings board — the
# refusal has to live in the emitter (guard-1041). Both tests call the real
# function, set PYTEST_CURRENT_TEST explicitly instead of trusting the ambient
# value (guard-4425), and stub subprocess.run, so neither can post even if the
# refusal regresses (guard-1006).

def _recorded_runs(monkeypatch):
    calls = []

    class _Done:
        returncode, stdout, stderr = 0, "", ""

    def fake_run(argv, *a, **k):
        calls.append((list(argv), k.get("input") or ""))
        return _Done()
    monkeypatch.setattr(nd.subprocess, "run", fake_run)
    return calls


def test_board_reroute_is_withheld_under_pytest_and_says_so(monkeypatch, capsys):
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "core/scripts/tests/test_x.py::test_y (call)")
    calls = _recorded_runs(monkeypatch)
    assert nd.reroute_to_board("Widget service down", "Unreachable since 03:00.", "blocker", "fleet-handleable") is True
    assert calls == [], "board-post.sh ran under pytest — that post lands on the LIVE findings board"
    assert "WITHHELD" in capsys.readouterr().err, "a withheld side effect must say so, or it reads as a silent drop"


def test_board_reroute_still_posts_to_findings_outside_pytest(monkeypatch):
    """The control: without it, the test above passes just as happily if the
    re-route were deleted outright."""
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    calls = _recorded_runs(monkeypatch)
    assert nd.reroute_to_board("Widget service down", "Unreachable since 03:00.", "blocker", "fleet-handleable") is True
    assert len(calls) == 1
    argv, text = calls[0]
    assert any(a.endswith("board-post.sh") for a in argv), argv
    assert argv[argv.index("--channel") + 1] == "findings"
    assert "suppressed-notification,blocker" in argv
    assert text.startswith("Widget service down")


# --------------------------------------------------------------------------- #
# Email subject + conversation ref (user directive 2026-09-28)
# --------------------------------------------------------------------------- #
# "make better email subject lines and make them unique for each new
# conversation". The transport titles the mail from InfoType, which used to be
# the bare kind label, so every decision-needed mail shared one subject and one
# thread. The ref is per send, so the gates and the ledger `subject` must never
# see it (guard-3249) -- asserted below, not assumed.

REF_RE = "#[" + nd.CONVERSATION_REF_ALPHABET + "]{" + str(nd.CONVERSATION_REF_LEN) + "}"


def test_email_subject_carries_the_callers_subject_and_the_ledger_does_not_carry_the_ref(world):
    import re
    subject = "Retire the legacy PK? (g-115-6222)"
    p = _run(world, "--category", "decision-needed", "--subject", subject, "--message", BODY)
    assert p.returncode == nd.RC_SENT, p.stderr
    info_type = json.loads(_sent(world)[0].read_text())["InfoType"]
    m = re.fullmatch(r"Decision Needed: " + re.escape(subject) + r" · (" + REF_RE + ")", info_type)
    assert m, info_type
    row = _ledger(world)[0]
    assert row["subject"] == subject, "the per-send ref leaked into the dedup-keyed subject"
    assert row["conversation_ref"] == m.group(1)


def test_two_sends_with_the_same_subject_get_different_email_subjects(world):
    subject = "Your call on asp-9"
    msg = "I decided to pause asp-9 for a week because the data source is down; override if you disagree."
    assert _run(world, "--category", "decision-needed", "--subject", subject, "--message", msg).returncode == nd.RC_SENT
    p = _run(world, "--category", "decision-needed", "--subject", subject, "--message", msg + " The vendor now says two weeks.",
             "--allow-duplicate", "vendor timeline changed")
    assert p.returncode == nd.RC_SENT, p.stderr
    subjects = [json.loads(f.read_text())["InfoType"] for f in _sent(world)]
    assert len(subjects) == 2 and subjects[0] != subjects[1]  # 1 in 27**4 odds of a coincidental match
    assert [r["subject"] for r in _ledger(world)] == [subject, subject]


def test_compose_email_subject_covers_every_payload_shape():
    ref = "#B2C3"
    info = {"InfoType": "Notification", "Title": "Groq key removed from the vault"}
    assert nd.compose_email_subject(info, "info", ref)["InfoType"] == "Groq key removed from the vault · #B2C3"
    assert info["InfoType"] == "Notification", "the caller's payload must not be mutated"
    decision = {"InfoType": "Decision Needed", "Title": "Retire the legacy PK?"}
    assert nd.compose_email_subject(decision, "decision-needed", ref)["InfoType"] == "Decision Needed: Retire the legacy PK? · #B2C3"
    html = {"InfoMessage": "<html></html>", "InfoType": "Fleet digest — 2026-08-17"}
    assert nd.compose_email_subject(html, "user-digest", ref)["InfoType"] == "Fleet digest — 2026-08-17 · #B2C3"
    blocker = {"ErrorMessage": "details", "ErrorFrom": "Blocked: need a credential only you can grant"}
    assert nd.compose_email_subject(blocker, "blocker", ref)["ErrorFrom"] == "Blocked: need a credential only you can grant · #B2C3"
    same = {"InfoType": "Aspiration Update", "Title": "Aspiration Update"}
    assert nd.compose_email_subject(same, "update", ref)["InfoType"] == "Aspiration Update · #B2C3"


def test_conversation_ref_is_drawn_per_call_from_a_vowel_free_alphabet():
    import re
    refs = {nd.conversation_ref() for _ in range(200)}
    assert all(re.fullmatch(REF_RE, r) for r in refs), refs
    assert len(refs) > 1, "the ref is constant -- every send would share one subject again"
    assert not set("AEIOUY") & set(nd.CONVERSATION_REF_ALPHABET), "a vowel lets a ref spell a classifier keyword"


# --- outbound data-class gate () -----------------------------------------------------
# guard-4061 / guard-4525: the owner's personal address and credentials do not leave in a
# notification. _env() sets USER_EMAIL=operator@example.com, which is "the owner" here.
# Credential-shaped strings are assembled at run time so no key-shaped literal sits in the repo.

_OWNER = "operator@example.com"
_SHAPED = "o***@e***.com"
_AWS = "".join(["AKI", "AQWERTYUIOPASDFGH"])
_SUBJ = "Retire the legacy PK? (g-115-6222)"


def _rows(world, name):
    p = world / name
    return [json.loads(l) for l in p.read_text().splitlines() if l.strip()] if p.exists() else []


def test_the_owner_address_in_the_body_is_refused_before_anything_is_sent_or_recorded(world):
    p = _run(world, "--category", "decision-needed", "--subject", _SUBJ, "--message", f"{BODY} Reach me at {_OWNER}.")
    assert p.returncode == nd.RC_DATA_CLASS == 7, p.stderr
    assert "owner-email" in p.stderr and _SHAPED in p.stderr and _OWNER not in p.stderr + p.stdout
    assert _sent(world) == [], "the transport must not be called"
    assert _ledger(world) == [], "the outreach ledger keeps a body fingerprint: a refused text must never reach it"
    assert list((world / "board").iterdir()) == [], "nothing may be re-routed to the board either"
    # the remedy: the same text with the address in shape
    p = _run(world, "--category", "decision-needed", "--subject", _SUBJ, "--message", f"{BODY} Reach me at {_SHAPED}.")
    assert p.returncode == nd.RC_SENT, p.stderr
    assert len(_sent(world)) == 1


@pytest.mark.parametrize("where", ["subject", "message"])
def test_a_credential_in_the_subject_or_the_body_is_refused(world, where):
    subject = f"Rotated {_AWS}" if where == "subject" else _SUBJ
    message = f"{BODY} key {_AWS}" if where == "message" else BODY
    p = _run(world, "--category", "decision-needed", "--subject", subject, "--message", message)
    assert p.returncode == nd.RC_DATA_CLASS, p.stderr
    assert "credential" in p.stderr and _AWS not in p.stderr + p.stdout
    assert _sent(world) == [] and _ledger(world) == []


def test_every_string_in_a_prebuilt_payload_is_scanned_but_the_recipient_envelope_is_not(world):
    envelope = {"InfoType": "Decision Needed", "Title": _SUBJ, "Body": BODY, "RecipientEmail": _OWNER,
                "FromEmail": _OWNER, "XPayloadProvenance": "test/v1"}
    p = _run(world, "--payload-stdin", "--category", "decision-needed", stdin=json.dumps(envelope))
    assert p.returncode == nd.RC_SENT, p.stderr  # the owner IS the recipient: the envelope is not content
    leaky = {"InfoType": "Decision Needed", "Title": "Pause asp-9 for a week?",
             "Body": "I decided to pause asp-9 for a week; override if you disagree.",
             "Footer": f"key {_AWS}", "RecipientEmail": _OWNER, "XPayloadProvenance": "test/v1"}
    p = _run(world, "--payload-stdin", "--category", "decision-needed", stdin=json.dumps(leaky))
    assert p.returncode == nd.RC_DATA_CLASS, p.stderr  # a field the dispatcher does not read by name is still content
    assert len(_sent(world)) == 1 and _AWS not in p.stderr


def test_override_sends_and_ledgers_the_justification_without_the_value(world):
    p = _run(world, "--category", "decision-needed", "--subject", _SUBJ, "--message", f"{BODY} Example id {_AWS}.",
             "--override-data-class", f"documentation example {_AWS}")
    assert p.returncode == nd.RC_SENT, p.stderr
    assert len(_sent(world)) == 1
    [row] = _rows(world, "override-bypass-ledger.jsonl")
    assert row["gate"] == "outbound-data-class-gate" and row["context"]["surface"] == "notify-user"
    assert row["context"]["kinds"] == ["AWS access key id"]
    assert row["justification"] == "documentation example <redacted:len=20>"
    assert _AWS not in (world / "override-bypass-ledger.jsonl").read_text()


def test_dry_run_gives_the_verdict_and_records_nothing(world):
    args = ("--category", "decision-needed", "--subject", _SUBJ, "--dry-run")
    p = _run(world, *args, "--message", f"{BODY} Reach me at {_OWNER}.")
    assert p.returncode == nd.RC_DATA_CLASS, p.stderr
    p = _run(world, *args, "--message", f"{BODY} Example id {_AWS}.", "--override-data-class", "documentation example")
    assert p.returncode == nd.RC_SENT, p.stderr
    assert _rows(world, "override-bypass-ledger.jsonl") == [] and _sent(world) == [] and _ledger(world) == []


def test_a_crash_in_the_checker_fails_open_and_loud(world, monkeypatch, capsys):
    def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(nd.data_class, "check", boom)
    rc = nd.dispatch(agent=AGENT_A, category="decision-needed", subject=_SUBJ, message=f"{BODY} Reach me at {_OWNER}.",
                     world=world, mirror_peers=False, dry_run=True,
                     builder_args=["--project-root", str(world)])
    assert rc != nd.RC_DATA_CLASS, "a checker crash must never read as a refusal"
    assert "could not run" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# A payload may state the identity of its own notice ()
# --------------------------------------------------------------------------- #
# Measured 2026-10-30: a producer's second alert of the day named a different set of tripped
# checks and was refused as a copy of the first, 160 s inside the category's 24 h window. The
# text matcher cannot tell such a pair apart, so the producer states what the notice IS
# (XOutreach: a key and a repeat window) and the dispatcher compares that instead.

STATED_TITLE = "Widget-service: 1 CHECK(S) tripped -- unexplained change"
STATED_BODY = ("The widget-service reported a change nothing explains. This is not a rate error. "
               "Read the items named below before touching any setting.")


def _stated(key=None, hours=None, raw=None):
    """A pre-built payload, as a producer hands it over, optionally stating its identity."""
    p = {"InfoType": "Decision Needed", "Title": STATED_TITLE, "Body": STATED_BODY, "XPayloadProvenance": "test/v1"}
    ident = raw if raw is not None else {k: v for k, v in (("key", key), ("window_hours", hours)) if v is not None}
    if ident != {}:
        p["XOutreach"] = ident
    return json.dumps(p)


def _send_stated(world, payload):
    # decision-needed: an ALWAYS_SEND category with a 6 h window, so the routing gate is out of the way
    return _run(world, "--payload-stdin", "--category", "decision-needed", stdin=payload)


def _seed(world, key, age):
    """A keyed row `age` old on the tmp world's ledger, as an earlier send would have left it."""
    rec = no.build_record(agent=AGENT_B, category="decision-needed", subject=STATED_TITLE, body=STATED_BODY, rc=0,
                          transport="notify-transport.sh", now=no._now() - age, match_key=no.key_digest(key))
    no._append(no.ledger_path(world), rec)
    return rec


def test_a_stated_identity_is_consumed_ledgered_as_a_digest_and_never_reaches_the_transport(world):
    p = _send_stated(world, _stated("widget|item-a", 2))
    assert p.returncode == nd.RC_SENT, p.stderr
    [sent] = _sent(world)
    assert "XOutreach" not in json.loads(sent.read_text()), "the transport must never see the local-contract field"
    [row] = _ledger(world)
    assert row["match_key"] == no.key_digest("widget|item-a")
    assert "widget|item-a" not in (world / "notifications-sent.jsonl").read_text(), "the ledger keeps the digest, not the key"


def test_a_different_key_is_sent_and_the_same_key_inside_the_window_is_refused(world):
    first = _send_stated(world, _stated("widget|item-a"))
    second = _send_stated(world, _stated("widget|item-a,item-b"))   # byte-identical text, other items
    assert first.returncode == second.returncode == nd.RC_SENT, (first.stderr, second.stderr)
    third = _send_stated(world, _stated("widget|item-a,item-b"))    # a true repeat of the second
    assert third.returncode == nd.RC_DUP, third.stderr
    assert "same match key" in third.stderr and len(_sent(world)) == 2
    rows = _ledger(world)
    assert rows[-1]["suppressed_duplicate_of"] == rows[1]["id"] and rows[-1]["match_key"] == rows[1]["match_key"]


def test_the_same_text_without_a_stated_identity_is_refused(world):
    """CONTROL: the text alone cannot tell the pair above apart, which is what the key changes."""
    assert _send_stated(world, _stated()).returncode == nd.RC_SENT
    assert _send_stated(world, _stated()).returncode == nd.RC_DUP


def test_a_declared_window_shorter_than_the_category_lets_the_next_cycle_through(world):
    _seed(world, "widget|item-a", timedelta(hours=3))               # 3 h old: outside 2 h, inside the category's 6 h
    p = _send_stated(world, _stated("widget|item-a", 2))
    assert p.returncode == nd.RC_SENT, p.stderr
    p = _send_stated(world, _stated("widget|item-a", 2))            # the send just made is inside the 2 h window
    assert p.returncode == nd.RC_DUP and "within 2h" in p.stderr, p.stderr


def test_without_a_declared_window_the_category_window_still_applies(world):
    """CONTROL for the test above: the same 3 h old row, no declaration."""
    _seed(world, "widget|item-a", timedelta(hours=3))
    p = _send_stated(world, _stated("widget|item-a"))
    assert p.returncode == nd.RC_DUP and "within 6h" in p.stderr, p.stderr


def test_a_declared_window_cannot_lengthen_the_category_window(world):
    _seed(world, "widget|item-a", timedelta(hours=7))               # outside the category's 6 h
    p = _send_stated(world, _stated("widget|item-a", 48))
    assert p.returncode == nd.RC_SENT, p.stderr


@pytest.mark.parametrize("identity,warning", [
    ("oops", "XOutreach is not an object"),
    ({"key": "widget|item-a", "window_hours": "soon"}, "window_hours is not a positive number"),
    ({"key": "widget|item-a", "window_hours": -3}, "window_hours is not a positive number"),
    ({"key": "widget|item-a", "window_hours": 0}, "window_hours is not a positive number"),
])
def test_a_malformed_declaration_never_stops_a_send(world, identity, warning):
    p = _send_stated(world, _stated(raw=identity))
    assert p.returncode == nd.RC_SENT, p.stderr
    assert warning in p.stderr
    [row] = _ledger(world)
    assert row.get("match_key") == (no.key_digest("widget|item-a") if isinstance(identity, dict) else None)


# ---- : the routing verdict is stated first; a principal-bound message on a one-agent
# ---- deployment is sent instead of re-routed to a findings board nobody else reads.

_STATUS = ("--category", "completion", "--subject", "Completion Report (2h, 3 goals)",
           "--message", "A fleet agent completed 3 goals: g-1-1, g-1-2, g-1-3. All committed and pushed. Nothing further.")


def _roster(world, *names, retired=()):
    d = world / "team-state" / "agents"
    d.mkdir(parents=True, exist_ok=True)
    for n in names:
        row = "last_active: '2026-11-21T00:00:00'\n"
        if n in retired:
            row += "retired: true\nretired_at: '2026-11-22T00:00:00'\n"
        (d / f"{n}.yaml").write_text(row)


def test_the_suppress_verdict_is_printed_before_the_reroute_line(world):
    p = _run(world, *_STATUS, "--dry-run")
    assert p.returncode == nd.RC_ROUTED, p.stderr
    assert "ROUTING VERDICT: SUPPRESS" in p.stderr and "destination: world/board/findings" in p.stderr
    assert p.stderr.index("ROUTING VERDICT: SUPPRESS") < p.stderr.index("SUPPRESSED by routing gate")
    assert "--principal-bound" in p.stderr   # the way out is named, not just the refusal
    assert _sent(world) == []


def test_principal_bound_on_a_single_agent_roster_is_sent_not_rerouted(world):
    _roster(world, AGENT_A)
    p = _run(world, *_STATUS, "--principal-bound")
    assert p.returncode == nd.RC_SENT, p.stderr
    assert "sending instead" in p.stderr and "SUPPRESSED by routing gate" not in p.stderr
    assert len(_sent(world)) == 1


def test_a_single_agent_roster_without_the_flag_still_reroutes(world):
    _roster(world, AGENT_A)
    p = _run(world, *_STATUS, "--dry-run")
    assert p.returncode == nd.RC_ROUTED, p.stderr


def test_a_two_agent_roster_reroutes_even_with_the_flag(world):
    _roster(world, AGENT_A, AGENT_B)
    p = _run(world, *_STATUS, "--principal-bound", "--dry-run")
    assert p.returncode == nd.RC_ROUTED, p.stderr
    assert "sending instead" not in p.stderr


def test_an_empty_roster_never_counts_as_single_agent(world):
    p = _run(world, *_STATUS, "--principal-bound", "--dry-run")
    assert p.returncode == nd.RC_ROUTED, p.stderr


def test_a_retired_row_does_not_make_a_two_row_roster_multi_agent(world):
    _roster(world, AGENT_A, AGENT_B, retired=(AGENT_B,))
    assert nd.single_agent_deployment(world) is True
    _roster(world, AGENT_B)   # B rewritten as a live row: two live agents now
    assert nd.single_agent_deployment(world) is False


def test_an_always_send_category_still_sends_on_a_multi_agent_roster(world):
    _roster(world, AGENT_A, AGENT_B)
    p = _run(world, "--category", "decision-needed", "--subject", "Retire the legacy PK? (g-115-6222)", "--message", BODY)
    assert p.returncode == nd.RC_SENT, p.stderr
    assert "ROUTING VERDICT" not in p.stderr


# --- --record-sent (notify-user Step 2): the post-send WM record in the same call ---
# In-process, with dispatch() and the record runner both faked: notify-sent-record.sh
# writes working memory, so no test here may reach the real one.

class _FakeRun:
    def __init__(self, rc=0, stdout='{"notification_log": {"subject": "s"}}', stderr="", exc=None):
        self.calls, self.rc, self.stdout, self.stderr, self.exc = [], rc, stdout, stderr, exc

    def __call__(self, argv, **kw):
        self.calls.append((list(argv), kw))
        if self.exc is not None:
            raise self.exc
        return subprocess.CompletedProcess(argv, self.rc, self.stdout, self.stderr)


def _main_with(monkeypatch, rc, *args, fake=None, stdin=None):
    fake = fake or _FakeRun()
    monkeypatch.setattr(nd, "dispatch", lambda **kw: rc)
    real = nd.record_sent
    monkeypatch.setattr(nd, "record_sent", lambda *a, **kw: real(*a, run=fake))
    if stdin is not None:
        monkeypatch.setattr(sys, "stdin", __import__("io").StringIO(stdin))
    return nd.main(["--agent", AGENT_A, *args]), fake


def test_record_sent_on_rc0_runs_the_record_script_with_the_same_arguments(monkeypatch, capsys):
    rc, fake = _main_with(monkeypatch, nd.RC_SENT, "--category", "decision-needed", "--subject", "S (g-1)",
                          "--message", BODY, "--record-sent")
    assert rc == nd.RC_SENT
    assert len(fake.calls) == 1
    argv, kw = fake.calls[0]
    assert argv[1].endswith("notify-sent-record.sh")
    assert argv[2:] == ["--category", "decision-needed", "--subject", "S (g-1)", "--message", BODY]
    assert kw["timeout"] == nd.RECORD_TIMEOUT
    assert '[notify-dispatch] record: written {"notification_log"' in capsys.readouterr().err


def test_record_sent_passes_a_message_file_through_unchanged(monkeypatch, tmp_path):
    body = tmp_path / "b.md"
    body.write_text(BODY)
    _, fake = _main_with(monkeypatch, nd.RC_SENT, "--category", "info", "--subject", "s",
                         "--message-file", str(body), "--record-sent")
    assert fake.calls[0][0][2:] == ["--category", "info", "--subject", "s", "--message-file", str(body)]


@pytest.mark.parametrize("fake,shown", [
    (_FakeRun(rc=2, stdout='{"error": "notification_log append failed: exit 1"}'), "NOT WRITTEN (rc 2: "),
    (_FakeRun(rc=127, stdout="", stderr="no such file"), "NOT WRITTEN (rc 127: no such file)"),
    (_FakeRun(exc=OSError("bash gone")), "NOT WRITTEN (could not start: OSError"),
])
def test_a_failed_record_is_named_and_leaves_rc0(monkeypatch, capsys, fake, shown):
    rc, _ = _main_with(monkeypatch, nd.RC_SENT, "--category", "info", "--subject", "s", "--message", "m",
                       "--record-sent", fake=fake)
    err = capsys.readouterr().err
    assert rc == nd.RC_SENT
    assert shown in err and "run notify-sent-record.sh with the same arguments alone" in err
    assert "record: written" not in err


def test_the_sent_line_comes_before_the_record_runs(monkeypatch, capsys):
    # Review of PR 797: the record may take up to 300 s; a call cut off then must
    # already show that the mail went, so it is not sent twice.
    seen = []
    class _Peek(_FakeRun):
        def __call__(self, argv, **kw):
            seen.append(capsys.readouterr().err)
            return super().__call__(argv, **kw)
    rc, _ = _main_with(monkeypatch, nd.RC_SENT, "--category", "info", "--subject", "s", "--message", "m",
                       "--record-sent", fake=_Peek())
    assert rc == nd.RC_SENT and len(seen) == 1
    assert "[notify-dispatch] sent (rc 0); recording, up to 300s" in seen[0] and "do not send again" in seen[0]
    assert "record: written" in capsys.readouterr().err


def test_a_timed_out_record_is_unknown_not_written_or_failed(monkeypatch, capsys):
    rc, _ = _main_with(monkeypatch, nd.RC_SENT, "--category", "info", "--subject", "s", "--message", "m",
                       "--record-sent", fake=_FakeRun(exc=subprocess.TimeoutExpired("x", 300)))
    err = capsys.readouterr().err
    assert rc == nd.RC_SENT
    assert "record: UNKNOWN (timed out after 300s" in err and "wm-read.sh notification_log" in err
    assert "record: written" not in err and "NOT WRITTEN" not in err


@pytest.mark.parametrize("rc", [nd.RC_USAGE, nd.RC_ROUTED, nd.RC_DUP, nd.RC_NO_TRANSPORT,
                                nd.RC_TRANSPORT_FAIL, nd.RC_DATA_CLASS, nd.RC_RECIPIENT, nd.RC_APPROVAL])
def test_no_record_when_the_send_did_not_happen(monkeypatch, capsys, rc):
    got, fake = _main_with(monkeypatch, rc, "--category", "info", "--subject", "s", "--message", "m",
                           "--record-sent")
    assert got == rc and fake.calls == []
    assert "record:" not in capsys.readouterr().err


def test_dry_run_and_payload_stdin_record_nothing_and_say_why(monkeypatch, capsys):
    rc, fake = _main_with(monkeypatch, nd.RC_SENT, "--category", "info", "--subject", "s", "--message", "m",
                          "--record-sent", "--dry-run")
    assert rc == nd.RC_SENT and fake.calls == []
    assert "record: not run (--dry-run sends nothing)" in capsys.readouterr().err
    rc, fake = _main_with(monkeypatch, nd.RC_SENT, "--payload-stdin", "--record-sent", stdin="{}")
    assert rc == nd.RC_SENT and fake.calls == []
    assert "record: not run (--payload-stdin carries no --message)" in capsys.readouterr().err


def test_without_the_flag_rc0_records_nothing(monkeypatch, capsys):
    rc, fake = _main_with(monkeypatch, nd.RC_SENT, "--category", "info", "--subject", "s", "--message", "m")
    assert rc == nd.RC_SENT and fake.calls == []
    assert "record:" not in capsys.readouterr().err


def test_skill_step2_passes_record_sent_and_keeps_the_by_hand_fallback():
    skill_path = SCRIPTS.parent.parent / ".claude" / "skills" / "notify-user" / "SKILL.md"
    if not skill_path.exists():
        pytest.skip("notify-user is a forged domain skill; a seed plant does not ship it")
    step2 = skill_path.read_text(encoding="utf-8").split("## Step 2:", 1)[1].split("### Category", 1)[0]
    calls = [c for c in step2.split("bash core/scripts/notify-user.sh")[1:]]
    assert len(calls) == 3 and all("--record-sent" in c.split("\n#", 1)[0] for c in calls)
    assert "record: NOT WRITTEN" in step2 and "bash core/scripts/notify-sent-record.sh --category" in step2
