"""The tool hooks read their stdin payload in bash and keep the interpreter for the payloads that need it ().

Seven hooks began `python3 -c "json.load(sys.stdin) ..."` to learn two strings, 15.8 ms on every Read, Edit and Write (the
pulse on every tool call). `_hook_payload.sh` answers the common payload in bash, and each hook now leaves before
`source _paths.sh` when the path cannot be in its scope. Six things are pinned, because any one alone proves little:

  * AGREEMENT. Whenever the helper answers, its string equals what the hook's OWN python line prints for that payload. The
    reference is the snippet extracted from the hook script itself (the first `python3 -c "..."` block), executed in
    process, so the oracle cannot drift from the hook it stands in for. Over a hand-built corpus (both hosts' wire shapes,
    every tool, adversarial payloads) and over seeded one-character mutants of real payloads.
  * PUT-BACK. When the helper does not answer, fd 0 holds the exact bytes it took, so the hook's python line reads what it
    always read. Measured as a sha256 of the remaining stdin.
  * POSITIVE CONTROLS. Named payloads MUST be answered and named traps MUST NOT be. Without them a helper that never
    answers passes AGREEMENT by saying nothing.
  * MECHANISM. A `python3` shim first on PATH logs every launch. In a staged tree the hook with the helper must start
    strictly fewer interpreters than the same hook without it (the helper file absent: the hook then runs its own,
    unchanged parse), and none at all when the path is out of scope. The same runs compare stdout, stderr, exit code and
    the calls the hook made to its terminal script.
  * SCOPE. Each early-exit filter is checked against the live scope constants in context-reads.py and
    tree_write_fence.py: whatever python would act on, the filter admits. A filter that rejects a path python tracks is a
    silent feature loss, and nothing else would notice.
  * MUTANTS. Each load-bearing line of the helper is broken in a copy; the corpus must go red for every one.

THE DOCUMENTED GAP is pinned too (test_the_unchecked_body_is_the_documented_gap): the helper validates the text up to and
including the path, not the body after it, so a document with a sound prefix and a broken body is read as its prefix says.
Neither host can emit one.

Runs under the environment the harness gives a hook (no MIND_* variables, guard-1742). POSIX only: the shim is a shell script.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import random
import re
import shutil
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from _bash_helpers import BASH  # guard-580: never a bare "bash" argv
from _context_reads_helper import load_context_reads

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the python shim and the shell snippets are POSIX mechanisms")

CORE_SCRIPTS = Path(__file__).resolve().parent.parent
HELPER = CORE_SCRIPTS / "_hook_payload.sh"
SID = "e0f48769-9201-4752-afdb-9185ea625aa1"
# What a Windows host writes before "tool_input": its transcript path and working folder, each backslash doubled on the wire.
WINDOWS_PREFIX = {"transcript_path": "C:\\Zak\\.claude\\projects\\C--Zak-repo\\%s.jsonl" % SID, "cwd": "C:\\Zak\\repo"}

# Which hooks each helper shape stands in for. The same shape serves hooks whose python lines differ in how they treat a
# null (`or ''` against a bare `.get`); they agree on every string, which is all the helper answers.
SHAPE_HOOKS = {
    "sid": ("retrieval-pulse-hook.sh",),
    "sid_fp": ("tree-write-fence.sh", "context-reads-invalidate.sh", "pre-edit-context-gate.sh", "retrieval-floor-gate.sh"),
    "partial_sid_fp": ("context-reads-gate.sh", "context-reads-record.sh"),
}
SHAPES = tuple(SHAPE_HOOKS)


# --- the oracle: each hook's own python line ----------------------------------------------------------------------------

def _snippet(script: str) -> str:
    text = (CORE_SCRIPTS / script).read_text(encoding="utf-8")
    m = re.search(r'python3 -c "\n(.*?)\n" 2>/dev/null', text, re.S)
    assert m, f"{script}: no payload-parse snippet found"
    code = m.group(1)
    assert "json.load(sys.stdin)" in code, f"{script}: the first python3 -c block is not the payload parse"
    assert not re.search(r"[$`\\]", code), f"{script}: the shell would rewrite this snippet before python reads it"
    return code


_COMPILED = {h: compile(_snippet(h), h, "exec") for hooks in SHAPE_HOOKS.values() for h in hooks}


class _Stdin:
    """sys.stdin as a hook has it: bytes decoded strictly, line endings translated."""

    def __init__(self, data: bytes):
        self._data = data

    def read(self, *_):
        return self._data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def reference(script: str, data: bytes) -> str:
    """What `$(python3 -c "<the hook's snippet>")` hands the hook for this stdin."""
    out = io.StringIO()
    saved = sys.stdin
    sys.stdin = _Stdin(data)
    try:
        with contextlib.redirect_stdout(out):
            try:
                exec(_COMPILED[script], {"__name__": "__hook__"})
            except Exception:
                pass  # a snippet with no try/except dies with a traceback the hook sends to /dev/null: empty output
    finally:
        sys.stdin = saved
    return out.getvalue().rstrip("\n")


# --- the driver: the helper, run the way a hook runs it ---------------------------------------------------------------

_DRIVER = r"""#!/usr/bin/env bash
set -u
source "$1" || exit 3
while IFS=$'\t' read -r shape f; do
  { if hook_payload_try "$shape"; then printf 'FAST\t%s\n' "${HP_INFO//$'\n'/\\n}"
    else printf 'SLOW\t%s\n' "$(sha256sum | cut -c1-64)"; fi; } < "$f"
