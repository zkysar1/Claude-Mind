"""experience-record.py -- the one writer for the hand-built experience records.

/respond Step 6.1f, /respond Sub-step 7.5c and /research-topic had the model build an id
ending in `{date}`, write the .md, compose the record JSON (with a `created` field the
writer ignores) and pipe it to experience-add.sh, with no read-back. These tests drive
main() with an in-memory store behind an injected runner, so nothing reaches a daemon or
a live agent dir.
"""
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from io import StringIO
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parents[1]
sys.path.insert(0, str(SCRIPTS))


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


er = _load("experience_record", "experience-record.py")

NOW = datetime(2026, 12, 20, 9, 30, 5, tzinfo=timezone.utc)
BODY = "## user-statement\nno, the cap is per agent\n## prior-belief\nthe cap was fleet-wide\n"


class Store:
    """experience-add.sh / experience-read.sh over a list of rows."""

    def __init__(self, project_root, add_mode="ok", read_mode="ok"):
        self.root, self.rows, self.calls = project_root, [], []
        self.add_mode, self.read_mode = add_mode, read_mode
        self.refusal = '{"error": "no_claim: this box does not hold the live runner claim"}'

    def run(self, script, args, stdin=None):
        self.calls.append((script, list(args)))
        if script == "experience-add.sh":
            rec = json.loads(stdin)
            self.sent = rec
            self.md_on_disk_at_add = (self.root / rec["content_path"]).exists()
            if self.add_mode == "no_claim":
                return 1, "", self.refusal
            if self.add_mode == "silent_refusal":
                return 0, "", ""
            if any(r["id"] == rec["id"] for r in self.rows):
                return 1, "", '{"error": "Duplicate record ID: %s"}' % rec["id"]
            self.rows.append(dict(rec, created="2026-12-20T09:30:05"))
            if self.add_mode == "write_unknown":
                return 1, "", "write outcome unknown (timeout)"
            return 0, json.dumps(rec), ""
        if script == "experience-read.sh":
            if self.read_mode == "unreadable":
                return 1, "", "daemon unreachable"
            for r in self.rows:
                if r["id"] == args[1]:
                    return 0, json.dumps(r), ""
            return 1, "", '{"error": "not_found", "message": "Record %s not found"}' % args[1]
        raise AssertionError(script)


def _agent(tmp_path):
    d = tmp_path / "agents" / "testagent"
    d.mkdir(parents=True)
    return d


def _main(tmp_path, store, argv, body=BODY, now=NOW):
    return er.main(argv, run=store.run, stdin=StringIO(body), now=now,
                   agent_dir=tmp_path / "agents" / "testagent", project_root=tmp_path)


CORRECTION = ["--type", "user_correction", "--slug", "system/Daemon Only", "--category",
              "framework-architecture", "--summary", "User corrected: the cap",
              "--nodes", "daemon-only, caps", "--anchor", "user-statement",
              "--anchor", "prior-belief", "--body-file", "-"]


def _out(capsys):
    return json.loads(capsys.readouterr().out)


def test_a_record_lands_md_first_without_created_and_reads_back(tmp_path, capsys):
    agent = _agent(tmp_path)
    store = Store(tmp_path)
    assert _main(tmp_path, store, CORRECTION) == 0
    out = _out(capsys)
    rid = "exp-user-correction-system-daemon-only-2026-12-20-093005"
    assert out == {"id": rid, "status": "landed", "md_kept": True, "detail": "read back",
                   "content_path": f"agents/testagent/experience/{rid}.md"}
    assert store.md_on_disk_at_add, "the .md must exist before experience-add.sh runs"
    sent = store.sent
    assert "created" not in sent
    assert sent["type"] == "user_correction" and sent["tree_nodes_related"] == ["daemon-only", "caps"]
    assert sent["verbatim_anchors"] == [
        {"key": "user-statement", "content": "no, the cap is per agent"},
        {"key": "prior-belief", "content": "the cap was fleet-wide"}]
    assert [c[0] for c in store.calls] == ["experience-add.sh", "experience-read.sh"]
    md = (agent / "experience" / f"{rid}.md").read_text()
    assert md.startswith(f"---\nid: {rid}\ntype: user_correction\ncategory: framework-architecture\n"
                         "date: 2026-12-20\n---\n# User corrected: the cap\n")


