"""fresh-eyes-program-prepass.py: `no_change` only when every check is quiet."""
import importlib.util
from pathlib import Path

_P = Path(__file__).resolve().parents[1] / "fresh-eyes-program-prepass.py"
_spec = importlib.util.spec_from_file_location("fepp", _P)
fepp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fepp)


def test_selftest_cases():
    assert fepp.selftest() == 0


def test_empty_inputs_are_review_not_no_change():
    r = fepp.decide({})
    assert r["verdict"] == "review"
    assert "signals" not in r
    assert len(r["reasons"]) >= 4


def test_directive_on_program_day_is_quiet_and_envelope_has_no_judgments():
    quiet = {"today": "2026-12-18", "program_last_updated": "2026-12-01",
             "strategic_focus": {"set_at": "2026-12-01T23:00:00"},
             "board_signals": 0, "pq_signals": 0,
             "last_full_review": "2026-11-18T00:00:00"}
    r = fepp.decide(quiet)
    assert r["verdict"] == "no_change"
    assert set(r["signals"]) == {"self_evolution_signals_count", "confirming_signal_count",
                                 "self_last_updated_days", "explicit_user_directive"}


# --- --drift-posts (Phase 2.6b) ----------------------------------------------
import json  # noqa: E402
import subprocess  # noqa: E402

import pytest  # noqa: E402

_ROOT = _P.parents[2]
_SKILL = _ROOT / ".claude" / "skills" / "fresh-eyes-program" / "SKILL.md"
_WHY = _ROOT / "core" / "config" / "rationale" / "fresh-eyes-review-signal-history.md"

GATE = {"id": "m1", "tags": ["self-drift-gate"], "text": "alpha drifts"}
ALIGN = {"id": "m2", "tags": ["program-alignment", "x"], "text": "portfolio"}
PLAIN = {"id": "m3", "tags": ["infra"], "text": "untagged for drift"}
NOTAGS = {"id": "m4", "text": "no tags key"}


def _jsonl(*rows):
    return "".join(json.dumps(r) + "\n" for r in rows)


class Board:
    """Stub runner: answers board-read.sh per channel and records each argv."""

    def __init__(self, **by_channel):
        self.by_channel, self.calls = by_channel, []

    def __call__(self, cmd):
        self.calls.append(list(cmd))
        val = self.by_channel[cmd[cmd.index("--channel") + 1]]
        if isinstance(val, BaseException):
            raise val
        return val


def test_kept_posts_and_counts_per_channel_untagged_dropped():
    run = Board(coordination=_jsonl(GATE, PLAIN), findings=_jsonl(ALIGN, NOTAGS, PLAIN))
    lines = fepp.drift_posts(run)
    assert lines == [
        "== coordination: kept 1 of 2 unread posts (60d) ==",
        json.dumps(GATE),
        "== findings: kept 1 of 3 unread posts (60d) ==",
        json.dumps(ALIGN),
        "board_signals: 2 (of 5 unread posts scanned)",
    ]


def test_reads_are_the_skills_two_calls():
    run = Board(coordination="", findings="")
    fepp.drift_posts(run)
    tails = [c[c.index("--channel"):] for c in run.calls]
    assert tails == [["--channel", ch, "--since", "60d", "--unread-only", "--json"]
                     for ch in ("coordination", "findings")]
    assert all(c[c.index("--channel") - 1].endswith("board-read.sh") for c in run.calls)


def test_clean_zero_says_no_drift_posts_and_how_many_were_scanned():
    assert fepp.drift_posts(Board(coordination=_jsonl(PLAIN), findings="[]"))[-1] == \
        "board_signals: 0 -- no drift posts in 1 unread posts scanned"
    assert fepp.drift_posts(Board(coordination="", findings=""))[-1] == \
        "board_signals: 0 -- no drift posts in 0 unread posts scanned"
    # A channel without a post answers with one sentence, not JSON: that is a clean read.
    assert fepp.drift_posts(Board(coordination=_jsonl(PLAIN),
                                  findings="Channel 'findings' is empty or does not exist."))[-1] == \
        "board_signals: 0 -- no drift posts in 1 unread posts scanned"


