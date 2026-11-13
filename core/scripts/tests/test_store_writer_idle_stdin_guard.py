"""The 11 store-writers must REFUSE an open-but-idle stdin, not wedge on it.

g-115-4765 (guard-2229, guard-3393 door (b)). Eleven wrappers slurped their record
with a bare `BODY="$(cat)"`. `cat` waits for EOF and a non-tty stdin does not
promise one: a backgrounded task inherits an open descriptor nobody writes to, and
the call then blocks for the full tool timeout (a background task has none:
measured ~4 h) with no output, no usage line and no partial write. That silence
reads like a wedged daemon, so the caller waits, retries, or files an infra blocker.

The fix is one shared bounded reader, core/scripts/_stdin_body.sh, whose probe waits at
most 2 s for the FIRST CHARACTER. It began as the first-line probe g-115-2291 proved in
pipeline-move.sh; g-115-12943 cut it to one character, because -t bounds a whole read
and a long first line still arriving at the bound came back cut. An idle stdin exits 2
with a usage error; every input that terminates is read byte-for-byte as before.

Door (a), the FLAG door, is covered by test_store_append_flag_refusal.py for six of
the eleven; this file adds it for the two that had no argument loop at all
(evolution-log-append.sh, meta-log-append.sh), because `--help` on exactly those two
is what wedged three agents on three dates.

WHAT EACH TEST ANSWERS
  * the helper reads exactly what `$(cat)` reads (13 input shapes) and refuses idle
  * each of the 11 wrappers calls the helper, before the daemon runtime is sourced
  * each of the 11 refuses a never-EOF stdin with rc == 2 (pinned: the daemon path
    also exits non-zero on transport failure, so `rc != 0` would stay green with the
    guard reverted)
  * a normally-piped body still reaches the daemon call UNCHANGED (hermetic: the
    runtime is stubbed, so no test here can write a record to a live store)
  * a line still arriving at the 2 s bound is read whole, by the helper and by the
    four wrappers that keep their own copy of the probe (g-115-12943)
  * the next *-add.sh / *-append.sh cannot ship with a bare slurp (the sink-side
    census: the call-site pin above only catches a guard being REMOVED, never one
    that was never added)

DISCRIMINATION (guard-1943, rb-5828): asserting current behaviour cannot separate a
working guard from a vacuous test. The two `test_reverting_*` tests re-introduce the
historical defect into a temp copy and assert the wedge returns, so this file is
proven to redden rather than assumed to.
"""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
HELPER = SCRIPTS / "_stdin_body.sh"

# Resolve bash via the shared helper (). A bare "bash" argv[0] resolves to
# System32 WSL on win32 and can hang forever (guard-580), a poor failure mode for a
# suite about processes that hang.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402

# writer -> the argv that gets it past its own pre-stdin argument parsing.
WRITERS = {
    "aspirations-add.sh": [],
    "experience-add.sh": [],
    "guardrails-add.sh": [],
    "journal-add.sh": [],
    "pattern-signatures-add.sh": [],
    "pipeline-add.sh": [],
    "reasoning-bank-add.sh": [],
    "spark-questions-add.sh": [],
    "evolution-log-append.sh": [],
    "meta-log-append.sh": [],
    "wm-append.sh": ["spark_capture"],
}

# What a bare slurp statement looks like, and the historical defect itself.
BARE_SLURP = re.compile(r'^\s*[A-Za-z_][A-Za-z_0-9]*="?\$\(cat\)"?\s*$', re.M)
HELPER_CALL = re.compile(
    r'source "\$CORE_ROOT/scripts/_stdin_body\.sh"\nstdin_body_read "[^"]+"[^\n]*\nBODY="\$STDIN_BODY"'
)

# *-add.sh / *-append.sh wrappers that may legitimately keep a bare slurp, with the
# reason. EMPTY today; an entry here is a decision, not a convenience.
EXEMPT: dict = {}


