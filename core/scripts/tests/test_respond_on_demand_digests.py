"""respond Steps 5.0a and 7.5f load their bodies on demand, and so do its rare branches.

5.0a's steps 0-4 (the self-escalation register, relay and hold) and 7.5f's steps 2-6
(the review-finding writes) moved word for word into two digests under core/config/.
The skill keeps what decides whether each body is needed: the four escalation kinds,
the SKIP line, the guard-33 anti-pattern comment and invariant, and 7.5f's detection
signals. Step 3c's welcome, the stale user-gate clear, the persona reference and the
queue format moved word for word into a third digest, and the Ownership Boundaries and
Tuning notes into core/config/rationale/respond.md; the skill keeps each trigger line.
Step 5's Fresh-eyes reply and Skill creation request Action cells moved word for word into
the reference digest; each row keeps its trigger and a pointer cell with its key calls.
Step 4.5's steps 3-5 (the debt filing) and Sub-step 7.5e's steps 2-3 (the surprise scoring)
moved word for word into the reference digest too; each step keeps the gate that skips the
rest and a pointer that names the call. Step 6 item 1's sub-steps a to f (the user-correction
branch) and Step 4b's fresh-eyes surfacing body moved word for word into the reference digest
as well; the skill keeps the correction test, the Fresh-Eyes Review Surfacing heading and its
`fresh_eyes` test, each with a pointer. These tests read the checked-in text only.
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


def test_rare_step_5_rows_keep_a_pointer_and_move_their_body():
    skill, ref = _read(SKILL), _read(REF)
    table = _section(skill, "| Directive Type | Example | Action |", "### Processing Rules")
    rows = {r.split(" | ")[0]: r for r in table.splitlines() if r.startswith("| ")}
    fe, sc = rows["| Fresh-eyes reply"], rows["| Skill creation request"]
    assert "Read `core/config/respond-reference-digest.md` § Fresh-eyes reply (Step 5)" in fe
    assert "`pending-questions-close.sh`, never hand-edited" in fe
    assert "Read `core/config/respond-reference-digest.md` § Skill creation request (Step 5)" in sc
    for lit in ('{"find":"<description>"}', "skill-gap-record.sh", "g-115-3131", 'skill: "/forge-skill"'):
        assert lit in sc, lit
    assert table.index("| Skill creation request |") < table.index("| Idea/suggestion |")
    for head in ("## Fresh-eyes reply (Step 5)", "## Skill creation request (Step 5)"):
        assert head in ref, head
    for lit in ("correction-applied", "fresh_eyes_reply", 'args: "list"', "I'll queue a skill forge"):
        assert lit in ref and lit not in skill, lit


def test_step_4_5_and_7_5e_keep_their_gate_and_move_their_tail():
    skill, ref = _read(SKILL), _read(REF)
    s45 = _section(skill, "## Step 4.5: Tier-Escalation Encoding Debt (E1)", "## Step 4b")
    assert 'IF Step 1\'s Mode == "reader": SKIP entire Step 4.5' in s45
    assert 'IF tier_used == "tier-1": SKIP rest of Step 4.5 (common path' in s45
    assert "Otherwise Read `core/config/respond-reference-digest.md` § Step 4.5 steps 3-5" in s45
    assert "`tier-escalation-debt.sh` call" in s45
    s75e = _section(skill, "### Sub-step 7.5e", "### Sub-step 7.5f")
    assert "IF no contradiction noticed: SKIP rest of Sub-step 7.5e." in s75e
    assert "Otherwise Read `core/config/respond-reference-digest.md` § Sub-step 7.5e steps 2-3" in s75e
    assert "(fail-open)" in s75e
    r45 = _section(ref, "## Step 4.5 steps 3-5", "## Stale user-gate clear")
    assert 'Bash: tier-escalation-debt.sh --tier {tier_used} --topic "<topic>"' in r45
    r75e = ref[ref.index("## Sub-step 7.5e steps 2-3"):]
    assert "| Bash: bash core/scripts/tool-result-surprise.sh" in r75e
    assert "Fail-open: append errors log to execution-diary" in r75e
    for lit in ("Identify the topic", "--e12: Tier-1", "empty_with_populated_siblings",
                "tree-find-node.sh", "Priority otherwise: tier-2 MEDIUM", "INSIGHT rb entry",
                "port/URL 8", "replay_priority high_surprise", "Fail-open: append errors"):
        assert lit in ref and lit not in skill, lit


def test_step_6_1_keeps_its_test_and_moves_a_to_f():
    skill, ref = _read(SKILL), _read(REF)
    s6 = _section(skill, "## Step 6: Knowledge Freshness Check", "\n2. If the user provided new information")
    flat = " ".join(s6.split())
    assert ("1. If the user provided a correction (e.g., \"that's not how X works\", fixing a "
            "misconception, providing updated information):") in flat
    assert "Read `core/config/respond-reference-digest.md` § Step 6.1 and run its a to f" in flat
    for lit in ("**Broad re-retrieve (G12 / R15)**", "experience-record.sh --type user_correction",
                "experience-add.sh"):
        assert lit in s6, lit
    r61 = _section(ref, "## Step 6.1: user correction (a to f)", "## Sub-step 7.5e steps 2-3")
    for n in ("a.", "a'.", "b.", "c.", "d.", "e.", "e'.", "f."):
        assert f"\n   {n} " in r61, n
    for lit in ('Bash: retrieve.sh --category "{correction topic}" --depth deep',
                "Fail-open: retrieve.sh error → empty reconciliation_candidates",
                "d. Set last_update_trigger: {type: \"user-correction\", session: N}",
                "reasoning-bank-update-field.sh <id> status retired",
                "guardrails-update-field.sh <id> status retired",
                "pattern-signatures-set-status.sh <id> retired",
                "bash core/scripts/experience-record.sh --type user_correction --slug",
                "--anchor user-statement --anchor prior-belief --body-file - <<'EXP'"):
        assert lit in r61, lit
    for lit in ("reconciliation_candidates", "RETIRED via user-correction",
                "KNOWLEDGE UPDATE (user correction)", "reasoning-bank-update-field.sh",
                "pattern-signatures-set-status.sh", "## prior-belief"):
        assert lit in ref and lit not in skill, lit


def test_step_4b_fresh_eyes_keeps_its_test_and_moves_its_body():
    skill, ref = _read(SKILL), _read(REF)
    s = _section(skill, "### Fresh-Eyes Review Surfacing (check second", "### Pending Questions")
    flat = " ".join(s.split())
    assert "IF `fresh_eyes` is non-empty" in flat
    assert ("Read `core/config/respond-reference-digest.md` § Fresh-eyes review surfacing "
            "and surface it once per conversation.") in flat
    r = _section(ref, "## Fresh-eyes review surfacing (Step 4b)", "## Persona Configuration Reference")
    assert "IF `fresh_eyes` is non-empty (use its first entry's `id` as {pq.id}):" in r
    for lit in ("I have a periodic fresh-eyes check waiting for you (id {pq.id})",
                "agents/<agent>/reports/{pq.id}.md",
                "The fresh-eyes cadence gate fires every 25 completed goals"):
        assert lit in r and lit not in skill, lit
