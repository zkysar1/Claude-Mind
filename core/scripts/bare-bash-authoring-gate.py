#!/usr/bin/env python3
"""PreToolUse hook — a bare-``"bash"`` argv[0]: refused in AD-HOC Python (Bash),
advised on in a world script (Write / Edit / MultiEdit).

WRITE / EDIT ROUTE (g-378-17797). The world is not in git, so no commit gate
sees a world script, and the red reached an unrelated goal's close from the
world domain suite ~25 minutes later. On a write under ``$WORLD_PATH/scripts``
this route reports the hits the edit ADDS, with the fix, and never denies:
measured over 1,225 world ``.py`` files, 76 sites in 46 files, of which 20
(26%) are test fixtures whose argv is never spawned — not separable by structure.
A script whose header carries ``# allow-bare-bash:`` is skipped, as its detector does.
The rest of this docstring is the Bash route.

The authoring-time half of the guard-580 Layer-B defense (goal g-115-3171).
The pre-commit gate (``check-no-bare-bash.py``) covers committed files. This
covers the surface that gate structurally cannot reach: ad-hoc, one-off,
throwaway Python passed straight to the interpreter as ``python -c '...'`` /
``py -3 -c '...'``, or fed by heredoc, or WRITTEN INTO A SCRATCH ``.py`` FILE
that is then run — none of which is ever committed.

THREE EXTRACTION ROUTES, added in the order the gaps were measured:
  1. ``-c`` payloads                      (g-115-3171, the original)
  2. heredoc -> INTERPRETER                (g-115-3180, 2026-07-27)
  3. heredoc -> ``.py`` FILE               (g-115-3467, this one)
Route 3 keys on the DESTINATION, not the consuming command — see
``extract_heredoc_to_py_file`` for why, and for what it deliberately does
NOT cover (the Write/Edit tool never reaches a PreToolUse[Bash] hook).

WHY THIS HALF IS THE LOAD-BEARING ONE (rb-5255, the scope correction on
g-115-3171): the reintroduction that promoted this work to HIGH was NOT in a
committed script. Having just swept the bug class out of 12 production sites
and rescoped guard-580 in the same hour, the author wrote a **one-off** script
using a bare argv[0] and it hung exactly as the guardrail predicts. Throwaway
code is written with attention allocated elsewhere and feels exempt from a rule
aimed at "production scripts" — so it is precisely where the pattern comes
back. A gate limited to committed files would not have caught that instance.

MECHANISM being prevented: on win32, CreateProcess with
``lpApplicationName=NULL`` searches ``System32`` BEFORE ``PATH``, so a bare
``"bash"`` reaches the WSL launcher; on a box whose WSL is broken it BLOCKS
FOREVER on a dead LxssManager. ``shutil.which("bash")`` searches PATH only and
returns the CORRECT Git Bash, so it appears to exonerate WSL — that
disagreement IS the bug (guard-580).

DETECTION is delegated wholesale to ``check-no-bare-bash.py``'s
``scan_source`` (single source of truth — one AST implementation, one override
marker, one set of forms). This module only does extraction: pull the ``-c``
payload out of the shell command line and hand it over. Scope globs are NOT
applied — inline code has no path, and restricting by path is exactly the
blind spot this layer exists to remove.

SAFETY: fail open at every step. A command with no inline Python, an
unparseable shell line, an unparseable payload, a missing engine, or ANY
exception approves with no mutation. The only non-approving path is a
successfully-extracted, successfully-parsed payload that genuinely constructs
a bare-bash argv. Escape hatch is the same marker the pre-commit gate honors:
``# allow-bare-bash: <reason>`` inside the payload.

Lineage: g-115-3171 (this hook); guard-580 (the rule); rb-5255 (the same-hour
reintroduction proving the honour-system layer insufficient); rb-5143 (the
7-site sweep); ``check-no-bare-bash.py`` (the detection engine).
"""
from __future__ import annotations

import importlib.util
import os
import re
import shlex
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hook_helpers import (  # noqa: E402
    PASS_RESULT,
    advisory_result,
    deny_result,
    finish,
    stdin_json_or_approve,
)

# Interpreter spellings that accept an inline program via -c. `py` is the
# Windows launcher (see core/config/conventions/python-invocation.md).
INTERPRETERS = frozenset({"python", "python3", "py", "python.exe", "python3.exe", "py.exe"})

GATE_ID = "bare-bash-authoring-gate"


