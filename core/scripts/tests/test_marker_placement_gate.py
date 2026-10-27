"""Tests for core/scripts/marker-placement-gate.py, the prose-class refusal ( outcome 3).

A NEW opt-out marker in core/scripts (.py/.sh) or in a core/config markdown
document (outside conventions/) is judged on what it would HIDE:
  - no blocklist hit survives once the marker lines are removed -> refused;
  - every surviving hit is prose (a comment, a docstring, markdown outside a
    code fence) -> refused;
  - a hit in code or data (a string, a regex, a fence) -> allowed.

Outcome pins (g-115-10050 outcome 3):
  - test_refuses_a_new_marker_that_only_excuses_prose: the REFUSAL, end to end
    through the real script;
  - test_allows_a_new_marker_that_excuses_a_functional_string: the ALLOW, same
    route, same file, one code line different.

Every term here is a synthetic stand-in, and the project root the gate sees is a
temp copy with its own blocklist (rb-1939): nothing below depends on the live
blocklist except the one test that says so. Marker lines are built from
MARKER_TOKEN at run time, so this file never claims the exemption itself.
"""
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(SCRIPTS))
import _domain_leak_marker as M  # noqa: E402

TERMS = ("acme-widget", "Zeta")
MARK = "# " + M.MARKER_TOKEN + " rationale"
HTML_MARK = "<!-- " + M.MARKER_TOKEN + " rationale -->"
OVERRIDE = 'MARKER_PLACEMENT_OVERRIDE="measured: the regex must match it"'
GATE_FILES = (
    "marker-placement-gate.py",
    "hook_helpers.py",
    "_stdio.py",
    "_domain_leak_marker.py",
    "_domain_terms.py",
    "_peer_registry.py",
)


def text(*lines):
    return "\n".join(lines) + "\n"


def _fake_root(base, blocklist=True):
    root = Path(base) / "proj"
    (root / "core" / "config").mkdir(parents=True, exist_ok=True)
    (root / "core" / "scripts" / "tests").mkdir(parents=True, exist_ok=True)
    if blocklist:
        (root / "core" / "config" / "domain-term-blocklist.txt").write_text(
            "# synthetic terms\n" + "\n".join(TERMS) + "\n", encoding="utf-8"
        )
    return root


