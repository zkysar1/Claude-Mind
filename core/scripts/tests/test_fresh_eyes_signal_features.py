"""self-assess-and-decide.sh logs the fresh-eyes signal scores with the briefing they were read from (item 556).

The log is training data for a later small model: nothing reads it yet. What is pinned here:
  1. one row per helper call with --target (the Phase 5.5 calls), none without it (the program pre-pass)
  2. the briefing is the newest staged file matching the review's report_glob, written within 6 hours; the
     target's body is its sha, never its text, and a peer deployment's paragraph is its sha and length
  3. no briefing, a stale one, an unreadable one or an unreadable config is briefing null with a reason
  4. a rerun on unchanged inputs writes nothing; a changed envelope (seq 1) or a changed derived input is a row
  5. the prose is checked whole for key-shaped tokens, then capped at PROSE_CHARS
  6. the log never changes stdout or the exit code; a failed write is ONE stderr line
  7. the store is agents/<agent>/fresh-eyes-signal-features.jsonl, never written under pytest unless
     GATE_LOG_ALLOW_PYTEST is set or in a member's home, and registered where a new append-only agent-dir JSONL
     must be

Every run uses a tmp agent dir and a tmp world; no live agent dir is touched.
"""
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402
import _fresh_eyes_features as fef  # noqa: E402
import _judgment_log as jl  # noqa: E402
import claim_artifact_sweep as cas  # noqa: E402
import coordination_merge as cm  # noqa: E402
import jsonl_hygiene as jh  # noqa: E402

NAME = "fresh-eyes-signal-features.jsonl"
SCRIPT = SCRIPTS / "self-assess-and-decide.sh"
QUIET = {"signal_actionable_score": 0.1, "portfolio_drift_score": 0.1, "self_evolution_signals_count": 0,
         "confirming_signal_fraction": 0.0, "explicit_user_directive": False}
LATER = {**QUIET, "signal_actionable_score": 0.5}
DERIVED = {"evo_count": 0, "confirming_count": 0, "effective_evo_count": 0, "stale_days": 3, "age_source": "file"}
OUT = {"decision": "no_change", "program": {"verdict": "hold"}}


def sha16(text):
    return hashlib.sha256(text if isinstance(text, bytes) else text.encode("utf-8")).hexdigest()[:16]


def self_md(days=3, body="I am alpha. My lane is the knowledge tree.\n"):
    return '---\nname: alpha\nlast_updated: "%s"\n---\n%s' % ((date.today() - timedelta(days=days)).isoformat(), body)


def rows_of(path):
    return [json.loads(ln) for ln in Path(path).read_text(encoding="utf-8").splitlines() if ln.strip()]


def compose(agent, prose, block="fresh_eyes_review", source=None, name=None):
    """A briefing staged by the real stage --compose, so the header the log matches is the one the skill writes."""
    spec = importlib.util.spec_from_file_location("fin_for_features", SCRIPTS / "fresh-eyes-finish.py")
    fin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fin)
    cfg = fin.load_block(block, SCRIPTS.parent / "config" / "aspirations.yaml")
    now = datetime.now()
    dest = agent / "temp" / (name or fin.briefing_name(cfg, now))
    dest.parent.mkdir(parents=True, exist_ok=True)
    scratch = agent / "temp" / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    p = scratch / "prose.md"
    p.write_bytes((prose).encode("utf-8"))
    code, msg = fin.compose(block, cfg, p, source or agent / "self.md", dest, now,
                            run=lambda argv, stdin=None: (1, "", ""))
    assert code == 0, msg
    return dest


