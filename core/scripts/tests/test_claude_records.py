"""Every reader of Claude Code's session records finds them in every settings folder ().

A seat started with CLAUDE_CONFIG_DIR keeps its records in a folder of its own. Until 2026-12-28 ten
readers in core/scripts built `~/.claude/projects` themselves and never saw such a seat: the archive
copied none of its records, and the liveness reader said `no_transcript` for a loop that was running.

Each reader is asked about a session that lives in a second folder, once with the variable in the
environment (the seat asks) and once without it (a timer, the daemon or another seat asks).
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

import _claude_records as cr  # noqa: E402

HERE = "aaaaaaaa-0000-4000-8000-000000000001"   # a session of the default folder
THERE = "bbbbbbbb-0000-4000-8000-000000000002"  # a session of the second folder


def load(name):
    spec = importlib.util.spec_from_file_location(re.sub(r"\W", "_", name), SCRIPTS / name)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def row(minutes_ago=5.0, **more):
    ts = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    return {"type": "assistant", "timestamp": ts.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "message": {"role": "assistant", "content": [{"type": "text", "text": "hello"}]}, **more}


def record(config_dir, sid, rows=None, project=REPO):
    path = Path(config_dir) / "projects" / cr.project_slug(project) / ("%s.jsonl" % sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows or [row(6), row(5)]), encoding="utf-8")
    return path


@pytest.fixture
def home(tmp_path, monkeypatch):
    base = tmp_path / "home"
    base.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(base))
    for name in ("CLAUDE_CONFIG_DIR", "MIND_SID", "ZAKCODE_HOME"):
        monkeypatch.delenv(name, raising=False)
    return base


@pytest.fixture(params=["the seat asks", "a timer asks"])
def seat(request, home, monkeypatch):
    """The second folder of a machine with two seats; the default folder holds a record as well."""
    record(home / ".claude", HERE)
    folder = home / ".claude-two"
    record(folder, THERE)
    if request.param == "the seat asks":
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(folder))
    return folder


def run(name, *args):
    done = subprocess.run([sys.executable, str(SCRIPTS / name), *map(str, args)],
                          capture_output=True, text=True, timeout=120, env=dict(os.environ))
    return done.returncode, done.stdout, done.stderr


# ------------------------------------------------------------------ the helper

def test_the_default_folder_comes_first_then_the_callers_own_then_the_rest(home, monkeypatch, tmp_path):
    outside = tmp_path / "elsewhere"
    for folder in (home / ".claude", home / ".claude-b", home / ".claude-a", outside):
        (folder / "projects").mkdir(parents=True)
    (home / ".claude-no-records").mkdir()
    (home / ".claude.json").write_text("{}", encoding="utf-8")
    names = lambda: [r.parent.name for r in cr.records_roots()]  # noqa: E731
    assert names() == [".claude", ".claude-a", ".claude-b"]
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude-b"))
    assert names() == [".claude", ".claude-b", ".claude-a"]
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(outside))
    assert names() == [".claude", "elsewhere", ".claude-a", ".claude-b"]


def test_one_folder_under_two_names_counts_once(home, monkeypatch):
    (home / ".claude" / "projects").mkdir(parents=True)
    try:
        (home / ".claude-link").symlink_to(home / ".claude", target_is_directory=True)
    except OSError:
        pytest.skip("this user may not make a symlink here")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude") + os.sep)
    assert cr.records_roots() == [home / ".claude" / "projects"]


def test_a_folder_this_user_may_not_look_into_is_passed_over(home, monkeypatch):
    for folder in (home / ".claude", home / ".claude-b"):
        (folder / "projects").mkdir(parents=True)
    real = os.stat

    def stat(path, *args, **kw):
        if ".claude-b" in str(path):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *args, **kw)

    monkeypatch.setattr(os, "stat", stat)
    assert cr.records_roots() == [home / ".claude" / "projects"]


def test_the_seats_own_folder(home, monkeypatch):
    assert cr.seat_config_dir() == home / ".claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "~/.claude-two")
    assert cr.seat_config_dir() == home / ".claude-two"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "  ")
    assert cr.seat_config_dir() == home / ".claude"


@pytest.mark.parametrize("path, name", [
    ("/opt/acme-mind", "-opt-acme-mind"), ("/srv/my_repo.v2", "-srv-my-repo-v2"),
    ("C:/work/my-repo", "C--work-my-repo"), ("C:\\work\\my-repo", "C--work-my-repo")])
def test_the_projects_folder_name(path, name):
    assert cr.project_slug(path) == name


def test_a_project_nobody_worked_in_names_the_place_where_its_records_would_be(home):
    record(home / ".claude-two", THERE)
    assert cr.project_dirs(REPO) == [home / ".claude-two" / "projects" / cr.project_slug(REPO)]
    assert cr.project_dirs("/srv/other") == [home / ".claude" / "projects" / "-srv-other"]


def test_the_copy_written_last_comes_first(home):
    old, new = record(home / ".claude", THERE), record(home / ".claude-two", THERE)
    os.utime(old, (1000, 1000))
    assert cr.find_records(THERE) == [new, old]
    os.utime(new, (500, 500))
    assert cr.find_records(THERE) == [old, new]


@pytest.mark.parametrize("sid", ["", None, "*", "../x", "short", THERE + "/.."])
def test_what_is_no_session_id_finds_nothing(home, sid):
    record(home / ".claude", THERE)
    assert cr.find_records(sid) == []


# ------------------------------------------------------------------ every reader

def test_the_archive_scans_the_seats_records(seat):
    found = {k: Path(v["path"]) for k, v in load("transcript_archive.py").scan().items()}
    slug = cr.project_slug(REPO)
    assert found == {
        "claude-code/%s/%s.jsonl" % (slug, HERE): seat.parent / ".claude" / "projects" / slug / (HERE + ".jsonl"),
        "claude-code.claude-two/%s/%s.jsonl" % (slug, THERE): seat / "projects" / slug / (THERE + ".jsonl")}


def test_the_liveness_reader_finds_the_running_session(seat, tmp_path):
    atf = load("assistant-turn-freshness.py")
    (tmp_path / "agent" / "session").mkdir(parents=True)
    sid_file = tmp_path / "agent" / "session" / "running-session-id"
    sid_file.write_text(THERE, encoding="utf-8")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    out, rc = atf.check(agent_dir=tmp_path / "agent", now=now, threshold=60)
    assert (out["verdict"], out["suppress"], rc) == ("recent_assistant_turn", True, 0)
    sid_file.write_text("cccccccc-0000-4000-8000-000000000003", encoding="utf-8")
    assert atf.check(agent_dir=tmp_path / "agent", now=now, threshold=60)[0]["verdict"] == "no_transcript"


def test_the_claim_sweep_reads_the_holder_as_alive(seat):
    sweep = load("stranded-claim-sweep.py")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    assert sweep._holder_transcript_verdict(THERE, 60.0, now)["verdict"] == "alive"


def test_the_one_session_readers_find_the_record(seat, monkeypatch):
    path = seat / "projects" / cr.project_slug(REPO) / (THERE + ".jsonl")
    monkeypatch.setenv("MIND_SID", THERE)
    assert load("body_block_stamp.py")._default_transcript(THERE) == path
    assert load("stop-closeout.py").find_transcript(THERE) == path
    assert load("context-diet-report.py")._transcript_path("nobody", None) == path


def test_the_loop_audits_read_both_folders(seat, monkeypatch):
    read = []
    rejection = load("aspirations-rejection-audit.py")
    monkeypatch.setattr(rejection, "_scan_transcript", lambda p, cutoff: read.append(p.stem) or {
        "resurrection_gaps": [], "bad_schedule_wakeups": [], "rejection_messages": [],
        "resurrection_risk": False, "deadman_arms": 0, "api_errors": []})
    assert rejection._build_report(None, REPO, 24)["totals"]["transcripts_dir_exists"] is True
    deadman = load("deadman-arm-audit.py")
    monkeypatch.setattr(deadman, "_session_to_agent", lambda root: {HERE: "one", THERE: "two"})
    monkeypatch.setattr(deadman, "_collect_events", lambda p, cutoff: read.append(p.stem) or ([], set(), []))
    assert deadman._build_report(None, REPO, 24)["totals"]["transcripts_dir_exists"] is True
    assert read == [HERE, THERE] * 2


def test_the_credential_trace_audit_reads_both_folders(seat, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    for folder, sid in ((seat.parent / ".claude", HERE), (seat, THERE)):
        record(folder, sid, project=project.resolve())
    rc, out, err = run("xtrace-credential-audit.py", "--json", "--project-root", project)
    assert json.loads(out)["runtime_note"] == "scanned 2 transcript(s) newer than 24h", err


def test_the_command_audits_read_both_folders(seat):
    rc, out, err = run("hand-command-audit.py", "--json", "--full")
    assert json.loads(out)["transcripts_scanned"] == 2, err
    rc, out, err = run("bash-hook-corpus-replay.py", "--json", "--agent", "nobody")
    assert sorted(json.loads(out)["transcripts"]) == [HERE + ".jsonl", THERE + ".jsonl"], err
    rc, out, err = run("wakeup-delivery-audit.py")
    assert json.loads(out)["totals"]["records"] == 4, err  # two rows in each of the two records


def test_the_context_census_takes_the_newest_record_of_all_folders(seat):
    os.utime(seat.parent / ".claude" / "projects" / cr.project_slug(REPO) / (HERE + ".jsonl"), (1000, 1000))
    rc, out, err = run("resent-census.py")
    assert err.startswith(THERE + ".jsonl: zero windows"), (rc, out, err)


def test_the_session_reaper_never_reads_another_seats_record(home, monkeypatch):
    """It closes what its own registry no longer lists. A session of another seat is missing from that
    registry while it runs, so its record must not be found from here."""
    reaper = load("abandoned_sessions.py")
    record(home / ".claude", HERE)
    path = record(home / ".claude-two", THERE)
    assert reaper.transcript_mtime(reaper.seat_config_dir(), THERE) is None
    assert reaper.transcript_mtime(reaper.seat_config_dir(), HERE) is not None
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude-two"))
    assert reaper.transcript_mtime(reaper.seat_config_dir(), THERE) == path.stat().st_mtime
    assert reaper.transcript_mtime(reaper.seat_config_dir(), HERE) is None


def test_the_session_reaper_judges_by_the_registry_of_its_own_seat(home, monkeypatch, tmp_path):
    reaper = load("abandoned_sessions.py")
    asked = []
    monkeypatch.setattr(reaper, "read_registry", lambda folder: asked.append(folder) or ([], 0))
    monkeypatch.setattr(reaper, "candidate_manifests", lambda root: [(tmp_path / "manifest.yaml", THERE, {})])
    assert reaper.late_close_pass(tmp_path, HERE, dry_run=True)["closed"] == []
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude-two"))
    assert reaper.late_close_pass(tmp_path, HERE, dry_run=True)["closed"] == []
    assert asked == [home / ".claude", home / ".claude-two"]


# ------------------------------------------------------------------ the archive over two folders

def archive(ta, dest, tmp_path, capsys, *more):
    """One run of the archive on this machine; its receipt."""
    capsys.readouterr()
    ta.do_archive(dest, "BOX", tmp_path / "staging", None, False, True)
    return json.loads(capsys.readouterr().out)


def test_the_same_record_name_in_two_folders_is_two_archived_records(home, tmp_path, capsys):
    ta = load("transcript_archive.py")
    dest = ta.LocalDestination(tmp_path / "store", None)
    slug = cr.project_slug(REPO)
    record(home / ".claude", THERE, [row(note="first")])
    receipt = archive(ta, dest, tmp_path, capsys)
    assert receipt["by_harness"]["claude-code"] == 1
    before = ta.load_index(dest, "BOX")["entries"]

    record(home / ".claude-two", THERE, [row(note="second"), row(note="third")])
    receipt = archive(ta, dest, tmp_path, capsys)
    assert receipt["by_harness"] == {"claude-code": 0, "claude-code.claude-two": 1,
                                     "zak-code": 0, "zak-code-sessions": 0}
    entries = ta.load_index(dest, "BOX")["entries"]
    old_key, new_key = ("%s/%s/%s.jsonl" % (h, slug, THERE) for h in ("claude-code", "claude-code.claude-two"))
    assert set(entries) == {old_key, new_key}
    # The record that was there before keeps its key, its place in the store and its bytes.
    assert {k: entries[old_key][k] for k in ("archive_key", "sha256", "size")} == \
        {k: before[old_key][k] for k in ("archive_key", "sha256", "size")}
    assert entries[old_key]["archive_key"] == "transcripts/BOX/" + old_key
    assert entries[new_key]["sha256"] != entries[old_key]["sha256"]
    assert {e["harness"] for e in entries.values()} == {"claude-code"}
    assert all(e["deleted_at"] is None for e in entries.values())


def test_a_folder_outside_the_home_has_a_name_of_its_own_in_the_archive(home, tmp_path, monkeypatch):
    ta = load("transcript_archive.py")
    record(tmp_path / "seats" / "two", THERE)
    assert ta.scan() == {}
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "seats" / "two"))
    (key,) = ta.scan()
    assert key.startswith("claude-code.") and key.count("/") == 2
    assert key.split("/")[0].endswith("-seats-two") and ta.harness_name(key) == "claude-code"


# ------------------------------------------------------------------ nobody else builds the path

#: Files that hold the word for another reason.
NOT_A_PATH = {
    "_claude_records.py",   # the one place that builds it
    "commons_lane.py",      # a list of words to put in place of others
    "permissions-add.py",   # a permission rule that keeps the platform's memory files closed
}


def builds_the_path(source):
    """Lines of code whose text holds a folder `projects`: as a path part on its own, or after a
    settings folder. Comments and docstrings may name it."""
    tree = ast.parse(source)
    docs = {id(node.body[0].value) for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.body and isinstance(node.body[0], ast.Expr)}
    return sorted({node.lineno for node in ast.walk(tree)
                   if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs
                   and re.search(r"^[/\\]*projects[/\\]*$|\.claude[^/\\\s]*[/\\]+projects", node.value)})


@pytest.mark.parametrize("line", [
    'p = Path.home() / ".claude" / "projects" / slug',
    'p = config_dir / "projects"',
    'p = Path(os.path.expanduser("~/.claude/projects")) / slug',
    'p = glob.glob("/root/.claude/projects/-opt-acme/*.jsonl")',
    'p = f"{home}/.claude/projects/{slug}"',
    'p = os.path.join(base, "projects")',
    'p = os.path.expanduser("~/.claude") + "/projects/"',
])
def test_the_check_below_sees_every_way_it_was_built(line):
    assert builds_the_path("import os\n" + line) == [2]


def test_no_other_script_builds_the_records_path():
    files = sorted(SCRIPTS.glob("*.py"))
    assert len(files) > 300, "the scan has to see the scripts"
    found = {}
    for path in files:
        if path.name not in NOT_A_PATH:
            lines = builds_the_path(path.read_text(encoding="utf-8"))
            if lines:
                found[path.name] = lines
    shells = {path.name: n for path in sorted(SCRIPTS.glob("*.sh"))
              for n, text in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1)
              if re.search(r"\.claude[^/\s]*/projects", text) and not text.lstrip().startswith("#")}
    assert (found, shells) == ({}, {}), "read it through _claude_records.py"


def test_the_exceptions_are_still_there():
    for name in NOT_A_PATH:
        assert builds_the_path((SCRIPTS / name).read_text(encoding="utf-8")), name
