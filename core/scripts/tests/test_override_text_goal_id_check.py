"""override-text-goal-id-check.py: a fixed duplication-override text must name no goal id.

The gate reads each goal id in a justification as a named match and scopes the override to it,
so a text fixed at build time that names one can silently block an unattended filer. These
tests plant an id in every shape a filer passes the text in, so a shape the check stops
reading goes red here, and hold the shipped core/scripts tree to zero.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
_spec = importlib.util.spec_from_file_location("override_text_goal_id_check", SCRIPTS / "override-text-goal-id-check.py")
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

FLAG = "--override-duplication"
PLANTED = "g-999-12345"

SHAPES = {
    "list_pair.py": f'run(["add", "{FLAG}", "sweep dedup is upstream ({PLANTED})"])\n',
    "call_pair.py": f'self.sh("add.sh", "{FLAG}", "dedup upstream {PLANTED}", ASP)\n',
    "equals_form.py": f'run(["add", "{FLAG}=dedup upstream {PLANTED}"])\n',
    "dict_key.py": f'add(asp, rec, overrides={{"Duplication": ("dedup upstream; " "{PLANTED}")}})\n',
    "module_name.py": f'WHY = "dedup upstream ({PLANTED})"\nrun(["{FLAG}", WHY])\n',
    "partly_dynamic.py": f'def f(key):\n    why = "alert " + key + " deduped ({PLANTED})"\n    run(["{FLAG}", why])\n',
    "passed_by_caller.py": (
        "def file_goal(goal, override_just=None):\n"
        '    overrides = {"Duplication": override_just} if override_just else None\n'
        "def main(tag):\n"
        f'    override_just = f"stall {{tag}}: see {PLANTED}"\n'
        "    file_goal(goal, override_just)\n"),
    "method_keyword.py": (
        "class Ops:\n"
        "    def add(self, goal, override=None):\n"
        f'        args = ["{FLAG}", override] if override else []\n'
        "def main(ops):\n"
        f'    ops.add(goal, override="dedup upstream {PLANTED}")\n'),
    "literal.sh": f'bash add.sh "$ASP" {FLAG} \\\n    "templated breaches ({PLANTED})" 2>&1\n',
    "heredoc.sh": f"python3 - <<'PY'\nwhy = 'dedup upstream {PLANTED}'\nrun(['{FLAG}', why])\nPY\n",
}


@pytest.mark.parametrize("name", sorted(SHAPES))
def test_a_planted_id_is_reported_in_every_shape(tmp_path, name):
    (tmp_path / name).write_text(SHAPES[name], encoding="utf-8")
    out = check.scan([tmp_path])
    assert out["verdict"] == "findings", out
    assert [f["ids"] for f in out["findings"]] == [[PLANTED]], out
    assert check.main(["--root", str(tmp_path)]) == 1


def test_definitions_comparisons_prose_and_runtime_values_are_clean(tmp_path):
    (tmp_path / "parser.py").write_text(
        f'# {FLAG} "never name {PLANTED} here"\n'
        f'ap.add_argument("{FLAG}", default=None, help="why ({PLANTED})")\n'
        f'if "{FLAG}" in argv:\n    pass\n'
        f'def f(why):\n    run(["{FLAG}", why])\n'
        f'run(["{FLAG}", "exact origin_signal dedup already applied (guard-1173)"])\n', encoding="utf-8")
    (tmp_path / "pass_through.sh").write_text(f'# {FLAG} "{PLANTED}"\nadd.sh {FLAG} "$WHY"\n', encoding="utf-8")
    out = check.scan([tmp_path])
    assert out["verdict"] == "clean", out
    assert out["sites"] == 3 and len(out["unresolved"]) == 2, out
    assert check.main(["--root", str(tmp_path)]) == 0


def test_reading_no_site_is_blind_not_clean(tmp_path):
    (tmp_path / "unrelated.py").write_text("x = 1\n", encoding="utf-8")
    assert check.scan([tmp_path])["verdict"] == "blind"
    assert check.main(["--root", str(tmp_path)]) == 2


def test_the_shipped_core_scripts_name_no_goal_id_in_a_fixed_override_text():
    out = check.scan([SCRIPTS])
    assert out["sites"] >= 20, out          # positive control: the walk still finds the filers
    assert out["findings"] == [], out["findings"]
