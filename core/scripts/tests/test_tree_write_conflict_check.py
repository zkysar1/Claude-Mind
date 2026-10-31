"""Tests for core/scripts/tree-write-conflict-check.py ().

The lane reads the ledger the tree-write fence appends to when a node changed
under a session about to write it, reports each row once, and remembers what it
reported in a digest-set watermark. Three things here are discriminating, in the
sense that the obvious wrong implementation passes everything else:

  * test_a_replaced_ledger_*       an OFFSET watermark skips the replaced rows
  * test_a_second_row_in_the_same_second_*
                                   a TIMESTAMP watermark drops the second row
  * test_a_conflict_logged_by_the_real_fence_*
                                   a reader fed hand-written rows says nothing
                                   about what the WRITER emits (guard-5727): the
                                   lane trusts only rows that name a hash scheme,
                                   so a fence that stopped stamping one would turn
                                   every real conflict into a counted-and-ignored
                                   legacy row, with every other test still green

Fixtures are built from tmp_path only. The one test that resolves the ledger
through the fence (no --ledger) proves the resolved path is under tmp_path before
anything is written (guard-7706).

Run: STORAGE_BACKEND=local python -m pytest core/scripts/tests/test_tree_write_conflict_check.py
(pytest.ini already carries -q; a second -q drops the "N passed" line, rb-11851)
"""
import importlib.util
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from _bash_helpers import BASH
import tree_write_fence as F  # noqa: E402

SCRIPTS = Path(__file__).resolve().parent.parent
CHECK_SH = SCRIPTS / "tree-write-conflict-check.sh"
HOOK_SH = SCRIPTS / "tree-write-fence.sh"

# Same length on purpose: a length- or offset-keyed watermark cannot tell them apart.
NODE_A = "/w/knowledge/tree/system/a.md"
NODE_B = "/w/knowledge/tree/system/b.md"

NODE_REL = "knowledge/tree/system/demo-node.md"
BASE_BODY = "---\ntopic: demo\n---\n\n# Demo Node\n\n## Pre-existing Section\noriginal content\n"
B_SECTION = "\n## Section By Writer B\nB's encoding\n"


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def checker():
    return _load("tree_write_conflict_check", "tree-write-conflict-check.py")


@pytest.fixture(scope="module")
def battery():
    return _load("precheck_always_run_battery_for_twcc", "precheck-always-run-battery.py")


# ------------------------------------------------------------------ fixtures


def _row(path=NODE_A, **over):
    """A DIVERGED row in the shape tree_write_fence.main appends."""
    row = {"op": "check", "verdict": "DIVERGED", "path": path,
           "baseline_sha256": "aaaaaaaaaaaa", "live_sha256": "bbbbbbbbbbbb",
           "observed_at": "2026-10-29T10:00:00", "agent": "alpha",
           "ts": "2026-10-29T10:05:00", "scheme": F.HASH_SCHEME}
    row.update(over)
    return row


def _legacy(path=NODE_A):
    """A row written before : it names no hash scheme."""
    row = _row(path)
    del row["scheme"]
    return row


def _as_line(item):
    """A row dict as the fence writes it, or raw bytes taken as the line itself."""
    if isinstance(item, bytes):
        return item
    return json.dumps(item, ensure_ascii=True).encode("ascii")


def _write_ledger(tmp_path, *items):
    """Create or REPLACE the fixture ledger. Built from tmp_path, never a module path."""
    ledger = tmp_path / "session" / "tree-write-conflicts.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_bytes(b"".join(_as_line(i) + b"\n" for i in items))
    return ledger


def _append(ledger, item):
    with open(ledger, "ab") as f:
        f.write(_as_line(item) + b"\n")


def _report(checker, capsys, *argv):
    rc = checker.main(list(argv))
    assert rc == 0, "the lane must never block the loop"
    return json.loads(capsys.readouterr().out)


