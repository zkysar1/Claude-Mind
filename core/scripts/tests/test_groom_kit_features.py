"""groom_kit.py readback logs each confirmed grooming verdict with the slice fields it was judged on (item 513).

The log is training data for a later small model: nothing reads it yet. What is pinned here:
  1. one row per verdict the readback read back OK and the verdicts file names; a MISSING, doubled or flipped id
     gets none, and a readback with no verdicts file logs nothing (it has no verdict to label)
  2. a resumed readback writes no second row for the same ledger row
  3. the log never changes readback's stdout, its report or its exit code; a failed write is ONE stderr line
  4. the previous notes' text is not copied (their count and the last one's verdict are), and a field that holds a
     key-shaped token is withheld by name
  5. the real backend writes to agents/<agent>/candidate-grooming-features.jsonl, never under pytest unless
     GATE_LOG_ALLOW_PYTEST is set, and refuses a manifest that names no agent
  6. the store is registered where a new append-only agent-dir JSONL must be: the line-union merge handler,
     init-agent.sh, and the claim-artifact sweep's exclusions; and the writer's bytes are the merge's bytes

Every readback here runs on the fake backend of test_groom_kit.py and writes only to tmp_path.
"""
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import claim_artifact_sweep as cas  # noqa: E402
import coordination_merge as cm  # noqa: E402
import groom_kit as gk  # noqa: E402
import jsonl_hygiene as jh  # noqa: E402
import test_groom_kit as tg  # noqa: E402


def logging_to(fb, path):
    fb.features_store = lambda agent: path
    return fb


def rows_of(path):
    return [json.loads(ln) for ln in Path(path).read_text(encoding="utf-8").splitlines() if ln.strip()]


def test_one_row_per_confirmed_verdict_and_none_for_a_missing_doubled_or_flipped_id(tmp_path, capsys):
    manifest, vf, fb, ids = tg.five_id_firing(tmp_path)          # ids[1] lost, ids[2] doubled, ids[3] flipped
    store = tmp_path / "agent" / gk.FEATURES_NAME
    assert tg.readback(manifest, logging_to(fb, store), "--verdicts", str(vf)) == gk.RC_REFUSED
    assert capsys.readouterr().err == ""
    rows = rows_of(store)
    assert [r["goal_id"] for r in rows] == [ids[0], ids[4]]
    ledger = {r["goal_id"]: r for r in fb.rows if r["agent"] == tg.AGENT}
    for r in rows:
        assert r["agent"] == tg.AGENT and r["verdict"] == "keep" and r["kit_version"] == gk.KIT_VERSION
        assert r["ledger_ts"] == ledger[r["goal_id"]]["ts"] and r["ledger_store"] == "world"
        assert r["features"]["id"] == r["goal_id"] and r["features"]["priority"] == "MEDIUM"
        assert r["necessity"] is None and r["cites_count"] == 0


def test_a_promote_carries_its_necessity_and_cite_count_and_an_agent_store_row_its_store(tmp_path, capsys):
    ids_1 = "g-900-02"
    manifest, vf, fb, out, ids = tg.applied(tmp_path, agent_store={ids_1})
    store = tmp_path / gk.FEATURES_NAME
    assert tg.readback(manifest, logging_to(fb, store), "--verdicts", str(vf)) == gk.RC_OK
    rows = {r["goal_id"]: r for r in rows_of(store)}
    assert sorted(rows) == ids
    assert (rows[ids_1]["verdict"], rows[ids_1]["necessity"], rows[ids_1]["cites_count"]) == ("promote", "defect", 1)
    assert rows[ids_1]["ledger_store"] == "agent:%s" % tg.AGENT
    assert rows[ids[2]]["verdict"] == "merge"


def test_a_resumed_readback_writes_no_second_row(tmp_path, capsys):
    manifest, vf, fb, out, ids = tg.applied(tmp_path)
    store = tmp_path / gk.FEATURES_NAME
    logging_to(fb, store)
    assert tg.readback(manifest, fb, "--verdicts", str(vf)) == gk.RC_OK
    first = store.read_bytes()
    assert tg.readback(manifest, fb, "--verdicts", str(vf)) == gk.RC_OK
    assert store.read_bytes() == first and len(rows_of(store)) == 4
    assert capsys.readouterr().err == ""


def test_without_a_verdicts_file_nothing_is_logged(tmp_path, capsys):
    manifest, vf, fb, out, ids = tg.applied(tmp_path)
    store = tmp_path / gk.FEATURES_NAME
    assert tg.readback(manifest, logging_to(fb, store)) == gk.RC_OK
    assert not store.exists() and capsys.readouterr().err == ""


