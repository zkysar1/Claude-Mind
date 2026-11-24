""": the finding citation check downgrades an unverifiable quote and keeps a real one."""
import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "finding-snippet-check.py"


def _run(findings, root):
    p = subprocess.run([sys.executable, str(SCRIPT), "--root", str(root)], input=json.dumps(findings),
                       capture_output=True, text=True)
    return p.returncode, (json.loads(p.stdout) if p.stdout.strip() else None), p.stderr


def _f(snippet, severity="invalidates", path="a.sh"):
    return {"finding_id": "x", "file": path, "severity": severity, "summary": "s", "evidence_snippet": snippet}


def test_a_verbatim_snippet_is_verified_and_untouched(tmp_path):
    (tmp_path / "a.sh").write_text("set -e\nrm -rf \"$DIR\"/*\necho done\n")
    rc, out, _ = _run([_f("rm -rf \"$DIR\"/*")], tmp_path)
    assert rc == 0 and out[0]["snippet_status"] == "verified" and out[0]["severity"] == "invalidates"


def test_a_snippet_not_in_the_file_downgrades_to_informs(tmp_path):
    (tmp_path / "a.sh").write_text("echo hi\n")
    rc, out, _ = _run([_f("rm -rf /")], tmp_path)
    assert out[0]["snippet_status"] == "unverified" and out[0]["severity"] == "informs"
    assert out[0]["summary"].endswith("(citation unverified)")


def test_one_missing_line_of_several_is_unverified(tmp_path):
    (tmp_path / "a.sh").write_text("one\ntwo\n")
    assert _run([_f("one\nthree")], tmp_path)[1][0]["snippet_status"] == "unverified"


def test_missing_file_and_missing_snippet_are_unverified_but_zero_finding_is_exempt(tmp_path):
    rc, out, _ = _run([_f("x", path="nope.sh"), _f("", "constrains"), _f("", "informs")], tmp_path)
    assert [o["snippet_status"] for o in out] == ["unverified", "unverified", "none"]
    assert out[2]["severity"] == "informs" and "unverified" not in out[2]["summary"]


def test_crlf_files_match_and_bad_input_exits_2(tmp_path):
    (tmp_path / "a.sh").write_bytes(b"alpha\r\nbeta\r\n")
    assert _run([_f("beta")], tmp_path)[1][0]["snippet_status"] == "verified"
    p = subprocess.run([sys.executable, str(SCRIPT)], input="{}", capture_output=True, text=True)
    assert p.returncode == 2
