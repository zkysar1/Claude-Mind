"""board_triage.py dispose logs each disposition that landed with the post it was given to (item 515).

The log is training data for a later small model: nothing reads it yet. What is pinned here:
  1. one row per FYI, DO_NOW, GOAL or NOTED_NOT_FILING that landed, with what scan showed of the post and the
     disposition's flags; none for a refusal, an OVER_BUDGET, a failed step or a missing post
  2. a peer deployment's post keeps text_sha and text_chars, never its text
  3. a rerun on the same post writes no second row
  4. the log never changes stdout, the exit code or the side effects; a failed write is ONE stderr line
  5. text is checked whole, then capped, and a field holding a key-shaped token is withheld by name
  6. the store is agents/<agent>/board-triage-features.jsonl, never written under pytest unless
     GATE_LOG_ALLOW_PYTEST is set, and registered where a new append-only agent-dir JSONL must be

Every run here uses an injected io, a planted post and a tmp agent dir; no live board or agent dir is touched.
"""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _judgment_log as jl  # noqa: E402
import board_triage  # noqa: E402
import claim_artifact_sweep as cas  # noqa: E402
import coordination_merge as cm  # noqa: E402
import jsonl_hygiene as jh  # noqa: E402

NAME = "board-triage-features.jsonl"
AGENT = "zeta"


def _post(msg_id="msg-20261225-100000-bravo-1", author="bravo", ptype="status", text="the gate log is green",
          tags=("zeta",), hours_old=2.0, **extra):
    post = {"id": msg_id, "author": author, "type": ptype, "text": text, "tags": list(tags),
            "timestamp": (datetime.now() - timedelta(hours=hours_old)).strftime("%Y-%m-%dT%H:%M:%S")}
    post.update(extra)
    return post


class IO:
    """The dispose side-effect seam: records every call, never touches the board."""

    def __init__(self, fail_reply=False):
        self.calls, self.fail_reply = [], fail_reply

    def as_dict(self):
        def mark(channel, msg_id):
            self.calls.append(("handled", msg_id))

        def reply(channel, reply_to, text):
            if self.fail_reply:
                raise OSError("board down")
            self.calls.append(("reply", reply_to, text))

        def file_goal(body):
            self.calls.append(("file_goal", body.get("title")))
            return "g-515-07"

        def find_goal(origin):
            return None

        def goal_status(goal_id):
            return "pending"

        def note_goal(goal_id, msg_id, text):
            self.calls.append(("note", goal_id))
            return True

        return {"mark_handled": mark, "post_reply": reply, "file_goal": file_goal, "find_goal": find_goal,
                "goal_status": goal_status, "note_goal": note_goal}


@pytest.fixture
def bt(tmp_path, monkeypatch):
    """board_triage pointed at a tmp agent dir and tmp session state, logging allowed."""
    agent = tmp_path / "agents" / AGENT
    agent.mkdir(parents=True)
    state = tmp_path / "agent-state"
    state.mkdir()
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    monkeypatch.setattr(board_triage, "_features_agent_root", lambda a: agent)
    monkeypatch.setattr(board_triage, "_spool_path", lambda a: state / "spool.jsonl")
    monkeypatch.setattr(board_triage, "_budget_path", lambda a: state / "budget.json")
    monkeypatch.setattr(board_triage, "_takeover_records", lambda: ([], 4.0))
    monkeypatch.setattr(board_triage, "_get_local_roster", lambda: {"alpha", "bravo", "zeta"})
    monkeypatch.setattr(board_triage, "_get_environment_id", lambda: "local-env")
    monkeypatch.setattr(board_triage, "_append_diary", lambda *a, **k: True)
    ns = SimpleNamespace(store=agent / NAME, io=IO(), tmp=tmp_path)
    monkeypatch.setattr(board_triage, "_real_io", lambda agent=None: ns.io.as_dict())
    return ns


def dispose(bt, monkeypatch, capsys, post, *flags):
    monkeypatch.setattr(board_triage, "_read_post_by_id", lambda channel, msg_id, since: post)
    args = board_triage._build_parser().parse_args(["dispose", "--msg-id", post["id"]] + list(flags))
    try:
        board_triage._cmd_dispose(args, AGENT)
        rc = 0
    except SystemExit as exc:
        rc = exc.code or 0
    return rc, capsys.readouterr()


def rows_of(path):
    return [json.loads(ln) for ln in Path(path).read_text(encoding="utf-8").splitlines() if ln.strip()]


def _file(bt, name, text):
    path = bt.tmp / name
    path.write_text(text, encoding="utf-8")
    return str(path)


# --- what is logged ------------------------------------------------------------------------------------------