def _log(decision, *, path, form=None, error=None):
    """Best-effort firing record. NEVER raises, NEVER changes the verdict.

    Instrumented for g-115-3325: without this the hook wrote nothing on deny,
    so its firing rate was unmeasurable, rb-5255's "throwaway code is where the
    pattern returns" claim was untestable, and — because the hook is fail-open
    by design — a regression that swallowed a real deny left no trace at all.

    WHY _gate_log AND NOT A BESPOKE LOG. The goal specified a new local
    core/logs/bare-bash-denials.jsonl plus a hand-rolled writer, on the premise
    that the shared ledger costs a 4.7-10s whole-object remote RMW on the
    interactive path. That premise is STALE (measured 2026-08-27): _gate_log
    routes the hot path to a machine-local lockless O_APPEND spool
    (_gate_log.py:301-304, `_spool_active()` True on this box) and only
    gate-firings-flush.py batches it into the shared store at iteration-close.
    So the standard mechanism already IS the "one local append, fail-open"
    shape the goal asked to build by hand, and guard-502 requires gates use it.

    THE IMPORT IS LAZY ON PURPOSE. main() returns before reaching any _log()
    call on the hot path (a Bash command containing no inline Python), so the
    overwhelmingly common case pays neither the import nor the write.
    """
    try:
        import sys as _s
        _s.path.insert(0, str(Path(__file__).resolve().parent))
        import _gate_log
        _gate_log.log(GATE_ID, decision, caller=path,
                      trigger_matched=form, gate_error=error)
    except Exception:
        return  # telemetry must never influence the gate

DENY_TEMPLATE = (
    "BLOCKED by bare-bash-authoring-gate (guard-580): this ad-hoc Python builds a "
    "subprocess argv whose argv[0] is a bare \"bash\".\n\n"
    "{findings}\n\n"
    "On win32 CreateProcess searches System32 BEFORE PATH, so a bare \"bash\" "
    "resolves to the WSL launcher and BLOCKS FOREVER on a dead LxssManager — the "
    "parent hangs in communicate() with a 0-CPU child. shutil.which(\"bash\") "
    "searches PATH only and returns the CORRECT Git Bash, so it will appear to "
    "exonerate WSL; that disagreement IS the bug.\n\n"
    "Resolve the binary explicitly instead:\n"
    "  import sys; sys.path.insert(0, 'core/scripts')\n"
    "  from _runtime_bash import BASH, bash_cmd\n"
    "  subprocess.run(bash_cmd('core/scripts/x.sh', arg), capture_output=True, text=True)\n"
    "  # or:  subprocess.run([BASH, Path(script).as_posix(), *args], ...)\n\n"
    "Simplest fix for a one-off: call the .sh directly from Bash instead of "
    "wrapping it in Python.\n\n"
    "Genuinely POSIX-only? Add '# allow-bare-bash: <reason>' inside the payload.\n"
    "This is ad-hoc code — rb-5255 records that this is exactly where the pattern "
    "comes back, which is why the gate covers it."
)


def _load_engine():
    """Import the hyphenated detection engine. None when unavailable."""
    path = Path(__file__).resolve().parent / "check-no-bare-bash.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("_bare_bash_engine", path)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def extract_inline_python(command: str) -> list[str]:
    """Return every inline ``-c`` payload in ``command``.

    Uses shlex so shell quoting is honored rather than guessed. A command that
    shlex cannot parse yields [] (fail open) — the alternative, a regex over
    raw text, would mis-slice heredocs and nested quotes and produce false
    positives on the loop's hot path.
    """
    if not command or "-c" not in command:
        return []
    try:
        tokens = shlex.split(command, comments=False, posix=True)
    except ValueError:
        return []  # unbalanced quotes — out of reach, approve

    payloads: list[str] = []
    for i, tok in enumerate(tokens):
        if tok != "-c" or i + 1 >= len(tokens):
            continue
        # Walk back over interpreter flags (`py -3 -c`, `python -X utf8 -c`)
        # to confirm an interpreter actually owns this -c.
        for back in range(i - 1, max(-1, i - 4), -1):
            cand = Path(tokens[back]).name.lower()
            if cand in INTERPRETERS:
                payloads.append(tokens[i + 1])
                break
            if not tokens[back].startswith("-"):
                break  # a non-flag, non-interpreter token: this -c isn't ours
    return payloads


