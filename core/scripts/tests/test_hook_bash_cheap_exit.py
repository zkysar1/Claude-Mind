"""PreToolUse[Bash] gates leave before `source _paths.sh` when their payload cannot fire them ().

The 17 Bash gates cost 29-57 ms each. `_hook_bash_cheap.sh` lets a gate approve in bash when the raw payload text lacks every
token its predicate needs. Pinned here, per gate in GATES:

  * EQUIVALENCE (a "fire" is any stdout: a deny payload, or an advisory's allow payload). For every payload in the corpus, the wrapper's stdout equals what the gate's python body prints for the same
    payload (the oracle), and the rc is 0. The deny payloads must really deny, so a wrapper that approved everything is red.
  * PUT-BACK. When the helper does not leave, the gate's body reads the exact bytes (sha256 of the remaining stdin).
  * MECHANISM. An approve payload takes the early exit: a `python3` shim on PATH logs no launch.
  * MUTANTS. Narrowing a needle in a copy of the wrapper turns the deny row red.

POSIX only (shim is a shell script). Runs under the environment a hook gets.

HERMETIC (g-115-14401): no row reads the dev origin's own world, agents or checkout path. A deployment ships no hold checker, no
destructive-op registry, no domain wrapper script and no `agents/<dev-agent>` dir, and its world can sit under a temp-marked path,
so the hooks that read those get a throwaway world, the credential gate a throwaway script, and the store rows a fixed path.
"""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
ROOT = CORE_SCRIPTS.parent.parent
HELPER = CORE_SCRIPTS / "_hook_bash_cheap.sh"


def _world() -> str:
    out = subprocess.run(
        [BASH, "-c", f"source \"{CORE_SCRIPTS.as_posix()}/_paths.sh\" && printf %s \"$WORLD_PATH\""],
        capture_output=True, text=True, cwd=ROOT)
    return out.stdout


SESSION_ID = "7d1c3a5e-c4b2-4e91-8f0a-c9e86d7989bf"


def _payload(cmd: str, extra=None, *, cwd=None) -> bytes:
    """A Bash PreToolUse payload. `extra` adds tool_input keys (a row may carry them as its third element)."""
    tool_input = {"command": cmd, **(extra or {})}
    # The REAL envelope, not a bare three-key one: transcript_path ends in .jsonl and permission_mode holds "rm" (
    # unit 10: a needle that reads either matches every production payload and the gate never leaves). The session id is a UUID,
    # and this one holds "-c": about one id in eight does, and a needle that reads it never leaves in that session ().
    envelope = {"session_id": SESSION_ID, "transcript_path": f"/root/.claude/projects/p/{SESSION_ID}.jsonl", "cwd": cwd or str(ROOT),
                "permission_mode": "default", "hook_event_name": "PreToolUse", "tool_name": "Bash"}
    return json.dumps({**envelope, "tool_input": tool_input, "tool_use_id": "toolu_1"}, ensure_ascii=False).encode()


WORLD = _world()


def _scratch_dir(prefix: str) -> Path:
    """A throwaway dir that goes away with the run."""
    d = Path(tempfile.mkdtemp(prefix=prefix))
    atexit.register(shutil.rmtree, str(d), True)
    return d


def _credential_script() -> str:
    """A script that sources the credential loader: all the xtrace gate reads of the script it is asked to trace."""
    d = _scratch_dir("cheap-exit-cred-")
    (d / "cred-fixture.sh").write_text('#!/usr/bin/env bash\nsource "$(dirname "${BASH_SOURCE[0]}")/_env.sh"\n')
    return (d / "cred-fixture.sh").as_posix()  # goes into a command line, where bash strips a native path's backslashes


def _hook_world() -> str:
    """A world holding only what the world-gated hooks read: the deploy-hold checker (merge-hold stays silent in a world
    without one) and a destructive-op registry (its remote verbs come from the world, and an absent registry is inert)."""
    d = _scratch_dir("cheap-exit-world-")
    (d / "scripts").mkdir()
    checker = d / "scripts" / "deploy-hold-check.sh"
    checker.write_text('#!/usr/bin/env bash\necho \'{"verdict":"CLEAR","goals_scanned":0}\'\n')
    checker.chmod(0o755)
    (d / "config").mkdir()
    (d / "config" / "destructive-op-registry.yaml").write_text(
        'remote:\n  - id: widget-delete\n    program: acme-cli\n    prefixes: ["widgets delete-widget"]\n'
        "    why: fixture\n    use_instead: the fixture executor\n")
    return str(d)