def _env():
    """Scrub identity/role variables so no wrapper takes a worker or agent-scoped
    branch, and pin the local backend so nothing here can reach a live store."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MIND_", "BODY_"))}
    env["STORAGE_BACKEND"] = "local"
    return env


def _idle(argv, timeout, capture=True, cwd=None):
    """Run argv with stdin held OPEN by a descriptor nobody ever writes to.

    This is the door-(b) condition. It cannot be simulated with DEVNULL (immediate
    EOF) or a closed pipe: the parent keeps the write end open for the whole call, so
    a bare `cat` in the child can never terminate.

    A REGRESSION MUST FAIL THIS SUITE WITHOUT LEAKING PROCESSES. subprocess.run() kills
    only the direct child on timeout. Measured on POSIX (2026-10-19, g-115-4765): it
    raises TimeoutExpired on time, but the `cat` that `$(cat)` forked survives, still
    blocked on the inherited pipe, until the descriptors close. On Windows the post-kill
    reap itself blocks on that descendant (g-115-6226, g-115-6730). So the child gets its
    own session and the whole group is killed, then TimeoutExpired is re-raised.

    capture=False discards stdout/stderr, for callers that only assert TimeoutExpired.
    On Windows a surviving Git-Bash descendant holds the pipe even after the kill
    (measured g-115-6226), so those callers MUST pass capture=False there.
    """
    r_fd, w_fd = os.pipe()
    sink = ({"stdout": subprocess.PIPE, "stderr": subprocess.PIPE} if capture
            else {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL})
    group = {"start_new_session": True} if os.name == "posix" else {}
    proc = subprocess.Popen(argv, cwd=str(cwd or SCRIPTS.parents[1]), stdin=r_fd,
                            env=_env(), **sink, **group)
    try:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
            try:
                proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            raise
        return subprocess.CompletedProcess(argv, proc.returncode, out, err)
    finally:
        os.close(r_fd)
        os.close(w_fd)


def _run_with_idle_stdin(script, args, timeout, capture=True, cwd=None):
    return _idle([BASH, Path(script).as_posix()] + [str(a) for a in args],
                 timeout, capture=capture, cwd=cwd)


def _run_with_idle_stdin_cmd(cmd, timeout):
    """`bash -c <cmd>` with the helper's path as $1 and an idle stdin."""
    return _idle([BASH, "-c", cmd, "_", HELPER.as_posix()], timeout)


def _helper_body(data: bytes) -> bytes:
    """What stdin_body_read yields for `data` piped in."""
    r = subprocess.run(
        [BASH, "-c", 'source "$1"; stdin_body_read probe.sh; printf "%s" "$STDIN_BODY"',
         "_", HELPER.as_posix()],
        input=data, capture_output=True, timeout=60, env=_env(),
    )
    assert r.returncode == 0, f"helper failed on {len(data)} bytes: {r.stderr!r}"
    return r.stdout


def _cat_body(data: bytes) -> bytes:
    """What the code this guard replaced, BODY="$(cat)", yields for `data`."""
    r = subprocess.run(
        [BASH, "-c", 'printf "%s" "$(cat)"'],
        input=data, capture_output=True, timeout=60, env=_env(),
    )
    assert r.returncode == 0
    return r.stdout


# --- the shared helper ---------------------------------------------------------

SHAPES = {
    "one-line-newline": b'{"a":1}\n',
    "one-line-no-newline": b'{"a":1}',
    "multi-line": b'{\n  "a": 1,\n  "b": [1,2]\n}\n',
    "leading-blank-line": b'\n{"a":1}\n',
    "blank-runs": b"a\n\n\nb\n\n\n",
    "empty": b"",
    "only-newline": b"\n",
    "utf8": '{"t":"h\u00e9llo \u2014 \u2713"}\n'.encode("utf-8"),
    "crlf": b"a\r\nb\r\n",
    "backslashes-and-spaces": b"  a\\n  \n   b\t \n",
    "1MB-single-line": b"x" * 1_000_000,
    "1MB-single-line-newline": b"x" * 1_000_000 + b"\n",
    "2MB-multi-line": (b"y" * 79 + b"\n") * 26_000,
    "6MB-single-line": b'{"a":"' + b"x" * 6_000_000 + b'"}\n',
    "6MB-multi-line": b"[\n" + (b'  "' + b"y" * 74 + b'",\n') * 75_000 + b'  "z"\n]\n',
}