def test_an_fyi_logs_one_row_with_what_scan_showed_of_the_post(bt, monkeypatch, capsys):
    post = _post(reply_to="msg-20261224-090000-zeta-4", tags=["zeta", "expires:2026-12-30T00:00:00"])
    rc, seen = dispose(bt, monkeypatch, capsys, post, "--disposition", "FYI")
    assert rc == 0 and "NOT LOGGED" not in seen.err
    [row] = rows_of(bt.store)
    assert (row["agent"], row["msg_id"], row["channel"], row["disposition"]) == (
        AGENT, post["id"], "coordination", "FYI")
    assert (row["touches"], row["covers"], row["goal_id"], row["priority"], row["reason"]) == (
        None, None, None, None, None)
    card = row["post"]
    assert (card["type"], card["author"], card["is_peer"], card["work_ask"], card["cc_only"]) == (
        "status", "bravo", False, False, False)
    assert card["tags"] == ["zeta", "expires:2026-12-30T00:00:00"] and card["deadline"] == "2026-12-30T00:00:00"
    assert card["reply_to"] == "msg-20261224-090000-zeta-4" and 1.9 < card["age_hours"] < 2.2
    assert card["text"] == "the gate log is green" and card["text_chars"] == 21 and len(card["text_sha"]) == 16
    assert "withheld" not in card and "withheld" not in row


def test_a_member_s_home_keeps_no_row(bt, monkeypatch, capsys):
    import body_manners
    monkeypatch.setattr(body_manners, "body_present", lambda *_a, **_k: True)
    rc, seen = dispose(bt, monkeypatch, capsys, _post(), "--disposition", "FYI")
    assert rc == 0 and "NOT LOGGED" not in seen.err and not bt.store.exists()


def test_each_disposition_carries_its_own_flags(bt, monkeypatch, capsys):
    reply = _file(bt, "reply.txt", "answered from the records")
    note = _file(bt, "note.txt", "covered here")
    desc = _file(bt, "desc.txt", "what to do")
    ask = dict(ptype="request", tags=["requires_action_by:zeta"])
    assert dispose(bt, monkeypatch, capsys, _post("msg-a", **ask), "--disposition", "DO_NOW",
                   "--touches", "Records", "--reply-file", reply)[0] == 0
    assert dispose(bt, monkeypatch, capsys, _post("msg-b", **ask), "--disposition", "GOAL",
                   "--covers", "g-515-02", "--note-file", note)[0] == 0
    assert dispose(bt, monkeypatch, capsys, _post("msg-c", **ask), "--disposition", "GOAL",
                   "--title", "Answer the ask", "--description-file", desc, "--priority", "HIGH",
                   "--aspiration", "asp-515")[0] == 0
    assert dispose(bt, monkeypatch, capsys, _post("msg-d"), "--disposition", "NOTED_NOT_FILING",
                   "--reason", "already tracked elsewhere")[0] == 0
    got = {r["msg_id"]: r for r in rows_of(bt.store)}
    assert [r["disposition"] for r in got.values()] == ["DO_NOW", "GOAL", "GOAL", "NOTED_NOT_FILING"]
    assert got["msg-a"]["touches"] == ["records"] and got["msg-a"]["post"]["work_ask"] is True
    assert (got["msg-b"]["covers"], got["msg-b"]["goal_id"], got["msg-b"]["priority"]) == ("g-515-02", "g-515-02", None)
    assert (got["msg-c"]["covers"], got["msg-c"]["goal_id"], got["msg-c"]["priority"]) == (None, "g-515-07", "HIGH")
    assert got["msg-d"]["reason"] == "already tracked elsewhere" and got["msg-d"]["touches"] is None


def test_a_cc_only_post_is_marked_so(bt, monkeypatch, capsys):
    post = _post(ptype="request", tags=["requires_action_by:alpha"])
    assert dispose(bt, monkeypatch, capsys, post, "--disposition", "FYI")[0] == 0
    card = rows_of(bt.store)[0]["post"]
    assert card["work_ask"] is True and card["cc_only"] is True


