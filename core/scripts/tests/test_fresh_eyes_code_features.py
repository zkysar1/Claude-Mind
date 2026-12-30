"""fresh-eyes-code-io.py publish logs each review's findings with the files it reviewed (item 587).

The log is training data for a later small model: nothing reads it yet. What is pinned here:
  1. one row per publish that was not refused (all landed, or some not): the reviewed files with their Phase 1
     signatures, the negatives included, and each finding's id, file, severity, probe dimension and evidence;
     never the body, summary or snippet prose
  2. a missing snapshot gives the no-snapshot sentinel, and no --record-* flags give files [] with files_why
  3. a re-publish of the same findings, or of the failed ones alone, writes no second row; a new review does
  4. a refused or empty publish writes nothing
  5. the log never changes stdout or the exit code; a failed write is ONE stderr line
  6. text is checked whole, then capped; a key-shaped value is withheld by name, a mail address is replaced
  7. the store is agents/<agent>/fresh-eyes-code-features.jsonl, never written under pytest unless
     GATE_LOG_ALLOW_PYTEST is set or in a member's home, and registered where a new append-only agent-dir JSONL
     must be

Every run here is in-process with a tmp project root, a tmp agent dir and a fake board; nothing live is touched.
"""
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _judgment_log as jl  # noqa: E402
import claim_artifact_sweep as cas  # noqa: E402
import coordination_merge as cm  # noqa: E402
import jsonl_hygiene as jh  # noqa: E402

NAME = "fresh-eyes-code-features.jsonl"
HEAD = "0123456789abcdef0123456789abcdef01234567"
FILES = ["core/scripts/a.py", "core/scripts/b.sh", "core/scripts/c.md"]
SIGS = {"core/scripts/a.py": "aaaaaaaaaaaa", "core/scripts/b.sh": "bbbbbbbbbbbb", "core/scripts/c.md": "cccccccccccc"}


