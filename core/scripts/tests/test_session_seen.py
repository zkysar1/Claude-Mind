"""Tests for session_seen -- the per-session ledger behind the worker light prime's re-entry reads.

The property under test: a session's first read prints whole, and each later read prints only what
the session has not been shown, naming what it left out. Every failure path prints MORE, never less.
"""
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])

import session_seen as ss  # noqa: E402

SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
REREAD = "bash core/scripts/reasoning-bank-read.sh --id <id>"


def _recs(*ids):
    return [{"id": i, "title": "lesson " + i} for i in ids]


def test_first_read_prints_whole_and_records_every_id(tmp_path):
    ledger = tmp_path / "light-prime-seen-reasoning-bank"
    text = json.dumps(_recs("rb-3", "rb-2", "rb-1"))
    out, update = ss.filter_json(text, "reasoning-bank", REREAD, ledger)
    assert out == text
    assert update[0] == {"rb-1", "rb-2", "rb-3"}


def test_later_read_prints_only_unseen_records_and_names_the_rest(tmp_path):
    ledger = tmp_path / "light-prime-seen-reasoning-bank"
    assert ss.write_ledger(ledger, {"rb-1", "rb-2", "rb-3"}, "2026-12-01T10:00:00")
    out, update = ss.filter_json(json.dumps(_recs("rb-4", "rb-3", "rb-2")), "reasoning-bank", REREAD, ledger)
    note, body = out.split("\n", 1)
    assert [r["id"] for r in json.loads(body)] == ["rb-4"]
    assert "1 of these 3 newest reasoning-bank entries are new" in note
    assert "rb-3 rb-2" in note and REREAD in note and "2026-12-01T10:00:00Z" in note
    assert update == ({"rb-1", "rb-2", "rb-3", "rb-4"}, "2026-12-01T10:00:00")


def test_no_session_folder_prints_whole_and_records_nothing():
    text = json.dumps(_recs("rb-1"))
    assert ss.filter_json(text, "reasoning-bank", REREAD, None) == (text, None)


@pytest.mark.parametrize("text", ["NOT JSON {{{", json.dumps({"id": "rb-1"})], ids=["garbage", "not-a-list"])
def test_a_read_that_is_not_a_json_list_prints_unchanged(tmp_path, text):
    ledger = tmp_path / "light-prime-seen-reasoning-bank"
    ss.write_ledger(ledger, {"rb-1"}, "2026-12-01T10:00:00")
    assert ss.filter_json(text, "reasoning-bank", REREAD, ledger) == (text, None)


def test_an_unreadable_ledger_reads_as_nothing_seen(tmp_path):
    ledger = tmp_path / "light-prime-seen-reasoning-bank"
    ledger.write_bytes(b"\xff\xfe not utf-8 \xff")
    assert ss.read_ledger(ledger) is None
    text = json.dumps(_recs("rb-1"))
    out, update = ss.filter_json(text, "reasoning-bank", REREAD, ledger)
    assert out == text and update[0] == {"rb-1"}


def test_ledger_path_needs_both_agent_and_session(monkeypatch, tmp_path):
    monkeypatch.delenv(ss.SEEN_DIR_ENV, raising=False)
    monkeypatch.delenv("MIND_SID", raising=False)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    assert ss.ledger_path("guardrails") is None
    monkeypatch.setenv(ss.SEEN_DIR_ENV, str(tmp_path / "absent"))
    assert ss.ledger_path("guardrails") is None, "a folder that does not exist is no session to key on"
    monkeypatch.setenv(ss.SEEN_DIR_ENV, str(tmp_path))
    assert ss.ledger_path("guardrails") == tmp_path / "light-prime-seen-guardrails"


