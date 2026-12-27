#!/usr/bin/env python3
"""Run framework tests in a checkout shaped like a downstream deployment ().

WHY: the dev origin's suite is green where a downstream deployment is red, because
tests read what only the dev origin has: its world's goal ids, its capability
catalog, its fleet's agent dirs, its meta strategy keys, and the checkout's own
.gitignore. A tag cut on a dev-only green ships those reds to the first adopter
(the v2.12.95 adopt rolled back rc 3 on 95 new red tests). This harness builds the
deployment shape FIRST, runs the named tests there, and refuses to call itself
green unless a SEEDED POSITIVE CONTROL proves it can see a deployment: four probe
tests, one per factor, each asserting a fact only the dev origin has. Each must be
RED, with its own PROBE-FACTOR marker in the failure text (red for another reason
is BROKEN, green is BLIND).

THE SHAPE (one reshape step per factor):
  agents     every tracked agent dir is removed; one husk agent holds local-paths.conf
  gitignore  the .gitignore loses its .platform-memo.sh lines (a deployment-owned
             file that predates them)
  world      a valid world holding config/compatibility.yaml and no goals
  meta       the dev strategy file minus weights.per_goal_saturation
  runtime    STORAGE_BACKEND=local, RUNTIME_DIR scratch, no daemon and RT_NO_AUTOSPAWN=1 (a
             daemon-quiesced verify: a daemon-backed wrapper fails "daemon unreachable")

SKIPPED WITH A REASON, never red (g-115-17046). A test marked daemon_integration, fleet_layout or
frontier_world is skipped, as run-full-suite.py leaves it out on a one-agent downstream. A file that skips
itself at import is one skipped row carrying its reason. Only a file pytest can collect nothing from (a
main()-style .py, any .sh) goes to run-invisible-suites.sh. A pytest-shaped file that left no result counts
red as NO RESULT and is not re-run as a script, which can exit 0 having run no test.

USAGE: py -3 core/scripts/deployment-shaped-run.py [--ref REF] [--out DIR] [--keep]
           [--timeout SEC] [--json] <test files or dirs> [-- <pytest options>]
Runs against a COMMITTED ref (default HEAD): uncommitted edits are not in it.
Exit: 0 control ok and no red | 1 control ok, red present | 2 usage or infra | 3 control not ok.
"""
import argparse
import functools
import importlib.util
import inspect
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

try:
    import psutil
except ImportError:  # OPTIONAL in requirements.txt: stop_daemons says so out loud when it needs it
    psutil = None

HUSK = "zz-harness"
HUSK_DIRS = ("temp", "temp/drained")  # the agent dirs init-agent.sh creates that a test write lands in
# Named so pytest's directory traversal (test_*.py) does not re-collect it: the explicit arg
# runs it once, early. A second pass collected late in the session would read a suite-dirtied
# tree and flip the control (measured 2026-10-08: the 2nd pass saw a suite-recreated
# agents/<dev-agent> dir and reported agents=green over an otherwise red 4/4 control).
PROBE_NAME = "zz_deployment_probe"
PROBE_REL = "core/scripts/tests/%s.py" % PROBE_NAME
FACTORS = ("agents", "gitignore", "world", "meta")
STRIPPED_META_KEYS = ("per_goal_saturation",)
DAEMON_STOP_GRACE = 5  # seconds terminate() gets before kill(), and kill() gets before stop_daemons gives up


def is_memo_ignore(line):
    """True for a .gitignore line that IGNORES the platform memo; a comment naming it is not one."""
    s = line.strip()
    return bool(s) and not s.startswith("#") and s.endswith("platform-memo.sh")


# First hit wins. Labels are the failure classes of the v2.12.95 adopt.
CLASS_SIGNATURES = (
    ("dirty-tree", re.compile(r"working tree is dirty")),
    ("dev-goal-id", re.compile(r"Could not read goal g-\d+-\d+'s live record|no Retry: line emitted"
                              r"|runnable recovery invocation|pre-fix retry line")),
    ("meta-key", re.compile(r"per_goal_saturation")),
    ("daemon", re.compile(r"daemon (?:is )?unreachable|daemon down|daemon not reachable|REFUSING:")),
    ("catalog", re.compile(r"sole-compound recall lost|matches=\[\]")),
    ("agent-conf", re.compile(r"local-paths\.conf|agents/[a-z][a-z-]*")),
)