# ------------------------------------------------- outcome 1: a row is surfaced


def test_a_seeded_diverged_row_is_reported(checker, capsys, tmp_path):
    ledger = _write_ledger(tmp_path, _row(NODE_A))

    rep = _report(checker, capsys, "--ledger", str(ledger))

    assert rep["check"] == "tree-write-conflict"
    assert rep["mode"] == "dry_run"
    assert rep["new_diverged"] == 1
    assert rep["nodes"] == [NODE_A]
    assert rep["failed"] == []
    conflict = rep["conflicts"][0]
    assert set(conflict) == set(checker.CONFLICT_FIELDS)
    assert conflict["path"] == NODE_A and conflict["scheme"] == F.HASH_SCHEME
    assert rep["remedy"], "a finding with no remedy sends the loop to guess"


def test_any_named_scheme_is_trusted_not_only_the_current_one(checker, capsys, tmp_path):
    """A box on newer fence code must not be blinded by an older reader."""
    ledger = _write_ledger(tmp_path, _row(NODE_A, scheme="layer-a-masked-v9"))

    assert _report(checker, capsys, "--ledger", str(ledger))["new_diverged"] == 1


def test_a_row_with_no_scheme_is_counted_and_never_reported(checker, capsys, tmp_path):
    """Pre- rows may be Layer A's own write logged as a conflict."""
    ledger = _write_ledger(tmp_path, _legacy(NODE_A))

    for _ in range(2):
        rep = _report(checker, capsys, "--ledger", str(ledger), "--apply")
        assert rep["new_diverged"] == 0 and rep["nodes"] == []
        assert rep["rows_new"] == 0
        assert rep["legacy_unverified"] == 1, "the count is the state of the file, every run"
        assert rep["failed"] == []


def test_a_row_that_is_not_diverged_is_new_but_not_a_conflict(checker, capsys, tmp_path):
    ledger = _write_ledger(tmp_path, _row(NODE_A, verdict="clean"))

    rep = _report(checker, capsys, "--ledger", str(ledger))

    assert rep["rows_new"] == 1
    assert rep["new_diverged"] == 0 and rep["nodes"] == []


def test_the_listing_is_capped_but_the_count_is_not(checker, capsys, tmp_path):
    n = checker.MAX_LISTED + 5
    ledger = _write_ledger(tmp_path, *[_row(f"/w/knowledge/tree/system/n{i}.md") for i in range(n)])

    rep = _report(checker, capsys, "--ledger", str(ledger))

    assert rep["new_diverged"] == n
    assert len(rep["nodes"]) == n
    assert len(rep["conflicts"]) == checker.MAX_LISTED


# --------------------------------- outcome 2: the same conflict is not re-reported


def test_the_same_row_is_not_reported_twice(checker, capsys, tmp_path):
    ledger = _write_ledger(tmp_path, _row(NODE_A))

    first = _report(checker, capsys, "--ledger", str(ledger), "--apply")
    assert first["new_diverged"] == 1 and first["marked_seen"] is True, (
        "the first run is the positive control: the same parser saw the row")
    assert ledger.with_name(checker.WATERMARK_NAME).is_file()

    second = _report(checker, capsys, "--ledger", str(ledger), "--apply")
    assert second["new_diverged"] == 0 and second["nodes"] == []
    assert second["rows_new"] == 0
    assert second["failed"] == []


def test_a_dry_run_never_swallows_a_finding(checker, capsys, tmp_path):
    ledger = _write_ledger(tmp_path, _row(NODE_A))

    for _ in range(2):
        rep = _report(checker, capsys, "--ledger", str(ledger))
        assert rep["new_diverged"] == 1 and rep["marked_seen"] is False
    assert not ledger.with_name(checker.WATERMARK_NAME).exists()