def test_the_cli_prints_whole_then_only_the_new_entries(tmp_path):
    env = dict(os.environ, SESSION_SEEN_DIR=str(tmp_path), STORAGE_BACKEND="local")  # guard-955
    cmd = [sys.executable, str(SCRIPTS / "session_seen.py"), "filter-json", "--kind", "reasoning-bank",
           "--reread", REREAD]
    first = json.dumps(_recs("rb-2", "rb-1"))
    r1 = subprocess.run(cmd, input=first, capture_output=True, text=True, env=env, timeout=30)
    assert r1.returncode == 0, r1.stderr
    assert r1.stdout == first + "\n"
    r2 = subprocess.run(cmd, input=json.dumps(_recs("rb-3", "rb-2")), capture_output=True, text=True,
                        env=env, timeout=30)
    assert r2.returncode == 0, r2.stderr
    note, body = r2.stdout.rstrip("\n").split("\n", 1)
    assert [r["id"] for r in json.loads(body)] == ["rb-3"] and "rb-2" in note
    seen = (tmp_path / "light-prime-seen-reasoning-bank").read_text().split()
    assert {"rb-1", "rb-2", "rb-3"} <= set(seen)


# ── light-prime-recency.sh: the worker light prime's one recency call ─────────
# Run as a subprocess over FAKE readers copied beside the real wrapper and filter,
# so no daemon and no live store is touched (the guardrail-manifest.sh test shape).

_RB_TWO = json.dumps(_recs("rb-2", "rb-1"))


def _recency_env(tmp_path, rb_json=_RB_TWO, rb_rc=0, gm_rc=0, filter_ok=True):
    d = tmp_path / "scripts"
    d.mkdir(parents=True)
    shutil.copy(SCRIPTS / "light-prime-recency.sh", d / "light-prime-recency.sh")
    if filter_ok:
        shutil.copy(SCRIPTS / "session_seen.py", d / "session_seen.py")
    else:
        (d / "session_seen.py").write_text("import sys\nsys.stdout.write('HALF')\nsys.exit(1)\n")
    (d / "_paths.sh").write_text("# stub: the wrapper sources this; nothing here is used\n")
    (tmp_path / "rb.json").write_text(rb_json)
    (d / "reasoning-bank-read.sh").write_text(
        "#!/usr/bin/env bash\ncat {}\nexit {}\n".format(shlex.quote((tmp_path / "rb.json").as_posix()), rb_rc))
    (d / "guardrail-manifest.sh").write_text(
        '#!/usr/bin/env bash\necho "MANIFEST $*"\nexit {}\n'.format(gm_rc))
    seen = tmp_path / "seen"
    seen.mkdir()
    return d / "light-prime-recency.sh", seen


def _recency(script, seen):
    env = dict(os.environ, SESSION_SEEN_DIR=str(seen), STORAGE_BACKEND="local")  # guard-955
    return subprocess.run([BASH, script.as_posix()], capture_output=True, text=True, env=env, timeout=60)


def test_recency_prints_both_reads_whole_then_only_what_is_new(tmp_path):
    script, seen = _recency_env(tmp_path)
    r1 = _recency(script, seen)
    assert r1.returncode == 0, r1.stderr
    assert r1.stdout == _RB_TWO + "\nMANIFEST --session-delta\n"
    (tmp_path / "rb.json").write_text(json.dumps(_recs("rb-3", "rb-2")))
    r2 = _recency(script, seen)
    assert r2.returncode == 0, r2.stderr
    note, body, manifest = r2.stdout.rstrip("\n").split("\n")
    assert [r["id"] for r in json.loads(body)] == ["rb-3"]
    assert "Not repeated, shown earlier this session: rb-2" in note
    assert manifest == "MANIFEST --session-delta"


def test_recency_a_failed_filter_prints_the_whole_window_not_half(tmp_path):
    script, seen = _recency_env(tmp_path, filter_ok=False)
    r = _recency(script, seen)
    assert r.returncode == 0
    assert r.stdout == _RB_TWO + "\nMANIFEST --session-delta\n" and "HALF" not in r.stdout
    assert "the session filter failed" in r.stderr


def test_recency_a_failed_read_is_named_and_the_other_read_still_runs(tmp_path):
    script, seen = _recency_env(tmp_path, rb_rc=1)
    r = _recency(script, seen)
    assert r.returncode == 1
    assert "reasoning-bank-read.sh --recent FAILED" in r.stderr
    assert r.stdout.endswith("MANIFEST --session-delta\n")
    script2, seen2 = _recency_env(tmp_path / "second", gm_rc=1)
    r2 = _recency(script2, seen2)
    assert r2.returncode == 1 and "guardrail-manifest.sh --session-delta FAILED" in r2.stderr
