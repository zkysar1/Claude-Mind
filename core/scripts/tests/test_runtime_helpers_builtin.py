"""_runtime.sh's per-call helpers read with builtins, and rt_curl's reply split is a slice.

Every daemon wrapper call runs rt_port (twice), rt_on_disk_sha and _rt_api_token (twice).
They used tr, cat and a sed|head|sed|tr pipeline: about ten process spawns per call, about
1 s on a loaded Windows box. _rt_curl_capture split each reply with glob patterns that scan
the whole reply, about 3 s for a 4.5 MB body. The helpers now use $(<file), read and
parameter expansion, and a reply that ends in the marker plus a 3-digit status is split by
slicing. The token and the port also reach the daemon-call sites without a $( ) fork
(_rt_token_into, _rt_port_into); rt_base_url and rt_on_disk_sha keep theirs, because other
tests stub them as functions. Pinned here, by sourcing the real _runtime.sh:

  * each helper prints exactly what the spawning version printed, over a table of inputs;
    the old token pipeline is kept below as the reference, and a generated corpus of
    .env.local files is run through both. One deliberate difference: a CRLF line ending
    comes off before the quotes. The Windows sed did that; a Linux sed kept the CR and so
    left the closing quote on a quoted CRLF value. The corpus compares each file against
    the old pipeline on its LF form, so that rule holds on both platforms;
  * _rt_token_into and _rt_port_into set the caller's variable to what the printing
    helper prints; the token is read from the file on every call, as before; a traced
    shell prints none of the file's other lines, and the caller's BASH_REMATCH survives;
  * rt_call reaches neither printing helper, in the request or the health check;
  * none of the helpers reaches tr, cat, sed or head (shadowed by functions that fail);
  * the staleness check still arms the daemon restart from rt_on_disk_sha's real read of
    .git, and only when the daemon reports another sha;
  * _rt_curl_capture leaves the same _RT_BODY, _RT_STATUS and return code as the glob
    split, for bodies with trailing newlines, multi-byte and invalid UTF-8, an embedded
    marker, every status class, a reply cut short before the marker, and curl failures
    that still printed a whole-looking reply.
"""
from __future__ import annotations

import os
import random
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
RUNTIME_SH = REPO / "core" / "scripts" / "_runtime.sh"
sys.path.insert(0, str(REPO / "core" / "scripts"))

from _runtime_bash import BASH  # noqa: E402  guard-580: never a bare "bash" argv[0]

MARKER = b"\n\x1f__RT_STATUS__:"

# Every helper under test must reach none of these.
_NO_SPAWN = "".join(
    f'{c}() {{ echo "SPAWNED {c}" >> "$SPAWN_LOG"; return 97; }}\n'
    for c in ("tr", "cat", "sed", "head")
)

# The token pipeline as it was, the reference the new read loop must match. Takes the
# file to read, so the corpus can hand it each file's LF form.
_OLD_TOKEN = r"""
old_token() {
    sed -n 's/^[[:space:]]*MIND_API_TOKEN[[:space:]]*=[[:space:]]*//p' \
        "$1" 2>/dev/null | head -1 \
        | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'\$//" \
        | tr -d '\r'
}
"""


def _bash_path(p) -> str:
    s = str(p).replace("\\", "/")
    if len(s) > 1 and s[1] == ":":
        s = "/" + s[0].lower() + s[2:]
    return s


