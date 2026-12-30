"""decision-rules-append.py logs each Phase 8e verdict with the goal and node it came from (item 542).

The log is training data for a later small model: nothing reads it yet. What is pinned here:
  1. one row per call that reached a verdict: no rule, appended, skipped (duplicate or malformed) and refused;
     none on --dry-run, invalid JSON, a non-object payload or a missing node
  2. the node's existing rules are a count and 16-hex hashes, never their text; a node that could not be read
     is node_read false with null fields, never an empty list
  3. a rerun for the same goal, node, rules and node rules writes no second row; a verdict after the node's
     rules changed, or a re-run on another node, does (item 553), including a rule rewritten in place (same
     count) and a rule added past the hash cap (same hashes), so the key needs both halves (item 559)
  4. the log never changes stdout, the exit code or the node write; a failed write is ONE stderr line
  5. rule text is checked whole, then capped, and a key-shaped rule is withheld by name
  6. the store is agents/<agent>/decision-rule-features.jsonl, never written under pytest unless
     GATE_LOG_ALLOW_PYTEST is set or in a member's home, and registered where a new append-only agent-dir
     JSONL must be

Every run here is in-process with a tmp node and a tmp agent dir; no live tree or agent dir is touched.
"""
import hashlib
import importlib.util
import io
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

NAME = "decision-rule-features.jsonl"
OLD_A = "- IF a probe returns zero THEN positive-control it before believing it — source: g-000-00"
OLD_B = "- IF a deploy retries more than three times THEN stop and read the log — source: g-000-01"
NODE = "---\ntopic: \"Test Node\"\n---\n\n# Test Node\n\nBody.\n\n## Decision Rules\n\n%s\n%s\n" % (OLD_A, OLD_B)
NEW = {"if": "a cache read comes back empty", "then": "check the backend before trusting it"}
DUP = {"if": "a probe returns zero", "then": "positive-control it before believing it"}


def sha16(text):
    return hashlib.sha256(text if isinstance(text, bytes) else text.encode("utf-8")).hexdigest()[:16]


@pytest.fixture
def dra(tmp_path, monkeypatch):
    """The script imported by path, pointed at a tmp agent dir and node, logging allowed, no member's home."""
    import body_manners
    spec = importlib.util.spec_from_file_location("dra_features_under_test", SCRIPTS / "decision-rules-append.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    agent = tmp_path / "agents" / "alpha"
    agent.mkdir(parents=True)
    monkeypatch.setattr(mod, "AGENT_DIR", agent)
    monkeypatch.setattr(mod, "_stamp_front_matter", lambda p: None)
    monkeypatch.setattr(body_manners, "body_present", lambda *_a, **_k: False)
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    monkeypatch.delenv("MIND_SID", raising=False)
    mod.store = agent / NAME
    mod.node = tmp_path / "node.md"
    mod.node.write_bytes(NODE.encode("utf-8"))
    mod.tmp = tmp_path
    return mod


def run(mod, capsys, monkeypatch, stdin="", *extra, node=None, goal="g-542-01"):
    monkeypatch.setattr(sys, "argv", ["decision-rules-append.py", "--goal", goal,
                                      "--node-path", str(node or mod.node), *extra])
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin if isinstance(stdin, str) else json.dumps(stdin)))
    try:
        mod.main()
        rc = 0
    except SystemExit as e:
        rc = e.code
    return rc, capsys.readouterr()


def rows_of(path):
    return [json.loads(ln) for ln in Path(path).read_text(encoding="utf-8").splitlines() if ln.strip()]


# --- what is logged ------------------------------------------------------------------------------------------