PROSE = ("# Fresh-eyes review\n\nObservations:\n- 70% of recent goals in infrastructure.\n\n"
         "{{SELF_BODY}}\n\n## Portfolio assessment\n\nno_change: the portfolio holds.\n")


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A tmp agent dir with self.md, logging allowed, no member's home, a known environment id."""
    import _paths
    import body_manners
    agent = tmp_path / "agents" / "alpha"
    agent.mkdir(parents=True)
    (agent / "self.md").write_bytes((self_md()).encode("utf-8"))
    monkeypatch.setattr(_paths, "AGENT_DIR", agent)
    monkeypatch.setattr(_paths, "ENVIRONMENT_ID", "home-env", raising=False)
    monkeypatch.setattr(body_manners, "body_present", lambda *_a, **_k: False)
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    return agent


def log(agent, signals=QUIET, out=OUT, derived=DERIVED, review="fresh-eyes-review", target="self", tf=None):
    return fef.log(signals, out, review, target, str(tf if tf is not None else agent / "self.md"), derived)


# --- what is logged ------------------------------------------------------------------------------------------

def test_a_targeted_call_logs_its_scores_and_the_briefing_with_the_self_body_as_a_sha(home):
    staged = compose(home, PROSE)
    assert log(home, {**QUIET, "confirming_signal_count": 0}) is None
    [row] = rows_of((home / NAME))
    assert (row["agent"], row["review_type"], row["target"], row["decision"]) == (
        "alpha", "fresh-eyes-review", "self", "no_change")
    assert row["signals"] == {**QUIET, "confirming_signal_count": 0} and row["unknown_keys"] == []
    assert row["derived"] == DERIVED and row["program_verdict"] == "hold" and row["seq"] == 0
    b = row["briefing"]
    body = (home / "self.md").read_text(encoding="utf-8")
    assert (b["name"], b["sha"], b["bytes"]) == (staged.name, sha16(staged.read_bytes()), len(staged.read_bytes()))
    assert b["target_body"] == "fenced" and "[self.md body, sha %s]" % sha16(body) in b["prose"]
    assert "My lane is the knowledge tree" not in json.dumps(row) and row["target_sha"] == sha16(body)
    assert "70% of recent goals" in b["prose"] and b["prose_clipped"] is False and b["peer_withheld"] == []
    assert row["briefing_why"] is None and "withheld" not in row


def test_the_program_review_keeps_partner_alignment_and_reads_its_own_glob(home, tmp_path):
    world = tmp_path / "world"
    world.mkdir()
    (world / "program.md").write_bytes(("# Program\n\nShip the tree.\n").encode("utf-8"))
    compose(home, PROSE)                                     # a review briefing: not the program's
    staged = compose(home, PROSE.replace("{{SELF_BODY}}", "{{PROGRAM_BODY}}"), "fresh_eyes_program",
                     world / "program.md")
    signals = {**QUIET, "partner_alignment_score": 0.3}
    assert log(home, signals, review="fresh-eyes-program", target="program", tf=world / "program.md") is None
    [row] = rows_of((home / NAME))
    assert row["signals"]["partner_alignment_score"] == 0.3 and row["briefing"]["name"] == staged.name
    assert "Ship the tree" not in json.dumps(row) and "[program.md body, sha " in row["briefing"]["prose"]


def test_an_unknown_key_is_named_and_its_value_never_kept(home):
    compose(home, PROSE)
    assert log(home, {**QUIET, "note": "private words"}) is None
    [row] = rows_of((home / NAME))
    assert row["unknown_keys"] == ["note"] and "private words" not in json.dumps(row)


def test_a_self_body_written_out_by_hand_is_replaced_too(home):
    body = (home / "self.md").read_text(encoding="utf-8")
    (home / "temp").mkdir()
    (home / "temp" / "fresh-eyes-2026-12-26T10-00-00.md").write_bytes(("# Review\n\n" + body + "\nend\n").encode("utf-8"))
    assert log(home) is None
    b = rows_of((home / NAME))[0]["briefing"]
    assert b["target_body"] == "verbatim" and "My lane" not in b["prose"] and sha16(body) in b["prose"]