@pytest.mark.parametrize("name", sorted(SHAPES))
def test_helper_reads_exactly_what_cat_reads(name):
    """The guard must be invisible to every caller whose input terminates: same bytes,
    same trailing-newline stripping. Any difference is a regression in a hot path."""
    data = SHAPES[name]
    assert _helper_body(data) == _cat_body(data), f"helper and $(cat) disagree on {name!r}"


def test_helper_reads_a_redirected_file_exactly_what_cat_reads(tmp_path):
    """A file is seekable, so bash reads it differently from a pipe."""
    data = b'{"a":"' + b"x" * 1_000_000 + b'"}\n'
    f = tmp_path / "record.json"
    f.write_bytes(data)
    r = subprocess.run(
        [BASH, "-c", 'source "$1"; stdin_body_read probe.sh < "$2"; printf "%s" "$STDIN_BODY"',
         "_", HELPER.as_posix(), f.as_posix()],
        capture_output=True, timeout=60, env=_env(),
    )
    assert (r.returncode, r.stdout) == (0, _cat_body(data)), r.stderr


def _paced(argv, *steps, cwd=None, env=None):
    """argv on a pipe its producer writes to in (pause_s, bytes) steps, then closes.
    A pause is what a loaded box does to a long line, without needing a long line or a load.

    The clock starts when the reader writes R to stderr just before its bounded read, not
    at spawn (guard-3063). On a loaded box bash can take a second to get there (1.09 s for
    a whole helper call at 100% CPU, 2026-11-07), and a pause timed from spawn then falls
    inside the bound: the refusal test goes red on working code, and the read-whole test
    stays green on the broken probe."""
    p = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, env=env or _env())
    os.read(p.stderr.fileno(), 1)   # the R, or b"" when the reader died before it
    for pause, data in steps:
        time.sleep(pause)
        try:
            p.stdin.write(data)
            p.stdin.flush()
        except OSError:
            break   # the reader refused and left
    out, err = p.communicate(timeout=60)
    return p.returncode, out, err


def _paced_helper(*steps):
    """stdin_body_read under _paced."""
    return _paced([BASH, "-c",
                   'source "$1"; printf R >&2; stdin_body_read probe.sh; printf "%s" "$STDIN_BODY"',
                   "_", HELPER.as_posix()], *steps)


def test_a_first_line_still_arriving_at_the_bound_is_read_whole():
    """: -t bounds a whole read, so a first-line probe came back partial here and
    the join put a newline inside the record. Only idleness before the FIRST byte is refused."""
    rc, out, err = _paced_helper((0, b'{"a":"' + b"x" * 1000), (2.6, b"y" * 1000 + b'"}\n'))
    assert rc == 0, err
    assert out == b'{"a":"' + b"x" * 1000 + b"y" * 1000 + b'"}'


def test_a_first_byte_later_than_the_bound_is_still_refused():
    """The slow-first-line case: no byte inside the bound is the idle case, whatever follows."""
    rc, out, err = _paced_helper((3.0, b'{"a":1}\n'))
    assert (rc, out) == (2, b""), err
    assert b"stdin open but idle after 2s" in err


def test_helper_refuses_an_idle_stdin_with_exit_2():
    t0 = time.monotonic()
    r = _run_with_idle_stdin_cmd('source "$1"; stdin_body_read probe.sh "<slot>"; echo REACHED', timeout=25)
    elapsed = time.monotonic() - t0
    assert r.returncode == 2, f"idle stdin must exit 2, got {r.returncode}: {r.stderr!r}"
    assert b"REACHED" not in r.stdout, "execution continued past the refusal"
    err = r.stderr.decode("utf-8", "replace")
    assert "stdin open but idle after 2s" in err
    assert "backgrounded-task guard" in err
    assert "core/scripts/probe.sh <slot>" in err, f"the args hint is missing: {err!r}"
    # redirect FROM a file, never /dev/null (guard-7387): /dev/null would be an empty body.
    assert "< record.json" in err
    assert 1.5 <= elapsed < 20, f"bound is 2s; refusal took {elapsed:.1f}s"


