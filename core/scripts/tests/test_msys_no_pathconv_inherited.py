"""Commit gates run with MSYS_NO_PATHCONV=1 inherited on a Windows loop commit ().

iteration-commit.sh, like every script that sources _platform.sh, exports
MSYS_NO_PATHCONV=1, and `git commit` hands that environment to the pre-commit
hook and to every gate it runs. With it set, MSYS stops rewriting /c/... argv
for native programs, so a gate that hands Windows python -- or `git -C` -- a
path it derived from `cd ... && pwd` breaks: python opens /c/x as C:\\c\\x, and
git reports "not a git repository". Measured on a Windows box: the domain-leak
scan refused to run on every loop commit and the ownership-flag gate's .py
detector never ran, while an interactive commit (variable unset) showed both
clean.

Each test drives the REAL gate from a throwaway repo with the variable SET and
asserts on the PAYLOAD -- the planted violation is reported -- not only on the
exit code. That matters for domain-leak-check.sh --staged: an unconverted
`git -C` does not fail loudly, it reads as "nothing staged" and prints CLEAN.

Off Windows the variable changes nothing, so there these are plain end-to-end
checks; on a Windows box they are the regression tests.

The same inheritance reaches outcome-observation-run.sh, which iteration-close.sh
calls at every deep close: its audit-log path reaches python only as an env
value, which MSYS stops translating once the variable is set (g-115-10698).

It also reaches the git merge drivers (g-115-10806): iteration-push.sh runs
`git merge` with the variable inherited, and git spawns the registered driver in
that environment. A driver that cannot open its .py exits 2, and git reads any
non-zero driver exit as a content conflict, so a ledger changed on both sides
aborted the loop's push over a conflict that did not exist. The post-commit and
post-merge hooks inherit it too: their daemon-code predicate's `git -C` failed,
and it fails toward restart, so every Windows loop commit recycled the daemon.

pre-commit also runs session-manifest-gate.sh whenever the manifest is staged.
Its manifest path reached python only as an env value, so the gate answered
"manifest not found" and refused the loop's commit.

The domain suite inherits it as well, and its units extract embedded blocks
through extract-embedded-block.sh: the wrapper could not open its own .py, so
every such unit failed before it tested anything.

So does goal-run-number.sh, which iteration-close.sh do_verify runs to number
the close for the world's post-verify hook (g-115-11665). The wrapper could not
open its own .py, so the hook got no run number and reported nothing.

The note and filing writers inherit it too (g-115-11665): closure-evidence-write.sh,
aspirations-update-goal.sh and aspirations-add-goal.sh opened their .py helpers through
the /c/... form, so a worker Body's note and filing went out unsigned and the
stale-narrative gate never ran. iteration-commit.sh opened its append-only stub guard the
same way, so a goal commit recorded the deletion of rows a stub had lost. So did
liveness-check.sh (its engine) and escalation-target.sh (its resolver, through the environment),
and pending-deploys-gate.sh (its deploy tracker, which its fast exit reads as nothing pending),
recovery-yank-reverse.sh and state-mismatch-landing.sh (their yank helpers), and the evict and
vacuum ticks (their config probes, which resolve a read error to disabled), and
worker-ref-consume.sh (its carry ledger, merge audit and retire gate).
"""
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from _bash_helpers import BASH
from test_check_no_ownership_flag import GATE_SH, READ_GET, _repo_with
import test_append_only_stub_guard as stubguard
import test_body_stamp as bodystamp
import test_recovery_yank as recoveryyank
import test_worker_ref_consume as wrc
from test_worker_ref_consume import aged, fwstore_repo, repo  # noqa: F401  (fixtures, not tests)
import test_worker_closure_evidence as cew

SCRIPTS = Path(__file__).resolve().parents[1]

# A synthetic term that exists only in the throwaway blocklist below.
TERM = "Quuxfrobnicator"


def _inherited_env() -> dict:
    """The loop-commit shape: the hook's environment carries the variable."""
    return {**os.environ, "MSYS_NO_PATHCONV": "1"}


def test_ownership_flag_gate_runs_its_py_detector_with_the_variable_inherited(tmp_path):
    repo = _repo_with(tmp_path, "core/scripts/probe.py", READ_GET)
    r = subprocess.run([BASH, str(GATE_SH)], cwd=str(repo), capture_output=True,
                       text=True, timeout=180, env=_inherited_env())
    out = r.stdout + r.stderr
    assert "can't open file" not in out, out
    assert ".py surface NOT checked" not in out, out
    assert r.returncode == 1, f"the staged .py read was not caught: {out}"