@pytest.fixture(scope="module")
def gate():
    spec = importlib.util.spec_from_file_location("marker_placement_gate_under_test", SCRIPTS / "marker-placement-gate.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def root(tmp_path, gate, monkeypatch):
    r = _fake_root(tmp_path)
    monkeypatch.setattr(gate, "PROJECT_ROOT", r)
    return r


@pytest.fixture
def pattern(gate, root):
    pat = gate._term_pattern()
    assert pat is not None
    return pat


@pytest.fixture
def mirror(tmp_path):
    """A temp project that carries its OWN copy of the gate, so the real script
    runs end to end against a synthetic blocklist."""
    r = _fake_root(tmp_path)
    for name in GATE_FILES:
        shutil.copy(SCRIPTS / name, r / "core" / "scripts" / name)
    return r


def run_gate(root, tool_name, tool_input):
    proc = subprocess.run(
        [sys.executable, str(root / "core" / "scripts" / "marker-placement-gate.py")],
        input=json.dumps({"tool_name": tool_name, "tool_input": tool_input}),
        capture_output=True,
        text=True,
        timeout=60,
    )
    out = json.loads(proc.stdout)["hookSpecificOutput"] if proc.stdout.strip() else None
    return proc.returncode, out, proc.stderr


def write_payload(root, rel, content):
    return "Write", {"file_path": str(root / rel), "content": content}


# --------------------------------------------------------------------------
# Outcome pins: one refusal, one allow, through the real script
# --------------------------------------------------------------------------


def test_refuses_a_new_marker_that_only_excuses_prose(mirror):
    body = text(MARK, "import os", "# the acme-widget bridge is described here")
    rc, out, _ = run_gate(mirror, *write_payload(mirror, "core/scripts/new_tool.py", body))
    assert rc == 0
    assert out["permissionDecision"] == "deny"
    assert "prose class" in out["permissionDecisionReason"]
    assert "core/scripts/new_tool.py" in out["permissionDecisionReason"]


def test_allows_a_new_marker_that_excuses_a_functional_string(mirror):
    body = text(MARK, "import os", "# the acme-widget bridge is described here", 'BRIDGE = "acme-widget"')
    rc, out, _ = run_gate(mirror, *write_payload(mirror, "core/scripts/new_tool.py", body))
    assert (rc, out) == (0, None)


# --------------------------------------------------------------------------
# Classification matrix: where a hit sits decides the verdict
# --------------------------------------------------------------------------

PY_CASES = {
    "comment-only": (text("import os", "# note about acme-widget", "x = 1"), "prose-only"),
    "module-docstring": (text('"""About acme-widget."""', "x = 1"), "prose-only"),
    "function-docstring": (text("def f():", '    """About acme-widget."""', "    return 1"), "prose-only"),
    "class-docstring": (text("class C:", '    """About acme-widget."""', "    x = 1"), "prose-only"),
    "trailing-comment": (text("x = 1  # acme-widget"), "prose-only"),
    "string-literal": (text('URL = "acme-widget"'), "functional"),
    "regex-literal": (text("import re", 'RX = re.compile(r"acme-widget")'), "functional"),
    "fstring": (text('name = "a"', 'msg = f"{name} acme-widget"'), "functional"),
    "comment-and-code-on-one-line": (text('x = "acme-widget"  # acme-widget'), "functional"),
    "hash-inside-a-string": (text('x = "# acme-widget"'), "functional"),
    "comment-then-string": (text("# acme-widget", 'x = "acme-widget"'), "functional"),
    "bare-string-statement-is-data": (text("x = 1", '"acme-widget"'), "functional"),
    "multiline-string-assignment": (text('X = """', "acme-widget", '"""'), "functional"),
    "identifier": (text("Zeta = 1"), "functional"),
    "word-boundary-underscore": (text("Zeta_x = 1"), "hides-nothing"),
    "no-hit": (text("x = 1"), "hides-nothing"),
    "unparseable": (text("def (:", "# acme-widget"), "unmeasured"),
}

SH_CASES = {
    "full-line-comment": (text("#!/usr/bin/env bash", "# acme-widget"), "prose-only"),
    "trailing-comment": (text("echo hi  # acme-widget"), "prose-only"),
    "after-semicolon": (text("echo hi;# acme-widget"), "prose-only"),
    "hash-in-double-quotes": (text('echo "# acme-widget"'), "functional"),
    "hash-in-single-quotes": (text("echo 'a # acme-widget'"), "functional"),
    "apostrophe-in-double-quotes-then-comment": (text('echo "it\'s" # acme-widget'), "prose-only"),
    "dollar-hash-is-not-a-comment": (text("echo $# acme-widget"), "functional"),
    "heredoc-body-is-data": (text("cat <<'EOF'", "acme-widget", "EOF"), "functional"),
    "plain-command": (text("grep acme-widget file"), "functional"),
    "code-hit-before-a-trailing-comment": (text("echo acme-widget  # note"), "functional"),
    "code-hit-and-comment-hit-on-one-line": (text("echo acme-widget  # acme-widget"), "functional"),
    "no-hit": (text("echo hi"), "hides-nothing"),
}

MD_CASES = {
    "prose": (text("Prose about acme-widget."), "prose-only"),
    "inline-code-is-prose": (text("The `acme-widget` call."), "prose-only"),
    "backtick-fence": (text("```", "acme-widget", "```"), "functional"),
    "tilde-fence-with-info": (text("~~~sh", "acme-widget", "~~~"), "functional"),
    "hit-after-the-fence-closes": (text("```", "x", "```", "acme-widget after"), "prose-only"),
    "unclosed-fence-runs-to-the-end": (text("```", "acme-widget"), "functional"),
    "longer-outer-fence": (text("````", "```", "acme-widget", "```", "````"), "functional"),
    "front-matter-is-prose": (text("---", "title: acme-widget", "---"), "prose-only"),
    "no-hit": (text("```python", "x = 1", "```", "text"), "hides-nothing"),
}


def _verdict(gate, pattern, rel, body):
    return gate.prose_class_verdict(rel, gate.blank_marker_lines(body), pattern)[0]


@pytest.mark.parametrize("case", PY_CASES)
def test_python_hit_position_decides_the_verdict(gate, pattern, case):
    body, expected = PY_CASES[case]
    assert _verdict(gate, pattern, "core/scripts/x.py", MARK + "\n" + body) == expected


@pytest.mark.parametrize("case", SH_CASES)
def test_shell_hit_position_decides_the_verdict(gate, pattern, case):
    body, expected = SH_CASES[case]
    assert _verdict(gate, pattern, "core/scripts/x.sh", MARK + "\n" + body) == expected


@pytest.mark.parametrize("case", MD_CASES)
def test_markdown_hit_position_decides_the_verdict(gate, pattern, case):
    body, expected = MD_CASES[case]
    assert _verdict(gate, pattern, "core/config/x.md", HTML_MARK + "\n" + body) == expected


def test_verdict_names_the_lines_that_decided_it(gate, pattern):
    body = text("a = 1", "# acme-widget", "b = 2", "# Zeta")
    assert gate.prose_class_verdict("core/scripts/x.py", body, pattern) == ("prose-only", [2, 4])
    body = text("a = 1", "# acme-widget", 'b = "Zeta"')
    assert gate.prose_class_verdict("core/scripts/x.py", body, pattern) == ("functional", [3])


# --------------------------------------------------------------------------
# The marker's own lines are not evidence
# --------------------------------------------------------------------------


def test_a_marker_rationale_naming_the_term_hides_nothing(gate, pattern):
    body = text("# " + M.MARKER_TOKEN + " the acme-widget bridge", "x = 1")
    assert _verdict(gate, pattern, "core/scripts/x.py", body) == "hides-nothing"


def test_a_refusal_never_blames_the_marker_line_itself(mirror):
    body = text("# " + M.MARKER_TOKEN + " the acme-widget bridge", "x = 1")
    rc, out, _ = run_gate(mirror, *write_payload(mirror, "core/scripts/new_tool.py", body))
    assert (rc, out["permissionDecision"]) == (0, "deny")
    assert "has no whole-word hit" in out["permissionDecisionReason"]
    assert "sits in prose" not in out["permissionDecisionReason"]


def test_blanking_keeps_every_other_line_where_it_was(gate):
    body = text("a", MARK, "b", HTML_MARK, "c")
    blanked = gate.blank_marker_lines(body).split("\n")
    assert blanked == ["a", "", "b", "", "c", ""]


def test_a_multiline_html_marker_is_blanked_through_its_closing_arrow(gate):
    body = text("<!-- " + M.MARKER_TOKEN + " a long", "rationale naming acme-widget -->", "after")
    assert gate.blank_marker_lines(body).split("\n") == ["", "", "after", ""]


def test_prose_that_merely_mentions_the_marker_is_not_blanked(gate):
    line = "Use the `" + M.MARKER_TOKEN + "` marker to opt out."
    assert gate.blank_marker_lines(line) == line


# --------------------------------------------------------------------------
# Scope: which paths are judged on what they hide
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rel, expected",
    [
        ("core/scripts/a.py", True),
        ("core/scripts/a.sh", True),
        ("core/scripts/tests/test_a.py", True),
        ("core/scripts/gates/a.py", True),
        ("core/config/a.md", True),
        ("core/config/rationale/a.md", True),
        ("core/scripts\\a.py", True),
        ("core/config/conventions/a.md", False),  # IN_SCOPE_PATTERNS refuses any marker there
        ("core/scripts/a.md", False),
        ("core/scripts/a.yaml", False),
        ("core/config/a.yaml", False),
        (".claude/rules/a.md", False),
        (".claude/skills/a/SKILL.md", False),
        ("mind_api/src/a.py", False),
        ("world/a.md", False),
    ],
)
def test_prose_class_scope(gate, rel, expected):
    assert gate.prose_class_scope(rel) is expected


