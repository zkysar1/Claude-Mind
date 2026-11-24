"""The content key through the REAL wrappers and a running daemon ().

OUTCOME 2: an add script returns a stable content key beside the id. OUTCOME 1, end to end:
the update-field wrappers take that key as --expect-key, so a write issued by an id that a merge
has since given to ANOTHER record is refused instead of landing on it.

Each case is the full wrapper -> daemon -> file cycle (isolated tmp dirs, never the live world),
like test_wrapper_rbguard (g-115-11557 reuses its harness). The key is checked against the record READ BACK FROM DISK, not against
a well-formed string: a wrapper that printed any 16 hex chars would otherwise pass.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from mind_api.src.store_registry import STORE_REGISTRY, content_key

REPO_ROOT = Path(__file__).resolve().parents[2]


def _run_wrapper(project_root: Path, script_name: str, args: list, *, stdin_data: str = ""):
    script = REPO_ROOT / "core" / "scripts" / script_name
    env = os.environ.copy()
    env["MSYS_NO_PATHCONV"] = "1"
    env["RT_DIR"] = str(project_root / "mind_api" / "state")
    env["MIND_AGENT"] = "alpha"
    env["MIND_RUNTIME_DISABLE_SPAWN"] = "1"
    return subprocess.run([shutil.which("bash") or "bash", script.as_posix()] + args,
                          capture_output=True, text=True, timeout=30,
                          input=stdin_data or None, env=env)


def _records(path: Path):
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _by_id(path: Path, rec_id: str) -> dict:
    for rec in _records(path):
        if rec.get("id") == rec_id:
            return rec
    raise AssertionError("%s not found on disk in %s" % (rec_id, path.name))


# script, store, base dir, file, a valid record
ADDS = [
    ("reasoning-bank-add.sh", "reasoning-bank", "world", "reasoning-bank.jsonl",
     {"title": "key probe about herbs", "type": "success", "category": "test-cat",
      "content": "dry the basil first", "applies_to": "framework"}),
    ("guardrails-add.sh", "guardrails", "world", "guardrails.jsonl",
     {"rule": "key probe: label every jar before storing it", "category": "test-guard",
      "trigger_condition": "before storing", "source": "g-115-11557-test",
      "when_to_use": "always"}),
    ("pattern-signatures-add.sh", "pattern-signatures", "world", "pattern-signatures.jsonl",
     {"name": "key probe pattern", "description": "a probe", "conditions": ["c-a"],
      "expected_outcome": "o-z"}),
    ("spark-questions-add.sh", "spark-questions", "meta", "spark-questions.jsonl",
     {"type": "question", "text": "Key probe question?", "category": "surprise"}),
]


@pytest.mark.parametrize("script,store,base,fname,rec", ADDS, ids=[a[0] for a in ADDS])
def test_the_add_script_prints_the_content_key_right_beside_the_id(
        running_daemon, script, store, base, fname, rec):
    project_root, _ = running_daemon

    r = _run_wrapper(project_root, script, [], stdin_data=json.dumps(rec))

    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    fields = list(out)
    assert fields[fields.index("id") + 1] == "content_key", fields
    stored = _by_id(project_root / base / fname, out["id"])
    assert out["content_key"] == content_key(STORE_REGISTRY[store], stored), \
        "the printed key is not the key of the record the daemon stored"
    assert "content_key" not in stored, "the key is derived and printed, never stored"


def test_the_printed_key_carries_a_write_to_the_authors_record_after_a_re_id(running_daemon):
    """Outcome 1 through the wrappers. The author adds A and keeps the key it printed; a merge
    re-ids A off its id and another record B holds it; the author, citing the old id, writes."""
    project_root, _ = running_daemon
    path = project_root / "world" / "reasoning-bank.jsonl"
    added = {}
    for title in ("author entry about herbs", "other entry about routers"):
        r = _run_wrapper(project_root, "reasoning-bank-add.sh", [], stdin_data=json.dumps(
            {"title": title, "type": "success", "category": "test-cat", "content": title + ".",
             "applies_to": "framework"}))
        assert r.returncode == 0, r.stderr
        added[title] = json.loads(r.stdout)
    a, b = added["author entry about herbs"], added["other entry about routers"]

    # the merge: A moves to a fresh id (stamped), B holds the id A was minted under
    lines, moved = [], "rb-9001"
    for rec in _records(path):
        if rec["id"] == a["id"]:
            rec["id"], rec["displaced_from"] = moved, a["id"]
        elif rec["id"] == b["id"]:
            rec["id"] = a["id"]
        lines.append(json.dumps(rec, ensure_ascii=True))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    before = path.read_bytes()

    # the author's key on the old id: refused, and says where the record went
    r = _run_wrapper(project_root, "reasoning-bank-update-field.sh",
                     [a["id"], "status", "retired", "--expect-key", a["content_key"]])
    assert r.returncode == 1, (r.returncode, r.stderr)
    assert "expect_key_mismatch" in r.stderr and moved in r.stderr, r.stderr
    # no key: the id names two records, so the write cannot choose
    r = _run_wrapper(project_root, "reasoning-bank-update-field.sh", [a["id"], "status", "retired"])
    assert r.returncode == 1, (r.returncode, r.stderr)
    assert "displaced_id_unasserted" in r.stderr, r.stderr
    assert path.read_bytes() == before, "a refusal changed the store"

    # the same key on the id the record moved to: written, and the proof the compare ran is shown
    r = _run_wrapper(project_root, "reasoning-bank-update-field.sh",
                     [moved, "status", "retired", "--expect-key", a["content_key"]])
    assert r.returncode == 0, (r.returncode, r.stderr)
    assert "precondition_checked record-key=" + a["content_key"] in r.stderr, r.stderr
    assert json.loads(r.stdout)["status"] == "retired"
    assert _by_id(path, moved)["status"] == "retired"
    assert _by_id(path, a["id"]).get("status") != "retired", "the other record was written"