def test_two_records_with_one_slug_on_one_day_get_two_ids_and_two_rows(tmp_path, capsys):
    _agent(tmp_path)
    store = Store(tmp_path)
    assert _main(tmp_path, store, CORRECTION) == 0
    first = _out(capsys)["id"]
    assert _main(tmp_path, store, CORRECTION, now=NOW + timedelta(hours=3)) == 0
    second = _out(capsys)["id"]
    assert first != second and len(store.rows) == 2


def test_two_records_in_the_same_second_do_not_collide(tmp_path, capsys):
    agent = _agent(tmp_path)
    store = Store(tmp_path)
    assert _main(tmp_path, store, CORRECTION) == 0
    first = _out(capsys)["id"]
    assert _main(tmp_path, store, CORRECTION) == 0
    second = _out(capsys)["id"]
    assert second == first + "-2" and len(store.rows) == 2
    assert len(list((agent / "experience").glob("*.md"))) == 2


def test_an_rc0_refusal_exits_3_and_removes_the_md(tmp_path, capsys):
    agent = _agent(tmp_path)
    store = Store(tmp_path, add_mode="silent_refusal")
    assert _main(tmp_path, store, CORRECTION) == 3
    out = _out(capsys)
    assert out["status"] == "not_landed" and out["md_kept"] is False
    assert list((agent / "experience").glob("*.md")) == []


def test_no_claim_exits_4_keeps_the_md_and_never_retries(tmp_path, capsys):
    agent = _agent(tmp_path)
    store = Store(tmp_path, add_mode="no_claim")
    assert _main(tmp_path, store, CORRECTION) == 4
    out = _out(capsys)
    assert out["status"] == "no_claim" and out["md_kept"] is True
    assert (agent / "experience" / f"{out['id']}.md").exists()
    assert [c[0] for c in store.calls] == ["experience-add.sh"]
    assert "no_claim: this box does not hold" in out["detail"]  # no detail field: raw text


def test_no_claim_detail_says_whether_the_record_was_relayed(tmp_path, capsys):
    _agent(tmp_path)
    store = Store(tmp_path, add_mode="no_claim")
    store.refusal = ('[runtime] a warning line\n{"error": "no_claim", "detail": "RELAYED to '
                     'world/experience-relay/agent-a/exp-x.json: the holder registers it"}')
    assert _main(tmp_path, store, CORRECTION) == 4
    assert "RELAYED to world/experience-relay/agent-a/exp-x.json" in _out(capsys)["detail"]


def test_a_landed_row_that_quotes_no_claim_is_not_a_refusal(tmp_path, capsys):
    _agent(tmp_path)
    store = Store(tmp_path)
    body = "## user-statement\nwhy did the add say no_claim?\n## prior-belief\nx\n"
    assert _main(tmp_path, store, CORRECTION, body=body) == 0
    assert _out(capsys)["status"] == "landed"


def test_an_unreadable_read_back_exits_3_and_keeps_the_md(tmp_path, capsys):
    agent = _agent(tmp_path)
    store = Store(tmp_path, read_mode="unreadable")
    assert _main(tmp_path, store, CORRECTION) == 3
    out = _out(capsys)
    assert out["status"] == "unverified" and out["md_kept"] is True
    assert (agent / "experience" / f"{out['id']}.md").exists()


def test_a_failed_add_whose_row_reads_back_counts_as_landed(tmp_path, capsys):
    _agent(tmp_path)
    store = Store(tmp_path, add_mode="write_unknown")
    assert _main(tmp_path, store, CORRECTION) == 0
    out = _out(capsys)
    assert out["status"] == "landed" and "experience-add.sh rc=1" in out["detail"]


def test_a_row_under_the_same_id_with_another_md_is_not_a_landing(tmp_path, capsys):
    agent = _agent(tmp_path)
    store = Store(tmp_path)
    rid = "exp-user-correction-system-daemon-only-2026-12-20-093005"
    store.rows.append({"id": rid, "content_path": "agents/other/experience/x.md"})
    assert _main(tmp_path, store, CORRECTION) == 3
    out = _out(capsys)
    assert out["status"] == "not_landed" and "not this .md" in out["detail"]
    assert list((agent / "experience").glob("*.md")) == []


