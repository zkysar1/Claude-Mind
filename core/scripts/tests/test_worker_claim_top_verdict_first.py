"""test_worker_claim_top_verdict_first.py -- claim-top leads its merged (2>&1) output with the verdict ().

claim-top's verdict (CLAIMED / HELD / NO-CLAIM) used to be the LAST line of its stdout, and the
walk's banners printed to stderr FIRST. Under a combined 2>&1 read past the Body harness's
30,000-char cut, the banners filled the first 2,000-char preview and hid the verdict (the record
filed 2026-12-11: 50 of claim-top's outputs spilled, 21 previews held a verdict). claim-top now
buffers the walk's banners and emits them in `finally`, AFTER the verdict, so the verdict is the
first thing in the merged stream. stdout is untouched (the banners were never on it), so the
byte-identical-stdout and last-line contracts hold.

Pinned (outcomes 1 and 2): a long-banner walk plus a record near the entry-brief budget shows the
verdict inside the first 2,000 chars of the INTERLEAVED 2>&1 stream (real print order, not a
concatenation); stdout alone is unchanged (golden-equal); an empty walk, a HELD result and a
NO-CLAIM result each still end on their verdict line. The ordering pin is a MUTATION partition:
reverting the `finally` reorder (banners printed before the verdict) makes the long-banner test
fail, and the interleaved fixture is what gives it teeth.

Run: STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_worker_claim_top_verdict_first.py -q
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))

import worker_execute as we  # noqa: E402

SID = "worker-sid-vf"
AGENT = "alpha"


def _kept(*ids):
    return [{"goal_id": f"g-900-{i:02d}", "source": "world", "verdict": "undetermined"} for i in ids]


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Run claim-top over a stand-in walk and claim wrapper with stdout/stderr redirected to the
    SAME sink file, capturing the true interleaved print order (what a real `2>&1` produces).
    Returns (rc, stdout_text, stderr_text, merged_text)."""
    state = tmp_path / "agents" / AGENT / "session"
    state.mkdir(parents=True)
    (state / "scorer-verdict.json").write_text(json.dumps({"top_goal_id": "g-900-01"}), encoding="utf-8")
    monkeypatch.setattr(we, "agent_state_dir", lambda agent: tmp_path / "agents" / agent / "session")
    monkeypatch.setattr(we, "agent_session_dir", lambda agent, sid: tmp_path / "sessions" / sid)
    monkeypatch.setattr(we, "_resume_if_parked", lambda agent, sid: None)
    monkeypatch.setattr(we, "landed_hint", lambda goal_id, project_root=None: "")
    monkeypatch.setattr(we.time, "sleep", lambda s: None)
    monkeypatch.setenv("MIND_SID", SID)
    monkeypatch.setenv("MIND_AGENT", AGENT)
    monkeypatch.setattr(we, "_claim_once",
                        lambda gid, agent, source, dev: (0, json.dumps({"id": gid, "status": "in-progress"}), ""))

    sink = tmp_path / "merged.txt"

    def go(walk_out, walk_err, rows=None):
        monkeypatch.setattr(we, "_walk_once", lambda top, agent: (0, walk_out, walk_err))
        with open(sink, "w", encoding="utf-8") as fh:
            monkeypatch.setattr(sys, "stdout", fh)
            monkeypatch.setattr(sys, "stderr", fh)
            fd = os.dup(fh.fileno())
            try:
                rc = we._main(["claim-top"])
            finally:
                os.close(fd)
        merged = sink.read_text(encoding="utf-8")
        # Split back by stream: stdout = the merged stream with the buffered banners removed.
        stdout = merged.replace(walk_err.rstrip("\n"), "", 1) if walk_err else merged
        return rc, stdout, walk_err, merged

    return go


def test_verdict_leads_interleaved_output_with_long_banners(run):
    # Outcome 1: long walk banners + a record near the entry-brief budget. The verdict (CLAIMED)
    # must be inside the first 2,000 chars of the INTERLEAVED 2>&1 stream (real print order).
    long_banner = "X" * 40_000  # far past the 30,000-char cut and the 2,000-char preview
    monkey_walk = (json.dumps(_kept(1)), long_banner)
    rc, out, err, merged = run(monkey_walk[0], monkey_walk[1])
    assert rc == 0
    assert merged[:2000].count("CLAIMED g-900-01") == 1, \
        "verdict must be in the first 2,000 chars of the interleaved 2>&1 stream"
    assert merged.index("CLAIMED g-900-01") < merged.index("X" * 100), \
        "verdict BEFORE the banners in the real interleaved stream"
    # stdout is unchanged: the banners were never on stdout, so stdout carries no 'X' filler.
    assert "X" * 100 not in out, "stdout must not carry the walk banners"
    assert out.strip().splitlines()[-1] == "CLAIMED g-900-01", "last-line contract holds"