def test_an_unreadable_target_still_drops_the_composed_body(home):
    compose(home, PROSE)
    assert log(home, tf=home / "missing.md") is None
    [row] = rows_of((home / NAME))
    assert row["target_sha"] is None and row["briefing"]["target_body"] == "fenced"
    assert "My lane is the knowledge tree" not in json.dumps(row)


def test_a_peer_deployment_s_paragraph_keeps_only_its_sha_and_length(home):
    peer = "omni@peer-env posted: the release train slips a week."
    prose = PROSE.replace("Observations:\n", "Observations:\n\n%s\nMore of its words.\n\n"
                          "zeta@home-env agrees; see guard-2082@ayoai-mind and mail noreply@anthropic.com.\n\n" % peer)
    compose(home, prose)
    assert log(home) is None
    b = rows_of((home / NAME))[0]["briefing"]
    block = peer + "\nMore of its words."
    assert b["peer_withheld"] == [{"sha": sha16(block), "chars": len(block)}]
    assert "[peer text withheld, sha %s, %d chars]" % (sha16(block), len(block)) in b["prose"]
    assert "release train" not in b["prose"] and "zeta@home-env agrees" in b["prose"]


def test_with_no_known_environment_every_qualified_agent_is_a_peer(home, monkeypatch):
    import _paths
    monkeypatch.setattr(_paths, "ENVIRONMENT_ID", None, raising=False)
    compose(home, PROSE.replace("Observations:\n", "Observations:\n\nzeta@home-env says hold.\n\n"))
    assert log(home) is None
    b = rows_of((home / NAME))[0]["briefing"]
    assert "says hold" not in b["prose"] and len(b["peer_withheld"]) == 1


# --- no briefing claim without a briefing --------------------------------------------------------------------

def test_no_briefing_is_null_with_a_reason_never_an_empty_prose(home):
    assert log(home) is None
    [row] = rows_of((home / NAME))
    assert row["briefing"] is None and row["seq"] is None
    assert row["briefing_why"].startswith("temp/ unreadable") or "no temp/" in row["briefing_why"]
    (home / "temp").mkdir()
    assert log(home, LATER, {**DERIVED, "stale_days": 4}) is None
    assert rows_of((home / NAME))[1]["briefing_why"] == "no temp/fresh-eyes-[0-9]*.md written in the last 6 hours"


def test_a_stale_briefing_is_not_taken(home):
    staged = compose(home, PROSE)
    old = time.time() - 7 * 3600
    os.utime(staged, (old, old))
    assert log(home) is None
    [row] = rows_of((home / NAME))
    assert row["briefing"] is None and "last 6 hours" in row["briefing_why"]


def test_the_newest_briefing_is_taken(home):
    older = compose(home, PROSE, name="fresh-eyes-2026-12-26T01-00-00.md")
    newer = compose(home, PROSE.replace("holds", "still holds"), name="fresh-eyes-2026-12-26T02-00-00.md")
    t = time.time()
    os.utime(older, (t - 600, t - 600))
    assert log(home) is None
    assert rows_of((home / NAME))[0]["briefing"]["name"] == newer.name


def test_an_unreadable_briefing_is_null_with_its_reason(home):
    (home / "temp").mkdir()
    (home / "temp" / "fresh-eyes-2026-12-26T10-00-00.md").write_bytes(b"\xff\xfe not utf-8")
    assert log(home) is None
    [row] = rows_of((home / NAME))
    assert row["briefing"] is None
    assert row["briefing_why"] == "fresh-eyes-2026-12-26T10-00-00.md unreadable (UnicodeDecodeError)"


def test_an_unreadable_config_or_an_unknown_review_type_is_null_with_a_reason(home, monkeypatch, tmp_path):
    import _paths
    compose(home, PROSE)
    assert log(home, review="fresh-eyes-tree") is None
    monkeypatch.setattr(_paths, "CONFIG_DIR", tmp_path / "no-config")
    assert log(home, LATER) is None
    first, second = rows_of((home / NAME))
    assert first["briefing"] is None and first["briefing_why"] == "no report_glob for review type 'fresh-eyes-tree'"
    assert second["briefing"] is None and second["briefing_why"] == "aspirations.yaml unreadable (FileNotFoundError)"