done < "$2"
"""


def _clean_env() -> dict:
    return {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/"), "LANG": os.environ.get("LANG", "C.UTF-8")}


def run_helper(helper: Path, cases: dict[str, bytes], tmp: Path, shapes=SHAPES) -> dict:
    """{(case, shape): ('FAST', info) | ('SLOW', sha256 of the stdin left over)} from ONE bash process."""
    tmp.mkdir(parents=True, exist_ok=True)
    driver = tmp / "driver.sh"
    driver.write_text(_DRIVER)
    lines, keys = [], []
    for i, (name, data) in enumerate(cases.items()):
        f = tmp / f"p{i}.bin"
        f.write_bytes(data)
        for shape in shapes:
            lines.append(f"{shape}\t{f.as_posix()}")
            keys.append((name, shape))
    manifest = tmp / "manifest.tsv"
    manifest.write_text("\n".join(lines) + "\n")
    p = subprocess.run([BASH, driver.as_posix(), helper.as_posix(), manifest.as_posix()], env=_clean_env(),
                       capture_output=True, timeout=600)
    assert p.returncode == 0, p.stderr.decode("utf-8", "replace")[:2000]
    rows = p.stdout.decode("latin-1").split("\n")[:-1]
    assert len(rows) == len(keys), f"driver printed {len(rows)} rows for {len(keys)} calls"
    return {k: tuple(r.split("\t", 1)) for k, r in zip(keys, rows)}


# --- the corpus ---------------------------------------------------------------------------------------------------------

def envelope(tool, ti, event="PreToolUse", sid=SID, resp=None, effort=True, extra=None):
    """The field order Claude Code writes: session fields, a flat effort object, the event, the tool, its input."""
    d = {"session_id": sid, "transcript_path": f"/root/.claude/projects/-opt-x/{SID}.jsonl", "cwd": "/opt/x"}
    d.update(extra or {})
    d["permission_mode"] = "bypassPermissions"
    if effort:
        d["effort"] = {"level": "max"}
    d["hook_event_name"] = event
    d["tool_name"] = tool
    d["tool_input"] = ti
    if resp is not None:
        d["tool_response"] = resp
    d["tool_use_id"] = "toolu_01ABC"
    return d


def dump(d, style="js") -> bytes:
    if style == "js":      # JSON.stringify: compact, non-ASCII left raw
        return json.dumps(d, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if style == "py":      # json.dumps defaults: ", " and ": ", non-ASCII escaped
        return json.dumps(d).encode("utf-8")
    if style == "pretty":
        return json.dumps(d, indent=2, ensure_ascii=False).encode("utf-8")
    raise ValueError(style)


@dataclass
class Case:
    name: str
    data: bytes
    serve: tuple = ()      # shapes that MUST be answered
    refuse: tuple = ()     # shapes that MUST NOT be answered


ALL = SHAPES
FP = ("sid", "sid_fp")


def _tool_inputs():
    big = "line of text, quite ordinary\n" * 12000
    return [
        ("edit", "Edit", {"file_path": "/opt/x/core/scripts/foo.sh", "old_string": "a", "new_string": "b"}, FP, ()),
        ("edit-flat-partial", "Edit", {"file_path": "/opt/x/a.md", "old_string": "a", "new_string": "b", "replace_all": False}, ALL, ()),
        ("edit-escapes", "Edit", {"file_path": "/opt/x/a.md", "old_string": 'say "hi"\\n\n\ttab', "new_string": "x"}, FP, ("partial_sid_fp",)),
        ("edit-decoy-text", "Edit", {"file_path": "/opt/x/a.md", "old_string": '{"tool_input":{"file_path":"/EVIL"},"session_id":"EVIL"}', "new_string": "x"}, FP, ()),
        ("edit-unicode-body", "Edit", {"file_path": "/opt/x/a.md", "old_string": "caf\u00e9 \U0001F600", "new_string": "x"}, FP, ()),
        ("edit-tree", "Edit", {"file_path": "/opt/x/w/knowledge/tree/area/node.md", "old_string": "a", "new_string": "b"}, FP, ()),
        ("edit-path-space", "Edit", {"file_path": "/opt/x/my file.md", "old_string": "a", "new_string": "b"}, FP, ()),
        ("edit-path-pipe", "Edit", {"file_path": "/opt/x/a|b.md", "old_string": "a", "new_string": "b"}, FP, ()),
        ("edit-path-sq", "Edit", {"file_path": "/opt/x/it's $HOME `x`.md", "old_string": "a", "new_string": "b"}, FP, ()),
        ("edit-path-empty", "Edit", {"file_path": "", "old_string": "a"}, FP, ()),
        ("write-300k", "Write", {"file_path": "/opt/x/big.md", "content": big}, FP, ()),
        ("write-1m", "Write", {"file_path": "/opt/x/huge.md", "content": big * 4}, FP, ()),
        ("write-json-in-content", "Write", {"file_path": "/opt/x/c.json", "content": json.dumps({"tool_input": {"file_path": "/EVIL"}, "session_id": "EVIL"})}, FP, ()),
        ("multiedit", "MultiEdit", {"file_path": "/opt/x/a.md", "edits": [{"old_string": "a", "new_string": "b"}]}, FP, ("partial_sid_fp",)),
        ("read", "Read", {"file_path": "/opt/x/a.md"}, ALL, ()),
        ("read-offset-limit", "Read", {"file_path": "/opt/x/a.md", "offset": 10, "limit": 50}, ALL, ()),
        ("read-pages", "Read", {"file_path": "/opt/x/a.pdf", "pages": "1-3"}, ALL, ()),
        ("read-null-offset", "Read", {"file_path": "/opt/x/a.md", "offset": None}, ALL, ()),
        ("read-zero-offset", "Read", {"file_path": "/opt/x/a.md", "offset": 0}, ALL, ()),
        ("read-false-limit", "Read", {"file_path": "/opt/x/a.md", "limit": False}, ALL, ()),
        ("read-float-offset", "Read", {"file_path": "/opt/x/a.md", "offset": 1.5e3}, ALL, ()),
        ("read-array-offset", "Read", {"file_path": "/opt/x/a.md", "offset": [1]}, FP, ("partial_sid_fp",)),
        ("read-object-limit", "Read", {"file_path": "/opt/x/a.md", "limit": {"a": 1}}, FP, ("partial_sid_fp",)),
        ("bash", "Bash", {"command": "ls -la", "description": "list"}, ("sid",), ("sid_fp",)),
        ("bash-heredoc", "Bash", {"command": 'cat <<EOF\n{"tool_input":{"file_path":"/EVIL"}}\nEOF'}, ("sid",), ("sid_fp",)),
        ("skill", "Skill", {"skill": "worker-loop", "args": "alpha"}, ("sid",), ("sid_fp",)),
        ("webfetch", "WebFetch", {"url": "https://example.test/", "prompt": "x"}, ("sid",), ("sid_fp",)),
        ("grep", "Grep", {"pattern": "a|b", "path": "/opt/x"}, ("sid",), ("sid_fp",)),
        ("notebook", "NotebookEdit", {"notebook_path": "/opt/x/n.ipynb", "new_source": "x"}, ("sid",), ("sid_fp",)),
        ("ti-empty", "Edit", {}, ("sid",), ("sid_fp",)),
        ("ti-null", "Edit", None, ("sid",), ("sid_fp",)),
        ("ti-string", "Edit", "str", ("sid",), ("sid_fp",)),
        ("ti-array", "Edit", ["file_path", "/a"], ("sid",), ("sid_fp",)),
        ("ti-number", "Edit", 7, ("sid",), ("sid_fp",)),
        ("fp-not-first", "Edit", {"old_string": "a", "file_path": "/opt/x/a.md"}, ("sid",), ("sid_fp",)),
        ("fp-null", "Edit", {"file_path": None}, ("sid",), ("sid_fp",)),
        ("fp-number", "Edit", {"file_path": 5}, ("sid",), ("sid_fp",)),
        ("fp-array", "Edit", {"file_path": ["/a"]}, ("sid",), ("sid_fp",)),
        # : Windows paths with doubled backslashes are now served (decoded to single backslashes)
        ("fp-backslash", "Edit", {"file_path": "C:\\Users\\x\\repo\\core\\config\\a.md", "old_string": "a"}, FP, ()),
        ("fp-quote", "Edit", {"file_path": '/opt/x/a"b.md'}, ("sid",), ("sid_fp",)),
        ("fp-tab", "Edit", {"file_path": "/opt/x/a\tb.md"}, ("sid",), ("sid_fp",)),
        ("fp-newline", "Edit", {"file_path": "/opt/x/a\nb.md"}, ("sid",), ("sid_fp",)),
        ("fp-unicode", "Edit", {"file_path": "/opt/x/caf\u00e9.md"}, ("sid",), ("sid_fp",)),
        ("fp-emoji", "Edit", {"file_path": "/opt/x/\U0001F600.md"}, ("sid",), ("sid_fp",)),
    ]


def build_corpus() -> list[Case]:
    cases: list[Case] = []
    for label, tool, ti, serve, refuse in _tool_inputs():
        for event, resp in (("PreToolUse", None), ("PostToolUse", {"type": "text", "file": {"filePath": "/x", "content": "c"}})):
            for style in ("js", "py"):
                # the py style escapes non-ASCII in every string: a path with any is then refused as an escape, so only the
                # plain controls carry a "must serve" there
                sv = serve if (style == "js" or label in ("edit", "read", "bash", "edit-flat-partial")) else ()
                cases.append(Case(f"{label}/{event}/{style}", dump(envelope(tool, ti, event, resp=resp), style), sv, refuse))
    cases.append(Case("js-trailing-newline", dump(envelope("Edit", {"file_path": "/opt/x/a.md"})) + b"\n", FP, ()))
    cases.append(Case("js-two-trailing-newlines", dump(envelope("Edit", {"file_path": "/opt/x/a.md"})) + b"\n\n", (), ALL))
    cases.append(Case("js-trailing-space", dump(envelope("Edit", {"file_path": "/opt/x/a.md"})) + b" ", (), ALL))
    cases.append(Case("js-trailing-crlf", dump(envelope("Edit", {"file_path": "/opt/x/a.md"})) + b"\r\n", (), ALL))
    cases.append(Case("js-leading-newline", b"\n" + dump(envelope("Edit", {"file_path": "/opt/x/a.md"}))))
    cases.append(Case("pretty-edit", dump(envelope("Edit", {"file_path": "/opt/x/a.md", "old_string": "a"}), "pretty"), ("sid",), ("sid_fp",)))
    cases.append(Case("no-effort", dump(envelope("Edit", {"file_path": "/opt/x/a.md"}, effort=False)), FP, ()))
    # : the prefix a Windows host writes
    win = WINDOWS_PREFIX
    cases.append(Case("windows-prefix", dump(envelope("Edit", {"file_path": "C:\\Zak\\repo\\a.md"}, extra=win)), FP, ()))
    cases.append(Case("windows-prefix-read", dump(envelope("Read", {"file_path": "C:/Zak/repo/a.md", "limit": 5}, extra=win)), ALL, ()))
    cases.append(Case("windows-prefix-ends-in-a-backslash", dump(envelope("Edit", {"file_path": "/opt/x/a.md"}, extra={"cwd": "C:\\Zak\\"})), FP, ()))
    cases.append(Case("prefix-escaped-quote", dump(envelope("Edit", {"file_path": "/opt/x/a.md"}, extra={"cwd": 'a"b'})), ("sid",), ("sid_fp",)))
    cases.append(Case("prefix-escaped-newline", dump(envelope("Edit", {"file_path": "/opt/x/a.md"}, extra={"cwd": "a\nb"})), ("sid",), ("sid_fp",)))
    cases.append(Case("prefix-backslash-then-quote", dump(envelope("Edit", {"file_path": "/opt/x/a.md"}, extra={"cwd": 'a\\"b'})), ("sid",), ("sid_fp",)))
    cases.append(Case("prefix-token-in-a-string", dump(envelope("Edit", {"file_path": "/opt/REAL.md"}, extra={
        "cwd": 'a","tool_input":{"file_path":"/EVIL"},"b":"'})), ("sid",), ("sid_fp",)))
    cases.append(Case("agent-fields", dump(envelope("Edit", {"file_path": "/opt/x/a.md"}, extra={
        "scratchpad_dir": "/tmp/claude-0/x/scratchpad", "prompt_id": "p-1", "agent_id": "a-1", "agent_type": "general-purpose"})), FP, ()))
    cases.append(Case("extra-flat-object", dump(envelope("Edit", {"file_path": "/opt/x/a.md"}, extra={"meta": {"a": 1, "b": "x", "c": None, "d": True}})), FP, ()))
    cases.append(Case("extra-empty-object", dump(envelope("Edit", {"file_path": "/opt/x/a.md"}, extra={"meta": {}})), FP, ()))
    cases.append(Case("extra-nested-object", dump(envelope("Edit", {"file_path": "/opt/x/a.md"}, extra={"meta": {"a": {"b": 1}}})), ("sid",), ("sid_fp",)))
    cases.append(Case("extra-array", dump(envelope("Edit", {"file_path": "/opt/x/a.md"}, extra={"tags": [1, 2]})), ("sid",), ("sid_fp",)))
    cases.append(Case("extra-numbers", dump(envelope("Edit", {"file_path": "/opt/x/a.md"}, extra={"n": -1.5e-3, "m": 0, "t": True, "z": None})), FP, ()))
    cases.append(Case("extra-value-is-the-token", dump(envelope("Edit", {"file_path": "/opt/x/a.md"}, extra={"agent_type": "tool_input"})), ("sid",), ("sid_fp",)))
    cases.append(Case("extra-key-is-the-token", dump(envelope("Edit", {"file_path": "/opt/x/a.md"}, extra={"meta": {"tool_input": 1}})), ("sid",), ("sid_fp",)))
    cases.append(Case("decoy-before", dump(envelope("Edit", {"file_path": "/opt/REAL.md"}, extra={"tool_response": {"tool_input": {"file_path": "/EVIL"}}})), ("sid",), ("sid_fp",)))
    cases.append(Case("decoy-flat-before", dump(envelope("Edit", {"file_path": "/opt/REAL.md"}, extra={"tool_response": {"a": "b"}})), FP, ()))
    cases.append(Case("decoy-after", dump(envelope("Edit", {"file_path": "/opt/REAL.md"}, event="PostToolUse", resp={"tool_input": {"file_path": "/EVIL"}, "session_id": "EVIL"})), FP, ()))
    cases.append(Case("sid-nested-decoy", dump({"meta": {"session_id": "EVIL"}, "session_id": SID, "tool_input": {"file_path": "/a"}}), (), ALL))
    # session id variants
    for label, sid, sv, rf in (("empty", "", FP, ()), ("space", "a b", FP, ()), ("pipe", "a|c", (), ALL), ("upper", "ABC-DEF", FP, ()),
                               ("null", None, (), ALL), ("number", 12, (), ALL), ("array", ["a"], (), ALL),
                               ("object", {"a": 1}, (), ALL), ("true", True, (), ALL)):
        cases.append(Case(f"sid-{label}", dump(envelope("Edit", {"file_path": "/opt/x/a.md"}, sid=sid)), sv, rf))
    cases.append(Case("sid-escape", dump(envelope("Edit", {"file_path": "/opt/x/a.md"}, sid="ab\u0001c")), (), ALL))
    cases.append(Case("sid-unicode", dump(envelope("Edit", {"file_path": "/opt/x/a.md"}, sid="s\u00e9")), (), ALL))
    cases.append(Case("sid-long", dump(envelope("Edit", {"file_path": "/opt/x/a.md"}, sid="s" * 5000)), (), ALL))
    cases.append(Case("sid-missing", dump({"tool_name": "Edit", "tool_input": {"file_path": "/a"}}), (), ALL))
    # key order
    base = envelope("Edit", {"file_path": "/opt/x/a.md", "old_string": "a"})
    cases.append(Case("sid-not-first", dump({"tool_name": "Edit", **{k: v for k, v in base.items() if k != "tool_name"}}), (), ALL))
    cases.append(Case("sid-last", dump({**{k: v for k, v in base.items() if k != "session_id"}, "session_id": SID}), (), ALL))
    cases.append(Case("zakcode-order", json.dumps({"event": "PreToolUse", "tool_name": "Edit", "tool_input": {"file_path": "/opt/x/a.md"},
                                                   "session_id": SID, "cwd": "/opt/x", "output": None, "is_error": False},
                                                  separators=(",", ":")).encode(), (), ALL))
    cases.append(Case("ti-before-sid", dump({"tool_input": {"file_path": "/a"}, "session_id": SID}), (), ALL))
    # document shape
    cases += [Case("empty", b"", (), ALL), Case("ws-only", b"  \n\t ", (), ALL), Case("empty-object", b"{}", (), ALL),
              Case("array", b"[]", (), ALL), Case("null", b"null", (), ALL), Case("bare-string", b'"x"', (), ALL),
              Case("sid-only", b'{"session_id":"s"}', ("sid",), ("sid_fp", "partial_sid_fp")),
              Case("bom", b"\xef\xbb\xbf" + dump(envelope("Edit", {"file_path": "/a"})), (), ALL),
              Case("garbage", b"not json at all }", (), ALL),
              Case("raw-newline-in-sid", dump(envelope("Edit", {"file_path": "/a"})).replace(SID.encode(), b"a\nb"), (), ALL),
              Case("raw-del-in-path", dump(envelope("Edit", {"file_path": "/a"})).replace(b'"/a"', b'"/a\x7fb"'), ("sid",), ("sid_fp",))]
    # truncation: every cut that does not itself end the document the way a document ends
    whole = dump(envelope("Edit", {"file_path": "/opt/x/a.md", "old_string": "abc def"}))
    for i in range(1, len(whole), 13):
        cut = whole[:i]
        if cut.endswith(b"}") or cut.endswith(b"}\n"):
            continue
        cases.append(Case(f"truncated-{i}", cut, (), ALL))
    # the 4096-byte window: tool_input starts just inside it, or just outside it
    for pad in (3800, 3900, 3990, 4040, 4060, 4090, 4100, 4200):
        d = envelope("Edit", {"file_path": "/opt/x/a.md", "old_string": "a"}, extra={"pad": "p" * pad})
        data = dump(d)
        start = data.index(b'"tool_input"')
        end_of_path = data.index(b'/opt/x/a.md"') + len(b'/opt/x/a.md"')
        inside = end_of_path <= 4096
        cases.append(Case(f"window-{pad}", data, ("sid",) + (("sid_fp",) if inside else ()), (() if inside else ("sid_fp",))))
        assert (start < 4096) or not inside
    return cases


def corpus_map(cases: list[Case]) -> dict[str, bytes]:
    out = {c.name: c.data for c in cases}
    assert len(out) == len(cases), "duplicate case names"
    return out


# --- verdicts ---------------------------------------------------------------------------------------------------------

def violations(results: dict, cases: list[Case]) -> list[str]:
    """Every way `results` (from run_helper over `cases`) breaks the contract. Empty means the contract holds."""
    by_name = {c.name: c for c in cases}
    bad: list[str] = []
    for (name, shape), (kind, info) in results.items():
        c = by_name[name]
        if kind == "FAST":
            for hook in SHAPE_HOOKS[shape]:
                want = reference(hook, c.data)
                if info != want:
                    bad.append(f"AGREEMENT {name} [{shape}] {hook}: helper {info!r} != python {want!r}")
            if shape in c.refuse:
                bad.append(f"TRAP {name} [{shape}]: answered, must be refused ({info!r})")
        else:
            if info != hashlib.sha256(c.data).hexdigest():
                bad.append(f"PUTBACK {name} [{shape}]: remaining stdin differs from the {len(c.data)} bytes sent")
            if shape in c.serve:
                bad.append(f"CONTROL {name} [{shape}]: not answered, must be")
    return bad


@pytest.fixture(scope="module")
def corpus():
    return build_corpus()


@pytest.fixture(scope="module")
def helper_results(corpus, tmp_path_factory):
    return run_helper(HELPER, corpus_map(corpus), tmp_path_factory.mktemp("hp"))


def test_helper_agrees_with_the_hooks_own_python_and_puts_stdin_back(corpus, helper_results):
    bad = violations(helper_results, corpus)
    assert not bad, f"{len(bad)} violation(s):\n" + "\n".join(bad[:40])


def test_the_controls_are_not_vacuous(corpus, helper_results):
    """The corpus has to exercise both outcomes in every shape, or AGREEMENT proves nothing."""
    for shape in SHAPES:
        fast = sum(1 for (n, s), (k, _) in helper_results.items() if s == shape and k == "FAST")
        slow = sum(1 for (n, s), (k, _) in helper_results.items() if s == shape and k == "SLOW")
        assert fast >= 40, f"{shape}: only {fast} payloads answered, the agreement check had little to compare"
        assert slow >= 40, f"{shape}: only {slow} payloads fell through, the put-back check had little to read"
    assert len(corpus) >= 250


def test_the_flat_read_gives_the_partial_flag_python_gives(helper_results):
    got = {n: helper_results[(n, "partial_sid_fp")] for n in (
        "read/PreToolUse/js", "read-offset-limit/PreToolUse/js", "read-pages/PreToolUse/js", "read-null-offset/PreToolUse/js",
        "read-zero-offset/PreToolUse/js", "read-false-limit/PreToolUse/js", "read-float-offset/PreToolUse/js")}
    flags = {n: v[1].split("|", 1)[0] for n, v in got.items() if v[0] == "FAST"}
    assert flags == {"read/PreToolUse/js": "0", "read-offset-limit/PreToolUse/js": "1", "read-pages/PreToolUse/js": "1",
                     "read-null-offset/PreToolUse/js": "0", "read-zero-offset/PreToolUse/js": "1",
                     "read-false-limit/PreToolUse/js": "1", "read-float-offset/PreToolUse/js": "1"}, flags


# --- seeded one-character mutants of real payloads ----------------------------------------------------------------------

def _no_duplicate_keys(data: bytes) -> bool:
    def hook(pairs):
        keys = [k for k, _ in pairs]
        if len(set(keys)) != len(keys):
            raise ValueError("duplicate key")
        return dict(pairs)
    try:
        json.loads(data.decode("utf-8"), object_pairs_hook=hook)
        return True
    except Exception:
        return False


def build_mutants(n: int = 450, seed: int = 20261019) -> list[Case]:
    rng = random.Random(seed)
    bases = [dump(envelope("Edit", {"file_path": "/opt/x/core/scripts/foo.sh", "old_string": "a", "new_string": "b"})),
             dump(envelope("Read", {"file_path": "/opt/x/a.md", "offset": 3, "limit": 9})),
             dump(envelope("Read", {"file_path": "/opt/x/a.md"}, event="PostToolUse", resp={"type": "text", "file": {"content": "c"}})),
             dump(envelope("Write", {"file_path": "/opt/x/w/knowledge/tree/n.md", "content": "x"}), "py"),
             dump(envelope("Bash", {"command": "ls"}, extra={"agent_id": "a", "agent_type": "t"})),
             dump(envelope("Edit", {"file_path": "/opt/x/a.md"}, extra={"meta": {"k": 1}})) + b"\n"]
    alphabet = [b'"', b"{", b"}", b",", b":", b"\\", b" ", b"\t", b"a", b"0", b"n", b"[", b"]", b"|", b"-"]
    out: list[Case] = []
    for i in range(n):
        b = bytearray(rng.choice(bases))
        for _ in range(rng.choice((1, 1, 1, 2))):
            pos = rng.randrange(0, min(len(b), 700))
            kind = rng.choice(("delete", "insert", "replace", "dup", "swap"))
            if kind == "delete":
                del b[pos]
            elif kind == "insert":
                b[pos:pos] = rng.choice(alphabet)
            elif kind == "replace":
                b[pos:pos + 1] = rng.choice(alphabet)
            elif kind == "dup":
                b[pos:pos] = bytes(b[pos:pos + rng.randrange(1, 12)])
            elif pos + 1 < len(b):
                b[pos], b[pos + 1] = b[pos + 1], b[pos]
        data = bytes(b)
        if _no_duplicate_keys(data):          # valid JSON, one value per key: the case where python's answer is THE answer
            out.append(Case(f"mutant-{i}", data))
    return out


def test_mutated_payloads_that_are_still_valid_json_get_python_s_answer(tmp_path):
    mutants = build_mutants()
    assert len(mutants) >= 150, "too few mutants stayed valid JSON for the check to mean anything"
    results = run_helper(HELPER, corpus_map(mutants), tmp_path)
    bad = violations(results, mutants)
    assert not bad, f"{len(bad)} violation(s):\n" + "\n".join(bad[:40])
    answered = sum(1 for v in results.values() if v[0] == "FAST")
    assert answered >= 100, f"only {answered} mutant answers were compared"


# --- the documented gap -----------------------------------------------------------------------------------------------

def test_the_unchecked_body_is_the_documented_gap(tmp_path):
    """The helper reads the prefix; python reads the document. These are the payloads where that shows. None is a payload either host writes."""
    good = dump(envelope("Edit", {"file_path": "/opt/REAL.md", "old_string": "a"}))
    cases = {
        "invalid-utf8-body": good[:-1] + b',"x":"\xff\xfe"}',       # python's answer depends on the locale's error handler
        "invalid-utf8-path": good.replace(b'"/opt/REAL.md"', b'"/opt/\xff.md"'),   # the path is outside the sid shape's prefix
        "raw-tab-in-path": good.replace(b'"/opt/REAL.md"', b'"/opt/a\tb.md"'),     # a raw control character: invalid JSON
        "broken-body": good[:-1] + b',"x":}',                       # invalid JSON after the path
        "extra-brace": good + b"}",                                  # a document that ends `}}`
        "dup-key": good[:-1] + b',"session_id":"LATER"}',            # python takes the last of two equal keys, the helper the first
        "dup-path": good.replace(b'"old_string"', b'"file_path":"/opt/LATER.md","old_string"', 1),
        "nul-byte": good.replace(b'"old_string":"a"', b'"old_string":"a\x00"'),
    }
    results = run_helper(HELPER, cases, tmp_path)
    for name in ("broken-body", "extra-brace"):
        kind, info = results[(name, "sid_fp")]
        assert kind == "FAST" and info == f"{SID}|/opt/REAL.md", f"{name}: {kind} {info!r}"
        assert reference("pre-edit-context-gate.sh", cases[name]) == "|", f"{name}: python no longer rejects it"
    kind, info = results[("dup-key", "sid_fp")]
    assert kind == "FAST" and info == f"{SID}|/opt/REAL.md"
    assert reference("pre-edit-context-gate.sh", cases["dup-key"]) == f"LATER|/opt/REAL.md"
    kind, info = results[("dup-path", "sid_fp")]
    assert kind == "FAST" and info == f"{SID}|/opt/REAL.md"
    assert reference("pre-edit-context-gate.sh", cases["dup-path"]) == f"{SID}|/opt/LATER.md"
    kind, info = results[("nul-byte", "sid_fp")]
    assert kind == "FAST", "bash drops a NUL from the variable: neither the answer nor the put-back sees it"
    for name in ("invalid-utf8-body",):
        for shape in SHAPES:
            assert results[(name, shape)][0] == "FAST", f"{name} [{shape}]: the body is not read"
    for name in ("invalid-utf8-path", "raw-tab-in-path"):
        assert results[(name, "sid")] == ("FAST", SID), f"{name}: the sid shape reads only the sid"
        assert reference("retrieval-pulse-hook.sh", cases[name]) == "", f"{name}: python no longer rejects it"
        assert results[(name, "sid_fp")][0] == "SLOW", f"{name}: the path itself is checked for the file shapes"


# --- mutants of the helper ---------------------------------------------------------------------------------------------

MUTANTS = [
    ("the strings of the prefix take no backslash (no payload of a Windows host served)", "_HP_SCALAR='(\"(\\\\\\\\|[^\"\\\\])*\"|",
     "_HP_SCALAR='(\"[^\"\\\\]*\"|"),
    ("the strings of the prefix take any escape", "_HP_SCALAR='(\"(\\\\\\\\|[^\"\\\\])*\"|", "_HP_SCALAR='(\"(\\\\.|[^\"\\\\])*\"|"),
    ("whitespace class holds an n (the literal-$' bug)", "_HP_WSC=$' \\t\\r\\n'", "_HP_WSC=$' \\t\\r\\nn'"),
    ("session_id regex not anchored", '_HP_RE_SID="^$_HP_WS"', '_HP_RE_SID="$_HP_WS"'),
    ("cut at the LAST tool_input token", "pre=${head%%'\"tool_input\"'*}", "pre=${head%'\"tool_input\"'*}"),
    ("prefix structure unchecked", "[[ $pre =~ $_HP_RE_PRE && $pre != *[![:print:]]* ]] || return 1", "true"),
    ("document need not close", "[[ ${payload: -1} == \"}\" || ${payload: -2} == $'}\\n' ]] || return 1", "true"),
    ("path may hold a backslash", "_HP_RE_POST=\"^$_HP_WS:$_HP_WS\"'\\{'\"$_HP_WS\"'\"file_path\"'\"$_HP_WS:$_HP_WS\"'\"((\\\\\\\\|[^\"\\\\])*)\"",
     "_HP_RE_POST=\"^$_HP_WS:$_HP_WS\"'\\{'\"$_HP_WS\"'\"file_path\"'\"$_HP_WS:$_HP_WS\"'\"([^\"]*)\""),
    ("path may hold a control character", "[[ $fp != *[![:print:]]* ]] || return 1", "true"),
    ("sid may hold a control character", "[[ $sid != *[![:print:]]* && $sid != *'|'* ]] || return 1", "[[ $sid != *'|'* ]] || return 1"),
    ("sid may hold a pipe", "[[ $sid != *[![:print:]]* && $sid != *'|'* ]] || return 1", "[[ $sid != *[![:print:]]* ]] || return 1"),
    ("stdin not put back", "exec 0< <(printf '%s' \"$HP_STDIN\")", ":"),
    ("null counts as a ranged read", "'[^n'\"$_HP_WSC\"']'", "'[^x'\"$_HP_WSC\"']'"),
    ("window grows past 4096", "head=${payload:0:4096}", "head=$payload"),
    ("one nesting level too many", "_HP_PAIR=\"$_HP_WS,$_HP_WS$_HP_KEY$_HP_WS:$_HP_WS($_HP_SCALAR|$_HP_OBJ)\"",
     "_HP_PAIR=\"$_HP_WS,$_HP_WS$_HP_KEY$_HP_WS:$_HP_WS($_HP_SCALAR|$_HP_OBJ|\\\\[[^]]*\\\\]|\\\\{.*\\\\})\""),
]


@pytest.mark.parametrize("label,old,new", MUTANTS, ids=[m[0] for m in MUTANTS])
def test_each_load_bearing_line_of_the_helper_is_pinned(label, old, new, corpus, tmp_path):
    text = HELPER.read_text(encoding="utf-8")
    assert old in text, f"the helper no longer contains the line this mutant breaks: {old!r}"
    mutant = tmp_path / "_hook_payload.sh"
    mutant.write_text(text.replace(old, new, 1), encoding="utf-8")
    assert BASH and subprocess.run([BASH, "-n", mutant.as_posix()]).returncode == 0, "the mutant does not parse: it proves nothing"
    results = run_helper(mutant, corpus_map(corpus), tmp_path / "run")
    assert violations(results, corpus), f"mutant survived: {label}"


def test_windows_backslash_paths_are_served_g378_18696(tmp_path):
    """Windows paths with doubled backslashes (the wire format) are now served as decoded single-backslash paths."""
    # A typical Windows path in JSON wire format
    payload = dump(envelope("Edit", {"file_path": "C:\\Users\\x\\repo\\core\\config\\a.md", "old_string": "a", "new_string": "b"}))
    cases = {"windows-path": payload}
    results = run_helper(HELPER, cases, tmp_path, shapes=("sid_fp",))
    kind, info = results[("windows-path", "sid_fp")]
    assert kind == "FAST", f"windows path refused: {kind}"
    # The served value should have single backslashes (JSON-decoded)
    sid_part, fp_part = info.split("|", 1)
    assert sid_part == SID
    assert fp_part == "C:\\Users\\x\\repo\\core\\config\\a.md", f"unexpected fp: {fp_part!r}"
    # And the reference (python) should agree
    ref = reference("pre-edit-context-gate.sh", payload)
    assert info == ref, f"helper {info!r} != python {ref!r}"


def test_windows_backslash_in_read_path_is_served_g378_18696(tmp_path):
    """A ranged Read with a Windows path is served with the partial flag."""
    payload = dump(envelope("Read", {"file_path": "C:\\Users\\x\\a.md", "offset": 10, "limit": 50}))
    cases = {"windows-read": payload}
    results = run_helper(HELPER, cases, tmp_path, shapes=("partial_sid_fp",))
    kind, info = results[("windows-read", "partial_sid_fp")]
    assert kind == "FAST", f"windows read refused: {kind}"
    # partial=1, then sid, then fp
    parts = info.split("|")
    assert len(parts) == 3
    assert parts[0] == "1", f"expected partial=1, got {parts[0]}"
    assert parts[1] == SID
    assert parts[2] == "C:\\Users\\x\\a.md", f"unexpected fp: {parts[2]!r}"


def test_single_backslash_in_path_is_still_refused_g378_18696(tmp_path):
    """A path with a RAW single backslash (invalid JSON escape) is still refused."""
    # A wire form with a single backslash: invalid JSON (\U is not a valid escape), but the reader
    # sees it byte-wise. The capture stops at the lone backslash, the anchored regex fails, python decodes.
    payload = b'{"session_id":"' + SID.encode() + b'","tool_input":{"file_path":"C:\\Users\\x"}}'
    cases = {"single-backslash": payload}
    results = run_helper(HELPER, cases, tmp_path, shapes=("sid_fp",))
    kind, info = results[("single-backslash", "sid_fp")]
    assert kind == "SLOW", f"single backslash served, should be refused: {kind} {info!r}"


def test_doubled_backslash_sid_decodes_for_the_sid_shape_only_g378_18696(tmp_path):
    """A sid holding `\\` on the wire serves decoded for the sid shape (retrieval-pulse-hook splits on nothing);
    the file shapes still refuse it because the prefix proof (_HP_RE_PRE) admits no backslash in the session id."""
    payload = dump(envelope("Read", {"file_path": "/opt/x/a.md"}, sid="ab\\cd"))
    cases = {"sid-backslash": payload}
    results = run_helper(HELPER, cases, tmp_path, shapes=("sid", "sid_fp"))
    assert results[("sid-backslash", "sid")] == ("FAST", "ab\\cd")
    assert results[("sid-backslash", "sid_fp")][0] == "SLOW"
    ref = reference("retrieval-pulse-hook.sh", payload)
    assert results[("sid-backslash", "sid")][1] == ref


def test_the_prefix_a_windows_host_writes_is_served_for_the_file_shapes(tmp_path):
    """: a Windows host writes its transcript path and working folder before "tool_input", each backslash doubled. While
    the strings of the prefix took no backslash, no real payload of such a box was served (67 of 67 Read calls, 2026-12-17)."""
    win = WINDOWS_PREFIX
    made = [Case("edit", dump(envelope("Edit", {"file_path": "C:\\Zak\\repo\\core\\config\\a.md", "old_string": "a", "new_string": "b"},
                                       extra=win)), FP, ()),
            Case("read", dump(envelope("Read", {"file_path": "C:/Zak/repo/a.md", "limit": 5}, extra=win)), ALL, ()),
            Case("folder-ends-in-a-backslash", dump(envelope("Edit", {"file_path": "/opt/a.md"}, extra={"cwd": "C:\\Zak\\"})), FP, ())]
    assert all(b"\\\\" in case.data.split(b'"tool_input"')[0] for case in made)           # the control: each prefix does carry one
    results = run_helper(HELPER, corpus_map(made), tmp_path / "all")
    assert violations(results, made) == []                                                # served, and as the hooks' own python reads them
    assert results[("edit", "sid_fp")] == ("FAST", SID + "|C:\\Zak\\repo\\core\\config\\a.md")
    assert results[("read", "sid_fp")] == ("FAST", SID + "|C:/Zak/repo/a.md")
    assert results[("read", "partial_sid_fp")] == ("FAST", "1|" + SID + "|C:/Zak/repo/a.md")
    assert results[("folder-ends-in-a-backslash", "sid_fp")] == ("FAST", SID + "|/opt/a.md")


@pytest.mark.parametrize("folder", ['a"b', "a\nb", 'a\\"b', "a\tb", 'a","tool_input":{"file_path":"/EVIL"},"b":"'],
                         ids=["a quote", "a newline", "a backslash before a quote", "a tab", "the token inside a string"])
def test_any_other_escape_in_the_prefix_is_still_left_to_python(folder, tmp_path):
    raw = dump(envelope("Edit", {"file_path": "/opt/REAL.md"}, extra={"cwd": folder}))
    results = run_helper(HELPER, {"case": raw}, tmp_path, shapes=("sid", "sid_fp"))
    assert results[("case", "sid")] == ("FAST", SID) and results[("case", "sid_fp")][0] == "SLOW"


# =============================================================================================================================
# The hooks, staged. "old" is the same hook script with _hook_payload.sh ABSENT: `source` fails, the front-end is skipped and the
# hook runs its own unchanged parse, i.e. the code the change replaced. (HOOK_BASELINE_REF=<git ref> stages the old tree from
# that ref instead, which is how the unchanged-slow-path claim was checked against the pre-change commit.)
# =============================================================================================================================

HOOK_SHAPE = {"retrieval-pulse-hook.sh": "sid", "tree-write-fence.sh": "sid_fp", "context-reads-invalidate.sh": "sid_fp",
              "pre-edit-context-gate.sh": "sid_fp", "retrieval-floor-gate.sh": "sid_fp",
              "context-reads-gate.sh": "partial_sid_fp", "context-reads-record.sh": "partial_sid_fp"}
HOOKS = tuple(HOOK_SHAPE)
STAGED = ("_paths.sh", "_platform.sh", "_python_launcher.sh", "session-binding-read.sh", "_session_binding.py")

# The python3 on PATH: logs every launch, and stands in for the two terminal scripts so a run is hermetic and observable.
_SHIM = """#!/bin/sh
echo "LAUNCH $1" >> "$SHIM_LOG"
case "$1" in
  */context-reads.py|*/tree_write_fence.py)
    printf 'CALL %s AGENT=%s\\n' "$*" "${MIND_AGENT-<unset>}" >> "$SHIM_LOG"
    [ -n "${STUB_OUT:-}" ] && printf '%s\\n' "$STUB_OUT"
    exit "${STUB_RC:-0}" ;;
