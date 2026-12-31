"""Unit tests for fresh-eyes-code-io.py — /fresh-eyes-code Phases 1, 5 and 5b.

`_run` is replaced with a FakeStore; files live under tmp_path. The
load-bearing properties: each source keeps its own order and is never
re-sorted, the cap keeps the first 20, the snapshot is written at assemble
time with the shared signature function, record signs only from the
snapshot, with the no-snapshot sentinel for anything it lacks, and publish
posts every finding with the tag strings Phase 5 built by hand, names each
post that did not land, and posts nothing when a finding cannot be tagged.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = PROJECT_ROOT / "core" / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))


@pytest.fixture
def mod(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("fresh_eyes_code_io", str(SCRIPT_DIR / "fresh-eyes-code-io.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    monkeypatch.setattr(m, "PROJECT_ROOT", tmp_path)
    return m


def touch(root, *rels):
    for r in rels:
        p = root / r
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"content of {r}\n")


class FakeStore:
    def __init__(self, experience=None, changes="", fail=()):
        self.experience, self.changes, self.fail = experience, changes, set(fail)
        self.calls = []
        self.stdins = []

    def __call__(self, name, *argv, stdin=None):
        self.calls.append((name, argv))
        self.stdins.append(stdin)
        if name in self.fail:
            return 1, "", "boom"
        if name == "experience-read.sh":
            return 0, json.dumps(self.experience), ""
        if name == "cross-agent-recent-changes.sh":
            return 0, self.changes, ""
        if name == "team-state-update.sh":
            return 0, "{}", ""
        if name == "board-post.sh":
            return 0, f"msg-{len(self.calls):03d}\n", ""
        return 2, "", "unexpected"


def test_explicit_paths_keep_order_and_drop_missing(mod, tmp_path):
    touch(tmp_path, "core/scripts/b.sh", "core/scripts/a.py")
    res = mod.assemble(["core/scripts/b.sh", "gone.py", "core/scripts/a.py", "core/scripts/b.sh"])
    assert res["target_files"] == ["core/scripts/b.sh", "core/scripts/a.py"]
    assert res["missing"] == ["gone.py"] and res["source"] == "paths"


def test_since_order_untouched_and_cap(mod, monkeypatch):
    lines = "\n".join(f"z/{i:02d}.py" for i in range(25)) + "\n"
    store = FakeStore(changes=lines)
    monkeypatch.setattr(mod, "_run", store)
    res = mod.assemble(since="2026-12-01T00:00:00", author="bravo")
    assert res["target_files"] == [f"z/{i:02d}.py" for i in range(20)]
    assert res["skipped_count"] == 5 and res["skipped"][0] == "z/20.py"
    assert store.calls == [("cross-agent-recent-changes.sh", ("--since", "2026-12-01T00:00:00", "--agent", "bravo"))]


def test_goal_reads_content_path_then_named_paths(mod, monkeypatch, tmp_path):
    touch(tmp_path, "core/scripts/x.py", ".claude/skills/s/SKILL.md", "world/notes/t.md")
    exp = [{"id": "exp-1", "content_path": "world/notes/t.md",
            "summary": "edited core/scripts/x.py and .claude/skills/s/SKILL.md; also core/scripts/gone.sh"}]
    monkeypatch.setattr(mod, "_run", FakeStore(experience=exp))
    monkeypatch.setattr(mod, "_resolve", lambda rel: tmp_path / rel)
    res = mod.assemble(goal="g-1-2")
    assert res["target_files"] == ["world/notes/t.md", "core/scripts/x.py", ".claude/skills/s/SKILL.md"]
    assert res["missing"] == ["core/scripts/gone.sh"]


def test_read_failure_is_reported_and_set_empty(mod, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore(fail={"experience-read.sh"}))
    res = mod.assemble(goal="g-1-2")
    assert res["failures"] and res["target_files"] == []


def test_snapshot_written_with_shared_signature(mod, tmp_path):
    touch(tmp_path, "core/scripts/a.py")
    snap = tmp_path / "scratch" / "sigs.json"
    res = mod.assemble(["core/scripts/a.py"], snapshot_to=str(snap))
    stored = json.loads(snap.read_text())
    import _fresh_eyes_signatures as S
    assert stored == {"core/scripts/a.py": S.file_sig("core/scripts/a.py", str(tmp_path))}
    assert res["snapshot"] == str(snap) and res["signed"] == 1


def test_empty_set_writes_no_snapshot(mod, tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore(changes=""))
    snap = tmp_path / "sigs.json"
    res = mod.assemble(since="2026-12-01T00:00:00", snapshot_to=str(snap))
    assert res["target_files"] == [] and res["snapshot"] is None and not snap.exists()


def test_record_signs_from_snapshot_only(mod, tmp_path, monkeypatch):
    store = FakeStore()
    monkeypatch.setattr(mod, "_run", store)
    snap = tmp_path / "s.json"
    snap.write_text(json.dumps({"a.py": "aaaaaaaaaaaa"}))
    res = mod.record(["a.py", "b.py"], str(snap), "alpha", now="2026-12-18T10:00:00")
    assert res["written"] is True
    name, argv = store.calls[0]
    assert argv[:2] == ("--field", "agent_status.alpha.last_fresh_eyes_run") and argv[-2:] == ("--operation", "set")
    value = json.loads(argv[3])
    assert value == {"files": ["a.py", "b.py"], "time": "2026-12-18T10:00:00", "count": 2,
                     "content_signatures": {"a.py": "aaaaaaaaaaaa", "b.py": "no-snapshot"}}


def test_record_missing_snapshot_uses_sentinel(mod, tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "_run", FakeStore())
    res = mod.record(["a.py"], str(tmp_path / "none.json"), "alpha")
    assert res["value"]["content_signatures"] == {"a.py": "no-snapshot"} and res["notes"]


def test_record_empty_and_failures(mod, tmp_path, monkeypatch):
    store = FakeStore()
    monkeypatch.setattr(mod, "_run", store)
    res = mod.record([], "x", "alpha")
    assert res["written"] is False and store.calls == []
    assert mod.record(["a.py"], "x", None)["failures"]
    monkeypatch.setattr(mod, "_run", FakeStore(fail={"team-state-update.sh"}))
    res = mod.record(["a.py"], "x", "alpha")
    assert res["written"] is False and res["failures"]


def test_cli_usage(mod):
    for argv in (["assemble"], ["assemble", "a.py", "--goal", "g-1-1"], ["assemble", "--goal", "g-1-1", "--author", "x"],
                 ["record", "--files-json", "{}", "--snapshot", "s"]):
        with pytest.raises(SystemExit) as e:
            mod.main(argv)
        assert e.value.code == 2


def test_wrapper_and_skill_wiring():
    sh = SCRIPT_DIR / "fresh-eyes-code-io.sh"
    assert sh.stat().st_mode & 0o111
    assert 'exec python3 "$CORE_ROOT/scripts/fresh-eyes-code-io.py" "$@"' in sh.read_text()
    skill = (PROJECT_ROOT / ".claude" / "skills" / "fresh-eyes-code" / "SKILL.md").read_text(encoding="utf-8")
    assert "fresh-eyes-code-io.sh assemble" in skill and "fresh-eyes-code-io.sh record" in skill


# --- publish (Phase 5) -------------------------------------------------------

# Phase 5's three --tags templates as SKILL.md spelled them before publish
# existed (main at 14ee3ccc4c), copied verbatim: tags_for must match them.
TRIGGER_TEMPLATE = "insight_trigger,{route_tag}severity:{finding.severity},affects:{finding.file},fresh-eyes-code,{source_tag}"
ROUTE_TEMPLATE = "requires_action_by:{reviewed_agent},"
ENABLES_TEMPLATE = "enables,fresh-eyes-code,{source_tag}"
INFORMS_TEMPLATE = "informs,fresh-eyes-code,{source_tag}"
SOURCES = ("guard-343", "g-248-07", "g-248-08", "user-invocation")


def todays_tags(f, source_tag, reviewed_agent):
    if f.get("severity") in ("invalidates", "constrains"):
        route = ROUTE_TEMPLATE.replace("{reviewed_agent}", reviewed_agent) if reviewed_agent else ""
        return (TRIGGER_TEMPLATE.replace("{route_tag}", route).replace("{finding.severity}", f["severity"])
                .replace("{finding.file}", f["file"]).replace("{source_tag}", source_tag))
    template = ENABLES_TEMPLATE if f.get("severity") == "enables" else INFORMS_TEMPLATE  # the old ELSE
    return template.replace("{source_tag}", source_tag)


def fnd(fid, severity, file="core/scripts/x.py", body=None):
    f = {"finding_id": fid, "severity": severity, "body": body or f"body of {fid}", "summary": "s"}
    if file is not None:
        f["file"] = file
    return f


def test_tags_for_matches_every_shape_word_for_word(mod):
    no_severity = fnd("n", "informs", file=None)
    del no_severity["severity"]
    shapes = [fnd("a", "invalidates"), fnd("b", "constrains", file="app/(authed)/A.tsx"),
              fnd("c", "enables"), fnd("d", "enables", file=None), fnd("e", "informs"), fnd("f", "informs", file=None),
              fnd("u1", "Constrains"), fnd("u2", "critical", file=None), fnd("u3", None), no_severity]
    for f in shapes:
        for source in SOURCES:
            for agent in (None, "bravo"):
                assert mod.tags_for(f, source, agent) == todays_tags(f, source, agent), (f, source, agent)
    assert mod.tags_for(fnd("g", "constrains"), "g-248-07", "bravo") == (
        "insight_trigger,requires_action_by:bravo,severity:constrains,affects:core/scripts/x.py,fresh-eyes-code,g-248-07")
    assert mod.tags_for(fnd("h", "informs", file=None), "user-invocation") == "informs,fresh-eyes-code,user-invocation"
    # An unknown severity keeps the old ELSE branch's behaviour: posted as informs, not refused.
    assert mod.tags_for(fnd("i", "Constrains"), "g-248-07", "bravo") == "informs,fresh-eyes-code,g-248-07"


def test_unknown_severity_is_posted_as_informs(mod, monkeypatch):
    store = FakeStore()
    monkeypatch.setattr(mod, "_run", store)
    lines, code = mod.publish([fnd("u1", "Constrains"), fnd("u2", "critical", file=None)], "guard-343")
    assert code == 0 and lines == ["u1 -> msg-001", "u2 -> msg-002", "published 2 of 2"]
    assert [c[1][-1] for c in store.calls] == ["informs,fresh-eyes-code,guard-343"] * 2


def test_publish_posts_each_finding_through_board_post(mod, monkeypatch):
    store = FakeStore()
    monkeypatch.setattr(mod, "_run", store)
    findings = [fnd("f1", "constrains"), fnd("f2", "enables"), fnd("f3", "informs", file=None, body="zero\nRemoved by Phase 4.5: x")]
    lines, code = mod.publish(findings, "g-248-08", "bravo")
    assert code == 0
    assert lines == ["f1 -> msg-001", "f2 -> msg-002", "f3 -> msg-003", "published 3 of 3"]
    assert [c[0] for c in store.calls] == ["board-post.sh"] * 3
    for (name, argv), f in zip(store.calls, findings):
        assert argv == ("--channel", "findings", "--type", "finding", "--tags", todays_tags(f, "g-248-08", "bravo"))
    assert store.stdins == [f["body"] for f in findings]


def test_failed_post_is_named_and_the_rest_still_post(mod, monkeypatch):
    calls = []

    def run(name, *argv, stdin=None):
        calls.append(stdin)
        if stdin == "body of f2":
            return 1, "", "[board-post] WARN: something\nError: daemon not reachable\nmore"
        return 0, f"msg-{len(calls)}\r\n", "[board-post] WARN: harmless"
    monkeypatch.setattr(mod, "_run", run)
    lines, code = mod.publish([fnd("f1", "informs"), fnd("f2", "invalidates"), fnd("f3", "enables")], "guard-343")
    assert code == 1 and len(calls) == 3
    assert lines == ["f1 -> msg-1", "f2 FAILED (rc 1: Error: daemon not reachable)", "f3 -> msg-3", "published 2 of 3"]


def test_unknown_outcome_is_never_counted_published(mod, monkeypatch):
    def run(name, *argv, stdin=None):
        if stdin == "body of f1":
            return 0, "\n", ""
        raise mod.subprocess.TimeoutExpired("board-post.sh", 300)
    monkeypatch.setattr(mod, "_run", run)
    lines, code = mod.publish([fnd("f1", "informs"), fnd("f2", "informs")], "user-invocation")
    assert code == 1
    assert lines[0].startswith("f1 NO-ID (rc 0 but no message id printed")
    assert lines[1].startswith("f2 NO-ID (board-post.sh timed out")
    assert lines[2] == "published 0 of 2"


def test_untaggable_findings_are_refused_and_nothing_posts(mod, monkeypatch):
    store = FakeStore()
    monkeypatch.setattr(mod, "_run", store)
    no_id = fnd("x", "informs")
    del no_id["finding_id"]
    findings = [fnd("ok", "constrains"), fnd("nofile", "invalidates", file=None), fnd("blank", "constrains", file=" "),
                fnd("comma", "constrains", file="a,b.py"), no_id,
                {"finding_id": "nobody", "severity": "informs", "body": ""}, "not an object"]
    lines, code = mod.publish(findings, "g-248-07", "bravo")
    assert code == 2 and store.calls == []
    assert lines == [
        "nofile REFUSED (severity invalidates needs a file for its affects: tag)",
        "blank REFUSED (severity constrains needs a file for its affects: tag)",
        "comma REFUSED (file 'a,b.py' holds a comma, which would split its affects: tag)",
        "finding[4] REFUSED (no finding_id)",
        "nobody REFUSED (no body)",
        "finding[6] REFUSED (not a JSON object)",
        "nothing posted: 6 of 7 findings cannot be tagged",
    ]
    with pytest.raises(ValueError):
        mod.tags_for(fnd("nofile", "constrains", file=None), "g-248-07", "bravo")
    lines, code = mod.publish([fnd("ok", "constrains")], "g-248-07", "a,b")
    assert code == 2 and store.calls == [] and "cannot be a tag value" in lines[0]


def test_empty_findings_list_is_usage(mod, monkeypatch):
    store = FakeStore()
    monkeypatch.setattr(mod, "_run", store)
    lines, code = mod.publish([], "guard-343")
    assert code == 2 and store.calls == [] and lines[0].startswith("no findings")


def test_cli_publish(mod, monkeypatch, tmp_path, capsys):
    store = FakeStore()
    monkeypatch.setattr(mod, "_run", store)
    good = tmp_path / "findings.json"
    good.write_text(json.dumps([fnd("f1", "constrains")]))
    assert mod.main(["publish", "--findings-file", str(good), "--source-tag", "g-248-07", "--author", "bravo"]) == 0
    assert capsys.readouterr().out.splitlines() == ["f1 -> msg-001", "published 1 of 1"]
    assert store.calls[0][1][-1] == todays_tags(fnd("f1", "constrains"), "g-248-07", "bravo")
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json")
    obj = tmp_path / "obj.json"
    obj.write_text("{}")
    empty = tmp_path / "empty.json"
    empty.write_text("[]")
    for argv in (["publish", "--findings-file", str(tmp_path / "none.json"), "--source-tag", "guard-343"],
                 ["publish", "--findings-file", str(bad_json), "--source-tag", "guard-343"],
                 ["publish", "--findings-file", str(obj), "--source-tag", "guard-343"],
                 ["publish", "--findings-file", str(good), "--source-tag", "guard-999"],
                 ["publish", "--source-tag", "guard-343"]):
        with pytest.raises(SystemExit) as e:
            mod.main(argv)
        assert e.value.code == 2
    assert mod.main(["publish", "--findings-file", str(empty), "--source-tag", "guard-343"]) == 2
    assert len(store.calls) == 1


def test_skill_publishes_through_the_script_not_by_hand():
    skill = (PROJECT_ROOT / ".claude" / "skills" / "fresh-eyes-code" / "SKILL.md").read_text(encoding="utf-8")
    assert "fresh-eyes-code-io.sh publish" in skill
    # A hand-built emission line next to publish would let the two drift ().
    assert '--tags "' not in skill and "board-post.sh --channel findings" not in skill


# --- publish --record-files-json / --record-snapshot (Phase 5b folded in) -----

def record_argv(good, snap, files=("core/scripts/x.py",)):
    return ["publish", "--findings-file", str(good), "--source-tag", "guard-343",
            "--record-files-json", json.dumps(list(files)), "--record-snapshot", str(snap)]


def test_publish_with_record_flags_records_once_after_the_posts(mod, monkeypatch, tmp_path, capsys):
    store = FakeStore()
    monkeypatch.setattr(mod, "_run", store)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    good = tmp_path / "findings.json"
    good.write_text(json.dumps([fnd("f1", "informs"), fnd("f2", "enables")]))
    snap = tmp_path / "sigs.json"
    snap.write_text(json.dumps({"core/scripts/x.py": "aaaaaaaaaaaa"}))
    assert mod.main(record_argv(good, snap)) == 0
    assert [c[0] for c in store.calls] == ["board-post.sh", "board-post.sh", "team-state-update.sh"]
    assert store.calls[2][1][:2] == ("--field", "agent_status.alpha.last_fresh_eyes_run")
    out = capsys.readouterr().out.splitlines()
    assert out[:3] == ["f1 -> msg-001", "f2 -> msg-002", "published 2 of 2"]
    assert out[3].startswith("record: ") and len(out) == 4
    rec = json.loads(out[3][len("record: "):])
    assert rec["written"] is True and rec["value"]["content_signatures"] == {"core/scripts/x.py": "aaaaaaaaaaaa"}


def test_message_ids_print_before_the_record_write(mod, monkeypatch, tmp_path, capsys):
    # Review of PR 790: the record write may take minutes; the ids must already be out,
    # so a cut-off call never invites a second publish.
    store = FakeStore()
    monkeypatch.setattr(mod, "_run", store)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    seen = []
    def slow_record(files, snapshot, agent):
        seen.append(capsys.readouterr().out)
        return {"failures": ["store slow"]}
    monkeypatch.setattr(mod, "record", slow_record)
    good = tmp_path / "findings.json"
    good.write_text(json.dumps([fnd("f1", "informs")]))
    assert mod.main(record_argv(good, tmp_path / "s.json")) == 0
    assert seen and seen[0].splitlines() == ["f1 -> msg-001", "published 1 of 1"]
    assert capsys.readouterr().out.startswith("record: FAILED (store slow)")


def test_refused_or_partial_publish_records_nothing(mod, monkeypatch, tmp_path, capsys):
    store = FakeStore()
    monkeypatch.setattr(mod, "_run", store)
    monkeypatch.setenv("MIND_AGENT", "alpha")
    refused = tmp_path / "refused.json"
    refused.write_text(json.dumps([fnd("nofile", "invalidates", file=None)]))
    assert mod.main(record_argv(refused, tmp_path / "s.json")) == 2
    assert store.calls == []
    assert capsys.readouterr().out.splitlines()[-1] == "record: not run (nothing posted)"

    def run(name, *argv, stdin=None):
        store.calls.append((name, argv))
        return (1, "", "boom") if stdin == "body of f2" else (0, "msg-1\n", "")
    monkeypatch.setattr(mod, "_run", run)
    partial = tmp_path / "partial.json"
    partial.write_text(json.dumps([fnd("f1", "informs"), fnd("f2", "informs")]))
    assert mod.main(record_argv(partial, tmp_path / "s.json")) == 1
    assert [c[0] for c in store.calls] == ["board-post.sh", "board-post.sh"]
    assert capsys.readouterr().out.splitlines()[-1] == (
        "record: not run (a post did not land: re-post the failed findings together without the "
        "--record-* flags, then run `record` alone)")


def test_record_flag_alone_or_bad_list_is_usage_before_any_post(mod, monkeypatch, tmp_path):
    store = FakeStore()
    monkeypatch.setattr(mod, "_run", store)
    good = tmp_path / "findings.json"
    good.write_text(json.dumps([fnd("f1", "informs")]))
    base = ["publish", "--findings-file", str(good), "--source-tag", "guard-343"]
    for extra in (["--record-files-json", "[]"], ["--record-snapshot", "s.json"],
                  ["--record-files-json", "{not json", "--record-snapshot", "s"],
                  ["--record-files-json", "{}", "--record-snapshot", "s"]):
        with pytest.raises(SystemExit) as e:
            mod.main(base + extra)
        assert e.value.code == 2
    assert store.calls == []


def test_record_failure_after_good_publish_keeps_exit_0(mod, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(mod, "_run", FakeStore(fail={"team-state-update.sh"}))
    monkeypatch.setenv("MIND_AGENT", "alpha")
    good = tmp_path / "findings.json"
    good.write_text(json.dumps([fnd("f1", "informs")]))
    assert mod.main(record_argv(good, tmp_path / "s.json")) == 0
    last = capsys.readouterr().out.splitlines()[-1]
    assert last.startswith("record: FAILED (team-state-update.sh failed (rc 1): boom)")
    assert "fresh-eyes-code-io.sh record` alone" in last

    def run(name, *argv, stdin=None):
        if name == "team-state-update.sh":
            raise mod.subprocess.TimeoutExpired(name, 300)
        return 0, "msg-1\n", ""
    monkeypatch.setattr(mod, "_run", run)
    assert mod.main(record_argv(good, tmp_path / "s.json")) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith("record: FAILED (TimeoutExpired")
    monkeypatch.delenv("MIND_AGENT")
    assert mod.main(record_argv(good, tmp_path / "s.json")) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith("record: FAILED (no agent")


def test_publish_without_record_flags_prints_no_record_line(mod, monkeypatch, tmp_path, capsys):
    store = FakeStore()
    monkeypatch.setattr(mod, "_run", store)
    good = tmp_path / "findings.json"
    good.write_text(json.dumps([fnd("f1", "informs")]))
    assert mod.main(["publish", "--findings-file", str(good), "--source-tag", "guard-343"]) == 0
    assert not any(ln.startswith("record:") for ln in capsys.readouterr().out.splitlines())
    assert [c[0] for c in store.calls] == ["board-post.sh"]


def test_skill_folds_record_into_publish_and_keeps_the_fallback():
    skill = (PROJECT_ROOT / ".claude" / "skills" / "fresh-eyes-code" / "SKILL.md").read_text(encoding="utf-8")
    phase5 = skill.split("## Phase 5: Publish Findings", 1)[1].split("## Phase 5b", 1)[0]
    assert "--record-files-json" in phase5 and "--record-snapshot" in phase5
    phase5b = skill.split("## Phase 5b", 1)[1].split("## Phase 6", 1)[0]
    assert "record: FAILED" in phase5b and "fresh-eyes-code-io.sh record" in phase5b
    assert "**Schema**" not in skill and "**Consumer**" not in skill
