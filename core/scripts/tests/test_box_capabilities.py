"""test_box_capabilities.py -- the CHECK and fleet-read halves of .

box_capabilities.py answers "does THIS box run with its important features on?"
and turns carriers back into per-box readings for CapabilityAlertProbe. Pinned:
  1. Each check maps its real inputs onto the token grammar, including the
     negatives (`unknown` when the box cannot tell, never a guess).
  2. The strings the embedding mapping keys on still exist in retrieve.py, the
     hooks path still equals the installer's, and the caps grammar still equals
     the guard heartbeat-tick.sh applies. Each pair is two files that must agree.
  3. The daemon-env check reads only the named settings out of a real process's
     environ (Linux; a live child process is the fixture).
  4. Carrier rows fold into per-box liveness and readings; signals round-trip;
     the open-goal scan reads one queue pass and refuses to answer blind.
"""
from __future__ import annotations

import json
import os
import re
import string
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
REPO = CORE_SCRIPTS.parent.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

import box_capabilities as bc  # noqa: E402


# --- 1. embedding mapping ----------------------------------------------------

class _FakeRetrieve:
    def __init__(self, status):
        self.status = status

    def embedding_channel_status(self):
        if isinstance(self.status, Exception):
            raise self.status
        return self.status


class _FakeVendor:
    def __init__(self, missing):
        self.missing = missing

    def stack_absent_reason(self):
        return self.missing


@pytest.mark.parametrize("status,missing,expected", [
    ("alive", None, "ok"),
    ("off", None, "off:disabled"),
    ("DEAD: flags ON but no per-box index -- token-only on this box", "fastembed is not importable",
     "off:no-index-no-library"),
    ("DEAD: flags ON but no per-box index -- token-only on this box", None, "off:no-index"),
    ("DEAD: index present but this process cannot import the encoder stack (x)", None,
     "off:no-library"),
    ("DRIFT: per-box index model 'a' != configured 'b'", None, "off:model-drift"),
    ("DEAD: the last scoring attempt in this process degraded", None, "off:dead"),
    ("DEAD: _embedding_retrieval unavailable (ImportError)", None, "off:dead"),
    ("something nobody wrote yet", None, "unknown"),
    (RuntimeError("boom"), None, "unknown"),
])
def test_embedding_status_maps_onto_tokens(monkeypatch, status, missing, expected):
    monkeypatch.setitem(sys.modules, "retrieve", _FakeRetrieve(status))
    monkeypatch.setitem(sys.modules, "_vendor_path", _FakeVendor(missing))
    assert bc.check_embedding(REPO) == expected


def test_the_embedding_prefixes_still_exist_in_retrieve():
    """The mapping keys on retrieve.embedding_channel_status()'s own wording. If
    that wording changes, a DEAD box would read `off:dead` (still an alert) or
    `unknown` (no alert): this pins the specific reasons to the source."""
    src = (CORE_SCRIPTS / "retrieve.py").read_text(encoding="utf-8")
    body = src[src.index("def embedding_channel_status"):]
    body = body[:body.index("\ndef ")]
    for needle in ('return "off"', 'return "alive"',
                   '"DEAD: flags ON but no per-box index',
                   '"DEAD: index present but this process cannot import',
                   '"DRIFT: '):
        assert needle in body, f"retrieve.embedding_channel_status no longer says {needle!r}"


# --- 2. pinned pairs -----------------------------------------------------------

def test_hooks_path_equals_the_installer_want():
    sh = (CORE_SCRIPTS / "install-git-hooks.sh").read_text(encoding="utf-8")
    m = re.search(r'^WANT="([^"]+)"', sh, re.M)
    assert m, "install-git-hooks.sh no longer declares WANT"
    assert bc.HOOKS_PATH == m.group(1)


def test_caps_grammar_equals_the_tick_guard():
    sh = (CORE_SCRIPTS / "heartbeat-tick.sh").read_text(encoding="utf-8")
    m = re.search(r"_hb_re_caps='([^']+)'", sh)
    assert m, "heartbeat-tick.sh no longer guards the caps field"
    # The shell spells the lowercase letters out: bash =~ ranges follow the
    # locale's collation, so [a-z] there also accepted capitals ().
    assert m.group(1) == bc.CAPS_RE.pattern.replace("a-z", string.ascii_lowercase)


