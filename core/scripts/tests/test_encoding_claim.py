"""encoding-claim: /aspirations-state-update Step 8's encoding coordination check, by script.

Pins the whole-tag match (list or comma string; a key inside a longer tag is no
match), that only another agent's post defers (this agent's own and the board
automation's do not), that a defer posts nothing and a write posts the fixed
"Encoding: <key>" intent, that a failed read never holds the write back and a
failed post never changes the verdict, and that Step 8 and the digest call the
script. No daemon: the IO helper is replaced.
"""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
_spec = importlib.util.spec_from_file_location("ec", SCRIPTS / "encoding-claim.py")
ec = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ec)


def _jsonl(*posts):
    return "\n".join(json.dumps({"type": "encoding", "author": a, "tags": t}) for a, t in posts)


def test_whole_tag_match_and_authors():
    posts = ec.parse_posts(_jsonl(("bravo", ["tree/retrieval"]), ("charlie", "x,tree/retrieval"),
                                  ("delta", ["tree/retrieval-extra"]), ("alpha", ["tree/retrieval"]),
                                  ("owncloud-sync", ["tree/retrieval"])))
    assert ec.others_on(posts, "tree/retrieval", "alpha") == ["bravo", "charlie"]
    assert ec.others_on(posts, "tree/other", "alpha") == []


def _cli(monkeypatch, capsys, board, post_rc=0, args=()):
    calls = []

    def run(script, *a, stdin=None):
        calls.append((script, a, stdin))
        if script == "board-read.sh":
            return SimpleNamespace(returncode=0 if board is not None else 1,
                                   stdout=board or "", stderr="down")
        return SimpleNamespace(returncode=post_rc, stdout="", stderr="refused")
    monkeypatch.setattr(ec, "_run", run)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    rc = ec.main(["--node", "tree/retrieval", *args])
    return rc, json.loads(capsys.readouterr().out), calls


def test_defer_posts_nothing(monkeypatch, capsys):
    rc, out, calls = _cli(monkeypatch, capsys, _jsonl(("bravo", ["tree/retrieval"])))
    assert rc == 0 and out["verdict"] == "defer" and out["by"] == ["bravo"]
    assert [c[0] for c in calls] == ["board-read.sh"]
    read_args = calls[0][1]
    assert read_args[read_args.index("--type") + 1] == "encoding"
    assert read_args[read_args.index("--since") + 1] == "30m"


def test_write_posts_the_intent(monkeypatch, capsys):
    rc, out, calls = _cli(monkeypatch, capsys, _jsonl(("alpha", ["tree/retrieval"])))
    assert out == {"node": "tree/retrieval", "verdict": "write", "posted": True}
    script, args, stdin = calls[1]
    assert script == "board-post.sh" and stdin == "Encoding: tree/retrieval\n"
    assert args == ("--channel", "coordination", "--type", "encoding", "--tags", "tree/retrieval")


def test_failures_never_hold_the_write(monkeypatch, capsys):
    _, out, _ = _cli(monkeypatch, capsys, None)
    assert out["verdict"] == "write" and out["board_unreadable"] is True
    _, out, _ = _cli(monkeypatch, capsys, "", post_rc=1)
    assert out["verdict"] == "write" and out["posted"] is False and "refused" in out["post_error"]
    _, out, calls = _cli(monkeypatch, capsys, "", args=("--no-post",))
    assert "posted" not in out and [c[0] for c in calls] == ["board-read.sh"]


def test_blank_key_is_refused(capsys):
    assert ec.main(["--node", "  "]) == 2
    assert "error" in json.loads(capsys.readouterr().out)


def test_step8_and_digest_call_the_script():
    skill = (REPO / ".claude/skills/aspirations-state-update/SKILL.md").read_text(encoding="utf-8")
    block = skill[skill.index("ENCODING COORDINATION CHECK"):skill.index("DEEP tree encoding")]
    assert "Bash: encoding-claim.sh --node {node.key}" in block
    assert "board-read.sh" not in block and "board-post.sh" not in block
    digest = (REPO / "core/config/encoding-protocol-digest.md").read_text(encoding="utf-8")
    section = digest[digest.index("## Section D"):digest.index("## Section E")]
    assert "encoding-claim.sh --node <node.key>" in section and "board-post.sh" not in section
