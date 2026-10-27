"""decision-rule-retire.py: a Decision Rule leaves its tree node only after an archive of
it is written, read back and in the store (tree-conservation plan, Phase 3 item 6). The
store and the front-matter stampers are stand-ins.
"""
import importlib.util
import io
import os
import subprocess
import sys
import types
from contextlib import contextmanager
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
from _bash_helpers import BASH  # noqa: E402  (bare "bash" can hit the WSL launcher outside pytest)

_spec = importlib.util.spec_from_file_location("decision_rule_retire", SCRIPTS / "decision-rule-retire.py")
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)

R1 = "- IF a probe returns empty THEN run a positive control first — source: g-1-01"
R2 = "- IF the store does not answer THEN retry with backoff — source: g-1-02 — applied: 0 (2026-01-01)"
R3 = """- IF a rule runs on THEN its lines go with it — source: g-1-03
  a line indented under it
  - a nested point

  after a blank line, still the rule"""
R4 = "- IF a rule sits under a sub-heading THEN it is still in the section — source: g-1-04"
R9 = "- IF a rule is appended while the archive lands THEN it stays — source: g-1-09"
NODE = f"""---
topic: x
---
# Node

Prose that quotes {R1[:20]} in passing.

{M.SECTION_HEADING}

Rules this node has learned.

{R1}
{R2}
{R3}

1b. A point at the margin under a rule is not part of it.

### A sub-heading inside the section

{R4}
A margin line straight after a rule is not part of it.

## Notes

- not a rule
"""
LANDED = "in the store (read back, md5 match)"


@pytest.fixture()
def node(tmp_path):
    p = tmp_path / "world" / "knowledge" / "tree" / "cat" / "node.md"
    p.parent.mkdir(parents=True)
    p.write_bytes(NODE.encode("utf-8"))
    return p


def _retire(node, targets, land=None, stamp_file=None, **kw):
    landed, out = [], []

    def default_land(path, data):
        landed.append(Path(path).name)
        return LANDED

    rc = M.retire(node, targets, reason="never applied in 60 days", source="g-x", by="t@box",
                  now="2026-10-23T00:00:00Z", land=land or default_land, stamp_text=lambda b: b,
                  stamp_file=stamp_file or (lambda p: None), log=out.append, **kw)
    return rc, out, landed


def test_the_archive_lands_before_the_rule_leaves_the_node(node):
    seen = []

    def land(path, data):
        seen.append((Path(path).name, R1 in node.read_text(encoding="utf-8")))
        return LANDED

    rc, out, _ = _retire(node, [R1], land=land)
    assert rc == M.EXIT_OK
    assert seen == [("node.retired-rules.md", True), ("node.md", False)]
    archive = M.companion_path(node).read_text(encoding="utf-8")
    assert R1 in archive and "never applied in 60 days" in archive and "g-x" in archive
    body = node.read_text(encoding="utf-8")
    assert R1 not in body and R2 in body and "- not a rule" in body
    assert f"Prose that quotes {R1[:20]} in passing." in body


def test_nothing_leaves_the_node_when_the_archive_does_not_land(node):
    rc, out, _ = _retire(node, [R1], land=lambda path, data: "NOT in the store yet (differs)")
    assert rc == M.EXIT_LAND and node.read_bytes() == NODE.encode("utf-8")
    assert "nothing was removed" in out[-1]
    assert R1 in M.companion_path(node).read_text(encoding="utf-8")   # the archive copy stays


@pytest.mark.parametrize("bad", [R1 + " (edited)", "- not a rule", "# Node", "Prose that quotes",
                                 "Rules this node has learned.", "  - a nested point",
                                 "  a line indented under it",
                                 "1b. A point at the margin under a rule is not part of it."])
def test_a_line_that_is_not_a_rule_in_the_section_refuses_the_whole_call(node, bad):
    rc, out, landed = _retire(node, [R1, bad])
    assert rc == M.EXIT_REFUSED and landed == [] and out[-1] == "Nothing was written."
    assert node.read_bytes() == NODE.encode("utf-8") and not M.companion_path(node).exists()