def test_a_second_row_in_the_same_second_is_still_reported(checker, capsys, tmp_path):
    """A timestamp watermark would drop it: the two rows share one `ts`."""
    ledger = _write_ledger(tmp_path, _row(NODE_A))
    _report(checker, capsys, "--ledger", str(ledger), "--apply")
    _append(ledger, _row(NODE_B))
    assert _row(NODE_A)["ts"] == _row(NODE_B)["ts"]

    rep = _report(checker, capsys, "--ledger", str(ledger), "--apply")

    assert rep["new_diverged"] == 1 and rep["nodes"] == [NODE_B]


def test_a_replaced_ledger_reports_its_rows_and_prunes_the_old_digests(checker, capsys, tmp_path):
    """An offset watermark skips replaced rows; a digest set cannot."""
    ledger = _write_ledger(tmp_path, _row(NODE_A))
    _report(checker, capsys, "--ledger", str(ledger), "--apply")
    size_before = ledger.stat().st_size

    _write_ledger(tmp_path, _row(NODE_B))
    assert ledger.stat().st_size == size_before, "same size: only the content differs"
    rep = _report(checker, capsys, "--ledger", str(ledger), "--apply")

    assert rep["new_diverged"] == 1 and rep["nodes"] == [NODE_B]
    seen = json.loads(ledger.with_name(checker.WATERMARK_NAME).read_text())["seen"]
    assert seen == [checker._digest(_as_line(_row(NODE_B)))], (
        "digests of rows no longer in the ledger are pruned, so the set cannot outgrow it")


# ----------------------------------------------- rows the lane must not misread


@pytest.mark.parametrize("bad", [b"{not json", b"[1, 2]", b'"a string"', b"\xff\xfe\xfd"],
                         ids=["truncated", "array", "string", "not-utf8"])
def test_an_unparseable_row_is_a_failure_exactly_once(checker, capsys, tmp_path, bad):
    ledger = _write_ledger(tmp_path, _row(NODE_A), bad)

    first = _report(checker, capsys, "--ledger", str(ledger), "--apply")
    assert first["new_diverged"] == 1, "a bad neighbour must not hide a good row"
    assert any("unparseable" in f for f in first["failed"]), first["failed"]

    second = _report(checker, capsys, "--ledger", str(ledger), "--apply")
    assert second["failed"] == [] and second["new_diverged"] == 0


@pytest.mark.parametrize("cut", [40, None], ids=["half-written", "complete-but-unterminated"])
def test_an_append_in_flight_is_held_back_not_read_or_failed(checker, capsys, tmp_path, cut):
    ledger = _write_ledger(tmp_path, _row(NODE_A))
    tail = _as_line(_row(NODE_B))
    cut = len(tail) if cut is None else cut
    with open(ledger, "ab") as f:
        f.write(tail[:cut])                          # no newline yet: the writer is mid-append

    held = _report(checker, capsys, "--ledger", str(ledger), "--apply")
    assert held["nodes"] == [NODE_A] and held["failed"] == []

    with open(ledger, "ab") as f:
        f.write(tail[cut:] + b"\n")                  # the append completes
    done = _report(checker, capsys, "--ledger", str(ledger), "--apply")
    assert done["nodes"] == [NODE_B] and done["failed"] == []


# ------------------------------------------ a half-working lane is never "clean"


def test_a_watermark_that_cannot_be_written_leaves_the_rows_reportable(checker, capsys, tmp_path):
    ledger = _write_ledger(tmp_path, _row(NODE_A))
    ledger.with_name(checker.WATERMARK_NAME).mkdir()   # os.replace onto a directory fails everywhere

    rep = _report(checker, capsys, "--ledger", str(ledger), "--apply")

    assert rep["new_diverged"] == 1, "the finding is delivered even though it cannot be remembered"
    assert rep["marked_seen"] is False
    assert any("could not write" in f for f in rep["failed"]), rep["failed"]
    assert _report(checker, capsys, "--ledger", str(ledger), "--apply")["new_diverged"] == 1