def test_the_log_changes_no_output_no_report_and_no_exit_code(tmp_path, capsys):
    manifest, vf, fb, ids = tg.five_id_firing(tmp_path)
    report = Path(json.loads(manifest.read_text())["paths"]["out"]) / "readback-report.json"
    capsys.readouterr()                                              # drop prep's and apply's lines
    rc_plain = tg.readback(manifest, fb, "--verdicts", str(vf))
    plain, plain_report = capsys.readouterr(), json.loads(report.read_text())
    rc_logged = tg.readback(manifest, logging_to(fb, tmp_path / gk.FEATURES_NAME), "--verdicts", str(vf))
    logged, logged_report = capsys.readouterr(), json.loads(report.read_text())
    assert (tmp_path / gk.FEATURES_NAME).exists()                    # positive control: this run did log
    assert rc_logged == rc_plain == gk.RC_REFUSED
    assert logged.out == plain.out and logged.err == plain.err == ""
    assert logged.out.splitlines()[-1].startswith("RESULT ")
    plain_report.pop("at"), logged_report.pop("at")
    assert logged_report == plain_report


def test_a_failed_write_is_one_stderr_line_and_the_readback_stands(tmp_path, capsys):
    manifest, vf, fb, out, ids = tg.applied(tmp_path)
    capsys.readouterr()                                              # drop prep's and apply's lines
    assert tg.readback(manifest, fb, "--verdicts", str(vf)) == gk.RC_OK
    plain = capsys.readouterr()

    def refuse(path, rows):
        raise OSError("disk full")

    logging_to(fb, tmp_path / gk.FEATURES_NAME).append_features = refuse
    assert tg.readback(manifest, fb, "--verdicts", str(vf)) == gk.RC_OK
    seen = capsys.readouterr()
    assert seen.out == plain.out
    assert seen.err.count("\n") == 1 and "features NOT LOGGED (OSError: disk full)" in seen.err
    assert "never re-run apply" in seen.err


def test_a_store_that_cannot_be_named_is_one_stderr_line_too(tmp_path, capsys):
    manifest, vf, fb, out, ids = tg.applied(tmp_path)

    def broken(agent):
        raise gk.KitError(gk.RC_ERROR, "the manifest names no agent ('')")

    fb.features_store = broken
    assert tg.readback(manifest, fb, "--verdicts", str(vf)) == gk.RC_OK
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "KitError: the manifest names no agent" in err


def test_an_unreadable_slice_logs_the_rest_and_says_which_ids_it_missed(tmp_path, capsys):
    manifest, vf, fb, out, ids = tg.applied(tmp_path)                # per_slice 2: slice A holds ids 0-1
    doc = json.loads(manifest.read_text())
    Path(doc["slices"][0]["file"]).write_text("{not json", encoding="utf-8")
    store = tmp_path / gk.FEATURES_NAME
    assert tg.readback(manifest, logging_to(fb, store), "--verdicts", str(vf)) == gk.RC_OK
    assert [r["goal_id"] for r in rows_of(store)] == ids[2:]
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "2 of 4 confirmed verdicts have no slice entry" in err and "slice-A.json" in err


def test_a_malformed_store_is_reported_and_never_appended_to(tmp_path, capsys):
    manifest, vf, fb, out, ids = tg.applied(tmp_path)
    store = tmp_path / gk.FEATURES_NAME
    store.write_text("{torn\n", encoding="utf-8")
    assert tg.readback(manifest, logging_to(fb, store), "--verdicts", str(vf)) == gk.RC_OK
    assert store.read_text(encoding="utf-8") == "{torn\n"
    assert "1 malformed line(s)" in capsys.readouterr().err


def test_previous_notes_are_counted_not_copied_and_a_key_shaped_field_is_withheld():
    entry = {"id": "g-1-01", "title": "Fix: rotate AKIA" + "A" * 16, "priority": "LOW", "holds": [{"by": "g-2"}],
             "previous_ledger_notes": [{"ts": "t1", "verdict": "keep", "note": "first note 1"},
                                       {"ts": "t2", "verdict": "shelve", "note": "second note 2"}]}
    feats = gk.feature_fields(entry)
    assert "previous_ledger_notes" not in feats and "first note" not in json.dumps(feats)
    assert (feats["previous_notes"], feats["last_noted_verdict"]) == (2, "shelve")
    assert feats["title"] is None and feats["withheld"] == ["title"]
    assert feats["priority"] == "LOW" and feats["holds"] == [{"by": "g-2"}]
    plain = gk.feature_fields({"id": "g-1-02", "previous_ledger_notes": []})
    assert (plain["previous_notes"], plain["last_noted_verdict"]) == (0, None) and "withheld" not in plain