def test_a_node_with_no_decision_rules_section_refuses(tmp_path):
    p = tmp_path / "n.md"
    p.write_text("# n\n\n- IF x THEN y — source: g\n", encoding="utf-8")
    rc, _, landed = _retire(p, ["- IF x THEN y — source: g"])
    assert rc == M.EXIT_REFUSED and landed == []


def test_a_crlf_node_keeps_its_line_endings(node):
    node.write_bytes(NODE.replace("\n", "\r\n").encode("utf-8"))
    rc, _, _ = _retire(node, [R1])
    raw = node.read_bytes()
    assert rc == M.EXIT_OK and raw.count(b"\n") == raw.count(b"\r\n") > 0
    assert R1.encode("utf-8") not in raw and R2.encode("utf-8") in raw


def test_a_duplicated_rule_loses_one_occurrence_per_line_given(node):
    node.write_text(NODE.replace(R2, R2 + "\n" + R2), encoding="utf-8")
    rc, _, _ = _retire(node, [R2])
    assert rc == M.EXIT_OK and node.read_text(encoding="utf-8").count(R2) == 1
    rc, _, _ = _retire(node, [R2])
    assert rc == M.EXIT_OK and R2 not in node.read_text(encoding="utf-8")


def test_a_second_retirement_appends_to_the_same_archive(node):
    _retire(node, [R1])
    _retire(node, [R2])
    archive = M.companion_path(node).read_text(encoding="utf-8")
    assert archive.count("# Retired decision rules") == 1 and archive.index(R1) < archive.index(R2)


def test_a_dry_run_writes_nothing(node):
    rc, out, landed = _retire(node, [R1], dry_run=True)
    assert rc == M.EXIT_OK and landed == [] and node.read_bytes() == NODE.encode("utf-8")
    assert not M.companion_path(node).exists() and out[-1].startswith("DRY-RUN")


def test_the_node_lands_with_the_bytes_the_stamper_left(node):
    sent = []

    def land(path, data):
        sent.append((Path(path).name, data))
        return LANDED

    def stamp_file(p):  # the canonical stamper rewrites the front matter after the write
        p.write_text(p.read_text(encoding="utf-8").replace("topic: x", "topic: x\nlast_updated: '2026-10-23'"),
                     encoding="utf-8")

    rc, _, _ = _retire(node, [R1], land=land, stamp_file=stamp_file)
    assert rc == M.EXIT_OK and sent[-1] == ("node.md", node.read_bytes())
    assert b"last_updated" in sent[-1][1]


def test_a_rule_leaves_with_its_indented_lines_and_is_archived_as_it_stood(node):
    rc, out, _ = _retire(node, [R3.split("\n")[0]])
    body = node.read_text(encoding="utf-8")
    assert rc == M.EXIT_OK and "indented under it" not in body and "a nested point" not in body
    assert "still the rule" not in body and R2 + "\n\n1b. A point" in body
    assert R3 + "\n" in M.companion_path(node).read_text(encoding="utf-8")
    assert any("1 rule(s), 5 line(s)" in line for line in out)


def test_a_rule_ends_at_the_next_line_at_its_margin(node):
    rc, _, _ = _retire(node, [R4])
    body = node.read_text(encoding="utf-8")
    assert rc == M.EXIT_OK and R4 not in body
    assert "inside the section\n\nA margin line straight after a rule is not part of it.\n\n## Notes" in body


def _appends_during_the_archive_land(node, old, new):
    """A land stand-in that edits the node while the archive lands, as another writer may."""
    def land(path, data):
        if Path(path).name.endswith(".retired-rules.md"):
            node.write_bytes(node.read_bytes().replace(old.encode("utf-8"), new.encode("utf-8")))
        return LANDED
    return land


def test_a_rule_appended_while_the_archive_lands_stays_in_the_node(node):
    rc, _, _ = _retire(node, [R1], land=_appends_during_the_archive_land(node, R2, R2 + "\n" + R9))
    body = node.read_text(encoding="utf-8")
    assert rc == M.EXIT_OK and R1 not in body and R2 in body and R9 in body