CRED = _credential_script()
HOOK_WORLD = _hook_world()
# The hooks that read the world see HOOK_WORLD, wrapper and body alike; every other gate keeps the ambient world.
GATE_ENV = {g: {"MIND_WORLD": HOOK_WORLD} for g in ("merge-hold-advisory-gate", "bash-store-write-guard")}
# The tail-devnull gate denies only on Windows; pinning the platform keeps its rows meaning the same on every box.
GATE_ENV["tail-devnull-wait-gate"] = {"TAIL_DEVNULL_GATE_PLATFORM": "windows"}
if not WORLD:  # a bare checkout: the store-grep gate protects the configured world, so give it one
    WORLD = HOOK_WORLD
    GATE_ENV["leading-wildcard-grep-gate"] = {"MIND_WORLD": HOOK_WORLD}
# Store rows are command text: the guard never opens the file, and exempts any path holding a temp marker (/tmp/, /temp/,
# /scratch/), which a checkout's own world can sit under. A fixed path keeps the rows independent of where the suite runs.
STORE = "/srv/acme-mind/world"
# The envelope's cwd is the checkout path, and its spelling can hold a needle (`-c` in a `shaped-core-*` dir, `git` in `github`,
# `drop` in `Dropbox`, `-[a-z]*x` in `mind-box`), so a payload that must LEAVE on its own text carries this fixed one instead.
NEUTRAL_CWD = "/srv/acme-mind"


def _bswg_needles(wrapper="bash-store-write-guard.sh"):
    """The single-quoted needles on a wrapper's multi-line call, read from the wrapper itself."""
    import re
    src = (CORE_SCRIPTS / wrapper).read_text()
    return re.findall(r"^\s+'([^']+)'(?: \\|;)", src, re.M)


def _dirty_repo() -> str:
    """A throwaway git repo whose tracked file has an uncommitted edit: what the restore advisory reads."""
    import tempfile
    d = tempfile.mkdtemp(prefix="cheap-exit-repo-")
    git = ["git", "-C", d, "-c", "user.email=t@t", "-c", "user.name=t"]
    (Path(d) / "f.txt").write_text("one\n")
    subprocess.run(git + ["init", "-q"], check=True)
    subprocess.run(git + ["add", "f.txt"], check=True)
    subprocess.run(git + ["commit", "-q", "-m", "x"], check=True)
    (Path(d) / "f.txt").write_text("two\n")
    return Path(d).as_posix()


DIRTY = _dirty_repo()

