"""test_closure_note_archive.py — : the archive half of the shrink-floor override.

closure-note-archive.py runs before closure-evidence-write.sh replaces a prior
occurrence's outcome_note with --override-shrink. Its whole value is what it
REFUSES to let happen: an override after an archive that did not land. So the
failure cases are pinned as hard as the success case, and each one asserts the
exit code AND the `error=` line the shell caller keys on.

The end-to-end behaviour (the script retrying with the override, the order of
archive and write) is pinned in test_worker_closure_evidence.py
(TestSupersedeOverTheShrinkFloor); this file owns the helper alone.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
HELPER = SCRIPTS / "closure-note-archive.py"
GOAL = "g-777-01"

AUTO = ("[closure-evidence:auto] written 2026-08-20T04:00:00 by closure-evidence-write.sh "
        "(achievedCount=4) - absence of this line on a recurring goal means a human wrote "
        "the note, so it is never superseded; see g-115-7733.")


def _module():
    spec = importlib.util.spec_from_file_location("closure_note_archive", HELPER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run(world, stdin, *extra):
    env = {**os.environ, "MIND_WORLD": str(world)}
    proc = subprocess.run(
        [sys.executable, str(HELPER), "--goal", GOAL, *extra],
        input=stdin, capture_output=True, env=env, timeout=60)
    out = {}
    for line in proc.stdout.decode("utf-8").splitlines():
        k, _, v = line.partition("=")
        out[k] = v
    return proc.returncode, out


def _sink(world):
    return Path(world) / "audit-reports" / "goal-note-archive" / f"{GOAL}.outcome_note.md"


def test_archives_the_note_and_reads_it_back(tmp_path):
    note = "FIRST LESSON line\n" + "x" * 3000 + "\n" + AUTO + "\nHAND TAIL after the mark"
    rc, out = _run(tmp_path, note.encode("utf-8"), "--achieved", "5")
    assert rc == 0, out
    assert out["sink"] == str(_sink(tmp_path))
    assert out["chars"] == str(len(note))
    assert len(out["sha256"]) == 64
    body = _sink(tmp_path).read_text(encoding="utf-8")
    assert note in body, "the archived copy does not hold the note whole"
    assert f"sha256 {out['sha256']};" in body and "achievedCount=5" in body, (
        f"the header must name the hash and the occurrence that replaced the note: {body[:300]!r}")


def test_post_mark_chars_counts_only_text_after_the_last_mark(tmp_path):
    note = "head\n" + AUTO + "\n\nhand written after the grant\n[appended:x]"
    rc, out = _run(tmp_path, note.encode("utf-8"))
    assert rc == 0 and out["post_mark_chars"] == str(len("hand written after the grant\n[appended:x]")), out


def test_prose_that_only_mentions_the_mark_token_is_not_a_mark():
    mod = _module()
    # Starts with the token but lacks the written shape: prose, not provenance.
    prose = "[closure-evidence:auto] is the marker this script writes\nand then more text"
    assert mod.post_mark_chars(prose) == 0
    # The token mid-line is not a line-start mark either.
    assert mod.post_mark_chars("see " + AUTO + "\ntail") == 0
    # A real mark followed by nothing but blank lines has no hand-written tail.
    assert mod.post_mark_chars("head\n" + AUTO + "\n\n  \n") == 0


def test_a_retry_does_not_append_a_second_copy(tmp_path):
    note = "RETRIED NOTE " + "y" * 2500
    assert _run(tmp_path, note.encode("utf-8"))[0] == 0
    rc, out = _run(tmp_path, note.encode("utf-8"))
    assert rc == 0, out
    assert _sink(tmp_path).read_text(encoding="utf-8").count("RETRIED NOTE") == 1, (
        "a retry of a failed override doubled the archive")


def test_two_different_notes_both_stay_in_the_append_only_sink(tmp_path):
    assert _run(tmp_path, b"OCCURRENCE ONE NOTE " + b"a" * 2200)[0] == 0
    assert _run(tmp_path, b"OCCURRENCE TWO NOTE " + b"b" * 2200)[0] == 0
    body = _sink(tmp_path).read_text(encoding="utf-8")
    assert "OCCURRENCE ONE NOTE" in body and "OCCURRENCE TWO NOTE" in body


def test_an_empty_note_is_refused_and_nothing_is_written(tmp_path):
    rc, out = _run(tmp_path, b"  \n")
    assert rc == 1 and out.get("error"), out
    assert not _sink(tmp_path).exists()


def test_a_note_that_is_not_utf8_is_refused(tmp_path):
    rc, out = _run(tmp_path, b"\xff\xfe broken " + b"z" * 2100)
    assert rc == 1 and "UTF-8" in out.get("error", ""), out
    assert not _sink(tmp_path).exists()


def test_an_unwritable_world_is_refused_so_the_caller_overrides_nothing(tmp_path):
    # MIND_WORLD names a FILE, so the sink directory cannot be created.
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("x", encoding="utf-8")
    rc, out = _run(blocker, b"a note that must not be reported archived " + b"q" * 2100)
    assert rc == 1 and out.get("error"), out
    assert "sink" not in out, "an unverified archive reported a sink"


def test_the_sink_is_the_one_the_note_rotation_uses(tmp_path, monkeypatch):
    """One place to look for everything a note-history cut moved off a record."""
    sys.path.insert(0, str(SCRIPTS))
    try:
        import _paths
        spec = importlib.util.spec_from_file_location(
            "goal_field_append_for_sink", SCRIPTS / "goal-field-append.py")
        gfa = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gfa)
        monkeypatch.setattr(_paths, "WORLD_DIR", str(tmp_path))
        rotation_sink = gfa._sink_path(GOAL, "outcome_note")
    finally:
        sys.path.remove(str(SCRIPTS))
    monkeypatch.setenv("MIND_WORLD", str(tmp_path))
    assert _module().sink_path(GOAL, "outcome_note") == rotation_sink
