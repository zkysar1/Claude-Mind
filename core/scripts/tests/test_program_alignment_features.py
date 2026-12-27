"""program-alignment-record.py logs each verdict with what it was judged against (item 517).

The log is training data for a later small model: nothing reads it yet. What is pinned here:
  1. one row per verdict that is not --dry-run, with the sha of the program.md it was judged against and,
     when the scorer's verdict sidecar names this goal as its top pick, its score and top five
  2. an unreadable program.md or sidecar is a null field and a named state, never a guessed value
  3. a rerun against the same sidecar writes no second row
  4. the log never changes stdout, the exit code or the board and streak calls; a failed write is ONE
     stderr line
  5. the note is checked whole, then capped, and a key-shaped note is withheld
  6. the store is agents/<agent>/program-alignment-features.jsonl, never written under pytest unless
     GATE_LOG_ALLOW_PYTEST is set, and registered where a new append-only agent-dir JSONL must be

Every run here uses an injected runtime, a tmp world and a tmp agent dir; no live board, working memory or
agent dir is touched.
"""
import hashlib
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

NAME = "program-alignment-features.jsonl"
PROGRAM = "# The Program\n\nLearn the domain and serve its players.\n"
TOP5 = [{"goal_id": "g-517-01", "score": 9.1}, {"goal_id": "g-517-02", "score": 7.4}]


class FakeRuntime:
    """Stands in for board-post.sh / wm-read.sh / wm-set.sh, as test_program_alignment_record.py does."""

    def __init__(self, streak="null"):
        self.streak, self.calls = streak, []

    def __call__(self, cmd, stdin=None):
        joined = " ".join(cmd)
        self.calls.append((joined, stdin))
        if "board-post.sh" in joined:
            return 0, "msg-123\n", ""
        if "wm-read.sh" in joined:
            return 0, self.streak + "\n", ""
        if "wm-set.sh" in joined:
            return 0, "", ""
        raise AssertionError("unexpected command " + joined)