esac
exec "$REAL_PYTHON" "$@"
"""
_GATELOG = """#!/bin/sh
printf 'GATELOG %s\\n' "$*" >> "$SHIM_LOG"
"""


def _binding(sid: str = SID, agent: str = "alpha") -> str:
    return (f"session_id: {sid}\nagent: {agent}\nmode: autonomous\nstarted_at: '2026-10-17T22:25:16'\n"
            f"started_by: claude-code\n")


@dataclass
class Run:
    rc: int
    out: str
    err: str
    calls: list
    launches: int


class Stage:
    def __init__(self, tmp: Path, label: str, with_helper: bool, baseline_ref: str | None = None):
        base = tmp / label
        self.root = base / "root"
        scripts = self.root / "core" / "scripts"
        scripts.mkdir(parents=True)
        for name in STAGED + (("_hook_payload.sh",) if with_helper else ()):
            shutil.copy(CORE_SCRIPTS / name, scripts / name)
        for name in HOOKS:
            if baseline_ref:
                text = subprocess.run(["git", "show", f"{baseline_ref}:core/scripts/{name}"], cwd=CORE_SCRIPTS, check=True,
                                      capture_output=True).stdout
                (scripts / name).write_bytes(text)
            else:
                shutil.copy(CORE_SCRIPTS / name, scripts / name)
        (scripts / "gate-log.sh").write_text(_GATELOG)
        for d in ("w/knowledge/tree/area", "w/conventions", "m", "agents/alpha/session"):
            (self.root / d).mkdir(parents=True, exist_ok=True)
        (self.root / "agents" / "alpha" / "local-paths.conf").write_text(f"WORLD_PATH={self.root}/w\nMETA_PATH={self.root}/m\n")
        self.shim_dir = base / "shim"
        self.shim_dir.mkdir()
        shim = self.shim_dir / "python3"
        shim.write_text(_SHIM)
        shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        self.log = base / "shim.log"

    def bind(self, sid: str = SID) -> None:
        d = self.root / "agents" / "alpha" / "sessions" / sid
        d.mkdir(parents=True, exist_ok=True)
        (d / "binding.yaml").write_text(_binding(sid))

    def unbind(self, sid: str = SID) -> None:
        shutil.rmtree(self.root / "agents" / "alpha" / "sessions" / sid, ignore_errors=True)

    def mode(self, value: str | None) -> None:
        f = self.root / "agents" / "alpha" / "session" / "agent-mode"
        if value is None:
            f.unlink(missing_ok=True)
        else:
            f.write_text(value + "\n")

    def run(self, hook: str, payload: bytes, args=(), env=None, stub_out="", stub_rc=0) -> Run:
        self.log.write_text("")
        e = {"PATH": f"{self.shim_dir}:{os.environ['PATH']}", "HOME": os.environ.get("HOME", "/"),
             "LANG": os.environ.get("LANG", "C.UTF-8"), "SHIM_LOG": str(self.log), "REAL_PYTHON": sys.executable,
             "STUB_OUT": stub_out.replace("{root}", str(self.root)), "STUB_RC": str(stub_rc)}
        e.update(env or {})
        p = subprocess.run([BASH, (self.root / "core" / "scripts" / hook).as_posix(), *args], input=payload, env=e,
                           cwd=str(self.root), capture_output=True, timeout=120)
        norm = lambda b: b.decode("utf-8", "replace").replace(str(self.root), "<ROOT>")
        lines = norm(self.log.read_bytes()).splitlines()
        return Run(p.returncode, norm(p.stdout), norm(p.stderr),
                   [ln for ln in lines if ln.startswith(("CALL ", "GATELOG "))],
                   sum(1 for ln in lines if ln.startswith("LAUNCH ")))


@pytest.fixture(scope="module")
def stages(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("stages")
    old = Stage(tmp, "old", with_helper=False, baseline_ref=os.environ.get("HOOK_BASELINE_REF"))
    new = Stage(tmp, "new", with_helper=True)
    return old, new


@dataclass
class Scn:
    name: str
    payload: object                       # callable(root: str) -> bytes
    bound: bool = True
    mode: str | None = None
    env: dict = field(default_factory=dict)
    args: tuple = ()
    stub_out: str = ""
    stub_rc: int = 0
    must_serve: bool = False              # a payload the helper has to answer, or the hook gains nothing
    zero: bool = False                    # the new hook must start no interpreter at all (it leaves before _paths.sh)
    skips_terminal: bool = False          # the new hook does not call its terminal script (python would have returned at once)


PATHS = {"tree-md": "w/knowledge/tree/area/node.md", "tree-txt": "w/knowledge/tree/area/node.txt", "conv": "w/conventions/c.md",
         "skill": ".claude/skills/x/SKILL.md", "cfg": "core/config/c.md", "script": "core/scripts/s.sh",
         "asp": "agents/alpha/session/aspirations-compact.json", "asp-summary": "agents/alpha/session/aspirations-compact-summary.json",
         "rules": ".claude/rules/r.md", "product": "product/src/a.py", "validator": "core/scripts/settings-structural-validator.py",
         "local-settings": ".claude/settings.local.json"}
OUTSIDE = "/tmp/outside/readme.txt"


def _edit(rel=None, *, abs_path=None, tool="Edit", sid=SID, style="js", **ti):
    def build(root: str) -> bytes:
        fp = abs_path if abs_path is not None else f"{root}/{rel}"
        return dump(envelope(tool, {"file_path": fp, "old_string": "a", "new_string": "b", **ti}, sid=sid), style)
    return build


def _read(rel=None, *, abs_path=None, **ti):
    def build(root: str) -> bytes:
        fp = abs_path if abs_path is not None else f"{root}/{rel}"
        return dump(envelope("Read", {"file_path": fp, **ti}))
    return build


def _native(tool, rel):
    """What a Windows host sends: backslashes before the input, and the path in the form the box itself writes."""
    def build(root: str) -> bytes:
        ti = {"file_path": str(Path(root, rel))}
        if tool != "Read":
            ti.update(old_string="a", new_string="b")
        return dump(envelope(tool, ti, extra=WINDOWS_PREFIX))
    return build


def _raw(data: bytes):
    return lambda root: data


# For each hook: the labels its early-exit filter ADMITS (everything else the new hook leaves before `source _paths.sh`), and
# whether the old hook went on to call its terminal script for the labels the filter turns away (then the new one must not).
ADMITS = {
    "pre-edit-context-gate.sh": {"tree-md", "tree-txt", "conv", "skill", "cfg", "script", "asp", "asp-summary", "validator"},
    "retrieval-floor-gate.sh": {"tree-md", "tree-txt", "conv"},
    "tree-write-fence.sh": {"tree-md"},
    "context-reads-invalidate.sh": {"tree-md", "tree-txt", "asp", "asp-summary"},
    "context-reads-gate.sh": {"tree-md", "tree-txt", "conv", "skill", "cfg", "asp", "asp-summary"},
    "context-reads-record.sh": set(PATHS),
    "retrieval-pulse-hook.sh": set(PATHS),
}
OLD_CALLS_ANYWAY = {"tree-write-fence.sh", "context-reads-invalidate.sh", "context-reads-gate.sh"}
FILTERED = set(HOOKS) - {"context-reads-record.sh", "retrieval-pulse-hook.sh"}      # hooks with an early-exit scope filter
IN = {"tree-write-fence.sh": "tree-md", "context-reads-invalidate.sh": "tree-md", "retrieval-floor-gate.sh": "tree-md",
      "pre-edit-context-gate.sh": "cfg", "context-reads-gate.sh": "cfg", "context-reads-record.sh": "cfg", "retrieval-pulse-hook.sh": "cfg"}


def scenarios(hook: str) -> list[Scn]:
    out: list[Scn] = []
    tool = "Read" if HOOK_SHAPE[hook] == "partial_sid_fp" else "Edit"
    mk = _read if tool == "Read" else _edit
    mode = "assistant" if hook in ("retrieval-floor-gate.sh", "retrieval-pulse-hook.sh") else None
    args = ("record",) if hook == "tree-write-fence.sh" else ()
    admits = ADMITS[hook]
    pulse = hook == "retrieval-pulse-hook.sh"
    bash_payload = _raw(dump(envelope("Bash", {"command": "ls"})))
    for label, rel in PATHS.items():
        inside = label in admits
        out.append(Scn(f"{tool}:{label}", mk(rel), mode=mode, args=args, must_serve=True,
                       zero=not inside and hook in FILTERED, skips_terminal=(not inside and hook in OLD_CALLS_ANYWAY)))
    out.append(Scn(f"{tool}:outside", mk(abs_path=OUTSIDE), mode=mode, args=args, must_serve=True,
                   zero=hook in FILTERED, skips_terminal=hook in OLD_CALLS_ANYWAY))
    # : the payload of a Windows host, for a path the hook acts on and for one it turns away
    for label in (IN[hook], "product"):
        inside = label in admits
        out.append(Scn(f"{tool}:{label} from a windows host", _native(tool, PATHS[label]), mode=mode, args=args, must_serve=True,
                       zero=not inside and hook in FILTERED, skips_terminal=(not inside and hook in OLD_CALLS_ANYWAY)))
    # the same path with its words in upper case: a file system that is blind to case opens the same node, so every filter folds
    # case before it decides and sends the path on (path_scope.canonical_path, )
    out.append(Scn(f"{tool}:{IN[hook]} in upper case from a windows host", _native(tool, PATHS[IN[hook]].upper()), mode=mode, args=args,
                   must_serve=True))
    # the work the hook exists to do, with the terminal script saying something
    first = "tree-md" if hook in ("tree-write-fence.sh", "retrieval-floor-gate.sh") else "script" if hook == "pre-edit-context-gate.sh" else "cfg"
    if hook == "pre-edit-context-gate.sh":
        out.append(Scn("advisory fires", mk(PATHS[first]), stub_out="{root}/" + PATHS[first], must_serve=True))
        out.append(Scn("advisory partial", mk(PATHS[first]), stub_out="PARTIAL {root}/" + PATHS[first], must_serve=True))
    if hook == "retrieval-floor-gate.sh":
        out.append(Scn("floor fires", mk(PATHS[first]), mode="assistant", stub_rc=1, must_serve=True))
        out.append(Scn("floor autonomous", mk(PATHS[first]), mode="autonomous", stub_rc=1, must_serve=True))
        out.append(Scn("floor no mode file", mk(PATHS[first]), mode=None, stub_rc=1, must_serve=True))
    if pulse:
        out.append(Scn("pulse fires", bash_payload, mode="assistant", stub_out="a pulse advisory", must_serve=True))
        out.append(Scn("pulse silent rc1", bash_payload, mode="assistant", stub_out="x", stub_rc=1, must_serve=True))
        out.append(Scn("pulse autonomous", bash_payload, mode="autonomous", stub_out="x", must_serve=True))
        out.append(Scn("pulse skill tool", _raw(dump(envelope("Skill", {"skill": "x", "args": "y"}, event="PostToolUse", resp={"ok": True}))),
                       mode="assistant", must_serve=True))
    if hook == "tree-write-fence.sh":
        out.append(Scn("check op", mk(PATHS["tree-md"]), args=("check",), must_serve=True))
    if hook in ("context-reads-gate.sh", "context-reads-record.sh"):
        for label, ti in (("offset", {"offset": 5}), ("limit", {"limit": 5}), ("pages", {"pages": "1"}), ("null offset", {"offset": None})):
            out.append(Scn(f"Read:cfg {label}", _read(PATHS["cfg"], **ti), must_serve=True,
                           zero=(hook == "context-reads-gate.sh" and label != "null offset")))
    # the shapes the helper does not answer: the hook must behave exactly as it did
    if not pulse:
        out.append(Scn("no file_path", _raw(dump(envelope("NotebookEdit", {"notebook_path": "/x.ipynb"}))), mode=mode, args=args))
        out.append(Scn("empty file_path", mk(abs_path=""), mode=mode, args=args, must_serve=True, zero=True))
        # : Windows paths with doubled backslashes are now served, so this is no longer an unserved shape
        # out.append(Scn("native backslash path", _raw(dump(envelope(tool, {"file_path": "C:\\repo\\core\\scripts\\s.sh"}))), mode=mode, args=args))
        out.append(Scn("unicode path", mk(abs_path="/tmp/caf\u00e9.md"), mode=mode, args=args))
    rel_in = PATHS[IN[hook]]
    plain = bash_payload if pulse else mk(rel_in)
    out.append(Scn("python-spaced style", _raw(dump(envelope("Bash", {"command": "ls"}), "py")) if pulse else _edit(rel_in, style="py") if tool == "Edit"
                   else (lambda root: dump(envelope("Read", {"file_path": f"{root}/{rel_in}"}), "py")), mode=mode, args=args))
    out.append(Scn("garbage stdin", _raw(b"not json {"), mode=mode, args=args))
    out.append(Scn("empty stdin", _raw(b""), mode=mode, args=args))
    out.append(Scn("unbound session", plain, bound=False, mode=mode, args=args, must_serve=True))
    out.append(Scn("agent from env", plain, bound=False, env={"MIND_AGENT": "alpha"}, mode=mode, args=args, must_serve=True))
    out.append(Scn("300 KB write", lambda root: dump(envelope("Write", {"file_path": f"{root}/{rel_in}", "content": "x" * 300_000})),
                   mode=mode, args=args, must_serve=hook not in ("context-reads-gate.sh", "context-reads-record.sh")))
    return out


def _compare(hook: str, scn: Scn, old: Stage, new: Stage):
    results = []
    for st in (old, new):
        st.bind() if scn.bound else st.unbind()
        st.mode(scn.mode)
        results.append(st.run(hook, scn.payload(str(st.root)), args=scn.args, env=scn.env, stub_out=scn.stub_out, stub_rc=scn.stub_rc))
    return results


@pytest.mark.parametrize("hook", HOOKS)
def test_each_hook_behaves_as_before_and_starts_fewer_interpreters(hook, stages, tmp_path):
    old, new = stages
    scns = scenarios(hook)
    # which payloads the helper answers, decided by the helper itself on the new tree's bytes
    payloads = {s.name: s.payload(str(new.root)) for s in scns}
    answered = run_helper(HELPER, payloads, tmp_path, shapes=(HOOK_SHAPE[hook],))
    problems: list[str] = []
    for s in scns:
        served = answered[(s.name, HOOK_SHAPE[hook])][0] == "FAST"
        if s.must_serve and not served:
            problems.append(f"{s.name}: the helper did not answer a payload it must answer")
        o, n = _compare(hook, s, old, new)
        if (o.rc, o.out, o.err) != (n.rc, n.out, n.err):
            problems.append(f"{s.name}: behaviour differs\n   old {(o.rc, o.out, o.err)!r}\n   new {(n.rc, n.out, n.err)!r}")
        if s.skips_terminal and served:
            if not (n.calls == [] and len(o.calls) == 1):
                problems.append(f"{s.name}: expected the new hook to skip its one terminal call: old {o.calls!r} new {n.calls!r}")
        elif o.calls != n.calls:
            problems.append(f"{s.name}: terminal calls differ: old {o.calls!r} new {n.calls!r}")
        if "in upper case" in s.name and not n.calls:
            problems.append(f"{s.name}: the hook turned the path away")
        if not served:
            if n.launches != o.launches:
                problems.append(f"{s.name}: unserved, yet interpreters went {o.launches} -> {n.launches}")
        elif s.zero:
            if n.launches != 0 or o.launches < 1:
                problems.append(f"{s.name}: expected 0 interpreters (was {o.launches}), got {n.launches}")
        elif n.launches != o.launches - 1:
            problems.append(f"{s.name}: expected one interpreter fewer than {o.launches}, got {n.launches}")
    assert not problems, f"{hook}: {len(problems)} problem(s):\n" + "\n".join(problems[:30])


# --- the scope filters, against the live scope constants -------------------------------------------------------------

def _hint_function(hook: str) -> str:
    """The hook's `_in_scope_hint` as written, so a test runs the code that runs and not a transcription of it."""
    text = (CORE_SCRIPTS / hook).read_text(encoding="utf-8")
    m = re.search(r"^_in_scope_hint\(\) \{\n.*?^\}\n", text, re.S | re.M)
    assert m, f"{hook}: no _in_scope_hint() early-exit filter found"
    return m.group(0)