# The markers run-full-suite.py leaves out on a one-agent downstream: the "auto" arms of --fleet-layout and
# --frontier-world, and its default -m "not daemon_integration". Here they are skipped rather than deselected, so
# each one is in the report with its reason. A test pins these against run-full-suite.py's own decisions.
SHAPE_SKIPPED_MARKS = {
    "daemon_integration": "needs or spawns a real daemon and the shape has none",
    "fleet_layout": "needs a populated multi-agent layout",
    "frontier_world": "needs the frontier origin's own world",
}
MARKS_PLUGIN = "zz_downstream_marks"
MARKS_SOURCE = '''"""Written by deployment-shaped-run.py into the shaped worktree, never committed: skips, with its reason,
every test a one-agent downstream's own suite leaves out."""
import pytest

SKIPPED_MARKS = @MARKS@


def pytest_collection_modifyitems(config, items):
    for item in items:
        for mark, why in SKIPPED_MARKS.items():
            if item.get_closest_marker(mark):
                item.add_marker(pytest.mark.skip(reason="%s: %s" % (mark, why)))
                break
'''


def marks_source():
    return MARKS_SOURCE.replace("@MARKS@", repr(SHAPE_SKIPPED_MARKS))


PROBE_SOURCE = '''"""Seeded positive control, written by deployment-shaped-run.py and never committed.
Each test asserts a fact only the dev origin has, so it must be RED in a deployment shape."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _conf(key):
    for conf in sorted((ROOT / "agents").glob("*/local-paths.conf")):
        for line in conf.read_text(encoding="utf-8").splitlines():
            k, _, v = line.partition("=")
            if k.strip() == key:
                return Path(v.strip().strip('"'))
    raise AssertionError("PROBE-BROKEN: no %s in any agents/*/local-paths.conf" % key)


def test_probe_agents():
    assert (ROOT / "agents" / @DEV_AGENT@).is_dir(), "PROBE-FACTOR:agents"


@IS_MEMO_IGNORE@

def test_probe_gitignore():
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert any(is_memo_ignore(ln) for ln in lines), "PROBE-FACTOR:gitignore"


def test_probe_world():
    stores = _conf("WORLD_PATH").glob("aspirations*.jsonl")
    assert any(@DEV_GOAL@ in p.read_text(encoding="utf-8", errors="ignore")
               for p in stores), "PROBE-FACTOR:world"


def test_probe_meta():
    text = (_conf("META_PATH") / "goal-selection-strategy.yaml").read_text(encoding="utf-8")
    assert "per_goal_saturation" in text, "PROBE-FACTOR:meta"
'''


def probe_source(dev_agent, dev_goal):
    # The predicate is embedded from its one definition, so probe and reshape cannot drift.
    return (PROBE_SOURCE.replace("@IS_MEMO_IGNORE@", inspect.getsource(is_memo_ignore).rstrip("\n"))
            .replace("@DEV_AGENT@", repr(dev_agent)).replace("@DEV_GOAL@", repr(dev_goal)))


def _strip_keys(node, keys):
    if isinstance(node, dict):
        for k in list(node):
            if k in keys:
                node.pop(k)
            else:
                _strip_keys(node[k], keys)
    elif isinstance(node, list):
        for v in node:
            _strip_keys(v, keys)


