"""Pins for tree-retrieval-bump.py — execute digest Step 3's one-call bump.

The digest had the model run `tree-update.sh --increment <key> retrieval_count`
once per loaded node: one daemon write and one rewrite of `_tree.yaml` each.
The script sends the same increments as one `tree-update.sh --batch`. The
wrapper is reached through an injected runner here, and the daemon handler is
driven directly against a temp world, so nothing touches a live tree.
"""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
sys.path.insert(0, str(SCRIPTS))

_spec = importlib.util.spec_from_file_location(
    "tree_retrieval_bump", SCRIPTS / "tree-retrieval-bump.py")
trb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(trb)


def _not_found(i, key):
    return json.dumps({"error": "node_not_found",
                       "detail": "operation %d references non-existent node %r"
                                 % (i, key)}) + "\n"


def _fake_tree(counts, refuse=None):
    """A runner standing in for `tree-update.sh --batch` over a tree of counts.

    Like the daemon, it refuses the whole batch at the first op naming a
    missing node and writes nothing; `refuse` forces another refusal.
    """
    calls = []

    def run(argv, stdin):
        assert Path(argv[1]).name == "tree-update.sh" and argv[2:] == ["--batch"]
        ops = json.loads(stdin)["operations"]
        calls.append([o["key"] for o in ops])
        assert all(o["op"] == "increment" and o["field"] == "retrieval_count"
                   for o in ops)
        if refuse:
            return 1, "", refuse
        for i, o in enumerate(ops):
            if o["key"] not in counts:
                return 1, "", _not_found(i, o["key"])
        for o in ops:
            counts[o["key"]] += 1
        return 0, json.dumps([{"key": o["key"], "retrieval_count": counts[o["key"]]}
                              for o in reversed(ops)], indent=2), ""
    return run, calls


def _main(capsys, keys, runner):
    rc = trb.main(["--keys", keys], runner=runner)
    out = capsys.readouterr().out
    assert out.count("\n") == 1, "one JSON line"
    return rc, json.loads(out)


def test_one_batch_bumps_every_key(capsys):
    counts = {"a": 5, "b": 0, "c": 2}
    run, calls = _fake_tree(counts)
    rc, res = _main(capsys, "a,b,c", run)
    assert rc == 0 and res["result"] == "ok"
    assert calls == [["a", "b", "c"]]
    assert res["bumped"] == {"a": 6, "b": 1, "c": 3} and res["not_found"] == []


def test_duplicate_and_blank_keys_are_sent_once(capsys):
    counts = {"a": 1, "b": 1}
    run, calls = _fake_tree(counts)
    rc, res = _main(capsys, " a, b,,a ,", run)
    assert rc == 0 and calls == [["a", "b"]]
    assert counts == {"a": 2, "b": 2}


def test_unknown_key_is_dropped_and_the_rest_resent(capsys):
    counts = {"a": 1, "c": 4}
    run, calls = _fake_tree(counts)
    rc, res = _main(capsys, "a,ghost,c", run)
    assert rc == 3 and res["result"] == "partial"
    assert calls == [["a", "ghost", "c"], ["a", "c"]]
    assert res["not_found"] == ["ghost"] and res["bumped"] == {"a": 2, "c": 5}


def test_every_key_unknown_bumps_nothing(capsys):
    run, calls = _fake_tree({})
    rc, res = _main(capsys, "x,y", run)
    assert rc == 3 and res["bumped"] == {} and res["not_found"] == ["x", "y"]
    assert len(calls) == 2


def test_other_refusal_lists_no_key_and_does_not_resend(capsys):
    err = '{"error": "write_failed", "detail": "disk full"}\n'
    run, calls = _fake_tree({"a": 1, "b": 1}, refuse=err)
    rc, res = _main(capsys, "a,b", run)
    assert rc == 1 and res["result"] == "refused"
    assert res["bumped"] == {} and res["stderr"] == err
    assert res["sent"] == ["a", "b"] and len(calls) == 1