def test_domain_leak_staged_scan_runs_with_the_variable_inherited(tmp_path):
    repo = tmp_path / "repo"
    scripts = repo / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("domain-leak-check.sh", "_domain_leak_marker.py", "_python_launcher.sh"):
        (scripts / name).write_bytes((SCRIPTS / name).read_bytes())
    (repo / "core" / "config").mkdir()
    # Bytes, not write_text: on Windows write_text emits CRLF, and the scanner
    # reads a CRLF blocklist term as "<term>\r", which matches nothing -- a
    # separate defect this test must not depend on.
    (repo / "core" / "config" / "domain-term-blocklist.txt").write_bytes(
        (TERM + "\n").encode("utf-8"))
    (scripts / "probe.sh").write_bytes(f"#!/usr/bin/env bash\necho {TERM}\n".encode("utf-8"))
    for cmd in (["git", "init", "-q"],
                ["git", "config", "user.email", "t@example.invalid"],
                ["git", "config", "user.name", "t"],
                ["git", "add", "core/scripts/probe.sh"]):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True, timeout=60)
    r = subprocess.run([BASH, str(scripts / "domain-leak-check.sh"), "--staged"],
                       cwd=str(repo), capture_output=True, text=True, timeout=180,
                       env=_inherited_env())
    out = r.stdout + r.stderr
    assert "cannot resolve the exemption-marker predicate" not in out, out
    assert f"LEAK: '{TERM}'" in out, f"the staged term was not reported: {out}"
    assert r.returncode == 1, out


# Same hermetic strip as test_bash_edit_record.py: a fresh shell sourcing
# _paths.sh must resolve from the throwaway repo, not from leaked parent env.
_FRAMEWORK_ENV_PREFIXES = (
    "MIND_", "WORLD_", "META_", "STORAGE_", "FILEOPS_", "RT_",
    "RUNTIME_", "AGENTS_", "MACHINE_", "OWNERSHIP_", "ENVIRONMENT_", "MIND_",
    "BODY_",
)


def test_outcome_observation_audit_line_lands_with_the_variable_inherited(tmp_path):
    repo = tmp_path / "repo"
    scripts = repo / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("outcome-observation-run.sh", "_paths.sh", "_platform.sh"):
        (scripts / name).write_bytes((SCRIPTS / name).read_bytes())
    # Pre-seeded so _paths.sh skips its python3 probe; exec'ing sys.executable
    # directly cannot loop through a py <-> python3 wrapper pair ().
    shim = scripts / ".python-shim"
    shim.mkdir()
    for name in ("python3", "python"):
        (shim / name).write_bytes(
            f'#!/usr/bin/env bash\nexec "{Path(sys.executable).as_posix()}" "$@"\n'.encode("utf-8"))
    agent = repo / "agents" / "alpha"
    (agent / "session").mkdir(parents=True)
    (agent / "self.md").write_bytes(b"# alpha\n")
    (agent / "local-paths.conf").write_bytes(b"WORLD_PATH=\nMETA_PATH=\n")
    world, meta = tmp_path / "world", tmp_path / "meta"
    world.mkdir()
    meta.mkdir()
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(_FRAMEWORK_ENV_PREFIXES) and k != "PROJECT_ROOT"}
    # No collector in this world, so the wrapper records exit 127 -- the audit
    # line is written either way, which is the part under test.
    env.update(MIND_AGENT="alpha", MIND_WORLD=world.as_posix(), MIND_META=meta.as_posix(),
               STORAGE_BACKEND="local", MSYS_NO_PATHCONV="1")
    r = subprocess.run(
        [BASH, (scripts / "outcome-observation-run.sh").as_posix(), "g-test-01", "deep"],
        cwd=str(repo), capture_output=True, text=True, timeout=120, env=env)
    out = r.stdout + r.stderr
    assert "Traceback" not in out, out
    log = repo / "core" / "logs" / "outcome-observation-runs.jsonl"
    assert log.is_file(), f"the audit line was lost: {out}"
    entries = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert [e["goal_id"] for e in entries] == ["g-test-01"], out


# (driver, %P label, base, ours, theirs, a marker only ours has, one only theirs has)
_MERGE_DRIVERS = [
    ("git-merge-ayoai-ledger.sh", "agents/x/experience.jsonl",
     '{"id": "exp-base"}\n',
     '{"id": "exp-base"}\n{"id": "exp-O"}\n',
     '{"id": "exp-base"}\n{"id": "exp-T"}\n',
     "exp-O", "exp-T"),
    ("git-merge-append-ledger.sh", "world/readings/replay-instrument-readings.md",
     "# readings\nbase line\n",
     "# readings\nbase line\nours reading A\n",
     "# readings\nbase line\ntheirs reading B\n",
     "ours reading A", "theirs reading B"),
    ("git-merge-journal-md.sh", "agents/x/journal/2026/09/2026-09-30.md",
     "",
     "## 2026-09-30 10:00 g-1\nours body A\n",
     "## 2026-09-30 11:00 g-2\ntheirs body B\n",
     "ours body A", "theirs body B"),
]