# `py -3 - <<'PY'` / `python3 - <<EOF` — interpreter reads the program from
# STDIN, fed by a heredoc. Group 1 is the delimiter (quotes stripped by the
# alternation); the body runs to a line containing only that delimiter.
# `<<-` strips leading TABS from the body and the terminator, so it is accepted
# and the terminator match tolerates leading whitespace.
_HEREDOC_RE = re.compile(
    r"(?:^|[|&;(\s])(?:py|python|python3)(?:\.exe)?"     # interpreter
    r"(?:\s+-[A-Za-z0-9]+)*"                             # -3, -u, -X utf8 ...
    r"\s+-\s*"                                           # the bare `-` = read stdin
    r"<<-?\s*(?:'([^']+)'|\"([^\"]+)\"|([A-Za-z_][A-Za-z0-9_]*))",
    re.MULTILINE,
)


# A heredoc opener with NO interpreter requirement, plus the ``.py`` DESTINATION
# that decides whether its body is Python being AUTHORED. Keying on the
# destination rather than the consumer is deliberate: the set of commands that
# can consume a heredoc is unbounded (`cat`, `sed`, `dd`, tomorrow's), but they
# must all NAME the file on the opener line, so the destination is the bounded
# half. Covering `cat > x.py` alone would read like class coverage while
# catching one shape — worse than an honest gap ( scope note).
_HEREDOC_ANY_RE = re.compile(
    r"<<-?\s*(?:'([^']+)'|\"([^\"]+)\"|([A-Za-z_][A-Za-z0-9_]*))",
    re.MULTILINE,
)

# `> x.py` / `>> x.py` (either side of the opener), `tee [-a] x.py`, `dd of=x.py`.
# `<` and `>` are excluded from the path class so a match cannot run into the
# heredoc opener itself.
_PY_DEST_RE = re.compile(
    r">>?\s*['\"]?([^\s'\";|&<>]+\.py)\b"
    r"|\btee\b(?:\s+-\w+)*\s+['\"]?([^\s'\";|&<>]+\.py)\b"
    r"|\bdd\b[^\n]*?\bof=['\"]?([^\s'\";|&<>]+\.py)\b"
)


def _heredoc_body(command: str, opener_end: int, delim: str) -> str:
    """Body of the heredoc whose opener ends at ``opener_end``, or "".

    Shared by both heredoc extractors so the two cannot drift — a divergent
    copy of terminator handling is exactly the defect this gate keeps finding
    in other people's code.
    """
    body_lines: list[str] = []
    for line in command[opener_end:].split("\n")[1:]:   # skip opener remainder
        if line.strip() == delim:
            break
        body_lines.append(line)
    return "\n".join(body_lines)


def extract_heredoc_python(command: str) -> list[str]:
    """Return every heredoc-fed inline Python program in ``command``.

    WHY THIS EXISTS (2026-07-27): the `-c` extractor above is blind to
    `py -3 - <<'PY'`, and that is the form multi-line ad-hoc Python actually
    takes — a `-c` payload cannot carry newlines comfortably, so anything
    non-trivial is written as a heredoc. Measured against this very gate: the
    `-c` spelling DENIED and both heredoc spellings were APPROVED.

    That gap is not academic. This gate was built FROM rb-5255, in which the
    author reintroduced bare-bash within an hour of sweeping it from 12 sites.
    On 2026-07-26 the same author reintroduced it three more times in one
    session — every one a heredoc, so the gate that exists precisely to catch
    this never fired. The rule was right, the gate was right, and the aim was
    wrong. Coverage of the FORM the code is actually written in is the whole
    load-bearing property of an authoring-time gate.

    Deliberately regex, not shlex: shlex.split mangles heredoc bodies (that is
    why extract_inline_python documents avoiding regex for ITS job — the two
    extractors want opposite tools). Fail-open on anything unparseable.
    """
    if not command or "<<" not in command:
        return []
    out: list[str] = []
    try:
        for m in _HEREDOC_RE.finditer(command):
            delim = m.group(1) or m.group(2) or m.group(3)
            if not delim:
                continue
            body = _heredoc_body(command, m.end(), delim)
            if body:
                out.append(body)
    except Exception:
        return []   # never block on an extractor bug
    return out