def reshape(wt, skel, strategy_src):
    """Turn a linked worktree into a deployment shape. Returns the factors applied."""
    import yaml
    wt, skel = Path(wt), Path(skel)
    if not (wt / ".git").is_file():
        raise SystemExit("refusing to reshape %s: not a linked worktree (.git is not a file)" % wt)
    agents = wt / "agents"
    agents.mkdir(exist_ok=True)
    for d in agents.iterdir():
        # Tracked agent files run to 223 characters, so under a session-scratch --out they pass
        # Windows MAX_PATH: an extended-length root reaches every child, a plain one fails (WinError 3).
        shutil.rmtree("\\\\?\\" + os.path.abspath(d) if os.name == "nt" else d) if d.is_dir() else d.unlink()
    world, meta, work = skel / "world", skel / "meta", skel / "work"
    (world / "config").mkdir(parents=True, exist_ok=True)
    meta.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    (world / "config" / "compatibility.yaml").write_text("self_role: downstream\n", encoding="utf-8")
    data = yaml.safe_load(Path(strategy_src).read_text(encoding="utf-8"))
    _strip_keys(data, STRIPPED_META_KEYS)
    (meta / "goal-selection-strategy.yaml").write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    # skill-discovery.py REQUIRES meta/skill-discovery-strategy.yaml (sys.exit 3); init-meta.sh
    # seeds every deployment from core/config/skill-discovery-strategy.yaml ( parity).
    # The shape's meta must carry it: absent, the skill-discovery tests sys.exit(3) in a
    # subprocess and read as deployment reds that no downstream deployment would have (measured
    # 2026-10-08: 7 collection errors in test_skill_discovery_verdict_suppression).
    skel_cfg = wt / "core" / "config" / "skill-discovery-strategy.yaml"
    if skel_cfg.is_file():
        (meta / "skill-discovery-strategy.yaml").write_text(skel_cfg.read_text(encoding="utf-8"), encoding="utf-8")
    else:
        print("WARNING: %s missing from the ref; the meta shape lacks it and skill-discovery "
              "tests will read as reds" % skel_cfg, file=sys.stderr)
    (agents / HUSK).mkdir()
    # The husk stands in for an initialized agent, so it carries the dirs init-agent.sh creates
    # (temp/ and temp/drained/, with .gitkeep): without them the L1 cruft check in
    # bash-path-resolution-hook.py refuses every test write that would create agents/<agent>/temp/.
    for rel in HUSK_DIRS:
        (agents / HUSK / rel).mkdir(parents=True, exist_ok=True)
        (agents / HUSK / rel / ".gitkeep").touch()
    # as_posix(): a backslash path in the conf is stripped of its escapes when _paths.sh sources it
    # in bash (C:\a\b -> C:ab), so every bash-side world/meta read in a Windows shape missed the husk.
    (agents / HUSK / "local-paths.conf").write_text(
        "WORLD_PATH=%s\nMETA_PATH=%s\nAGENT_WRITE_PATH=%s\n"
        % (world.as_posix(), meta.as_posix(), work.as_posix()), encoding="utf-8")
    gi = wt / ".gitignore"
    kept = [ln for ln in gi.read_text(encoding="utf-8").splitlines(keepends=True) if not is_memo_ignore(ln)]
    gi.write_text("".join(kept), encoding="utf-8")
    return list(FACTORS)


def _file_of(classname):
    m = re.search(r"\btest_\w+", classname or "")
    return (m.group(0) + ".py") if m else (classname or "?")


def _skip_reason(skip):
    """The reason a junit <skipped> element gives. A module skipped at import carries it inside a tuple in its text."""
    msg = skip.get("message") or ""
    if msg == "collection skipped":
        m = re.search(r"Skipped: (.*?)[\"']?\)\s*$", skip.text or "", re.S)
        msg = m.group(1) if m else (skip.text or msg)
    return " ".join(msg.split())[:200]