# --- reruns, seq and the key ---------------------------------------------------------------------------------

def test_a_rerun_writes_nothing_and_a_changed_envelope_on_the_same_briefing_is_seq_1(home):
    compose(home, PROSE)
    assert log(home) is None
    first = (home / NAME).read_bytes()
    assert log(home) is None
    assert (home / NAME).read_bytes() == first
    assert log(home, {**QUIET, "portfolio_drift_score": 0.0}) is None
    assert [r["seq"] for r in rows_of((home / NAME))] == [0, 1]


def test_a_new_verdict_on_changed_inputs_is_kept_with_the_same_envelope(home):
    """The decision-rule log's lesson (item 553): the inputs are in the key, not only the envelope."""
    compose(home, PROSE)
    assert log(home) is None
    assert log(home, derived={**DERIVED, "stale_days": 70}, out={"decision": "act_later",
                                                                  "program": {"verdict": "hold"}}) is None
    assert log(home, out={"decision": "no_change", "program": {"verdict": "look"}}) is None
    rows = rows_of((home / NAME))
    assert len(rows) == 3 and len({r["envelope_sha"] for r in rows}) == 1 and len({r["inputs_sha"] for r in rows}) == 3
    (home / "self.md").write_bytes((self_md(body="I am alpha, rewritten.\n")).encode("utf-8"))
    assert log(home) is None
    assert len(rows_of((home / NAME))) == 4


# --- caps and withholding ------------------------------------------------------------------------------------

def test_the_prose_is_capped_and_says_so(home):
    compose(home, PROSE.replace("no_change: the portfolio holds.", "w" * 20000))
    assert log(home) is None
    b = rows_of((home / NAME))[0]["briefing"]
    assert len(b["prose"]) == fef.PROSE_CHARS == 8000 and b["prose_clipped"] is True


def test_a_key_shaped_token_anywhere_withholds_the_prose_by_name(home):
    compose(home, PROSE.replace("no_change: the portfolio holds.", "w" * 9000 + " sk-" + "a" * 30))
    assert log(home) is None
    [row] = rows_of((home / NAME))
    assert row["briefing"]["prose"] is None and row["withheld"] == ["prose"]
    assert row["briefing"]["sha"] and "sk-aaaa" not in json.dumps(row)



EXTRA_TOKENS = ["ASIA" + "B" * 16, "sk_live_" + "c" * 24, "rk_test_" + "d" * 24,
                "eyJ" + "e" * 20 + "." + "f" * 20 + "." + "g" * 20]


@pytest.mark.parametrize("token", EXTRA_TOKENS)
def test_a_token_groom_kit_does_not_know_still_withholds_the_prose(home, token):
    compose(home, PROSE.replace("no_change: the portfolio holds.", "seen: " + token))
    assert log(home) is None
    [row] = rows_of((home / NAME))
    assert row["briefing"]["prose"] is None and row["withheld"] == ["prose"] and token not in json.dumps(row)


@pytest.mark.parametrize("token", EXTRA_TOKENS)
def test_a_token_groom_kit_does_not_know_past_the_cap_still_withholds_the_prose(home, token):
    # Checked on the whole prose, before the cut: a check on the cut text would keep this row's prose.
    compose(home, PROSE.replace("no_change: the portfolio holds.", "w" * (fef.PROSE_CHARS + 1000) + " " + token))
    assert log(home) is None
    [row] = rows_of((home / NAME))
    assert row["briefing"]["prose"] is None and row["withheld"] == ["prose"] and token not in json.dumps(row)


@pytest.mark.parametrize("token", EXTRA_TOKENS)
def test_a_score_holding_a_token_groom_kit_does_not_know_is_withheld_by_name(home, token):
    assert log(home, {**QUIET, "explicit_user_directive": "seen: " + token}) is None
    [row] = rows_of((home / NAME))
    assert row["signals"] is None and row["withheld"] == ["signals"] and token not in json.dumps(row)