# --- the real backend -------------------------------------------------------------------------------------

def test_the_real_backend_never_names_a_live_store_under_pytest_by_default(monkeypatch):
    monkeypatch.delenv("GATE_LOG_ALLOW_PYTEST", raising=False)
    assert gk.RealBackend().features_store("alpha") is None


def test_the_real_backend_names_the_agent_dir_file_and_refuses_no_agent(monkeypatch, tmp_path):
    import _paths
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    monkeypatch.setattr(_paths, "agent_dir", lambda name: tmp_path / "agents" / name)
    assert gk.RealBackend().features_store("alpha@some-world") == tmp_path / "agents" / "alpha" / gk.FEATURES_NAME
    for bad in (None, "", "../alpha", "a/b"):
        with pytest.raises(gk.KitError, match="names no agent"):
            gk.RealBackend().features_store(bad)


def test_the_real_writer_appends_ensure_ascii_lines_the_merge_keeps_byte_for_byte(tmp_path):
    path = tmp_path / gk.FEATURES_NAME
    rows = [{"ts": "2026-12-25T10:00:00", "goal_id": "g-1-01", "verdict": "keep",
             "features": {"title": "caf" + chr(0xE9)}},
            {"ts": "2026-12-25T10:00:01", "goal_id": "g-1-02", "verdict": "shelve", "features": {}}]
    gk.Backend().append_features(path, rows)
    blob = path.read_bytes()
    assert all(b < 0x80 for b in blob) and b"\\u00e9" in blob
    assert [json.loads(ln) for ln in blob.splitlines()] == rows
    assert cm._dump_jsonl(rows) == blob
    assert cm.merge_append_only_jsonl(blob, blob) == blob


# --- registration -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("path", ["agents/alpha/" + gk.FEATURES_NAME, "/srv/x/agents/some-future-agent/" + gk.FEATURES_NAME])
def test_the_store_resolves_to_the_append_only_handler(path):
    assert cm.merge_handler_for(path) is cm.merge_append_only_jsonl
    assert cm._HANDLERS[gk.FEATURES_NAME] is cm.merge_append_only_jsonl


def test_only_the_exact_basename_is_registered():
    for near in ("agents/alpha/candidate-grooming-features.json", "agents/alpha/candidate-grooming-features-2.jsonl"):
        assert cm.merge_handler_for(near) is None, near


def test_no_store_hygiene_entry_can_remove_a_row():
    import fnmatch
    stores = jh._load_registry().get("stores") or []
    assert stores, "positive control: the hygiene registry read nothing"
    hits = [e["path"] for e in stores if isinstance(e, dict)
            and fnmatch.fnmatchcase("agents/alpha/" + gk.FEATURES_NAME, str(e.get("path", "")))]
    assert not hits, "a cap, rotate or compact here makes the line-union resurrect removed rows (guard-1816)"


def test_init_agent_creates_it_and_the_claim_sweep_excludes_it():
    init = (SCRIPTS / "init-agent.sh").read_text(encoding="utf-8")
    assert 'touch "$AGENT/%s"' % gk.FEATURES_NAME in init
    agent_names = [n for e in cas.EXCLUSIONS if e.root == "agent" for n in e.names]
    assert gk.FEATURES_NAME in agent_names and "candidate-grooming-ledger.jsonl" in agent_names


def test_the_store_is_on_the_agent_snapshot_blacklist_and_nothing_near_it_is():
    """guard-2415: a locked append calls save_history on every append. Predicate-level, as the
    capture-evictions pin in test_fileops_snapshot_blacklist_and_gzip.py: the path need not exist."""
    import _fileops
    from _paths import agents_root
    agent_base = agents_root() / "nonexistent-test-agent"
    assert _fileops._classify_base(agent_base) == "agent", "positive control: the wrong blacklist key is tested"
    assert _fileops._is_snapshot_blacklisted(agent_base, "candidate-grooming-features.jsonl")
    for near in ("candidate-grooming-features.json", "candidate-grooming-features-2.jsonl",
                 "sub/candidate-grooming-features.jsonl", "candidate-grooming-ledger.jsonl"):
        assert not _fileops._is_snapshot_blacklisted(agent_base, near), near
