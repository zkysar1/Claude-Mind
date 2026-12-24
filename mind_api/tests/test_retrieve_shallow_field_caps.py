""" — a default (metadata-only) shallow retrieval cuts its long fields.

The result was bounded by item count only, so a few records with very large
fields made the output larger than a caller can read, and the rules in its
middle were never seen. Pattern signature `separation_markers` /
`expected_outcome`, guardrail `action_hint` and experience `summary` /
anchor contents are now cut to their head and tail (amendments are appended at
the end). A guardrail `rule` and `trigger_condition` are returned exactly as
stored, and `full_content=1` returns every field whole.
"""
from __future__ import annotations

import json
import urllib.parse
import urllib.request

CAT = "alpha-cat"
# Non-ASCII on purpose: "exactly as stored" has to hold past the JSON escaping.
RULE = "Never push before the probe — re-read the “answer” first. " * 20
TRIGGER = "before any push to a shared branch"
HINT = "HINT-HEAD " + "h" * 7000 + " HINT-TAIL"
MARKERS = [f"marker {i}: " + "m" * 1990 for i in range(10)]  # 20,000 chars
EXPECTED = "EXPECTED-HEAD " + "e" * 3000 + " EXPECTED-TAIL"
SUMMARY = "SUMMARY-HEAD " + "s" * 3000 + " SUMMARY-TAIL"
ANCHORS = [{"key": key, "content": "ANCHOR-HEAD " + "a" * 900 + " ANCHOR-TAIL"}
           for key in ("first-sha", "second-sha")]


def _seed(project_root):
    world = project_root / "world"
    guard = {"id": "guard-001", "rule": RULE, "category": CAT, "status": "active",
             "trigger_condition": TRIGGER, "action_hint": HINT,
             "created": "2026-07-01"}
    sig = {"id": "sig-001", "name": "alpha signature", "description": "d",
           "category": CAT, "status": "active", "conditions": ["alpha"],
           "expected_outcome": EXPECTED, "separation_markers": MARKERS,
           "created": "2026-07-01"}
    exp = {"id": "exp-alpha-one", "type": "goal_execution", "category": CAT,
           "summary": SUMMARY, "verbatim_anchors": ANCHORS,
           "content_path": "alpha/experience/exp-alpha-one.md",
           "created": "2026-07-01T10:00:00"}
    for path, rec in ((world / "guardrails.jsonl", guard),
                      (world / "pattern-signatures.jsonl", sig),
                      (project_root / "agents" / "alpha" / "experience.jsonl", exp)):
        path.write_text(json.dumps(rec) + "\n", encoding="utf-8")


def _retrieve(port, **query):
    url = f"http://127.0.0.1:{port}/v1/retrieve?" + urllib.parse.urlencode(
        dict(query, category=CAT, depth="shallow", read_only="1"))
    req = urllib.request.Request(url)
    req.add_header("X-Mind-Agent", "alpha")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _assert_cut(text, tag, limit):
    """Cut to `limit` chars at most, with the head and the appended tail kept."""
    assert len(text) <= limit, len(text)
    assert text.startswith(f"{tag}-HEAD ") and text.endswith(f" {tag}-TAIL")
    assert "chars] …" in text


def _only(data, bucket):
    rows = data[bucket]
    assert len(rows) == 1, f"{bucket}: {rows!r}"
    return rows[0]


def test_shallow_cuts_the_long_fields_and_keeps_the_rule_whole(running_daemon):
    project_root, port = running_daemon
    _seed(project_root)

    data = _retrieve(port)

    guard = _only(data, "guardrails")
    assert guard["rule"].encode("utf-8") == RULE.encode("utf-8")
    assert guard["trigger_condition"] == TRIGGER
    assert guard["id"] == "guard-001"
    _assert_cut(guard["action_hint"], "HINT", 640)

    sig = _only(data, "pattern_signatures")
    assert sig["id"] == "sig-001"
    markers = sig["separation_markers"]
    assert len(json.dumps(markers)) < 800
    assert markers[0].startswith("marker 0: ")
    assert markers[1] == "… 8 more …"
    assert markers[2].startswith("marker 9: ")
    _assert_cut(sig["expected_outcome"], "EXPECTED", 640)

    exp = _only(data, "experiences")
    _assert_cut(exp["summary"], "SUMMARY", 640)
    assert [a["key"] for a in exp["verbatim_anchors"]] == ["first-sha", "second-sha"]
    for anchor in exp["verbatim_anchors"]:
        _assert_cut(anchor["content"], "ANCHOR", 240)


def test_full_content_returns_every_field_whole(running_daemon):
    project_root, port = running_daemon
    _seed(project_root)
    _retrieve(port)  # a default call first: it must not cut the cached records

    data = _retrieve(port, full_content="1")

    assert _only(data, "guardrails")["action_hint"] == HINT
    sig = _only(data, "pattern_signatures")
    assert sig["separation_markers"] == MARKERS
    assert sig["expected_outcome"] == EXPECTED
    exp = _only(data, "experiences")
    assert exp["summary"] == SUMMARY
    assert exp["verbatim_anchors"] == ANCHORS