def test_no_row_for_a_refusal_an_over_budget_a_failed_step_or_a_missing_post(bt, monkeypatch, capsys):
    reply = _file(bt, "reply.txt", "answered")
    peer_ask = _post(author="alpha@other-env", ptype="request", tags=["requires_action_by:zeta"])
    assert dispose(bt, monkeypatch, capsys, peer_ask, "--disposition", "FYI")[0] == 2           # peer ask: GOAL
    ask = _post(ptype="request", tags=["requires_action_by:zeta"])
    assert dispose(bt, monkeypatch, capsys, ask, "--disposition", "DO_NOW", "--reply-file", reply)[0] == 2
    assert dispose(bt, monkeypatch, capsys, ask, "--disposition", "NOTED_NOT_FILING")[0] == 2   # no --reason
    board_triage.write_budget(AGENT, {"iteration_id": "it-1", "do_now_used": board_triage.DO_NOW_BUDGET,
                                      "updated": datetime.now().strftime("%Y-%m-%dT%H:%M:%S")})
    assert dispose(bt, monkeypatch, capsys, ask, "--disposition", "DO_NOW", "--touches", "records",
                   "--reply-file", reply)[0] == 3                                              # OVER_BUDGET
    board_triage.write_budget(AGENT, board_triage._empty_budget())
    bt.io.fail_reply = True
    assert dispose(bt, monkeypatch, capsys, ask, "--disposition", "DO_NOW", "--touches", "records",
                   "--reply-file", reply)[0] == 1                                              # the step failed
    monkeypatch.setattr(board_triage, "_read_post_by_id", lambda channel, msg_id, since: None)
    args = board_triage._build_parser().parse_args(["dispose", "--msg-id", "msg-x", "--disposition", "FYI"])
    with pytest.raises(SystemExit) as exc:
        board_triage._cmd_dispose(args, AGENT)
    assert exc.value.code == 1
    assert not bt.store.exists()


def test_a_peer_post_keeps_only_its_text_sha(bt, monkeypatch, capsys):
    post = _post(author="alpha@other-env", ptype="status", text="a peer world's words")
    assert dispose(bt, monkeypatch, capsys, post, "--disposition", "FYI")[0] == 0
    [row] = rows_of(bt.store)
    card = row["post"]
    assert card["is_peer"] is True and card["text"] is None and card["withheld"] == ["text"]
    assert card["text_chars"] == len("a peer world's words") and len(card["text_sha"]) == 16
    assert "peer world" not in json.dumps(row)
    local = board_triage.feature_row(_post(text="a peer world's words"), _args("FYI"), AGENT, {})
    assert local["post"]["text_sha"] == card["text_sha"]                     # the same text, the same sha


def test_a_rerun_writes_nothing_new(bt, monkeypatch, capsys):
    post = _post()
    assert dispose(bt, monkeypatch, capsys, post, "--disposition", "FYI")[0] == 0
    first = bt.store.read_bytes()
    assert dispose(bt, monkeypatch, capsys, post, "--disposition", "NOTED_NOT_FILING", "--reason", "again")[0] == 0
    assert bt.store.read_bytes() == first


# --- the log changes nothing else ----------------------------------------------------------------------------

def test_the_log_changes_no_output_no_side_effect_and_no_exit_code(bt, monkeypatch, capsys):
    reply = _file(bt, "reply.txt", "answered from the records")
    flags = ["--disposition", "DO_NOW", "--touches", "records", "--reply-file", reply]
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST")                     # first run: the pytest guard, nothing logged
    rc_plain, plain = dispose(bt, monkeypatch, capsys, _post(ptype="request"), *flags)
    calls_plain = list(bt.io.calls)
    assert not bt.store.exists()
    board_triage.write_budget(AGENT, board_triage._empty_budget())
    bt.io.calls.clear()
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    rc_logged, logged = dispose(bt, monkeypatch, capsys, _post(ptype="request"), *flags)
    assert bt.store.exists()                                        # positive control: this run did log
    assert rc_logged == rc_plain == 0
    assert logged.out == plain.out and logged.err == plain.err
    assert bt.io.calls == calls_plain


def test_a_failed_write_is_one_stderr_line_after_the_json(bt, monkeypatch, capsys):
    import _fileops

    def refuse(path, items):
        raise OSError("disk full")

    monkeypatch.setattr(_fileops, "locked_append_jsonl_many", refuse)
    rc, seen = dispose(bt, monkeypatch, capsys, _post(), "--disposition", "FYI")
    assert rc == 0 and json.loads(seen.out)["disposition"] == "FYI"
    lines = [ln for ln in seen.err.splitlines() if "features" in ln]
    assert lines == ["[board-triage] features NOT LOGGED (OSError: disk full); the disposition above stands"]
    assert seen.err.splitlines()[-1] == lines[0]
    assert ("handled", _post()["id"]) in bt.io.calls


def test_a_row_that_cannot_be_built_and_an_unusable_agent_name_are_one_stderr_line_each(bt, monkeypatch, capsys):
    def broken(*args, **kwargs):
        raise ValueError("bad post")

    monkeypatch.setattr(board_triage, "feature_row", broken)
    rc, seen = dispose(bt, monkeypatch, capsys, _post(), "--disposition", "FYI")
    assert rc == 0 and seen.err.count("features NOT LOGGED (ValueError: bad post)") == 1
    monkeypatch.undo()
    with pytest.raises(ValueError):
        board_triage._features_agent_root("../alpha")
    with pytest.raises(ValueError):
        board_triage._features_agent_root("")