def _run(tmp_path, body: str, env_extra=None, timeout=120) -> subprocess.CompletedProcess:
    script = tmp_path / "harness.sh"
    # PROJECT_ROOT twice: set before the source so _runtime.sh skips _paths.sh, and
    # again after, because sourcing resolves its own PROJECT_ROOT and the helpers
    # read it at call time.
    root = _bash_path(tmp_path / "root")
    script.write_text(
        "set -uo pipefail\n"
        f'export PROJECT_ROOT="{root}"\n'
        f'export RT_DIR="{_bash_path(tmp_path / "rt")}"\n'
        f'source "{_bash_path(RUNTIME_SH)}"\n'
        f'PROJECT_ROOT="{root}"\n'
        f'SPAWN_LOG="{_bash_path(tmp_path / "spawns")}"\n'
        + body,
        encoding="utf-8", newline="\n")
    env = dict(os.environ)
    env.pop("MIND_API_TOKEN", None)
    # Per-shell once-markers a parent wrapper exports: one in the ambient env makes
    # rt_check_staleness return before its health curl (as test_core_scripts_token_not_in_curl_argv.py pops them).
    for name in ("RT_STALENESS_WARNED", "RT_STALENESS_RESTART_PENDING", "RT_STALENESS_RESTARTED"):
        env.pop(name, None)
    env.update(env_extra or {})
    return subprocess.run([BASH, _bash_path(script)], capture_output=True, timeout=timeout,
                          stdin=subprocess.DEVNULL, env=env, cwd=str(tmp_path))


def _spawns(tmp_path) -> str:
    p = tmp_path / "spawns"
    return p.read_text(encoding="utf-8") if p.exists() else ""


# ── rt_port ──────────────────────────────────────────────────────────────────

PORT_CASES = [
    ("plain", b"61718", "61718"),
    ("newline", b"61718\n", "61718"),
    ("crlf", b"61718\r\n", "61718"),
    ("padded", b"  617 18\t\r\n\n", "61718"),
    ("empty", b"", ""),
]


@pytest.mark.parametrize("desc,content,expected", PORT_CASES, ids=[c[0] for c in PORT_CASES])
def test_rt_port_strips_all_whitespace_without_a_spawn(tmp_path, desc, content, expected):
    (tmp_path / "port").write_bytes(content)
    r = _run(tmp_path, f'RT_PORT_FILE="{_bash_path(tmp_path / "port")}"\n' + _NO_SPAWN
             + 'out=$(rt_port); rc=$?; printf "RC=%s\\nOUT=[%s]\\n" "$rc" "$out"\n')
    assert r.stdout.decode() == f"RC=0\nOUT=[{expected}]\n", r.stderr.decode()
    assert _spawns(tmp_path) == ""


def test_rt_port_without_a_port_file_prints_nothing(tmp_path):
    r = _run(tmp_path, f'RT_PORT_FILE="{_bash_path(tmp_path / "absent")}"\n' + _NO_SPAWN
             + 'out=$(rt_port); rc=$?; printf "RC=%s\\nOUT=[%s]\\n" "$rc" "$out"\n')
    assert r.stdout.decode() == "RC=0\nOUT=[]\n"


@pytest.mark.parametrize("desc,content,expected", PORT_CASES + [("absent", None, "")],
                         ids=[c[0] for c in PORT_CASES] + ["absent"])
def test_port_into_sets_the_callers_variable_to_what_rt_port_prints(tmp_path, desc, content,
                                                                    expected):
    """Called without $( ), so the value can only reach the caller if it was set in the
    caller's own shell; rt_base_url builds on it."""
    if content is not None:
        (tmp_path / "port").write_bytes(content)
    url = f"http://127.0.0.1:{expected}" if expected else ""
    r = _run(tmp_path, f'RT_PORT_FILE="{_bash_path(tmp_path / "port")}"\n' + _NO_SPAWN
             + 'v=stale; _rt_port_into v; rc=$?\n'
             'printf "RC=%s\\nV=[%s]\\nPRINTED=[%s]\\nURL=[%s]\\n" "$rc" "$v" "$(rt_port)" "$(rt_base_url)"\n')
    assert r.stdout.decode() == f"RC=0\nV=[{expected}]\nPRINTED=[{expected}]\nURL=[{url}]\n", \
        r.stderr.decode()
    assert _spawns(tmp_path) == ""


# ── rt_on_disk_sha ───────────────────────────────────────────────────────────