@pytest.mark.parametrize("target, old, new", [
    (R1, R1, R1.replace("positive control", "POSITIVE control")),
    (R3.split("\n")[0], "  a line indented under it", "  a line indented under it, edited"),
])
def test_a_rule_that_changed_while_the_archive_landed_stays(node, target, old, new):
    rc, out, _ = _retire(node, [target], land=_appends_during_the_archive_land(node, old, new))
    assert rc == M.EXIT_LAND and "changed while the archive landed" in out[-1]
    assert new in node.read_text(encoding="utf-8")
    assert old in M.companion_path(node).read_text(encoding="utf-8")


class Turns:
    """A stand-in for the retire lock. Taking it shows the write another retirement made
    while it held the lock, which a read taken before the lock would miss."""

    def __init__(self, node):
        self.node, self.taken, self.held = node, 0, False

    @contextmanager
    def __call__(self):
        self.taken += 1
        if self.taken == 1:   # the other retirement archived first
            comp = M.companion_path(self.node)
            comp.parent.mkdir(parents=True, exist_ok=True)
            comp.write_text(M.archive_header("x") + "\n## other\n\n- IF other THEN kept\n", encoding="utf-8")
        else:                 # and a rule was appended to the node
            self.node.write_bytes(self.node.read_bytes().replace(R2.encode("utf-8"),
                                                                 (R2 + "\n" + R9).encode("utf-8")))
        self.held = True
        try:
            yield
        finally:
            self.held = False


def test_each_write_reads_its_file_inside_the_lock_and_lands_outside_it(node):
    turns = Turns(node)

    def land(path, data):
        assert not turns.held   # a land can take minutes; a held lock is broken after 30 s
        return LANDED

    rc, _, _ = _retire(node, [R1], land=land, lock=turns)
    archive = M.companion_path(node).read_text(encoding="utf-8")
    body = node.read_text(encoding="utf-8")
    assert rc == M.EXIT_OK and turns.taken == 2 and not turns.held
    assert "- IF other THEN kept" in archive and R1 in archive
    assert R9 in body and R1 not in body


@pytest.mark.parametrize("fails_at", [1, 2])
def test_a_lock_that_is_not_taken_stops_with_the_rules_in_the_node(node, fails_at):
    taken = []

    @contextmanager
    def lock():
        taken.append(1)
        if len(taken) == fails_at:
            raise M.NoLock("could not take the retire lock x: TimeoutError()")
        yield

    rc, out, _ = _retire(node, [R1], lock=lock)
    assert rc == M.EXIT_LAND and "nothing was removed" in out[-1]
    assert R1 in node.read_text(encoding="utf-8")
    assert M.companion_path(node).exists() == (fails_at == 2)


def test_the_default_lock_is_one_short_path_per_tree_and_is_let_go(node):
    tree = node.parents[1]
    assert M.lock_path(node) == tree / ".archive" / "retired-rules.lock"
    assert M.lock_path(tree / ("d" * 120) / ("e" * 120) / "deep.md") == M.lock_path(node)
    rc, _, _ = _retire(node, [R1])   # the real _fileops lock
    assert rc == M.EXIT_OK and R1 not in node.read_text(encoding="utf-8")
    assert not M.lock_path(node).exists()


def test_the_default_lock_turns_a_failed_take_into_a_stop(node, monkeypatch):
    import _fileops

    def busy(path, **kw):
        raise TimeoutError(f"Could not acquire lock: {path}")

    monkeypatch.setattr(_fileops, "acquire_lock", busy)
    rc, out, landed = _retire(node, [R1])
    assert rc == M.EXIT_LAND and "could not take the retire lock" in out[-1] and landed == []
    assert R1 in node.read_text(encoding="utf-8")


def test_a_node_that_reads_back_with_the_rule_still_in_it_stops(node):
    def stamp_file(p):  # a writer puts the rule back before the read-back
        p.write_bytes(p.read_bytes().replace(R2.encode("utf-8"), (R1 + "\n" + R2).encode("utf-8")))

    rc, out, landed = _retire(node, [R1], stamp_file=stamp_file)
    assert rc == M.EXIT_LAND and "did not read back" in out[-1]
    assert landed == ["node.retired-rules.md"]