def test_no_rule_logs_one_row_with_the_node_s_rules_as_a_count_and_hashes(dra, capsys, monkeypatch):
    rc, seen = run(dra, capsys, monkeypatch, "")
    assert rc == 0 and seen.out == "decision_rules_count=0 appended=0 skipped=0 reason=no_rule_passed\n"
    assert "NOT LOGGED" not in seen.err
    [row] = rows_of(dra.store)
    assert (row["agent"], row["goal_id"], row["node"], row["no_rule"]) == ("alpha", "g-542-01", str(dra.node), True)
    assert (row["rules_in"], row["verdicts"], row["refused_rule"]) == ([], [], None)
    assert row["node_read"] is True and row["node_sha"] == sha16(NODE.encode("utf-8"))
    assert row["existing_count"] == 2 and row["existing_shas"] == [sha16(OLD_A), sha16(OLD_B)]
    assert "positive-control" not in json.dumps(row) and "withheld" not in row


def test_no_rule_on_an_unreadable_node_logs_node_read_false_never_an_empty_list(dra, capsys, monkeypatch):
    rc, seen = run(dra, capsys, monkeypatch, "", node=dra.tmp / "missing.md")
    assert rc == 0 and "reason=no_rule_passed" in seen.out and "NOT LOGGED" not in seen.err
    [row] = rows_of(dra.store)
    assert row["node_read"] is False and row["no_rule"] is True
    assert (row["existing_count"], row["existing_shas"], row["node_sha"]) == (None, None, None)


def test_an_appended_rule_keeps_its_text_and_the_node_as_it_was_before_the_write(dra, capsys, monkeypatch):
    rc, seen = run(dra, capsys, monkeypatch, NEW)
    assert rc == 0 and seen.out.rstrip().endswith("decision_rules_count=3 appended=1 skipped=0")
    [row] = rows_of(dra.store)
    line = "- IF %s THEN %s — source: g-542-01" % (NEW["if"], NEW["then"])
    assert line in dra.node.read_text(encoding="utf-8")
    assert row["no_rule"] is False and row["rules_in"] == [NEW]
    assert row["verdicts"] == [{"verdict": "appended", "rule_sha": sha16(line)}]
    assert row["node_sha"] == sha16(NODE.encode("utf-8")) and row["existing_count"] == 2


def test_a_duplicate_names_the_rule_it_matched_and_a_malformed_rule_is_its_own_verdict(dra, capsys, monkeypatch):
    rc, seen = run(dra, capsys, monkeypatch, [DUP, {"if": "only a condition"}])
    assert rc == 0 and seen.out.rstrip().endswith("decision_rules_count=2 appended=0 skipped=1")
    assert dra.node.read_bytes() == NODE.encode("utf-8")
    [row] = rows_of(dra.store)
    dup_line = "- IF %s THEN %s — source: g-542-01" % (DUP["if"], DUP["then"])
    assert row["verdicts"] == [
        {"verdict": "skipped", "rule_sha": sha16(dup_line), "matched_sha": sha16(OLD_A)},
        {"verdict": "malformed", "rule_sha": None}]
    assert row["rules_in"] == [DUP, {"if": "only a condition", "then": None}]


def test_a_near_duplicate_in_the_same_call_matches_the_rule_just_appended(dra, capsys, monkeypatch):
    twin = {"if": NEW["if"], "then": NEW["then"] + " again"}
    rc, _ = run(dra, capsys, monkeypatch, [NEW, twin])
    assert rc == 0
    [row] = rows_of(dra.store)
    first = row["verdicts"][0]
    assert first["verdict"] == "appended"
    assert row["verdicts"][1]["verdict"] == "skipped" and row["verdicts"][1]["matched_sha"] == first["rule_sha"]


def test_a_refused_rule_is_logged_with_the_growth_rule_and_the_exit_stays_1(dra, capsys, monkeypatch):
    monkeypatch.setattr(dra, "growth_bound", lambda path, text: ("band", "the node is near the cap"))
    rc, seen = run(dra, capsys, monkeypatch, [NEW, DUP])
    assert rc == 1 and seen.out.rstrip().endswith("appended=0 skipped=1 refused=1")
    assert dra.node.read_bytes() == NODE.encode("utf-8") and "NOT LOGGED" not in seen.err
    [row] = rows_of(dra.store)
    assert row["refused_rule"] == "band"
    assert [v["verdict"] for v in row["verdicts"]] == ["refused", "skipped"]


