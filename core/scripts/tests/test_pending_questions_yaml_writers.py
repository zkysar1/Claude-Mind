"""test_pending_questions_yaml_writers.py — nothing new may write session/pending-questions.yaml.

g-115-13149, owner directive 2026-10-23: "there should only be one way of doing
things, and that should be through the goal route." A question for the owner is a
user-participant goal (pending-questions-add.sh); the YAML is a legacy file the
per-box migration drains. This is the refusal gate for verification outcome 4.

Three claims, each pinned below:

  1. The executable files that AUTHOR a change to the YAML are exactly WRITERS: the
     migration alone (it flips an entry once its goal exists). The closer's transitional
     branch was the second writer until u7b-2 removed it.
  2. Every other executable file that NAMES the YAML is registered in NAMERS, and a
     file that names it and is in neither list fails here. A new writer therefore
     arrives as a visible edit to this registry, not as a silent second channel.
  3. No NAMERS file writes through the name: no write-shaped call or shell redirect
     whose target names the YAML, or a variable assigned from an expression that does.

A BACKSTOP, NOT A PROOF. It cannot see a path assembled from fragments, or a write
through a variable the file never assigned from the literal. What it does catch is
the shape every earlier writer had: the literal in the file, next to the write
(init-agent.sh seeded the YAML with `cat > ".../pending-questions.yaml"` until u6b).
"""

from __future__ import annotations

import ast
import os
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
NAME = "pending-questions.yaml"
ROOTS = ("core", "mind_api/src", ".claude")
SUFFIXES = (".py", ".sh")
PRUNE = {"tests", "__pycache__", "logs", "node_modules", ".history", ".git"}

# The only file that may author a change to the YAML.
WRITERS = {
    "core/scripts/pending_questions_migrate.py",  # flips an entry once a goal carries it (u5)
}

# Every other executable file that names the YAML, with why. Scanned by claim 3.
NAMERS = {
    # readers
    "core/scripts/pending-questions-read.sh": "reader",
    "core/scripts/blocked-signal-resolution-check.py": "reader",
    "core/scripts/human-blocked-defer-join.py": "reader",
    "core/scripts/self-drift-gate.py": "reader",
    "core/scripts/user-signal-refresh.py": "reader (writes its own snapshot, not the YAML)",
    "core/scripts/gates/aspiration_supply.py": "reader",
    "core/scripts/open-questions-dashboard.py": "reader (pulls the mirror, reads through pending-questions-read.sh)",
    "core/scripts/backlog-report.py": "reader (lists questions through pending-questions-read.sh; probes this box's copy against the store with backend-cat.sh head; writes its own report, not the YAML)",
    # entry points
    "core/scripts/pending-questions-add.sh": "files a goal; header says it writes nothing here",
    "core/scripts/pending-questions-close.sh": "wrapper of the closer (names the file in its header)",
    "core/scripts/pending_questions_close.py": "closes goals only; names the file in prose and its not_found message",
    "core/scripts/pending-questions-migrate.sh": "wrapper of the migration",
    # byte mirrors between the store of record and the local tree
    "core/scripts/owncloud-pull.sh": "sync mirror",
    "core/scripts/owncloud_sync.py": "sync mirror",
    "mind_api/src/endpoints/admin.py": "comment about the sync",
    # path tables, lint and prose
    "core/scripts/_paths.py": "comment",
    "core/scripts/_paths.sh": "comment",
    "core/scripts/cross-agent-glob-audit.py": "path table",
    "core/scripts/l1-domain-add.py": "comment",
    "core/scripts/session-yaml-lint.sh": "comment",
    "core/scripts/skill-attribution.py": "comment",
}

WRITE_ATTRS = {
    "write_text", "write_bytes", "write", "writelines", "safe_dump", "dump", "touch",
    "unlink", "rename", "copy", "copy2", "copyfile", "move", "rmtree", "remove",
    "truncate", "put", "upload", "write_file",
}
SH_REDIRECT = re.compile(r"(?<![-=<])>>?\s*[\"']?\S*" + re.escape(NAME))
SH_VERB = re.compile(r"\b(?:cp|mv|rm|touch|truncate|install|ln|dd|tee|sed\s+-i|perl\s+-pi)\b")
SH_PY_WRITE = re.compile(r"\b(?:write_text|write_bytes|safe_dump|yaml\.dump|os\.replace|shutil\.\w+)\(")