def _admits(hook: str, paths: list[str]) -> list[bool]:
    script = _hint_function(hook) + 'while IFS= read -r p; do if _in_scope_hint "$p"; then echo 1; else echo 0; fi; done'
    p = subprocess.run([BASH, "-c", script], input=("\n".join(paths) + "\n").encode(), env=_clean_env(), capture_output=True, timeout=60)
    assert p.returncode == 0, p.stderr.decode()
    rows = p.stdout.decode().split("\n")[:-1]
    assert len(rows) == len(paths), f"{len(rows)} answers for {len(paths)} paths"
    return [ln == "1" for ln in rows]


def _probes(cr) -> list[str]:
    """File-like paths python's scope lists reach: files under each prefix directory, and each tracked file itself.

    A bare directory, or a sibling directory that merely shares the prefix string (`core/scripts-old/x.py`: python's startswith
    has no separator), is not a path anyone edits; the globs are written with the separator and say so.
    """
    prefixes = [str(r).replace("\\", "/") for r in (*cr.TRACKED_PREFIXES, *cr.ADVISORY_EXTRA_PREFIXES)]
    files = [str(f).replace("\\", "/") for f in cr.TRACKED_FILES]
    out: set[str] = set()
    cwd = os.getcwd()
    for r in prefixes:
        out |= {r + "/a.md", r + "/sub/dir/b.md", r + "/x.json", os.path.relpath(r + "/a.md", cwd), r + "/../" + Path(r).name + "/a.md",
                r.replace("/", "\\") + "\\a.md", "./" + os.path.relpath(r + "/a.md", cwd)}
        # : the forms python resolves and a match on the words alone turned away: a part between the last two words
        head, _, tail = r.rpartition("/")
        out |= {head + "//" + tail + "/a.md", head + "/./" + tail + "/a.md", head + "/x/../" + tail + "/a.md",
                (head + "/x/../" + tail + "/a.md").replace("/", "\\")}
    for f in files:
        out |= {f, os.path.relpath(f, cwd), f.replace("/", "\\")}
    out |= {OUTSIDE, "/etc/passwd", "relative/readme.md", str(Path(cr.PROJECT_ROOT) / "README.md"),
            str(Path(cr.PROJECT_ROOT) / ".claude" / "rules" / "r.md"),
            str(Path(cr.PROJECT_ROOT) / "core" / "scripts" / "settings-structural-validator.py")}
    if cr.WORLD_DIR:
        w = Path(cr.WORLD_DIR)
        out |= {str(w / "knowledge" / "tree" / "a" / "n.md"), str(w / "knowledge" / "tree" / "a" / "n.txt"),
                str(w / "knowledge" / "notes.txt"), str(w / "conventions" / "c.md"), str(w / "notes.txt")}
    return sorted(out)