@pytest.mark.parametrize("driver,label,base,ours,theirs,ours_mark,theirs_mark",
                         _MERGE_DRIVERS, ids=[d[0] for d in _MERGE_DRIVERS])
def test_merge_driver_unions_with_the_variable_inherited(
        tmp_path, driver, label, base, ours, theirs, ours_mark, theirs_mark):
    # git's argv: %O %A %B %P. Bytes, so Windows cannot turn \n into \r\n.
    for name, text in (("O", base), ("A", ours), ("B", theirs)):
        (tmp_path / name).write_bytes(text.encode("utf-8"))
    r = subprocess.run([BASH, (SCRIPTS / driver).as_posix(), "O", "A", "B", label],
                       cwd=str(tmp_path), capture_output=True, text=True, timeout=120,
                       env=_inherited_env())
    out = r.stdout + r.stderr
    assert "can't open file" not in out, out
    assert r.returncode == 0, f"git would read rc={r.returncode} as a conflict: {out}"
    merged = (tmp_path / "A").read_text(encoding="utf-8")
    assert ours_mark in merged and theirs_mark in merged, merged


def test_daemon_code_predicate_answers_both_ways_with_the_variable_inherited(tmp_path):
    # post-commit and post-merge ask this predicate whether to recycle the
    # daemon. Its `git -C` failing reads as "changed" (fail toward restart), so
    # the docs-only commit is the case that went wrong ().
    repo = tmp_path / "repo"
    (repo / "core" / "scripts").mkdir(parents=True)
    (repo / "mind_api" / "src").mkdir(parents=True)
    pred = repo / "core" / "scripts" / "mind-api-code-changed.sh"
    pred.write_bytes((SCRIPTS / "mind-api-code-changed.sh").read_bytes())
    (repo / "notes.md").write_bytes(b"one\n")
    (repo / "mind_api" / "src" / "app.py").write_bytes(b"X = 1\n")

    def commit(msg):
        for cmd in (["git", "add", "-A"], ["git", "commit", "-q", "-m", msg]):
            subprocess.run(cmd, cwd=repo, check=True, capture_output=True, timeout=60)

    for cmd in (["git", "init", "-q"],
                ["git", "config", "user.email", "t@example.invalid"],
                ["git", "config", "user.name", "t"]):
        subprocess.run(cmd, cwd=repo, check=True, capture_output=True, timeout=60)
    commit("base")

    def verdict():
        return subprocess.run([BASH, pred.as_posix(), "HEAD~1"], cwd=str(repo),
                              capture_output=True, text=True, timeout=120,
                              env=_inherited_env())

    (repo / "notes.md").write_bytes(b"two\n")
    commit("docs only")
    r = verdict()
    assert r.returncode == 1, f"a docs-only commit read as daemon code: {r.stdout}{r.stderr}"

    (repo / "mind_api" / "src" / "app.py").write_bytes(b"X = 2\n")
    commit("daemon code")
    r = verdict()
    assert r.returncode == 0, f"a daemon-code commit read as unchanged: {r.stdout}{r.stderr}"


def test_post_state_update_gate_python_handoffs_resolve_after_its_own_platform_sh():
    # This gate sources _platform.sh ITSELF, so on Windows it always runs in the
    # loop shape (). Run its real header, then its real ATTRIB_HELPER
    # assignment and the real SCRIPT_DIR value it hands the fresh-eyes heredoc,
    # and check python can open and import through both.
    gate = (SCRIPTS / "post-state-update-gate.sh").read_text(encoding="utf-8")
    header = gate.split('\nOUTCOME_CLASS="${1:-}"', 1)[0]
    # Under `bash -c` there is no BASH_SOURCE, so locate the scripts dir the
    # same way (cd + pwd, the MSYS /c/... form on Windows) from the cwd.
    self_locate = 'SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"'
    assert header.count(self_locate) == 1, "the gate's header changed shape"
    header = header.replace(self_locate, 'SCRIPT_DIR="$(pwd)"')
    attrib = next(ln for ln in gate.splitlines() if ln.startswith("ATTRIB_HELPER="))
    env_line = next(ln for ln in gate.splitlines()
                    if 'PROJECT_ROOT="$PROJECT_ROOT" SCRIPT_DIR=' in ln)
    heredoc_sd = env_line.split("SCRIPT_DIR=", 1)[1].split()[0]
    script = "\n".join([
        header,
        attrib,
        'printf "core/scripts/x.sh\\n" | $PYLAUNCH "$ATTRIB_HELPER" >/dev/null || exit 3',
        # From the repo root, as the loop runs it: from the scripts dir the
        # import would succeed off the cwd and hide a bad SCRIPT_DIR.
        f"(cd \"$PROJECT_ROOT\" && SCRIPT_DIR={heredoc_sd} python3 -c 'import os, sys; "
        "sys.path.insert(0, os.environ[\"SCRIPT_DIR\"]); import _fresh_eyes_signatures') || exit 4",
    ])
    r = subprocess.run([BASH, "-c", script], cwd=str(SCRIPTS), capture_output=True,
                       text=True, timeout=180, env={**os.environ, "MIND_AGENT": "alpha"})
    out = r.stdout + r.stderr
    assert r.returncode != 3, f"the attribution filter could not be run: {out}"
    assert r.returncode != 4, f"the fresh-eyes writer could not import its helper: {out}"
    assert r.returncode == 0, out