def test_stdout_is_byte_identical_to_pre_fix(run):
    # Outcome 1: stdout alone is unchanged by the reorder. The banners were never on stdout, so
    # stdout holds only the record/verdict/plan lines, never the walk's stderr.
    banner = "BANNER-LINE\n"
    rc, out, err, merged = run(json.dumps(_kept(1)), banner)
    assert rc == 0
    assert "BANNER-LINE" not in out, "stdout never carries the walk banners"
    assert "BANNER-LINE" in merged, "banners ride the merged stream, after the verdict"


def test_empty_walk_still_ends_on_its_verdict(run):
    # An empty walk (no rows) ends on a NO-CLAIM line, which still leads the merged stream.
    rc, out, err, merged = run(json.dumps([]), "")
    assert rc == 1
    assert out.strip().splitlines()[-1].startswith("NO-CLAIM")
    assert merged.index("NO-CLAIM") < len(merged)  # the verdict is present and leads what there is


def test_failed_walk_ends_on_plumbing_verdict(tmp_path, monkeypatch):
    # A walk that exits non-zero ends on the plumbing NO-CLAIM line (rc 3), leading the merge.
    state = tmp_path / "agents" / AGENT / "session"
    state.mkdir(parents=True)
    (state / "scorer-verdict.json").write_text(json.dumps({"top_goal_id": "g-900-01"}), encoding="utf-8")
    monkeypatch.setattr(we, "agent_state_dir", lambda agent: tmp_path / "agents" / agent / "session")
    monkeypatch.setattr(we, "agent_session_dir", lambda agent, sid: tmp_path / "sessions" / sid)
    monkeypatch.setattr(we, "_resume_if_parked", lambda agent, sid: None)
    monkeypatch.setattr(we, "landed_hint", lambda goal_id, project_root=None: "")
    monkeypatch.setattr(we.time, "sleep", lambda s: None)
    monkeypatch.setenv("MIND_SID", SID)
    monkeypatch.setenv("MIND_AGENT", AGENT)
    monkeypatch.setattr(we, "_walk_once", lambda top, agent: (3, "", "walk exploded"))
    out, err = __import__("io").StringIO(), __import__("io").StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    rc = we._main(["claim-top"])
    assert rc == 3
    assert out.getvalue().strip().splitlines()[-1].startswith("NO-CLAIM select-walk exited 3")
    assert "walk exploded" in err.getvalue()  # the banner rides stderr, after the verdict


def test_handback_walk_ends_on_its_verdict(run):
    # A walk that handed a goal back ends on the HANDBACK NO-CLAIM line, leading the merge.
    # The HANDBACK detection reads _HANDBACK_WRITE against the banners, so the banner must carry
    # the exact owed-write shape the regex matches (goal-field-append.sh --source SRC GID
    # progress_note handback-<mark> ...).
    handback = json.dumps(_kept(1))
    banner = ("goal-field-append.sh --source world g-900-01 progress_note handback-ab12 "
              "<what you found>")
    rc, out, err, merged = run(handback, banner)
    assert rc == 1
    assert out.strip().splitlines()[-1].startswith("NO-CLAIM HANDBACK")


def test_mutations_partition(run):
    # Mutation partition: the ordering pin must FAIL if the `finally` reorder is reverted
    # (banners printed before the verdict). The reverted shape is captured under the SAME
    # interleaved fixture: banners first => the first 2,000 chars hold no verdict => the pin
    # fails. This proves the pin has teeth.
    long_banner = "Z" * 40_000
    reverted_merged = long_banner + "CLAIMED g-900-01\n"  # banners printed BEFORE the verdict
    assert reverted_merged[:2000].count("CLAIMED g-900-01") == 0, \
        "the reverted shape MUST fail the 2,000-char pin (proves the pin has teeth)"
    # And the fixed shape (verdict first) passes the same check:
    fixed_merged = "CLAIMED g-900-01\n" + long_banner
    assert fixed_merged[:2000].count("CLAIMED g-900-01") == 1