def test_every_off_reason_a_check_returns_has_plain_words():
    src = (CORE_SCRIPTS / "box_capabilities.py").read_text(encoding="utf-8")
    reasons = set(re.findall(r'"off:([a-z0-9-]+)"', src))
    assert reasons, "positive control: the literal scan found the checks' reasons"
    # daemon-env builds its reason from DAEMON_ENV_KEYS tokens.
    toks = [tok for _, tok in bc.DAEMON_ENV_KEYS]
    reasons |= set(toks) | {"-".join(toks)}
    missing = sorted(r for r in reasons if r not in bc.REASON_TEXT)
    assert missing == [], f"reasons with no REASON_TEXT entry: {missing}"


# --- 3. hooks ------------------------------------------------------------------

def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True,
                          timeout=30)


def test_hooks_check_walks_unset_other_and_ok(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    repo = tmp_path / "repo"
    repo.mkdir()
    assert _git(repo, "init", "-q").returncode == 0
    assert bc.check_hooks(repo) == "off:unset"
    assert _git(repo, "config", "--local", "core.hooksPath", "elsewhere").returncode == 0
    assert bc.check_hooks(repo) == "off:other-path"
    assert _git(repo, "config", "--local", "core.hooksPath", bc.HOOKS_PATH).returncode == 0
    if os.name == "nt":
        # No exec bit to read on Windows; the path is the whole check.
        assert bc.check_hooks(repo) == "ok"
        return
    assert bc.check_hooks(repo) == "off:no-hooks-dir"
    hook = repo / bc.HOOKS_PATH / "pre-commit"
    hook.parent.mkdir(parents=True)
    hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    hook.chmod(0o644)
    assert bc.check_hooks(repo) == "off:not-executable"
    hook.chmod(0o755)
    assert bc.check_hooks(repo) == "ok"


def test_hooks_check_outside_a_repo_is_unknown(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    assert bc.check_hooks(tmp_path) == "unknown"


def test_this_checkout_reads_ok_when_its_hooks_are_installed():
    """Positive control on the real repo, where install-git-hooks.sh has run."""
    proc = _git(REPO, "config", "--local", "--get", "core.hooksPath")
    if proc.stdout.strip() != bc.HOOKS_PATH:
        pytest.skip("this checkout's hooks are not installed")
    assert bc.check_hooks(REPO) == "ok"


# --- 4. daemon env -------------------------------------------------------------

def test_daemon_env_is_unknown_off_linux(monkeypatch, tmp_path):
    monkeypatch.setattr(bc.sys, "platform", "win32")
    assert bc.check_daemon_env(tmp_path) == "unknown"


def _daemon_root(tmp_path, monkeypatch, settings_env):
    root = tmp_path / "root"
    (root / ".claude").mkdir(parents=True)
    (root / ".claude" / "settings.json").write_text(
        json.dumps({"env": settings_env}), encoding="utf-8")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    monkeypatch.setenv("RUNTIME_DIR", str(run_dir))
    return root, run_dir


def _spawn(env_overrides, *, marker="mind_api"):
    env = {k: v for k, v in os.environ.items() if k not in ("TZ", "OWNCLOUD_GZIP_STORES")}
    env.update(env_overrides)
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", marker], env=env)
    # Popen returns when exec closes its error pipe, a moment before the kernel fills in the
    # new command line. On a busy box the check read it empty and answered "unknown".
    cmdline, end = Path("/proc/%d/cmdline" % proc.pid), time.monotonic() + 10
    while not cmdline.read_bytes() and time.monotonic() < end:
        time.sleep(0.01)
    return proc


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="/proc environ is Linux-only")
def test_daemon_env_compares_only_the_named_settings(tmp_path, monkeypatch):
    want = {"TZ": "UTC", "OWNCLOUD_GZIP_STORES": "store-a", "UNRELATED": "x"}
    root, run_dir = _daemon_root(tmp_path, monkeypatch, want)
    cases = [
        ({"TZ": "UTC", "OWNCLOUD_GZIP_STORES": "store-a"}, "mind_api", "ok"),
        ({"OWNCLOUD_GZIP_STORES": "store-a"}, "mind_api", "off:tz"),
        ({"TZ": "UTC"}, "mind_api", "off:gzip"),
        ({"TZ": "America/Chicago"}, "mind_api", "off:tz-gzip"),
        # A pid file naming some other process is stale, not a verdict.
        ({"TZ": "UTC", "OWNCLOUD_GZIP_STORES": "store-a"}, "other-service", "unknown"),
    ]
    for env, marker, expected in cases:
        proc = _spawn(env, marker=marker)
        try:
            (run_dir / "daemon.pid").write_text(str(proc.pid), encoding="utf-8")
            assert bc.check_daemon_env(root) == expected, (env, marker)
        finally:
            proc.kill()
            proc.wait(timeout=10)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="/proc environ is Linux-only")
