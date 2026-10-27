"""tree-growth-gate: a node near its Read cap grows by a topical child.

The gate binds when a knowledge-tree node would be at or over 0.8 of the Read
cap AFTER a Write/Edit/MultiEdit. There it refuses a write that grows the node at
all once the result is at or over the cap, that adds more than 600 bytes, or that
adds a dated section (the detector's append-section predicate). Everything else
passes.

Four test families:

  1. PINS -- the gate carries copies of two detector facts: the 0.8 ratio
     (tree.yaml pruning.distill_token_ratio) and the append-section predicate
     (tree.py _analyze_node_body). Each copy is only safe beside a test that
     compares it with its source (the pattern test_tree_write_fence_overcap.py
     uses for the fence's constants).
  2. BOTH BUCKETS (guard-4374) -- every refusal has a discriminating control
     that passes, asserted on the emitted PAYLOAD, never on a helper alone:
     guard-3803 records a gate whose predicate was right while it emitted
     nothing, because the bug was in composing the refusal.
  3. FAIL-OPEN -- a payload the gate cannot read, or an edit it cannot apply,
     approves with empty stdout (guard-141).
  4. WRAPPER -- the bash wrapper's fast path and its hand-off to python, run
     the way Claude Code runs it.
"""
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

from _bash_helpers import BASH  # noqa: E402

GATE_PY = SCRIPTS / "tree-growth-gate.py"
GATE_SH = SCRIPTS / "tree-growth-gate.sh"

_spec = importlib.util.spec_from_file_location("tree_growth_gate", GATE_PY)
G = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(G)

NODE_REL = "knowledge/tree/system/growth-demo.md"
HEAD = "---\ntopic: growth-demo\n---\n\n# Growth Demo\n\n## Verified Values (g-1-1, 2026-01-01)\n"
NEW_SECTION = "\n## Verified Values (g-1-2, 2026-10-21)\n- a new measurement\n"
# 0.8 x 25,000 tokens x 2.3 B/token = 46,000 bytes. 50,000 is in the band and
# under the cap; 1,000 is well under the band.
NEAR_BYTES = 50_000
UNDER_BYTES = 1_000


def _node(tmp_path, n_bytes, crlf=False, rel=NODE_REL):
    p = tmp_path / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    body = HEAD + "filler line of the oldest section\n" * 2
    lines = body.count("\n")
    pad = n_bytes - len(body) - (lines if crlf else 0)
    body += "x" * max(0, pad) + "\nEND\n"
    if crlf:
        body = body.replace("\n", "\r\n")
    p.write_bytes(body.encode("utf-8"))
    return p


def _edit(path, old="\nEND\n", new="\nEND\n" + NEW_SECTION):
    return {"tool_name": "Edit",
            "tool_input": {"file_path": str(path), "old_string": old, "new_string": new}}