def test_an_allowlisted_file_is_outside_the_prose_class(gate, monkeypatch):
    rel = "core/scripts/documents_the_marker.py"
    assert gate.prose_class_scope(rel) is True
    monkeypatch.setattr(gate, "ALLOWLIST", gate.ALLOWLIST | {rel})
    assert gate.prose_class_scope(rel) is False


# --------------------------------------------------------------------------
# Only a NEW marker is judged
# --------------------------------------------------------------------------


def _decide(gate, capsys, rel, path, tool_name, tool_input):
    try:
        gate.check_prose_class(rel, str(path), tool_name, tool_input)
    except SystemExit:
        pass
    out = capsys.readouterr().out
    if not out.strip():
        return "allow", ""
    hso = json.loads(out)["hookSpecificOutput"]
    return hso["permissionDecision"], hso["permissionDecisionReason"]


def test_editing_a_file_that_already_opted_out_is_not_a_new_marker(gate, root, capsys):
    path = root / "core" / "scripts" / "old.py"
    path.write_text(text(MARK, "# acme-widget", "x = 1"), encoding="utf-8")
    ti = {"file_path": str(path), "old_string": "x = 1", "new_string": text("x = 2", MARK)}
    assert _decide(gate, capsys, "core/scripts/old.py", path, "Edit", ti)[0] == "allow"


