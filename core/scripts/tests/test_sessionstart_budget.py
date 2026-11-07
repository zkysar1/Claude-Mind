"""sessionstart-orchestrator.sh inside its SessionStart hook timeout ().

A cancelled SessionStart hook delivers NONE of its stdout, so the orchestrator
was split in two, and the timeout went from 95 s to 180 s, then to 300 s. The steps whose stdout the session reads stay in the hook, with
the source=compact restore right after what it depends on; the maintenance that
prints nothing runs in a detached copy of the script (`--maintenance`), started
after the hook's last printing step. These tests pin that split, the single
parse of the payload, the per-step timing line, and the detach itself.

WHY MOST PINS ARE STATIC. Running the orchestrator in a test would start the
daemon, rewrite this box's session ids and run real maintenance. The three parts
that can go wrong silently are executed for real, from the bytes in the file:
  - the payload parse. Windows Python ends each line with CRLF, and the command
    substitution trims only the last newline, so the first of two fields kept a
    CR and "compact\\r" never matched the compact gate. The fake `py` below
    writes CRLF on every platform, and a negative control shows the strip is
    what makes the difference;
  - the timing helper `_ss_mark`;
  - the spawn: the launcher must return while its child still runs, which fails
    if the child inherits the hook's stdout pipe or the launcher waits.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
ORCH = CORE_SCRIPTS / "sessionstart-orchestrator.sh"
SAVE_ID = CORE_SCRIPTS / "session-save-id.sh"
SETTINGS = CORE_SCRIPTS.parents[1] / ".claude" / "settings.json"

sys.path.insert(0, str(CORE_SCRIPTS))
import hook_registry  # noqa: E402

GATE = 'if [ "$SOURCE" = "compact" ]'
SPAWN = '"$_ss_bash" "$_ss_self" --maintenance'
TAIL_STEPS = ("cleanup-stale-bindings.sh", "install-git-hooks.sh", '"$_hk" --tick',
              "history-vacuum-tick.sh", '"$_ab" --hook')
CHAIN_STEPS = ("mind-api-start.sh", "session-save-id.sh", "recovery-gate.sh",
               "wm-contamination-check.sh", GATE, "postcompact-restore.sh",
               "idle-tick.sh", "local-backend-staleness-check.sh",
               "assistant-resume.sh", "--stale-notice",
               "embedding-index-freshness.py", SPAWN)


def _text() -> str:
    return ORCH.read_text(encoding="utf-8")


def _code(text: str) -> str:
    """The executable lines: comment lines dropped, so prose cannot satisfy a pin."""
    return "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))


def _tail_span(text: str) -> tuple[int, int]:
    start = text.index("_ss_maintenance() {")
    return start, text.index("\n}\n", start)


def _lines(text: str, first: str, last: str) -> list[str]:
    """Lines from the one starting with `first` through the one containing `last`."""
    lines = text.splitlines()
    i = next(n for n, ln in enumerate(lines) if ln.startswith(first))
    j = next(n for n in range(i, len(lines)) if last in lines[n])
    return lines[i:j + 1]


def _bash(script: str, env=None, timeout=60):
    return subprocess.run([BASH, "-c", script], env=env, capture_output=True,
                          timeout=timeout)


# --------------------------------------------------------------------------- #
# Static: the split
# --------------------------------------------------------------------------- #

def test_the_orchestrator_parses():
    r = subprocess.run([BASH, "-n", str(ORCH)], capture_output=True, timeout=60)
    assert r.returncode == 0, r.stderr.decode("utf-8", "replace")


def test_the_hook_timeout_keeps_its_headroom():
    """95 s was the sum of the four per-hook timeouts the orchestrator replaced, and
    on a Windows desktop most starts ran past it. The floor is a literal, never the
    value read back (guard-1721); a start takes 54-69 s there after the split, and a
    load spike pushed one past 180 s."""
    settings = hook_registry.effective_settings(json.loads(SETTINGS.read_text(encoding="utf-8")))
    wired = [h for block in settings["hooks"]["SessionStart"] for h in block.get("hooks", [])
             if "sessionstart-orchestrator.sh" in h.get("command", "")]
    assert len(wired) == 1, wired
    assert wired[0]["timeout"] >= 300, wired[0]


def test_the_tail_holds_the_silent_maintenance_and_only_it():
    text = _text()
    a, b = _tail_span(text)
    tail, chain = _code(text[a:b]), _code(text[:a] + text[b:])
    for step in TAIL_STEPS:
        assert step in tail, f"{step} must run in the detached tail"
        assert step not in chain, f"{step} must not ALSO run in the hook"
    for step in CHAIN_STEPS:
        assert step not in tail, f"{step} prints for the session or orders the chain"


def test_the_chain_runs_the_restore_after_its_dependencies_and_the_tail_last():
    text = _text()
    a, b = _tail_span(text)
    chain = _code(text[b:])
    where = [chain.index(step) for step in CHAIN_STEPS]
    assert where == sorted(where), list(zip(CHAIN_STEPS, where))
    gate = chain.index(GATE)
    assert not gate < chain.index(SPAWN) < chain.index("\nfi\n", gate), (
        "the tail must start on every source, so its spawn sits outside the "
        "source=compact block")


def test_session_save_id_leaves_the_sweep_to_the_tail_and_starts_python_once():
    """Step 1 was the chain's largest step. It ran the whole sweep, sourced _paths.sh
    twice and started Python three times, each of which a loaded box multiplies."""
    code = _code(SAVE_ID.read_text(encoding="utf-8"))
    assert "cleanup-stale-bindings.sh" not in code
    assert code.count("python3 -c") == 1, "one parse yields source and session_id"
    assert code.count("_paths.sh") == 1, "the top of the script already sourced it"


def test_the_maintenance_branch_runs_only_the_tail():
    code = _code(_text())
    branch = code.index('if [ "${1:-}" = "--maintenance" ]; then')
    body = code[branch:code.index("\nfi\n", branch)]
    assert "_ss_maintenance" in body and "exit 0" in body
    assert "SESSIONSTART_PAYLOAD" in body, "its stdin is /dev/null: the payload rides in env"
    assert branch < code.index('STDIN_JSON=$(cat'), (
        "the branch must exit before the chain reads stdin")


def test_the_spawn_hands_the_tail_no_stdio_and_an_absolute_bash():
    text = _text()
    launcher = _launcher_code(text)
    for stream in ("stdin", "stdout", "stderr"):
        assert f'"{stream}": subprocess.DEVNULL' in launcher, stream
    assert "0x00000008 | 0x00000200" in launcher and "start_new_session" in launcher
    # A bare `bash` from Windows Python resolves System32's WSL launcher (rb-247).
    assert '_ss_bash="$BASH"' in text
    spawn = next(ln for ln in text.splitlines() if SPAWN in ln)
    assert spawn.startswith("' " + SPAWN), spawn


# --------------------------------------------------------------------------- #
# Executed: the parse, the timing helper, the spawn
# --------------------------------------------------------------------------- #

def _parse_script(tmp_path: Path, drop_strip: bool, source: Path = ORCH) -> tuple[str, dict]:
    lines = _lines(source.read_text(encoding="utf-8"), "_SS_FIELDS=$(printf",
                   'case "$_SS_FIELDS" in')
    if drop_strip:
        strip = [ln for ln in lines if "$'\\r'" in ln]
        assert len(strip) == 1, lines
        lines.remove(strip[0])
    fake = tmp_path / "bin"
    fake.mkdir(exist_ok=True)
    for name in ("py", "python3"):
        (fake / name).write_bytes(
            b"#!/usr/bin/env bash\ncat >/dev/null\nprintf 'compact\\r\\nsid-1\\r\\n'\n")
        os.chmod(fake / name, 0o755)
    env = dict(os.environ, PATH=str(fake) + os.pathsep + os.environ.get("PATH", ""))
    script = "STDIN_JSON='{}'\n" + "\n".join(lines) + '\nprintf "%s|%s" "$SOURCE" "$SID"\n'
    return script, env


@pytest.mark.parametrize("source", [ORCH, SAVE_ID], ids=["orchestrator", "session-save-id"])
def test_the_payload_parse_strips_windows_crs(tmp_path, source):
    script, env = _parse_script(tmp_path, drop_strip=False, source=source)
    r = _bash(script, env=env)
    assert r.returncode == 0, r.stderr
    assert r.stdout == b"compact|sid-1", r.stdout


@pytest.mark.parametrize("source", [ORCH, SAVE_ID], ids=["orchestrator", "session-save-id"])
def test_without_the_strip_the_source_keeps_a_cr(tmp_path, source):
    """Negative control: the fake reproduces the hazard, and the strip is load-bearing.

    The first field is the control and is pinned exactly. The second is the last
    line of the substitution: on Linux it keeps its CR (the substitution trims
    only the final newline), and the Windows desktop this test was written on
    returned it without one. Both known shapes are pinned, not the platform.
    """
    script, env = _parse_script(tmp_path, drop_strip=True, source=source)
    r = _bash(script, env=env)
    assert r.returncode == 0, r.stderr
    source_field, _, sid_field = r.stdout.partition(b"|")
    assert source_field == b"compact\r", r.stdout
    assert sid_field in (b"sid-1", b"sid-1\r"), r.stdout


def test_ss_mark_appends_one_json_line_per_step(tmp_path):
    text = _text()
    start = text.index("_ss_mark() {")
    fn = text[start:text.index("\n}\n", start) + 2]
    log = tmp_path / "steps.jsonl"
    script = (
        '[ -n "${EPOCHREALTIME:-}" ] || exit 3\n'
        f"_SS_LOG='{log.as_posix()}'\n"
        '_SS_PREV="$EPOCHREALTIME"\n_SS_T0="$_SS_PREV"\nSID=sid-1\nSOURCE=compact\n'
        f"{fn}\n"
        '_ss_mark parse\nsleep 0.3\n_ss_mark 1\n_ss_mark end "$_SS_T0"\n')
    r = _bash(script)
    if r.returncode == 3:
        pytest.skip("bash before 5.0 has no EPOCHREALTIME; the helper records nothing")
    assert r.returncode == 0, r.stderr
    recs = [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines()]
    assert [x["step"] for x in recs] == ["parse", "1", "end"]
    assert all(x["sid"] == "sid-1" and x["source"] == "compact" for x in recs)
    assert recs[1]["s"] >= 0.25, recs[1]
    assert recs[2]["s"] >= recs[1]["s"], recs


def _launcher_code(text: str) -> str:
    head = text.index("# ─── Start the detached tail")
    start = text.index("python3 -c '\n", head) + len("python3 -c '\n")
    return text[start:text.index("\n'", start)]


def test_the_spawn_returns_while_its_child_still_runs(tmp_path):
    """The launcher reads to EOF on a pipe here, exactly as the hook runner does.
    A child that inherited that pipe, or a launcher that waited, would hold it
    until the child finished, and `done` would already exist on return."""
    done = tmp_path / "done"
    child = [sys.executable, "-c",
             f"import time; time.sleep(8); open({str(done)!r}, 'w').write('ok')"]
    r = subprocess.run([sys.executable, "-c", _launcher_code(_text()), *child],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    assert r.returncode == 0, r.stderr
    assert not done.exists(), "the launcher returned only after its child finished"
    deadline = time.monotonic() + 60
    while not done.exists() and time.monotonic() < deadline:
        time.sleep(0.25)
    assert done.exists(), "the detached child did not finish after its launcher exited"