def _executable_files_naming_the_yaml() -> set[str]:
    found = set()
    for root in ROOTS:
        base = REPO / root
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            # A linked worktree under .claude/worktrees is another checkout, not this
            # tree: a leftover one reddens this test on that box only ().
            dirnames[:] = [d for d in dirnames if d not in PRUNE
                           and not (d == "worktrees" and Path(dirpath).name == ".claude")]
            for fn in filenames:
                if not fn.endswith(SUFFIXES):
                    continue
                p = Path(dirpath) / fn
                try:
                    if NAME in p.read_text(encoding="utf-8", errors="replace"):
                        found.add(p.relative_to(REPO).as_posix())
                except OSError:
                    continue
    return found


# ── the detector (claim 3) ────────────────────────────────────────────────────

def _has_literal(node: ast.AST) -> bool:
    return any(isinstance(n, ast.Constant) and isinstance(n.value, str) and NAME in n.value
               for n in ast.walk(node))


def _is_write_call(call: ast.Call) -> bool:
    f = call.func
    name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
    if name in WRITE_ATTRS:
        return True
    if name == "replace" and isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "os":
        return True
    if name == "open":
        slot = 0 if isinstance(f, ast.Attribute) else 1  # Path.open(mode) vs open(path, mode)
        mode = call.args[slot].value if len(call.args) > slot and isinstance(call.args[slot], ast.Constant) else None
        for kw in call.keywords:
            if kw.arg == "mode" and isinstance(kw.value, ast.Constant):
                mode = kw.value.value
        return isinstance(mode, str) and any(c in mode for c in "wax+")
    return False


def py_violations(source: str) -> list[int]:
    """Line numbers of write-shaped calls whose target names the YAML."""
    tree = ast.parse(source)
    tainted = set()
    for n in ast.walk(tree):
        targets, value = [], None
        if isinstance(n, ast.Assign):
            targets, value = n.targets, n.value
        elif isinstance(n, (ast.AnnAssign, ast.NamedExpr)) and n.value is not None:
            targets, value = [n.target], n.value
        if value is not None and _has_literal(value):
            tainted |= {t.id for t in targets if isinstance(t, ast.Name)}
    hits = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and _is_write_call(n):
            if _has_literal(n) or any(isinstance(m, ast.Name) and m.id in tainted for m in ast.walk(n)):
                hits.append(n.lineno)
    return sorted(hits)


def sh_violations(source: str) -> list[int]:
    hits = []
    for i, line in enumerate(source.splitlines(), 1):
        if NAME not in line or line.lstrip().startswith("#"):
            continue
        if SH_REDIRECT.search(line) or SH_VERB.search(line) or SH_PY_WRITE.search(line):
            hits.append(i)
    return hits


def violations(rel: str) -> list[int]:
    text = (REPO / rel).read_text(encoding="utf-8", errors="replace")
    return py_violations(text) if rel.endswith(".py") else sh_violations(text)


# ── claims 1 and 2: the registry ──────────────────────────────────────────────

def test_the_migration_is_the_only_writer():
    assert WRITERS == {"core/scripts/pending_questions_migrate.py"}
    for w in WRITERS:
        assert (REPO / w).is_file(), w


def test_every_file_that_names_the_yaml_is_registered():
    unregistered = sorted(_executable_files_naming_the_yaml() - WRITERS - set(NAMERS))
    assert not unregistered, (
        "These executable files name session/pending-questions.yaml and are in neither WRITERS nor "
        "NAMERS: %s. A question for the owner is a goal (pending-questions-add.sh). If the file only "
        "READS the legacy YAML, add it to NAMERS with its role. If it WRITES the YAML it is refused "
        "(owner directive 2026-10-23: one channel); route the write through the goal store." % unregistered)


def test_no_file_is_both_a_writer_and_a_namer():
    assert not (WRITERS & set(NAMERS))


# ── claim 3: no NAMERS file writes through the name ───────────────────────────

@pytest.mark.parametrize("rel", sorted(NAMERS))
def test_a_registered_namer_does_not_write_through_the_name(rel):
    if not (REPO / rel).is_file():
        pytest.skip("not shipped in this tree")
    assert violations(rel) == [], f"{rel} writes through {NAME} at line(s) {violations(rel)}"