def test_daemon_env_without_a_live_daemon_is_unknown(tmp_path, monkeypatch):
    root, run_dir = _daemon_root(tmp_path, monkeypatch, {"TZ": "UTC"})
    assert bc.check_daemon_env(root) == "unknown", "no pid file"
    (run_dir / "daemon.pid").write_text("999999999", encoding="utf-8")
    assert bc.check_daemon_env(root) == "unknown", "a pid with no process"


# --- 5. grammar, compute, cache --------------------------------------------------

def test_encode_decode_round_trip_and_drops_bad_parts():
    statuses = {"embedding": "off:no-index", "hooks": "ok", "daemon-env": "unknown"}
    assert bc.decode(bc.encode(statuses)) == statuses
    assert bc.decode("embedding=ok;bogus;hooks=off:unset;daemon-env=maybe") == {
        "embedding": "ok", "hooks": "off:unset"}
    for bad in (None, "", "EMBEDDING=ok", "embedding=ok\";x", "a" * 201, 5):
        assert bc.decode(bad) is None, bad


def test_compute_turns_a_raising_or_malformed_check_into_unknown(monkeypatch):
    def boom(root):
        raise RuntimeError("x")
    monkeypatch.setattr(bc, "FEATURES", (
        bc.Feature("a", "A", "fix a", boom),
        bc.Feature("b", "B", "fix b", lambda root: "Off:Shouting"),
        bc.Feature("c", "C", "fix c", lambda root: "off:real-reason"),
    ))
    assert bc.compute(REPO) == {"a": "unknown", "b": "unknown", "c": "off:real-reason"}


def test_write_caches_one_line_the_tick_accepts(tmp_path, monkeypatch):
    monkeypatch.setattr(bc, "FEATURES", (
        bc.Feature("embedding", "embedding search", "fix", lambda root: "off:no-index"),
        bc.Feature("hooks", "git hooks", "fix", lambda root: "ok"),
    ))
    line = bc.write(tmp_path)
    p = bc.cache_path(tmp_path)
    # Bytes: read_text would translate a Windows "\r\n" back and hide it.
    assert p.read_bytes() == line.encode("utf-8") and line.endswith("\n")
    assert b"\r" not in p.read_bytes()
    epoch, at, caps = line.split()
    assert re.match(r"^[1-9][0-9]{0,11}$", epoch) and abs(int(epoch) - time.time()) < 60
    assert re.match(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}$", at)
    assert bc.CAPS_RE.match(caps) and caps == "embedding=off:no-index;hooks=ok"
    assert bc.read_cache(tmp_path)["caps"] == {"embedding": "off:no-index", "hooks": "ok"}
    assert [x.name for x in p.parent.iterdir()] == [p.name], "no tmp left behind"


# --- 6. signals ------------------------------------------------------------------

def test_signals_round_trip_for_every_feature():
    from gates.origin_signal import is_valid
    for key in bc.FEATURE_KEYS:
        sig = bc.signal_for(key, "alpha", "Acme-Laptop7.local")
        assert sig == f"drift_detected:capability-off-{key}-alpha-on-acme-laptop7-local"
        assert is_valid(sig)
        assert bc.parse_signal(sig, "alpha") == (key, "acme-laptop7-local")
        assert bc.parse_signal(sig, "bravo") is None, "another agent's goal is not ours"
    assert bc.parse_signal("drift_detected:capability-off-nofeature-alpha-on-x", "alpha") is None
    assert bc.parse_signal("drift_detected:store-overcap-shared-stores", "alpha") is None
    assert bc.parse_signal(None, "alpha") is None


# --- 7. box states ---------------------------------------------------------------