def test_a_mail_address_in_a_score_is_shaped_as_in_the_prose(home):
    signals = {**QUIET, "explicit_user_directive": "ask owner.name@example.com",
               "signal_actionable_score": ["x", {"by": "y@mail.example.org"}, 0.4], "portfolio_drift_score": 0.2}
    assert log(home, signals) is None
    [row] = rows_of((home / NAME))
    assert row["signals"]["explicit_user_directive"] == "ask [mail address]"
    assert row["signals"]["signal_actionable_score"] == ["x", {"by": "[mail address]"}, 0.4]
    assert row["signals"]["portfolio_drift_score"] == 0.2 and "example" not in json.dumps(row)
    assert log(home, {**QUIET, "explicit_user_directive": "alpha@home-env saw guard-2082@ayoai-mind"}) is None
    assert rows_of((home / NAME))[1]["signals"]["explicit_user_directive"] == "alpha@home-env saw guard-2082@ayoai-mind"


def test_the_schema_names_the_address_shaping_and_the_extra_shapes():
    doc = (SCRIPTS.parent / "config" / "conventions" / "governed-store-write-classes.md").read_text(encoding="utf-8")
    section = doc[doc.index("### Decision: `agents/<name>/fresh-eyes-signal-features.jsonl`"):]
    section = section[:section.index("\n## ")]
    for word in ("mail_shaped", "`[mail address]`", "AWS session key id", "JWT", "withheld"):
        assert word in section, word


def test_a_mail_address_is_shaped_and_agent_names_and_record_ids_are_kept(home):
    compose(home, PROSE.replace("Observations:\n", "Observations:\n\nAsk someone.name+tag@example.co.uk; "
                                "alpha@home-env saw guard-2082@ayoai-mind.\n\n"))
    assert log(home) is None
    b = rows_of((home / NAME))[0]["briefing"]
    assert "example.co.uk" not in b["prose"] and "Ask [mail address];" in b["prose"] and b["mail_shaped"] == 1
    assert "alpha@home-env saw guard-2082@ayoai-mind." in b["prose"]

def test_a_key_shaped_score_is_withheld_by_name(home):
    assert log(home, {**QUIET, "explicit_user_directive": "AKIA" + "A" * 16}) is None
    [row] = rows_of((home / NAME))
    assert row["signals"] is None and row["withheld"] == ["signals"]


# The shapes that open on a word boundary (AKIA and the hex run do not, and were withheld already): a score's
# strings are searched as themselves, not as JSON text, where a line break, a tab or a non-ASCII letter before
# the token is written \n, \t or \u00e9 and leaves a letter or a digit against it.
BOUNDED_TOKENS = ["sk-" + "a" * 30, "ghp_" + "b" * 30, "xoxb-" + "c" * 20, *EXTRA_TOKENS]


@pytest.mark.parametrize("where", ["value", "nested_key"])
@pytest.mark.parametrize("before", ["\n", "\t", chr(0xE9)], ids=["line_break", "tab", "non_ascii_letter"])
@pytest.mark.parametrize("token", BOUNDED_TOKENS)
def test_a_key_shape_after_a_line_break_a_tab_or_a_non_ascii_letter_withholds_the_score(home, token, before, where):
    text = "seen:" + before + token
    score = text if where == "value" else [{text: 0.4}]
    assert log(home, {**QUIET, "explicit_user_directive": score}) is None
    [row] = rows_of((home / NAME))
    assert row["signals"] is None and row["withheld"] == ["signals"] and token not in json.dumps(row)


def test_a_mail_address_used_as_a_nested_key_is_shaped(home):
    signals = {**QUIET, "signal_actionable_score": [{"owner.name@example.com": 0.4, "kept": 1}, 0.1]}
    assert log(home, signals) is None
    [row] = rows_of((home / NAME))
    assert row["signals"]["signal_actionable_score"] == [{"[mail address]": 0.4, "kept": 1}, 0.1]
    assert "example" not in json.dumps(row)


