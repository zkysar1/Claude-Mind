"""A directive reaches an ALL-BLOCKED agent ().

Measured 2026-09-03 on a single-agent deployment: a user scope directive posted with
--type directive sat unacknowledged and unmarked for four hours because
aspirations-select returned at its all_blocked branch BEFORE Phase 2.07 (the only
scan/ack site), and the all-blocked handler's B0 read only escalation and
review-request posts, so the generator never saw it. These tests pin the three
surfaces: the all_blocked branch acks before it returns, the handler carries active
directives from B0 through B1 into B2 as generation scope, and the convention
documents the form (and that target:<agent-name> matches nothing).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "core/scripts"))
from gates import origin_signal  # noqa: E402

SELECT = REPO / ".claude/skills/aspirations-select/SKILL.md"
ALL_BLOCKED = REPO / ".claude/skills/aspirations-all-blocked/SKILL.md"
COORD = REPO / "core/config/conventions/coordination.md"

# Both reads and the ack loop live in core/scripts/directive-scan.py (research item 16); the
# skills call it. --unhandled-only, not --unread-only (): the ACK read must filter on the
# HANDLED receipt, because --mark-read alone only records that a directive was SHOWN, and a
# shown-but-unacked directive must come back. test_directive_scan.py pins the exact argv.
SCAN = REPO / "core/scripts/directive-scan.py"
# 96h, NOT 24h (). A directive declares its own lifetime in an `expires:` tag
# (observed to 72h), so an honor read bounded at 24h goes blind for most of that life while
# reporting a clean empty set. The ACK read stays at 24h on purpose — it asks "have I
# answered this?", and widening it re-acks old directives (the 5x-spam  fixed). The
# asymmetry is the contract; test_honor_and_ack_windows_stay_asymmetric pins it.
HONOR_READ = "board-read.sh --channel coordination --type directive --since 96h --json"
ALL_BLOCKED_RETURN = 'RETURN (goal = None, selection_reason = "all_blocked", selection_context = parsed_output)'
# The ack is core/scripts/board-ack-directive.sh, never a typed post (), run per directive by
# directive-scan.sh ack. test_board_ack_directive.py pins both.
ACK_CALL = "bash core/scripts/directive-scan.sh ack"
# Phase 2.07 runs both reads in one call (research item 401); the reads stay two, with their own
# scopes and windows, inside directive-scan.py (test_directive_scan.py pins the ack --honor halves).
HONOR_CALL = "bash core/scripts/directive-scan.sh ack --honor"


def test_select_acks_and_hands_off_directives_before_the_all_blocked_return():
    text = SELECT.read_text(encoding="utf-8")
    ret = text.index(ALL_BLOCKED_RETURN)
    branch = text[text.index('"all_blocked": true'):ret]
    assert ACK_CALL in branch, "the all_blocked branch must run the dedup ACK, through the same script as Phase 2.07"
    assert "parsed_output.active_directives = " + HONOR_READ in branch, \
        "the active set must be handed to the all-blocked handler on selection_context"


def test_phase_2_07_still_carries_both_reads_with_different_scopes():
    text = SELECT.read_text(encoding="utf-8")
    p207 = text[text.index("### Phase 2.07"):]
    assert ACK_CALL in p207                                   # ACK: dedup read, receipts
    assert HONOR_CALL in p207                                 # HONOR: the wider, unmarked read, same call
    assert "g-115-2990" in p207


def test_honor_and_ack_windows_stay_asymmetric():
    """The HONOR read must outlive 24h; the ACK read must not ().

    Both reads sat at --since 24h, so the honor set went empty for most of each
    directive's declared ~72h life while the ack read was correct at 24h. Widening
    BOTH re-introduces the 5x re-ack spam; widening the honor read WITHOUT the
    expiry filter re-admits stale directives (measured 2026-09-21: of 10 directives
    visible only at 96h, SIX had already expired). So this pins three things
    together — they are one change and must not drift apart.
    """
    for path in (SELECT, ALL_BLOCKED):
        text = path.read_text(encoding="utf-8")
        assert "--type directive --since 24h --json" not in text, (
            f"{path.name}: an honor/active directive read is still bounded at 24h — "
            "it cannot see a directive its writer declared live for longer"
        )
        # The ACK read keeps its 24h bound; widening it is the regression  fixed.
        assert ACK_CALL in text, f"{path.name}: the ACK must go through directive-scan.sh ack"
    scan = SCAN.read_text(encoding="utf-8")
    assert 'ACK_WINDOW = "24h"' in scan and 'HONOR_WINDOW = "96h"' in scan, \
        "directive-scan.py must keep the ACK read at 24h and the HONOR read at 96h"
    # The window is only half the fix: something must drop the already-expired.
    all_blocked = ALL_BLOCKED.read_text(encoding="utf-8")
    assert "not past(d.tags expires:)" in all_blocked, \
        "the all-blocked handler must still drop past-expiry directives"
    select = SELECT.read_text(encoding="utf-8")
    assert "expires:" in select[select.index("### Phase 2.07"):], \
        "the Phase 2.07 honor read must state the expiry filter alongside its wider window"
    assert "directive-honor-read-window" in select, \
        "Phase 2.07 must cite the rationale explaining why the two windows differ"


def test_all_blocked_handler_reads_directives_as_generation_scope():
    text = ALL_BLOCKED.read_text(encoding="utf-8")
    b0 = text[text.index("## Step B0"):text.index("## Step B1")]
    # The handler acks too (dedup read, same shape) — a digest may route all_blocked here
    # without paging aspirations-select, and the sender must still be answered.
    assert ACK_CALL in b0
    assert "selection_context.active_directives or " + HONOR_READ in b0
    assert '"directive_type:veto" not in d.tags' in b0
    b1 = text[text.index("## Step B1"):text.index("## Step B2")]
    ctx = b1[b1.index("constraint_context = {"):]
    assert "directives: [{id: d.id, author: d.author, text: d.text, tags: d.tags} for d in active_directives]" in ctx
    b2 = text[text.index("## Step B2"):]
    after_invoke = b2[b2.index("invoke /create-aspiration from-self --plan with: constraint_context"):]
    assert "origin_signal board_post:<msg-id>" in after_invoke
    assert "not supply evidence" in after_invoke   # scope never relaxes the supply gate


def test_the_origin_gate_takes_each_label_the_texts_teach_for_a_directive():
    """Until 2026-12-27 both taught "user_directive:<msg-id>", which that gate refuses."""
    for path in (ALL_BLOCKED, COORD):
        taught = re.findall(r"origin_signal (\w+:)<msg-id>", path.read_text(encoding="utf-8"))
        assert taught, f"{path.name} names no label for a goal filed under a directive"
        for head in taught:
            assert origin_signal.is_valid(head + "msg-20260903-120000-alpha-1"), (path.name, head)
    assert not origin_signal.is_valid("user_directive:msg-20260903-120000-alpha-1")   # the control


def test_coordination_convention_documents_the_generation_scope_form():
    text = COORD.read_text(encoding="utf-8")
    assert "generation_scope" in text
    assert "`target:<agent-name>` matches NOTHING" in text
    assert "all_blocked early-return branch runs the same ACK read" in text
    assert "### Generation-scope directives" in text