def test_session_manifest_gate_finds_its_manifest_with_the_variable_inherited():
    # pre-commit Gate 9 runs the gate with no arguments, so the default path is
    # the loop's shape: MANIFEST comes from _paths.sh's PROJECT_ROOT (the
    # /c/... form) and reaches python only through the environment
    # ().
    r = subprocess.run([BASH, (SCRIPTS / "session-manifest-gate.sh").as_posix()],
                       cwd=str(SCRIPTS.parents[1]), capture_output=True, text=True,
                       timeout=120, env=_inherited_env())
    out = r.stdout + r.stderr
    assert "manifest not found" not in out, out
    assert r.returncode == 0, out


def _msys_spelling(p: Path) -> str:
    """The Git Bash spelling of a path, /c/x for C:\\x. Unchanged off Windows."""
    if os.name != "nt":
        return p.as_posix()
    return "/" + p.drive[0].lower() + p.as_posix()[len(p.drive):]


@pytest.mark.parametrize("spelling", ["native", "msys"])
def test_embedded_block_extractor_runs_with_the_variable_inherited(tmp_path, spelling):
    # Domain-suite units call this wrapper with the variable inherited and
    # PROJECT_ROOT exported in the /c/... form their _paths.sh gave them
    # ( outcome 3). Two doors (rb-12388): the wrapper's own .py path,
    # and a /c/... --file argument, which only the callee can normalize.
    host = tmp_path / "host.sh"
    # No quote in the marker: MSYS bash re-parses its Windows command line, and
    # a lone ' there swallows the arguments after it.
    host.write_text("cat <<MARK\necho inside-the-block\nMARK\n", encoding="utf-8")
    env = {**_inherited_env(), "PROJECT_ROOT": _msys_spelling(SCRIPTS.parents[1])}
    arg = host.as_posix() if spelling == "native" else _msys_spelling(host)
    r = subprocess.run([BASH, (SCRIPTS / "extract-embedded-block.sh").as_posix(),
                        "--grammar", "shell", "--file", arg,
                        "--open-marker", "<<MARK", "--close-line", "MARK"],
                       capture_output=True, text=True, timeout=120, env=env)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert r.stdout.strip() == "echo inside-the-block", out


def test_goal_run_number_wrapper_opens_its_py_with_the_variable_inherited():
    # do_verify runs this wrapper with the variable inherited ().
    # --help is answered by the .py's argparse before any goal read, so the
    # usage text proves python opened the .py. Unconverted, the wrapper printed
    # "can't open file" and exited 2.
    r = subprocess.run([BASH, (SCRIPTS / "goal-run-number.sh").as_posix(), "--help"],
                       cwd=str(SCRIPTS.parents[1]), capture_output=True, text=True,
                       timeout=120, env=_inherited_env())
    out = r.stdout + r.stderr
    assert "can't open file" not in out, out
    assert r.returncode == 0, out
    assert "Print the run ordinal for a goal." in r.stdout, out


# The note and filing writers (). closure-evidence-write.sh,
# aspirations-update-goal.sh and aspirations-add-goal.sh built the path of
# _body_stamp.py, and for the closure writer three more helpers, from `cd ... && pwd`,
# the /c/... form. iteration-close.sh runs them with the variable inherited, so Windows
# python opened C:\c\...: a worker Body's note and filing went out unsigned, and the
# stale-narrative gate never ran. Each test drives the REAL script, staged beside stubs
# for its daemon calls, with the variable SET, and asserts on what was written.
_LOOP_WORKER_ENV = {**bodystamp.WORKER_ENV, "MSYS_NO_PATHCONV": "1"}

_GATE_STUB = "import os, sys\nopen(os.environ['CEW_GATE_MARK'], 'w').write('ran')\nsys.exit(0)\n"