def test_an_address_used_as_an_unknown_key_is_shaped_in_unknown_keys(home):
    assert log(home, {**QUIET, "owner.name@example.com": 0.4, "note": 1}) is None
    [row] = rows_of((home / NAME))
    assert row["unknown_keys"] == ["[mail address]", "note"] and row["signals"] == QUIET and "withheld" not in row
    assert "example" not in json.dumps(row)


@pytest.mark.parametrize("token", ["AKIA" + "A" * 16, "f" * 41, *BOUNDED_TOKENS])
def test_a_key_shape_used_as_an_unknown_key_withholds_unknown_keys_alone(home, token):
    assert log(home, {**QUIET, "seen:\n" + token: 0.4, "note": 1}) is None
    [row] = rows_of((home / NAME))
    assert row["unknown_keys"] is None and row["withheld"] == ["unknown_keys"] and token not in json.dumps(row)
    assert row["signals"] == QUIET  # the scores are not withheld with it


def test_a_shape_with_its_own_flags_keeps_them_beside_ascii(home, monkeypatch):
    # No shape carries a flag today; an ignore-case one must still ignore case, and still read a non-ASCII
    # letter beside the token as a word boundary.
    monkeypatch.setattr(fef, "EXTRA_KEY_SHAPES", (*fef.EXTRA_KEY_SHAPES, re.compile(r"\bzzkey_[a-z0-9]{12}\b", re.I)))
    token = "ZZKEY_ABCDEF123456"
    assert fef.key_shaped("seen:" + chr(0xE9) + token) and not fef.key_shaped("seen:" + chr(0xE9) + "x" + token)
    assert log(home, {**QUIET, "explicit_user_directive": "seen: " + token}) is None
    [row] = rows_of((home / NAME))
    assert row["signals"] is None and row["withheld"] == ["signals"] and token not in json.dumps(row)


def test_a_score_and_the_prose_withheld_at_once_are_both_named(home):
    compose(home, PROSE.replace("no_change: the portfolio holds.", "seen: sk-" + "a" * 30))
    assert log(home, {**QUIET, "explicit_user_directive": "seen:\n" + EXTRA_TOKENS[0]}) is None
    [row] = rows_of((home / NAME))
    assert row["signals"] is None and row["briefing"]["prose"] is None and row["withheld"] == ["prose", "signals"]
    assert "sk-aaaa" not in json.dumps(row) and EXTRA_TOKENS[0] not in json.dumps(row)


def test_the_scores_and_the_unknown_names_withheld_at_once_are_both_named(home):
    # bravo's note on PR 840: the names are withheld after the scores, so a row that kept only the newer
    # entry would lose "signals".
    score, name = "AKIA" + "A" * 16, "seen:\n" + EXTRA_TOKENS[0]
    assert log(home, {**QUIET, "explicit_user_directive": score, name: 0.4}) is None
    [row] = rows_of((home / NAME))
    assert row["signals"] is None and row["unknown_keys"] is None and row["withheld"] == ["signals", "unknown_keys"]
    assert score not in json.dumps(row) and EXTRA_TOKENS[0] not in json.dumps(row)


# --- the helper end to end, and what the log never changes ---------------------------------------------------

def run_helper(agent, world, signals, *args, allow=True, script=SCRIPT, env_extra=None):
    env = {**os.environ, "STORAGE_BACKEND": "local", "MIND_AGENT_DIR": agent.as_posix(),
           "MIND_WORLD": world.as_posix(), "ENVIRONMENT_ID": "home-env", **(env_extra or {})}
    env.pop("GATE_LOG_ALLOW_PYTEST", None)
    if allow:
        env["GATE_LOG_ALLOW_PYTEST"] = "1"
    return subprocess.run([BASH, Path(script).as_posix(), "--review-type", "fresh-eyes-review", *args],
                          input=json.dumps(signals), capture_output=True, text=True, env=env, timeout=120,
                          cwd=agent.parent.parent)