def test_a_malformed_store_is_reported_and_never_appended_to(bt, monkeypatch, capsys):
    bt.store.write_text("{torn\n", encoding="utf-8")
    rc, seen = dispose(bt, monkeypatch, capsys, _post(), "--disposition", "FYI")
    assert rc == 0 and bt.store.read_text(encoding="utf-8") == "{torn\n"
    assert "1 malformed line(s)" in seen.err and seen.err.count("NOT LOGGED") == 1


# --- caps and withholding ------------------------------------------------------------------------------------

def _args(disposition, **over):
    base = dict(disposition=disposition, channel="coordination", touches=None, covers=None,
                priority="MEDIUM", reason=None)
    base.update(over)
    return SimpleNamespace(**base)


def test_text_is_capped_and_a_key_shaped_field_is_withheld_by_name(bt):
    key = "AKIA" + "A" * 16
    post = _post(text="w" * 5000, tags=["t%d" % n for n in range(30)] + ["x" * 500])
    row = board_triage.feature_row(post, _args("FYI"), AGENT, {})
    card = row["post"]
    assert len(card["text"]) == board_triage.TEXT_CHARS and card["text_chars"] == 5000
    assert len(card["tags"]) == board_triage.TAGS_MAX
    secret = board_triage.feature_row(_post(text="rotate " + key, tags=["zeta", key]),
                                      _args("NOTED_NOT_FILING", reason="saw " + key), AGENT, {})
    assert secret["post"]["text"] is None and secret["post"]["tags"] is None
    assert secret["post"]["withheld"] == ["tags", "text"] and secret["reason"] is None
    assert secret["withheld"] == ["reason"] and key not in json.dumps(secret)
    long_reason = board_triage.feature_row(_post(), _args("NOTED_NOT_FILING", reason="r" * 900), AGENT, {})
    assert len(long_reason["reason"]) == board_triage.REASON_CHARS


def test_the_whole_text_is_checked_so_a_cut_cannot_leave_half_a_key(bt):
    post = _post(text="x" * 1990 + " sk-" + "a" * 30)
    row = board_triage.feature_row(post, _args("FYI"), AGENT, {})
    assert row["post"]["text"] is None and row["post"]["withheld"] == ["text"]
    hexed = board_triage.feature_row(_post(text="y" * 1980 + " " + "ab" * 30), _args("FYI"), AGENT, {})
    assert hexed["post"]["text"] is None


def test_an_undated_post_has_no_age_rather_than_a_zero(bt):
    post = _post()
    post.pop("timestamp")
    assert board_triage.feature_row(post, _args("FYI"), AGENT, {})["post"]["age_hours"] is None


# --- the store and its writer --------------------------------------------------------------------------------

def test_store_never_names_a_file_under_pytest_by_default(monkeypatch, tmp_path):
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST", raising=False)
    assert jl.store(tmp_path, NAME) == (None, None)


def test_the_store_is_the_named_agent_s_dir(monkeypatch):
    from _paths import agent_dir
    assert board_triage._features_agent_root(AGENT) == agent_dir(AGENT)


def test_the_writer_appends_ascii_lines_the_merge_keeps_byte_for_byte(tmp_path):
    path = tmp_path / NAME
    rows = [{"msg_id": "msg-1", "agent": AGENT, "post": {"text": "caf" + chr(0xE9)}},
            {"msg_id": "msg-2", "agent": AGENT, "post": {"text": ""}}]
    assert jl.append(path, rows, lambda r: (r["msg_id"], r["agent"])) is None
    blob = path.read_bytes()
    assert all(b < 0x80 for b in blob) and b"\\u00e9" in blob
    assert [json.loads(ln) for ln in blob.splitlines()] == rows
    assert cm._dump_jsonl(rows) == blob
    assert cm.merge_append_only_jsonl(blob, blob) == blob


# --- registration --------------------------------------------------------------------------------------------

def test_the_script_and_the_registrations_name_the_same_file():
    assert board_triage.FEATURES_NAME == NAME


@pytest.mark.parametrize("path", ["agents/alpha/" + NAME, "/srv/x/agents/some-future-agent/" + NAME])
def test_the_store_resolves_to_the_append_only_handler(path):
    assert cm.merge_handler_for(path) is cm.merge_append_only_jsonl
    assert cm._HANDLERS[NAME] is cm.merge_append_only_jsonl


def test_only_the_exact_basename_is_registered():
    for near in ("agents/alpha/board-triage-features.json", "agents/alpha/board-triage-features-2.jsonl"):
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
    for near in ("board-triage-features.json", "board-triage-features-2.jsonl", "sub/" + NAME):
        assert not _fileops._is_snapshot_blacklisted(agent_base, near), near
