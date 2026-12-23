"""The own-cloud freeze tally and `mirror-health.sh --refreezes`.

The streaks file holds only the current conflict set, so nothing recorded which
paths froze again and again. The sweep now appends one tally line per path each
time its streak reaches the threshold from below, and mirror_health lists the
paths that froze on more than one day. These tests pin: one line per episode,
not per sweep; a new line after a reset; the bound on the file; and the report.
"""
import importlib.util
import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


ocs = _load("_ocs_tally_uut", "owncloud_sync.py")
mh = _load("_mh_tally_uut", "mirror_health.py")

T = ocs._CONFLICT_STREAK_THRESHOLD
P = "world/conventions/keeps-freezing.md"
Q = "world/conventions/froze-once.md"


def _sweep(tmp_path, monkeypatch, paths):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(ocs, "_post_conflict_alert", lambda *a: True)
    ocs._update_conflict_streaks({"conflict_paths": list(paths)})


def _tally(tmp_path):
    f = tmp_path / "owncloud-freeze-tally.jsonl"
    if not f.exists():
        return []
    return [json.loads(ln) for ln in f.read_text().splitlines() if ln.strip()]


def test_no_line_below_the_threshold(tmp_path, monkeypatch):
    for _ in range(T - 1):
        _sweep(tmp_path, monkeypatch, [P])
    assert _tally(tmp_path) == []


def test_one_line_per_episode_not_per_sweep(tmp_path, monkeypatch):
    for _ in range(T + 20):
        _sweep(tmp_path, monkeypatch, [P])
    rows = _tally(tmp_path)
    assert [r["path"] for r in rows] == [P]
    assert len(rows[0]["at"]) == 19


def test_a_reset_then_a_second_freeze_adds_a_second_line(tmp_path, monkeypatch):
    for _ in range(T):
        _sweep(tmp_path, monkeypatch, [P])
    _sweep(tmp_path, monkeypatch, [])  # reconciled: the path leaves the map
    for _ in range(T):
        _sweep(tmp_path, monkeypatch, [P])
    assert [r["path"] for r in _tally(tmp_path)] == [P, P]


def test_a_scoped_sweep_does_not_re_record_an_out_of_scope_wedge(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(ocs, "_post_conflict_alert", lambda *a: True)
    out = str(tmp_path / "world" / "c.md")
    for _ in range(T):
        ocs._update_conflict_streaks({"conflict_paths": [out]})
    ocs._update_conflict_streaks({"conflict_paths": []},
                                 scope=[tmp_path / "agents" / "alpha"])
    ocs._update_conflict_streaks({"conflict_paths": [out]})
    assert [r["path"] for r in _tally(tmp_path)] == [out]


def test_the_tally_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(ocs, "_FREEZE_TALLY_MAX_LINES", 5)
    monkeypatch.setattr(ocs, "_FREEZE_TALLY_KEEP_LINES", 3)
    ocs._record_freezes(["a", "b", "c", "d", "e"])
    assert len(_tally(tmp_path)) == 5
    ocs._record_freezes(["f"])
    assert [r["path"] for r in _tally(tmp_path)] == ["d", "e", "f"]


def test_a_failed_tally_write_never_reaches_the_sweep(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path))

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(ocs, "_write_runtime_file", boom)
    ocs._record_freezes([P])  # must not raise
    assert "freeze tally not saved" in capsys.readouterr().err


# ── the report ─────────────────────────────────────────────────────────────

def _line(path, at):
    return json.dumps({"path": path, "at": at})


def test_candidates_need_two_distinct_days():
    lines = [_line(P, "2026-12-01T10:00:00"), _line(P, "2026-12-03T09:00:00"),
             _line(P, "2026-12-03T18:00:00"),
             _line(Q, "2026-12-02T10:00:00"), _line(Q, "2026-12-02T11:00:00")]
    rows = mh.refreeze_candidates(lines)
    assert rows == [{"path": P, "days": 2, "freezes": 3,
                     "last": "2026-12-03T18:00:00"}]


def test_min_days_one_lists_every_frozen_path_most_days_first():
    lines = [_line(Q, "2026-12-02T10:00:00"), _line(P, "2026-12-01T10:00:00"),
             _line(P, "2026-12-04T10:00:00")]
    assert [r["path"] for r in mh.refreeze_candidates(lines, 1)] == [P, Q]


def test_malformed_lines_are_skipped():
    lines = ["", "not json", "[1, 2]", json.dumps({"path": 3, "at": "x"}),
             json.dumps({"path": P}), _line(P, "2026-12-01T10:00:00"),
             _line(P, "2026-12-05T10:00:00")]
    assert [r["path"] for r in mh.refreeze_candidates(lines)] == [P]


def test_cli_reads_the_tally_and_labels_the_handler(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path))
    (tmp_path / "owncloud-freeze-tally.jsonl").write_text("\n".join([
        _line(P, "2026-12-01T10:00:00"), _line(P, "2026-12-02T10:00:00"),
        _line(Q, "2026-12-02T10:00:00")]) + "\n")
    monkeypatch.setattr(mh, "_handler_registered", lambda p: False)
    assert mh.main(["--refreezes", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["tally_lines"] == 3
    assert out["candidates"] == [{"path": P, "days": 2, "freezes": 2,
                                  "last": "2026-12-02T10:00:00",
                                  "handler_registered": False}]
    assert mh.main(["--refreezes"]) == 0
    assert "NO handler registered" in capsys.readouterr().out


def test_cli_with_no_tally_reports_none(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path))
    assert mh.main(["--refreezes"]) == 0
    assert "0 path(s) froze" in capsys.readouterr().out


def test_handler_label_uses_the_real_classifier():
    """Positive control on the label: a tree node is merge-registered (branch 6
    of merge_handler_for), a made-up basename is not."""
    assert mh._handler_registered("world/knowledge/tree/system/x.md") is True
    assert mh._handler_registered("world/conventions/zz-not-a-store-q7.md") is False