def test_no_row_on_a_dry_run_invalid_json_a_non_object_or_a_missing_node(dra, capsys, monkeypatch):
    assert run(dra, capsys, monkeypatch, NEW, "--dry-run")[0] == 0
    assert run(dra, capsys, monkeypatch, "{torn")[0] == 1
    assert run(dra, capsys, monkeypatch, '"just a string"')[0] == 1
    assert run(dra, capsys, monkeypatch, NEW, node=dra.tmp / "missing.md")[0] == 1
    assert not dra.store.exists() and dra.node.read_bytes() == NODE.encode("utf-8")


def test_a_member_s_home_keeps_no_row(dra, capsys, monkeypatch):
    import body_manners
    monkeypatch.setattr(body_manners, "body_present", lambda *_a, **_k: True)
    rc, seen = run(dra, capsys, monkeypatch, NEW)
    assert rc == 0 and "NOT LOGGED" not in seen.err and not dra.store.exists()


def test_a_rerun_writes_nothing_new_and_another_node_writes_a_row(dra, capsys, monkeypatch):
    assert run(dra, capsys, monkeypatch, NEW)[0] == 0
    assert run(dra, capsys, monkeypatch, NEW)[0] == 0           # a duplicate now, on the node the first call changed
    assert [r["verdicts"][0]["verdict"] for r in rows_of(dra.store)] == ["appended", "skipped"]
    first = dra.store.read_bytes()
    assert run(dra, capsys, monkeypatch, NEW)[0] == 0           # same goal, node, rules and node rules
    assert dra.store.read_bytes() == first
    assert run(dra, capsys, monkeypatch, "")[0] == 0
    first = dra.store.read_bytes()
    assert run(dra, capsys, monkeypatch, "")[0] == 0
    assert dra.store.read_bytes() == first and len(rows_of(dra.store)) == 3
    child = dra.tmp / "child.md"
    child.write_bytes(NODE.encode("utf-8"))
    assert run(dra, capsys, monkeypatch, NEW, node=child)[0] == 0
    assert len(rows_of(dra.store)) == 4


def test_the_same_goal_on_a_node_whose_rules_changed_writes_a_second_row(dra, capsys, monkeypatch):
    """Item 553: a recurring goal keeps its id, so a later no-rule on the same node is a new negative example
    once the node's rules have changed. A prose-only edit leaves the rules, and the key, as they were."""
    assert run(dra, capsys, monkeypatch, "")[0] == 0
    assert run(dra, capsys, monkeypatch, "")[0] == 0
    assert len(rows_of(dra.store)) == 1
    dra.node.write_bytes(NODE.replace("Body.", "Body, reworded.").encode("utf-8"))
    assert run(dra, capsys, monkeypatch, "")[0] == 0
    assert len(rows_of(dra.store)) == 1
    added = "- IF a rule lands from another goal THEN the node has changed — source: g-000-02"
    dra.node.write_bytes((NODE + added + "\n").encode("utf-8"))
    rc, seen = run(dra, capsys, monkeypatch, "")
    assert rc == 0 and "NOT LOGGED" not in seen.err
    first, second = rows_of(dra.store)
    assert (first["goal_id"], first["node"], first["rules_sha"]) == (second["goal_id"], second["node"], second["rules_sha"])
    assert (first["existing_count"], second["existing_count"]) == (2, 3)
    assert second["existing_shas"] == [sha16(OLD_A), sha16(OLD_B), sha16(added)]
    assert run(dra, capsys, monkeypatch, "")[0] == 0
    assert len(rows_of(dra.store)) == 2