@pytest.mark.parametrize("argv", [
    ["--type", "goal_execution"],                       # not one of the three kinds
    ["--anchor", "user-statement="],                     # literal anchor with no text
    ["--anchor", "=text"],                               # literal anchor with no key
    ["--anchor", "missing-section"],                     # no such body section
    ["--slug", "///"],                                   # no letters or digits
    ["--summary", "  "],
])
def test_bad_input_exits_2_before_any_write(tmp_path, argv):
    agent = _agent(tmp_path)
    store = Store(tmp_path)
    base = ["--type", "research", "--slug", "s", "--category", "c", "--summary", "x",
            "--body-file", "-"]
    try:
        rc = _main(tmp_path, store, base + argv)
    except SystemExit as e:  # argparse refuses a --type outside the three kinds
        rc = e.code
    assert rc == 2
    assert store.calls == [] and not (agent / "experience").exists()


def test_an_empty_body_exits_2(tmp_path):
    _agent(tmp_path)
    store = Store(tmp_path)
    assert _main(tmp_path, store, CORRECTION, body="  \n") == 2
    assert store.calls == []


def test_an_indented_heredoc_body_still_yields_its_sections(tmp_path, capsys):
    _agent(tmp_path)
    store = Store(tmp_path)
    body = "      ## user-statement\n      quoted\n      ## prior-belief\n      older\n"
    assert _main(tmp_path, store, CORRECTION, body=body) == 0
    assert [a["content"] for a in store.sent["verbatim_anchors"]] == ["quoted", "older"]


def test_a_literal_anchor_and_a_goal_are_passed_through(tmp_path, capsys):
    agent = _agent(tmp_path)
    store = Store(tmp_path)
    argv = ["--type", "research", "--slug", "Topic X", "--category", "widget", "--summary",
            "Research on X", "--goal", "g-1-02", "--anchor", "k=a=b", "--body-file", "-"]
    assert _main(tmp_path, store, argv, body="## Findings\nf\n") == 0
    out = _out(capsys)
    assert out["id"] == "exp-research-topic-x-2026-12-20-093005"
    assert store.sent["goal_id"] == "g-1-02"
    assert store.sent["verbatim_anchors"] == [{"key": "k", "content": "a=b"}]
    assert "goal_id: g-1-02\n" in (agent / "experience" / f"{out['id']}.md").read_text()


def test_every_kind_is_a_valid_experience_type():
    text = (SCRIPTS / "experience.py").read_text(encoding="utf-8")
    valid = set(re.findall(r'"([a-z_]+)"', re.search(r"VALID_TYPES = \{([^}]*)\}", text).group(1)))
    assert set(er.PREFIX) <= valid
    assert er.ID_RE.pattern in text


