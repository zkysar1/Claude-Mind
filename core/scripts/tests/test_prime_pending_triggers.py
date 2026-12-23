"""prime-pending-triggers: /prime Step 5.5b's trigger list, reduced by script.

Pins the severity sort (older first within a severity) and the top-N cap over
the sweep's `pending`, the field set kept, the lock-skipped summary reported as
`skipped` rather than an empty list, the error-never-stops-prime contract, and
that /prime calls the script. No daemon: the sweep output comes from a file.
"""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("ppt", SCRIPTS / "prime-pending-triggers.py")
ppt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ppt)


def trig(msg, sev, age):
    return {"msg_id": msg, "author": "a", "target": "t", "action": "investigate", "severity": sev,
            "affects_goal": None, "age_h": age}


def test_sorted_by_severity_then_age_and_capped():
    summary = {"pending": [trig("m1", "informs", 9), trig("m2", "invalidates", 2), trig("m3", "enables", 5),
                           trig("m4", "constrains", 1), trig("m5", "invalidates", 7)],
               "filed_details": [{"big": "x" * 100}], "out_of_window_details": [{"x": 1}]}
    out = ppt.reduce(summary)
    assert out["pending_count"] == 5
    assert [t["msg_id"] for t in out["pending"]] == ["m5", "m2", "m4"]
    assert set(out["pending"][0]) == {"author", "target", "action", "severity", "msg_id", "age_h"}
    assert len(ppt.reduce(summary, top=5)["pending"]) == 5


def test_unknown_severity_sorts_last_and_empty_pending():
    out = ppt.reduce({"pending": [trig("m1", "weird", 1), trig("m2", "informs", 1)]})
    assert [t["msg_id"] for t in out["pending"]] == ["m2", "m1"]
    assert ppt.reduce({"pending": []}) == {"pending_count": 0, "pending": []}


def test_lock_skipped_is_not_an_empty_clean_list():
    out = ppt.reduce({"mode": "skipped-another-run-holds-lock", "lock_skipped": True, "reason": "another run"})
    assert out == {"skipped": "another run", "pending_count": None, "pending": []}
    assert "error" in ppt.reduce(None)


def _cli(*args):
    return subprocess.run([sys.executable, str(SCRIPTS / "prime-pending-triggers.py"), *args],
                          capture_output=True, text=True, timeout=30)


def test_cli_file_and_error_exit_zero(tmp_path):
    f = tmp_path / "sweep.json"
    f.write_text(json.dumps({"pending": [trig("m9", "enables", 3)]}), encoding="utf-8")
    r = _cli("--sweep-file", str(f))
    assert r.returncode == 0 and json.loads(r.stdout)["pending"][0]["msg_id"] == "m9"
    r = _cli("--sweep-file", str(tmp_path / "missing.json"))
    assert r.returncode == 0 and "error" in json.loads(r.stdout)


def test_prime_step_55b_calls_the_script():
    prime = (REPO / ".claude" / "skills" / "prime" / "SKILL.md").read_text(encoding="utf-8")
    step = prime.split("5.5b.", 1)[1].split("6. Bash:", 1)[0]
    assert "prime-pending-triggers.sh" in step
    assert "parse `pending` array from JSON output" not in step