def _git_tree(root: Path, shape: str) -> str:
    """Build root/.git in one shape; return the sha rt_on_disk_sha must print."""
    sha = "0123456789abcdef0123456789abcdef01234567"
    g = root / ".git"
    if shape == "loose-ref":
        (g / "refs" / "heads").mkdir(parents=True)
        (g / "HEAD").write_bytes(b"ref: refs/heads/main\n")
        (g / "refs" / "heads" / "main").write_bytes(sha.encode() + b"\n")
        return sha
    if shape == "loose-ref-crlf":
        (g / "refs" / "heads").mkdir(parents=True)
        (g / "HEAD").write_bytes(b"ref: refs/heads/main\n")
        (g / "refs" / "heads" / "main").write_bytes(sha.encode() + b"\r\n")
        return sha
    if shape == "loose-ref-padded":  # tr -d '[:space:]' removed every blank, not only the end
        (g / "refs" / "heads").mkdir(parents=True)
        (g / "HEAD").write_bytes(b"ref: refs/heads/main\n")
        (g / "refs" / "heads" / "main").write_bytes(b" " + sha.encode() + b" \t\n")
        return sha
    if shape == "detached":
        g.mkdir(parents=True)
        (g / "HEAD").write_bytes(sha.encode() + b"\n")
        return sha
    if shape == "detached-padded":
        g.mkdir(parents=True)
        (g / "HEAD").write_bytes(b"\t" + sha.encode() + b" \n")
        return sha
    if shape == "packed-only":
        g.mkdir(parents=True)
        (g / "HEAD").write_bytes(b"ref: refs/heads/main\n")
        (g / "packed-refs").write_bytes(sha.encode() + b" refs/heads/main\n")
        return ""
    if shape == "worktree-gitfile":
        common = root / "common.git"
        wt = common / "worktrees" / "wt1"
        (common / "refs" / "heads").mkdir(parents=True)
        wt.mkdir(parents=True)
        (common / "refs" / "heads" / "feature").write_bytes(sha.encode() + b"\n")
        (wt / "HEAD").write_bytes(b"ref: refs/heads/feature\n")
        (wt / "commondir").write_bytes(b"../..\n")
        root.mkdir(parents=True, exist_ok=True)
        g.write_bytes(b"gitdir: " + _bash_path(wt).encode() + b"\n")
        return sha
    if shape == "gitfile-garbage":
        root.mkdir(parents=True, exist_ok=True)
        g.write_bytes(b"not a gitdir line\n")
        return ""
    if shape == "no-git":
        root.mkdir(parents=True, exist_ok=True)
        return ""
    if shape == "no-head":
        g.mkdir(parents=True)
        return ""
    raise ValueError(shape)


SHA_SHAPES = ["loose-ref", "loose-ref-crlf", "loose-ref-padded", "detached", "detached-padded",
              "packed-only", "worktree-gitfile", "gitfile-garbage", "no-git", "no-head"]


@pytest.mark.parametrize("shape", SHA_SHAPES)
def test_rt_on_disk_sha_reads_head_without_a_spawn(tmp_path, shape):
    expected = _git_tree(tmp_path / "root", shape)
    r = _run(tmp_path, _NO_SPAWN + 'out=$(rt_on_disk_sha); printf "OUT=[%s]\\n" "$out"\n')
    assert r.stdout.decode() == f"OUT=[{expected}]\n", r.stderr.decode()
    assert _spawns(tmp_path) == ""


@pytest.mark.parametrize("shape", ["packed-only", "gitfile-garbage", "no-git", "no-head"])
def test_rt_on_disk_sha_unknown_reads_as_not_fresh(tmp_path, shape):
    """Both callers turn an empty or failed read into 'cannot tell'."""
    _git_tree(tmp_path / "root", shape)
    r = _run(tmp_path, 'on_disk="$(rt_on_disk_sha)" || { echo FAILED; exit 0; }\n'
                       '[ -n "$on_disk" ] || echo EMPTY\n')
    assert r.stdout.decode().strip() in ("FAILED", "EMPTY")


@pytest.mark.parametrize("daemon_sha,armed", [("f" * 40, "1"), (None, "0")],
                         ids=["daemon-behind-head", "daemon-at-head"])