def test_closure_writer_opens_its_python_helpers_with_the_variable_inherited(tmp_path):
    # Three doors in one run, each with its own failure shape: the stale-source gate
    # (its stub leaves a marker), the normalization that drops this Body's own line from
    # the middle of a narrative, and the signature appended at the end.
    script = cew._stage(tmp_path)
    (script.parent / "_body_stamp.py").write_text(
        (SCRIPTS / "_body_stamp.py").read_text(encoding="utf-8"), encoding="utf-8")
    (script.parent / "stale-summary-source-gate.py").write_text(_GATE_STUB, encoding="utf-8")
    note = tmp_path / "n.txt"
    note.write_bytes(
        f"OUTCOME 1: MET. measured.\n{bodystamp.NOTE_LINE}\nsecond paragraph".encode("utf-8"))
    env = {**cew._env(tmp_path), **_LOOP_WORKER_ENV, "CEW_GATE_MARK": str(tmp_path / "gate-ran")}
    proc = subprocess.run(
        [BASH, script.as_posix(), "--goal", cew.GID, "--source", "world",
         "--summary-file", str(note), "--prefix", "[worker-loop] close:"],
        capture_output=True, text=True, env=env, timeout=120)
    out = proc.stdout + proc.stderr
    assert "can't open file" not in out, out
    assert (tmp_path / "gate-ran").exists(), "python never opened the stale-source gate: " + out
    writes = cew._note_writes(tmp_path)
    assert len(writes) == 1, out
    value = writes[0][writes[0].index("outcome_note") + 1]
    # : the one-shot auto-mark block rides the end ();
    # this test pins the narrative + Body signature underneath it.
    assert cew._unmarked(value) == "OUTCOME 1: MET. measured.\nsecond paragraph\n\n" + bodystamp.NOTE_LINE, out


def test_closure_writer_archives_a_superseded_note_with_the_variable_inherited(tmp_path):
    # A recurring supersede over the shrink floor archives the prior note through
    # closure-note-archive.py before it writes: the one helper the other test never reaches.
    script = cew._stage_floor(tmp_path)
    prior = "P" * 6000
    proc, calls = cew._run_floor(tmp_path, script, "S" * 300, cew._marked(prior, ach=4),
                                 achieved=5, extra={"MSYS_NO_PATHCONV": "1"})
    out = proc.stdout + proc.stderr
    assert "can't open file" not in out, out
    assert proc.returncode == 0, out
    assert len(calls) == 2, f"the archive was never made, so the override never followed: {out}"
    assert prior in cew._archive_file(tmp_path).read_text(encoding="utf-8")


def test_update_goal_signs_a_worker_note_with_the_variable_inherited(tmp_path):
    proc, sent = bodystamp._update(
        tmp_path, ["--source", "world", "g-1-01", "progress_note", "measured it"],
        _LOOP_WORKER_ENV)
    assert "can't open file" not in proc.stderr, proc.stderr
    assert proc.returncode == 0, proc.stderr
    assert sent == "measured it\n\n" + bodystamp.NOTE_LINE


def test_update_goal_hands_a_bracketed_note_to_its_encoder_with_the_variable_inherited(tmp_path):
    """A value that opens with '[' and is not JSON is the one shape that reaches the
    encoder's _goal_fields import; 'measured it' above never does. Under MSYS_NO_PATHCONV=1
    a /c/... MIND_SCRIPTS_DIR failed that import and the write died rc 1 (be220bdb4e)."""
    value = "[note] measured it"
    proc, sent = bodystamp._update(
        tmp_path, ["--source", "world", "g-1-01", "progress_note", value], _LOOP_WORKER_ENV)
    assert "No module named" not in proc.stderr, proc.stderr
    assert proc.returncode == 0, proc.stderr
    assert sent is not None and value in sent, sent


def test_add_goal_signs_a_worker_filing_with_the_variable_inherited(tmp_path):
    proc, sent = bodystamp._file(tmp_path, bodystamp.FILING, worker=True,
                                 env_extra={"MSYS_NO_PATHCONV": "1"})
    assert "can't open file" not in proc.stderr, proc.stderr
    assert proc.returncode == 0, proc.stderr
    assert json.loads(sent)["description"] == "Case C: machine-local.\n\n" + bodystamp.FILING_LINE


