"""Every script that changes the working memory writes it through wm.write_yaml.

wm.write_yaml gives each writer a temp file of its own (g-115-9983), flushes it before the rename
(g-001-44) and tries again while a reader holds the file on Windows (g-115-12138). The daemon and
body-merge.py got the same in g-115-10223 and g-115-15756. Eight scripts still renamed a temp file
of their own making over the working memory: all under one shared name, none with a second try, and
the three canaries at the end of each close and the drift gate without the flush.

Each of the eight runs here for real, on a made-up agent, in a process that records what is renamed
over the working memory.
"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]

# (script, how it is called: a list is its command line, a string a call on the loaded module)
WRITERS = [
    ("cadence-stale-canary.py", "mod.run(3, False, check_runner=lambda cmd: (True, None))"),
    ("signal-liveness-canary.py", "mod.run(3, False, assertion_runner=lambda sig: (True, 'dead'))"),
    ("stale-sentinel-canary.py", "mod.run(3, False)"),
    ("tree-encoding-drift-gate.py", []),
    ("recurring-loop-state-mutate.py", ["--goal-id", "g-1-1", "--outcome", "routine"]),
    ("loop-state-bump-counters.py", ["--goal-id", "g-1-1", "--outcome", "deep", "--recurring", "false"]),
    ("loop-state-bump-counters.py", ["--evolution-fired"]),
    ("dry-idle-tick.py", ["--executable-count", "0", "--quiescence-decision", "denied"]),
    ("goal-failure-counter.py", ["record", "--goal-id", "g-1-1", "--verify-outcome", "released"]),
]
IDS = [s if isinstance(how, str) else " ".join([s, *how[:1]]) for s, how in WRITERS]

DRIVER = r'''
import importlib.util, json, os, pathlib, sys
script, how, refusals = sys.argv[1], json.loads(sys.argv[2]), int(sys.argv[3])
flushed, renamed = set(), []
real_fsync, real_replace = os.fsync, os.replace

def fsync(fd):
    flushed.add(os.fstat(fd).st_ino)
    return real_fsync(fd)

def replace(src, dst, **kw):
    global refusals
    if os.path.basename(str(dst)) == "working-memory.yaml":
        renamed.append([os.path.basename(str(src)), os.stat(src).st_ino in flushed])
        if refusals:
            refusals -= 1
            raise PermissionError(13, "a reader holds the file")
    return real_replace(src, dst, **kw)

os.fsync, os.replace = fsync, replace
pathlib.Path.replace = lambda self, target: replace(self, target)  # Python 3.10 keeps the real one
sys.path.insert(0, os.path.dirname(script))
import wm_temp_hygiene
wm_temp_hygiene.LOG_PATH = pathlib.Path("temps.jsonl")  # not this machine's own log
spec = importlib.util.spec_from_file_location("under_test", script)
mod = sys.modules["under_test"] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
if isinstance(how, str):
    eval(how)
else:
    sys.argv = [script, *how]
    try:
        mod.main()
    except SystemExit:
        pass
print("\n" + json.dumps(renamed))
'''

BEFORE = {
    "slots": {
        "loop_state": {"goals_completed": 7, "evolutions": 2, "signals": {}},
        "sensory_buffer": [{"what": "une note, une fl\u00e8che \u2192 et un \U0001f98a", "n": 1.5, "seen": None}],
        "force_tree_maintain": None,
    },
    "slot_meta": {"loop_state": {"updated_at": None, "accessed_at": None, "update_count": 4}},
}


def _run(tmp_path, script, how, refusals=0):
    """(what was renamed over the working memory, the working memory afterwards, the folder)."""
    session = tmp_path / "agent" / "session"
    session.mkdir(parents=True)
    wm = session / "working-memory.yaml"
    wm.write_text(yaml.safe_dump(BEFORE, sort_keys=False), encoding="utf-8")
    env = {k: v for k, v in os.environ.items()
           if k not in ("BODY_WM_PATH", "BODY_ROLE", "MIND_SID", "MIND_GOAL_ID")}
    env.update(MIND_AGENT_DIR=str(tmp_path / "agent"), MIND_AGENT="test-agent-isolated")
    r = subprocess.run([sys.executable, "-c", DRIVER, str(SCRIPTS / script), json.dumps(how), str(refusals)],
                       env=env, cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.splitlines()[-1]), yaml.safe_load(wm.read_text(encoding="utf-8")), session


@pytest.mark.parametrize("script,how", WRITERS, ids=IDS)
def test_what_is_published_was_flushed_and_is_the_writers_own(tmp_path, script, how):
    renamed, after, session = _run(tmp_path, script, how)
    assert len(renamed) == 1, renamed
    name, flushed = renamed[0]
    assert flushed, f"{script} renamed {name} over the working memory without a flush"
    assert name != "working-memory.yaml.tmp", f"{script} uses the temp name that every other writer would use too"
    assert after != BEFORE, f"{script} changed nothing, so this test proves nothing"
    assert after["slots"]["sensory_buffer"] == BEFORE["slots"]["sensory_buffer"]
    assert [p.name for p in session.iterdir() if p.name.endswith(".tmp")] == []


@pytest.mark.parametrize("script,how", WRITERS, ids=IDS)
def test_a_reader_that_holds_the_file_for_a_moment_costs_nothing(tmp_path, script, how):
    """On Windows a rename over a file that is being read is refused."""
    renamed, after, _ = _run(tmp_path, script, how, refusals=1)
    assert len(renamed) == 2, renamed
    assert after != BEFORE, f"{script} lost its change to a reader"


# It sets the file aside and lays the empty template in its place: nothing there can be lost.
NOT_A_CHANGE = {"core/scripts/wm-contamination-check.py"}
_WM = re.compile(r"\bwm_path\b|WM_PATH|working-memory\.yaml")


def _own_writes(source):
    """Line numbers of the calls that write or rename over the working memory by hand."""
    out = []
    for c in ast.walk(ast.parse(source)):
        if not isinstance(c, ast.Call):
            continue
        name, args = ast.unparse(c.func), [ast.unparse(a) for a in c.args]
        attr = c.func.attr if isinstance(c.func, ast.Attribute) else ""
        if attr in ("write_text", "write_bytes"):
            target = ast.unparse(c.func.value)
        elif name in ("os.replace", "os.rename", "shutil.move", "shutil.copyfile", "replace_with_retry"):
            target = args[1] if len(args) > 1 else ""
        elif attr in ("replace", "rename") and len(args) == 1:
            target = args[0]
        elif name == "open" and len(args) > 1 and args[1].strip("'\"")[:1] in ("w", "a", "x"):
            target = args[0]
        else:
            continue
        if _WM.search(target):
            out.append(c.lineno)
    return out


def test_no_script_writes_the_working_memory_by_hand():
    files = sorted([*SCRIPTS.glob("*.py"), *SCRIPTS.glob("gates/*.py"), *(REPO / "mind_api" / "src").rglob("*.py")])
    assert len(files) > 500, len(files)
    found = {}
    for f in files:
        rel = f.relative_to(REPO).as_posix()
        source = f.read_text(encoding="utf-8")
        if rel not in NOT_A_CHANGE and _WM.search(source) and (lines := _own_writes(source)):
            found[rel] = lines
    assert found == {}, f"use wm.write_yaml (in the daemon: wm_write._write_wm): {found}"


@pytest.mark.parametrize("line", [
    "tmp.replace(wm_path)", "os.replace(tmp, str(wm_path))", "wm_path.write_text(text)", "open(wm_path, 'w')",
    "replace_with_retry(tmp, WM_PATH)", "Path('x').rename(d / 'working-memory.yaml')",
])
def test_the_search_knows_a_write_by_hand(line):
    assert _own_writes(line) == [1]


@pytest.mark.parametrize("line", [
    "write_yaml(wm_path, wm)", "wm_path.read_text()", "open(wm_path)", "name.replace('wm_path', 'x')",
    "os.replace(str(wm_path), aside)",
])
def test_the_search_leaves_the_rest_alone(line):
    assert _own_writes(line) == []
