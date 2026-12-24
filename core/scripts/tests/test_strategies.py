"""strategies.py: one parser for the extracted-strategies store (item 334)."""
import datetime
import importlib.util
import io
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
ROOT = HERE.parents[2]
_spec = importlib.util.spec_from_file_location("strategies", SCRIPTS / "strategies.py")
st = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(st)

TODAY = datetime.date(2026, 10, 21)

# The file's real shape (zeta's capture of 2026-10-21, five strategies, three stale):
# front matter with strategies_count, "## Strategy N: title" sections, markdown-bold
# list fields, a quoted date, a contested status with prose after it, an annotated
# label, and prose between fields.
FIXTURE = """---
title: Extracted Strategies
strategies_count: 5
last_updated: 2026-09-28
---

# Extracted Strategies

Strategies mined by /reflect --extract-patterns.

## Strategy 1: Verify the deploy before claiming it

- **condition**: When a deploy reports success
- **action**: Read the health endpoint twice
- **status**: contested — two counterexamples on 2026-09-01
- **last_reinforced**: "2026-09-02"
- **times_applied**: 0
- **last_applied**: null

## Strategy 2: Probe with the canonical script

- **condition**: When a blocker is about to be filed
- **action**: Run the skill's companion script first
- **sample_size**: 7
- **status**: active
- **last_reinforced**: 2026-04-08
- **times_applied**: 0
- **last_applied**: null

## Strategy 3: Schema before census

- **condition**: When counting a field over a store
- **action**: Read one record first
- **status**: active
- **last_reinforced**: 2026-07-10
- **times_applied (counter dead before 2026-12)**: 0

Notes: seen on three boxes.

- **last_applied**: null

## Strategy 4: Two queries for a fix

- **condition**: When applying a framework fix
- **action**: Query subject and mechanism
- **status**: active
- **last_reinforced**: 2026-07-10
- **times_applied**: 0
- **last_applied**: null

## Strategy 5: Recent strategy

- **condition**: When a partner looks silent
- **action**: Read last_active first
- **sample_size**: 3
- **status**: active
- **last_reinforced**: 2026-09-28
- **times_applied**: 0
- **last_applied**: null
"""


@pytest.fixture
def store(tmp_path):
    p = tmp_path / "knowledge" / "strategies" / "extracted-strategies.md"
    p.parent.mkdir(parents=True)
    p.write_text(FIXTURE, encoding="utf-8")
    return p


def run(argv, store, capsys, stdin=None, today=TODAY):
    rc = st.main(argv, path=store, today=today,
                 stdin=io.StringIO(stdin) if stdin is not None else None)
    out = capsys.readouterr().out
    try:
        return rc, json.loads(out)
    except ValueError:
        return rc, out


def sections(text):
    """Every strategy section's text, keyed by id."""
    parts = text.split("\n## Strategy ")
    return {int(p.split(":", 1)[0]): p for p in parts[1:]}


def test_list_parses_the_real_format_with_positive_control(store, capsys):
    rc, r = run(["list", "--json"], store, capsys)
    assert rc == 0 and r["status"] == "ok"
    assert r["parsed"] == 5 == r["declared_count"]
    assert r["bytes"] == len(FIXTURE.encode("utf-8"))
    # the measured answer for this shape: strategies 2-4, not a confident zero
    assert r["stale"] == [2, 3, 4] and r["undecided"] == []
    assert r["counter_live"] is False
    one = r["strategies"][0]
    assert one["status"] == "contested" and one["stale"] is False
    assert one["last_reinforced"] == "2026-09-02" and one["days_since_reinforced"] == 49
    assert r["strategies"][2]["times_applied"] == 0      # annotated label still read


def test_stale_boundary_31_vs_30_days(store, capsys):
    s5 = datetime.date(2026, 9, 28)
    _, r = run(["list", "--json"], store, capsys, today=s5 + datetime.timedelta(days=31))
    assert 5 in r["stale"]
    _, r = run(["list", "--json"], store, capsys, today=s5 + datetime.timedelta(days=30))
    assert 5 not in r["stale"]
    _, r = run(["list", "--json", "--stale-days", "10"], store, capsys,
               today=s5 + datetime.timedelta(days=29))
    assert 5 in r["stale"]