def _run_py(payload):
    """The python body, fed a hook payload on stdin. Returns (rc, stdout)."""
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    r = subprocess.run([sys.executable, str(GATE_PY)], input=raw,
                       capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout.strip()


def _denied(out):
    spec = json.loads(out)["hookSpecificOutput"]
    assert spec["hookEventName"] == "PreToolUse"
    assert spec["permissionDecision"] == "deny"
    return spec["permissionDecisionReason"]


# ----------------------------------------------------------------------- pins


def test_near_cap_ratio_pins_tree_yaml():
    src = (REPO / "core/config/tree.yaml").read_text(encoding="utf-8")
    m = re.search(r"^\s*distill_token_ratio:\s*([0-9.]+)", src, re.MULTILINE)
    assert m, "tree.yaml no longer defines pruning.distill_token_ratio"
    assert float(m.group(1)) == G.NEAR_CAP_RATIO, (
        "tree-growth-gate NEAR_CAP_RATIO (%s) drifted from tree.yaml (%s)"
        % (G.NEAR_CAP_RATIO, m.group(1)))


PREDICATE_FIXTURES = [
    "# Title\n\nplain body\n",
    "## Verified Values\nx\n## Refresh log\ny\n",
    "## g-115-330 a goal-named section\n## 2026-06-21 a dated one\n## Plain heading\n",
    "**Refresh 2026-08-04 (cc-04)** bold delimiter\n**plain bold** no stamp\n",
    "  ## indented heading 2026-01-02\n- IF x THEN y -- source: g-1-2\n",
    "text **2026-01-01** bold not at line start\n**a\nb 2026-01-01**\n",
]


@pytest.mark.parametrize("text", PREDICATE_FIXTURES)
def test_append_sections_agrees_with_tree_py(text):
    import tree as tree_engine
    assert G.append_sections(text) == tree_engine._analyze_node_body(text)[2]


# --------------------------------------------------------- both buckets: Edit


def test_new_dated_section_on_near_cap_node_is_refused(tmp_path):
    node = _node(tmp_path, NEAR_BYTES)
    rc, out = _run_py(_edit(node))
    assert rc == 0
    reason = _denied(out)
    assert ("tree-add-child-node.sh --parent-file '" + str(node).replace("\\", "/") + "'"
            in reason)
    assert "(1 -> 2)" in reason
    assert "split-overcap" not in reason        # under the cap before the write


def test_same_section_on_under_band_node_passes(tmp_path):
    node = _node(tmp_path, UNDER_BYTES)
    assert _run_py(_edit(node)) == (0, "")


def test_correction_in_place_on_near_cap_node_passes(tmp_path):
    node = _node(tmp_path, NEAR_BYTES)
    payload = _edit(node, old="filler line of the oldest section\n",
                    new="RESOLVED (g-1-3): corrected line of the oldest section\n")
    assert _run_py(payload) == (0, "")


def test_decision_rule_bullet_on_near_cap_node_passes(tmp_path):
    node = _node(tmp_path, NEAR_BYTES)
    payload = _edit(node, new="\nEND\n- IF a THEN b -- source: g-1-4, 2026-10-21\n")
    assert _run_py(payload) == (0, "")


def test_bold_delimited_dated_section_is_refused(tmp_path):
    node = _node(tmp_path, NEAR_BYTES)
    payload = _edit(node, new="\nEND\n**Refresh 2026-10-21 (box-a)**\n- reading\n")
    _denied(_run_py(payload)[1])


def test_section_that_pushes_node_into_the_band_is_refused(tmp_path):
    node = _node(tmp_path, 45_000)                    # under 46,000 before
    payload = _edit(node, new="\nEND\n" + NEW_SECTION + "y" * 2_000 + "\n")
    _denied(_run_py(payload)[1])


def test_growth_into_the_band_past_the_allowance_is_refused(tmp_path):
    """No dated section, so the section rule alone passed this before the allowance."""
    node = _node(tmp_path, 45_000)
    payload = _edit(node, new="\nEND\n" + "y" * 2_000 + "\n")
    assert "adds 2,001 bytes" in _denied(_run_py(payload)[1])


def test_growth_into_the_band_within_the_allowance_passes(tmp_path):
    node = _node(tmp_path, 45_900)
    payload = _edit(node, new="\nEND\n" + "y" * 500 + "\n")
    assert _run_py(payload) == (0, "")


# The  shapes: a decision-rule bullet of about 1.9 KB (refused) against a
# short rule (passes), on a node already in the band. Neither is a dated section.
@pytest.mark.parametrize("n_bytes,refused", [(1_911, True), (493, False)])
def test_a_rule_bullet_in_the_band_is_bounded_by_size(tmp_path, n_bytes, refused):
    node = _node(tmp_path, NEAR_BYTES)
    bullet = "- IF a THEN b -- " + "r" * (n_bytes - 18) + "\n"
    assert len(bullet) == n_bytes
    rc, out = _run_py(_edit(node, new="\nEND\n" + bullet))
    assert rc == 0
    if refused:
        assert "one write may add at most 600" in _denied(out)
    else:
        assert out == ""


def test_the_allowance_boundary_is_600_bytes(tmp_path):
    assert G.BAND_MAX_NET_BYTES == 600
    node = _node(tmp_path, NEAR_BYTES)
    assert _run_py(_edit(node, new="\nEND\n" + "y" * 600)) == (0, "")
    _denied(_run_py(_edit(node, new="\nEND\n" + "y" * 601))[1])


# ------------------------------------------------------------- the ceiling
# 57,500 bytes is the ~25,000-token Read cap at 2.3 B/token.


def test_any_growth_of_a_node_over_the_cap_is_refused(tmp_path):
    node = _node(tmp_path, 58_000)
    reason = _denied(_run_py(_edit(node, new="\nEND\n- x\n"))[1])
    assert "grows the node by 4 bytes" in reason
    assert "/tree split-overcap" in reason      # it was over the cap before the write


def test_a_node_over_the_cap_takes_an_edit_that_does_not_grow_it(tmp_path):
    node = _node(tmp_path, 58_000)
    same = _edit(node, old="filler line", new="Filler line")
    assert _run_py(same) == (0, "")
    trim = _edit(node, old="filler line of the oldest section\n", new="")
    assert _run_py(trim) == (0, "")


def test_a_write_that_crosses_the_cap_is_refused(tmp_path):
    node = _node(tmp_path, 57_300)                    # under the cap before
    reason = _denied(_run_py(_edit(node, new="\nEND\n" + "y" * 300))[1])
    assert "at the cap a write may not grow a node" in reason
    assert "split-overcap" not in reason
    assert _run_py(_edit(node, new="\nEND\n" + "y" * 50)) == (0, "")   # stays under


def test_crlf_bytes_count_toward_the_band(tmp_path):
    """4,000 short lines: ~44 KB as LF, ~48 KB as CRLF. The on-disk ending decides."""
    body = HEAD + ("x" * 10 + "\n") * 4_000 + "END\n"
    lf = tmp_path / NODE_REL
    lf.parent.mkdir(parents=True, exist_ok=True)
    lf.write_bytes(body.encode("utf-8"))
    crlf = lf.with_name("crlf-demo.md")
    crlf.write_bytes(body.replace("\n", "\r\n").encode("utf-8"))
    assert len(body.encode("utf-8")) + len(NEW_SECTION) < 46_000 < len(crlf.read_bytes())
    assert _run_py(_edit(lf)) == (0, "")
    _denied(_run_py(_edit(crlf))[1])


# -------------------------------------------- both buckets: Write, MultiEdit


def test_write_that_adds_a_section_to_a_near_cap_node_is_refused(tmp_path):
    node = _node(tmp_path, NEAR_BYTES)
    content = node.read_text(encoding="utf-8") + NEW_SECTION
    payload = {"tool_name": "Write",
               "tool_input": {"file_path": str(node), "content": content}}
    _denied(_run_py(payload)[1])


def test_write_that_shrinks_a_near_cap_node_to_a_stub_passes(tmp_path):
    node = _node(tmp_path, NEAR_BYTES)
    stub = "---\ntopic: growth-demo\n---\n\n# Growth Demo\n\n## Children (split 2026-10-21)\n- one\n"
    payload = {"tool_name": "Write", "tool_input": {"file_path": str(node), "content": stub}}
    assert _run_py(payload) == (0, "")


def test_write_of_a_new_child_file_passes(tmp_path):
    child = tmp_path / "knowledge/tree/system/growth-demo/new-topic.md"
    payload = {"tool_name": "Write",
               "tool_input": {"file_path": str(child), "content": HEAD + NEW_SECTION}}
    assert _run_py(payload) == (0, "")


def test_write_that_creates_a_near_cap_file_with_sections_passes(tmp_path):
    """A new file is the remedy, so its size does not matter. The control is
    test_write_that_adds_a_section_to_a_near_cap_node_is_refused: the same
    content, written over an existing node, is refused."""
    content = _node(tmp_path, NEAR_BYTES).read_text(encoding="utf-8") + NEW_SECTION
    child = tmp_path / "knowledge/tree/system/growth-demo/moved-sections.md"
    payload = {"tool_name": "Write",
               "tool_input": {"file_path": str(child), "content": content}}
    assert len(content.encode("utf-8")) >= 46_000
    assert _run_py(payload) == (0, "")


def test_multiedit_whose_second_edit_adds_a_section_is_refused(tmp_path):
    node = _node(tmp_path, NEAR_BYTES)
    payload = {"tool_name": "MultiEdit", "tool_input": {"file_path": str(node), "edits": [
        {"old_string": "filler line", "new_string": "Filler line"},
        {"old_string": "\nEND\n", "new_string": "\nEND\n" + NEW_SECTION},
    ]}}
    _denied(_run_py(payload)[1])


def test_multiedit_of_corrections_only_passes(tmp_path):
    node = _node(tmp_path, NEAR_BYTES)
    payload = {"tool_name": "MultiEdit", "tool_input": {"file_path": str(node), "edits": [
        {"old_string": "filler line", "new_string": "Filler line", "replace_all": True},
    ]}}
    assert _run_py(payload) == (0, "")


# ------------------------------------------------------ Windows path forms
# Both read the node as empty before the fix, so an Edit that adds a section
# was approved (its old_string was "not in the file") and a Write that adds
# none was refused (every section it kept counted as new).

windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows path forms")


def _msys(p):
    """C:\\a\\b as Git Bash spells it: /c/a/b."""
    return "/" + p.drive[0].lower() + p.as_posix()[2:]


@windows_only
def test_an_msys_path_reads_the_node_it_names(tmp_path):
    node = _node(tmp_path, NEAR_BYTES)
    _denied(_run_py(_edit(_msys(node)))[1])
    rewrite = {"tool_name": "Write", "tool_input": {
        "file_path": _msys(node), "content": node.read_text(encoding="utf-8") + "- a bullet\n"}}
    assert _run_py(rewrite) == (0, "")


@windows_only
@pytest.mark.parametrize("spell", [str, _msys], ids=["windows", "msys"])
def test_a_path_past_max_path_reads_the_node_it_names(tmp_path, spell):
    node = tmp_path.joinpath(*["d" * 40] * 6, NODE_REL)
    assert len(str(node)) >= 260
    long_node = Path("\\\\?\\" + str(node))
    long_node.parent.mkdir(parents=True, exist_ok=True)
    long_node.write_bytes(_node(tmp_path, NEAR_BYTES).read_bytes())
    _denied(_run_py(_edit(spell(node)))[1])
    assert _run_py(_edit(spell(node), old="filler line of the oldest section\n",
                         new="RESOLVED (g-1-3): corrected line\n")) == (0, "")


# ---------------------------------------------------------------- fail-open


def test_outside_the_tree_passes(tmp_path):
    node = _node(tmp_path, NEAR_BYTES, rel="notes/growth-demo.md")
    assert _run_py(_edit(node)) == (0, "")


def test_old_string_not_in_the_file_passes(tmp_path):
    node = _node(tmp_path, NEAR_BYTES)
    assert _run_py(_edit(node, old="not in this file")) == (0, "")


def test_unparseable_payload_passes():
    assert _run_py("{not json") == (0, "")


def test_a_broken_reason_still_refuses(tmp_path, monkeypatch, capsys):
    """guard-3803: a bug while composing the refusal must not approve."""
    node = _node(tmp_path, NEAR_BYTES)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(_edit(node))))

    def _boom(_v):
        raise ValueError("composition bug")

    monkeypatch.setattr(G, "deny_reason", _boom)
    with pytest.raises(SystemExit) as e:
        G.main()
    assert e.value.code == 0
    assert _denied(capsys.readouterr().out.strip()) == G._FALLBACK_REASON


# ------------------------------------------------------------------- wrapper


def _wrapper(tmp_path, payload):
    (tmp_path / "meta").mkdir(exist_ok=True)
    (tmp_path / "agent" / "session").mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, MIND_WORLD=str(tmp_path), MIND_META=str(tmp_path / "meta"),
               MIND_AGENT_DIR=str(tmp_path / "agent"), MIND_AGENT="growthprobe",
               STORAGE_BACKEND="local")
    r = subprocess.run([BASH, str(GATE_SH)], input=json.dumps(payload),
                       capture_output=True, text=True, env=env, timeout=120)
    assert r.returncode == 0, r.stderr        # the wrapper always exits 0 (guard-591)
    return r.stdout.strip()


def test_wrapper_refuses_through_bash(tmp_path):
    node = _node(tmp_path, NEAR_BYTES)
    _denied(_wrapper(tmp_path, _edit(node)))


def test_wrapper_passes_a_write_outside_the_tree(tmp_path):
    node = _node(tmp_path, NEAR_BYTES, rel="notes/growth-demo.md")
    assert _wrapper(tmp_path, _edit(node)) == ""