def test_a_rule_rewritten_in_place_writes_a_second_row_though_the_count_is_unchanged(dra, capsys, monkeypatch):
    """Item 559: the count alone would key this as a rerun; the hashes tell the two nodes apart."""
    assert run(dra, capsys, monkeypatch, "")[0] == 0
    reworded = "- IF a deploy retries more than twice THEN stop and read the log — source: g-000-01"
    dra.node.write_bytes(NODE.replace(OLD_B, reworded).encode("utf-8"))
    rc, seen = run(dra, capsys, monkeypatch, "")
    assert rc == 0 and "NOT LOGGED" not in seen.err
    first, second = rows_of(dra.store)
    assert (first["goal_id"], first["node"], first["rules_sha"]) == (second["goal_id"], second["node"], second["rules_sha"])
    assert first["existing_count"] == second["existing_count"] == 2
    assert (first["existing_shas"], second["existing_shas"]) == ([sha16(OLD_A), sha16(OLD_B)],
                                                                 [sha16(OLD_A), sha16(reworded)])
    assert run(dra, capsys, monkeypatch, "")[0] == 0
    assert len(rows_of(dra.store)) == 2


def test_a_rule_past_the_hash_cap_writes_a_second_row_though_the_kept_hashes_are_unchanged(dra, capsys, monkeypatch):
    """Item 559: only the first SHAS_MAX rules are hashed, so the hashes alone would key this as a rerun; the
    count tells the two nodes apart."""
    rules = ["- IF condition number %d holds THEN act %d — source: g-0" % (i, i) for i in range(dra.SHAS_MAX + 1)]
    big = dra.tmp / "big.md"
    big.write_bytes(("# Big\n\n## Decision Rules\n\n" + "\n".join(rules) + "\n").encode("utf-8"))
    assert run(dra, capsys, monkeypatch, "", node=big)[0] == 0
    rules.append("- IF a rule lands past the cap THEN the count still moves — source: g-0")
    big.write_bytes(("# Big\n\n## Decision Rules\n\n" + "\n".join(rules) + "\n").encode("utf-8"))
    rc, seen = run(dra, capsys, monkeypatch, "", node=big)
    assert rc == 0 and "NOT LOGGED" not in seen.err
    first, second = rows_of(dra.store)
    assert (first["goal_id"], first["node"], first["rules_sha"]) == (second["goal_id"], second["node"], second["rules_sha"])
    assert (first["existing_count"], second["existing_count"]) == (dra.SHAS_MAX + 1, dra.SHAS_MAX + 2)
    assert first["existing_shas"] == second["existing_shas"] and len(first["existing_shas"]) == dra.SHAS_MAX
    assert run(dra, capsys, monkeypatch, "", node=big)[0] == 0
    assert len(rows_of(dra.store)) == 2


def test_a_node_under_the_world_is_named_world_relative(dra, capsys, monkeypatch):
    import _paths
    world = dra.tmp / "world"
    node = world / "knowledge" / "tree" / "system" / "node.md"
    node.parent.mkdir(parents=True)
    node.write_bytes(NODE.encode("utf-8"))
    monkeypatch.setattr(_paths, "WORLD_DIR", world)
    assert run(dra, capsys, monkeypatch, "", node=node)[0] == 0
    assert rows_of(dra.store)[0]["node_resolved"] == "world/knowledge/tree/system/node.md"
    assert dra._node_key(dra.tmp / "elsewhere.md") is None


# --- the log changes nothing else ----------------------------------------------------------------------------

@pytest.mark.parametrize("stdin", ["", json.dumps(NEW), json.dumps(DUP)], ids=["no-rule", "append", "skip"])
def test_the_log_changes_no_output_no_node_write_and_no_exit_code(dra, capsys, monkeypatch, stdin):
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST")                      # first run: the pytest guard, nothing logged
    rc_plain, plain = run(dra, capsys, monkeypatch, stdin)
    node_plain = dra.node.read_bytes()
    assert not dra.store.exists()
    dra.node.write_bytes(NODE.encode("utf-8"))
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    rc_logged, logged = run(dra, capsys, monkeypatch, stdin)
    assert dra.store.exists()                                        # positive control: this run did log
    assert rc_logged == rc_plain == 0
    assert logged.out == plain.out and logged.err == plain.err
    assert dra.node.read_bytes() == node_plain