def summarize(xml_path):
    """Per-file counts, failure classes, skip reasons and the seeded-probe verdicts from a junit file."""
    files, classes, probes, skips = {}, {}, {}, {}
    for tc in ET.parse(xml_path).getroot().iter("testcase"):
        bad = tc.find("failure")
        if bad is None:
            bad = tc.find("error")
        text = ((bad.get("message") or "") + (bad.text or "")) if bad is not None else ""
        # Match the probe by its module name (last dot-segment of the classname), not _file_of's
        # test_\w+ regex: the probe file is deliberately not named test_* (see PROBE_NAME), so
        # its classname carries no test_ stem. Path() would not work: it splits on "/", not ".".
        if (tc.get("classname") or "").rsplit(".", 1)[-1] == PROBE_NAME:
            factor = (tc.get("name") or "").replace("test_probe_", "")
            if bad is None:
                probes[factor] = "green"
            else:
                probes[factor] = "red" if ("PROBE-FACTOR:" + factor) in text else "broken"
            continue
        # A module that skips or breaks at import is one testcase with an empty classname, its dotted name the name.
        fname = _file_of(tc.get("classname") or tc.get("name"))
        row = files.setdefault(fname, {"tests": 0, "red": 0, "skipped": 0})
        row["tests"] += 1
        skip = tc.find("skipped")
        if skip is not None:
            row["skipped"] += 1
            why = _skip_reason(skip)
            reasons = skips.setdefault(fname, {})
            reasons[why] = reasons.get(why, 0) + 1
        if bad is not None:
            row["red"] += 1
            label = next((lab for lab, rx in CLASS_SIGNATURES if rx.search(text)), "other")
            classes[label] = classes.get(label, 0) + 1
    return {"files": files, "classes": classes, "probes": probes, "skips": skips}


def control_verdict(probes):
    """(ok, problems): ok only when every factor's probe is red for its own reason."""
    problems = {f: probes.get(f, "missing") for f in FACTORS if probes.get(f) != "red"}
    return (not problems), problems


def is_daemon_cmdline(cmdline):
    """True for "<python> -m mind_api.src": the daemon, and on Windows the py.exe launcher in front of it."""
    return any(a == "-m" and (b == "mind_api.src" or b.startswith("mind_api.src."))
               for a, b in zip(cmdline, cmdline[1:]))


def local_host_id(rt_dir):
    """This host as <rt_dir>/daemon.host records it: the nodename, lowercased, plus "+wsl" for a WSL guest working on
    a Windows drive. The guest has its own pid table and loopback, so a native daemon's files are not its to judge."""
    name = socket.gethostname().strip().lower()
    if (hasattr(os, "uname") and "microsoft" in os.uname().release.lower()
            and re.match(r"/mnt/[a-z]/", str(rt_dir).replace("\\", "/"), re.IGNORECASE)):
        return name + "+wsl"
    return name


def foreign_host(rt_dir):
    """The other host named in <rt_dir>/daemon.host, else None (guard-7625).

    A pid published by another host is that host's: a process here with the same number is a stranger, so it
    is never signalled, whether or not the marker's heartbeat is fresh. This is a local copy of
    mind_api.src.lifecycle.read_host and local_host_id, which a Layer-1 script may not import
    (layer1-no-runtime-imports-gate.py); test_foreign_host_agrees_with_the_runtime_lifecycle pins the pair.
    """
    try:
        recorded = (Path(rt_dir) / "daemon.host").read_text(encoding="utf-8").strip().lower()
    except (OSError, UnicodeDecodeError):
        return None
    return recorded if recorded and recorded != local_host_id(rt_dir) else None


def own_proc_view():
    """False when /proc is another PID namespace's, so a pid read from it is not one this process can signal.

    "unshare --fork --pid" without --mount-proc leaves the parent's /proc mounted, and there /proc/self names
    this process by its parent-namespace pid (the g-358-244 rerun-3 launch shape). With no /proc/self
    (Windows, macOS) psutil does not read /proc and the question does not arise.
    """
    try:
        return os.readlink("/proc/self") == str(os.getpid())
    except OSError:
        return True


