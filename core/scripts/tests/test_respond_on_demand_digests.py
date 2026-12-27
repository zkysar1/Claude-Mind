"""respond Steps 5.0a and 7.5f load their bodies on demand, and so do its rare branches.

5.0a's steps 0-4 (the self-escalation register, relay and hold) and 7.5f's steps 2-6
(the review-finding writes) moved word for word into two digests under core/config/.
The skill keeps what decides whether each body is needed: the four escalation kinds,
the SKIP line, the guard-33 anti-pattern comment and invariant, and 7.5f's detection
signals. Step 3c's welcome, the stale user-gate clear, the persona reference and the
queue format moved word for word into a third digest, and the Ownership Boundaries and
Tuning notes into core/config/rationale/respond.md; the skill keeps each trigger line.
These tests read the checked-in text only.
"""
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SKILL = REPO / ".claude" / "skills" / "respond" / "SKILL.md"
ESC = REPO / "core" / "config" / "respond-self-escalation-digest.md"
REV = REPO / "core" / "config" / "respond-review-findings-digest.md"
REF = REPO / "core" / "config" / "respond-reference-digest.md"
WHY = REPO / "core" / "config" / "rationale" / "respond.md"


def _read(p):
    return p.read_text(encoding="utf-8")


def _section(text, start, end):
    return text[text.index(start):text.index(end)]


def test_the_digests_exist_and_name_their_caller():
    for p in (ESC, REV, REF):
        assert p.is_file(), p
        assert "`.claude/skills/respond/SKILL.md`" in _read(p)


def test_step_5_0a_keeps_the_recognition_and_points_at_the_digest():
    s = _section(_read(SKILL), "## Step 5.0a: Self-Escalation Chokepoint", "## Step 5.0b")
    for kind in ("curriculum-graduation", "capability-unlock", "scope-expansion", "**other**"):
        assert kind in s, kind
    assert "SKIP this step -> Step 5." in s
    assert "Do NOT write a bare pending-question" in s
    assert "do NOT perform the action now" in s
    assert "**guard-33 invariant (MUST NOT weaken):**" in s
    assert "act ONLY on `confirmed`" in s
    flat, esc = " ".join(s.split()), " ".join(_read(ESC).split())
    for words in ("IF the directive/decision is NOT a self-escalation",
                  "the escalating action proceeds ONLY when its pending-escalation record reaches status",
                  "A pending-questions-only authorization NEVER suffices.",
                  "Do NOT perform the escalating action this turn",
                  "48h of silence is a DENY",
                  "If that file cannot be read, do NOT self-authorize"):
        assert words in flat, words
    for words in ("does NOT exist, guard-33 still holds --- do NOT self-authorize.",
                  "Do NOT perform the escalating action this turn. It stays pending until the user replies.",
                  "(fail-closed DENY --- absence of approval is not approval"):
        assert words in esc, words
    gate = s[s.index("IF it IS a self-escalation:"):]
    assert "Read `core/config/respond-self-escalation-digest.md` and run its steps 0-4" in gate


def test_sub_step_7_5f_keeps_detection_and_points_at_the_digest():
    s = _section(_read(SKILL), "### Sub-step 7.5f", "## Step 7.6")
    assert 'SKIP if: mode == "reader"' in s
    assert "IF NO signal matches: SKIP rest of Sub-step 7.5f." in s
    assert "Any signal matched: Read `core/config/respond-review-findings-digest.md`" in s
    assert "run its steps 2-6." in s


def test_moved_calls_live_in_the_digests_not_the_skill():
    skill, esc, rev = _read(SKILL), _read(ESC), _read(REV)
    for lit in ("self-escalation-register.sh", "body_correlation_line", "outbound_subject"):
        assert lit in esc and lit not in skill, lit
    for lit in ("lesson-dedup-probe.sh", "reasoning-bank-add.sh", "guardrails-increment.sh",
                '"source_goal": "respond-step-7.5f"', "Step 7.5f review-findings"):
        assert lit in rev and lit not in skill, lit
    for n in ("0.", "1.", "2.", "3.", "4."):
        assert f"\n    {n} " in esc, n
    for n in ("2.", "3.", "4.", "5.", "6."):
        assert f"\n{n} " in rev, n


def test_rare_branches_keep_their_trigger_and_move_their_body():
    skill, ref, why = _read(SKILL), _read(REF), _read(WHY)
    s3c = _section(skill, "## Step 3c: UNINITIALIZED State Response", "## Step 4:")
    assert "Read `core/config/respond-reference-digest.md` § Step 3c and follow it" in s3c
    pq = _section(skill, "### Pending Questions", "### User Goal Reminders")
    flat = " ".join(pq.split())
    assert ("If the answered question gated a parked goal (its `participants` still hold `user`), "
            "Read `core/config/respond-reference-digest.md` § Stale user-gate clear") in flat
    assert "drop `user` only on an unambiguous go-ahead" in flat
    assert "§ Pending Questions Queue Format" in flat
    assert ("Update persona settings in `agents/<agent>/profile.yaml` (fields and values: "
            "`core/config/respond-reference-digest.md` § Persona Configuration Reference)") in skill
    for head in ("## Step 3c: UNINITIALIZED State Response", "## Stale user-gate clear",
                 "## Persona Configuration Reference", "## Pending Questions Queue Format"):
        assert head in ref, head
    for lit in ("Warm welcome", "Type `/start` to get going!", "rb-2516", "g-309-18",
                "participants '[\"agent\"]'", "Tone options", "Verbosity options",
                "pending-questions.yaml` (legacy"):
        assert lit in ref and lit not in skill, lit
    for head in ("## Persona Configuration Reference", "## Pending Questions Queue Format",
                 "### Ownership Boundaries", "### Tuning"):
        assert head not in skill, head
    for lit in ("### Ownership Boundaries", "No overlap: if Step 6 already handled", "### Tuning",
                "premature config", "assistant_cadence"):
        assert lit in why and lit not in skill, lit