@pytest.fixture
def box(tmp_path):
    import body_manners
    if body_manners.body_present():
        pytest.skip("a member's home writes no rows: the end-to-end runs need a box without the body verb")
    agent, world = tmp_path / "agents" / "alpha", tmp_path / "world"
    agent.mkdir(parents=True)
    world.mkdir()
    (agent / "self.md").write_bytes((self_md()).encode("utf-8"))
    return agent, world


@pytest.mark.parametrize("signals", [QUIET, LATER], ids=["no_change", "act_later"])
def test_the_helper_logs_one_row_and_its_output_and_exit_code_are_unchanged(box, signals):
    agent, world = box
    compose(agent, PROSE)
    plain = run_helper(agent, world, signals, "--target", "self", allow=False)
    assert not (agent / NAME).exists()
    logged = run_helper(agent, world, signals, "--target", "self")
    assert (agent / NAME).exists()                                 # positive control: this run did log
    assert logged.returncode == plain.returncode == 0
    assert logged.stdout == plain.stdout and logged.stderr == plain.stderr
    [row] = rows_of(agent / NAME)
    out = json.loads(logged.stdout)
    assert row["decision"] == out["decision"] and row["program_verdict"] == out["program"]["verdict"]
    assert row["derived"]["age_source"] == "file" and row["derived"]["stale_days"] == 3
    assert row["briefing"]["target_body"] == "fenced"


def test_the_helper_without_target_logs_nothing(box):
    agent, world = box
    compose(agent, PROSE)
    proc = run_helper(agent, world, QUIET)
    assert proc.returncode == 0 and "NOT LOGGED" not in proc.stderr and not (agent / NAME).exists()


def test_a_failed_write_is_one_stderr_line_and_the_decision_stands(box):
    agent, world = box
    plain = run_helper(agent, world, LATER, "--target", "self", allow=False)
    (agent / NAME).write_bytes(("{torn\n").encode("utf-8"))
    proc = run_helper(agent, world, LATER, "--target", "self")
    assert proc.returncode == 0 and proc.stdout == plain.stdout
    assert (agent / NAME).read_text(encoding="utf-8") == "{torn\n"
    extra = [ln for ln in proc.stderr.splitlines() if ln not in plain.stderr.splitlines()]
    assert len(extra) == 1 and extra[0].startswith("[self-assess-and-decide] features NOT LOGGED (")
    assert "1 malformed line(s)" in extra[0] and extra[0].endswith("; the decision above stands")


def test_a_helper_without_the_module_still_decides_and_says_so(box, tmp_path):
    agent, world = box
    alone = tmp_path / "alone" / SCRIPT.name
    alone.parent.mkdir()
    alone.write_bytes(SCRIPT.read_bytes())
    proc = run_helper(agent, world, QUIET, "--target", "self", script=alone,
                      env_extra={"PY_CMD": Path(sys.executable).as_posix()})
    assert proc.returncode == 0 and json.loads(proc.stdout)["decision"] == "no_change"
    assert proc.stderr.count("features NOT LOGGED (ModuleNotFoundError") == 1


def test_the_existing_suites_write_nothing(box):
    """The other self-assess tests run without the opt-in: the pytest guard keeps the log quiet."""
    agent, world = box
    compose(agent, PROSE)
    proc = run_helper(agent, world, LATER, "--target", "self", allow=False)
    assert proc.returncode == 0 and "NOT LOGGED" not in proc.stderr and not (agent / NAME).exists()


def test_a_member_s_home_keeps_no_row(home, monkeypatch):
    import body_manners
    monkeypatch.setattr(body_manners, "body_present", lambda *_a, **_k: True)
    compose(home, PROSE)
    assert log(home) is None and not (home / NAME).exists()