def test_main_refuses_no_input_and_a_missing_node(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n"))
    assert M.main(["--node-path", str(tmp_path / "x.md"), "--reason", "r"]) == M.EXIT_INPUT
    monkeypatch.setattr(sys, "stdin", io.StringIO(R1 + "\n"))
    monkeypatch.setitem(sys.modules, "tree", types.SimpleNamespace(resolve_node_path=Path))
    assert M.main(["--node-path", str(tmp_path / "x.md"), "--reason", "r"]) == M.EXIT_INPUT


@pytest.mark.parametrize("long_form, plain", [
    ("\\\\?\\C:\\w\\knowledge\\tree\\n.md", "C:\\w\\knowledge\\tree\\n.md"),
    ("\\\\?\\UNC\\srv\\share\\knowledge\\tree\\n.md", "\\\\srv\\share\\knowledge\\tree\\n.md")])
def test_main_reads_utf8_stdin_and_gives_retire_the_plain_path(monkeypatch, long_form, plain):
    """resolve_node_path hands back long_path's \\\\?\\ form for a long path, and the store and
    lock keys are derived from the plain one (reviewer C, finding 3); stdin is utf-8 before
    the rules are read, whatever the console's code page (finding 7)."""
    seen = []
    monkeypatch.setitem(sys.modules, "_stdio",
                        types.SimpleNamespace(reconfigure_stdio=lambda: seen.append("utf-8")))
    monkeypatch.setattr(sys, "stdin", types.SimpleNamespace(read=lambda: seen.append("read") or R1 + "\n"))
    monkeypatch.setitem(sys.modules, "tree", types.SimpleNamespace(resolve_node_path=lambda raw: Path(long_form)))
    monkeypatch.setitem(sys.modules, "_store_land", types.SimpleNamespace(land=None))
    monkeypatch.setattr(M, "long_path", lambda p: types.SimpleNamespace(is_file=lambda: True))
    monkeypatch.setattr(M, "_stampers", lambda: (None, None))
    monkeypatch.setattr(M, "retire", lambda path, targets, **kw: seen.append((str(path), targets)) or 0)
    assert M.main(["--node-path", "n", "--reason", "r"]) == 0
    assert seen == ["utf-8", "read", (plain, [R1])]


FENCED = f"""# Node

An example of the format, which is not a section:

```markdown
{M.SECTION_HEADING}

{R1}
```

{M.SECTION_HEADING}

{R2}

## Notes

- not a rule

{M.SECTION_HEADING}

{R4}
"""


def test_every_decision_rules_section_counts_and_a_fenced_one_does_not(tmp_path):
    """Reviewer C, finding 4: 5 real nodes carry a second section, and their rules were
    refused. A section, heading or rule inside a code fence is the fence's text."""
    p = tmp_path / "world" / "knowledge" / "tree" / "n.md"
    p.parent.mkdir(parents=True)
    p.write_bytes(FENCED.encode("utf-8"))
    rc, _, landed = _retire(p, [R1])
    assert rc == M.EXIT_REFUSED and landed == [] and p.read_bytes() == FENCED.encode("utf-8")
    rc, _, landed = _retire(p, [R4, R2])
    assert rc == M.EXIT_OK and landed == ["n.retired-rules.md", "n.md"]
    assert p.read_text(encoding="utf-8") == FENCED.replace(f"{R2}\n", "").replace(f"{R4}\n", "")
    archive = M.companion_path(p).read_text(encoding="utf-8")
    assert R4 in archive and R2 in archive and R1 not in archive


def test_the_wrapper_reaches_the_module():
    env = dict(os.environ, STORAGE_BACKEND="local")
    r = subprocess.run([BASH, str(SCRIPTS / "decision-rule-retire.sh"), "--help"], capture_output=True,
                       text=True, env=env, timeout=120)
    assert r.returncode == 0, r.stderr
    assert "--node-path" in r.stdout and "--dry-run" in r.stdout
