"""curator-gate.py logs each scored insight with its three scores and what the gate made of them (item 516).

The log is training data for a later small model: nothing reads it yet. What is pinned here:
  1. one row per scored run, on a pass and on a reject (demoted or not); none on --dry-run or a bad argument
  2. a rerun of the same insight for the same goal and node writes no second row
  3. the log never changes stdout, the exit code or the demotion; a failed write is ONE stderr line
  4. the insight and the goal title are checked whole, then capped, and a key-shaped field is withheld by name
  5. the store is agents/<agent>/curator-gate-features.jsonl, never written under pytest unless
     GATE_LOG_ALLOW_PYTEST is set, and registered where a new append-only agent-dir JSONL must be

Every run here uses an injected appender and a tmp agent dir; no live overflow queue or agent dir is touched.
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _judgment_log as jl  # noqa: E402
import claim_artifact_sweep as cas  # noqa: E402
import coordination_merge as cm  # noqa: E402
import jsonl_hygiene as jh  # noqa: E402

NAME = "curator-gate-features.jsonl"
BASE = ["--goal-title", "Fix the retry storm", "--category", "deploy", "--node", "deploy-retries",
        "--goal", "g-516-01"]


def scores(c, s, a):
    return ["--coverage", str(c), "--specificity", str(s), "--actionability", str(a)]


PASS = scores(0.9, 0.8, 0.7)
REJECT = scores(0.1, 0.2, 0.1)


@pytest.fixture
def cg(tmp_path, monkeypatch):
    """The script imported by path, its demotion injected, pointed at a tmp agent dir, logging allowed."""
    import _paths
    spec = importlib.util.spec_from_file_location("cg_features_under_test", SCRIPTS / "curator-gate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    agent = tmp_path / "agents" / "alpha"
    agent.mkdir(parents=True)
    mod.demotions = []
    monkeypatch.setattr(mod, "_append", lambda p: mod.demotions.append(p) or {"ok": True})
    monkeypatch.setattr(mod, "load_config", lambda path=None: {k: (dict(v) if isinstance(v, dict) else v)
                                                               for k, v in mod.DEFAULTS.items()})
    monkeypatch.setattr(_paths, "AGENT_DIR", agent)
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    mod.store = agent / NAME
    mod.tmp = tmp_path
    return mod


def run(mod, capsys, *argv):
    rc = mod.main(list(argv))
    return rc, capsys.readouterr()


def rows_of(path):
    return [json.loads(ln) for ln in Path(path).read_text(encoding="utf-8").splitlines() if ln.strip()]


# --- what is logged ------------------------------------------------------------------------------------------

def test_a_pass_logs_one_row_with_the_scores_and_what_they_were_given_to(cg, capsys):
    rc, seen = run(cg, capsys, *PASS, *BASE, "--insight", "retry with jitter after a 429")
    assert rc == 0 and "NOT LOGGED" not in seen.err
    [row] = rows_of(cg.store)
    assert (row["agent"], row["goal_id"], row["goal_title"], row["category"], row["node"]) == (
        "alpha", "g-516-01", "Fix the retry storm", "deploy", "deploy-retries")
    assert (row["coverage"], row["specificity"], row["actionability"]) == (0.9, 0.8, 0.7)
    assert (row["weight_set"], row["verdict"], row["threshold"], row["demoted_ok"]) == ("standard", "pass", 0.45, None)
    assert row["score"] == json.loads(seen.out)["score"]
    assert row["insight"] == "retry with jitter after a 429" and row["insight_chars"] == 29
    assert len(row["insight_sha"]) == 16 and "withheld" not in row


def test_a_member_s_home_keeps_no_row(cg, monkeypatch, capsys):
    import body_manners
    monkeypatch.setattr(body_manners, "body_present", lambda *_a, **_k: True)
    rc, seen = run(cg, capsys, *PASS, *BASE, "--insight", "x")
    assert rc == 0 and "NOT LOGGED" not in seen.err and not cg.store.exists()


def test_a_reject_logs_whether_its_demotion_landed_and_an_insight_file_is_read(cg, monkeypatch, capsys):
    path = cg.tmp / "insight.md"
    path.write_text("a vague note", encoding="utf-8")
    rc, _ = run(cg, capsys, *REJECT, *BASE, "--insight-file", str(path))
    assert rc == 1 and len(cg.demotions) == 1
    monkeypatch.setattr(cg, "_append", lambda p: {"ok": False, "error": "down"})
    rc, _ = run(cg, capsys, *REJECT, "--goal-title", "Investigate: the stall", "--node", "stalls",
                "--insight", "another vague note")
    assert rc == 3
    first, second = rows_of(cg.store)
    assert (first["verdict"], first["demoted_ok"], first["insight"]) == ("reject", True, "a vague note")
    assert (second["verdict"], second["demoted_ok"], second["weight_set"]) == ("reject", False, "investigation")
    assert second["goal_id"] is None and second["category"] is None


def test_no_row_on_a_dry_run_or_a_bad_argument(cg, capsys):
    assert run(cg, capsys, *PASS, *BASE, "--insight", "x", "--dry-run")[0] == 0
    assert run(cg, capsys, *REJECT, *BASE, "--insight", "x", "--dry-run")[0] == 1
    assert run(cg, capsys, *scores(1.4, 0, 0), *BASE, "--insight", "x")[0] == 2
    assert run(cg, capsys, *REJECT, *BASE, "--insight", "  ")[0] == 2           # a reject needs the insight
    assert run(cg, capsys, *PASS, *BASE, "--insight-file", str(cg.tmp / "missing.md"))[0] == 2
    assert not cg.store.exists() and cg.demotions == []


def test_a_rerun_of_the_same_insight_writes_nothing_new(cg, capsys):
    assert run(cg, capsys, *PASS, *BASE, "--insight", "retry with jitter")[0] == 0
    first = cg.store.read_bytes()
    assert run(cg, capsys, *scores(0.8, 0.8, 0.8), *BASE, "--insight", "retry with jitter")[0] == 0
    assert cg.store.read_bytes() == first
    assert run(cg, capsys, *PASS, *BASE, "--insight", "retry with backoff")[0] == 0
    assert len(rows_of(cg.store)) == 2


# --- the log changes nothing else ----------------------------------------------------------------------------

def test_the_log_changes_no_output_no_demotion_and_no_exit_code(cg, monkeypatch, capsys):
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST")                     # first run: the pytest guard, nothing logged
    rc_plain, plain = run(cg, capsys, *REJECT, *BASE, "--insight", "a vague note")
    demoted_plain = list(cg.demotions)
    assert not cg.store.exists()
    cg.demotions.clear()
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    rc_logged, logged = run(cg, capsys, *REJECT, *BASE, "--insight", "a vague note")
    assert cg.store.exists()                                        # positive control: this run did log
    assert rc_logged == rc_plain == 1
    assert logged.out == plain.out and logged.err == plain.err
    assert cg.demotions == demoted_plain


def test_a_failed_write_is_one_stderr_line_and_the_verdict_stands(cg, monkeypatch, capsys):
    import _fileops

    def refuse(path, items):
        raise OSError("disk full")

    monkeypatch.setattr(_fileops, "locked_append_jsonl_many", refuse)
    rc, seen = run(cg, capsys, *PASS, *BASE, "--insight", "x")
    assert rc == 0 and json.loads(seen.out)["verdict"] == "pass"
    assert seen.err.splitlines() == [
        "[curator-gate] features NOT LOGGED (OSError: disk full); the verdict above stands"]


def test_a_row_that_cannot_be_built_and_no_agent_dir_are_one_stderr_line_each(cg, monkeypatch, capsys):
    import _paths

    def broken(*args):
        raise ValueError("bad row")

    real = cg.feature_row
    monkeypatch.setattr(cg, "feature_row", broken)
    rc, seen = run(cg, capsys, *REJECT, *BASE, "--insight", "x")
    assert rc == 1 and seen.err.count("features NOT LOGGED (ValueError: bad row)") == 1
    monkeypatch.setattr(cg, "feature_row", real)
    monkeypatch.setattr(_paths, "AGENT_DIR", None)
    rc, seen = run(cg, capsys, *PASS, *BASE, "--insight", "x")
    assert rc == 0 and seen.err.count("features NOT LOGGED (no agent dir is bound)") == 1


def test_a_malformed_store_is_reported_and_never_appended_to(cg, capsys):
    cg.store.write_text("{torn\n", encoding="utf-8")
    rc, seen = run(cg, capsys, *PASS, *BASE, "--insight", "x")
    assert rc == 0 and cg.store.read_text(encoding="utf-8") == "{torn\n"
    assert "1 malformed line(s)" in seen.err and seen.err.count("NOT LOGGED") == 1


# --- caps and withholding ------------------------------------------------------------------------------------

def test_text_is_capped_and_a_key_shaped_field_is_withheld_by_name(cg, capsys):
    key = "AKIA" + "A" * 16
    assert run(cg, capsys, *PASS, "--goal-title", "t" * 900, "--node", "n", "--goal", "g-516-02",
               "--insight", "w" * 5000)[0] == 0
    assert run(cg, capsys, *PASS, "--goal-title", "rotate " + key, "--node", "n", "--goal", "g-516-03",
               "--insight", "the key " + key + " leaked")[0] == 0
    long_row, secret = rows_of(cg.store)
    assert len(long_row["insight"]) == cg.INSIGHT_CHARS and long_row["insight_chars"] == 5000
    assert len(long_row["goal_title"]) == cg.TITLE_CHARS
    assert secret["insight"] is None and secret["goal_title"] is None
    assert secret["withheld"] == ["goal_title", "insight"] and key not in json.dumps(secret)


def test_the_whole_text_is_checked_so_a_cut_cannot_leave_half_a_key(cg, capsys):
    assert run(cg, capsys, *PASS, *BASE, "--insight", "x" * 1990 + " sk-" + "a" * 30)[0] == 0
    assert run(cg, capsys, *PASS, *BASE, "--insight", "y" * 1980 + " " + "ab" * 30)[0] == 0
    for row in rows_of(cg.store):
        assert row["insight"] is None and row["withheld"] == ["insight"]


# --- the store and its writer --------------------------------------------------------------------------------

def test_store_never_names_a_file_under_pytest_by_default(monkeypatch, tmp_path):
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST", raising=False)
    assert jl.store(tmp_path, NAME) == (None, None)


def test_the_existing_suite_writes_nothing(tmp_path, monkeypatch, capsys):
    """test_curator_gate.py calls main in-process without the opt-in: the pytest guard keeps it a no-op."""
    import _paths
    spec = importlib.util.spec_from_file_location("cg_plain", SCRIPTS / "curator-gate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST", raising=False)
    monkeypatch.setattr(_paths, "AGENT_DIR", tmp_path)
    assert mod.main([*PASS, *BASE, "--insight", "x"]) == 0
    assert capsys.readouterr().err == "" and list(tmp_path.iterdir()) == []


def test_the_writer_appends_ascii_lines_the_merge_keeps_byte_for_byte(tmp_path):
    path = tmp_path / NAME
    rows = [{"goal_id": "g-1-01", "node": "n", "insight_sha": "a1", "insight": "caf" + chr(0xE9)},
            {"goal_id": "g-1-02", "node": "n", "insight_sha": "b2", "insight": ""}]
    assert jl.append(path, rows, lambda r: (r["goal_id"], r["node"], r["insight_sha"])) is None
    blob = path.read_bytes()
    assert all(b < 0x80 for b in blob) and b"\\u00e9" in blob
    assert [json.loads(ln) for ln in blob.splitlines()] == rows
    assert cm._dump_jsonl(rows) == blob
    assert cm.merge_append_only_jsonl(blob, blob) == blob


# --- registration --------------------------------------------------------------------------------------------

def test_the_script_and_the_registrations_name_the_same_file(cg):
    assert cg.FEATURES_NAME == NAME


@pytest.mark.parametrize("path", ["agents/alpha/" + NAME, "/srv/x/agents/some-future-agent/" + NAME])
def test_the_store_resolves_to_the_append_only_handler(path):
    assert cm.merge_handler_for(path) is cm.merge_append_only_jsonl
    assert cm._HANDLERS[NAME] is cm.merge_append_only_jsonl


def test_only_the_exact_basename_is_registered():
    for near in ("agents/alpha/curator-gate-features.json", "agents/alpha/curator-gate-features-2.jsonl"):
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
    for near in ("curator-gate-features.json", "curator-gate-features-2.jsonl", "sub/" + NAME):
        assert not _fileops._is_snapshot_blacklisted(agent_base, near), near
