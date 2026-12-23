"""test_skill_gap_index.py — the read-only gap index the forge lanes read instead of the store.

skill-gap-index.py reads the store through skill-gap-record.py's `_read_gaps`
(meta-read.sh skill-gaps.yaml --json). Each test stands a fake in for that read
(`run(read_gaps=...)`) or for the wrapper call under it (`_sgr._run`), so nothing
touches meta/ or a daemon.
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
ROOT = SCRIPTS.parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

_spec = importlib.util.spec_from_file_location("skill_gap_index", SCRIPTS / "skill-gap-index.py")
sgi = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sgi)


def _gaps(n=600):
    gaps = [{"id": f"gap-{k:03d}", "status": "registered", "times_encountered": 1,
             "estimated_value": "low", "procedure_name": f"routine chore {k}",
             "description": f"filler text number {k}",
             "encounter_log": [{"date": "2026-12-01", "context": "x" * 400}]}
            for k in range(1, n + 1)]
    if n < 450:
        return gaps
    gaps[449].update(procedure_name="Rotate webhook signing secrets",
                     description="Rotates the webhook signing secrets and re-registers endpoints",
                     source="experience-mining", times_encountered=4, estimated_value="high")
    return gaps


def _run(capsys, argv, gaps):
    rc = sgi.run(argv, read_gaps=lambda: gaps)
    out = capsys.readouterr()
    return rc, out.out.splitlines(), out.err


def test_status_lists_only_that_status_and_counts_the_rest(capsys):
    gaps = _gaps(5)
    gaps[1]["status"] = "forged"
    gaps[4]["status"] = "forged"
    rc, lines, _ = _run(capsys, ["--status", "registered"], gaps)
    assert rc == 0 and lines[0] == "skill-gaps: 3 of 5 gaps are registered (not listed: forged 2)"
    assert [ln.split()[0] for ln in lines[1:-1]] == ["gap-001", "gap-003", "gap-004"]
    rc, lines, _ = _run(capsys, ["--status", "open"], gaps)
    assert rc == 1 and "no gap has status 'open'" in lines[0] and "registered 3, forged 2" in lines[0]


def test_full_index_is_one_line_per_gap_without_descriptions(capsys):
    gaps = _gaps(5)
    gaps.insert(2, "not a gap")
    rc, lines, _ = _run(capsys, [], gaps)
    assert rc == 0 and lines[0] == "skill-gaps: 5 gaps"
    body = lines[1:-1]
    assert len(body) == 5
    assert body[2].startswith("gap-003 gaps[3] registered enc=1 val=low src=- | routine chore 3")
    assert all("filler" not in b for b in body)


def test_id_prints_that_gap_and_a_missing_id_exits_1(capsys):
    rc, lines, _ = _run(capsys, ["--id", "gap-450"], _gaps())
    assert rc == 0 and lines[0].startswith("gap-450 gaps[449] ") and ": Rotates" in lines[0]
    rc, lines, _ = _run(capsys, ["--id", "gap-999"], _gaps())
    assert rc == 1 and "no gap carries id gap-999 (600 gaps searched)" in lines[0]
    with pytest.raises(SystemExit) as exc:
        sgi.run(["--id", "450"], read_gaps=lambda: [])
    assert exc.value.code == 2


@pytest.mark.parametrize("rc, out, needle", [
    (1, "", "store_unreadable"),
    (0, "Error: daemon down", "store_unparsable"),
    (0, json.dumps({"last_updated": None}), "store_malformed"),
])
def test_an_unreadable_store_exits_2_and_prints_no_index(capsys, monkeypatch, rc, out, needle):
    calls = []

    def fake(name, *argv):
        calls.append((name, argv))
        return rc, out, "boom"
    monkeypatch.setattr(sgi._sgr, "_run", fake)
    assert sgi.run([]) == 2
    got = capsys.readouterr()
    assert got.out == "" and needle in got.err
    # The read is the writer's own: meta-read.sh's meta path resolution, never a hard-coded path.
    assert calls == [("meta-read.sh", ("skill-gaps.yaml", "--json"))]


def test_the_read_goes_through_meta_read_json(capsys, monkeypatch):
    monkeypatch.setattr(sgi._sgr, "_run",
                        lambda name, *argv: (0, json.dumps({"gaps": _gaps(3)}), ""))
    assert sgi.run(["--id", "gap-002"]) == 0
    assert capsys.readouterr().out.startswith("gap-002 gaps[1] ")


LOOKUP_SITES = (".claude/skills/aspirations-spark/SKILL.md", "core/config/encode-session-lanes/full-pass.md",
                "core/config/reflect-modes/outcome-hypothesis-2.md", ".claude/skills/aspirations-consolidate/SKILL.md")


@pytest.mark.parametrize("rel", LOOKUP_SITES)
def test_a_gap_lookup_asks_the_writer_and_never_prints_the_store(rel):
    """One lookup, not two: the writer's {"find"}, which ranks the whole store."""
    text = (ROOT / rel).read_text(encoding="utf-8")
    assert """'{"find":"<""" in text and "skill-gap-index.sh" not in text, rel
    assert "meta-read.sh skill-gaps.yaml" not in text, rel


def test_forge_skill_lists_and_dismisses_from_the_index():
    text = (ROOT / ".claude/skills/forge-skill/SKILL.md").read_text(encoding="utf-8")
    assert "skill-gap-index.sh --status registered" in text and "skill-gap-index.sh --id <gap-id>" in text
    assert "meta-read.sh skill-gaps.yaml" not in text


def test_wrapper_execs_the_script():
    sh = SCRIPTS / "skill-gap-index.sh"
    assert os.access(sh, os.X_OK)
    assert 'exec python3 "$CORE_ROOT/scripts/skill-gap-index.py" "$@"' in sh.read_text(encoding="utf-8")