def _scope_oracles(cr):
    tree_prefix = str(Path(cr.WORLD_DIR) / "knowledge" / "tree").replace("\\", "/") if cr.WORLD_DIR else None
    tracked_files = {tf.replace("\\", "/") for tf in cr.TRACKED_FILES}

    def invalidate(p):
        n = cr.normalize_path(p)
        return n in tracked_files or (tree_prefix is not None and n.startswith(tree_prefix))
    return {"context-reads-gate.sh": lambda p: cr.is_in_scope(cr.normalize_path(p)),
            "pre-edit-context-gate.sh": lambda p: cr.is_in_scope_advisory(cr.normalize_path(p)),
            "context-reads-invalidate.sh": invalidate}


@pytest.mark.parametrize("hook", ["context-reads-gate.sh", "pre-edit-context-gate.sh", "context-reads-invalidate.sh"])
def test_the_early_exit_filter_admits_everything_python_would_act_on(hook):
    """The filter may admit too much; it must never turn away a path context-reads.py tracks (a silent loss of the feature)."""
    cr = load_context_reads()
    probes = _probes(cr)
    oracle = _scope_oracles(cr)[hook]
    in_scope = [oracle(p) for p in probes]
    admitted = _admits(hook, probes)
    missed = [p for p, i, a in zip(probes, in_scope, admitted) if i and not a]
    assert not missed, f"{hook}'s filter rejects {len(missed)} path(s) python tracks, e.g. {missed[:5]}"
    assert sum(in_scope) >= 8, f"only {sum(in_scope)} probes are in python's scope: the check had little to test"
    assert 0 < sum(admitted) < len(probes), "the filter admits everything or nothing: it is not a filter"