def extract_heredoc_to_py_file(command: str) -> list[str]:
    """Return every heredoc body being WRITTEN INTO a ``.py`` file.

    THE THIRD AUTHORING ROUTE (g-115-3467, demonstrated live 2026-07-27 and
    re-measured still-open 2026-08-28). The same argv was BLOCKED as
    ``py -3 - <<PY`` and EXECUTED as ``cat > scratch.py <<PY; py -3 scratch.py``
    — neither guard-580 layer saw the second: a session-scratch file is neither
    inline nor committed.

    WHY THE DESTINATION AND NOT THE CONSUMER. The set of commands that can
    consume a heredoc is unbounded, so matching `cat >` would catch the
    demonstrated shape while reading like class coverage. Every such command
    must NAME its destination on the opener line, so the destination is the
    bounded half and keying on it covers `cat`, `sed`, `dd`, `tee` and whatever
    comes next.

    WHY NOT SCAN EVERY HEREDOC AND LET THE AST DECIDE. Because a deliberate
    prior decision says otherwise: `cat > f.txt` carrying a bare-bash argv is
    APPROVED and pinned by test ("a NON-python heredoc must not be scanned as
    python"). That case parses as Python and WOULD be flagged, so an
    AST-only filter silently reverses it. This reconciles with the module
    docstring's "scope globs are NOT applied": INLINE code has no path, so it
    is scanned unconditionally; a heredoc-to-file HAS one, and it is the
    signal that separates authoring Python from writing text that resembles it.

    NOT COVERED, deliberately and stated rather than implied: a Python script
    that writes another Python script (destination is not on the opener line);
    write-then-rename (`cat > x.tmp ...; mv x.tmp x.py`); and the Write/Edit
    tool, which never reaches this PreToolUse[Bash] hook at all (world scripts written
    that way are advised on by evaluate_write, g-378-17797).
    """
    if not command or "<<" not in command or ".py" not in command:
        return []
    out: list[str] = []
    try:
        for m in _HEREDOC_ANY_RE.finditer(command):
            delim = m.group(1) or m.group(2) or m.group(3)
            if not delim:
                continue
            line_start = command.rfind("\n", 0, m.start()) + 1
            line_end = command.find("\n", m.start())
            if line_end == -1:
                line_end = len(command)
            # Redirect may sit on EITHER side of the opener, so scan the whole
            # opener line: `cat > x.py <<EOF` and `cat <<EOF > x.py` both count.
            if not _PY_DEST_RE.search(command[line_start:line_end]):
                continue
            body = _heredoc_body(command, m.end(), delim)
            if body:
                out.append(body)
    except Exception:
        return []   # never block on an extractor bug
    return out


ADVISORY_TEMPLATE = (
    "ADVISORY from bare-bash-authoring-gate (guard-580): this write adds a bare \"bash\" "
    "argv[0] to a world script ({name}); the write proceeds.\n\n"
    "{findings}\n\n"
    "On win32 a bare \"bash\" resolves to the System32 WSL launcher and can block forever, "
    "and shutil.which(\"bash\") yields the raw MSYS binary, a last-resort fallback only. "
    "The world domain suite goes red on the spawned shape.\n\n"
    "Fix — pass the resolved BASH constant as argv[0]:\n"
    "  in a script: a _resolve_bash() copy of resolve_bash() in core/scripts/_runtime_bash.py, "
    "then _BASH = _resolve_bash(); subprocess.run([_BASH, Path(p).as_posix(), ...])\n"
    "  in a test:   copy _resolve_bash() from scripts/tests/test_agent_inbox_lanes.py\n"
    "  never str(Path) for the script path (guard-581).\n\n"
    "An argv that is never spawned (a fake-runner stub) needs no change. POSIX-only by design: "
    "'# allow-bare-bash: <reason>' on the line, or in a script's header for the whole file "
    "(the tests-directory detector reads neither)."
)


def _world_script(file_path):
    """``file_path`` as a Path when it is a ``.py`` under ``$WORLD_PATH/scripts``, else None."""
    if not isinstance(file_path, str) or not file_path.endswith(".py") or "scripts" not in file_path:
        return None
    from _paths import WORLD_DIR  # imported here: only a .py under a scripts/ dir pays for it

    if not WORLD_DIR:
        return None
    target = Path(file_path).resolve()
    try:
        target.relative_to(Path(WORLD_DIR, "scripts").resolve())
    except ValueError:
        return None
    return target


def _text_after(tool_name, tool_input, before):
    """The file's text once the write lands. An edit whose old_string is absent fails anyway."""
    if tool_name == "Write":
        return tool_input.get("content") or ""
    edits = [tool_input] if tool_name == "Edit" else tool_input.get("edits") or []
    after = before
    for edit in edits:
        old, new = edit.get("old_string") or "", edit.get("new_string") or ""
        if not old:
            after = after or new
            continue
        after = after.replace(old, new, -1 if edit.get("replace_all") else 1)
    return after