# iteration-commit.sh (). iteration-close.sh runs it with the variable
# inherited and calls it through the /c/... spelling of SCRIPT_DIR, so the dirname of its
# own BASH_SOURCE reached python unconverted: python could not open the append-only stub
# guard, the fallback read that as "nothing to leave out", and a goal commit recorded the
# deletion of the rows a stub had lost. The test asserts on the committed store.
def test_goal_commit_runs_the_stub_guard_with_the_variable_inherited(tmp_path):
    store = stubguard._goal_store("agent-changelog")
    head = stubguard._rows(5)
    repo, shim = stubguard._goal_commit_repo(tmp_path, head, store)
    new = stubguard._rows(1, start=10_000, tag="new")
    stubguard._write(repo, store, new)  # the stub: it lost the rows HEAD holds
    env = stubguard._hermetic_env(MIND_AGENT="alpha", PYTHONPATH=str(stubguard.CORE_SCRIPTS),
                                  MSYS_NO_PATHCONV="1")
    # --repo in the native spelling, as _platform.sh gives iteration-close.sh's PROJECT_ROOT.
    r = subprocess.run(
        [BASH, stubguard._to_bash_path(shim), "--goal-id", "g-test-sg-01", "--title",
         "Apply: stub guard", "--outcome", "deep", "--repo", repo.as_posix()],
        env=env, capture_output=True, text=True, timeout=120)
    out = r.stdout + r.stderr
    assert "can't open file" not in out, out
    assert r.returncode == 0, out
    assert f"REPAIRED {store}" in r.stderr, out
    assert stubguard._rows_of(stubguard._git(repo, "show", f"HEAD:{store}")) == stubguard._canon(head + new)


# liveness-check.sh and escalation-target.sh (). Both reach python with a
# path built from `cd ... && pwd` (the /c/... form): liveness-check.sh as the argv of its
# engine, escalation-target.sh through the environment (ET_DIR, ET_WORLD). With the
# variable inherited the engine was never opened (rc=2, no verdict) and the resolver was
# never imported (the wrapper answered its fallback target). The engines are stubs: the
# seam under test is the path, and each stub answers only if python could open it.
def _stage_stub_paths(tmp_path):
    core = tmp_path / "core" / "scripts"
    core.mkdir(parents=True)
    (core / "_paths.sh").write_text(
        'PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"\n'
        'WORLD_PATH="$PROJECT_ROOT/world"\n'
        'python3() { "$PY_REAL" "$@"; }\n', encoding="utf-8", newline="\n")
    return core


def test_liveness_check_opens_its_engine_with_the_variable_inherited(tmp_path):
    core = _stage_stub_paths(tmp_path)
    (core / "liveness-check.sh").write_bytes((SCRIPTS / "liveness-check.sh").read_bytes())
    (core / "team-state-read.sh").write_text(
        "#!/usr/bin/env bash\necho 2026-01-01T00:00:00\n", encoding="utf-8", newline="\n")
    (core / "liveness_check.py").write_text(
        "import json\nprint(json.dumps({'verdict': 'alive', 'engine': 'stub'}))\n",
        encoding="utf-8", newline="\n")
    r = subprocess.run(
        [BASH, (core / "liveness-check.sh").as_posix(), "--agent", "alpha", "--json"],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=120,
        env={**_inherited_env(), "PY_REAL": sys.executable})
    out = r.stdout + r.stderr
    assert "can't open file" not in out, out
    assert r.returncode == 0, out
    assert json.loads(r.stdout)["engine"] == "stub", out


_STUB_RESOLVER = (
    "import os\n"
    "def resolve(core_root, world, agent_dir):\n"
    "    if world is not None and not os.path.isdir(world):\n"
    "        raise SystemExit('world is not a directory: %s' % world)\n"
    "    return 'asp-999', 'resolved:stub'\n"
    "def source_flag(asp, world, agent_dir):\n"
    "    return 'world'\n")


@pytest.mark.parametrize("shape", ["default", "world-dir"])
def test_escalation_target_imports_its_resolver_with_the_variable_inherited(tmp_path, shape):
    core = _stage_stub_paths(tmp_path)
    (core / "escalation-target.sh").write_bytes((SCRIPTS / "escalation-target.sh").read_bytes())
    (core / "_escalation_target.py").write_text(_STUB_RESOLVER, encoding="utf-8", newline="\n")
    (core / "_paths.py").write_text("AGENT_DIR = CORE_ROOT = WORLD_DIR = None\n",
                                    encoding="utf-8", newline="\n")
    world = tmp_path / "world"
    world.mkdir()
    # The world-dir door: a caller hands the world in the /c/... spelling its own pwd gave.
    args = ["--json"] if shape == "default" else ["--world-dir", _msys_spelling(world), "--json"]
    r = subprocess.run([BASH, (core / "escalation-target.sh").as_posix(), *args],
                       cwd=str(tmp_path), capture_output=True, text=True, timeout=120,
                       env={**_inherited_env(), "PY_REAL": sys.executable})
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert json.loads(r.stdout)["resolved_via"] == "resolved:stub", out