def sha16(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def fnd(fid, severity, file="core/scripts/a.py", **extra):
    f = {"finding_id": fid, "severity": severity, "body": "BODY TEXT of " + fid, "summary": "SUMMARY of " + fid,
         "evidence": "core/scripts/a.py:12 open(path)", "evidence_snippet": "SNIPPET line",
         "probe_dimension": "error-paths"}
    if file is None:
        f.pop("evidence")
    else:
        f["file"] = file
    f.update(extra)
    return f


class Board:
    """board-post.sh and team-state-update.sh stand-ins; `fail` names the bodies whose post fails."""

    def __init__(self, fail=()):
        self.fail, self.calls = set(fail), []

    def __call__(self, name, *argv, stdin=None):
        self.calls.append(name)
        if name == "team-state-update.sh":
            return 0, "{}", ""
        if stdin in self.fail:
            return 1, "", "boom"
        return 0, "msg-%03d\n" % len(self.calls), ""


@pytest.fixture
def io_mod(tmp_path, monkeypatch):
    """The script imported by path: tmp project root and agent dir, a fake board, logging allowed, no member's
    home, a fixed HEAD."""
    import _paths
    import body_manners
    spec = importlib.util.spec_from_file_location("fec_features_under_test", SCRIPTS / "fresh-eyes-code-io.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    agent = tmp_path / "agents" / "alpha"
    agent.mkdir(parents=True)
    monkeypatch.setattr(mod, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(mod, "_run", Board())
    monkeypatch.setattr(mod, "_head", lambda: HEAD)
    monkeypatch.setattr(_paths, "AGENT_DIR", agent)
    monkeypatch.setattr(body_manners, "body_present", lambda *_a, **_k: False)
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    monkeypatch.setenv("MIND_AGENT", "alpha")
    mod.store = agent / NAME
    mod.tmp = tmp_path
    mod.snap = tmp_path / "sigs.json"
    mod.snap.write_text(json.dumps(SIGS), encoding="utf-8")
    return mod


def publish(mod, capsys, findings, *extra, record=True, name="findings.json"):
    path = mod.tmp / name
    path.write_text(json.dumps(findings), encoding="utf-8")
    argv = ["publish", "--findings-file", str(path), "--source-tag", "g-248-07", "--author", "bravo", *extra]
    if record:
        argv += ["--record-files-json", json.dumps(FILES), "--record-snapshot", str(mod.snap)]
    code = mod.main(argv)
    return code, capsys.readouterr()


def rows_of(path):
    return [json.loads(ln) for ln in Path(path).read_text(encoding="utf-8").splitlines() if ln.strip()]


# --- what is logged ------------------------------------------------------------------------------------------

def test_a_review_logs_one_row_with_every_reviewed_file_and_no_prose(io_mod, capsys):
    code, seen = publish(io_mod, capsys, [fnd("alpha-fec-open-1", "constrains")])
    assert code == 0 and seen.out.splitlines()[:2] == ["alpha-fec-open-1 -> msg-001", "published 1 of 1"]
    assert "NOT LOGGED" not in seen.err
    [row] = rows_of(io_mod.store)
    assert (row["agent"], row["source_tag"], row["reviewed_agent"], row["head"]) == ("alpha", "g-248-07", "bravo",
                                                                                      HEAD)
    assert row["files"] == [{"path": p, "sig": SIGS[p]} for p in FILES] and row["files_why"] is None
    assert row["findings"] == [{
        "id_sha": sha16("alpha-fec-open-1"), "finding_id": "alpha-fec-open-1", "file": "core/scripts/a.py",
        "severity": "constrains", "probe_dimension": "error-paths", "evidence": "core/scripts/a.py:12 open(path)",
        "citation_unverified": False}]
    assert row["zero_finding"] is False and "withheld" not in row
    blob = io_mod.store.read_text(encoding="utf-8")
    assert "BODY TEXT" not in blob and "SUMMARY" not in blob and "SNIPPET" not in blob


def test_a_zero_finding_review_is_labelled_and_keeps_its_files_as_negatives(io_mod, capsys):
    code, _ = publish(io_mod, capsys, [fnd("alpha-fec-no-bugs-1", "informs", file=None)])
    assert code == 0
    [row] = rows_of(io_mod.store)
    assert row["zero_finding"] is True and len(row["files"]) == 3
    assert row["findings"][0]["file"] is None and row["findings"][0]["evidence"] is None


def test_a_finding_the_snippet_check_downgraded_is_marked(io_mod, capsys):
    publish(io_mod, capsys, [fnd("f1", "informs", summary="x (citation unverified)"), fnd("f2", "enables")])
    [row] = rows_of(io_mod.store)
    assert [f["citation_unverified"] for f in row["findings"]] == [True, False]
    assert row["zero_finding"] is False


def test_a_missing_snapshot_gives_the_sentinel_and_no_record_flags_give_no_files(io_mod, capsys):
    io_mod.snap.unlink()
    publish(io_mod, capsys, [fnd("f1", "informs")])
    publish(io_mod, capsys, [fnd("f2", "informs")], record=False)
    first, second = rows_of(io_mod.store)
    assert first["files"] == [{"path": p, "sig": "no-snapshot"} for p in FILES]
    assert first["files_why"].startswith("no usable snapshot at ")
    assert second["files"] == [] and second["files_why"].startswith("no --record-files-json")


def test_a_partial_publish_is_logged_and_keeps_exit_1(io_mod, capsys, monkeypatch):
    monkeypatch.setattr(io_mod, "_run", Board(fail={"BODY TEXT of f2"}))
    code, seen = publish(io_mod, capsys, [fnd("f1", "informs"), fnd("f2", "informs")])
    assert code == 1 and "f2 FAILED (rc 1: boom)" in seen.out and seen.out.splitlines()[-1].startswith("record: not")
    [row] = rows_of(io_mod.store)
    assert [f["finding_id"] for f in row["findings"]] == ["f1", "f2"]


# --- what is not logged twice, or at all ---------------------------------------------------------------------

def test_a_re_publish_or_a_re_post_of_the_failed_finding_alone_writes_no_second_row(io_mod, capsys, monkeypatch):
    monkeypatch.setattr(io_mod, "_run", Board(fail={"BODY TEXT of f2"}))
    assert publish(io_mod, capsys, [fnd("f1", "informs"), fnd("f2", "informs")])[0] == 1
    first = io_mod.store.read_bytes()
    monkeypatch.setattr(io_mod, "_run", Board())
    assert publish(io_mod, capsys, [fnd("f2", "informs")], record=False)[0] == 0   # the documented recovery
    assert publish(io_mod, capsys, [fnd("f1", "informs"), fnd("f2", "informs")])[0] == 0
    assert io_mod.store.read_bytes() == first
    assert publish(io_mod, capsys, [fnd("f3", "informs")])[0] == 0                  # the next review
    assert [len(r["findings"]) for r in rows_of(io_mod.store)] == [2, 1]


def test_a_refused_or_empty_publish_writes_nothing(io_mod, capsys):
    code, seen = publish(io_mod, capsys, [fnd("f1", "invalidates", file=None)])
    assert code == 2 and "REFUSED" in seen.out and "NOT LOGGED" not in seen.err
    assert publish(io_mod, capsys, [])[0] == 2
    assert not io_mod.store.exists()


def test_a_member_s_home_keeps_no_row(io_mod, capsys, monkeypatch):
    import body_manners
    monkeypatch.setattr(body_manners, "body_present", lambda *_a, **_k: True)
    code, seen = publish(io_mod, capsys, [fnd("f1", "informs")])
    assert code == 0 and "NOT LOGGED" not in seen.err and not io_mod.store.exists()


# --- the log changes nothing else ----------------------------------------------------------------------------

def _without_time(out):
    """stdout with the record line's `time` dropped: it is the clock, not the log."""
    lines = out.splitlines()
    if lines and lines[-1].startswith("record: {"):
        rec = json.loads(lines[-1][len("record: "):])
        rec["value"].pop("time")
        lines[-1] = "record: " + json.dumps(rec, sort_keys=True)
    return lines


@pytest.mark.parametrize("record", [True, False], ids=["with-record", "without-record"])
def test_the_log_changes_no_output_and_no_exit_code(io_mod, capsys, monkeypatch, record):
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST")                      # first run: the pytest guard, nothing logged
    monkeypatch.setattr(io_mod, "_run", Board())
    code_plain, plain = publish(io_mod, capsys, [fnd("f1", "constrains")], record=record)
    assert not io_mod.store.exists()
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    monkeypatch.setattr(io_mod, "_run", Board())
    code_logged, logged = publish(io_mod, capsys, [fnd("f1", "constrains")], record=record)
    assert io_mod.store.exists()                                     # positive control: this run did log
    assert code_logged == code_plain == 0
    assert _without_time(logged.out) == _without_time(plain.out) and logged.err == plain.err == ""
    assert (logged.out.splitlines()[-1].startswith("record: {")) is record


def test_a_failed_write_is_one_stderr_line_and_the_result_stands(io_mod, capsys, monkeypatch):
    import _fileops

    def refuse(path, items):
        raise OSError("disk full")

    monkeypatch.setattr(_fileops, "locked_append_jsonl_many", refuse)
    code, seen = publish(io_mod, capsys, [fnd("f1", "informs")], record=False)
    assert code == 0 and seen.out.splitlines() == ["f1 -> msg-001", "published 1 of 1"]
    assert seen.err.splitlines() == [
        "[fresh-eyes-code-io] features NOT LOGGED (OSError: disk full); the lines above stand"]
    monkeypatch.setattr(io_mod, "_run", Board(fail={"BODY TEXT of f2"}))
    code, seen = publish(io_mod, capsys, [fnd("f2", "informs")], record=False)
    assert code == 1 and seen.err.count("features NOT LOGGED") == 1


def test_a_row_that_cannot_be_built_and_no_agent_dir_are_one_stderr_line_each(io_mod, capsys, monkeypatch):
    import _paths

    def broken(*args, **kwargs):
        raise ValueError("bad row")

    real = io_mod.feature_row
    monkeypatch.setattr(io_mod, "feature_row", broken)
    code, seen = publish(io_mod, capsys, [fnd("f1", "informs")])
    assert code == 0 and seen.err.count("features NOT LOGGED (ValueError: bad row)") == 1
    monkeypatch.setattr(io_mod, "feature_row", real)
    monkeypatch.setattr(_paths, "AGENT_DIR", None)
    code, seen = publish(io_mod, capsys, [fnd("f2", "informs")])
    assert code == 0 and seen.err.count("features NOT LOGGED (no agent dir is bound)") == 1


def test_a_malformed_store_is_reported_and_never_appended_to(io_mod, capsys):
    io_mod.store.write_text("{torn\n", encoding="utf-8")
    code, seen = publish(io_mod, capsys, [fnd("f1", "informs")])
    assert code == 0 and io_mod.store.read_text(encoding="utf-8") == "{torn\n"
    assert "1 malformed line(s)" in seen.err and seen.err.count("NOT LOGGED") == 1


def test_head_is_null_when_git_cannot_say(io_mod, monkeypatch):
    spec = importlib.util.spec_from_file_location("fec_head", SCRIPTS / "fresh-eyes-code-io.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    def no_git(*a, **k):
        raise OSError("no git")

    monkeypatch.setattr(mod.subprocess, "run", no_git)
    assert mod._head() is None
    monkeypatch.setattr(mod.subprocess, "run",
                        lambda *a, **k: mod.subprocess.CompletedProcess(a, 128, "", "not a git repository"))
    assert mod._head() is None


# --- withholding and caps ------------------------------------------------------------------------------------

def test_a_key_shaped_evidence_is_withheld_by_name_and_the_rest_of_the_row_stays(io_mod, capsys):
    key = "AKIA" + "A" * 16
    jwt = "eyJ" + "a" * 10 + "." + "b" * 10 + "." + "c" * 10
    publish(io_mod, capsys, [fnd("f1", "constrains", evidence="a.py:3 token " + key),
                             fnd("f2", "informs", evidence="b.sh:9 " + jwt),
                             fnd("f3", "enables")])
    [row] = rows_of(io_mod.store)
    one, two, three = row["findings"]
    assert one["evidence"] is None and one["withheld"] == ["evidence"] and one["file"] == "core/scripts/a.py"
    assert two["evidence"] is None and two["withheld"] == ["evidence"]
    assert three["evidence"] == "core/scripts/a.py:12 open(path)" and "withheld" not in three
    blob = io_mod.store.read_text(encoding="utf-8")
    assert key not in blob and jwt not in blob


def test_a_mail_address_is_replaced_and_a_long_text_is_cut_after_the_whole_check(io_mod, capsys):
    mail = "someone" + "@" + "example.com"
    publish(io_mod, capsys, [fnd("f1", "informs", evidence="c.md:4 owner " + mail),
                             fnd("f2", "informs", evidence="w" * 3000),
                             fnd("f3", "informs", evidence="x" * 990 + " sk-" + "a" * 30)])
    [row] = rows_of(io_mod.store)
    one, two, three = row["findings"]
    assert one["evidence"] == "c.md:4 owner [mail address]" and mail not in io_mod.store.read_text(encoding="utf-8")
    assert len(two["evidence"]) == io_mod.TEXT_CHARS and "withheld" not in two
    assert three["evidence"] is None and three["withheld"] == ["evidence"]


def test_a_withheld_finding_id_still_keys_the_row(io_mod, capsys):
    fid = "alpha-fec-" + "ab" * 25
    publish(io_mod, capsys, [fnd(fid, "informs")])
    publish(io_mod, capsys, [fnd(fid, "informs")])
    [row] = rows_of(io_mod.store)
    assert row["findings"][0]["finding_id"] is None and row["findings"][0]["id_sha"] == sha16(fid)
    assert fid not in io_mod.store.read_text(encoding="utf-8")


# --- the store and its writer --------------------------------------------------------------------------------

def test_store_never_names_a_file_under_pytest_by_default(monkeypatch, tmp_path):
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST", raising=False)
    assert jl.store(tmp_path, NAME) == (None, None)


def test_the_existing_suite_writes_nothing(io_mod, capsys, monkeypatch):
    """test_fresh_eyes_code_io.py runs publish without the opt-in: the pytest guard keeps it a no-op, with no
    stderr line and no git call."""
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST")

    def no_head():
        raise AssertionError("HEAD read under the pytest guard")

    monkeypatch.setattr(io_mod, "_head", no_head)
    code, seen = publish(io_mod, capsys, [fnd("f1", "informs")])
    assert code == 0 and seen.err == "" and not io_mod.store.exists()


def test_the_writer_appends_ascii_lines_the_merge_keeps_byte_for_byte(tmp_path):
    path = tmp_path / NAME
    rows = [{"findings": [{"id_sha": "a1", "evidence": "caf" + chr(0xE9)}]}, {"findings": [{"id_sha": "b2"}]}]
    assert jl.append(path, rows, lambda r: tuple(f["id_sha"] for f in r["findings"])) is None
    blob = path.read_bytes()
    assert all(b < 0x80 for b in blob) and b"\\u00e9" in blob
    assert [json.loads(ln) for ln in blob.splitlines()] == rows
    assert cm._dump_jsonl(rows) == blob
    assert cm.merge_append_only_jsonl(blob, blob) == blob


# --- registration --------------------------------------------------------------------------------------------

def test_the_script_and_the_registrations_name_the_same_file(io_mod):
    assert io_mod.FEATURES_NAME == NAME


@pytest.mark.parametrize("path", ["agents/alpha/" + NAME, "/srv/x/agents/some-future-agent/" + NAME])
def test_the_store_resolves_to_the_append_only_handler(path):
    assert cm.merge_handler_for(path) is cm.merge_append_only_jsonl
    assert cm._HANDLERS[NAME] is cm.merge_append_only_jsonl


def test_only_the_exact_basename_is_registered():
    for near in ("agents/alpha/fresh-eyes-code-features.json", "agents/alpha/fresh-eyes-code-features-2.jsonl"):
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
    for near in ("fresh-eyes-code-features.json", "fresh-eyes-code-features-2.jsonl", "sub/" + NAME):
        assert not _fileops._is_snapshot_blacklisted(agent_base, near), near


def test_the_skill_names_the_log_in_phase_5():
    skill = (REPO / ".claude" / "skills" / "fresh-eyes-code" / "SKILL.md").read_text(encoding="utf-8")
    phase5 = skill.split("## Phase 5: Publish Findings", 1)[1].split("## Phase 5b", 1)[0]
    assert "fresh-eyes-code-features.jsonl" in phase5 and "never read by the loop" in phase5
