#!/usr/bin/env python3
"""Marker-placement gate (Phase 5.7 of publication-cleanup-plan.md).

Refuses Edit/Write/MultiEdit on `.claude/skills/*/SKILL.md` and
`core/config/conventions/*.md` files that INTRODUCE a new
`domain-leak-exempt:` marker. Per the marker-restriction doctrine
documented in `.claude/rules/domain-free-examples.md` § "Marker
Restriction (per Phase 5)", these locations should genericize examples
rather than carry the marker.

Allowed: rule files (`.claude/rules/*.md`), script files (`.py`, `.sh`)
where domain strings are functional (regex patterns, fixtures, sentinels),
and SKILL.md / convention files that legitimately need the marker because
they DOCUMENT the marker itself (seed/SKILL.md scanner sentinels,
verify-learning/SKILL.md verify-check assertions, learning-routing.md
Layer C reference).

Prose class (g-115-10050): a NEW marker in `core/scripts/**` (.py/.sh) or in a
`core/config/**/*.md` document outside `conventions/` is judged on what it
would HIDE, not on how its rationale is worded. The file is scanned with the
marker lines removed; the marker is refused when no term of the effective
blocklist survives ("hides nothing") or every surviving hit is prose (a
comment, a docstring, markdown outside a code fence). A hit in code or data (a
string literal, a regex, a fenced block) keeps the marker legal: that is the
functional class. See `prose_class_verdict`.

Invoked by `.claude/settings.json` PreToolUse[Edit|Write|MultiEdit].
Reads tool input from stdin (Claude Code hook protocol).

Hook contract: exit 0 with empty stdout = approve. Structured JSON on
stdout (via hook_helpers.emit_deny) + exit 0 = deny. Any exit code != 0
is treated by Claude Code as a hook ERROR (fail-open) — NOT as a deny.
This is why we route deny through emit_deny, mirroring sibling gates
rule-vs-convention-gate.py and path-resolution-hook.py.

Override: include a string of the form `MARKER_PLACEMENT_OVERRIDE="<reason>"`
anywhere in the proposed edit content. The override is recorded to stderr
(visible in Claude Code's tool output panel) and the edit is approved.
Future tightening MAY log overrides to a ledger like
`world/blocker-gate-overrides.jsonl`.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    from hook_helpers import (
        PASS_RESULT,
        advisory_result,
        deny_result,
        extract_file_path,
        finish,
        stdin_json_or_approve,
    )
except Exception:
    # Helpers unavailable — fail open.
    sys.exit(0)


PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

# In-scope path patterns (relative to PROJECT_ROOT) — files where the
# marker should NOT appear without strong cause. The pattern matches the
# repo-relative path.
IN_SCOPE_PATTERNS = [
    r"^\.claude/skills/[^/]+/SKILL\.md$",
    r"^core/config/conventions/[^/]+\.md$",
]

# Files allowlisted by name — known-legitimate marker carriers in scope.
# Add entries here ONLY with strong cause:
#   - The file's primary purpose is to DOCUMENT the marker itself (so the
#     literal token must appear in prose / assertions).
#   - The file's content includes scanner sentinel patterns that would
#     misfire if transformed (seed/SKILL.md).
#
# This set MUST stay in sync with the ALLOWLIST array in
# core/scripts/domain-leak-check.sh. Both gates honor the same list.
ALLOWLIST = {
    ".claude/skills/seed/SKILL.md",  # scanner sentinel patterns, see fresh-eyes review 2026-05-19
    ".claude/skills/verify-learning/SKILL.md",  # documents the marker in verify-check assertions
    "core/config/conventions/learning-routing.md",  # documents the marker as Layer C in decision tree
    "core/config/conventions/domain-recipe-seed-purity.md",  # documents the marker in invariant 2 (D1 seed-purity convention)
}

# Anchored marker predicate, imported from the single source of truth
# (). MARKER_TOKEN stayed a bare substring here until 2026-09-20, so
# this gate refused an edit to any file that merely MENTIONED the marker in
# prose — and, symmetrically, a proposed body that only discussed it read as
# though it were claiming the exemption. The token must OPEN A COMMENT.
from _domain_leak_marker import MARKER_TOKEN, claims_exemption, line_claims_exemption  # noqa: E402

OVERRIDE_TOKEN = "MARKER_PLACEMENT_OVERRIDE="

# Files whose NEW marker is judged on what it hides (module docstring, "Prose
# class"). conventions/ is excluded: IN_SCOPE_PATTERNS already refuses a marker
# there outright, so a second, softer test would only blur that refusal.
PROSE_CLASS_PATTERNS = (
    r"^core/scripts/.+\.(?:py|sh)$",
    r"^core/config/(?!conventions/).+\.md$",
)

# Larger files (in characters) are not scanned: the gate runs before every
# Write/Edit and a bounded latency matters more than judging a huge file.
MAX_SCAN_CHARS = 2_000_000


def in_scope(rel_path: str) -> bool:
    rel = rel_path.replace("\\", "/")
    if rel in ALLOWLIST:
        return False
    return any(re.match(p, rel) for p in IN_SCOPE_PATTERNS)


def has_override(content: str) -> "str | None":
    """Return override reason if present, else None."""
    m = re.search(re.escape(OVERRIDE_TOKEN) + r'"([^"]+)"', content)
    if m:
        return m.group(1)
    return None


def repo_relative(abs_path: str) -> "str | None":
    try:
        return str(Path(abs_path).resolve().relative_to(PROJECT_ROOT)).replace("\\", "/")
    except (ValueError, OSError):
        return None


def _extract_proposed_content(tool_name: str, tool_input: dict) -> str:
    if not isinstance(tool_input, dict):
        return ""
    if tool_name == "Write":
        return tool_input.get("content", "") or ""
    if tool_name == "Edit":
        return tool_input.get("new_string", "") or ""
    if tool_name == "MultiEdit":
        edits = tool_input.get("edits", []) or []
        return "\n".join(
            (e.get("new_string", "") or "") for e in edits if isinstance(e, dict)
        )
    return ""


def prose_class_scope(rel_path: str) -> bool:
    rel = rel_path.replace("\\", "/")
    if rel in ALLOWLIST:  # a file whose purpose is to DOCUMENT the marker needs no per-edit case
        return False
    return any(re.match(p, rel) for p in PROSE_CLASS_PATTERNS)


def _apply_edit(text: str, old: str, new: str, replace_all: bool) -> "str | None":
    """The text one Edit leaves behind; None where the tool itself would refuse
    (no match, or an ambiguous match without replace_all)."""
    if old == "":
        return new if text == "" else None
    found = text.count(old)
    if found == 0 or (found > 1 and not replace_all):
        return None
    return text.replace(old, new) if replace_all else text.replace(old, new, 1)


def simulate_edit(tool_name: str, tool_input: dict, path: Path) -> "tuple[str, str] | None":
    """(before, after): the file's text now, and as the tool would leave it.
    None when that cannot be told; the caller then allows the edit."""
    try:
        before = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    except OSError:
        return None
    if len(before) > MAX_SCAN_CHARS:
        return None
    if tool_name == "Write":
        after = tool_input.get("content")
    else:
        edits = [tool_input] if tool_name == "Edit" else tool_input.get("edits")
        if not isinstance(edits, list):
            return None
        after = before
        for e in edits:
            old, new = (e.get("old_string"), e.get("new_string")) if isinstance(e, dict) else (None, None)
            if not isinstance(old, str) or not isinstance(new, str):
                return None
            after = _apply_edit(after, old, new, bool(e.get("replace_all")))
            if after is None:
                return None
    if not isinstance(after, str) or len(after) > MAX_SCAN_CHARS:
        return None
    return before, after


def _term_pattern() -> "re.Pattern | None":
    """Whole-word, case-sensitive matcher for the effective blocklist: what
    `grep -nw` does in domain-leak-check.sh (test_marker_placement_gate pins the
    equivalence). None when the list cannot be read."""
    try:
        from _domain_terms import effective_terms

        terms = sorted({t for t in effective_terms(PROJECT_ROOT) if t}, key=len, reverse=True)
    except Exception:
        return None
    if not terms:
        return None
    return re.compile(r"(?<!\w)(?:" + "|".join(re.escape(t) for t in terms) + r")(?!\w)")


def blank_marker_lines(text: str) -> str:
    """`text` with each marker line emptied (an HTML-comment marker through its
    closing arrow) and every other line and column untouched. A marker's own
    rationale often names the very term it excuses; that is no evidence the
    marker hides anything."""
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        if line_claims_exemption(lines[i]):
            last = i
            if lines[i].lstrip().startswith("<!--"):
                while last < len(lines) - 1 and "-->" not in lines[last]:
                    last += 1
            for k in range(i, last + 1):
                lines[k] = ""
            i = last
        i += 1
    return "\n".join(lines)


def _python_prose(text: str):
    """({line: [(start, end)]} for comments, [(first, last)] docstring line
    ranges); None when `text` does not parse."""
    import ast
    import io
    import tokenize

    try:
        tree = ast.parse(text)
        comments: dict = {}
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                comments.setdefault(tok.start[0], []).append((tok.start[1], tok.end[1]))
    except (SyntaxError, ValueError, tokenize.TokenError, RecursionError):
        return None
    docs = []
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and body:
            first = body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                docs.append((first.lineno, first.end_lineno))
    return comments, docs


def _shell_comment_start(line: str) -> int:
    """Column where a shell comment opens on `line`, else -1. Quote-aware, one
    line at a time: a `#` inside quotes, or glued to a word (`$#`, `${x#y}`),
    opens none (guard-1640). A quote left open across lines is not tracked, so
    a line inside a multi-line string that begins `#` reads as a comment."""
    quote = ""
    i = 0
    while i < len(line):
        ch = line[i]
        if ch == "\\" and quote != "'":
            i += 2
            continue
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "'\"":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1].isspace() or line[i - 1] in ";&|("):
            return i
        i += 1
    return -1


_FENCE_RX = re.compile(r"^[ \t]*(`{3,}|~{3,})")


def _fenced_lines(lines: list) -> set:
    """1-based numbers of the lines inside fenced code blocks (fences excluded)."""
    inside = set()
    fence = ""
    for n, line in enumerate(lines, 1):
        m = _FENCE_RX.match(line)
        if fence:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not line.strip().strip(fence[0]):
                fence = ""
            else:
                inside.add(n)
        elif m:
            fence = m.group(1)
    return inside


def _prose_test(suffix: str, text: str, lines: list):
    """A predicate (line, column) -> True when that position is prose; None when
    `text` cannot be classified."""
    if suffix == "py":
        marks = _python_prose(text)
        if marks is None:
            return None
        comments, docs = marks
        return lambda n, col: any(a <= n <= b for a, b in docs) or any(
            c0 <= col < c1 for c0, c1 in comments.get(n, ())
        )
    if suffix == "sh":
        def shell_prose(n: int, col: int) -> bool:
            start = _shell_comment_start(lines[n - 1])
            return start != -1 and col >= start

        return shell_prose
    fenced = _fenced_lines(lines)
    return lambda n, col: n not in fenced


def prose_class_verdict(rel_path: str, text: str, pattern) -> "tuple[str, list]":
    """Judge a file that carries a NEW marker. `text` is the post-edit file with
    the marker lines blanked. Returns (verdict, hit_lines):
      functional     a hit sits in code or data (a string, a regex, a fence): allow
      prose-only     hits exist and every one is prose: refuse
      hides-nothing  no hit at all: refuse
      unmeasured     the text could not be classified: allow, loudly
    """
    lines = text.split("\n")
    hits = [(n, m.start()) for n, line in enumerate(lines, 1) for m in pattern.finditer(line)]
    if not hits:
        return "hides-nothing", []
    is_prose = _prose_test(rel_path.rsplit(".", 1)[-1], text, lines)
    if is_prose is None:
        return "unmeasured", sorted({n for n, _ in hits})
    code = sorted({n for n, col in hits if not is_prose(n, col)})
    if code:
        return "functional", code
    return "prose-only", sorted({n for n, _ in hits})


def prose_class_denial(rel: str, verdict: str, lines: list) -> str:
    if verdict == "hides-nothing":
        why = (
            f"With the marker line removed, `{rel}` has no whole-word hit for any term of\n"
            "the effective blocklist, so the marker would hide nothing."
        )
    else:
        shown = ", ".join(str(n) for n in lines[:8]) + (", ..." if len(lines) > 8 else "")
        noun = "line" if len(lines) == 1 else "lines"
        why = (
            f"With the marker line removed, every blocklist hit in `{rel}` ({noun} {shown})\n"
            "sits in prose: a comment, a docstring, or markdown outside a code fence."
        )
    return (
        "REFUSED: marker-placement gate (prose class).\n\n"
        f"{why}\n\n"
        "The opt-out marker excuses a WHOLE FILE from the domain-leak scanner. It is\n"
        "reserved for strings that are FUNCTIONAL (a regex that must match them, a path\n"
        "literal, a test fixture), never for prose (`.claude/rules/domain-free-examples.md`\n"
        "§ 'Marker Restriction').\n\n"
        "Fix the file instead:\n"
        "  - genericize the wording (a text swap: 'agent-a', 'service-x', 'the framework'), or\n"
        "  - move the domain data out of the framework tree (`world/`).\n"
        "Do not add a string to the code only to get past this check: the scan reads what\n"
        "the file contains, and the marker would then excuse every prose hit beside it too.\n\n"
        "If a hit is functional in a way this scan cannot see, add\n"
        "  MARKER_PLACEMENT_OVERRIDE=\"<one-line justification>\"\n"
        "to your edit."
    )


def check_prose_class(rel: str, file_path: str, tool_name: str, tool_input: dict) -> "tuple | None":
    """The deny or advisory result for a NEW marker in a prose-class file, or an
    allow result carrying an override note; None to allow silently."""
    proposed = _extract_proposed_content(tool_name, tool_input)
    if not proposed or not claims_exemption(proposed):
        return None
    reason = has_override(proposed)
    if reason:
        return (0, "", f"[marker-placement-gate] OVERRIDE accepted for {rel}: {reason}\n")
    simulated = simulate_edit(tool_name, tool_input, Path(file_path))
    if simulated is None:
        return None
    before, after = simulated
    if claims_exemption(before) or not claims_exemption(after):
        return None  # not a NEW marker: the file already opted out, or the edit leaves none
    pattern = _term_pattern()
    if pattern is None:
        verdict, lines, detail = "unmeasured", [], "the effective blocklist could not be read"
    else:
        verdict, lines = prose_class_verdict(rel, blank_marker_lines(after), pattern)
        detail = "the Python text does not parse"
    if verdict == "unmeasured":
        return advisory_result(
            f"[marker-placement-gate] the new opt-out marker in {rel} was allowed UNCHECKED "
            f"({detail}). Confirm by hand that a string in code, not prose, needs it."
        )
    if verdict in ("hides-nothing", "prose-only"):
        return deny_result(prose_class_denial(rel, verdict, lines))
    return None


def evaluate(payload, env):
    """(exit_code, stdout, stderr) for one PreToolUse payload. The prose-class
    check reads the file being edited, so the caller must run on the box that
    makes the write."""
    data = payload
    if not isinstance(data, dict):
        return PASS_RESULT

    tool_name = data.get("tool_name", "")
    if tool_name not in ("Write", "Edit", "MultiEdit"):
        return PASS_RESULT

    tool_input = data.get("tool_input", {})
    file_path = extract_file_path(tool_input)
    if not file_path:
        return PASS_RESULT

    rel = repo_relative(file_path)
    if rel is None:
        return PASS_RESULT
    if not in_scope(rel):
        if prose_class_scope(rel):
            try:
                result = check_prose_class(rel, file_path, tool_name, tool_input)
                if result is not None:
                    return result
            except Exception as exc:
                # Never block on a gate bug, but never hide one either: a silent
                # allow would leave this check dead with nobody told (guard-3001).
                return advisory_result(
                    f"[marker-placement-gate] the prose-class check failed ({type(exc).__name__}: {exc}); "
                    f"any new opt-out marker in {rel} was allowed UNCHECKED."
                )
        return PASS_RESULT

    proposed = _extract_proposed_content(tool_name, tool_input)
    if not proposed:
        return PASS_RESULT

    # ANCHORED (): only a token that OPENS A COMMENT claims the
    # exemption, so prose that merely names the marker no longer trips this
    # gate. MARKER_TOKEN remains imported for the diagnostic text below.
    if not claims_exemption(proposed):
        return PASS_RESULT

    # Override path — approve, but surface the justification on stderr
    # so it's visible in tool output. Future tightening may log overrides.
    reason = has_override(proposed)
    if reason:
        return (0, "", f"[marker-placement-gate] OVERRIDE accepted for {rel}: {reason}\n")

    deny_reason = (
        f"REFUSED: marker-placement gate.\n\n"
        f"The write to `{rel}` would introduce a `domain-leak-exempt:` marker.\n\n"
        "Per `.claude/rules/domain-free-examples.md` § 'Marker Restriction':\n"
        "  - `.claude/skills/*/SKILL.md` and `core/config/conventions/*.md`\n"
        "    should genericize examples (use 'agent-a', 'service-x',\n"
        "    'the framework') rather than carry the marker.\n"
        "  - The marker is reserved for executable code (scripts/tests) where\n"
        "    domain strings are FUNCTIONAL (regex patterns, sentinel arrays,\n"
        "    test fixtures). It is NOT a license to keep domain examples in\n"
        "    rule or convention prose.\n\n"
        "If this file genuinely needs the marker (rare — e.g., verification-grep\n"
        "sentinels that must not be transformed, or a file whose purpose is to\n"
        "DOCUMENT the marker), add a string of the form:\n"
        "  MARKER_PLACEMENT_OVERRIDE=\"<one-line justification>\"\n"
        "to your edit. Permanent allowlist entries (no justification needed per\n"
        "edit) live in `core/scripts/marker-placement-gate.py` ALLOWLIST set —\n"
        "keep `core/scripts/domain-leak-check.sh` ALLOWLIST array in sync."
    )
    return deny_result(deny_reason)


def main():
    try:
        finish(evaluate(stdin_json_or_approve(), os.environ))
    except Exception:
        sys.exit(0)  # never block on a gate bug


if __name__ == "__main__":
    main()