def test_staleness_check_compares_the_daemon_with_the_real_head(tmp_path, daemon_sha, armed):
    """The restart is armed from rt_on_disk_sha's own read of .git, not a stub: a daemon
    reporting another sha arms it, one reporting HEAD does not. The verdict cache is
    seeded so the code-change script is not run against a made-up sha."""
    head = _git_tree(tmp_path / "root", "loose-ref")
    running = daemon_sha or head
    rt = tmp_path / "rt"
    rt.mkdir()
    (rt / "staleness-verdict").write_text(f"{running} {head} changed\n", encoding="utf-8")
    r = _run(tmp_path,
             'rt_base_url() { echo "http://127.0.0.1:9"; }\n'
             '_rt_health_curl() { printf \'{"status":"ok","git_head_sha":"%s","pid":1}\' "$STUB_SHA"; }\n'
             'unset RT_STALENESS_WARNED RT_STALENESS_RESTART_PENDING\n'
             'rt_check_staleness\n'
             'echo "PENDING=${RT_STALENESS_RESTART_PENDING:-0}"\n',
             env_extra={"STUB_SHA": running})
    assert r.stdout.decode().strip().endswith(f"PENDING={armed}"), r.stdout.decode() + r.stderr.decode()


# ── _rt_api_token ────────────────────────────────────────────────────────────

TOKEN_CASES = [
    ("bare", b"MIND_API_TOKEN=tok-1\n", "tok-1"),
    ("double-quoted", b'MIND_API_TOKEN="tok-dq"\n', "tok-dq"),
    ("single-quoted", b"MIND_API_TOKEN='tok-sq'\n", "tok-sq"),
    # double quotes come off first, then single: so only the single pair goes here
    ("single-around-double", b"MIND_API_TOKEN='\"tok\"'\n", '"tok"'),
    ("spaces-and-tabs", b" \tMIND_API_TOKEN \t=  tok-sp\n", "tok-sp"),
    ("crlf", b"MIND_API_TOKEN=tok-crlf\r\n", "tok-crlf"),
    ("crlf-double-quoted", b'MIND_API_TOKEN="tok-q"\r\n', "tok-q"),
    ("crlf-single-quoted", b"MIND_API_TOKEN='tok-s'\r\n", "tok-s"),
    ("cr-inside-value", b"MIND_API_TOKEN=a\rb\n", "ab"),
    ("first-match-wins", b"MIND_API_TOKEN=first\nMIND_API_TOKEN=second\n", "first"),
    ("empty-first-match-wins", b"MIND_API_TOKEN=\nMIND_API_TOKEN=second\n", ""),
    ("no-final-newline", b"A=1\nMIND_API_TOKEN=last-line", "last-line"),
    ("inner-equals-and-quotes", b'MIND_API_TOKEN=a="b" c\n', 'a="b" c'),
    ("substring-key", b"XMIND_API_TOKEN=nope\n", ""),
    ("commented", b"# MIND_API_TOKEN=nope\n", ""),
    ("export-prefix", b"export MIND_API_TOKEN=nope\n", ""),
    ("other-keys", b"OTHER=1\nMORE=2\n", ""),
    ("empty-file", b"", ""),
]


@pytest.mark.parametrize("desc,content,expected", TOKEN_CASES, ids=[c[0] for c in TOKEN_CASES])
def test_api_token_reads_the_first_token_line_without_a_spawn(tmp_path, desc, content,
                                                               expected):
    (tmp_path / "root").mkdir()
    (tmp_path / "root" / ".env.local").write_bytes(content)
    r = _run(tmp_path, _NO_SPAWN + 'printf "OUT=[%s]\\n" "$(_rt_api_token)"\n')
    assert r.stdout.decode() == f"OUT=[{expected}]\n", r.stderr.decode()
    assert _spawns(tmp_path) == ""