def test_apply_bumps_once_and_counter_goes_live(store, capsys):
    rc, r = run(["apply", "2,4"], store, capsys, today=datetime.date(2026, 12, 20))
    assert rc == 0 and r["applied"] == [
        {"id": 2, "times_applied": 1, "last_applied": "2026-12-20"},
        {"id": 4, "times_applied": 1, "last_applied": "2026-12-20"}]
    _, r = run(["list", "--json"], store, capsys, today=datetime.date(2026, 12, 20))
    assert r["counter_live"] is True
    rows = {s["id"]: s for s in r["strategies"]}
    assert rows[2]["times_applied"] == 1 and rows[2]["last_applied"] == "2026-12-20"
    assert rows[2]["stale"] is False and rows[3]["times_applied"] == 0
    run(["apply", "strategy-2"], store, capsys)
    _, r = run(["list", "--json"], store, capsys)
    assert {s["id"]: s for s in r["strategies"]}[2]["times_applied"] == 2


def test_writes_touch_only_the_named_lines(store, capsys):
    before = sections(store.read_text(encoding="utf-8"))
    run(["apply", "3"], store, capsys, today=datetime.date(2026, 12, 20))
    text = store.read_text(encoding="utf-8")
    after = sections(text)
    assert {k: v for k, v in after.items() if k != 3} == {k: v for k, v in before.items() if k != 3}
    assert "- **times_applied (counter dead before 2026-12)**: 1" in after[3]
    assert "- **last_applied**: 2026-12-20" in after[3] and "Notes: seen on three boxes." in after[3]
    assert text.startswith(FIXTURE.split("## Strategy 1")[0])
    run(["reinforce", "1"], store, capsys, today=datetime.date(2026, 12, 20))
    one = sections(store.read_text(encoding="utf-8"))[1]
    assert '- **last_reinforced**: "2026-12-20"' in one     # quotes kept
    assert "sample_size" not in one                           # absent stays absent


def test_reinforce_sets_date_and_bumps_sample(store, capsys):
    rc, r = run(["reinforce", "2"], store, capsys, today=datetime.date(2026, 12, 20))
    assert rc == 0 and r["sample_size"] == 8 and r["last_reinforced"] == "2026-12-20"
    _, r = run(["list", "--json"], store, capsys, today=datetime.date(2026, 12, 20))
    assert {s["id"]: s for s in r["strategies"]}[2]["days_since_reinforced"] == 0


def test_add_appends_numbers_and_initialises(store, capsys):
    rec = {"condition": "When a store write cats a file", "action": "Assert the file first",
           "strategy_type": "enabling", "confidence": 0.4, "sample_size": 2,
           "first_observed": "2026-10-01", "title": "Assert before cat"}
    rc, r = run(["add"], store, capsys, stdin=json.dumps(rec), today=datetime.date(2026, 12, 20))
    assert rc == 0 and r["id"] == 6 and r["title"] == "Assert before cat"
    text = store.read_text(encoding="utf-8")
    assert text.startswith(FIXTURE.split("## Strategy 1")[0]
                           .replace("strategies_count: 5", "strategies_count: 6")
                           .replace("last_updated: 2026-09-28", "last_updated: 2026-12-20"))
    assert FIXTURE.split("---\n", 2)[2].rstrip("\n") in text            # nothing lost
    six = sections(text)[6]
    for line in ("- **strategy_type**: enabling", "- **confidence**: 0.4",
                 "- **first_observed**: 2026-10-01", "- **last_reinforced**: 2026-12-20",
                 "- **status**: active", "- **times_applied**: 0", "- **last_applied**: null"):
        assert line in six
    _, r = run(["list", "--json"], store, capsys, today=datetime.date(2026, 12, 20))
    assert r["parsed"] == 6 == r["declared_count"]


def test_add_refuses_a_condition_already_present(store, capsys):
    before = store.read_bytes()
    rec = {"condition": "  when a BLOCKER is about to be   filed. ", "action": "x"}
    rc, r = run(["add"], store, capsys, stdin=json.dumps(rec))
    assert rc == 1 and r["status"] == "duplicate" and r["id"] == 2
    assert "strategies.sh reinforce 2" in r["error"]
    assert store.read_bytes() == before