def test_a_failed_write_is_one_stderr_line_and_the_result_stands(dra, capsys, monkeypatch):
    import _fileops

    def refuse(path, items):
        raise OSError("disk full")

    monkeypatch.setattr(_fileops, "locked_append_jsonl_many", refuse)
    rc, seen = run(dra, capsys, monkeypatch, NEW)
    assert rc == 0 and seen.out.rstrip().endswith("appended=1 skipped=0")
    assert seen.err.splitlines() == [
        "[decision-rules-append] features NOT LOGGED (OSError: disk full); the result above stands"]
    monkeypatch.setattr(dra, "growth_bound", lambda path, text: ("ceiling", "over the cap"))
    rc, seen = run(dra, capsys, monkeypatch, {"if": "x happens twice", "then": "do y at once"})
    assert rc == 1 and seen.err.splitlines()[-1].startswith("[decision-rules-append] features NOT LOGGED")


def test_a_row_that_cannot_be_built_and_no_agent_dir_are_one_stderr_line_each(dra, capsys, monkeypatch):
    def broken(*args):
        raise ValueError("bad row")

    real = dra.feature_row
    monkeypatch.setattr(dra, "feature_row", broken)
    rc, seen = run(dra, capsys, monkeypatch, "")
    assert rc == 0 and seen.err.count("features NOT LOGGED (ValueError: bad row)") == 1
    assert seen.err.startswith("STALENESS: no_rule_passed")
    monkeypatch.setattr(dra, "feature_row", real)
    monkeypatch.setattr(dra, "AGENT_DIR", None)
    rc, seen = run(dra, capsys, monkeypatch, NEW)
    assert rc == 0 and seen.err.count("features NOT LOGGED (no agent dir is bound)") == 1


def test_a_malformed_store_is_reported_and_never_appended_to(dra, capsys, monkeypatch):
    dra.store.write_text("{torn\n", encoding="utf-8")
    rc, seen = run(dra, capsys, monkeypatch, NEW)
    assert rc == 0 and dra.store.read_text(encoding="utf-8") == "{torn\n"
    assert "1 malformed line(s)" in seen.err and seen.err.count("NOT LOGGED") == 1


# --- caps and withholding ------------------------------------------------------------------------------------

def test_rule_text_is_capped_and_a_key_shaped_rule_is_withheld_by_name(dra, capsys, monkeypatch):
    key = "AKIA" + "A" * 16
    assert run(dra, capsys, monkeypatch, {"if": "w" * 3000, "then": "act"}, goal="g-542-02")[0] == 0
    assert run(dra, capsys, monkeypatch, {"if": "the key " + key + " shows", "then": "rotate it"},
               goal="g-542-03")[0] == 0
    long_row, secret = rows_of(dra.store)
    assert len(long_row["rules_in"][0]["if"]) == dra.RULE_CHARS and long_row["rules_in"][0]["then"] == "act"
    assert secret["rules_in"] is None and secret["withheld"] == ["rules_in"]
    assert secret["verdicts"][0]["verdict"] == "appended" and len(secret["verdicts"][0]["rule_sha"]) == 16
    assert key not in json.dumps(secret)


def test_the_whole_text_is_checked_so_a_cut_cannot_leave_half_a_key(dra, capsys, monkeypatch):
    assert run(dra, capsys, monkeypatch, {"if": "x" * 990 + " sk-" + "a" * 30, "then": "t"}, goal="g-1")[0] == 0
    assert run(dra, capsys, monkeypatch, {"if": "y" * 980 + " " + "ab" * 30, "then": "t"}, goal="g-2")[0] == 0
    for row in rows_of(dra.store):
        assert row["rules_in"] is None and row["withheld"] == ["rules_in"]


def test_the_hash_on_main_s_path_never_raises_on_a_lone_surrogate(dra):
    """_sha16 runs in main's verdict loop, outside the log's try: it must not turn odd text into an error."""
    assert len(dra._sha16("a" + chr(0xD800) + "b")) == 16 and dra._sha16(b"x") == sha16(b"x")