def test_no_agent_dir_and_a_row_that_cannot_be_built_are_reasons_never_raises(home, monkeypatch):
    import _paths
    monkeypatch.setattr(fef, "feature_row", lambda *a, **k: 1 / 0)
    assert log(home) == "ZeroDivisionError: division by zero"
    monkeypatch.setattr(_paths, "AGENT_DIR", None)
    assert log(home) == "no agent dir is bound"


# --- the store and its writer --------------------------------------------------------------------------------

def test_store_never_names_a_file_under_pytest_by_default(monkeypatch, tmp_path):
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST", raising=False)
    assert jl.store(tmp_path, NAME) == (None, None)


def test_the_writer_appends_ascii_lines_the_merge_keeps_byte_for_byte(tmp_path):
    path = tmp_path / NAME
    rows = [{"ts": "2026-12-26T10:00:00", "review_type": "fresh-eyes-review", "target": "self",
             "briefing": {"sha": "a1", "prose": "caf" + chr(0xE9)}, "envelope_sha": "e1", "inputs_sha": "i1"},
            {"ts": "2026-12-26T11:00:00", "review_type": "fresh-eyes-review", "target": "self", "briefing": None,
             "envelope_sha": "e2", "inputs_sha": "i2"}]
    assert jl.append(path, rows, fef.row_key) is None
    blob = path.read_bytes()
    assert all(b < 0x80 for b in blob) and b"\\u00e9" in blob
    assert [json.loads(ln) for ln in blob.splitlines()] == rows
    assert cm._dump_jsonl(rows) == blob
    assert cm.merge_append_only_jsonl(blob, blob) == blob


# --- registration --------------------------------------------------------------------------------------------

def test_the_module_and_the_registrations_name_the_same_file():
    assert fef.FEATURES_NAME == NAME


@pytest.mark.parametrize("path", ["agents/alpha/" + NAME, "/srv/x/agents/some-future-agent/" + NAME])
def test_the_store_resolves_to_the_append_only_handler(path):
    assert cm.merge_handler_for(path) is cm.merge_append_only_jsonl
    assert cm._HANDLERS[NAME] is cm.merge_append_only_jsonl


def test_only_the_exact_basename_is_registered():
    for near in ("agents/alpha/fresh-eyes-signal-features.json", "agents/alpha/fresh-eyes-signal-features-2.jsonl"):
        assert cm.merge_handler_for(near) is None, near


def test_no_store_hygiene_entry_can_remove_a_row():
    import fnmatch
    stores = jh._load_registry().get("stores") or []
    assert stores, "positive control: the hygiene registry read nothing"
    hits = [e["path"] for e in stores if isinstance(e, dict)
            and fnmatch.fnmatchcase("agents/alpha/" + NAME, str(e.get("path", "")))]
    assert not hits, "a cap, rotate or compact here makes the line-union resurrect removed rows (guard-1816)"


def test_init_agent_creates_it_and_the_claim_sweep_excludes_it():
    init = (SCRIPTS / "init-agent.sh").read_text(encoding="utf-8")
    assert 'touch "$AGENT/%s"' % NAME in init
    assert NAME in [n for e in cas.EXCLUSIONS if e.root == "agent" for n in e.names]


def test_the_store_is_on_the_agent_snapshot_blacklist_and_nothing_near_it_is():
    """guard-2415: locked_append_jsonl_many calls save_history on every append."""
    import _fileops
    from _paths import agents_root
    agent_base = agents_root() / "nonexistent-test-agent"
    assert _fileops._classify_base(agent_base) == "agent", "positive control: the wrong blacklist key is tested"
    assert _fileops._is_snapshot_blacklisted(agent_base, NAME)
    for near in ("fresh-eyes-signal-features.json", "fresh-eyes-signal-features-2.jsonl", "sub/" + NAME):
        assert not _fileops._is_snapshot_blacklisted(agent_base, near), near