def test_ambient_token_still_wins(tmp_path):
    (tmp_path / "root").mkdir()
    (tmp_path / "root" / ".env.local").write_bytes(b"MIND_API_TOKEN=from-file\n")
    r = _run(tmp_path, 'printf "OUT=[%s]\\n" "$(_rt_api_token)"\n'
             'v=; _rt_token_into v; printf "INTO=[%s]\\n" "$v"\n',
             env_extra={"MIND_API_TOKEN": "from-env"})
    assert r.stdout.decode() == "OUT=[from-env]\nINTO=[from-env]\n"


@pytest.mark.parametrize("desc,content,expected", TOKEN_CASES, ids=[c[0] for c in TOKEN_CASES])
def test_token_into_sets_what_the_printing_helper_prints(tmp_path, desc, content, expected):
    """The daemon-call sites use _rt_token_into in place of $(_rt_api_token): same value,
    no spawn, set in the caller's shell (called without $( ) here)."""
    (tmp_path / "root").mkdir()
    (tmp_path / "root" / ".env.local").write_bytes(content)
    r = _run(tmp_path, _NO_SPAWN + 'v=stale; _rt_token_into v\n'
             'printf "INTO=[%s]\\nOUT=[%s]\\n" "$v" "$(_rt_api_token)"\n')
    assert r.stdout.decode() == f"INTO=[{expected}]\nOUT=[{expected}]\n", r.stderr.decode()
    assert _spawns(tmp_path) == ""


def test_token_into_reads_the_file_on_every_call_and_honours_a_cache(tmp_path):
    """Each $(_rt_api_token) used to cache inside its own subshell, so every daemon call
    read .env.local. _rt_token_into keeps that: it neither sets the cache nor misses a
    token written between two calls. A token this shell did cache (via _rt_api_token)
    is still used, as the subshell would have inherited it."""
    root = tmp_path / "root"
    root.mkdir()
    (root / ".env.local").write_bytes(b"MIND_API_TOKEN=first\n")
    r = _run(tmp_path,
             '_rt_token_into a; echo "A=[$a] CACHED=[${_RT_ENV_TOKEN_RESOLVED:-no}]"\n'
             'printf "MIND_API_TOKEN=second\\n" > "$PROJECT_ROOT/.env.local"\n'
             '_rt_token_into b; echo "B=[$b]"\n'
             '_rt_api_token >/dev/null\n'
             'printf "MIND_API_TOKEN=third\\n" > "$PROJECT_ROOT/.env.local"\n'
             '_rt_token_into c; echo "C=[$c]"\n')
    assert r.stdout.decode() == "A=[first] CACHED=[no]\nB=[second]\nC=[second]\n", \
        r.stderr.decode()


def test_token_reads_leave_xtrace_and_bash_rematch_as_they_found_them(tmp_path):
    """A traced wrapper must not print the other lines of .env.local: the pipeline this
    replaced never put them in a variable. xtrace comes back on afterwards, and the
    caller's BASH_REMATCH is untouched."""
    root = tmp_path / "root"
    root.mkdir()
    (root / ".env.local").write_bytes(
        b"AWS_SECRET=leak-one\r\nOTHER=leak-two\nMIND_API_TOKEN='tok-x'\r\nLATER=leak-three\n")
    r = _run(tmp_path, '[[ keep =~ ke ]]\n'
             'set -x\n'
             't=$(_rt_api_token)\n'
             '_rt_token_into u\n'
             '_rt_api_token >/dev/null\n'
             'case $- in *x*) on=yes;; *) on=no;; esac\n'
             'set +x\n'
             'echo "T=[$t] U=[$u] XTRACE=$on REMATCH=[${BASH_REMATCH[0]}]"\n')
    out, err = r.stdout.decode(), r.stderr.decode()
    assert out == "T=[tok-x] U=[tok-x] XTRACE=yes REMATCH=[ke]\n", out + err
    assert "leak-" not in err, err