@pytest.mark.parametrize("rec", [
    {"condition": "c"},                                          # no action
    {"condition": "c", "action": "a", "status": "retired"},      # script-owned key
    {"condition": "c", "action": "a", "first_observed": "soon"},
    ["not", "an", "object"],
])
def test_add_refuses_bad_input(store, capsys, rec):
    before = store.read_bytes()
    rc, r = run(["add"], store, capsys, stdin=json.dumps(rec))
    assert rc == 1 and r["status"] == "refused" and store.read_bytes() == before


def test_add_creates_a_missing_store(tmp_path, capsys):
    p = tmp_path / "extracted-strategies.md"
    rc, r = run(["add"], p, capsys, stdin=json.dumps({"condition": "c", "action": "a"}))
    assert rc == 0 and r["id"] == 1
    _, r = run(["list", "--json"], p, capsys)
    assert r["parsed"] == 1 == r["declared_count"] and r["strategies"][0]["title"] == "c"



def test_missing_status_is_undecided_and_null_date_means_today(store, capsys):
    store.write_text(FIXTURE.replace("- **status**: active\n- **last_reinforced**: 2026-04-08",
                                     "- **last_reinforced**: 2026-04-08"), encoding="utf-8")
    _, r = run(["list", "--json"], store, capsys)
    assert r["stale"] == [3, 4] and r["undecided"] == [2]
    rec = {"condition": "new", "action": "a", "last_reinforced": None}
    run(["add"], store, capsys, stdin=json.dumps(rec), today=datetime.date(2026, 12, 20))
    assert "- **last_reinforced**: 2026-12-20" in sections(store.read_text(encoding="utf-8"))[6]

def test_unknown_id_refused_nothing_written(store, capsys):
    before = store.read_bytes()
    rc, r = run(["apply", "2,9"], store, capsys)
    assert rc == 1 and "9" in r["error"] and store.read_bytes() == before
    rc, _ = run(["apply", "two"], store, capsys)
    assert rc == 1


@pytest.mark.parametrize("mutate", [
    lambda t: t.replace("## Strategy 4: Two", "## Strategy Four: Two"),    # heading form
    lambda t: t.replace("## Strategy 5:", "## Strategy 2:"),                # duplicate number
    lambda t: t.replace("strategies_count: 5", "strategies_count: 6"),      # declared count
    lambda t: t.replace("- **", "* ").replace("**:", ":"),                  # fields not bold
    lambda t: t.replace("# Extracted Strategies\n", "# Extracted Strategies\n- **status**: active\n"),
    lambda t: t.replace("- **times_applied**: 0\n- **last_applied**: null\n\n## Strategy 5",
                        "- **times_applied**: lots\n- **last_applied**: null\n\n## Strategy 5"),
])
def test_garbled_store_exits_2_and_is_not_written(store, capsys, mutate):
    store.write_text(mutate(FIXTURE), encoding="utf-8")
    before = store.read_bytes()
    rc_list, r = run(["list", "--json"], store, capsys)
    rc_apply, _ = run(["apply", "4"], store, capsys)
    if rc_list == 0:        # only the non-number counter: list reads it as undecided
        assert r["undecided"] == [4]
    else:
        assert rc_list == 2 and r["status"] == "unreadable" and "parsed" not in r
    assert rc_apply == 2 and store.read_bytes() == before


def test_missing_or_undecodable_store_exits_2(tmp_path, store, capsys):
    rc, r = run(["list"], tmp_path / "nope.md", capsys)
    assert rc == 2 and "missing" in r["error"]
    rc, _ = run(["apply", "1"], tmp_path / "nope.md", capsys)
    assert rc == 2 and not (tmp_path / "nope.md").exists()
    store.write_bytes(b"\xff\xfe garbage")
    rc, r = run(["list"], store, capsys)
    assert rc == 2 and "unreadable" in r["error"]