@pytest.mark.parametrize("content, expected", [
    ("not json at all", "unreadable"),
    ('{"updated": "x"}', "no 'seen' list"),
    ('["a"]', "no 'seen' list"),
], ids=["not-json", "no-seen-key", "not-an-object"])
def test_a_damaged_watermark_re_reports_says_so_and_heals(checker, capsys, tmp_path, content, expected):
    ledger = _write_ledger(tmp_path, _row(NODE_A))
    ledger.with_name(checker.WATERMARK_NAME).write_text(content, encoding="utf-8")

    rep = _report(checker, capsys, "--ledger", str(ledger), "--apply")
    assert rep["new_diverged"] == 1, "unreadable memory re-reports: the safe direction"
    assert any(expected in f for f in rep["failed"]), rep["failed"]

    healed = _report(checker, capsys, "--ledger", str(ledger), "--apply")
    assert healed["failed"] == [] and healed["new_diverged"] == 0


@pytest.mark.parametrize("paths, expected", [
    (lambda: (None, None), "no agent bound"),
    (lambda: (Path("baselines"), Path("ledger.jsonl")), "not absolute"),
    ("import-error", "cannot import the fence"),
], ids=["unbound", "relative", "import-error"])
def test_an_unresolvable_agent_is_a_failure_not_a_quiet_fence(checker, capsys, monkeypatch, paths, expected):
    """An unbound agent and a quiet fence both produce 'no rows'; only `failed` tells them apart."""
    stub = None if paths == "import-error" else types.SimpleNamespace(_default_paths=paths)
    monkeypatch.setitem(sys.modules, "tree_write_fence", stub)   # None => ImportError on import

    rep = _report(checker, capsys)               # no --ledger: resolve via the fence; dry run

    assert rep["new_diverged"] == 0
    assert any(expected in f for f in rep["failed"]), rep["failed"]


def test_a_missing_ledger_is_quiet_and_creates_nothing(checker, capsys, tmp_path):
    """The fence creates its ledger lazily; no ledger yet is not a failure."""
    ledger = tmp_path / "session" / "tree-write-conflicts.jsonl"

    rep = _report(checker, capsys, "--ledger", str(ledger), "--apply")

    assert rep["ledger_present"] is False
    assert rep["new_diverged"] == 0 and rep["failed"] == []
    assert not ledger.parent.exists(), "a lane that only reads must not create the session dir"


def test_the_report_carries_the_fence_liveness_evidence(checker, capsys, tmp_path):
    """Zero rows from a quiet fence and from an inert one look the same ()."""
    ledger = _write_ledger(tmp_path, _row(NODE_A))

    fresh = _report(checker, capsys, "--ledger", str(ledger))
    assert fresh["fence"]["present"] is False and fresh["fence"]["baselines"] == 0
    assert fresh["failed"] == [], "a fresh box legitimately has no baselines"

    store = ledger.parent / checker.BASELINES_NAME
    store.mkdir()
    (store / "k1.json").write_text("{}", encoding="utf-8")
    (store / "k2.json").write_text("{}", encoding="utf-8")
    live = _report(checker, capsys, "--ledger", str(ledger))
    assert live["fence"]["present"] is True and live["fence"]["baselines"] == 2
    assert live["fence"]["newest_baseline_at"]


def test_the_fixture_baselines_dir_name_is_the_one_the_fence_uses(checker, tmp_path):
    """With --ledger the lane derives the baselines dir by NAME; the fence owns the real one."""
    env = dict(os.environ)
    env.update({"MIND_AGENT_DIR": str(tmp_path / "agent"), "MIND_AGENT": "alpha",
                "STORAGE_BACKEND": "local"})
    code = ("import sys; sys.path.insert(0, %r); import tree_write_fence as f; "
            "print(f._default_paths()[0].name)" % str(SCRIPTS))
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env,
                       timeout=120)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == checker.BASELINES_NAME