def test_the_tree_fence_filter_is_exactly_the_fence_scope():
    import importlib
    sys.path.insert(0, str(CORE_SCRIPTS))
    try:
        twf = importlib.import_module("tree_write_fence")
    finally:
        sys.path.remove(str(CORE_SCRIPTS))
    probes = ["/a/knowledge/tree/x.md", "/a/knowledge/tree/x.txt", "/a/knowledge/tree/x.MD", "/a/knowledge/tree.md", "/a/knowledge/x.md",
              "/a/knowledge/tree/sub/deep/y.md", "C:\\a\\knowledge\\tree\\x.md", "C:\\a\\knowledge\\tree\\x.txt", "knowledge/tree/x.md",
              "/a/b.md/knowledge/tree", "/a/knowledge/tree/x.md.bak", "/a/xknowledge/tree/x.md", "", "/tmp/outside/readme.txt"]
    assert _admits("tree-write-fence.sh", probes) == [bool(twf.in_scope(p)) for p in probes]


def test_admits_measures_the_last_probe_too():
    """`read` drops an unterminated last line; the helper ends its input with a newline, so the last probe is measured and not read as refused."""
    assert _admits("tree-write-fence.sh", ["/tmp/outside/readme.txt", "/a/knowledge/tree/x.md"]) == [False, True]


