"""Tests for encoding-decision.py (state-update Step 8 encode-or-skip decision)."""

import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "encoding-decision.py"
_spec = importlib.util.spec_from_file_location("encoding_decision", SCRIPT)
ed = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ed)


class FakeRuntime:
    """Stands in for wm-read / wm-set; never touches live working memory."""

    def __init__(self, sentinel="null", buffer=None, read_rc=0, set_rc=0):
        self.slots = {"force_tree_encoding": sentinel,
                      "sensory_buffer": json.dumps(buffer) if buffer is not None else "null"}
        self.read_rc, self.set_rc = read_rc, set_rc
        self.calls = []

    def __call__(self, cmd, stdin=None):
        j = " ".join(cmd)
        self.calls.append((j, stdin))
        if "wm-read.sh" in j:
            slot = cmd[cmd.index("--json") - 1]
            return self.read_rc, self.slots[slot] + "\n", "daemon down" if self.read_rc else ""
        if "wm-set.sh" in j:
            return self.set_rc, "", "refused" if self.set_rc else ""
        raise AssertionError(j)

    def sets(self):
        return [(c, v) for c, v in self.calls if "wm-set.sh" in c]

    def read_slots(self):
        return [c.split()[-2] for c, _ in self.calls if "wm-read.sh" in c]


def run(fake, **kw):
    args = dict(goal="g-1-01", title="Fix the retry", category="infra", status="completed", result_chars=800)
    args.update(kw)
    return ed.decide(args["goal"], args["title"], args["category"], args["status"],
                     args["result_chars"], kw.get("dry_run", False), run=fake)


def test_ordinary_goal_encodes_without_force():
    out = run(FakeRuntime())
    assert out["encode"] and not out["force_encoding"] and not out["skip_encoding"]
    assert out["chunks"] == [] and "errors" not in out


def test_investigation_title_over_500_chars_forces():
    out = run(FakeRuntime(), title="Investigate: why the queue stalls", result_chars=501)
    assert out["investigation"] and out["force_encoding"]


def test_investigation_needs_more_than_500_chars():
    assert not run(FakeRuntime(), title="Audit the hooks", result_chars=500)["investigation"]


def test_investigation_category_forces():
    assert run(FakeRuntime(), title="Look at logs", category="diagnosis")["investigation"]


def test_prefix_is_case_sensitive_like_the_skill():
    assert not run(FakeRuntime(), title="investigate lower", category="infra")["investigation"]


def test_short_output_skips():
    out = run(FakeRuntime(), result_chars=99)
    assert out["skip_encoding"] and out["skip_reason"] == "insufficient_output" and not out["encode"]


def test_blocked_goal_skips():
    out = run(FakeRuntime(), status="blocked")
    assert out["skip_reason"] == "goal_blocked" and not out["encode"]


def test_skip_does_not_read_the_buffer():
    fake = FakeRuntime(buffer=[{"source_goal": "g-1-01", "chunk_idx": 0}])
    out = run(fake, status="skipped")
    assert "sensory_buffer" not in fake.read_slots() and out["chunks"] == []


def test_string_sentinel_forces_and_is_cleared():
    fake = FakeRuntime(sentinel='"true"')
    out = run(fake, status="blocked")
    assert out["sentinel"] and out["force_encoding"] and out["skip_encoding"] and out["encode"]
    assert fake.sets() and fake.sets()[0][1] == '"false"' and out["sentinel_cleared"]


def test_bare_true_sentinel_also_counts():
    assert run(FakeRuntime(sentinel="true"))["sentinel"]


def test_false_sentinel_is_not_rewritten():
    fake = FakeRuntime(sentinel='"false"')
    assert not run(fake)["sentinel"] and fake.sets() == []


def test_dry_run_clears_nothing():
    fake = FakeRuntime(sentinel='"true"')
    out = run(fake, dry_run=True)
    assert out["sentinel"] and fake.sets() == [] and "sentinel_cleared" not in out


def test_failed_clear_is_reported():
    out = run(FakeRuntime(sentinel='"true"', set_rc=1))
    assert out["sentinel_cleared"] is False and out["errors"]


def test_chunks_are_this_goals_entries_with_chunk_idx():
    buf = [{"source_goal": "g-1-01", "chunk_idx": 0, "chunk_text": "a"},
           {"source_goal": "g-1-01", "observation": "no chunk"},
           {"source_goal": "g-2-02", "chunk_idx": 0},
           {"source_goal": "g-1-01", "chunk_idx": 1, "chunk_text": "b"}]
    out = run(FakeRuntime(buffer=buf))
    assert [c["chunk_text"] for c in out["chunks"]] == ["a", "b"]


def test_unreadable_slots_neither_force_nor_skip():
    out = run(FakeRuntime(read_rc=1))
    assert not out["sentinel"] and out["encode"] and out["chunks"] == []
    assert len(out["errors"]) == 2


def test_cli_prints_json(capsys, monkeypatch):
    fake = FakeRuntime()
    monkeypatch.setattr(ed, "default_run", fake)
    monkeypatch.setattr(ed.decide, "__defaults__", (False, fake))
    assert ed.main(["--goal", "g-1-01", "--result-chars", "50"]) == 0
    assert json.loads(capsys.readouterr().out)["skip_reason"] == "insufficient_output"