def test_helper_treats_immediate_eof_as_empty_not_idle():
    """</dev/null EOFs at once. That is NOT the wedge, and the callers' own
    empty-body handling (the daemon's invalid_body) must stay what it was."""
    r = subprocess.run(
        [BASH, "-c", 'source "$1"; stdin_body_read probe.sh; printf "len=%s" "${#STDIN_BODY}"',
         "_", HELPER.as_posix()],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=20, env=_env(),
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout == b"len=0"
    assert b"idle" not in r.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="needs a pty")
def test_helper_skips_the_read_on_a_terminal():
    """[ -t 0 ] only skips the interactive case; it is NOT the guard. A terminal
    stdin must neither block nor refuse."""
    import pty

    master, slave = pty.openpty()
    try:
        r = subprocess.run(
            [BASH, "-c", 'source "$1"; stdin_body_read probe.sh; printf "len=%s" "${#STDIN_BODY}"',
             "_", HELPER.as_posix()],
            stdin=slave, capture_output=True, timeout=20, env=_env(),
        )
    finally:
        os.close(master)
        os.close(slave)
    assert r.returncode == 0 and r.stdout == b"len=0", (r.returncode, r.stdout, r.stderr)


def test_helper_keeps_the_proven_shape():
    """Outcome 2 of : the guard is a bounded read, NOT a newly invented isatty
    check (guard-664 forbids a bare isatty guard), and g-115-12943: of ONE character."""
    txt = HELPER.read_text(encoding="utf-8")
    assert re.search(r"^\s+IFS= read -r -N1 -t 2 first_char \|\| rc_read=\$\?", txt, re.M)
    assert re.search(r"^\s+exit 2$", txt, re.M), "the refusal must exit 2 (pinned by every caller's test)"
    code = "\n".join(l for l in txt.splitlines() if not l.lstrip().startswith("#"))
    assert "isatty" not in code, "an isatty-based guard crept into the helper"


# --- the 11 wrappers ---------------------------------------------------------

@pytest.mark.parametrize("script", sorted(WRITERS))
def test_wrapper_calls_the_helper_before_the_runtime(script):
    """Statement-anchored, not prose-anchored: the scripts' own comments quote the old
    slurp, so a bare find() would match the explanation instead of the code."""
    txt = (SCRIPTS / script).read_text(encoding="utf-8")
    assert HELPER_CALL.search(txt), f"{script}: helper source + call + assignment block missing"
    assert not BARE_SLURP.search(txt), f"{script}: a bare stdin slurp statement is still present"
    name = f'stdin_body_read "{script}"'
    call = txt.find(name)
    runtime = re.search(r'^source "\$CORE_ROOT/scripts/_runtime\.sh"$', txt, re.M)
    assert call != -1, f"{script}: stdin_body_read is not called with its own name"
    assert runtime is not None
    assert call < runtime.start(), f"{script}: the bounded read comes AFTER the runtime source"


@pytest.mark.parametrize("script", sorted(WRITERS))
def test_wrapper_refuses_idle_stdin_instead_of_blocking(script):
    t0 = time.monotonic()
    r = _run_with_idle_stdin(SCRIPTS / script, WRITERS[script], timeout=25)
    elapsed = time.monotonic() - t0
    err = r.stderr.decode("utf-8", "replace")
    assert r.returncode == 2, f"{script}: expected exit 2, got {r.returncode}: {err!r}"
    assert "stdin open but idle after 2s" in err, f"{script}: {err!r}"
    assert script in err, f"{script}: the diagnostic does not name the script: {err!r}"
    assert elapsed < 20, f"{script}: refusal took {elapsed:.1f}s against a 2s bound"