def find_daemons(rt_dir, wt=None):
    """psutil handles for the daemons a leg's tests left running: the roots stop_daemons takes down.

    Two routes, neither reading /proc (native Windows has none). (1) The pid in <rt_dir>/daemon.pid, trusted
    only when that process carries RUNTIME_DIR=<rt_dir> in its environment and daemon.host does not name
    another host. (2) With wt, every "-m mind_api.src" process whose cwd is under that worktree, because a
    test may point its daemon at a RUNTIME_DIR of its own: one scan of the process table, 10-15 s on Windows.
    """
    def norm(p):
        return os.path.normcase(os.path.realpath(p))

    found = []
    if foreign_host(rt_dir) is None:
        try:
            proc = psutil.Process(int((Path(rt_dir) / "daemon.pid").read_text(encoding="utf-8").strip()))
            carried = {k.upper(): v for k, v in proc.environ().items()}.get("RUNTIME_DIR")
            if carried is not None and norm(carried) == norm(rt_dir):
                found.append(proc)
        except (OSError, ValueError, psutil.Error):
            pass  # no pid file, or a pid this process cannot verify: refused
    if wt is not None:
        top = norm(wt) + os.sep
        for proc in psutil.process_iter(["cmdline"]):
            try:
                if is_daemon_cmdline(proc.info["cmdline"] or []) and (norm(proc.cwd()) + os.sep).startswith(top):
                    found.append(proc)
            except (OSError, psutil.Error):
                continue
    return found


def stop_daemons(rt_dir, wt=None):
    """Stop the daemons a leg's tests left running; returns the pids stopped ().

    Each root find_daemons names goes down with the launchers above it (Windows runs a py.exe parent above the
    python.exe child that daemon.pid names, and nothing cascades from the child to it, rb-953@ayoai-mind) and
    every descendant; each gets DAEMON_STOP_GRACE seconds to exit before it is killed. What cannot be identified is
    left alone and said so on stderr, so a missing psutil or a foreign /proc does not read as "no daemon"
    (40 of 40 legs once reported an empty list).
    """
    if psutil is None:
        print("stop_daemons: psutil is not installed, so no daemon can be identified without /proc; none stopped",
              file=sys.stderr)
        return []
    if not own_proc_view():
        print("stop_daemons: /proc is another PID namespace's, so its pids are not ours to signal; none stopped",
              file=sys.stderr)
        return []
    try:
        roots = find_daemons(rt_dir, wt)
    except OSError as e:
        print("stop_daemons: the process table is unreadable (%s); none stopped" % e, file=sys.stderr)
        return []
    procs = {}
    for root in roots:
        procs[root.pid] = root
        try:
            parent = root.parent()
            while parent is not None and is_daemon_cmdline(parent.cmdline()):
                procs[parent.pid] = parent
                parent = parent.parent()
        except psutil.Error:
            pass
    for proc in list(procs.values()):
        try:
            procs.update({c.pid: c for c in proc.children(recursive=True)})
        except psutil.Error:
            pass
    stopped = []
    for proc in procs.values():
        try:
            proc.terminate()
            stopped.append(proc)
        except psutil.Error:
            continue
    alive = psutil.wait_procs(stopped, timeout=DAEMON_STOP_GRACE)[1]
    for proc in alive:
        try:
            proc.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(alive, timeout=DAEMON_STOP_GRACE)
    return sorted(p.pid for p in stopped)


def parse_invisible(text):
    """Per-file verdicts from run-invisible-suites.sh output: PASS | RED | QUARANTINED | SKIP."""
    out = {}
    for ln in text.splitlines():
        m = re.match(r"^(PASS|SKIP|FAIL\(rc=\d+\)|QUARANTINED)\s+(\S+)", ln)
        if m:
            out[m.group(2)] = {"PASS": "PASS", "QUARANTINED": "QUARANTINED",
                               "SKIP": "SKIP"}.get(m.group(1), "RED")
    return out


def parse_skip_reasons(text):
    """The reason each SKIP line of run-invisible-suites.sh output gives, by file name."""
    matches = (re.match(r"^SKIP\s+(\S+)(?:\s+\(shell\))?\s+—\s+(.*)$", ln) for ln in text.splitlines())
    return {m.group(1): m.group(2).strip() for m in matches if m}