# pending-deploys-gate.sh (). iteration-close.sh runs it with the variable
# inherited, and it opens the deploy tracker through the /c/... spelling of its own
# directory. Python could not open it, and the fast exit reads that as "nothing pending":
# the gate answered {"checked":0,...} on every close and never refused one. The tracker
# is a stub that reports one pending deploy and verifies it; the assertion is that the
# gate checked and cleared it.
_STUB_TRACKER = (
    "import json, sys\n"
    "a = sys.argv[1:]\n"
    "if 'has-pending' in a:\n"
    "    sys.exit(0)\n"
    "if 'list' in a:\n"
    "    print(json.dumps([{'repo': 'acme/widget', 'sha': 'abcdef1234567', 'dir': '', 'goal_id': 'g-1-01'}]))\n"
    "    sys.exit(0)\n"
    "if 'resolve' in a:\n"
    "    print(json.dumps({'status': 'verified'}))\n"
    "    sys.exit(0)\n"
    "sys.exit(2)\n")


def test_pending_deploys_gate_opens_its_tracker_with_the_variable_inherited(tmp_path):
    core = _stage_stub_paths(tmp_path)
    for name in ("pending-deploys-gate.sh", "_argv_strict.sh"):
        (core / name).write_bytes((SCRIPTS / name).read_bytes())
    (core / "pending-deploys.py").write_text(_STUB_TRACKER, encoding="utf-8", newline="\n")
    r = subprocess.run(
        [BASH, (core / "pending-deploys-gate.sh").as_posix(), "--agent", "alpha", "--goal", "g-1-01"],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=120,
        env={**_inherited_env(), "PY_REAL": sys.executable})
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    verdict = json.loads(r.stdout.strip().splitlines()[-1])
    assert (verdict["checked"], verdict["cleared"]) == (1, 1), out