# gate id -> (wrapper, python body, [(command, must_deny)])
GATES = {
    "xtrace-credential-gate": (
        CORE_SCRIPTS / "xtrace-credential-gate.sh",
        CORE_SCRIPTS / "xtrace-credential-gate.py",
        [
            (f"bash -x {CRED}", True),
            (f"bash -ex {CRED}", True),
            (f"bash -xe {CRED}", True),
            (f"bash -o xtrace {CRED}", True),
            (f"set -x; bash {CRED}", True),
            (f"SHELLOPTS=xtrace bash {CRED}", True),
            (f"BASH_XTRACEFD=2 bash -x {CRED}", True),
            (f"cd {Path(CRED).parent} && bash -x {Path(CRED).name}", True),
            (f"bash +x {CRED}", False),
            ("ls -la", False),
            ("tar -xf a.tgz", False),
            ("test -x foo && echo ok", False),
            ("grep -x needle file", False),
            ("set +x", False),
            ("echo 'hello world' | wc -c", False),
            ("printf 'a\\nb\\n'", False),
            ("echo \"quoted \\\" mid\"", False),
            ("echo é ü", False),
            (f"bash {CRED}", False),
            (f"bash -x core/scripts/does-not-exist.sh", False),
        ],
        ["xtrace", "BASH_XTRACEFD", "-[A-Za-z]*x"],
    ),
    "silent-zero-gate": (
        CORE_SCRIPTS / "silent-zero-gate.sh",
        CORE_SCRIPTS / "silent-zero-gate.py",
        [
            ("bash core/scripts/goal-query.sh --id x | py -3 -c \"import sys,json; d=json.loads(sys.stdin.read() or '[]'); print(len(d))\"", True),
            ("bash core/scripts/goal-query.sh --id x |\npy -3 -c \"import sys,json; d=json.loads(sys.stdin.read() or '[]')\"", True),
            ("bash core/scripts/goal-query.sh --id x |\tpython3 -c \"import sys,json; json.loads(sys.stdin.read() or '{}')\"", True),
            ("bash core/scripts/goal-query.sh --id x | py -3 -c \"import sys\nfor l in sys.stdin:\n  if not l.startswith('{'): continue\"", True),
            ("bash core/scripts/goal-query.sh --id x | py -3 -c \"import sys,json; json.loads(sys.stdin.read() or '[]')\"; echo rc=$?", False),
            ("bash core/scripts/goal-query.sh --id x | wc -l", False),
            ("echo a | wc -l", False),
            ("ls -la | grep foo", False),
            ("cat file | jq .", False),
            ("git status", False),
            ("echo é | py -3 -c \"print(1)\"", False),
            # python's \s matches a no-break space; the raw byte is non-ASCII, so only the non-ASCII needle keeps this deny
            ("bash core/scripts/goal-query.sh --id x | py -3 -c \"import sys,json; json.loads(sys.stdin.read() or '[]')\"", True),
        ],
        [r"\|([[:space:]]|\\[tnr])*(grep|wc|jq|py|python)", "[^ -~[:cntrl:]]"],
    ),
    "git-hook-bypass-gate": (
        CORE_SCRIPTS / "git-hook-bypass-gate.sh",
        CORE_SCRIPTS / "git-hook-bypass-gate.py",
        [
            ("git commit --no-verify -m x", True),
            ("git -c core.hooksPath=/dev/null commit -m x", True),
            ("cd /tmp && git commit -n -m x", True),
            ("git commit -m x", False),
            ("git status", False),
            ("echo hello", False),
            ("ls -la", False),
            ("echo --no-verify", False),
        ],
        ["git"],
    ),
    "backgrounded-assignment-gate": (
        CORE_SCRIPTS / "backgrounded-assignment-gate.sh",
        CORE_SCRIPTS / "backgrounded-assignment-gate.py",
        [
            ("cd X && S=dir && ( job ) & cmd > $S/out", True),
            ("export A && S=/tmp/d && ( subj > $S/pre-subj.json ) & ( mech > $S/pre-mech.json ) & wait", True),
            ("cd X && S=dir && ( job ) && cmd > $S/out", False),
            ("echo $HOME", False),
            ("sleep 1 &", False),
            ("ls -la", False),
            ("a && b", False),
        ],
        [r"\$.*&|&.*\$"],
    ),
    "gradle-tests-gate": (
        CORE_SCRIPTS / "gradle-tests-gate.sh",
        CORE_SCRIPTS / "gradle-tests-gate.py",
        [
            ("./gradlew test --tests Acme.WidgetTest", True),
            ("./gradlew test --tests=Acme.WidgetTest", True),
            ("./gradlew test --tests com.acme.WidgetTest", False),
            ("./gradlew test --tests WidgetTest.method", False),
            ("./gradlew test --tests WidgetTest", False),
            ("./gradlew test", False),
            ("echo --tests com.acme.WidgetTest", False),
            ("ls -la", False),
        ],
        ["--tests"],
    ),
    "full-suite-imperative-gate": (
        CORE_SCRIPTS / "full-suite-imperative-gate.sh",
        CORE_SCRIPTS / "full-suite-imperative-gate.py",
        [
            ("bash core/scripts/run-full-suite.sh", True),
            ("nohup env A=1 bash core/scripts/run-full-suite.sh > /tmp/x.log 2>&1 &", True),
            ("python3 -m pytest core/scripts/tests/test_x.py", True),
            ("pytest -q", True),
            ("./gradlew test", True),
            ("python3 -c \"print('pytest')\"", False),
            ("echo pytest", False),
            ("cat run-full-suite.sh", False),
            ("ls -la", False),
            ("git status", False),
        ],
        ["pytest|run-full-suite|gradlew"],
    ),
    "batch-offload-bypass-gate": (
        CORE_SCRIPTS / "batch-offload-bypass-gate.sh",
        CORE_SCRIPTS / "batch-offload-bypass-gate.py",
        [
            ("bash core/scripts/run-full-suite.sh", True),
            ("nohup bash core/scripts/run-full-suite.sh > /tmp/x.log 2>&1 &", True),
            ("bash core/scripts/run-full-suite.sh --triage", False),
            ("bash world/scripts/batch-job.sh run bash core/scripts/run-full-suite.sh", False),
            ("cat core/scripts/run-full-suite.sh", False),
            ("ls -la", False),
        ],
        ["run-full-suite"],
    ),
    # merge-hold stays silent in a world without its checker, by design; HOOK_WORLD carries a stub one, so `gh pr merge N` fires
    # wherever the suite runs (git push origin main does not).
    "merge-hold-advisory-gate": (
        CORE_SCRIPTS / "merge-hold-advisory-gate.sh",
        CORE_SCRIPTS / "merge-hold-advisory-gate.py",
        [
            ("gh pr merge 862 --squash", True),
            ("gh pr merge 5 --repo Acme/widget", True),
            ("git push origin main", False),
            ("git merge feature", False),
            ("ls -la", False),
            ("echo hello", False),
        ],
        ["merge|push"],
    ),
    "mutation-proof-hand-roll-gate": (
        CORE_SCRIPTS / "mutation-proof-hand-roll-gate.sh",
        CORE_SCRIPTS / "mutation-proof-hand-roll-gate.py",
        [
            ("cp a.py a.py.bak; sabotage; pytest a; mv a.py.bak a.py", True),
            ("cp a.py a.py.bak && echo MUTATION-PROOF && cp a.py.bak a.py", True),
            ("git stash; pytest x; git stash pop", True),
            ("cp a.py a.py.bak", False),
            ("git stash", False),
            ("pytest x", False),
            ("ls -la", False),
        ],
        ["cp|stash"],
    ),
    "embedded-block-extraction-gate": (
        CORE_SCRIPTS / "embedded-block-extraction-gate.sh",
        CORE_SCRIPTS / "embedded-block-extraction-gate.py",
        [
            ('n=$(grep -n foo f.sh | cut -d: -f1); m=$(grep -n bar f.sh | cut -d: -f1); sed -n "${n},${m}p" f.sh', True),  # two found lines ()
            ("grep -n foo f.sh | cut -d: -f1; sed -n 3,9p f.sh", False),  # a literal range is reading ()
            ("awk 'NR>=3 && NR<=9' f.sh", False),
            ("sed -n 3,9p f.sh", False),
            ("grep -n foo f.sh", False),
            ("ls -la", False),
            ("echo hello", False),
        ],
        ["sed|awk|head"],
    ),
    "pgrep-pkill-wait-gate": (
        CORE_SCRIPTS / "pgrep-pkill-wait-gate.sh",
        CORE_SCRIPTS / "pgrep-pkill-wait-gate.py",
        [
            ("while pgrep -f foo; do sleep 1; done", True),
            ("while true; do sleep 5; done", True),
            ("until pgrep -f foo; do sleep 1; done", True),
            ("pgrep -f foo", False),
            ("for i in 1 2; do sleep 1; done", False),
            ("sleep 5", False),
            ("ls -la", False),
            ("echo while", False),
        ],
        ["pgrep|pkill|(while|until).*sleep"],
    ),
    # denies only on Windows: GATE_ENV pins TAIL_DEVNULL_GATE_PLATFORM=windows for this gate
    "tail-devnull-wait-gate": (
        CORE_SCRIPTS / "tail-devnull-wait-gate.sh",
        CORE_SCRIPTS / "tail-devnull-wait-gate.py",
        [
            ("timeout 300 tail -f /dev/null", True),
            ("tail -F /dev/null &", True),
            ("bash -c 'tail -f /dev/null'", True),
            ("timeout 300 tail --pid=1234 -f /dev/null", False),
            ("timeout 300 sleep 330", False),
            ("tail -f log.txt", False),
            ("grep 'tail -f /dev/null' notes.md", False),
            ("ls -la", False),
        ],
        ["tail.*/dev/null"],
    ),
    # fires only when run_in_background is the JSON literal true; the third element of a row adds tool_input keys
    "trailing-echo-exit-gate": (
        CORE_SCRIPTS / "trailing-echo-exit-gate.sh",
        CORE_SCRIPTS / "trailing-echo-exit-gate.py",
        [
            ("long_job; echo done", True, {"run_in_background": True}),
            ("long_job; echo done", False, {"run_in_background": False}),
            ("long_job; echo done", False),
            ("long_job", False, {"run_in_background": True}),
            ("ls -la", False),
        ],
        ['run_in_background"[[:space:]]*:[[:space:]]*true'],
    ),
    "bare-bash-authoring-gate": (
        CORE_SCRIPTS / "bare-bash-authoring-gate.sh",
        CORE_SCRIPTS / "bare-bash-authoring-gate.py",
        [
            ("py -3 -c \"import subprocess; subprocess.run(['bash','x.sh'])\"", True),
            ("py -3 \"-c\" \"import subprocess; subprocess.run(['bash','x.sh'])\"", True),
            # the token -c spelled with quotes between its two characters, beside a literal -c elsewhere (the body's own pre-check)
            ("py -3 -''c \"import subprocess; subprocess.run(['bash','x.sh'])\" --cfg", True),
            ("python3 - <<'EOF'\nimport subprocess\nsubprocess.run(['bash', 'x.sh'])\nEOF", True),
            ("py -3 -c \"print(1)\"", False),
            ("python3 - <<'EOF'\nprint(1)\nEOF", False),
            ("grep -c foo file", False),
            ("bash core/scripts/x.sh --category a --channel b --check", False),
            ("ls -la", False),
        ],
        ['"command".*-c[^A-Za-z0-9_-]', '"command".*-[^[:alnum:][:space:]_-]', '"command".*<<'],
    ),
    "bash-path-resolution-hook": (
        CORE_SCRIPTS / "bash-path-resolution-hook.sh",
        CORE_SCRIPTS / "bash-path-resolution-hook.py",
        [
            ("echo x > /tmp/claude-0/p/s/scratchpad/x", True),
            ("touch /tmp/claude-0/p/s/scratchpad/y", True),
            ("echo hi\n> /tmp/claude-0/p/s/scratchpad/z", True),
            ("echo x\u00a0> /tmp/claude-0/p/s/scratchpad/x", True),
            # A redirect that reaches the body and is approved bound or unbound. Not
            # /tmp: a bound agent's own /tmp write is refused since 2026-11-09, and
            # the body here runs without PROJECT_ROOT, so it never sees the binding.
            ("echo x > /dev/null", False),
            ("ls -la", False),
            ("git log --oneline", False),
        ],
        _bswg_needles("bash-path-resolution-hook.sh"),
    ),
    "bash-store-write-guard": (
        CORE_SCRIPTS / "bash-store-write-guard.sh",
        CORE_SCRIPTS / "bash-store-write-guard.py",
        [
            (f"echo x >> {STORE}/aspirations.jsonl", True),
            (f"tee {STORE}/guardrails.jsonl", True),
            (f"sed -i s/a/b/ {STORE}/pipeline.jsonl", True),
            (f"rm {STORE}/experience.jsonl", True),
            (f"cp /tmp/x {STORE}/journal.jsonl", True),
            ("echo hi\nrm -f agents/a/session/working-memory.yaml", True),
            (f"grep x {STORE}/aspirations.jsonl | python3 -c 'import sys; print(1)'", True),
            ("echo x >> world/board/findings.jsonl", True),
            # `.` is the payload's cwd, the checkout: an ancestor of the agents dir exists and is governed in every checkout,
            # where a named agent dir exists only in the dev origin. widgets delete-widget is HOOK_WORLD's registry verb.
            ("rm -rf .", True),
            ("acme-cli widgets delete-widget", True),
            # : a shell run on a Python file names no store and no destructive word, so the fourth needle alone keeps it
            # reachable. The same shell word with a .py only as an argument of a .sh script passes the needle and the body approves.
            ("bash core/scripts/acme-tool.py --help", True),
            ("source core/scripts/acme-tool.py", True),
            ("bash core/scripts/run-acme.sh core/scripts/tests/test_acme.py", False),
            ("py -3 core/scripts/acme-tool.py --help", False),
            (f"grep -c g-1 {STORE}/aspirations.jsonl", False),
            ("echo x > /tmp/scratch-note.txt", False),
            ("rm /tmp/cheap-exit-scratch.txt", False),
            # : the device-path refusals must be reachable through the wrapper
            ("ln -sfn x /dev/null", True),
            ("mv /dev/null /tmp/x", True),
            ("cp /tmp/x /dev/sda", True),
            ("cd /dev && ln -sfn x null", True),
            ("echo x > /dev/sda", True),
            ("echo x > /dev/null", False),
            ("ls /dev/sda", False),
            ("git log --oneline", False),
            ("ls -la", False),
        ],
        _bswg_needles(),
    ),
    "git-restore-uncommitted-gate": (
        CORE_SCRIPTS / "git-restore-uncommitted-gate.sh",
        CORE_SCRIPTS / "git-restore-uncommitted-gate.py",
        [
            (f"git -C {DIRTY} checkout -- f.txt", True),
            (f"git -C {DIRTY} restore f.txt", True),
            (f"git -C {DIRTY} restore --staged f.txt", False),
            (f"git -C {DIRTY} status", False),
            ("git log --oneline", False),
            ("ls -la", False),
        ],
        ["checkout|restore"],
    ),
    "leading-wildcard-grep-gate": (
        CORE_SCRIPTS / "leading-wildcard-grep-gate.sh",
        CORE_SCRIPTS / "leading-wildcard-grep-gate.py",
        [
            (f"grep -oE '.{{0,40}}needle' {WORLD}/asp-store.jsonl", True),
            ("grep -oE '.{0,40}needle' $WORLD_PATH/asp-store.jsonl", True),
            (f"grep -oE 'needle.{{0,40}}' {WORLD}/asp-store.jsonl", False),
            ("grep -o '.{0,40}needle' notes.txt", False),
            ("grep -c needle $WORLD_PATH/asp-store.jsonl", False),
            ("ls -la", False),
            ("echo done", False),
        ],
        [r'"command".*\.jsonl'],
    ),
}


