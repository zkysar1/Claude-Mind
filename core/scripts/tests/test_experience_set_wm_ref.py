"""--set-wm-ref on the two experience writers (LLM-reduction item 372).

Phase 4.25 used to have the model add the record, read back the whole record the
wrapper printed, and copy an id it had COMPOSED into working memory
active_context.experience_refs. /v1/experience/archive-goal uniquifies a colliding
id (experience_write.py _uniquify_id), so on a same-day re-run the slot named a
record that did not exist. With --set-wm-ref the wrapper writes the id the store
returned, reads it back, and prints one line; rc 4 means "stored, slot not set".

Two harnesses:
  * DaemonFixture (the real daemon in-process over a temp world, the real wrappers
    as subprocesses with RT_DIR pointed at it) for what lands: the slot holds the
    STORED id, the uniquified one on a re-run, and the default output is unchanged.
  * A stub root (real wrapper + real _experience_wm_ref.sh, stubbed _runtime.sh and
    WM wrappers) for the failure branches a live daemon cannot be made to take:
    a refused slot write, a read-back that differs, and a store failure.
Nothing here touches a governed store or the live daemon.
"""
from __future__ import annotations

import datetime
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

from _bash_helpers import BASH  # noqa: E402
from _daemon_fixture import DaemonFixture  # noqa: E402

SLOT = "active_context.experience_refs"


# ----------------------------------------------------------- daemon harness ---

@pytest.fixture()
def df(tmp_path):
    world = tmp_path / "world"
    world.mkdir()
    with DaemonFixture(world) as fixture:
        yield fixture


def _env(df):
    env = os.environ.copy()
    for key in ("MIND_SID", "BODY_ROLE", "BODY_WM_PATH"):
        env.pop(key, None)            # never the worker gate of the caller's own session
    env.update(RT_DIR=str(df.runtime_dir), MIND_AGENT=df.agent, STORAGE_BACKEND="local",
               MIND_WORLD=str(df.world), MIND_META=str(df.project_root / "meta"))
    return env


def _script(df, name, args=(), stdin=None):
    return subprocess.run(
        [BASH, str(CORE_SCRIPTS / name), *args], input=stdin, capture_output=True, text=True,
        cwd=str(PROJECT_ROOT), env=_env(df), timeout=120,
        stdin=None if stdin is not None else subprocess.DEVNULL)


def _slot(df):
    res = _script(df, "wm-read.sh", [SLOT, "--json"])
    assert res.returncode == 0, res.stdout + res.stderr
    return json.loads(res.stdout)


def _set_slot(df, value):
    res = _script(df, "wm-set.sh", [SLOT], stdin=json.dumps(value))
    assert res.returncode == 0, res.stdout + res.stderr


def _archive(df, *flags):
    trace = df.project_root / "agents" / df.agent / "trace-g-001-01.md"
    trace.parent.mkdir(parents=True, exist_ok=True)
    trace.write_text("# trace of g-001-01\n" + "outcome " * 40, encoding="utf-8")
    return _script(df, "experience-archive-goal.sh",
                   args=["--goal", "g-001-01", "--skill-slug", "aspirations-execute",
                         "--category", "framework", "--summary", "a one-line summary that is long enough",
                         "--trace-file", str(trace), *flags],
                   stdin="{}")


def _line(rid):
    return 'stored %s; %s=["%s"]' % (rid, SLOT, rid)


def test_archive_sets_the_slot_to_the_stored_id_and_prints_one_line(df):
    _set_slot(df, ["exp-stale-from-another-goal"])
    res = _archive(df, "--set-wm-ref")
    assert res.returncode == 0, res.stdout + res.stderr
    assert res.stdout.strip() == _line("exp-g-001-01-aspirations-execute")
    assert _slot(df) == ["exp-g-001-01-aspirations-execute"]


def test_a_same_day_rerun_puts_the_uniquified_id_in_the_slot_not_the_composed_one(df):
    first = _archive(df)
    assert json.loads(first.stdout)["id"] == "exp-g-001-01-aspirations-execute"
    res = _archive(df, "--set-wm-ref")
    assert res.returncode == 0, res.stdout + res.stderr
    stored = "exp-g-001-01-aspirations-execute-" + datetime.date.today().strftime("%Y%m%d")
    assert res.stdout.strip() == _line(stored)
    assert _slot(df) == [stored], "the slot must name the record that exists, not the base id"


def test_without_the_flag_the_archive_prints_the_record_and_leaves_the_slot(df):
    _set_slot(df, ["exp-untouched"])
    res = _archive(df)
    assert res.returncode == 0, res.stdout + res.stderr
    assert json.loads(res.stdout)["id"] == "exp-g-001-01-aspirations-execute"
    assert _slot(df) == ["exp-untouched"]