# recovery-yank-reverse.sh and state-mismatch-landing.sh (). The landing runs
# under iteration-close.sh with the variable inherited and starts the reversal, so both
# opened their python helpers through the /c/... spelling: the reversal's gates read an
# unopenable helper as "preconditions not met", and the landing printed "No recovery-gate
# yank on record" over a yank that did happen. The sandbox is the one test_recovery_yank
# builds, and the test process carries the variable to its children.
def test_yank_reversal_restores_running_with_the_variable_inherited(tmp_path, monkeypatch):
    monkeypatch.setenv("MSYS_NO_PATHCONV", "1")
    started = (datetime.now(timezone.utc) - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S")
    root, adir = recoveryyank._sandbox(tmp_path, entries=[recoveryyank._recent_yank()],
                                       binding_started=started)
    # The reversal clears the stop-reason latch through a fail-open call whose output goes to /dev/null
    # (stop-reason-record.py --clear), so a helper python cannot open leaves no trace but a latch that
    # stays set. Planted here so that trace is read.
    latch = adir / "session" / "last-stop-reason"
    latch.write_text("planted by the test", encoding="utf-8")
    r = recoveryyank._run_reverse(root)
    out = r.stdout + r.stderr
    assert "can't open file" not in out, out
    assert r.returncode == 0, out
    state = (adir / "session" / "agent-state").read_text(encoding="utf-8").strip()
    assert state == "RUNNING", out
    assert not latch.exists(), "the reversal left the stop-reason latch standing: " + out


def test_state_mismatch_landing_names_the_yank_with_the_variable_inherited(tmp_path, monkeypatch):
    monkeypatch.setenv("MSYS_NO_PATHCONV", "1")
    # A yank of ANOTHER sid: this session cannot reverse it, so the landing classifies it.
    root, _ = recoveryyank._sandbox(tmp_path, entries=[recoveryyank._recent_yank()])
    r = recoveryyank._run_landing(root, sid=recoveryyank.OTHER_SID)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "demoted this agent" in r.stdout, r.stdout
    assert "No recovery-gate yank on record" not in r.stdout, r.stdout


# aspirations-evict-tick.sh and history-vacuum-tick.sh (). iteration-close.sh
# runs both ticks with the variable inherited. Each reads its config through python and
# resolves ANY read error to "disabled", and each opened that python through the /c/...
# spelling: the probe failed, the tick exited 0, and neither the eviction nor the vacuum
# ever ran. The engines are stubs; the test asserts the stub ran, which is the only proof
# that python opened the path.
_STUB_EVICTOR = "print('evictor stub ran')\n"


def test_evict_tick_reads_its_config_and_runs_its_evictor_with_the_variable_inherited(tmp_path):
    core = _stage_stub_paths(tmp_path)
    (core / "aspirations-evict-tick.sh").write_bytes((SCRIPTS / "aspirations-evict-tick.sh").read_bytes())
    (core / "aspirations-evict-completed.py").write_text(_STUB_EVICTOR, encoding="utf-8", newline="\n")
    cfg = tmp_path / "core" / "config"
    cfg.mkdir(parents=True)
    (cfg / "aspirations.yaml").write_text(
        "aspirations_eviction:\n  enabled: true\n  interval_hours: 24\n  age_days: 3\n  apply: false\n",
        encoding="utf-8", newline="\n")
    r = subprocess.run([BASH, (core / "aspirations-evict-tick.sh").as_posix()],
                       cwd=str(tmp_path), capture_output=True, text=True, timeout=120,
                       env={**_inherited_env(), "PY_REAL": sys.executable})
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    log = tmp_path / "core" / "logs" / "aspirations-evict-tick.log"
    stamp = tmp_path / "core" / "logs" / ".aspirations-evict-last-run"
    for _ in range(100):  # the run is backgrounded: its stamp lands after its log
        if stamp.exists():
            break
        time.sleep(0.25)
    assert stamp.exists(), "the tick resolved to disabled and never ran its evictor: " + out
    assert log.read_text(encoding="utf-8").count("evictor stub ran") == 2, log.read_text(encoding="utf-8")


_STUB_VACUUM = (
    "import sys\n"
    "if '--config-probe' in sys.argv:\n"
    "    print('true 24 2 6')\n"
    "    sys.exit(0)\n"
    "if '--base-dir' in sys.argv:\n"
    "    open(sys.argv[sys.argv.index('--base-dir') + 1] + '/.history/ran', 'w').write('ran')\n"
    "    sys.exit(0)\n"
    "sys.exit(2)\n")


def test_history_vacuum_tick_reads_its_config_and_runs_its_entry_with_the_variable_inherited(tmp_path):
    core = _stage_stub_paths(tmp_path)
    (core / "history-vacuum-tick.sh").write_bytes((SCRIPTS / "history-vacuum-tick.sh").read_bytes())
    (core / "history_vacuum_archive.py").write_text(_STUB_VACUUM, encoding="utf-8", newline="\n")
    base = tmp_path / "base"
    (base / ".history").mkdir(parents=True)
    r = subprocess.run([BASH, (core / "history-vacuum-tick.sh").as_posix(), base.as_posix()],
                       cwd=str(tmp_path), capture_output=True, text=True, timeout=120,
                       env={**_inherited_env(), "PY_REAL": sys.executable,
                            "HISTORY_VACUUM_TICK_SYNC": "1",
                            "HISTORY_VACUUM_TICK_LOG": str(tmp_path / "vacuum.log")})
    out = r.stdout + r.stderr
    assert r.returncode == 0, out
    assert (base / ".history" / "ran").exists(), "the tick resolved to disabled and never ran its entry: " + out
    assert (base / ".history" / ".vacuum-last-run").exists(), out


# worker-ref-consume.sh (). A caller that sourced _platform.sh hands it the variable
# exported, and the script built every helper path from `cd ... && pwd` (the /c/... form).
# Measured by running test_worker_ref_consume.py whole with the variable exported: five tests
# failed, all on a helper python could not open (the carry ledger read UNREADABLE, the merge
# audit UNMEASURED, the retire gate refused). These two reuse its fixtures and its assertions.
def test_consume_check_reads_its_carry_ledger_and_audit_with_the_variable_inherited(
        fwstore_repo, tmp_path, monkeypatch):
    monkeypatch.setenv("MSYS_NO_PATHCONV", "1")
    block, lines, merge_at = wrc._fwstore_block(fwstore_repo["work"], "sid-overwrite", tmp_path)
    assert "UNREADABLE" not in block, block
    assert any(f"audit {wrc.STORE}: NOT CLEARED" in ln for ln in lines[:merge_at]), block


def test_consume_retire_runs_its_real_gate_with_the_variable_inherited(aged, tmp_path, monkeypatch):
    monkeypatch.setenv("MSYS_NO_PATHCONV", "1")
    aged["make"](3 * wrc.DAY, "sid-dead")
    r = wrc._consume(aged["work"], "--retire", "refs/workers/alpha/sid-dead",
                     env=wrc._real_gate_env(tmp_path, "stale"))
    assert r.returncode == 0, r.stderr + r.stdout
    assert "sid-dead" not in wrc._remote_refs(aged["work"])


def test_consume_report_resolves_its_default_repo_with_the_variable_inherited(repo, monkeypatch):
    # The loop and the reducer call worker-ref-consume.sh with no --repo, so REPO is PROJECT_ROOT in the
    # /c/... form _paths.sh gives it (). The tests above hand it a native --repo, which a
    # conversion cannot tell from none. Native git answers "not a git repository" to the /c/... form
    # under the variable, and the report then names no carrier at all.
    monkeypatch.setenv("MSYS_NO_PATHCONV", "1")
    r = wrc._run([BASH, wrc.CONSUME.as_posix(), "--json"],
                 env={"ITERATION_PUSH_REPO": _msys_spelling(repo["work"])})
    assert r.returncode == 0, r.stderr + r.stdout
    by_sid, _ = wrc._refs_by_sid(r.stdout)
    assert {"sid-aaaa", "sid-bbbb"} <= set(by_sid), r.stdout + r.stderr