def _run(cmd, payload: bytes, env=None):
    return subprocess.run(cmd, input=payload, capture_output=True, cwd=ROOT, env=env or os.environ.copy())


def _hides_stderr(wrapper: Path) -> bool:
    """True when the wrapper discards its python body's stderr, so only stdout can be compared."""
    import re
    return bool(re.search(r"python3?\b.*2>", wrapper.read_text()))  # 2>/dev/null and 2>>log both discard it from the hook's stderr


def _norm(raw: bytes) -> bytes:
    """Blank the clock and the live-store counts an advisory prints, which differ between two runs of the SAME code."""
    import re
    raw = re.sub(rb"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d", b"<ts>", raw)
    return re.sub(rb"\d+ goals scanned", b"<n> goals scanned", raw)


def _fires(result) -> bool:
    """A gate fires when it says anything: a deny or an allow-with-advisory on stdout, or an advisory on stderr."""
    return bool(result.stdout.strip() or result.stderr.strip())


def _gate_env(gate):
    """The environment a gate runs under: the ambient one, plus HOOK_WORLD for the hooks that read the world."""
    return {**os.environ, **GATE_ENV.get(gate, {})}


def _oracle_env(gate):
    """What the wrapper hands its python body after `source _paths.sh`: the body run bare must see the same world."""
    env = _gate_env(gate)
    env["WORLD_PATH"] = GATE_ENV.get(gate, {}).get("MIND_WORLD", WORLD)
    return env