def test_rewriting_a_marked_file_with_write_is_not_a_new_marker(gate, root, capsys):
    path = root / "core" / "scripts" / "old.py"
    path.write_text(text(MARK, "x = 1"), encoding="utf-8")
    ti = {"file_path": str(path), "content": text(MARK, "# acme-widget", "x = 2")}
    assert _decide(gate, capsys, "core/scripts/old.py", path, "Write", ti)[0] == "allow"


def test_an_edit_that_adds_the_marker_to_an_existing_file_is_judged(gate, root, capsys):
    path = root / "core" / "scripts" / "plain.py"
    path.write_text(text("import os", "# acme-widget"), encoding="utf-8")
    ti = {"file_path": str(path), "old_string": "import os", "new_string": "import os\n" + MARK}
    decision, reason = _decide(gate, capsys, "core/scripts/plain.py", path, "Edit", ti)
    assert decision == "deny"
    assert "(line 3)" in reason  # the marker took line 2; the comment it would excuse is line 3


def test_multiedit_is_applied_in_order(gate, root, capsys):
    path = root / "core" / "scripts" / "plain.py"
    path.write_text(text("import os"), encoding="utf-8")
    edits = [
        {"old_string": "import os", "new_string": text("import os", "MARKER_HERE")},
        {"old_string": "MARKER_HERE", "new_string": text(MARK, "# acme-widget")},
    ]
    ti = {"file_path": str(path), "edits": edits}
    assert _decide(gate, capsys, "core/scripts/plain.py", path, "MultiEdit", ti)[0] == "deny"


@pytest.mark.parametrize(
    "ti",
    [
        {"old_string": "not in the file", "new_string": text(MARK, "# acme-widget")},
        {"old_string": "dup", "new_string": text(MARK, "# acme-widget")},
    ],
    ids=["no-match", "ambiguous-without-replace_all"],
)
def test_an_edit_the_tool_itself_would_refuse_is_not_judged(gate, root, capsys, ti):
    path = root / "core" / "scripts" / "plain.py"
    path.write_text(text("dup", "dup"), encoding="utf-8")
    ti = {"file_path": str(path), **ti}
    assert _decide(gate, capsys, "core/scripts/plain.py", path, "Edit", ti)[0] == "allow"


def test_replace_all_counts_as_an_applicable_edit(gate, root, capsys):
    path = root / "core" / "scripts" / "plain.py"
    path.write_text(text("dup", "dup"), encoding="utf-8")
    ti = {"file_path": str(path), "old_string": "dup", "new_string": text(MARK, "# acme-widget"), "replace_all": True}
    assert _decide(gate, capsys, "core/scripts/plain.py", path, "Edit", ti)[0] == "deny"