def _random_env_files(n: int, seed: int = 20261029):
    """(file bytes, the same file with LF endings). Values hold no CR of their own; each
    line ends in LF or CRLF, and the last one may have no ending at all."""
    rng = random.Random(seed)
    keys = ["MIND_API_TOKEN", "XMIND_API_TOKEN", "MIND_API_TOKENX", "#MIND_API_TOKEN", "OTHER"]
    pads = ["", " ", "\t", "  ", " \t "]
    vals = ["tok", '"tok"', "'tok'", '"tok', "tok'", "'\"tok\"'", "", "a b", "a=b", '"', "'",
            " tok ", '"tok" ', "=tok", '""', "''"]
    for _ in range(n):
        lines = [rng.choice(pads) + rng.choice(keys) + rng.choice(pads) + "="
                 + rng.choice(pads) + rng.choice(vals) for _ in range(rng.randint(0, 5))]
        ends = [rng.choice(["\n", "\r\n"]) for _ in lines]
        if lines and rng.random() < 0.3:
            ends[-1] = ""
        text = "".join(line + end for line, end in zip(lines, ends))
        lf = "".join(line + (end and "\n") for line, end in zip(lines, ends))
        yield text.encode(), lf.encode()


def test_api_token_equals_the_old_pipeline_on_a_generated_corpus(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    corpus = list(_random_env_files(100))
    d = tmp_path / "corpus"
    d.mkdir()
    for i, (content, lf) in enumerate(corpus):
        (d / f"{i:03d}.env").write_bytes(content)
        (d / f"{i:03d}.lf").write_bytes(lf)
    r = _run(tmp_path, _OLD_TOKEN + (
        'n=0\n'
        f'for f in "{_bash_path(d)}"/*.env; do\n'
        '    cp "$f" "$PROJECT_ROOT/.env.local"\n'
        '    old=$(old_token "${f%.env}.lf"); new=$(_rt_api_token)\n'
        '    [ "$old" == "$new" ] || printf "DIFF %s old=[%q] new=[%q]\\n" "${f##*/}" "$old" "$new"\n'
        '    n=$((n+1))\n'
        'done\n'
        'echo "CHECKED=$n"\n'), timeout=600)
    out = r.stdout.decode()
    assert "DIFF" not in out, out
    assert f"CHECKED={len(corpus)}" in out, out + r.stderr.decode()


# ── _rt_curl_capture ─────────────────────────────────────────────────────────

# curl stub: prints the reply file's bytes (body, then the -w text, as curl does) and
# exits STUB_RC, so a failed transfer can still have printed a whole-looking reply.
_CURL_STUB = r"""
curl() {
    command cat "$STUB_REPLY"
    return "${STUB_RC:-0}"
}
rt_base_url() { echo "http://127.0.0.1:9"; }
"""

_CAPTURE = r"""
rc=0; _rt_curl_capture GET /v1/x || rc=$?
printf '%s' "$_RT_BODY" > "$OUT_DIR/body"
printf '%s' "$_RT_STATUS" > "$OUT_DIR/status"
printf '%s' "$rc" > "$OUT_DIR/rc"
"""

# The split as it was, run over the same captured text, for the reference values.
_OLD_SPLIT = r"""
M=$'\n\x1f__RT_STATUS__:'
result=$(command cat "$STUB_REPLY")
printf '%s' "${result%${M}*}" > "$OUT_DIR/old_body"
printf '%s' "${result##*${M}}" > "$OUT_DIR/old_status"
"""


def _reply_cases():
    big = ("x" * 99 + "\n") * 20000  # 2 MB
    return [
        ("empty-200", b"", b"200"),
        ("json-200", b'{"ok":true}', b"200"),
        ("trailing-newlines", b"line\n\n\n", b"200"),
        ("utf8", "naïve – ✓ 日本".encode(), b"200"),
        ("invalid-utf8", b"\xe2\x28\xa1 \xff tail", b"200"),
        ("invalid-utf8-before-marker", b"abc\xe2", b"200"),
        ("unit-separator", b"a\x1fb", b"200"),
        ("embedded-marker", b"before" + MARKER + b"999 after", b"200"),
        ("not-found", b"no route for GET /v1/x", b"404"),
        ("conflict", b'{"error":"refused"}', b"409"),
        ("server-error", b'{"error":"internal"}', b"500"),
        ("no-reply", b"", b"000"),
        ("big", big.encode(), b"200"),
    ]


@pytest.mark.parametrize("desc,body,status", _reply_cases(), ids=[c[0] for c in _reply_cases()])
def test_reply_split_equals_the_glob_split(tmp_path, desc, body, status):
    reply = tmp_path / "reply"
    reply.write_bytes(body + MARKER + status)
    out = tmp_path / "out"
    out.mkdir()
    r = _run(tmp_path, _CURL_STUB + _CAPTURE + _OLD_SPLIT,
             env_extra={"STUB_REPLY": _bash_path(reply), "OUT_DIR": _bash_path(out)})
    assert r.returncode == 0, r.stderr.decode()
    assert (out / "body").read_bytes() == (out / "old_body").read_bytes() == body
    assert (out / "status").read_bytes() == (out / "old_status").read_bytes() == status
    expected_rc = {b"200": "0", b"000": "3", b"404": "3"}.get(status, "2")
    assert (out / "rc").read_text() == expected_rc


def test_a_reply_without_the_marker_is_no_reply(tmp_path):
    reply = tmp_path / "reply"
    reply.write_bytes(b'{"ok":true} cut short before the status')
    out = tmp_path / "out"
    out.mkdir()
    r = _run(tmp_path, _CURL_STUB + _CAPTURE,
             env_extra={"STUB_REPLY": _bash_path(reply), "OUT_DIR": _bash_path(out)})
    assert (out / "rc").read_text() == "3", r.stderr.decode()
    assert (out / "body").read_bytes() == b""
    assert (out / "status").read_bytes() == b""


@pytest.mark.parametrize("stub_rc,expected_rc", [("7", "3"), ("28", "3"), ("3", "2")])
def test_curl_failures_keep_their_return_codes(tmp_path, stub_rc, expected_rc):
    reply = tmp_path / "reply"
    reply.write_bytes(b"ignored" + MARKER + b"200")
    out = tmp_path / "out"
    out.mkdir()
    r = _run(tmp_path, _CURL_STUB + _CAPTURE, env_extra={
        "STUB_REPLY": _bash_path(reply), "OUT_DIR": _bash_path(out), "STUB_RC": stub_rc})
    assert (out / "rc").read_text() == expected_rc, r.stderr.decode()
    assert (out / "body").read_bytes() == b""
    assert (out / "status").read_bytes() == b""


def test_a_daemon_call_reaches_no_printing_token_or_port_helper(tmp_path):
    """rt_call takes the token and the port through _rt_token_into and _rt_port_into, in
    both the request and the staleness health check, so neither costs a $( ) fork. A
    call site that went back to $(_rt_api_token) or $(rt_port) logs here."""
    _git_tree(tmp_path / "root", "loose-ref")   # a HEAD, so the health check runs
    (tmp_path / "port").write_bytes(b"9\n")
    reply = tmp_path / "reply"
    reply.write_bytes(b'{"ok":true}' + MARKER + b"200")
    r = _run(tmp_path,
             'curl() { echo "CURL $*" >> "$CURL_LOG"; command cat "$STUB_REPLY"; }\n'
             f'RT_PORT_FILE="{_bash_path(tmp_path / "port")}"\n'
             '_rt_api_token() { echo "CALLED _rt_api_token" >> "$SPAWN_LOG"; }\n'
             'rt_port() { echo "CALLED rt_port" >> "$SPAWN_LOG"; }\n'
             'out=$(rt_call GET /v1/x); rc=$?\n'
             'printf "RC=%s\\nOUT=[%s]\\n" "$rc" "$out"\n',
             env_extra={"STUB_REPLY": _bash_path(reply),
                        "CURL_LOG": _bash_path(tmp_path / "curls")})
    assert r.stdout.decode() == 'RC=0\nOUT=[{"ok":true}]\n', r.stderr.decode()
    curls = (tmp_path / "curls").read_text(encoding="utf-8")
    assert "http://127.0.0.1:9/v1/x" in curls and "/v1/admin/health" in curls, curls
    assert _spawns(tmp_path) == ""