@pytest.mark.parametrize("gate", sorted(GATES))
def test_wrapper_equals_python_body_over_the_corpus(gate):
    wrapper, body, rows, _needles = GATES[gate]
    for cmd, must_deny, *rest in rows:
        p = _payload(cmd, *rest)
        w = _run([BASH, Path(wrapper).as_posix()], p, _gate_env(gate))
        o = _run([sys.executable, str(body)], p, _oracle_env(gate))
        assert w.returncode == 0, cmd
        assert _norm(w.stdout) == _norm(o.stdout), f"{gate}: wrapper and body disagree on {cmd!r}"
        if not _hides_stderr(wrapper):
            assert _norm(w.stderr) == _norm(o.stderr), f"{gate}: wrapper and body disagree on stderr for {cmd!r}"
        assert _fires(w) == must_deny, f"{gate}: {cmd!r} expected fire={must_deny}"


@pytest.mark.parametrize("gate", sorted(GATES))
def test_unicode_escaped_payload_is_not_served_and_still_decided_by_the_body(gate):
    wrapper, body, rows, _needles = GATES[gate]
    deny_cmd, *deny_rest = next(r for r in rows if r[1])[0:1] + tuple(next(r for r in rows if r[1])[2:])
    p = json.dumps({"session_id": "s", "tool_name": "Bash", "tool_input": {"command": deny_cmd, **(deny_rest[0] if deny_rest else {})}}, ensure_ascii=True).encode()
    p = p.replace(b'"command": "', b'"command": "\\u0020', 1)  # a leading escaped space: valid JSON, harmless to every gate
    assert b"\\u" in p
    assert _norm(_run([BASH, Path(wrapper).as_posix()], p, _gate_env(gate)).stdout) == _norm(_run([sys.executable, str(body)], p, _oracle_env(gate)).stdout)