def test_not_found_naming_a_key_not_sent_is_not_guessed(capsys):
    def run(argv, stdin):
        return 1, "", _not_found(0, "someone-else")
    rc, res = _main(capsys, "a,b", run)
    assert rc == 1 and res["result"] == "refused" and res["bumped"] == {}
    assert res["not_found"] == []


@pytest.mark.parametrize("stdout", [
    "not json",
    "",
    json.dumps([{"key": "a", "retrieval_count": 2}]),  # b missing
    json.dumps([{"key": "a", "retrieval_count": 2},
                {"key": "b", "retrieval_count": "3"}]),  # no numeric count
    json.dumps({"ok": True}),
])
def test_unreadable_reply_exits_4_listing_no_key(capsys, stdout):
    rc, res = _main(capsys, "a,b", lambda argv, stdin: (0, stdout, ""))
    assert rc == 4 and res["result"] == "unknown" and res["bumped"] == {}
    assert res["sent"] == ["a", "b"]


def test_failed_call_exits_4(capsys):
    def run(argv, stdin):
        raise subprocess.TimeoutExpired(argv, 120)
    rc, res = _main(capsys, "a", run)
    assert rc == 4 and res["result"] == "unknown" and res["bumped"] == {}


def test_the_reply_is_read_as_utf8_whatever_the_box_locale(tmp_path):
    """The wrapper prints node summaries unescaped, so a reply can hold a curly quote. On a box
    whose locale is not UTF-8 the reply to a batch that landed must still be readable."""
    child = tmp_path / "reply.py"
    child.write_text("import sys\nsys.stdout.buffer.write('a \\u201d b'.encode('utf-8'))\n",
                     encoding="utf-8")
    probe = ("import importlib.util, sys\n"
             "spec = importlib.util.spec_from_file_location('trb', sys.argv[1])\n"
             "mod = importlib.util.module_from_spec(spec)\n"
             "spec.loader.exec_module(mod)\n"
             "print(ascii(mod._run([sys.executable, sys.argv[2]], '')))\n")
    env = dict(os.environ, LC_ALL="C", LANG="C", PYTHONUTF8="0", PYTHONCOERCECLOCALE="0")
    p = subprocess.run([sys.executable, "-c", probe, str(SCRIPTS / "tree-retrieval-bump.py"),
                        str(child)], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env, timeout=60)
    assert p.returncode == 0, p.stderr[-600:]
    assert p.stdout.strip() == "(0, 'a \\u201d b', '')"


def test_no_keys_makes_no_call(capsys):
    def run(argv, stdin):
        raise AssertionError("no call expected")
    rc, res = _main(capsys, " , ", run)
    assert rc == 0 and res == {"result": "ok", "bumped": {}, "not_found": []}


# ---- the real daemon handler, against a temp world ------------------------

_TREE = (
    "nodes:\n"
    "  root:\n"
    "    file: null\n"
    "    summary: Root node\n"
    "    depth: 0\n"
    "    children:\n"
    "    - one\n"
    "    - two\n"
    "    child_count: 2\n"
    "  one:\n"
    "    file: world/knowledge/tree/one.md\n"
    "    summary: One\n"
    "    depth: 1\n"
    "    parent: root\n"
    "    children: []\n"
    "    child_count: 0\n"
    "    retrieval_count: 3\n"
    "    times_helpful: 1\n"
    "  two:\n"
    "    file: world/knowledge/tree/two.md\n"
    "    summary: Two\n"
    "    depth: 1\n"
    "    parent: root\n"
    "    children: []\n"
    "    child_count: 0\n"
    "last_updated: '2026-01-01'\n"
    "entity_index: {}\n"
)


class _Paths:
    def __init__(self, world, meta):
        self.world, self.project_root, self.meta, self.state_dir = \
            world, REPO, meta, None