def test_wm_append_diagnostic_names_the_slot_argument():
    r = _run_with_idle_stdin(SCRIPTS / "wm-append.sh", ["spark_capture"], timeout=25)
    assert "core/scripts/wm-append.sh <slot>" in r.stderr.decode("utf-8", "replace")


@pytest.mark.parametrize("script", ["evolution-log-append.sh", "meta-log-append.sh"])
def test_argless_writers_close_the_flag_door(script):
    """These two had no argument loop at all, so `--help` fell into the stdin read.
    Under an IDLE stdin the answer must come from the argument loop, before any read:
    the bounded read's own diagnostic ("idle") must be absent from both refusals."""
    helped = _run_with_idle_stdin(SCRIPTS / script, ["--help"], timeout=25)
    assert helped.returncode == 0, f"--help exited {helped.returncode}"
    assert b"Usage:" in helped.stderr
    assert b"idle" not in helped.stderr, "--help reached the stdin read"
    bad = _run_with_idle_stdin(SCRIPTS / script, ["--bogus-flag"], timeout=25)
    assert bad.returncode == 2
    err = bad.stderr.decode("utf-8", "replace")
    assert "'--bogus-flag' is not a CLI flag for this script" in err
    assert "idle" not in err, "an unknown flag reached the stdin read"


# --- a normally piped body still arrives, unchanged ----------------------------

STUB_RUNTIME = """\
# Stub of core/scripts/_runtime.sh for the idle-stdin guard tests. It records the
# body a wrapper hands to the daemon call and never touches a daemon, so no test in
# this file can write a record to a live store.
rt_call() {
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --body-string) printf '%s' "$2" > "$STUB_BODY_OUT"; shift 2;;
            *) shift;;
        esac
    done
    printf '%s' '{"ok":true}'
    return 0
}
rt_python_launcher() { printf '%s' "$STUB_PY"; }
rt_try_autospawn() { return 1; }
rt_no_daemon_error() { echo "stub: no daemon" >&2; return 1; }
rt_url_encode() { printf '%s' "$1"; }
"""

PIPED_BODIES = {
    "multi-line-json": b'{\n  "title": "probe",\n  "note": "line two",\n  "n": 3\n}\n',
    "single-line-no-newline": b'{"title":"probe","n":3}',
}

# : evolution-log-append.sh repairs an event whose date is absent or a placeholder, so a body without
# one is changed BY DESIGN and would measure that repair, not the guard. These writers get a real date: a
# complete event must still reach the daemon call byte for byte.
DATED_WRITERS = {"evolution-log-append.sh"}


def _stub_tree(tmp_path, script):
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in (script, "_stdin_body.sh", "_argv_strict.sh"):
        shutil.copy(SCRIPTS / name, scripts / name)
    (scripts / "_runtime.sh").write_text(STUB_RUNTIME, encoding="utf-8")
    return scripts / script


@pytest.mark.parametrize("shape", sorted(PIPED_BODIES))
@pytest.mark.parametrize("script", sorted(WRITERS))
def test_piped_body_reaches_the_daemon_call_unchanged(tmp_path, script, shape):
    """REGRESSION: the guard must not break the normal caller. The body that arrives at
    the daemon call must equal what BODY="$(cat)" would have delivered."""
    victim = _stub_tree(tmp_path, script)
    out = tmp_path / "body.out"
    env_extra = {"STUB_BODY_OUT": out.as_posix(), "STUB_PY": sys.executable}
    data = PIPED_BODIES[shape]
    if script in DATED_WRITERS:
        data = data.replace(b'"title"', b'"date": "2026-01-02", "title"', 1)
    r = subprocess.run(
        [BASH, victim.as_posix()] + WRITERS[script],
        input=data, capture_output=True, timeout=30, cwd=str(tmp_path),
        env={**_env(), **env_extra},
    )
    err = r.stderr.decode("utf-8", "replace")
    assert "stdin open but idle" not in err, f"a normally piped body tripped the guard: {err!r}"
    assert out.exists(), f"{script}: the daemon call was never reached (rc={r.returncode}): {err!r}"
    assert out.read_bytes() == _cat_body(data), f"{script}: the body was altered in transit"