@pytest.mark.parametrize("gate", sorted(GATES))
def test_garbage_and_empty_stdin_fail_open(gate):
    wrapper = GATES[gate][0]
    for junk in (b"", b"not json", b"{", b"\x00\xff"):
        r = _run([BASH, Path(wrapper).as_posix()], junk)
        assert r.returncode == 0 and r.stdout == b""


def _helper_probe(payload: bytes, *needles: str):
    script = (
        f'source "{HELPER}"; if hook_bash_cannot_fire {" ".join(repr(n) for n in needles)}; then echo LEFT; '
        f'else echo STAY; cat | sha256sum; fi')
    r = subprocess.run([BASH, "-c", script], input=payload, capture_output=True)
    return r.stdout.decode().split()


def test_helper_leaves_only_when_no_needle_matches():
    assert _helper_probe(b'{"a":"ls"}', "xtrace", "-[A-Za-z]*x") == ["LEFT"]
    assert _helper_probe(b'{"a":"tar -xf"}', "xtrace", "-[A-Za-z]*x")[0] == "STAY"


def test_helper_never_serves_an_empty_or_unicode_escaped_payload():
    assert _helper_probe(b"", "zzz")[0] == "STAY"
    assert _helper_probe(b'{"a":"\\u002dx"}', "zzz")[0] == "STAY"