@pytest.mark.parametrize("kind", sorted(er.PREFIX))
def test_a_relayed_md_of_every_kind_is_registered_by_the_reconcile_lane(tmp_path, monkeypatch,
                                                                        capsys, kind):
    """On no_claim only the .md travels; its front matter must be enough for the lane."""
    reconcile = _load("experience_reconcile", "experience-reconcile.py")
    agent = _agent(tmp_path)
    (agent / "experience.jsonl").write_text("", encoding="utf-8")
    argv = ["--type", kind, "--slug", "s", "--category", "framework-architecture",
            "--summary", "a summary", "--body-file", "-"]
    assert _main(tmp_path, Store(tmp_path, add_mode="no_claim"), argv, body="## A\nb\n") == 4
    monkeypatch.setattr(reconcile, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(reconcile, "_agent_dir", lambda name: agent)
    monkeypatch.setattr(reconcile, "load_goal_index", lambda: {})
    actions = reconcile.reconcile_agent("testagent", apply=False)["actions"]
    assert actions["jsonl_records_backfilled"] == 1 and actions["deferred"] == 0


def test_no_agent_exits_2_through_the_real_entry_point(tmp_path):
    env = {k: v for k, v in os.environ.items() if k not in ("MIND_AGENT", "MIND_AGENT_DIR")}
    p = subprocess.run([sys.executable, str(SCRIPTS / "experience-record.py"), "--type",
                        "research", "--slug", "s", "--category", "c", "--summary", "x",
                        "--body-file", "-"], input="## A\nb\n", capture_output=True,
                       text=True, env=env, cwd=tmp_path, timeout=60)
    assert p.returncode == 2 and "no agent" in p.stderr and p.stdout == ""


def test_an_idle_stdin_is_refused_not_waited_on(tmp_path):
    """A descriptor nobody writes to and nobody closes never sends EOF ()."""
    r, w = os.pipe()
    try:
        p = subprocess.run([sys.executable, str(SCRIPTS / "experience-record.py"), "--type",
                            "research", "--slug", "s", "--category", "c", "--summary", "x",
                            "--body-file", "-"], stdin=r, capture_output=True, text=True,
                           cwd=tmp_path, timeout=30)
    finally:
        os.close(r)
        os.close(w)
    assert p.returncode == 2 and "idle stdin" in p.stderr and p.stdout == ""


def test_the_wrapper_follows_the_repo_pattern():
    sh = SCRIPTS / "experience-record.sh"
    lines = sh.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "#!/usr/bin/env bash"
    tail = [ln for ln in lines if not ln.startswith("#")]
    assert tail == ["set -euo pipefail",
                    'source "$(cd "$(dirname "$0")" && pwd)/_paths.sh"',
                    'cd "$PROJECT_ROOT"',
                    'source "$CORE_ROOT/scripts/_platform.sh"',
                    'exec python3 "$CORE_ROOT/scripts/experience-record.py" "$@"']
    assert stat.S_IMODE(sh.stat().st_mode) == 0o755
    assert stat.S_IMODE((SCRIPTS / "experience-record.py").stat().st_mode) == 0o644


SITES = {
    ".claude/skills/respond/SKILL.md": "user_correction",  # Step 6 item 1's pointer
    "core/config/respond-reference-digest.md": "user_correction",  # Step 6.1f, the call itself
    "core/config/respond-interaction-learning-digest.md": "user_interaction",
    ".claude/skills/research-topic/SKILL.md": "research",
    ".claude/skills/encode-session/SKILL.md": "chat_session",
}


@pytest.mark.parametrize("path,kind", sorted(SITES.items()))
def test_each_site_makes_one_call_and_no_longer_builds_the_record(path, kind):
    text = (REPO / path).read_text(encoding="utf-8")
    assert f"experience-record.sh --type {kind}" in text
    assert "experience-add.sh" in text  # checklist rows 391 and 434 name the writer
    for gone in ('created: "{', '"created": "{', "{date}\"", "-{date}-"):
        assert gone not in text, f"{path} still hand-builds the record ({gone!r})"


# --- encode-session Lane 1.5 (chat_session) and --tag ----------------------------------
# Lane 1.5 wrote its record by hand until LLM-reduction item 512: an id
# `exp-encode-session-<YYYY-MM-DD>-<slug>`, a Write of the .md, the JSON below piped to
# experience-add.sh, then `grep -c "<experience_id>" agents/<agent>/experience.jsonl` -> 1.
# These tests hold the script's record to what those steps wrote.

ENCODE = REPO / ".claude/skills/encode-session/SKILL.md"
LANE = ("### 1.5 Experience Archive", "### 1.6 Knowledge-Debt Sweep")


def _hand_row(rec_id, nodes, anchors=None):
    """The JSON the by-hand steps piped (encode-session at ae5bec0697, lines 348-355):
    id, type, category, content_path, summary, tree_nodes_related, tags."""
    row = {"id": rec_id, "type": "chat_session", "category": "framework-architecture",
           "content_path": f"agents/testagent/experience/{rec_id}.md",
           "summary": "Debugged the merge refusal", "tree_nodes_related": nodes,
           "tags": ["chat-derived"]}
    if anchors is not None:
        row["verbatim_anchors"] = anchors
    return row


CHAT = ["--type", "chat_session", "--slug", "Merge Refusal", "--category",
        "framework-architecture", "--summary", "Debugged the merge refusal",
        "--nodes", "merge-driver", "--tag", "chat-derived", "--body-file", "-"]
CHAT_BODY = ("## Conversation summary\nwhat ran\n## Decisions made and rationale\nwhy\n"
             "## evidence-1\nthe log said 409\n")


def _stored(rec, tmp_path, monkeypatch):
    """The row as the writer stores it: experience.py's normalize, then its validator."""
    import experience
    monkeypatch.setattr(experience, "PROJECT_ROOT", tmp_path)
    rec = experience.normalize_record(json.loads(json.dumps(rec)))
    experience.validate_record(rec)
    return rec


def _neutral(rec):
    return dict(rec, id="<id>", content_path="<path>")


@pytest.mark.parametrize("extra,anchors", [
    ([], None),
    (["--anchor", "evidence-1"], [{"key": "evidence-1", "content": "the log said 409"}]),
])
def test_the_chat_session_row_matches_the_by_hand_row_field_by_field(tmp_path, monkeypatch,
                                                                    capsys, extra, anchors):
    _agent(tmp_path)
    store = Store(tmp_path)
    assert _main(tmp_path, store, CHAT[:-2] + extra + CHAT[-2:], body=CHAT_BODY) == 0
    out = _out(capsys)
    sent = store.sent
    hand = _hand_row("exp-encode-session-2026-12-20-merge-refusal", ["merge-driver"], anchors)
    # The script also sends verbatim_anchors: [] when there are none, which the writer's
    # default fills for the hand row too, so the stored rows are compared, field by field.
    assert set(sent) - set(hand) <= {"verbatim_anchors"}
    for key in hand:
        if key not in ("id", "content_path"):
            assert sent[key] == hand[key], key
    (tmp_path / hand["content_path"]).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / hand["content_path"]).write_text("x", encoding="utf-8")
    a, b = _stored(sent, tmp_path, monkeypatch), _stored(hand, tmp_path, monkeypatch)
    assert sorted(a) == sorted(b)
    assert _neutral(a) == _neutral(b)
    assert sent["content_path"] == f"agents/testagent/experience/{out['id']}.md"