@pytest.mark.parametrize("bad, why", [
    (None, "board-read.sh exited non-zero"),
    ("not json at all\n", "1 line(s) not a JSON object"),
    (_jsonl(ALIGN) + "{truncated\n", "1 line(s) not a JSON object"),
    ("[1, 2]", "2 line(s) not a JSON object"),
    (subprocess.TimeoutExpired("board-read.sh", 300), "timed out after 300s"),
    (OSError("no bash"), "OSError: no bash"),
])
def test_a_channel_not_read_is_named_and_the_total_is_unknown(bad, why):
    lines = fepp.drift_posts(Board(coordination=_jsonl(GATE), findings=bad))
    assert lines == [
        "== coordination: kept 1 of 1 unread posts (60d) ==",
        json.dumps(GATE),
        "drift-posts: not read (findings: {})".format(why),
        "board_signals: unknown (findings not read)",
    ]
    assert not any("no drift posts" in line for line in lines)


def test_both_channels_unread():
    lines = fepp.drift_posts(Board(coordination=None, findings=None))
    assert lines[-1] == "board_signals: unknown (coordination and findings not read)"
    assert not any(line.startswith("==") for line in lines)


def _quiet_gather(monkeypatch, board):
    """gather() with every read stubbed: board-read by channel, nothing live."""
    def run(cmd):
        name = next(Path(a).name for a in cmd if str(a).endswith(".sh"))
        if name == "board-read.sh":
            return board(cmd)
        return {"world-cat.sh": "---\nlast_updated: 2026-12-01\n---\n",
                "team-state-read.sh": '{"set_at": null}',
                "pending-questions-read.sh": "[]"}[name]

    def no_fecc(*a, **k):
        raise RuntimeError("no live board in tests")

    monkeypatch.setattr(fepp, "_run", run)
    monkeypatch.setattr(fepp.importlib.util, "spec_from_file_location", no_fecc)
    return fepp.gather()


def test_gather_counts_what_the_flag_keeps(monkeypatch):
    board = Board(coordination=_jsonl(GATE, PLAIN), findings=_jsonl(ALIGN, NOTAGS))
    inp = _quiet_gather(monkeypatch, board)
    assert inp["board_signals"] == 2
    assert fepp.drift_posts(board)[-1].startswith("board_signals: 2 ")


def test_gather_unreadable_handling_is_unchanged(monkeypatch):
    """A failed read is None (review); an unparseable line still counts as today."""
    assert _quiet_gather(monkeypatch, Board(coordination=_jsonl(GATE), findings=None))[
        "board_signals"] is None
    assert _quiet_gather(monkeypatch, Board(coordination=_jsonl(GATE) + "junk\n",
                                            findings=""))["board_signals"] == 1


def test_default_output_is_unchanged_and_the_flag_is_its_own_mode(monkeypatch, capsys):
    monkeypatch.setattr(fepp, "gather", lambda: {})
    monkeypatch.setattr(fepp, "drift_posts", lambda run=None: pytest.fail("flag not given"))
    monkeypatch.setattr(fepp.sys, "argv", ["prepass"])
    assert fepp.main() == 0
    assert capsys.readouterr().out.startswith("PREPASS: review -- ")
    monkeypatch.setattr(fepp, "drift_posts", lambda run=None: ["board_signals: 0 -- x"])
    monkeypatch.setattr(fepp, "gather", lambda: pytest.fail("verdict not wanted"))
    monkeypatch.setattr(fepp.sys, "argv", ["prepass", "--drift-posts"])
    assert fepp.main() == 0
    assert capsys.readouterr().out == "board_signals: 0 -- x\n"
    monkeypatch.setattr(fepp.sys, "argv", ["prepass", "--drift-posts", "--json"])
    with pytest.raises(SystemExit) as e:
        fepp.main()
    assert e.value.code == 2


def test_skill_2_6b_calls_the_flag_keeps_the_fallback_and_one_tag_home():
    text = _SKILL.read_text(encoding="utf-8")
    step = text[text.index("# 2.6b "):text.index("# 2.7 ")]
    flag = step.index("Bash: bash core/scripts/fresh-eyes-program-prepass.sh --drift-posts")
    for ch in ("coordination", "findings"):
        assert step.index("Bash: board-read.sh --channel {} --since 60d --unread-only --json"
                          .format(ch)) > flag
    assert "not read" in step and "DRIFT_TAGS" in step
    for tag in fepp.DRIFT_TAGS - {"self-drift-gate", "program-alignment"}:
        assert "'{}'".format(tag) not in step, tag  # the set literal lives in the script only
    assert "SCOPE (diverges deliberately from guard-493" in step
    assert "§ fresh-eyes-program 2.6b" in step
    why = _WHY.read_text(encoding="utf-8")
    assert "## fresh-eyes-program 2.6b" in why
    assert "# CHANNEL + TAGS CORRECTED 2026-07-30 (g-001-268). The prior form read" in why