def test_list_answers_none_where_no_strategy_was_ever_added(tmp_path, capsys):
    """init-world makes the folder and its _index.yaml; the first `add` makes the store."""
    (tmp_path / "_index.yaml").write_text("count: 0\nentries: []\n", encoding="utf-8")
    p = tmp_path / "extracted-strategies.md"
    rc, r = run(["list", "--json"], p, capsys)
    assert rc == 0 and r["status"] == "ok" and r["parsed"] == 0 and r["stale"] == [] == r["strategies"]
    assert "no store file" in r["note"] and not p.exists()
    rc, out = run(["list"], p, capsys)
    assert rc == 0 and "0 parsed" in out and "no store file" in out
    # only the list has an answer there: the two that change a strategy are refused as before
    for cmd in (["apply", "1"], ["reinforce", "1"]):
        rc, r = run(cmd, p, capsys)
        assert rc == 2 and "missing" in r["error"] and not p.exists()
    run(["add"], p, capsys, stdin=json.dumps({"condition": "c", "action": "a"}))
    _, r = run(["list", "--json"], p, capsys)
    assert r["parsed"] == 1 and "note" not in r


def test_concurrent_applies_lose_nothing(store, capsys):
    def worker(sid):
        for _ in range(5):
            st.modify(store, lambda t, sid=sid: st.apply_text(t, [sid], TODAY))
    threads = [threading.Thread(target=worker, args=(i,)) for i in (2, 2, 5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    _, r = run(["list", "--json"], store, capsys)
    rows = {s["id"]: s["times_applied"] for s in r["strategies"]}
    assert rows == {1: 0, 2: 10, 3: 0, 4: 0, 5: 5}
    assert not store.with_suffix(".lock").exists()


def test_text_mode_names_the_stale(store, capsys):
    rc, out = run(["list"], store, capsys)
    assert rc == 0 and "stale (active, last_reinforced > 30 d, times_applied 0): [2, 3, 4]" in out
    assert "counter_live: false" in out


def test_store_path_is_under_the_world_dir():
    from _paths import WORLD_DIR
    assert st.store_path() == Path(WORLD_DIR) / "knowledge" / "strategies" / "extracted-strategies.md"


def test_wrapper_follows_the_repo_pattern():
    sh = (SCRIPTS / "strategies.sh").read_text(encoding="utf-8").splitlines()
    assert sh[0] == "#!/usr/bin/env bash"
    assert sh[2:] == ['set -euo pipefail',
                      'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                      'cd "$PROJECT_ROOT"',
                      'source "$CORE_ROOT/scripts/_platform.sh"',
                      'exec python3 "$CORE_ROOT/scripts/strategies.py" "$@"']


def test_prose_calls_the_script():
    skill = (ROOT / ".claude/skills/reflect-on-self/SKILL.md").read_text(encoding="utf-8")
    step3 = skill[skill.index("## Step 3: Strategy Extraction"):skill.index("## Step 4:")]
    assert step3.count("strategies.sh add") == 3
    assert "Write to extracted-strategies.md" not in step3
    assert "times_applied: 0" not in step3
    mode = (ROOT / "core/config/reflect-modes/outcome-hypothesis-2.md").read_text(encoding="utf-8")
    s77e = mode[mode.index("## Step 7.7e:"):mode.index("## Step 7.7f:")]
    assert "strategies.sh apply" in s77e and "Increment" not in s77e
    curate = (ROOT / "core/config/reflect-maintain-modes/curate-memory.md").read_text(encoding="utf-8")
    s1a = curate[curate.index("### 1a: Stale Strategies"):curate.index("### 1b")]
    assert "strategies.sh list" in s1a and "world-cat.sh" not in s1a
    assert "counter_live" in s1a and "guard-841" in s1a



@pytest.mark.skipif(os.name == "nt", reason="the 2 s probe is POSIX-only")
def test_add_refuses_an_idle_stdin_instead_of_waiting():
    # stdin is a pipe nobody writes to or closes; the refusal comes before any store access
    p = subprocess.Popen([sys.executable, str(SCRIPTS / "strategies.py"), "add"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        rc = p.wait(timeout=20)
        out = p.stdout.read()
    finally:
        p.stdin.close()
        if p.poll() is None:
            p.kill()
    assert rc == 1 and "idle" in json.loads(out)["error"]