@pytest.fixture
def par(tmp_path, monkeypatch):
    """The script imported by path, pointed at a tmp world and agent dir, logging allowed."""
    import _paths
    spec = importlib.util.spec_from_file_location("par_features_under_test", SCRIPTS / "program-alignment-record.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    world = tmp_path / "world"
    world.mkdir()
    # Bytes, not text: write_text turns newlines into CRLF on Windows, and the logged hash is of the bytes.
    (world / "program.md").write_bytes(PROGRAM.encode("utf-8"))
    agent = tmp_path / "agents" / "alpha"
    (agent / "session").mkdir(parents=True)
    monkeypatch.setattr(_paths, "WORLD_DIR", world)
    monkeypatch.setattr(_paths, "AGENT_DIR", agent)
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    mod.store, mod.world, mod.agent = agent / NAME, world, agent
    return mod


def sidecar(mod, top="g-517-01", ts="2026-12-25T10:00:00"):
    (mod.agent / "session" / "scorer-verdict.json").write_text(json.dumps(
        {"top_goal_id": top, "top_score": 9.1, "ts": ts, "sid": "s1", "top_5": TOP5,
         "candidate_ids": [t["goal_id"] for t in TOP5]}), encoding="utf-8")


def run(mod, capsys, *argv, rt=None):
    rt = rt or FakeRuntime()
    rc = mod.main(list(argv), run=rt)
    return rc, capsys.readouterr(), rt


def rows_of(path):
    return [json.loads(ln) for ln in Path(path).read_text(encoding="utf-8").splitlines() if ln.strip()]


# --- what is logged ------------------------------------------------------------------------------------------

def test_a_verdict_logs_one_row_with_the_program_and_the_scorer_s_top_five(par, capsys):
    sidecar(par)
    rc, seen, _ = run(par, capsys, "--goal", "g-517-01", "--aligned", "false", "--note", "a side\n  quest")
    assert rc == 0 and "NOT LOGGED" not in seen.err
    [row] = rows_of(par.store)
    assert (row["agent"], row["goal_id"], row["aligned"], row["note"]) == ("alpha", "g-517-01", False, "a side quest")
    assert row["program_sha"] == hashlib.sha256(PROGRAM.encode("utf-8")).hexdigest()[:16]
    assert row["program_chars"] == len(PROGRAM)
    assert (row["sidecar"], row["sidecar_ts"], row["top_score"], row["top_5"]) == (
        "matched", "2026-12-25T10:00:00", 9.1, TOP5)
    assert "withheld" not in row


def test_a_member_s_home_keeps_no_row(par, monkeypatch, capsys):
    import body_manners
    monkeypatch.setattr(body_manners, "body_present", lambda *_a, **_k: True)
    rc, seen, _ = run(par, capsys, "--goal", "g-517-01", "--aligned", "true")
    assert rc == 0 and "NOT LOGGED" not in seen.err and not par.store.exists()


def test_a_sidecar_for_another_goal_keeps_its_ts_but_not_its_scores(par, capsys):
    sidecar(par, top="g-517-02")
    assert run(par, capsys, "--goal", "g-517-01", "--aligned", "true")[0] == 0
    [row] = rows_of(par.store)
    assert (row["sidecar"], row["sidecar_ts"], row["top_score"], row["top_5"]) == (
        "other_goal", "2026-12-25T10:00:00", None, None)


def test_an_unreadable_program_or_sidecar_is_a_null_and_a_named_state(par, capsys):
    (par.world / "program.md").unlink()
    assert run(par, capsys, "--goal", "g-517-01", "--aligned", "true")[0] == 0
    (par.agent / "session" / "scorer-verdict.json").write_text("{torn", encoding="utf-8")
    assert run(par, capsys, "--goal", "g-517-02", "--aligned", "true")[0] == 0
    (par.agent / "session" / "scorer-verdict.json").write_text("[1, 2]", encoding="utf-8")
    assert run(par, capsys, "--goal", "g-517-03", "--aligned", "true")[0] == 0
    absent, torn, listed = rows_of(par.store)
    for row in (absent, torn, listed):
        assert row["program_sha"] is None and row["program_chars"] is None
        assert row["top_score"] is None and row["top_5"] is None and row["sidecar_ts"] is None
    assert [r["sidecar"] for r in (absent, torn, listed)] == ["absent", "unreadable", "unreadable"]


def test_no_row_on_a_dry_run_or_a_bad_argument(par, capsys):
    sidecar(par)
    assert run(par, capsys, "--goal", "g-517-01", "--aligned", "false", "--dry-run")[0] == 0
    with pytest.raises(SystemExit):
        par.main(["--goal", "g-517-01", "--aligned", "maybe"], run=FakeRuntime())
    capsys.readouterr()
    assert not par.store.exists()


def test_a_rerun_against_the_same_sidecar_writes_nothing_new(par, capsys):
    sidecar(par)
    assert run(par, capsys, "--goal", "g-517-01", "--aligned", "true")[0] == 0
    first = par.store.read_bytes()
    assert run(par, capsys, "--goal", "g-517-01", "--aligned", "true", "--note", "again")[0] == 0
    assert par.store.read_bytes() == first
    sidecar(par, ts="2026-12-25T11:00:00")
    assert run(par, capsys, "--goal", "g-517-01", "--aligned", "true")[0] == 0
    assert len(rows_of(par.store)) == 2


# --- the log changes nothing else ----------------------------------------------------------------------------

def test_the_log_changes_no_output_no_call_and_no_exit_code(par, monkeypatch, capsys):
    sidecar(par)
    argv = ("--goal", "g-517-01", "--aligned", "false", "--note", "off course")
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST")                     # first run: the pytest guard, nothing logged
    rc_plain, plain, rt_plain = run(par, capsys, *argv, rt=FakeRuntime(streak="1"))
    assert not par.store.exists()
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    rc_logged, logged, rt_logged = run(par, capsys, *argv, rt=FakeRuntime(streak="1"))
    assert par.store.exists()                                       # positive control: this run did log
    assert rc_logged == rc_plain == 0
    assert logged.out == plain.out and logged.err == plain.err
    assert rt_logged.calls == rt_plain.calls


def test_a_failed_write_is_one_stderr_line_and_the_verdict_stands(par, monkeypatch, capsys):
    import _fileops

    def refuse(path, items):
        raise OSError("disk full")

    monkeypatch.setattr(_fileops, "locked_append_jsonl_many", refuse)
    rc, seen, rt = run(par, capsys, "--goal", "g-517-01", "--aligned", "true")
    assert rc == 0 and json.loads(seen.out)["board"]["posted"] is True
    assert seen.err.splitlines() == [
        "[program-alignment-record] features NOT LOGGED (OSError: disk full); the verdict above stands"]
    assert any("wm-set.sh" in c for c, _ in rt.calls)


def test_a_row_that_cannot_be_built_and_no_agent_dir_are_one_stderr_line_each(par, monkeypatch, capsys):
    import _paths

    def broken(*args):
        raise ValueError("bad row")

    real = par.feature_row
    monkeypatch.setattr(par, "feature_row", broken)
    rc, seen, _ = run(par, capsys, "--goal", "g-517-01", "--aligned", "true")
    assert rc == 0 and seen.err.count("features NOT LOGGED (ValueError: bad row)") == 1
    monkeypatch.setattr(par, "feature_row", real)
    monkeypatch.setattr(_paths, "AGENT_DIR", None)
    rc, seen, _ = run(par, capsys, "--goal", "g-517-01", "--aligned", "true")
    assert rc == 0 and seen.err.count("features NOT LOGGED (no agent dir is bound)") == 1


def test_a_malformed_store_is_reported_and_never_appended_to(par, capsys):
    par.store.write_text("{torn\n", encoding="utf-8")
    rc, seen, _ = run(par, capsys, "--goal", "g-517-01", "--aligned", "true")
    assert rc == 0 and par.store.read_text(encoding="utf-8") == "{torn\n"
    assert "1 malformed line(s)" in seen.err and seen.err.count("NOT LOGGED") == 1


# --- caps and withholding ------------------------------------------------------------------------------------

def test_the_note_is_capped_and_a_key_shaped_note_is_withheld(par, capsys):
    key = "AKIA" + "A" * 16
    assert run(par, capsys, "--goal", "g-517-01", "--aligned", "true", "--note", "w" * 5000)[0] == 0
    assert run(par, capsys, "--goal", "g-517-02", "--aligned", "true", "--note", "x" * 990 + " sk-" + "a" * 30)[0] == 0
    assert run(par, capsys, "--goal", "g-517-03", "--aligned", "true", "--note", "saw " + key)[0] == 0
    long_row, cut, secret = rows_of(par.store)
    assert len(long_row["note"]) == par.NOTE_CHARS
    assert cut["note"] is None and cut["withheld"] == ["note"]             # checked whole, then cut
    assert secret["note"] is None and key not in json.dumps(secret)


# --- the store and its writer --------------------------------------------------------------------------------

def test_store_never_names_a_file_under_pytest_by_default(monkeypatch, tmp_path):
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST", raising=False)
    assert jl.store(tmp_path, NAME) == (None, None)


def test_the_writer_appends_ascii_lines_the_merge_keeps_byte_for_byte(tmp_path):
    path = tmp_path / NAME
    rows = [{"goal_id": "g-1-01", "sidecar_ts": "t1", "note": "caf" + chr(0xE9)},
            {"goal_id": "g-1-02", "sidecar_ts": "t2", "note": ""}]
    assert jl.append(path, rows, lambda r: (r["goal_id"], r["sidecar_ts"])) is None
    blob = path.read_bytes()
    assert all(b < 0x80 for b in blob) and b"\\u00e9" in blob
    assert [json.loads(ln) for ln in blob.splitlines()] == rows
    assert cm._dump_jsonl(rows) == blob
    assert cm.merge_append_only_jsonl(blob, blob) == blob


# --- registration --------------------------------------------------------------------------------------------

def test_the_script_and_the_registrations_name_the_same_file(par):
    assert par.FEATURES_NAME == NAME


@pytest.mark.parametrize("path", ["agents/alpha/" + NAME, "/srv/x/agents/some-future-agent/" + NAME])
def test_the_store_resolves_to_the_append_only_handler(path):
    assert cm.merge_handler_for(path) is cm.merge_append_only_jsonl
    assert cm._HANDLERS[NAME] is cm.merge_append_only_jsonl


def test_only_the_exact_basename_is_registered():
    for near in ("agents/alpha/program-alignment-features.json",
                 "agents/alpha/program-alignment-features-2.jsonl"):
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
    for near in ("program-alignment-features.json", "program-alignment-features-2.jsonl", "sub/" + NAME):
        assert not _fileops._is_snapshot_blacklisted(agent_base, near), near