def test_the_floor_gate_filter_is_unchanged():
    # the scope globs are the same; the path is now folded to its canonical spelling first (path_scope.py), which
    # test_hook_dispatch_path_needles.py and test_retrieval_floor_gate.py cover
    scope = re.search(r'case "\$_out" in\s*\n\s*(\S[^\n]*?)\) return 0 ;;\s*\n\s*esac', _hint_function("retrieval-floor-gate.sh"))
    assert scope, "retrieval-floor-gate.sh: no scope case in _in_scope_hint()"
    assert scope.group(1) == "*knowledge/tree/*|*/conventions/*"


def test_every_hook_keeps_the_binding_read_before_platform_sh():
    """ORDER-CRITICAL (): the front-end sits above _paths.sh, so it must not have dragged _platform.sh with it."""
    for hook in HOOKS:
        text = (CORE_SCRIPTS / hook).read_text(encoding="utf-8")
        assert "_hook_payload.sh" in text, f"{hook}: no payload front-end"
        helper_at = text.index("_hook_payload.sh")
        platform = list(re.finditer(r"^\s*source\b.*_platform\.sh", text, re.M))
        assert all(m.start() > helper_at for m in platform), f"{hook}: _platform.sh is sourced before the payload front-end"
        binding = re.search(r'^\s*AGENT_NAME="\$\(bash "\$CORE_ROOT/scripts/session-binding-read\.sh"', text, re.M)
        if binding:
            assert not platform or binding.start() < platform[0].start(), f"{hook}: the binding read moved after _platform.sh"