def test_init_agent_no_longer_seeds_the_yaml():
    text = (REPO / "core/scripts/init-agent.sh").read_text(encoding="utf-8")
    assert NAME not in text


# ── the detector itself: positive controls it must flag, negatives it must not ─

OLD_SEED = "cat > \"$AGENT/session/pending-questions.yaml\" << 'EOF'\nquestions: []\nEOF\n"


@pytest.mark.parametrize("src", [
    OLD_SEED,                                                    # the exact shape init-agent.sh had
    "echo x >> \"$D/session/pending-questions.yaml\"\n",
    "echo x | tee \"$D/session/pending-questions.yaml\"\n",
    "mv /tmp/x \"$D/session/pending-questions.yaml\"\n",
    "sed -i 's/a/b/' \"$D/session/pending-questions.yaml\"\n",
    "python3 -c \"import pathlib; pathlib.Path('x/pending-questions.yaml').write_text('a')\"\n",
])
def test_the_shell_detector_flags_a_write(src):
    assert sh_violations(src) == [1] or sh_violations(src) == [1, 2, 3]


@pytest.mark.parametrize("src", [
    "# cat > session/pending-questions.yaml (a comment)\n",
    "PQ_PATH=\"$(agent_dir \"$A\")/session/pending-questions.yaml\"\n",
    "python3 reader.py \"$D/session/pending-questions.yaml\" > out.json\n",
    "for f in */session/pending-questions.yaml; do echo $f; done\n",
    "# agents_root/<agent>/session/pending-questions.yaml -> <agent>\n",
    "echo \"drained -> pending-questions.yaml\"\n",      # an arrow in prose is not a redirect
])
def test_the_shell_detector_leaves_a_read_alone(src):
    assert sh_violations(src) == []


@pytest.mark.parametrize("src", [
    "from pathlib import Path\nPath('a/pending-questions.yaml').write_text('x')\n",
    "p = d / 'session' / 'pending-questions.yaml'\np.write_text('x')\n",        # via a variable
    "open(f'{d}/session/pending-questions.yaml', 'w').write('x')\n",
    "open('a/pending-questions.yaml', mode='a')\n",
    "import os\nos.replace(tmp, 'a/pending-questions.yaml')\n",
    "import yaml\nyaml.safe_dump(x, open('a/pending-questions.yaml', 'w'))\n",
    "from pathlib import Path\nPath('a/pending-questions.yaml').open('w')\n",
    "import shutil\nshutil.copy(src, 'a/pending-questions.yaml')\n",
    # the shape the closer's removed branch had (u7b-2): a path built from the literal, written later
    "path = Path(agent_dir(agent)) / 'session' / 'pending-questions.yaml'\nbe.write_text(path, new_content)\n",
])
def test_the_python_detector_flags_a_write(src):
    assert py_violations(src) != []


@pytest.mark.parametrize("src", [
    "open('a/pending-questions.yaml').read()\n",
    "open('a/pending-questions.yaml', 'r')\n",
    "import yaml\nyaml.safe_load(open('a/pending-questions.yaml'))\n",
    "p = d / 'pending-questions.yaml'\np.read_text()\n",
    "p = d / 'pending-questions.yaml'\nq = d / 'snapshot.json'\nq.write_text('x')\n",  # writes ANOTHER path
    "DOC = 'see pending-questions.yaml for the legacy store'\n",
])
def test_the_python_detector_leaves_a_read_alone(src):
    assert py_violations(src) == []


def test_scanner_skips_a_linked_worktree_under_dot_claude(tmp_path, monkeypatch):
    """: a worktree-shaped directory naming the token is not reported."""
    (tmp_path / ".claude" / "worktrees" / "w1" / "core").mkdir(parents=True)
    (tmp_path / ".claude" / "worktrees" / "w1" / "core" / "a.py").write_text(NAME)
    (tmp_path / ".claude" / "skills").mkdir(parents=True)
    (tmp_path / ".claude" / "skills" / "b.py").write_text(NAME)
    monkeypatch.setattr(sys.modules[__name__], "REPO", tmp_path)
    assert _executable_files_naming_the_yaml() == {".claude/skills/b.py"}
