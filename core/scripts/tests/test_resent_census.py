"""resent-census.py (): per-window chars of re-attached blocks, from a synthetic transcript."""
import importlib.util
import json
import pathlib

SPEC = importlib.util.spec_from_file_location(
    "resent_census", pathlib.Path(__file__).resolve().parents[1] / "resent-census.py")
RC = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(RC)


def _att(kind, **body):
    return {"type": "attachment", "attachment": dict(type=kind, **body)}


def _boundary(ts):
    return {"type": "system", "subtype": "compact_boundary", "timestamp": ts}


def _write(tmp_path, recs):
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join(json.dumps(r, separators=(",", ":")) for r in recs) + "\n")
    return str(p)


def test_counts_each_block_per_window_and_takes_the_last_copy(tmp_path):
    recs = [
        _att("invoked_skills", skills=[{"name": "alpha", "content": "x" * 10}]),  # before the first boundary
        _boundary("t1"),
        _att("invoked_skills", skills=[{"name": "alpha", "content": "x" * 100}]),
        _att("invoked_skills", skills=[{"name": "alpha", "content": "x" * 300}, {"name": "beta", "content": "y" * 50}]),
        _att("instructions", files=[{"content": "a" * 20}, {"content": "b" * 30}]),
        _att("skill_listing", content="z" * 7),
        {"type": "user", "message": {"content": "This session is being continued from a previous conversation that ran out of context. " + "s" * 40}},
        _boundary("t2"),
        _att("invoked_skills", skills=[{"name": "alpha", "content": "x" * 5}]),
    ]
    wins, _, kinds = RC.census(_write(tmp_path, recs))
    assert len(wins) == 2  # the span before the first boundary is not a window
    w1, w2 = wins
    assert w1["last"]["invoked_skill"] == {"alpha": 300, "beta": 50}, "the LAST attachment of the window, not a sum"
    assert w1["last"]["instructions"] == {"all": 50}
    assert w1["last"]["skill_listing"] == {"all": 7}
    assert w1["summary"] > 100
    assert w2["last"]["invoked_skill"] == {"alpha": 5} and w2["summary"] == 0
    assert kinds == {"invoked_skill", "instructions", "skill_listing"}


def test_zero_windows_is_refused_not_reported_clean(tmp_path):
    p = _write(tmp_path, [_att("invoked_skills", skills=[{"name": "a", "content": "x"}])])
    assert RC.main(["--transcript", p]) == 2, "a transcript with no compaction boundary has no window to measure"