def test_experience_add_sets_the_slot_to_the_stored_id(df):
    rid = "exp-g-001-02-aspirations-execute-20261220"
    content = df.project_root / "agents" / df.agent / "experience" / (rid + ".md")
    content.parent.mkdir(parents=True, exist_ok=True)
    content.write_text("# trace\n" + "x" * 240, encoding="utf-8")
    record = {"id": rid, "goal_id": "g-001-02", "type": "goal_execution", "category": "framework",
              "summary": "a one-line summary that is long enough",
              "content_path": "agents/%s/experience/%s.md" % (df.agent, rid)}
    res = _script(df, "experience-add.sh", ["--set-wm-ref"], stdin=json.dumps(record))
    assert res.returncode == 0, res.stdout + res.stderr
    assert res.stdout.strip() == _line(rid)
    assert _slot(df) == [rid]


# ------------------------------------------------------------- stub harness ---

RUNTIME_STUB = """#!/usr/bin/env bash
rt_python_launcher() { echo "%(py)s"; }
rt_call() {
    [ "${STORE_RC:-0}" = "0" ] || { echo '{"error":"validation_failed"}' >&2; return "$STORE_RC"; }
    echo '{"record":{"id":"exp-g-001-01-aspirations-execute-20261220-2","summary":"s"}}'
}
rt_try_autospawn() { return 1; }
rt_no_daemon_error() { echo "no daemon: $1" >&2; exit 1; }
""" % {"py": Path(sys.executable).as_posix()}

WM_SET_STUB = """#!/usr/bin/env bash
cat > "$PROJECT_ROOT_STUB/wm-set.called"
exit "${WM_SET_RC:-0}"
"""

WM_READ_STUB = """#!/usr/bin/env bash
if [ -n "${WM_READ_VALUE:-}" ]; then printf '%s\\n' "$WM_READ_VALUE"; else cat "$PROJECT_ROOT_STUB/wm-set.called"; fi
"""

STORED = "exp-g-001-01-aspirations-execute-20261220-2"


@pytest.fixture()
def stub(tmp_path):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("experience-archive-goal.sh", "_experience_wm_ref.sh"):
        shutil.copy2(CORE_SCRIPTS / name, scripts / name)
    (scripts / "_runtime.sh").write_text(RUNTIME_STUB, encoding="utf-8")
    (scripts / "wm-set.sh").write_text(WM_SET_STUB, encoding="utf-8")
    (scripts / "wm-read.sh").write_text(WM_READ_STUB, encoding="utf-8")
    return tmp_path


def _stub_run(root, *flags, **env_extra):
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(root), "PROJECT_ROOT_STUB": str(root)}
    env.update(env_extra)
    return subprocess.run(
        [BASH, (root / "core" / "scripts" / "experience-archive-goal.sh").as_posix(),
         "--goal", "g-001-01", "--skill-slug", "aspirations-execute", "--category", "c",
         "--summary", "s", "--trace-file", "t.md", *flags],
        cwd=str(root), input="{}", capture_output=True, text=True, timeout=60, env=env)


def test_stub_success_writes_the_list_value(stub):
    res = _stub_run(stub, "--set-wm-ref")
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == _line(STORED)
    assert json.loads((stub / "wm-set.called").read_text()) == [STORED]


def test_a_refused_slot_write_exits_4_names_the_stored_id_and_forbids_a_second_add(stub):
    res = _stub_run(stub, "--set-wm-ref", WM_SET_RC="1")
    assert res.returncode == 4, res.stdout + res.stderr
    assert res.stdout.strip() == "stored %s; %s NOT set" % (STORED, SLOT)
    assert "Do NOT add the record again" in res.stderr
    assert "echo '[\"%s\"]' | bash core/scripts/wm-set.sh %s" % (STORED, SLOT) in res.stderr


def test_a_read_back_that_differs_exits_4(stub):
    res = _stub_run(stub, "--set-wm-ref", WM_READ_VALUE='{"experience_refs":["%s"]}' % STORED)
    assert res.returncode == 4, res.stdout + res.stderr
    assert STORED in res.stdout


def test_a_store_failure_keeps_its_code_and_writes_no_slot(stub):
    res = _stub_run(stub, "--set-wm-ref", STORE_RC="2")
    assert res.returncode == 1, res.stdout + res.stderr
    assert not (stub / "wm-set.called").exists()


def test_without_the_flag_the_stub_prints_the_record_and_writes_no_slot(stub):
    res = _stub_run(stub)
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout)["id"] == STORED
    assert not (stub / "wm-set.called").exists()


# ------------------------------------------------------------------- prose ---

def _section(path, start, end):
    text = path.read_text(encoding="utf-8")
    i = text.index(start)
    return text[i:text.index(end, i)]


def test_phase_4_25_prose_uses_the_flag_and_no_longer_writes_the_slot_by_hand():
    skill = _section(PROJECT_ROOT / ".claude" / "skills" / "aspirations-execute" / "SKILL.md",
                     "## Phase 4.25", "## Phase 4.26")
    digest = _section(PROJECT_ROOT / "core" / "config" / "execute-protocol-digest.md",
                      "## Phase 4.25", "## Phase 4.26")
    assert "--set-wm-ref" in skill and "experience-archive-goal.sh" in skill
    assert "experience-add.sh --set-wm-ref" in digest
    for block in (skill, digest):
        assert "| Bash: wm-set.sh active_context.experience_refs" not in block
        assert "rc 4" in block and "NOT add" in block