def test_the_one_output_that_changes_is_the_first_agent_warning(tmp_path):
    """context-reads-invalidate sources _paths.sh without sending its stderr to /dev/null. With two agents provisioned and
    MIND_AGENT unset (always so for a Read or Edit hook, which never gets the inject) _paths.sh then warns about the first-agent
    fallthrough on every call. A hook that leaves BEFORE sourcing _paths.sh no longer prints it; the invalidate hook, going on,
    prints it as before, and nothing reads it there: an exit-0 hook's stderr becomes a transcript record that never enters context,
    and no script parses the text (it is emitted only by _paths.sh and by its python twin).
    The read gate is not that case (g-378-18651): on a block it exits 2, and then its stderr IS the text the reader is shown, so
    every refused read opened with a warning about a hook miss that had not happened. The gate drops what _paths.sh says, with
    the payload front-end and without it. A session no agent is bound to still reaches context-reads.py with no agent named, and
    that script's own loader prints the notice (test_paths_fallthrough_parity.py pins that the two loaders warn alike). The
    read recorder is the same case from the other side (g-378-18700): it exits 0, the dispatcher passes its stderr on, and it too
    reads the agent from the binding after _paths.sh, so the warning went out on every Read on a box with two agents. The
    invalidate rows are the control: same stage, same two confs, and there the warning is printed."""
    old = Stage(tmp_path, "old2", with_helper=False)
    new = Stage(tmp_path, "new2", with_helper=True)
    for st in (old, new):
        st.bind()
        (st.root / "agents" / "zeta").mkdir(parents=True)
        (st.root / "agents" / "zeta" / "local-paths.conf").write_text(f"WORLD_PATH={st.root}/w\nMETA_PATH={st.root}/m\n")
    warn = "[_paths] WARN: MIND_AGENT unset"
    for hook, tool, rel, leaves_early in (("context-reads-gate.sh", "Read", "core/scripts/s.sh", True),
                                          ("context-reads-gate.sh", "Read", "core/config/c.md", False),
                                          ("context-reads-record.sh", "Read", "core/scripts/s.sh", False),
                                          ("context-reads-invalidate.sh", "Edit", "core/scripts/s.sh", True),
                                          ("context-reads-invalidate.sh", "Edit", "w/knowledge/tree/area/node.md", False)):
        build = _read if tool == "Read" else _edit
        o = old.run(hook, build(rel)(str(old.root)))
        n = new.run(hook, build(rel)(str(new.root)))
        assert (o.rc, o.out) == (n.rc, n.out), f"{hook} {rel}: exit code or stdout changed"
        if hook in ("context-reads-gate.sh", "context-reads-record.sh"):
            assert warn not in o.err + n.err, f"{hook} {rel}: a Read hook prints the first-agent warning"
        else:
            assert warn in o.err, f"{hook} {rel}: the old hook no longer prints the warning, so this test has nothing to pin"
        if leaves_early:
            assert n.err == "" and n.launches == 0, f"{hook} {rel}: expected a silent early exit, got {n.err!r}"
        else:
            assert n.err == o.err, f"{hook} {rel}: stderr changed on a path that goes on"
    # A session no agent is bound to: neither Read hook names an agent to context-reads.py, whose own loader then prints its notice.
    unbound = dump(envelope("Read", {"file_path": f"{new.root}/core/config/c.md"}, sid="0f8fad5b-d9cb-469f-a165-70867728950e"))
    for hook in ("context-reads-gate.sh", "context-reads-record.sh"):
        calls = new.run(hook, unbound).calls
        assert len(calls) == 1 and calls[0].endswith(" AGENT="), f"{hook}: an unbound session was handed an agent: {calls!r}"