# The four wrappers that keep their own copy of the probe, because an idle stdin means
# something different to each: board-post.sh refuses, pipeline-move.sh degrades to {},
# the other two go on with an empty payload. The argv gets each past its own arg checks.
INLINE_PROBES = {
    "aspirations-complete-intent.sh": ["asp-999"],
    "board-post.sh": ["--channel", "probe"],
    "pipeline-move.sh": ["2026-01-01_probe", "active"],
    "tree-update.sh": ["--add-child", "probe-parent"],
}
PROBE_LINE = re.compile(r"^([ \t]*)(IFS= read -r (?:-N1 )?-t 2 )", re.M)


@pytest.mark.parametrize("script", sorted(INLINE_PROBES))
def test_an_inline_probe_reads_a_line_still_arriving_at_the_bound_whole(tmp_path, script):
    """ in the four copies of the probe that do not use the helper. The pause
    falls inside a JSON string, where the first-line probe's join put a raw newline."""
    victim = _stub_tree(tmp_path, script)
    # The R that starts _paced's clock, written just before the bounded read.
    txt, n = PROBE_LINE.subn(r"\1printf R >&2\n\1\2", victim.read_text(encoding="utf-8"))
    assert n == 1, f"{script}: expected one bounded stdin read, found {n}"
    victim.write_text(txt, encoding="utf-8", newline="")
    out = tmp_path / "body.out"
    head, tail = b'{"key":"probe","summary":"' + b"x" * 1000, b"y" * 1000 + b'"}\n'
    rc, _, err = _paced([BASH, victim.as_posix()] + INLINE_PROBES[script],
                        (0, head), (2.6, tail), cwd=str(tmp_path),
                        env={**_env(), "STUB_BODY_OUT": out.as_posix(), "STUB_PY": sys.executable})
    assert out.exists(), f"{script}: the daemon call was never reached (rc={rc}): {err!r}"
    if script == "tree-update.sh":   # its payload travels as the body's "child" object
        assert json.loads(out.read_bytes())["child"] == json.loads(head + tail)
    else:
        assert out.read_bytes() == _cat_body(head + tail), f"{script}: the body was altered in transit"


# --- the sink-side census ------------------------------------------------------

def test_the_census_regex_matches_the_historical_defect():
    """Positive control: an empty offenders list below proves nothing unless the
    predicate can fire. It must match the exact line that shipped."""
    assert BARE_SLURP.search('# comment\nBODY="$(cat)"\nsource x\n')
    assert BARE_SLURP.search('    PAYLOAD=$(cat)\n')
    assert not BARE_SLURP.search('STDIN_BODY="$(printf \'%s\' "$first_char"; cat)"\n')


def test_no_add_or_append_wrapper_slurps_stdin_unbounded():
    """The call-site pin above catches a guard being REMOVED. It cannot catch a
    wrapper that never had one, and that omission is how these eleven stayed open.
    So enumerate from the other direction: every core/scripts/*-add.sh and
    *-append.sh, by name, must be free of a bare slurp statement.

    SCOPE, stated plainly: this family only. A wrapper outside the *-add.sh /
    *-append.sh names (the census found ~18 more, hook-wired and updaters) is not
    covered here; guard-3393 says a hook-wired script needs its own decision about a
    2s probe on the hook path."""
    family = sorted(SCRIPTS.glob("*-add.sh")) + sorted(SCRIPTS.glob("*-append.sh"))
    names = {p.name for p in family}
    assert set(WRITERS) <= names, f"the census glob lost a writer: {set(WRITERS) - names}"
    offenders = [
        p.name for p in family
        if p.name not in EXEMPT and BARE_SLURP.search(p.read_text(encoding="utf-8"))
    ]
    assert not offenders, (
        f"{offenders} slurp stdin with a bare $(cat): source _stdin_body.sh and call "
        "stdin_body_read (g-115-4765), or add the name to EXEMPT with the reason"
    )