NOW = datetime(2026, 10, 30, 12, 0, 0, tzinfo=timezone.utc)


def _row(host, *, agent="alpha", seen_min=1, caps="embedding=off:no-index;hooks=ok",
         caps_min=5, sid=None):
    doc = {"sid": sid or host, "agent": agent, "host": host,
           "ts": (NOW - timedelta(minutes=seen_min)).strftime("%Y-%m-%dT%H:%M:%S")}
    if caps is not None:
        doc["caps"] = caps
        doc["caps_at"] = (NOW - timedelta(minutes=caps_min)).strftime("%Y-%m-%dT%H:%M:%S")
    return {"agent": agent, "sid": doc["sid"], "doc": doc}


def test_box_states_folds_carriers_per_box():
    rows = [
        _row("box-a", seen_min=200, caps=None, sid="old"),        # old session, no caps
        _row("box-a", seen_min=1, sid="new"),                    # current session
        _row("box-b", seen_min=120, caps_min=120),               # not live, still reported
        _row("box-c", seen_min=30 * 60, caps_min=30 * 60),       # gone
        _row("box-d", seen_min=1, caps_min=4 * 60),              # live, caps stale
        _row("box-e", agent="bravo"),                            # another agent
        {"agent": "alpha", "sid": "x", "doc": {}},               # unreadable carrier
    ]
    st = bc.box_states(rows, "alpha", NOW)
    assert sorted(st) == ["box-a", "box-b", "box-c", "box-d"]
    a = st["box-a"]
    assert (a["live"], a["reported"], a["gone"], a["carriers"]) == (True, True, False, 2)
    assert a["caps"] == {"embedding": "off:no-index", "hooks": "ok"}
    assert (st["box-b"]["live"], st["box-b"]["reported"], st["box-b"]["gone"]) == (False, True, False)
    assert st["box-c"]["gone"] is True
    assert (st["box-d"]["live"], st["box-d"]["reported"]) == (True, False)


def test_box_states_takes_the_newest_capability_line_not_the_newest_carrier():
    rows = [_row("box-a", seen_min=1, caps="embedding=off:no-index", caps_min=50, sid="a"),
            _row("box-a", seen_min=5, caps="embedding=ok", caps_min=5, sid="b")]
    assert bc.box_states(rows, "alpha", NOW)["box-a"]["caps"] == {"embedding": "ok"}


# --- 8. the open-goal scan ---------------------------------------------------------

def _queue(path, goals):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"id": "asp-1", "goals": goals}),
             json.dumps({"id": "asp-2", "goals": [{"id": "g-2-1", "status": "pending",
                                                   "origin_signal": "investigate:x"}]})]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_open_goal_scan_returns_only_this_agents_open_goals(tmp_path):
    mine = bc.signal_for("embedding", "alpha", "box-a")
    closed = bc.signal_for("hooks", "alpha", "box-a")
    theirs = bc.signal_for("embedding", "bravo", "box-e")
    in_agent = bc.signal_for("daemon-env", "alpha", "box-b")
    _queue(tmp_path / "world" / "aspirations.jsonl", [
        {"id": "g-1-1", "status": "pending", "origin_signal": mine},
        {"id": "g-1-2", "status": "skipped", "origin_signal": closed},
        {"id": "g-1-3", "status": "pending", "origin_signal": theirs},
    ])
    _queue(tmp_path / "agent" / "aspirations.jsonl", [
        {"id": "g-1-4", "status": "in-progress", "origin_signal": in_agent},
    ])
    got = bc.open_capability_goals("alpha", tmp_path / "world", tmp_path / "agent")
    assert sorted(got) == sorted([mine, in_agent])
    assert [(g["id"], g["_source"]) for g in got[mine]] == [("g-1-1", "world")]
    assert [(g["id"], g["_source"]) for g in got[in_agent]] == [("g-1-4", "agent")]


def test_open_goal_scan_refuses_to_answer_without_the_world_queue(tmp_path):
    assert bc.open_capability_goals("alpha", tmp_path / "nowhere", None) is None
    assert bc.open_capability_goals("alpha", None, tmp_path) is None
    _queue(tmp_path / "world" / "aspirations.jsonl", [])
    assert bc.open_capability_goals("alpha", tmp_path / "world", tmp_path / "no-agent") == {}
