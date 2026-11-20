"""aspirations-claim.sh prints the forged-skill menu on stderr when a claim lands ().

Phase 4's forged-skill-surface step is a pseudocode line an LLM must run, and a post-compaction resume went
straight from selection into Phase 4 twice and hand-rolled a product merge that forged skills cover. The claim
is the one step that always runs as a script, so it prints the whole registry (names only, no matcher) on
STDERR: stdout stays the goal JSON, and a menu that fails must never change the claim's exit code.

HARNESS: test_claim_role_line.py's (the real wrapper in a tmp tree), with a forged-skill-surface.py stub.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import test_claim_role_line as base  # noqa: E402
from test_claim_start_flag import GOAL, _tree  # noqa: E402
from test_claim_verdict_line import _goal  # noqa: E402

MENU = "[forged-skill-surface] 2 FORGED SKILLS ALREADY EXIST: /alpha-skill /beta-skill"
SURFACE_OK = f"import sys\nassert sys.argv[1:] == ['--names'], sys.argv\nprint({MENU!r})\n"
SURFACE_BAD = "import sys\nprint('half a menu')\nsys.exit(1)\n"


def _claim(tmp_path: Path, surface: str | None):
    orig = base._tree

    def tree_with_surface(p):
        wrapper = orig(p)
        if surface is not None:
            (wrapper.parent / "forged-skill-surface.py").write_text(surface, encoding="utf-8", newline="")
        return wrapper

    base._tree = tree_with_surface
    try:
        return base._run(tmp_path, reply={"ok": True, "goal": _goal()}, merged=False)
    finally:
        base._tree = orig


def test_a_landed_claim_prints_the_menu_on_stderr_and_keeps_stdout_the_goal_json(tmp_path):
    proc = _claim(tmp_path, SURFACE_OK)
    assert proc.returncode == 0, proc.stderr
    assert MENU in proc.stderr
    assert MENU not in proc.stdout
    assert json.loads(proc.stdout)["id"] == GOAL


def test_a_failing_menu_never_changes_the_claim_exit_code(tmp_path):
    proc = _claim(tmp_path, SURFACE_BAD)
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["id"] == GOAL


def test_the_real_surface_names_mode_is_one_line_of_the_whole_registry(tmp_path, capsys):
    spec = importlib.util.spec_from_file_location("fss", SCRIPT_DIR.parent / "forged-skill-surface.py")
    fss = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fss)
    fss.build_index = lambda wdir: [{"skill": "alpha-skill", "description": "a", "scripts": []},
                                    {"skill": "beta-skill", "description": "b", "scripts": []}]
    assert fss.main(["--names"]) == 0
    out = capsys.readouterr().out
    assert out.count("\n") == 1
    assert "2 FORGED SKILLS" in out and "/alpha-skill /beta-skill" in out