class _Ctx:
    def __init__(self, world, meta, body):
        self.paths = _Paths(world, meta)
        self.body = json.dumps(body).encode("utf-8")
        self.headers = {"x-mind-agent": "alpha"}
        self.query = {}


def _world(base, name):
    w = base / name
    (w / "knowledge" / "tree").mkdir(parents=True)
    (w / "knowledge" / "tree" / "_tree.yaml").write_text(_TREE, encoding="utf-8")
    (base / (name + "-meta")).mkdir()
    return w, base / (name + "-meta")


def _daemon_runner(tree_write, world, meta, seen):
    """tree-update.sh --batch, minus the HTTP hop: the handler's reply on
    stdout (its plain-array translation) or its error body on stderr, rc 1."""
    def run(argv, stdin):
        body = {"op": "batch", "operations": json.loads(stdin)["operations"]}
        resp = tree_write.write(_Ctx(world, meta, body))
        seen.append(resp.status)
        reply = json.loads(resp.body)
        if resp.status != 200:
            return 1, "", resp.body.decode("utf-8") + "\n"
        assert not reply["propagate"]
        return 0, json.dumps(reply["updated_nodes"], indent=2), ""
    return run


def test_batch_matches_per_key_increments_on_the_real_handler(tmp_path, capsys):
    pytest.importorskip("yaml")
    sys.path.insert(0, str(REPO))
    from mind_api.src.world import tree_write

    per_key, per_meta = _world(tmp_path, "per-key")
    for key in ("one", "two"):
        resp = tree_write.write(_Ctx(per_key, per_meta, {
            "op": "increment", "key": key, "field": "retrieval_count"}))
        assert resp.status == 200, resp.body

    batched, b_meta = _world(tmp_path, "batched")
    seen = []
    rc, res = _main(capsys, "one,ghost,two",
                    _daemon_runner(tree_write, batched, b_meta, seen))
    # The unknown key is refused by the daemon's own 404 and resent without it.
    assert seen == [404, 200]
    assert rc == 3 and res["not_found"] == ["ghost"]
    assert res["bumped"] == {"one": 4, "two": 1}
    tree = "knowledge/tree/_tree.yaml"
    assert (batched / tree).read_bytes() == (per_key / tree).read_bytes()


def test_wrapper_follows_the_repo_pattern():
    sh = SCRIPTS / "tree-retrieval-bump.sh"
    text = sh.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash\n")
    for line in ('set -euo pipefail',
                 'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                 'cd "$PROJECT_ROOT"',
                 'source "$CORE_ROOT/scripts/_platform.sh"',
                 'exec python3 "$CORE_ROOT/scripts/tree-retrieval-bump.py" "$@"'):
        assert line in text.splitlines()
    if os.name != "nt":
        assert os.stat(sh).st_mode & 0o777 == 0o755
        assert os.stat(SCRIPTS / "tree-retrieval-bump.py").st_mode & 0o777 == 0o644


def test_digest_bumps_in_one_call():
    text = (REPO / "core" / "config" / "execute-protocol-digest.md").read_text(
        encoding="utf-8")
    step3 = text[text.index("# Step 3: Read tree node"):text.index("# Step 4:")]
    step4 = text[text.index("# Step 4:"):text.index("# Step 4a:")]
    step5 = text[text.index("# Step 5: Evaluate sufficiency"):text.index("# Step 5b:")]
    assert "tree-update.sh --increment" not in text
    # Item 477: Step 3's bump rides Step 4's one execute-retrieve.sh call.
    assert "Bash: execute-retrieve.sh --goal {goal.id} --source {source} --category " \
           "{goal.category} --tree-nodes \"{primary_nodes, comma-joined}\"" in step4
    assert "tree-retrieval-bump.sh" not in step3
    assert "FOR EACH node_key in primary_nodes:" in step3
    assert "--active-content" in step3 and "▸ Tree nodes:" in step3
    assert "Bash: tree-retrieval-bump.sh --keys {those keys, comma-joined}" in step5