def _added_hits(engine, before, after):
    """Hits in ``after`` that ``before`` did not already hold, matched on (form, line text) so
    that a hit which only moved is not new (g-378-17797). Raises SyntaxError when ``after`` does
    not parse."""

    def keyed(src):
        lines = src.splitlines()
        return [
            ((form, lines[n - 1].strip()), (n, form, detail))
            for n, form, detail in engine.scan_source(src, "<write>", extended=True)
        ]

    new = keyed(after)
    try:
        old = Counter(key for key, _ in keyed(before))
    except SyntaxError:
        old = Counter()
    added = []
    for key, hit in new:
        if old[key]:
            old[key] -= 1
        else:
            added.append(hit)
    return added


# A world script declares itself POSIX-only with this marker in its header; the world scripts
# detector then skips the whole file, so the advisory does too. The tests detector reads no marker.
_HEADER_MARKER = re.compile(r"#\s*allow-bare-bash:\s*\S")


def _declared_posix_only(target, text):
    return target.parent.name != "tests" and any(_HEADER_MARKER.search(ln) for ln in text.splitlines()[:5])


def evaluate_write(tool_name, tool_input):
    """Advisory for a Write / Edit / MultiEdit of a world script. PASS_RESULT otherwise.
    The advisory's ``allow`` also skips a permission prompt; no constitutional-anchor
    file lives under ``world/scripts``."""
    try:
        target = _world_script(tool_input.get("file_path"))
        if target is None:
            return PASS_RESULT
        engine = _load_engine()
        if engine is None:
            _log("fail_open", path="engine_unavailable")
            return None
        before = target.read_text(encoding="utf-8") if target.is_file() else ""
        after = _text_after(tool_name, tool_input, before)
        hits = [] if _declared_posix_only(target, after) else _added_hits(engine, before, after)
    except SyntaxError:
        return PASS_RESULT  # a file that does not parse is not this gate's finding
    except Exception as exc:
        _log("fail_open", path="write_scan_raised", error=repr(exc)[:200])
        return None
    if not hits:
        return PASS_RESULT
    findings = "\n".join(f"  line {n} [{form}] {detail}" for n, form, detail in hits)
    _log("pass", path="world_script_advisory", form="; ".join(f"{n}:{form}" for n, form, _ in hits)[:200])
    return advisory_result(ADVISORY_TEMPLATE.format(name=target.name, findings=findings))


def evaluate(payload, env):
    """The gate's verdict for one PreToolUse payload, as hook_helpers.finish takes it ().
    None when the detection engine could not judge the command."""
    if not isinstance(payload, dict):
        return PASS_RESULT
    if payload.get("tool_name") in ("Write", "Edit", "MultiEdit"):
        write_input = payload.get("tool_input")
        return evaluate_write(payload["tool_name"], write_input) if isinstance(write_input, dict) else PASS_RESULT
    if payload.get("tool_name") != "Bash":
        return PASS_RESULT

    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return PASS_RESULT
    command = tool_input.get("command")
    if not isinstance(command, str) or not command:
        return PASS_RESULT

    snippets = (
        extract_inline_python(command)
        + extract_heredoc_python(command)
        + extract_heredoc_to_py_file(command)
    )
    # An interpreter-fed heredoc that ALSO redirects to a .py file matches both
    # heredoc extractors; dedupe so one violation is reported once.
    snippets = list(dict.fromkeys(snippets))
    if not snippets:
        return PASS_RESULT

    engine = _load_engine()
    if engine is None:
        # SILENT-BREAKAGE PATH. Inline Python was present and extracted, but the
        # detection engine could not be loaded, so the command is approved
        # WITHOUT having been checked. Indistinguishable from a clean approval
        # unless it is recorded (guard-502's rationale: a branch with no record
        # reads identically to "gate never ran").
        _log("fail_open", path="engine_unavailable")
        return None

    findings: list[str] = []
    for src in snippets:
        try:
            hits = engine.scan_source(src, "<inline>")
        except SyntaxError:
            continue  # fragment / not standalone-parseable — approve
        except Exception as exc:
            # SILENT-BREAKAGE PATH, same class as engine_unavailable: the
            # detector threw, so this payload was never actually scanned.
            _log("fail_open", path="scan_source_raised", error=repr(exc)[:200])
            return None
        for lineno, form, detail in hits:
            findings.append(f"  line {lineno} [{form}] {detail}")

    if findings:
        _log("block", path="bare_bash_argv_found",
             form="; ".join(f.strip() for f in findings)[:200])
        return deny_result(DENY_TEMPLATE.format(findings="\n".join(findings)))
    return PASS_RESULT


def main() -> None:
    finish(evaluate(stdin_json_or_approve(), os.environ))


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        # Bottom catch-all: a broken hook must never block legitimate work.
        pass
