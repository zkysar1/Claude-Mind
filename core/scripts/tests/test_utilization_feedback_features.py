"""utilization-feedback.py logs each explicit retrieval verdict with the items it was judged on (item 514).

The log is training data for a later small relevance model: nothing reads it yet. What is pinned here:
  1. one row per manual or all-helpful verdict, after the counters and the manifest write-back, with every
     retrieved item in retrieval order and its label; none for infer, all_noise, all_unknown, a dry run, a goal
     mismatch or a refused verdict
  2. an explicit verdict that supersedes an inferred one logs once, naming what it superseded
  3. a rerun writes no second row, and a row whose (goal_id, manifest_ts) is logged is never appended again
  4. the log never changes stdout, the exit code, the counters or the manifest; a failed write is ONE stderr line
  5. text is capped and a field holding a key-shaped token is withheld by name
  6. the store is agents/<agent>/retrieval-utility-features.jsonl, never written under pytest unless
     GATE_LOG_ALLOW_PYTEST is set, and registered where a new append-only agent-dir JSONL must be

Every run here uses a tmp tree, a tmp manifest and a tmp agent dir.
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _judgment_log as jl  # noqa: E402
import claim_artifact_sweep as cas  # noqa: E402
import coordination_merge as cm  # noqa: E402
import jsonl_hygiene as jh  # noqa: E402

GOAL = "g-514-01"
MANIFEST_TS = "2026-12-25T10:00:00"
NODES = ["node-a", "node-b"]
SUPP = [{"id": "rb-001", "type": "reasoning_bank"}, {"id": "guard-002", "type": "guardrail"},
        {"id": "exp-g-1-01", "type": "experience"}]
NAME = "retrieval-utility-features.jsonl"


def _manifest(**over):
    doc = {
        "schema_version": 3, "goal_id": GOAL, "timestamp": MANIFEST_TS, "categories": ["retrieval", "utilization"],
        "tree_nodes_loaded": list(NODES), "supplementary_items": [dict(s) for s in SUPP],
        "tree_nodes_detail": [{"key": k, "summary": "summary of %s" % k, "distinctive_tokens": [k, "tree"]}
                              for k in NODES],
        "supplementary_detail": [dict(s, summary="text of %s" % s["id"], distinctive_tokens=[s["id"]])
                                 for s in SUPP],
        "utilization_pending": True, "utilization_completed_at": None,
    }
    doc.update(over)
    return doc


@pytest.fixture
def ufb(tmp_path, monkeypatch):
    """The script imported by path, pointed at a tmp tree, manifest and agent dir, logging allowed."""
    spec = importlib.util.spec_from_file_location("ufb_features_under_test", SCRIPTS / "utilization-feedback.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    tree = tmp_path / "knowledge" / "tree" / "_tree.yaml"
    tree.parent.mkdir(parents=True)
    tree.write_text(yaml.safe_dump({"nodes": {k: {} for k in NODES}}), encoding="utf-8")
    session = tmp_path / "retrieval-session.json"
    session.write_text(json.dumps(_manifest()), encoding="utf-8")
    agent = tmp_path / "agents" / "alpha"
    agent.mkdir(parents=True)
    mod.recorded = []
    monkeypatch.setattr(mod, "TREE_PATH", tree)
    monkeypatch.setattr(mod, "SESSION_PATH", session)
    monkeypatch.setattr(mod, "AGENT_DIR", agent)
    monkeypatch.setattr(mod, "WORLD_DIR", tmp_path / "world")
    monkeypatch.setattr(mod, "META_DIR", None)
    monkeypatch.setattr(mod, "TREE_LOCK_RETRY_WAITS_SECONDS", (0, 0, 0))
    monkeypatch.setattr(mod, "increment_supplementary",
                        lambda item_id, item_type, field: mod.recorded.append((item_id, field)))
    monkeypatch.setattr(mod, "_flush_experience_spool", lambda: None)
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    mod.store = agent / NAME
    return mod


def run(mod, monkeypatch, capsys, *argv):
    monkeypatch.setattr(sys, "argv", ["utilization-feedback.py", "--goal", GOAL] + list(argv))
    try:
        mod.main()
        rc = 0
    except SystemExit as exc:
        rc = exc.code or 0
    return rc, capsys.readouterr()


def rows_of(path):
    return [json.loads(ln) for ln in Path(path).read_text(encoding="utf-8").splitlines() if ln.strip()]


# --- what is logged ------------------------------------------------------------------------------------------

def test_a_manual_verdict_logs_one_row_with_every_item_labelled_in_retrieval_order(ufb, monkeypatch, capsys):
    rc, seen = run(ufb, monkeypatch, capsys, "--helpful", "node-b,guard-002")
    assert rc == 0 and seen.err.count("NOT LOGGED") == 0
    [row] = rows_of(ufb.store)
    assert (row["agent"], row["goal_id"], row["manifest_ts"], row["schema_version"]) == ("alpha", GOAL, MANIFEST_TS, 3)
    assert (row["method"], row["superseded"], row["inference_stats"], row["unmatched_helpful"]) == ("manual", None, None, 0)
    assert row["categories"] == ["retrieval", "utilization"]
    assert [(i["id"], i["type"], i["position"], i["helpful"]) for i in row["items"]] == [
        ("node-a", "tree_node", 0, False), ("node-b", "tree_node", 1, True),
        ("rb-001", "reasoning_bank", 2, False), ("guard-002", "guardrail", 3, True),
        ("exp-g-1-01", "experience", 4, False)]
    assert row["items"][1]["summary"] == "summary of node-b" and row["items"][1]["distinctive_tokens"] == ["node-b", "tree"]
    assert row["items"][3]["summary"] == "text of guard-002"


def test_a_member_s_home_keeps_no_row(ufb, monkeypatch, capsys):
    """The rows would never leave the home, and knowledge_erase.sweep doesn't reach them: what a member
    asked to forget would stay here in its own words."""
    import body_manners
    monkeypatch.setattr(body_manners, "body_present", lambda *_a, **_k: True)
    rc, seen = run(ufb, monkeypatch, capsys, "--helpful", "node-b,guard-002")
    assert rc == 0 and "NOT LOGGED" not in seen.err
    assert not ufb.store.exists()


def test_all_helpful_labels_every_item_and_a_partial_overlap_counts_its_unmatched_ids(ufb, monkeypatch, capsys):
    assert run(ufb, monkeypatch, capsys, "--all-helpful")[0] == 0
    [row] = rows_of(ufb.store)
    assert row["method"] == "all_helpful" and all(i["helpful"] for i in row["items"]) and len(row["items"]) == 5
    ufb.SESSION_PATH.write_text(json.dumps(_manifest(timestamp="2026-12-25T11:00:00")), encoding="utf-8")
    assert run(ufb, monkeypatch, capsys, "--helpful", "rb-001,rb-404,guard-404")[0] == 0
    second = rows_of(ufb.store)[1]
    assert second["unmatched_helpful"] == 2 and [i["id"] for i in second["items"] if i["helpful"]] == ["rb-001"]


@pytest.mark.parametrize("argv", [["--all-noise"], ["--all-unknown"], ["--helpful", "node-a", "--dry-run"],
                                  ["--all-helpful", "--dry-run"]])
def test_no_row_for_a_non_explicit_method_or_a_dry_run(ufb, monkeypatch, capsys, argv):
    assert run(ufb, monkeypatch, capsys, *argv)[0] == 0
    assert not ufb.store.exists()


def test_no_row_for_infer_a_goal_mismatch_or_a_refused_verdict(ufb, monkeypatch, capsys):
    monkeypatch.setattr(ufb, "infer_feedback", lambda s, confidence: ({"node-a"}, {"node-b"}, set(), {"helpful": 1}))
    assert run(ufb, monkeypatch, capsys, "--infer")[0] == 0
    assert not ufb.store.exists()
    ufb.SESSION_PATH.write_text(json.dumps(_manifest(goal_id="g-other-01")), encoding="utf-8")
    rc, seen = run(ufb, monkeypatch, capsys, "--helpful", "node-a")
    assert rc == 0 and json.loads(seen.out)["status"] == "goal_mismatch" and not ufb.store.exists()
    ufb.SESSION_PATH.write_text(json.dumps(_manifest()), encoding="utf-8")
    assert run(ufb, monkeypatch, capsys, "--helpful", "rb-404")[0] == 5           # refused: no manifest overlap
    assert not ufb.store.exists()


def test_an_explicit_verdict_superseding_infer_logs_once_and_names_what_it_superseded(ufb, monkeypatch, capsys):
    monkeypatch.setattr(ufb, "infer_feedback", lambda s, confidence: (set(), {"node-a"}, set(), {"helpful": 0}))
    assert run(ufb, monkeypatch, capsys, "--infer")[0] == 0
    assert run(ufb, monkeypatch, capsys, "--helpful", "rb-001")[0] == 0
    [row] = rows_of(ufb.store)
    assert (row["method"], row["superseded"], row["inference_stats"]) == ("manual", "infer", {"helpful": 0})
    assert [i["id"] for i in row["items"] if i["helpful"]] == ["rb-001"]


def test_a_rerun_writes_nothing_new_and_a_logged_key_is_never_appended_again(ufb, monkeypatch, capsys, tmp_path):
    assert run(ufb, monkeypatch, capsys, "--helpful", "node-a")[0] == 0
    first = ufb.store.read_bytes()
    rc, seen = run(ufb, monkeypatch, capsys, "--helpful", "node-a")
    assert rc == 0 and json.loads(seen.out)["status"] == "already_processed"
    assert ufb.store.read_bytes() == first
    row = rows_of(ufb.store)[0]
    assert jl.append(ufb.store, [dict(row, ts="later")], lambda r: (r["goal_id"], r["manifest_ts"])) is None
    assert ufb.store.read_bytes() == first


# --- the log changes nothing else ----------------------------------------------------------------------------

def _state(mod):
    session = json.loads(mod.SESSION_PATH.read_text(encoding="utf-8"))
    session.pop("utilization_completed_at")
    nodes = yaml.safe_load(mod.TREE_PATH.read_text(encoding="utf-8"))["nodes"]
    return session, nodes, list(mod.recorded)


def test_the_log_changes_no_output_no_counter_no_manifest_and_no_exit_code(ufb, monkeypatch, capsys):
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST")                     # first run: the pytest guard, nothing logged
    rc_plain, plain = run(ufb, monkeypatch, capsys, "--helpful", "node-b,guard-002")
    state_plain = _state(ufb)
    assert not ufb.store.exists()
    ufb.SESSION_PATH.write_text(json.dumps(_manifest()), encoding="utf-8")
    ufb.TREE_PATH.write_text(yaml.safe_dump({"nodes": {k: {} for k in NODES}}), encoding="utf-8")
    ufb.recorded.clear()
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    rc_logged, logged = run(ufb, monkeypatch, capsys, "--helpful", "node-b,guard-002")
    assert ufb.store.exists()                                        # positive control: this run did log
    assert rc_logged == rc_plain == 0
    assert logged.out == plain.out and logged.err == plain.err
    assert _state(ufb) == state_plain


def test_a_failed_write_is_one_stderr_line_and_the_feedback_stands(ufb, monkeypatch, capsys):
    import _fileops

    def refuse(path, items):
        raise OSError("disk full")

    monkeypatch.setattr(_fileops, "locked_append_jsonl_many", refuse)
    rc, seen = run(ufb, monkeypatch, capsys, "--helpful", "node-a")
    assert rc == 0 and json.loads(seen.out)["status"] == "completed"
    lines = [ln for ln in seen.err.splitlines() if "features" in ln]
    assert lines == ["[utilization-feedback] features NOT LOGGED (OSError: disk full); the feedback above stands"]
    assert seen.err.splitlines()[-1] == lines[0]
    assert json.loads(ufb.SESSION_PATH.read_text(encoding="utf-8"))["utilization_method"] == "manual"


def test_a_row_that_cannot_be_built_is_one_stderr_line_too(ufb, monkeypatch, capsys):
    def broken(*args):
        raise ValueError("bad manifest")

    monkeypatch.setattr(ufb, "feature_row", broken)
    rc, seen = run(ufb, monkeypatch, capsys, "--helpful", "node-a")
    assert rc == 0 and json.loads(seen.out)["status"] == "completed"
    assert seen.err.count("features NOT LOGGED (ValueError: bad manifest)") == 1


def test_a_malformed_store_is_reported_and_never_appended_to(ufb, monkeypatch, capsys):
    ufb.store.write_text("{torn\n", encoding="utf-8")
    rc, seen = run(ufb, monkeypatch, capsys, "--helpful", "node-a")
    assert rc == 0 and ufb.store.read_text(encoding="utf-8") == "{torn\n"
    assert "1 malformed line(s)" in seen.err and seen.err.count("NOT LOGGED") == 1


# --- caps and withholding ------------------------------------------------------------------------------------

def test_text_is_capped_and_a_key_shaped_field_is_withheld_by_name(ufb):
    long_summary = "x" * 1000
    key = "AKIA" + "A" * 16
    session = _manifest(categories=["q" * 500] * 15)
    session["supplementary_detail"][0].update(summary=long_summary, distinctive_tokens=["t%d" % n for n in range(40)])
    session["supplementary_detail"][1].update(summary="rotate " + key)
    session["tree_nodes_detail"][0].update(distinctive_tokens=["sha", "a" * 41])
    row = ufb.feature_row(session, "manual", None, {"rb-001"})
    rb, guard, node = row["items"][2], row["items"][3], row["items"][0]
    assert len(rb["summary"]) == ufb.SUMMARY_CHARS and len(rb["distinctive_tokens"]) == ufb.TOKENS_MAX
    assert len(row["categories"]) == ufb.CATEGORIES_MAX and all(len(c) == ufb.CATEGORY_CHARS for c in row["categories"])
    assert guard["summary"] is None and guard["withheld"] == ["summary"] and guard["distinctive_tokens"] == ["guard-002"]
    assert node["distinctive_tokens"] is None and node["withheld"] == ["distinctive_tokens"]
    assert key not in json.dumps(row) and "withheld" not in rb and "withheld" not in row
    plain = ufb.feature_row(_manifest(categories="one, two"), "manual", None, set())
    assert plain["categories"] == "one, two"


def test_the_whole_text_is_checked_so_a_cut_cannot_leave_half_a_key(ufb):
    """Cut first and the part of a key or of a hex run that stays under the cap passes the check."""
    session = _manifest(categories=["z" * 180 + " " + "f" * 50])
    session["supplementary_detail"][0].update(summary="x" * 230 + " sk-" + "a" * 30)
    session["supplementary_detail"][1].update(summary="y" * 200 + " " + "ab" * 30)
    row = ufb.feature_row(session, "manual", None, set())
    rb, guard = row["items"][2], row["items"][3]
    assert rb["summary"] is None and rb["withheld"] == ["summary"]
    assert guard["summary"] is None and guard["withheld"] == ["summary"]
    assert row["categories"] is None and row["withheld"] == ["categories"]


def test_an_item_missing_from_the_detail_lists_is_logged_with_null_text(ufb):
    session = _manifest(tree_nodes_detail=None, supplementary_detail=[])
    row = ufb.feature_row(session, "all_helpful", None, set())
    assert [(i["id"], i["summary"], i["distinctive_tokens"], i["helpful"]) for i in row["items"]][:2] == [
        ("node-a", None, None, True), ("node-b", None, None, True)]


# --- the store and its writer --------------------------------------------------------------------------------

def test_store_never_names_a_file_under_pytest_by_default(monkeypatch, tmp_path):
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST", raising=False)
    assert jl.store(tmp_path, NAME) == (None, None)
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    assert jl.store(tmp_path / "agents" / "alpha", NAME) == (tmp_path / "agents" / "alpha" / NAME, None)
    assert jl.store(None, NAME) == (None, "no agent dir is bound")


def test_no_agent_dir_is_one_stderr_line(ufb, monkeypatch, capsys):
    monkeypatch.setattr(ufb, "AGENT_DIR", None)
    rc, seen = run(ufb, monkeypatch, capsys, "--helpful", "node-a")
    assert rc == 0 and seen.err.count("features NOT LOGGED (no agent dir is bound)") == 1


def test_the_writer_appends_ascii_lines_the_merge_keeps_byte_for_byte(monkeypatch, tmp_path):
    path = tmp_path / NAME
    rows = [{"goal_id": "g-1-01", "manifest_ts": "t1", "items": [{"summary": "caf" + chr(0xE9)}]},
            {"goal_id": "g-1-02", "manifest_ts": "t2", "items": []}]
    assert jl.append(path, rows, lambda r: (r["goal_id"], r["manifest_ts"])) is None
    blob = path.read_bytes()
    assert all(b < 0x80 for b in blob) and b"\\u00e9" in blob
    assert [json.loads(ln) for ln in blob.splitlines()] == rows
    assert cm._dump_jsonl(rows) == blob
    assert cm.merge_append_only_jsonl(blob, blob) == blob


# --- registration --------------------------------------------------------------------------------------------

def test_the_script_and_the_registrations_name_the_same_file(ufb):
    assert ufb.FEATURES_NAME == NAME


@pytest.mark.parametrize("path", ["agents/alpha/" + NAME, "/srv/x/agents/some-future-agent/" + NAME])
def test_the_store_resolves_to_the_append_only_handler(path):
    assert cm.merge_handler_for(path) is cm.merge_append_only_jsonl
    assert cm._HANDLERS[NAME] is cm.merge_append_only_jsonl


def test_only_the_exact_basename_is_registered():
    for near in ("agents/alpha/retrieval-utility-features.json", "agents/alpha/retrieval-utility-features-2.jsonl"):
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
    """guard-2415: locked_append_jsonl_many calls save_history on every append. Predicate-level, as the
    capture-evictions pin in test_fileops_snapshot_blacklist_and_gzip.py: the path need not exist."""
    import _fileops
    from _paths import agents_root
    agent_base = agents_root() / "nonexistent-test-agent"
    assert _fileops._classify_base(agent_base) == "agent", "positive control: the wrong blacklist key is tested"
    assert _fileops._is_snapshot_blacklisted(agent_base, NAME)
    for near in ("retrieval-utility-features.json", "retrieval-utility-features-2.jsonl", "sub/" + NAME):
        assert not _fileops._is_snapshot_blacklisted(agent_base, near), near