@functools.lru_cache(maxsize=1)
def _scoped_suite():
    """run-scoped-suite.py, for its one predicate of which files pytest collects tests from."""
    spec = importlib.util.spec_from_file_location("run_scoped_suite",
                                                  Path(__file__).resolve().parent / "run-scoped-suite.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def pytest_args(wt, targets):
    """(args, missing) for the pytest leg. A named file the ref lacks would stop pytest before it ran one test, so it
    is returned as missing and left out. args is empty when no target is left: bare pytest would collect every
    test path."""
    wt = Path(wt)
    missing = [t for t in targets
               if t.split("::")[0].endswith((".py", ".sh")) and not (wt / t.split("::")[0]).is_file()]
    args = [t for t in targets if not t.endswith(".sh") and t not in missing]
    if not any((wt / t.split("::")[0]).exists() for t in args if not t.startswith("-")):
        args = []
    return args, missing


def route_unentered(wt, left):
    """Split named files that left no junit entry: (run as scripts, no result). Only a .sh or a file pytest collects
    nothing from is run by run-invisible-suites.sh; a pytest-shaped file run as a script can pass without a test."""
    shaped = _scoped_suite()._TOP_LEVEL_TEST
    scripts = [t for t in left if t.endswith(".sh")
               or not shaped.search((Path(wt) / t).read_text(encoding="utf-8", errors="replace"))]
    return scripts, [t for t in left if t not in scripts]


def run_invisible(wt, env, files, log, timeout):
    """Run files pytest collects zero tests from (main()-style .py, any .sh) through the repo's own runner."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _runtime_bash import bash_cmd
    cmd = bash_cmd(Path(wt) / "core" / "scripts" / "tests" / "run-invisible-suites.sh", "--files", *files)
    with open(log, "w", encoding="utf-8") as fh:
        try:
            subprocess.run(cmd, cwd=wt, env=env, stdout=fh, stderr=subprocess.STDOUT, timeout=timeout)
        except subprocess.TimeoutExpired:
            return {f: "TIMEOUT" for f in files}
    seen = parse_invisible(Path(log).read_text(encoding="utf-8", errors="replace"))
    return {f: seen.get(Path(f).name, "NO-VERDICT") for f in files}


def _dev_context(ref, repo):
    """Dev-origin facts the probes assert on: a tracked agent dir, a goal id, the strategy file."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _paths import META_DIR, WORLD_DIR
    tree = subprocess.run(["git", "-C", str(repo), "ls-tree", "--name-only", ref, "agents/"],
                          capture_output=True, text=True, check=True).stdout.split()
    if not tree:
        raise SystemExit("ref %s tracks no agents/ dir; the agents probe has nothing to assert" % ref)
    goal = re.search(r"g-\d+-\d+", (Path(WORLD_DIR) / "aspirations.jsonl").read_text(encoding="utf-8"))
    if not goal:
        raise SystemExit("no goal id found in the dev world's aspirations.jsonl")
    return Path(tree[0]).name, goal.group(0), Path(META_DIR) / "goal-selection-strategy.yaml"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--ref", default="HEAD")
    ap.add_argument("--out")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--timeout", type=int, default=3600)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("files", nargs="*")
    a, rest = ap.parse_known_args(argv)
    targets = a.files + [r for r in rest if r != "--"]
    if not targets:
        ap.error("name the test files or a directory to run")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from _paths import AGENT_NAME, PROJECT_ROOT, agent_dir
    repo = Path(PROJECT_ROOT)
    # Default: the one session-scratch home, agents/<agent>/temp/scratch/<SID>/ (temp-store.md).
    out = a.out or (agent_dir(AGENT_NAME) / "temp" / "scratch" / os.environ["MIND_SID"]
                    / ("deployment-shaped-%d" % time.time()) if os.environ.get("MIND_SID") else None)
    if not out:
        ap.error("no MIND_SID in the environment: pass --out")
    out = Path(out).resolve()
    wt, skel = out / "wt", out / "skel"
    (out / "rt").mkdir(parents=True, exist_ok=True)
    dev_agent, dev_goal, strategy = _dev_context(a.ref, repo)
    subprocess.run(["git", "-C", str(repo), "-c", "core.longpaths=true",
                    "worktree", "add", "--detach", str(wt), a.ref],
                   check=True, capture_output=True)
    try:
        reshape(wt, skel, strategy)
        (wt / PROBE_REL).write_text(probe_source(dev_agent, dev_goal), encoding="utf-8")
        (wt / (MARKS_PLUGIN + ".py")).write_text(marks_source(), encoding="utf-8")
        # A dict literal on purpose, not dict(..., MIND_AGENT=, MIND_AGENT=): the staging sync renames
        # MIND_ to MIND_, which leaves two equal keys here (legal) where a keyword call would repeat one
        # (a SyntaxError that aborted pytest collection on v2.12.97, omni-407).
        env = {**os.environ, "MIND_AGENT": HUSK, "MIND_AGENT": HUSK, "STORAGE_BACKEND": "local",
               "RUNTIME_DIR": str(out / "rt"), "RT_NO_AUTOSPAWN": "1"}
        for k in ("MIND_WORLD", "MIND_META"):
            env.pop(k, None)
        # THE PROBE LEG IS ITS OWN CALL ON A PRISTINE SHAPED TREE (measured 2026-10-08):
        # passing PROBE_REL alongside the directory targets double-collected the probe in the
        # shaped worktree (collect-only: 8 items vs 4 unshaped, same args) and the second pass,
        # late in the session, read a suite-dirtied tree and flipped agents=green over an
        # otherwise red 4/4 control (rerun 2, junit probe x8). The probe must run ALONE, BEFORE
        # any suite test dirties the shape, or the control is unmeasurable.
        pxml, plog = out / "probe-leg.xml", out / "probe-leg.log"
        cmd = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--no-header", "-rf",
               "--junitxml=%s" % pxml, PROBE_REL]
        with open(plog, "w", encoding="utf-8") as fh:
            try:
                subprocess.run(cmd, cwd=wt, env=env, stdout=fh, stderr=subprocess.STDOUT,
                               timeout=a.timeout)
            except subprocess.TimeoutExpired:
                print("PROBE LEG TIMEOUT after %ds; log %s" % (a.timeout, plog))
                return 2
        if not pxml.is_file():
            print("probe-leg pytest wrote no junit file; read %s" % plog)
            return 2
        pres = summarize(pxml)
        pcount = sum(1 for tc in ET.parse(pxml).getroot().iter("testcase")
                     if (tc.get("classname") or "").rsplit(".", 1)[-1] == PROBE_NAME)
        # Count guard: !=4 probe cases means the leg is malformed (double collection, a broken
        # rewrite, a collection error eating a case) -- the control is unmeasurable, exit 2 void.
        if pcount != len(FACTORS):
            print("PROBE LEG MALFORMED: %d probe cases, expected %d; read %s"
                  % (pcount, len(FACTORS), plog))
            return 2
        ok, problems = control_verdict(pres["probes"])
        res = {"probes": pres["probes"]}
        if not ok:
            # A failed control is a verdict about the shape, not an infra error: report it and
            # VOID the run (exit 3, docstring contract) without spending the main leg.
            res.update(control_ok=False, control_problems=problems, ref=a.ref, log=str(plog))
            if a.json:
                print(json.dumps(res, indent=1))
            else:
                print("deployment-shaped run: ref=%s factors=%s" % (a.ref, ",".join(FACTORS)))
                print("CONTROL: NOT OK %s (green = BLIND, broken = red for another reason)"
                      % problems)
                print("PROBE LEG VOIDED THE RUN; probe log %s" % plog)
            return 3
        res["control_ok"] = True
        res["control_problems"] = {}
        res["probe_log"] = str(plog)
        xml, log = out / "run.xml", out / "run.log"
        # The main leg carries NO probe (its leg already measured the control on a pristine
        # shape): shell tests are not pytest targets either, they reach run-invisible-suites.
        args, res["missing"] = pytest_args(wt, targets)
        mainres = {"files": {}, "classes": {}, "skips": {}}
        if args:
            cmd = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--no-header", "-rf",
                   "--continue-on-collection-errors", "-p", MARKS_PLUGIN, "--junitxml=%s" % xml] + args
            with open(log, "w", encoding="utf-8") as fh:
                try:
                    rc = subprocess.run(cmd, cwd=wt, env=env, stdout=fh, stderr=subprocess.STDOUT,
                                        timeout=a.timeout).returncode
                except subprocess.TimeoutExpired:
                    print("TIMEOUT after %ds; log %s" % (a.timeout, log))
                    return 2
            # 0 all passed, 1 reds, 5 nothing collected. Any other code means pytest did not run the targets.
            if rc not in (0, 1, 5):
                print("pytest could not run the named targets (rc %d); read %s" % (rc, log))
                return 2
            if not xml.is_file():
                print("pytest wrote no junit file; read %s" % log)
                return 2
            mainres = summarize(xml)
            mainres.pop("probes", None)  # probe verdicts stay the probe-leg's; run.xml carries no probe cases
        res.update(mainres)
        named = [t for t in targets if t.endswith((".py", ".sh")) and t not in res["missing"]]
        pending, res["unmeasured"] = route_unentered(wt, [t for t in named if Path(t).name not in res["files"]])
        ilog = out / "invisible.log"
        res["invisible"] = run_invisible(wt, env, pending, ilog, a.timeout) if pending else {}
        res["invisible_skips"] = parse_skip_reasons(ilog.read_text(encoding="utf-8", errors="replace")) if pending else {}
    finally:
        stopped = stop_daemons(out / "rt", wt)
        if not a.keep:
            subprocess.run(["git", "-C", str(repo), "-c", "core.longpaths=true",
                            "worktree", "remove", "--force", str(wt)],
                           capture_output=True)
    # The control verdict is the probe-leg's, decided BEFORE the main leg ran. It is not
    # re-derived from run.xml: the main leg carries no probe cases, so a re-derive would read
    # the control as 4/4 missing and void a good run (the pre-fix code did exactly this).
    res["log"] = str(log)
    res["daemons_stopped"] = stopped
    ok, problems = res["control_ok"], res["control_problems"]
    red = (sum(r["red"] for r in res["files"].values()) + len(res["unmeasured"])
           + sum(v not in ("PASS", "QUARANTINED", "SKIP") for v in res["invisible"].values()))
    if a.json:
        print(json.dumps(res, indent=1))
    else:
        print("deployment-shaped run: ref=%s factors=%s" % (a.ref, ",".join(FACTORS)))
        print("CONTROL: " + ("%d/%d seeded probes red" % (len(FACTORS), len(FACTORS)) if ok else
                             "NOT OK %s (green = BLIND, broken = red for another reason)" % problems))
        for f, r in sorted(res["files"].items()):
            print("  %-60s %5d tests %4d red %4d skipped" % (f, r["tests"], r["red"], r["skipped"]))
            for why, n in sorted(res["skips"].get(f, {}).items()):
                print("      skipped %d: %s" % (n, why))
        for f, v in sorted(res["invisible"].items()):
            why = res["invisible_skips"].get(Path(f).name)
            print("  %-60s invisible to pytest, run by run-invisible-suites: %s%s"
                  % (Path(f).name, v, " (%s)" % why if why else ""))
        for f in res["unmeasured"]:
            print("  %-60s NO RESULT: pytest-shaped, no junit entry (read %s)" % (Path(f).name, log))
        for f in res["missing"]:
            print("  %-60s NOT IN THIS REF" % Path(f).name)
        if stopped:
            print("DAEMONS: stopped %d left running by this leg's tests (pids %s)"
                  % (len(stopped), ",".join(map(str, stopped))))
        print("CLASSES: " + (" ".join("%s=%d" % kv for kv in sorted(res["classes"].items())) or "none"))
        print("TOTAL: %d red of %d tests (%d skipped, NOT run) in %d files; log %s" % (
            red, sum(r["tests"] for r in res["files"].values()),
            sum(r["skipped"] for r in res["files"].values()), len(res["files"]), log))
    return 3 if not ok else (1 if red else 0)


if __name__ == "__main__":
    sys.exit(main())