def test_the_wrapper_turns_a_python_failure_into_a_failed_line_not_a_clean_one():
    r = subprocess.run([BASH, str(CHECK_SH), "--no-such-flag"], capture_output=True, text=True,
                       timeout=120)

    assert r.returncode == 0, "an always-run lane must never block the loop"
    rep = json.loads(r.stdout)
    assert rep["new_diverged"] == 0
    assert rep["failed"] and rep["failed"][0].startswith("wrapper_failed"), rep


# --------------------------------------------- the lane as the battery runs it


def test_the_battery_lane_applies_and_reads_the_key_the_script_emits(checker, battery, capsys, tmp_path):
    """The generic battery tests derive their expectations from LANES, so a lane that
    lost apply_flag stays green there while production re-reports one row forever."""
    lane = next(l for l in battery.LANES if l["name"] == "tree-write-conflict-check")
    assert lane["script"] == CHECK_SH.name
    assert lane["apply_flag"] is True

    ledger = _write_ledger(tmp_path, _row(NODE_A))
    seeded = _report(checker, capsys, "--ledger", str(ledger))
    assert battery._findings_for(lane, seeded) == ["new_diverged=1"]

    _report(checker, capsys, "--ledger", str(ledger), "--apply")
    quiet = _report(checker, capsys, "--ledger", str(ledger))
    assert battery._findings_for(lane, quiet) == []
    assert battery._findings_for(lane, dict(quiet, failed=["x"])) == ["failed=1"]


# ----------------------------------------- the writer's output, not a hand-made row


def test_a_conflict_logged_by_the_real_fence_is_reported_once_by_the_lane(tmp_path):
    """record -> another writer lands -> check, through the real wrapper; then the lane."""
    agent_dir = tmp_path / "agent"
    (agent_dir / "session").mkdir(parents=True)
    node = tmp_path / NODE_REL
    node.parent.mkdir(parents=True)
    node.write_text(BASE_BODY, encoding="utf-8")
    env = dict(os.environ)
    env.update({"MIND_AGENT_DIR": str(agent_dir), "MIND_AGENT": "alpha",
                "STORAGE_BACKEND": "local"})

    def hook(op):
        payload = json.dumps({"session_id": "", "tool_input": {"file_path": str(node)}})
        r = subprocess.run([BASH, str(HOOK_SH), op], input=payload, capture_output=True,
                           text=True, env=env, timeout=120)
        assert r.returncode == 0, r.stderr
        return r

    def lane(*args):
        r = subprocess.run([BASH, str(CHECK_SH), *args], capture_output=True, text=True,
                           env=env, timeout=120)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)

    ledger = agent_dir / "session" / "tree-write-conflicts.jsonl"

    # guard-7706: prove the lane resolves under tmp_path BEFORE anything is written.
    probe = lane()
    assert probe.get("ledger") and Path(probe["ledger"]).resolve() == ledger.resolve(), probe
    assert probe["ledger_present"] is False and probe["new_diverged"] == 0

    hook("record")
    node.write_text(BASE_BODY + B_SECTION, encoding="utf-8")        # writer B lands
    hook("check")

    row = json.loads(ledger.read_text().splitlines()[-1])
    assert row["verdict"] == "DIVERGED"
    assert row["scheme"] == F.HASH_SCHEME, (
        "the lane trusts only rows that name a scheme: without the stamp every real "
        "conflict is counted as legacy_unverified and never reported")

    seen = lane()
    assert seen["new_diverged"] == 1 and seen["nodes"] == [str(node)]
    assert seen["failed"] == [] and seen["legacy_unverified"] == 0
    assert seen["fence"]["baselines"] == 1, "the lane must count the baseline the fence just recorded"

    assert lane("--apply")["new_diverged"] == 1
    again = lane("--apply")
    assert again["new_diverged"] == 0 and again["failed"] == []