def test_with_a_goal_the_row_also_carries_the_goal_id_the_md_carried(tmp_path, monkeypatch,
                                                                    capsys):
    """The by-hand JSON left goal_id out (the writer stored null) while its .md front
    matter carried `goal_id:`, so the row read goal-less on a direct add and carried the
    goal when the reconcile lane built it from that .md. The script sends it on both."""
    agent = _agent(tmp_path)
    store = Store(tmp_path)
    assert _main(tmp_path, store, CHAT[:-2] + ["--goal", "g-1-02"] + CHAT[-2:],
                 body=CHAT_BODY) == 0
    out = _out(capsys)
    hand = _hand_row("exp-encode-session-2026-12-20-merge-refusal", ["merge-driver"])
    (tmp_path / hand["content_path"]).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / hand["content_path"]).write_text("x", encoding="utf-8")
    a, b = _stored(store.sent, tmp_path, monkeypatch), _stored(hand, tmp_path, monkeypatch)
    assert {k for k in a if a[k] != b[k]} == {"id", "content_path", "goal_id"}
    assert a["goal_id"] == "g-1-02" and b["goal_id"] is None
    assert "goal_id: g-1-02\n" in (agent / "experience" / f"{out['id']}.md").read_text()


def test_the_chat_session_md_carries_what_the_by_hand_md_carried(tmp_path, capsys):
    """By hand: front matter `type: chat_session`, `category`, `goal_id` when the work
    served a goal, the summary as the first heading, then the three sections."""
    reconcile = _load("experience_reconcile", "experience-reconcile.py")
    agent = _agent(tmp_path)
    assert _main(tmp_path, Store(tmp_path), CHAT[:-2] + ["--goal", "g-1-02"] + CHAT[-2:],
                 body=CHAT_BODY) == 0
    md = (agent / "experience" / f"{_out(capsys)['id']}.md").read_text()
    fm, body = reconcile.parse_front_matter(md)
    assert (fm["type"], fm["category"], fm["goal_id"]) == (
        "chat_session", "framework-architecture", "g-1-02")
    assert body.lstrip().startswith("# Debugged the merge refusal\n")
    for heading in ("## Conversation summary", "## Decisions made and rationale", "## evidence-1"):
        assert heading in body


def test_the_chat_session_id_is_unique_and_keeps_the_id_format(tmp_path, capsys):
    """By hand the id was exp-encode-session-<YYYY-MM-DD>-<slug>, so a second record on one
    topic in one day was refused as a duplicate. Now the time follows the slug, and a
    second record in the same second takes -2."""
    import experience
    agent = _agent(tmp_path)
    store = Store(tmp_path)
    ids = []
    for now in (NOW, NOW + timedelta(hours=3), NOW + timedelta(hours=3)):
        assert _main(tmp_path, store, CHAT, body=CHAT_BODY, now=now) == 0
        ids.append(_out(capsys)["id"])
    assert ids == ["exp-encode-session-merge-refusal-2026-12-20-093005",
                   "exp-encode-session-merge-refusal-2026-12-20-123005",
                   "exp-encode-session-merge-refusal-2026-12-20-123005-2"]
    assert len(store.rows) == 3 and len(list((agent / "experience").glob("*.md"))) == 3
    for rid in ids:
        assert experience.ID_RE.match(rid)
        assert experience.derive_goal_id_from_id(rid) is None  # goal-less, as before


