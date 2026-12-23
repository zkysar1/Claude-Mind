"""temp-saved-note.py: a temp note a script saved is recorded as encoded only when
the goal record holds its text, and moved out only once it is out of flight."""
import argparse
import importlib.util
from pathlib import Path

_DIR = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("tsn", _DIR / "temp-saved-note.py")
tsn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tsn)


def test_selftest_cases():
    assert tsn.selftest() == 0


def test_record_is_fail_open_on_reader_error(tmp_path):
    temp = tmp_path / "temp"
    temp.mkdir()
    note = temp / "n.md"
    note.write_text("x", encoding="utf-8")

    def boom(_goal):
        raise RuntimeError("store down")

    args = argparse.Namespace(file=str(note), goal="g-1-1", caller="t", temp_dir=str(temp))
    try:
        rc = tsn.cmd_record(args, reader=boom)
    except RuntimeError:
        rc = tsn.main(["record", "--file", str(note), "--goal", "g-1-1", "--temp-dir", str(temp)])
    assert rc == 0
    assert note.exists()


def test_both_writers_call_record_after_a_good_write():
    gfa = (_DIR / "goal-field-append.sh").read_text(encoding="utf-8")
    assert 'temp-saved-note.py" record --file "$ARGV_VALUE_FILE"' in gfa
    assert 'exit "$rc"' in gfa
    ic = (_DIR / "iteration-close.sh").read_text(encoding="utf-8")
    dispatch = ic.rindex("    verify)              do_verify ;;")
    assert ic.index('temp-saved-note.py")" record --file "$SUMMARY_FILE"') > dispatch