@pytest.mark.parametrize(
    "payload", [b'{"a":"-x"}', b'{"a":"-x"}\n\n', b"x" * 200000 + b"-x", "é-x\n".encode()],
    ids=["plain", "trailing-newlines", "200kb", "non-ascii"])  # ids: a 200 KB param id lands in PYTEST_CURRENT_TEST and makes exec fail E2BIG
def test_helper_puts_the_exact_bytes_back(payload):
    out = _helper_probe(payload, "-[A-Za-z]*x")
    assert out[0] == "STAY"
    assert out[1] == hashlib.sha256(payload).hexdigest()


def _counting_interpreter_env(gate, tmp_path):
    """The gate's environment with a python3/python shim first on PATH that logs each launch to the returned file."""
    log = tmp_path / "launches"
    shim = tmp_path / "bin"
    shim.mkdir()
    for name in ("python3", "python"):
        (shim / name).write_text(f'#!/bin/sh\necho "$0 $*" >> "{log}"\nexec {sys.executable} "$@"\n')
        (shim / name).chmod(0o755)
    env = _gate_env(gate)
    env["PATH"] = f"{shim}:{env['PATH']}"
    return env, log


@pytest.mark.skipif(sys.platform == "win32", reason="shim is a shell script")
def test_bare_bash_leaves_on_a_dash_c_that_is_not_the_token(tmp_path):
    """A -c in a long option, the session id or the working directory is not the token -c: no interpreter starts ()."""
    env, log = _counting_interpreter_env("bare-bash-authoring-gate", tmp_path)
    wrapper = GATES["bare-bash-authoring-gate"][0]
    for cmd, cwd in (("bash core/scripts/x.sh --category a --channel b --check", NEUTRAL_CWD), ("ls -la", "/srv/acme-c")):
        r = _run([BASH, Path(wrapper).as_posix()], _payload(cmd, cwd=cwd), env)
        assert r.returncode == 0 and r.stdout == b""
        assert not log.exists(), f"{cmd!r} in {cwd!r} must not start the interpreter"


@pytest.mark.skipif(sys.platform == "win32", reason="shim is a shell script")
@pytest.mark.parametrize("gate", sorted(GATES))
def test_approve_payload_starts_no_interpreter(gate, tmp_path):
    wrapper, _, rows, _n = GATES[gate]
    env, log = _counting_interpreter_env(gate, tmp_path)
    r = _run([BASH, Path(wrapper).as_posix()], _payload("ls -la", cwd=NEUTRAL_CWD), env)
    assert r.returncode == 0 and r.stdout == b""
    assert not log.exists(), "an approve payload must leave before any interpreter starts"
    deny_cmd, *deny_rest = next(r for r in rows if r[1])[0:1] + tuple(next(r for r in rows if r[1])[2:])
    r = _run([BASH, Path(wrapper).as_posix()], _payload(deny_cmd, *deny_rest), env)
    assert _fires(r) and log.exists()


_NEEDLE_CASES = [(g, n) for g in sorted(GATES) for n in GATES[g][3]]