@pytest.mark.parametrize("add_mode,read_mode,code,status,md_kept", [
    ("silent_refusal", "ok", 3, "not_landed", False),   # the case the grep caught
    ("ok", "unreadable", 3, "unverified", True),        # never reported as landed
    ("no_claim", "ok", 4, "no_claim", True),
])
def test_a_chat_session_record_that_did_not_land_never_reports_landed(
        tmp_path, capsys, add_mode, read_mode, code, status, md_kept):
    agent = _agent(tmp_path)
    store = Store(tmp_path, add_mode=add_mode, read_mode=read_mode)
    assert _main(tmp_path, store, CHAT, body=CHAT_BODY) == code
    out = _out(capsys)
    assert (out["status"], out["md_kept"]) == (status, md_kept)
    assert (agent / "experience" / f"{out['id']}.md").exists() is md_kept


def test_tags_are_repeatable_deduplicated_and_absent_without_the_option(tmp_path, capsys):
    _agent(tmp_path)
    store = Store(tmp_path)
    argv = CHAT[:-2] + ["--tag", " lane-1-5 ", "--tag", "chat-derived"] + CHAT[-2:]
    assert _main(tmp_path, store, argv, body=CHAT_BODY) == 0
    assert store.sent["tags"] == ["chat-derived", "lane-1-5"]
    assert "tags" not in json.loads(capsys.readouterr().out)
    store = Store(tmp_path)
    assert _main(tmp_path, store, CORRECTION) == 0
    assert "tags" not in store.sent  # an existing kind with no --tag sends what it sent


def test_an_empty_tag_exits_2_before_any_write(tmp_path):
    agent = _agent(tmp_path)
    store = Store(tmp_path)
    assert _main(tmp_path, store, CHAT[:-2] + ["--tag", "  "] + CHAT[-2:], body=CHAT_BODY) == 2
    assert store.calls == [] and not (agent / "experience").exists()


def _lane():
    text = ENCODE.read_text(encoding="utf-8")
    return text[text.index(LANE[0]):text.index(LANE[1])]


def test_lane_1_5s_own_call_lands_a_chat_session_row(tmp_path, capsys):
    """The call and heredoc as Lane 1.5 prints them, placeholders filled, run through main()."""
    import shlex
    lane = _lane()
    for placeholder, value in {"<topic words>": "merge refusal",
                               "<topic-category>": "framework-architecture",
                               "<one line>": "Debugged the merge refusal", "<g-id>": "g-1-02",
                               "<k1,k2>": "merge-driver,owncloud"}.items():
        lane = lane.replace(placeholder, value)
    head = lane[lane.index("Bash: bash core/scripts/experience-record.sh"):]
    head, _, rest = head.partition("<<'EXP'\n")
    body = rest[:rest.index("\n  EXP\n")]
    argv = shlex.split(head.replace("\\\n", " "))
    assert argv[:3] == ["Bash:", "bash", "core/scripts/experience-record.sh"]
    agent = _agent(tmp_path)
    store = Store(tmp_path)
    assert _main(tmp_path, store, argv[3:], body=body) == 0
    out = _out(capsys)
    assert out["id"] == "exp-encode-session-merge-refusal-2026-12-20-093005"
    sent = store.sent
    assert (sent["type"], sent["tags"], sent["goal_id"]) == ("chat_session", ["chat-derived"],
                                                            "g-1-02")
    assert sent["tree_nodes_related"] == ["merge-driver", "owncloud"]
    assert [a["key"] for a in sent["verbatim_anchors"]] == ["evidence-1"]
    md = (agent / "experience" / f"{out['id']}.md").read_text()
    assert "## Conversation summary" in md and "## Decisions made and rationale" in md


def test_lane_1_5_no_longer_builds_the_date_only_id_and_keeps_the_fallback():
    lane = _lane()
    assert "exp-encode-session-<YYYY-MM-DD>-<slug>" not in lane
    assert "experience-record.sh --type chat_session" in lane
    for exit_line in ("exit 0: Print: ENCODED experience:", "exit 3:", "exit 4 (no_claim",
                      "Print: RELAYED experience:<id>", "runner-claim.sh status", "WAITING"):
        assert exit_line in lane, exit_line
    # The by-hand route stays as the fallback when the call cannot run.
    assert "experience-add.sh" in lane and 'grep -c "<id>" agents/<agent>/experience.jsonl' in lane
