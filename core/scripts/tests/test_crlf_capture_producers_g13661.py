""": a producer whose stdout a shell captures with $(...) and then splits by line must write LF.

On Windows a text-mode stdout turns every print() into CRLF; $(...) strips only the final one, so every inner
line keeps its CR and an exact-match consumer matches nothing (guard-5779). Linux writes LF anyway, so the
test wraps stdout in a CRLF TextIOWrapper first, which is what Windows does, and checks the bytes.
"""
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]

HARNESS = (
    "import io, os, runpy, sys\n"
    "sys.stdout = io.TextIOWrapper(os.fdopen(os.dup(1), 'wb'), newline='\\r\\n')\n"
    "script = sys.argv[1]; sys.argv = sys.argv[1:]\n"
    "try:\n"
    "    runpy.run_path(script, run_name='__main__')\n"
    "except SystemExit:\n"
    "    pass\n"
    "sys.stdout.flush()\n"
)


def _run(script_text_or_path, args=(), inline=False, tmp=None):
    if inline:
        p = tmp / "snippet.py"
        p.write_text(script_text_or_path, encoding="utf-8")
        script = str(p)
    else:
        script = str(script_text_or_path)
    r = subprocess.run([sys.executable, "-c", HARNESS, script, *args], capture_output=True)
    return r.stdout


def test_control_a_plain_multiline_print_carries_cr_under_the_harness(tmp_path):
    out = _run("import sys\nprint('a')\nprint('b')\n", inline=True, tmp=tmp_path)
    assert b"a\r\nb\r\n" == out, out  # positive control: the harness reproduces the Windows shape


def test_reconfigure_newline_removes_the_cr_under_the_harness(tmp_path):
    out = _run("import sys\nsys.stdout.reconfigure(newline='\\n')\nprint('a')\nprint('b')\n", inline=True, tmp=tmp_path)
    assert out == b"a\nb\n", out


def test_seed_local_overlay_print_sentinels_writes_lf_only(tmp_path, monkeypatch):
    # The overlay lives in the world dir and no plant carries it, so the test brings its own world. Two tokens make
    # the capture multi-line (else the test proves nothing); reading exactly them back proves the seam reached the
    # overlay reader, not a world this box happens to have.
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "seed-local-scrub.yaml").write_text("sentinels:\n  - token-one\n  - token-two\n", encoding="utf-8")
    monkeypatch.setenv("MIND_WORLD", str(tmp_path))
    out = _run(SCRIPTS / "_seed_local_overlay.py", ["print-sentinels"])
    assert out == b"token-one\ntoken-two\n", out


def test_every_fixed_site_carries_the_reconfigure_line():
    for rel in ("append-only-stub-guard.py", "goal-store-resolve.py", "_seed_local_overlay.py", "orphan-root-sweep.sh"):
        text = (SCRIPTS / rel).read_text(encoding="utf-8")
        assert 'sys.stdout.reconfigure(newline="\\n")' in text, rel