def test_a_payload_that_does_not_claim_the_exemption_is_never_read_from_disk(gate, root, capsys, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("simulate_edit must not run for a payload without a marker")

    monkeypatch.setattr(gate, "simulate_edit", boom)
    path = root / "core" / "scripts" / "plain.py"
    ti = {"file_path": str(path), "content": text("x = 1", "# acme-widget")}
    assert _decide(gate, capsys, "core/scripts/plain.py", path, "Write", ti)[0] == "allow"


def test_a_file_over_the_size_bound_is_not_scanned(gate, root, capsys, monkeypatch):
    monkeypatch.setattr(gate, "MAX_SCAN_CHARS", 10)
    path = root / "core" / "scripts" / "big.py"
    ti = {"file_path": str(path), "content": text(MARK, "# acme-widget", "x = 1")}
    assert _decide(gate, capsys, "core/scripts/big.py", path, "Write", ti)[0] == "allow"


# --------------------------------------------------------------------------
# Override and fail-open
# --------------------------------------------------------------------------


def test_an_override_allows_a_prose_marker(gate, root, capsys):
    path = root / "core" / "scripts" / "new.py"
    ti = {"file_path": str(path), "content": text(MARK, "# " + OVERRIDE, "# acme-widget")}
    assert _decide(gate, capsys, "core/scripts/new.py", path, "Write", ti)[0] == "allow"


def test_the_override_reason_reaches_stderr(mirror):
    body = text(MARK, "# " + OVERRIDE, "# acme-widget")
    rc, out, err = run_gate(mirror, *write_payload(mirror, "core/scripts/new.py", body))
    assert (rc, out) == (0, None)
    assert "OVERRIDE accepted for core/scripts/new.py: measured: the regex must match it" in err


def test_an_unreadable_blocklist_allows_loudly(tmp_path):
    r = _fake_root(tmp_path, blocklist=False)
    for name in GATE_FILES:
        shutil.copy(SCRIPTS / name, r / "core" / "scripts" / name)
    body = text(MARK, "# acme-widget")
    rc, out, _ = run_gate(r, *write_payload(r, "core/scripts/new.py", body))
    assert rc == 0
    assert out["permissionDecision"] == "allow"
    assert "UNCHECKED" in out["permissionDecisionReason"]


def test_unparseable_python_allows_loudly(mirror):
    body = text(MARK, "def (:", "# acme-widget")
    rc, out, _ = run_gate(mirror, *write_payload(mirror, "core/scripts/new.py", body))
    assert rc == 0
    assert out["permissionDecision"] == "allow"
    assert "UNCHECKED" in out["permissionDecisionReason"]


def test_a_bug_inside_the_new_check_allows_the_edit_but_says_so(gate, root, monkeypatch, capsys):
    def boom(*a, **k):
        raise RuntimeError("bug in the check")

    monkeypatch.setattr(gate, "check_prose_class", boom)
    path = root / "core" / "scripts" / "new.py"
    payload = {"tool_name": "Write", "tool_input": {"file_path": str(path), "content": MARK}}
    monkeypatch.setattr(gate, "stdin_json_or_approve", lambda: payload)
    with pytest.raises(SystemExit) as ex:
        gate.main()
    assert ex.value.code == 0
    hso = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert hso["permissionDecision"] == "allow"  # a gate bug must never block the edit
    assert "RuntimeError" in hso["permissionDecisionReason"] and "UNCHECKED" in hso["permissionDecisionReason"]


def test_a_bug_in_the_unrelated_part_of_the_gate_still_fails_open_silently(gate, root, monkeypatch, capsys):
    monkeypatch.setattr(gate, "repo_relative", lambda p: (_ for _ in ()).throw(RuntimeError("boom")))
    payload = {"tool_name": "Write", "tool_input": {"file_path": "x", "content": MARK}}
    monkeypatch.setattr(gate, "stdin_json_or_approve", lambda: payload)
    with pytest.raises(SystemExit) as ex:
        gate.main()
    assert ex.value.code == 0
    assert capsys.readouterr().out == ""


# --------------------------------------------------------------------------
# The refusal text
# --------------------------------------------------------------------------


@pytest.mark.parametrize("verdict, lines", [("hides-nothing", []), ("prose-only", [3]), ("prose-only", list(range(1, 20)))])
def test_denial_text_names_the_remedy_and_is_not_itself_a_claim(gate, verdict, lines):
    reason = gate.prose_class_denial("core/scripts/x.py", verdict, lines)
    # guard-2237: a gate's remedy text is copied as if sanctioned, so it must satisfy the sibling checks.
    assert not M.claims_exemption(reason)
    assert 'MARKER_PLACEMENT_OVERRIDE="' in reason
    assert "genericize" in reason and "`world/`" in reason
    assert "Do not add a string to the code only to get past this check" in reason


def test_denial_text_pluralizes_and_truncates_the_line_list(gate):
    assert "(line 3)" in gate.prose_class_denial("core/scripts/x.py", "prose-only", [3])
    many = gate.prose_class_denial("core/scripts/x.py", "prose-only", list(range(1, 20)))
    assert "(lines 1, 2, 3, 4, 5, 6, 7, 8, ...)" in many


# --------------------------------------------------------------------------
# The pre-existing placement refusals are unchanged
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rel",
    [".claude/skills/some-skill/SKILL.md", "core/config/conventions/some-convention.md"],
)
def test_skill_and_convention_placement_is_still_refused(mirror, rel):
    rc, out, _ = run_gate(mirror, *write_payload(mirror, rel, text("---", HTML_MARK if rel.endswith("md") else MARK)))
    assert rc == 0
    assert out["permissionDecision"] == "deny"
    reason = out["permissionDecisionReason"]
    assert reason.startswith("REFUSED: marker-placement gate.\n")
    assert "prose class" not in reason
    assert "genericize examples" in reason