def test_a_large_node_keeps_its_count_and_at_most_shas_max_hashes(dra, capsys, monkeypatch):
    rules = "\n".join("- IF condition number %d holds THEN act %d — source: g-0" % (i, i) for i in range(205))
    big = dra.tmp / "big.md"
    big.write_bytes(("# Big\n\n## Decision Rules\n\n" + rules + "\n").encode("utf-8"))
    assert run(dra, capsys, monkeypatch, "", node=big)[0] == 0
    [row] = rows_of(dra.store)
    assert row["existing_count"] == 205 and len(row["existing_shas"]) == dra.SHAS_MAX == 200


# --- the store and its writer --------------------------------------------------------------------------------

def test_store_never_names_a_file_under_pytest_by_default(monkeypatch, tmp_path):
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST", raising=False)
    assert jl.store(tmp_path, NAME) == (None, None)


def test_the_existing_suite_writes_nothing(tmp_path, monkeypatch, capsys):
    """The other decision-rules tests run main without the opt-in: the pytest guard keeps it a no-op."""
    spec = importlib.util.spec_from_file_location("dra_plain", SCRIPTS / "decision-rules-append.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST", raising=False)
    monkeypatch.setattr(mod, "AGENT_DIR", tmp_path)
    node = tmp_path / "node.md"
    node.write_bytes(NODE.encode("utf-8"))
    for stdin in ("", json.dumps(NEW)):
        monkeypatch.setattr(sys, "argv", ["decision-rules-append.py", "--goal", "g-1", "--node-path", str(node),
                                          "--dry-run"] if stdin else
                            ["decision-rules-append.py", "--goal", "g-1", "--node-path", str(node)])
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
        mod.main()
        assert "NOT LOGGED" not in capsys.readouterr().err
    assert not (tmp_path / NAME).exists()


def test_the_writer_sits_above_main_and_never_reads_stdin():
    """verify-learning row 2872: after `def main` the marker bump comes before the first stdin read."""
    text = (SCRIPTS / "decision-rules-append.py").read_text(encoding="utf-8")
    main_at = text.find("def main")
    assert 0 < text.find("def log_features") < main_at and 0 < text.find("def report_features") < main_at
    assert "sys.stdin" not in text[:main_at]
    assert 0 < text.find("bump_last_call_marker()", main_at) < text.find("sys.stdin", main_at)


def test_the_writer_appends_ascii_lines_the_merge_keeps_byte_for_byte(tmp_path):
    path = tmp_path / NAME
    rows = [{"goal_id": "g-1-01", "node": "n", "rules_sha": "a1", "rules_in": [{"if": "caf" + chr(0xE9)}]},
            {"goal_id": "g-1-02", "node": "n", "rules_sha": "b2", "rules_in": []}]
    assert jl.append(path, rows, lambda r: (r["goal_id"], r["node"], r["rules_sha"])) is None
    blob = path.read_bytes()
    assert all(b < 0x80 for b in blob) and b"\\u00e9" in blob
    assert [json.loads(ln) for ln in blob.splitlines()] == rows
    assert cm._dump_jsonl(rows) == blob
    assert cm.merge_append_only_jsonl(blob, blob) == blob


# --- registration --------------------------------------------------------------------------------------------

def test_the_script_and_the_registrations_name_the_same_file(dra):
    assert dra.FEATURES_NAME == NAME


@pytest.mark.parametrize("path", ["agents/alpha/" + NAME, "/srv/x/agents/some-future-agent/" + NAME])
def test_the_store_resolves_to_the_append_only_handler(path):
    assert cm.merge_handler_for(path) is cm.merge_append_only_jsonl
    assert cm._HANDLERS[NAME] is cm.merge_append_only_jsonl


def test_only_the_exact_basename_is_registered():
    for near in ("agents/alpha/decision-rule-features.json", "agents/alpha/decision-rule-features-2.jsonl"):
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
    for near in ("decision-rule-features.json", "decision-rule-features-2.jsonl", "sub/" + NAME):
        assert not _fileops._is_snapshot_blacklisted(agent_base, near), near