# What the next copy of the first-line probe looks like: a timed read with no -N.
FIRST_LINE_PROBE = re.compile(r"^\s*(?:IFS= )?read\b(?![^\n]*\s-N\s*\d)[^\n|;]*\s-t\s", re.M)


def test_the_first_line_probe_census_can_fire():
    """Positive control: the empty offenders list below proves nothing otherwise."""
    assert FIRST_LINE_PROBE.search('    IFS= read -r -t 2 first_chunk || rc_read=$?\n')
    assert FIRST_LINE_PROBE.search('read -t 5 line\n')
    assert not FIRST_LINE_PROBE.search('    IFS= read -r -N1 -t 2 first_char || rc_read=$?\n')


def test_no_script_bounds_its_stdin_by_the_first_line():
    """ was five copies of one probe. guard-7818 asks that none is added."""
    offenders = [p.name for p in sorted(SCRIPTS.glob("*.sh"))
                 if FIRST_LINE_PROBE.search(p.read_text(encoding="utf-8", errors="replace"))]
    assert not offenders, f"{offenders}: a timed read of a line cuts a long one (g-115-12943)"


# --- discrimination proofs -----------------------------------------------------

def _revert_tree(tmp_path, script, helper_text=None):
    """A temp copy of one wrapper + its helpers with the runtime left real (the
    wedge happens BEFORE the runtime is sourced, so the real one is never reached)."""
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("_argv_strict.sh", "_runtime.sh"):
        if (SCRIPTS / name).exists():
            shutil.copy(SCRIPTS / name, scripts / name)
    if helper_text is None:
        shutil.copy(HELPER, scripts / "_stdin_body.sh")
    else:
        (scripts / "_stdin_body.sh").write_text(helper_text, encoding="utf-8")
    shutil.copy(SCRIPTS / script, scripts / script)
    return scripts / script


def test_reverting_a_wrapper_to_the_bare_slurp_reddens(tmp_path):
    """Re-introduce `BODY="$(cat)"` in one wrapper; an idle stdin must wedge again."""
    script = "journal-add.sh"
    txt = (SCRIPTS / script).read_text(encoding="utf-8")
    reverted = HELPER_CALL.sub('BODY="$(cat)"', txt)
    assert reverted != txt, "failed to excise the helper call: the regex no longer matches the source"
    victim = _revert_tree(tmp_path, script)
    victim.write_text(reverted, encoding="utf-8")
    # capture=False is load-bearing, not tidiness (see _run_with_idle_stdin).
    with pytest.raises(subprocess.TimeoutExpired):
        _run_with_idle_stdin(victim, WRITERS[script], timeout=8, capture=False, cwd=tmp_path)


def test_reverting_the_helper_reddens_every_wrapper_that_uses_it(tmp_path):
    """Re-introduce the bare slurp INSIDE the helper; a wrapper that still calls it
    must wedge. If the guarded wrapper and this one behave the same under an idle
    descriptor, every refusal assertion above is vacuous."""
    txt = HELPER.read_text(encoding="utf-8")
    reverted = re.sub(
        r"stdin_body_read\(\) \{.*?\n\}\n",
        'stdin_body_read() {\n    STDIN_BODY="$(cat)"\n}\n',
        txt,
        flags=re.S,
    )
    assert reverted != txt
    assert not re.search(r"^\s+IFS= read -r -N1 -t 2", reverted, re.M), "the bounded read survived the revert"
    victim = _revert_tree(tmp_path, "reasoning-bank-add.sh", helper_text=reverted)
    with pytest.raises(subprocess.TimeoutExpired):
        _run_with_idle_stdin(victim, [], timeout=8, capture=False, cwd=tmp_path)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