@pytest.mark.parametrize("gate,narrow", _NEEDLE_CASES, ids=[f"{g}:{i}" for i, (g, _) in enumerate(_NEEDLE_CASES)])
def test_dropping_a_needle_turns_the_corpus_red(gate, narrow, tmp_path):
    wrapper, body, rows, _needles = GATES[gate]
    src = wrapper.read_text()
    assert f"'{narrow}'" in src
    copy_dir = tmp_path / "scripts"
    copy_dir.mkdir()
    for f in CORE_SCRIPTS.glob("*"):
        if f.is_file() and f.suffix in (".sh", ".py") and f.name != wrapper.name:
            try:
                (copy_dir / f.name).symlink_to(f)
            except OSError:
                shutil.copy(f, copy_dir / f.name)
    mutant = copy_dir / wrapper.name
    mutant.write_text(src.replace(f" '{narrow}'", "", 1))
    red = 0
    for cmd, must_deny, *rest in rows:
        if not must_deny:
            continue
        w = _run([BASH, Path(mutant).as_posix()], _payload(cmd, *rest), _gate_env(gate))
        if not _fires(w):
            red += 1
    assert red > 0, f"dropping {narrow!r} left every deny row green: the corpus cannot tell"


def test_path_resolution_hook_leaves_on_a_realistic_envelope():
    import shlex
    env = {"session_id": "s", "transcript_path": "/root/.claude/projects/p/abc.jsonl", "cwd": NEUTRAL_CWD,
           "permission_mode": "default", "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_use_id": "t"}
    needles = _bswg_needles("bash-path-resolution-hook.sh")
    script = f'source "{HELPER}"; if hook_bash_cannot_fire {" ".join(shlex.quote(n) for n in needles)}; then echo LEFT; else echo STAY; fi'
    for cmd, want in (("ls -la", "LEFT"), ("echo x > /tmp/ok.txt", "STAY"), ("touch a", "STAY")):
        p = json.dumps({**env, "tool_input": {"command": cmd}}).encode()
        got = subprocess.run([BASH, "-c", script], input=p, capture_output=True).stdout.decode().split()[0]
        assert got == want, cmd


def test_store_write_guard_store_needle_covers_every_governed_basename():
    """The wrapper hard-codes the store list; the guard's own tuple is the source, so a new store must not slip past it."""
    import importlib.util
    import re
    spec = importlib.util.spec_from_file_location("bswg", CORE_SCRIPTS / "bash-store-write-guard.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    store_needle = _bswg_needles()[0]
    for base in mod.GOVERNED_BASENAMES:
        assert re.search(store_needle, f'"command":"echo x > w/{base}"'), f"{base} is not covered by the wrapper's store needle"


def test_store_write_guard_store_needle_covers_the_p7_owner_proof_spellings():
    """The booking file and the spool are not basenames, so the loop above cannot see them (P7, 2026-12-01)."""
    import re
    store_needle = _bswg_needles()[0]
    for target in ("booking/booking.json", "$INBOUND_SPOOL_ROOT/e/inbound/r.json",
                   "/srv/inbound-spool/e/processed/r.json", "w/sessions/s/owner-prompts.jsonl"):
        assert re.search(store_needle, f'"command":"echo x > {target}"'), target


def test_store_write_guard_leaves_on_a_realistic_envelope_and_still_denies_past_it():
    """A real payload also carries permission_mode and a transcript .jsonl path: neither may keep an approve call from leaving."""
    env = {"session_id": "s", "transcript_path": "/root/.claude/projects/p/abc.jsonl", "cwd": str(ROOT),
           "permission_mode": "default", "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_use_id": "t"}
    wrapper = CORE_SCRIPTS / "bash-store-write-guard.sh"
    import shlex

    def verdict(payload: bytes) -> str:  # shlex, not repr: a needle holds backslashes
        # A script file, not -c: the Windows command line drops backslashes from a needle before bash reads it.
        script = _scratch_dir("cheap-exit-verdict-") / "verdict.sh"
        script.write_bytes(f'source "{HELPER}"; if hook_bash_cannot_fire {" ".join(shlex.quote(n) for n in _bswg_needles())}; then echo LEFT; else echo STAY; fi\n'.encode())
        return subprocess.run([BASH, script.as_posix()], input=payload, capture_output=True).stdout.decode().split()[0]

    ok = json.dumps({**env, "cwd": NEUTRAL_CWD, "tool_input": {"command": "ls -la"}}).encode()
    assert verdict(ok) == "LEFT", "an ordinary call must leave"
    bad = json.dumps({**env, "tool_input": {"command": "echo hi\nrm -rf ."}}).encode()
    assert verdict(bad) == "STAY", "a newline-led rm must stay"
    assert _fires(_run([BASH, wrapper.as_posix()], bad))