@pytest.mark.parametrize(
    "rel",
    [
        ".claude/skills/seed/SKILL.md",
        ".claude/skills/verify-learning/SKILL.md",
        "core/config/conventions/learning-routing.md",
        ".claude/rules/some-rule.md",
        "world/conventions/x.md",
    ],
)
def test_allowlisted_and_out_of_scope_paths_are_untouched(mirror, rel):
    rc, out, _ = run_gate(mirror, *write_payload(mirror, rel, text(MARK, "# acme-widget")))
    assert (rc, out) == (0, None)


# --------------------------------------------------------------------------
# Drift pins: the gate's matcher is the scanner's matcher
# --------------------------------------------------------------------------

GREP = shutil.which("grep")


@pytest.mark.skipif(GREP is None, reason="grep is not on PATH")
def test_term_matcher_selects_the_same_lines_as_grep_w(gate, pattern, tmp_path):
    """domain-leak-check.sh finds hits with `grep -rnw <term>`; the gate
    re-implements that in python, so the two are compared on the boundary cases."""
    lines = [
        "acme-widget", "x acme-widget y", "acme-widget_x", "_acme-widget", "acme-widgets", "ACME-WIDGET",
        "Acme-widget", "acme-widget-x", "1acme-widget", "(acme-widget)", '"acme-widget"', "acme-widget.",
        "Zeta", "Zetas", "zeta", "Zeta_", "a Zeta, b", "xZeta", "acme-widgetZeta", "tab\tZeta", "no match here",
    ]
    f = tmp_path / "lines.txt"
    f.write_text("\n".join(lines) + "\n", encoding="utf-8")
    by_grep = set()
    for term in TERMS:
        proc = subprocess.run([GREP, "-nw", "--", term, str(f)], capture_output=True, text=True)
        by_grep |= {int(row.split(":", 1)[0]) for row in proc.stdout.splitlines()}
    by_gate = {n for n, line in enumerate(lines, 1) if pattern.search(line)}
    assert by_gate == by_grep


def test_live_blocklist_terms_are_plain_whole_word_literals():
    """The gate matches each term as a literal; the scanner hands the same term
    to grep as a basic regex. The two agree only while no term carries a regex
    metacharacter or starts/ends on a non-word character. Counts only: the
    terms themselves stay out of the failure message."""
    import _domain_terms as T

    odd = [
        t for t in T.effective_terms(REPO)
        if re.search(r"[.\[\]*^$\\]", t) or not re.match(r"\w", t[0]) or not re.match(r"\w", t[-1])
    ]
    assert not odd, (
        f"{len(odd)} blocklist term(s) are no longer plain whole-word literals; "
        "marker-placement-gate.py's matcher now differs from `grep -nw`. Escape or translate them in _term_pattern."
    )
