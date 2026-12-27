"""felt-sense-ownership: /felt-sense-checkin's Multi-Agent Safety Rule in code
(item 40 of the research hub's LLM-call inventory). Pins the skill's branch
order, the two mandatory output lines, the chat-goal hold against the sweep's
constant, Phase 3's intended_agent clause, and that an unread scan fails loudly."""
import importlib.util
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path

from _bash_helpers import BASH  # guard-580: never a bare "bash" argv[0]

SCRIPTS = Path(__file__).resolve().parents[1]

spec = importlib.util.spec_from_file_location("_felt_sense_ownership_uut", SCRIPTS / "felt-sense-ownership.py")
fo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fo)

NOW = datetime(2026, 12, 18, 12, 0, 0)


def g(i, **kw):
    return {"id": f"g-1-{i}", "goal_id": f"g-1-{i}", "asp_id": "asp-1", "source": "world",
            "status": "in-progress", "title": f"goal {i}", **kw}


def verdict(row, agent="me", sid="S", phase=2):
    return fo.classify(row, agent, sid, NOW, phase)


def test_selftest_passes(capsys):
    assert fo.main(["--selftest"]) == 0
    assert "OK" in capsys.readouterr().out


def test_branch_order_matches_the_skill():
    # A partner name outranks everything, an empty session sid outranks the sid tests.
    assert verdict(g(1, claimed_by="bravo", claimed_by_sid="S")) == "partner"
    assert verdict(g(2, claimed_by="bravo"), sid="") == "partner"
    assert verdict(g(3, claimed_by="me", claimed_by_sid="S"), sid="") == "absent_sid"
    assert verdict(g(4), sid="") == "absent_sid"
    assert verdict(g(5, claimed_by="me")) == "absent_sid"
    assert verdict(g(6, claimed_by="me", claimed_by_sid="T")) == "foreign_sid"
    assert verdict(g(7, claimed_by_sid="T")) == "foreign_sid"      # name-less sid
    assert verdict(g(8, claimed_by_sid="S")) == "mutable"           # name-less, but my sid
    assert verdict(g(9, claimed_by="me", claimed_by_sid="S")) == "mutable"
    assert verdict(g(10)) == "mutable"
    assert verdict(g(11, claimed_by="  ", claimed_by_sid="")) == "mutable"  # blanks are absent


def test_chat_goal_hold_is_the_sweeps_24_hours():
    src = (SCRIPTS / "stranded-claim-sweep.py").read_text(encoding="utf-8")
    m = re.search(r"^INTERACTIVE_HOLD_MINUTES = (.+)$", src, re.M)
    assert m and eval(m.group(1)) * 60 == fo.CHAT_HOLD.total_seconds()
    chat = {"origin_signal": "chat-goal:abc"}
    assert verdict(g(1, **chat, last_modified="2026-12-17T12:30:00")) == "partner"
    assert verdict(g(2, **chat, last_modified="2026-12-17T11:59:00")) == "mutable"
    assert verdict(g(3, **chat)) == "partner"                          # absent holds
    assert verdict(g(4, **chat, last_modified="yesterday")) == "partner"  # unparseable holds
    assert verdict(g(5, **chat, last_modified="2026-12-17T20:00:00Z")) == "partner"
    # A claim test that already skipped keeps its own reason.
    assert verdict(g(6, **chat, claimed_by="bravo")) == "partner"
    assert verdict(g(7, **chat, claimed_by_sid="T")) == "foreign_sid"


def test_intended_agent_only_in_phase_3():
    row = g(1, intended_agent="foxtrot")
    assert verdict(row, phase=2) == "mutable"
    assert verdict(row, phase=3) == "partner"
    assert verdict(g(2, intended_agent="either"), phase=3) == "mutable"
    assert verdict(g(3, intended_agent="me"), phase=3) == "mutable"
    assert verdict(g(4, intended_agent=None), phase=3) == "mutable"


def test_output_lines_and_dedup(tmp_path):
    a = tmp_path / "a.json"
    b = tmp_path / "b.json"
    a.write_text(json.dumps([g(1, claimed_by="bravo"), g(2), g(3, claimed_by_sid="T")]))
    b.write_text(json.dumps({"goals": [g(2), g(4, claimed_by="me", claimed_by_sid="S")]}))
    out = subprocess.run(
        ["python3", str(SCRIPTS / "felt-sense-ownership.py"), "--input", str(a), "--input", str(b),
         "--agent", "me", "--sid", "S", "--now", "2026-12-18T12:00:00"],
        capture_output=True, text=True, check=True).stdout.splitlines()
    assert out[0] == ("4 candidates — 2 MUTABLE, 1 skipped (foreign sid), "
                      "0 skipped (absent sid), 1 skipped (partner)")
    assert out[1] == "  fields: claimed_by 2/4, claimed_by_sid 2/4, name-less-sid 1"
    assert [ln.split()[1] for ln in out if ln.startswith("MUTABLE ")] == ["g-1-2", "g-1-4"]


def test_census_counts_every_row_whatever_its_verdict():
    rows = [g(1, claimed_by="bravo", claimed_by_sid="X"), g(2, claimed_by_sid="T"), g(3)]
    res = fo.run(rows, "me", "S", NOW, 2)
    assert res["census"] == {"claimed_by": 1, "claimed_by_sid": 2, "name_less_sid": 1}
    assert sum(res["counts"].values()) == res["n"] == 3


def test_env_supplies_agent_and_sid(tmp_path, monkeypatch):
    f = tmp_path / "q.json"
    f.write_text(json.dumps([g(1, claimed_by="me", claimed_by_sid="S")]))
    monkeypatch.setenv("MIND_AGENT", "me")
    monkeypatch.setenv("MIND_SID", "S")
    out = subprocess.run(["python3", str(SCRIPTS / "felt-sense-ownership.py"), "--input", str(f), "--json"],
                         capture_output=True, text=True, check=True).stdout
    d = json.loads(out)
    assert d["counts"]["mutable"] == 1 and d["sid_set"] is True and d["agent"] == "me"
    monkeypatch.setenv("MIND_SID", "")
    d = json.loads(subprocess.run(["python3", str(SCRIPTS / "felt-sense-ownership.py"), "--input", str(f), "--json"],
                                  capture_output=True, text=True, check=True).stdout)
    assert d["counts"] == {"mutable": 0, "foreign_sid": 0, "absent_sid": 1, "partner": 0}


def test_unread_scan_fails_loudly(tmp_path):
    for body in ("", "error: daemon down", '{"error": "x"}'):
        f = tmp_path / "bad.json"
        f.write_text(body)
        p = subprocess.run(["python3", str(SCRIPTS / "felt-sense-ownership.py"), "--input", str(f)],
                           capture_output=True, text=True)
        assert p.returncode == 1 and "not a clean one" in p.stderr and p.stdout == ""
    f = tmp_path / "empty.json"
    f.write_text("[]")
    p = subprocess.run(["python3", str(SCRIPTS / "felt-sense-ownership.py"), "--input", str(f)],
                       capture_output=True, text=True, check=True)
    assert p.stdout.startswith("0 candidates — 0 MUTABLE")


def test_wrapper_passes_input_through(tmp_path):
    f = tmp_path / "q.json"
    f.write_text(json.dumps([g(1, intended_agent="foxtrot")]))
    out = subprocess.run([BASH, (SCRIPTS / "felt-sense-ownership.sh").as_posix(), "--phase", "3", "--input", str(f),
                          "--agent", "me", "--sid", "S"],
                         capture_output=True, text=True, check=True).stdout
    assert out.startswith("1 candidates — 0 MUTABLE, 0 skipped (foreign sid), 0 skipped (absent sid), 1 skipped (partner)")


# ---- Step 3.0 --grants (item 374): the RULE axis read in one call --------------------------

GRANTS_MD = """\
# Capability Routing

## Agent-Provisionable Services (NEVER route to user)

| capability | provenance |
|---|---|
| Restart widget-service when the vendor portal is down | restart-widget.sh |

## Standing User Grants

| id | scope | granted | source | verbatim quote | expires |
|----|-------|---------|--------|---------------|---------|
| grant-001 | commit, push (all repos, all branches) | 2026-04-20 | user | "blocked on the moon phase" | never |
| grant-009 | **Env-server starts.** "'DEV env-server is DOWN' / 'no running env-server' is no longer a valid `defer_reason` - start one." Anything needing NEW credentials still routes to user. | 2026-07-25 | user | "start it" | never |
| grant-013 | **Vendor portal uploads.** Retires the `user_leg_scope` token `data-provision`. Agent may upload quarterly widget invoices to the vendor portal. | 2026-08-29 | user | "ok" | never |
| grant-014 | **Merge approval.** Agent may merge a ready change; a data-provision step still routes to user. | 2026-09-01 | user | "ok" | never |
"""


def _world(tmp_path, body=GRANTS_MD):
    w = tmp_path / "world"
    (w / "conventions").mkdir(parents=True)
    if body is not None:
        (w / "conventions" / "capability-routing.md").write_text(body, encoding="utf-8")
    return w


def _grants_run(tmp_path, rows, world, *extra):
    q = tmp_path / "q.json"
    q.write_text(json.dumps(rows))
    return subprocess.run(
        ["python3", str(SCRIPTS / "felt-sense-ownership.py"), "--phase", "3", "--grants", "--input", str(q),
         "--agent", "me", "--sid", "S", "--world-dir", str(world), *extra],
        capture_output=True, text=True, check=False)


def _grant_lines(out, gid):
    return [ln for ln in out.splitlines() if ln.startswith(f"GRANTS {gid} ")]


def test_grants_a_row_quoting_a_grants_sentence_lists_that_grant(tmp_path):
    # The incident Step 3.0 exists for: -c re-blocked on the sentence grant-009 retired.
    # The quoted sentences sit inside a double-quoted one, so each delimiter is scanned alone.
    row = g(1, status="blocked", defer_reason="DEV env-server is DOWN (0 running), measured 15:55")
    p = _grants_run(tmp_path, [row], _world(tmp_path))
    assert p.returncode == 0, p.stderr
    lines = _grant_lines(p.stdout, "g-1-1")
    assert lines[0].startswith('GRANTS g-1-1 [reason]: grant-009 quotes "dev env server is down" | Env-server starts.')
    assert "grants: 4 read; candidates only" in p.stdout


def test_grants_matches_a_multi_condition_external_id_per_condition(tmp_path):
    row = g(1, status="blocked", defer_reason="three conditions",
            blocker_ref={"type": "probe", "external_id": "env-server-down+widget-invoices-pending+moon-tide"})
    lines = _grant_lines(_grants_run(tmp_path, [row], _world(tmp_path)).stdout, "g-1-1")
    assert any(ln.startswith("GRANTS g-1-1 [env-server-down]: grant-009 shares ") for ln in lines), lines
    assert any(ln.startswith("GRANTS g-1-1 [widget-invoices-pending]: grant-013 shares invoices, widget")
               for ln in lines), lines
    # A condition no grant names is reported as such, so a partly retired blocker is visible.
    assert "GRANTS g-1-1 [moon-tide]: none of 4 grants" in lines
    assert "GRANTS g-1-1 [reason]: none of 4 grants" in lines


def test_grants_keys_user_leg_scope_only_where_the_drop_lane_does(tmp_path):
    # grant-013 retires the token in its labelled clause; grant-014 names it in a carve-out past its
    # head ("still routes to user"), which must never key it (the drop lane's guard-5470 reading).
    row = g(1, status="blocked", user_leg_scope="data-provision", defer_reason="owner to supply figures")
    lines = _grant_lines(_grants_run(tmp_path, [row], _world(tmp_path)).stdout, "g-1-1")
    assert lines[0].startswith("GRANTS g-1-1 [reason]: grant-013 keys user_leg_scope data-provision")
    assert not any("grant-014" in ln for ln in lines), lines
    bare = _grant_lines(_grants_run(tmp_path, [g(2, status="blocked", user_leg_scope="data-provision")],
                                    _world(tmp_path / "w2")).stdout, "g-1-2")
    assert bare and bare[0].startswith("GRANTS g-1-2 [reason]: grant-013 keys user_leg_scope data-provision")


def test_grants_ignores_the_verbatim_quote_column_and_common_words(tmp_path):
    # grant-001's verbatim-quote cell holds this very sentence, and "routes" is the one word the
    # reason shares with any scope cell: one shared word is not a candidate.
    row = g(1, status="blocked", defer_reason="blocked on the moon phase; routes to user")
    p = _grants_run(tmp_path, [row, g(2, status="blocked")], _world(tmp_path))
    assert p.returncode == 0
    assert _grant_lines(p.stdout, "g-1-1") == ["GRANTS g-1-1 [reason]: none of 4 grants"]
    assert p.stdout.splitlines()[-1] == "GRANTS g-1-2: no recorded reason to match"


def test_grants_only_reads_mutable_rows_and_reports_without_deciding(tmp_path):
    rows = [g(1, status="blocked", claimed_by="bravo", defer_reason="DEV env-server is DOWN"),
            g(2, status="blocked", defer_reason="DEV env-server is DOWN")]
    p = _grants_run(tmp_path, rows, _world(tmp_path), "--json")
    d = json.loads(p.stdout)
    assert p.returncode == 0 and d["counts"]["mutable"] == 1
    assert d["grants"]["read"] == 4
    assert [m["goal_id"] for m in d["grants"]["goals"]] == ["g-1-2"]
    cand = d["grants"]["goals"][0]["conditions"][0]["candidates"][0]
    assert cand["grant"] == "grant-009" and cand["via"] == "quote"
    # Candidates only: the record the model would act on is the unchanged projection.
    assert d["mutable"][0]["defer_reason"] == "DEV env-server is DOWN"


def test_grants_unreadable_or_empty_table_exits_1_never_none(tmp_path):
    rows = [g(1, status="blocked", defer_reason="DEV env-server is DOWN")]
    empty = GRANTS_MD.split("## Standing User Grants")[0] + "## Standing User Grants\n\nnone yet\n"
    for i, body in enumerate((None, empty)):
        sub = tmp_path / str(i)
        sub.mkdir()
        w = _world(sub, body)
        p = _grants_run(sub, rows, w)
        assert p.returncode == 1, p.stdout
        assert "grants: UNREADABLE (" in p.stdout and "unchecked, not clear" in p.stderr
        assert "none of" not in p.stdout
        pj = _grants_run(sub, rows, w, "--json")
        assert pj.returncode == 1 and "error" in json.loads(pj.stdout)["grants"]


def test_grants_is_a_phase_3_lane(tmp_path):
    q = tmp_path / "q.json"
    q.write_text("[]")
    p = subprocess.run(["python3", str(SCRIPTS / "felt-sense-ownership.py"), "--phase", "2", "--grants",
                        "--input", str(q)], capture_output=True, text=True, check=False)
    assert p.returncode == 2 and "phase 3" in p.stderr


def test_wrapper_passes_grants_through(tmp_path):
    q = tmp_path / "q.json"
    q.write_text(json.dumps([g(1, status="blocked", defer_reason="DEV env-server is DOWN")]))
    out = subprocess.run([BASH, (SCRIPTS / "felt-sense-ownership.sh").as_posix(), "--phase", "3", "--grants",
                          "--input", str(q), "--agent", "me", "--sid", "S",
                          "--world-dir", str(_world(tmp_path))],
                         capture_output=True, text=True, check=True).stdout
    assert "GRANTS g-1-1 [reason]: grant-009 quotes" in out


def test_skill_step_3_0_calls_the_grants_lane():
    skill = (SCRIPTS.parents[1] / ".claude/skills/felt-sense-checkin/SKILL.md").read_text(encoding="utf-8")
    assert "felt-sense-ownership.sh --phase 3 --json --grants" in skill
    step = skill.split("### Step 3.0", 1)[1].split("### Gate 1", 1)[0]
    assert "conventions/capability-routing.md" in step and "grants.error" in step
    assert "bytes-read" not in skill  # the hand grep it replaced


def test_grants_a_quote_or_scope_hit_hides_the_word_hits_for_that_condition():
    """Shared words are the weakest test: beside a grant that quotes the reason they
    are noise the model would have to read and dismiss."""
    grants = {f"grant-{i:03d}": f"Agent may restart service number{i}." for i in range(10)}
    grants["grant-001"] = "'the tide gauge is offline' is no longer a valid reason."
    grants["grant-002"] = "Agent may recalibrate the tide gauge."
    res = fo.grant_candidates([g(1, defer_reason="the tide gauge is offline"),
                               g(2, defer_reason="tide gauge drift")], grants)
    c = res[0]["conditions"][0]
    assert [(k["grant"], k["via"]) for k in c["candidates"]] == [("grant-001", "quote")] and c["more"] == 0
    assert {k["grant"] for k in res[1]["conditions"][0]["candidates"]} == {"grant-001", "grant-002"}


def test_grants_words_shared_by_many_grants_do_not_count():
    # Ten grants all say "widget server"; only grant-007 also says "tide gauge". The common pair
    # keys nothing (document frequency above a fifth of the table); the rare pair keys one grant.
    grants = {f"grant-{i:03d}": f"Agent may restart the widget server in region {i}." for i in range(10)}
    grants["grant-007"] += " Includes the tide gauge feed."
    res = fo.grant_candidates([g(1, defer_reason="widget server down"),
                               g(2, defer_reason="tide gauge feed offline")], grants)
    assert res[0]["conditions"][0]["candidates"] == []
    c = res[1]["conditions"][0]["candidates"]
    assert [k["grant"] for k in c] == ["grant-007"] and c[0]["via"] == "words"
    assert c[0]["evidence"] == "feed, gauge, tide"


# ---- Gates 2-3.5 --signals (item 387): the three block signals in one call ------------------
# Every test injects the goal index (index_loader) or a stub checker module: nothing reads a store.

def _gidx(*goals, pq=None, complete=True):
    return {"goals": {x["id"]: ("world", x) for x in goals}, "pq": pq or {},
            "pq_complete": complete, "archive_failed": []}


def _ref(i, status):
    return {"id": f"g-9-{i}", "status": status, "title": f"referent {i}"}


def _signals(tmp_path, capsys, rows, idx, *extra, why=None):
    q = tmp_path / "q.json"
    q.write_text(json.dumps(rows))
    rc = fo.main(["--phase", "3", "--signals", "--input", str(q), "--agent", "me", "--sid", "S",
                  "--now", "2026-12-18T12:00:00", *extra], index_loader=lambda chk: (idx, why))
    cap = capsys.readouterr()
    return rc, cap.out, cap.err


def _verdicts(out):
    return {ln.split(":", 1)[0].split()[1]: ln for ln in out.splitlines() if ln.startswith("SIGNALS ")}


def test_signals_a_string_ref_to_a_completed_goal_is_a_candidate(tmp_path, capsys):
    # A bare string ref is a supported shape the checker resolves lookup-first (guard-3010).
    rc, out, _ = _signals(tmp_path, capsys, [g(1, status="blocked", blocker_ref="g-9-1")],
                          _gidx(_ref(1, "completed")))
    assert rc == 0
    assert _verdicts(out)["g-1-1"] == ("SIGNALS g-1-1: blocked_by=none blocker_ref=resolved(referent_terminal) "
                                       "defer_reason=none -> CANDIDATE")
    assert "\nsignals: 1 mutable rows against 1 goals; pq corpus complete; archive read\n" in out


def test_signals_an_untyped_dict_ref_is_unreadable_even_when_the_checker_clears_it(tmp_path, capsys):
    # Gate 3 is the lane's stricter reading on top of the checker: the checker resolves the
    # unblock_goal, the lane still refuses a non-empty dict with no `type`.
    rows = [g(1, status="blocked", blocker_ref={"unblock_goal": "g-9-1"}),
            g(2, status="blocked", blocker_ref={"blocker_type": "credentials-required", "blocking_goal": "g-9-2"}),
            g(3, status="blocked", blocker_ref=["g-9-1"])]
    rc, out, _ = _signals(tmp_path, capsys, rows, _gidx(_ref(1, "completed"), _ref(2, "pending")))
    v = _verdicts(out)
    assert rc == 0
    assert v["g-1-1"].endswith("blocker_ref=resolved(referent_terminal) untyped defer_reason=none "
                               "-> UNREADABLE, skip (Gate 3)")
    assert v["g-1-2"].endswith("blocker_ref=undecidable(opaque) untyped defer_reason=none -> UNREADABLE, skip (Gate 3)")
    assert v["g-1-3"].endswith("-> UNREADABLE, skip (Gate 3)")


def test_signals_a_live_dependency_beside_a_resolved_ref_keeps_the_goal_blocked(tmp_path, capsys):
    # The -c shape, mirrored: one cleared signal never authorizes the unblock (Gate 2).
    rows = [g(1, status="blocked", blocked_by=["g-9-1", "g-9-2"],
              blocker_ref={"type": "infrastructure", "external_id": "x", "unblock_goal": "g-9-1"}),
            g(2, status="blocked", blocked_by=["g-9-1"],
              blocker_ref={"type": "resource", "external_id": "y", "expires_at": "2026-12-30T00:00:00"}),
            g(3, status="blocked", blocked_by="g-9-404")]
    rc, out, _ = _signals(tmp_path, capsys, rows, _gidx(_ref(1, "completed"), _ref(2, "in-progress")))
    v = _verdicts(out)
    assert v["g-1-1"].startswith("SIGNALS g-1-1: blocked_by=live(g-9-1 completed, g-9-2 in-progress) "
                                 "blocker_ref=resolved(referent_terminal)")
    assert v["g-1-1"].endswith("-> KEEP BLOCKED (Gate 2)")
    assert "blocked_by=resolved(g-9-1 completed) blocker_ref=live(unresolved)" in v["g-1-2"]
    assert v["g-1-2"].endswith("-> KEEP BLOCKED (Gate 2)")
    assert v["g-1-3"].startswith("SIGNALS g-1-3: blocked_by=dangling(g-9-404 NOT-FOUND)")
    assert v["g-1-3"].endswith("-> KEEP BLOCKED (Gate 2)")


def test_signals_an_expired_ttl_asks_for_a_re_probe_not_an_unblock(tmp_path, capsys):
    # The  shape: the TTL is the only signal and it lapsed (Gate 3.5, guard-2620).
    rows = [g(1, status="blocked", blocked_by=[],
              blocker_ref={"type": "infrastructure", "external_id": "sessions-non-clean",
                           "expires_at": "2026-12-10T00:00:00"})]
    rc, out, _ = _signals(tmp_path, capsys, rows, _gidx(_ref(1, "completed")), "--json")
    d = json.loads(out)
    row = d["signals"]["rows"][0]
    assert rc == 0 and row["basis"] == "ttl_expired" and row["blocker_ref"] == "expired(ttl)"
    assert row["verdict"] == "RE-PROBE PREMISE (Gate 3.5: ttl_expired)" and row["gate"] == "3.5"
    assert row["checker_verdict"] == "all_resolved"  # the checker's word, which the lane does not take as clear


def test_signals_polymorphic_blocked_by_defer_and_empty_ref(tmp_path, capsys):
    rows = [g(1, status="blocked", blocked_by="g-9-1"),                   # bare str, not 7 phantom ids
            g(2, status="blocked", blocked_by=["g-9-1"], defer_reason="waiting on the vendor reply"),
            g(3, status="blocked", blocker_ref={}),                       # empty is clear (Gate 3)
            g(4, status="blocked", blocker_ref={}, defer_reason="  ")]
    rc, out, _ = _signals(tmp_path, capsys, rows, _gidx(_ref(1, "completed")))
    v = _verdicts(out)
    assert v["g-1-1"] == ("SIGNALS g-1-1: blocked_by=resolved(g-9-1 completed) blocker_ref=none "
                          "defer_reason=none -> CANDIDATE")
    assert v["g-1-2"].endswith("defer_reason=set(waiting on the vendor reply) -> RE-PROBE PREMISE (defer_reason)")
    for gid in ("g-1-3", "g-1-4"):
        assert v[gid].endswith("-> NO SIGNAL (reason-less-blocked-check's population)")


def test_signals_reads_only_mutable_rows(tmp_path, capsys):
    rows = [g(1, status="blocked", claimed_by="bravo", blocker_ref="g-9-1"),
            g(2, status="blocked", intended_agent="foxtrot", blocker_ref="g-9-1"),
            g(3, status="blocked", blocker_ref="g-9-1")]
    rc, out, _ = _signals(tmp_path, capsys, rows, _gidx(_ref(1, "completed")))
    assert rc == 0 and list(_verdicts(out)) == ["g-1-3"]


def test_signals_an_unread_index_exits_1_and_names_no_candidate(tmp_path, capsys):
    rows = [g(1, status="blocked", blocker_ref="g-9-1")]
    rc, out, err = _signals(tmp_path, capsys, rows, None, why="goal store read failed")
    assert rc == 1 and "signals: UNREADABLE (goal store read failed)" in out
    assert "SIGNALS " not in out and "CANDIDATE" not in out and "no row is a candidate" in err
    rc, out, _ = _signals(tmp_path, capsys, rows, None, "--json", why="goal store read failed")
    assert rc == 1 and json.loads(out)["signals"] == {"error": "goal store read failed"}


def test_signals_loader_refuses_a_failed_or_empty_read():
    class Stub:
        def __init__(self, goals=None, exc=None):
            self.goals, self.exc = goals, exc

        def load_goal_index(self):
            if self.exc:
                raise self.exc
            return [], self.goals, ["agent"]

        def _load_pq_index(self):
            return {"pq-1": "pending"}, ["zeta"]

    idx, why = fo.load_signal_index(Stub(exc=SystemExit(1)))
    assert idx is None and "read failed" in why
    idx, why = fo.load_signal_index(Stub(exc=RuntimeError("daemon down")))
    assert idx is None and "RuntimeError: daemon down" in why
    idx, why = fo.load_signal_index(Stub(goals={}))
    assert idx is None and "empty" in why
    idx, why = fo.load_signal_index(Stub(goals={"g-1": ("world", {"id": "g-1"})}))
    assert why is None and idx["pq_complete"] is False and idx["archive_failed"] == ["agent"]


def test_signals_is_a_phase_3_lane(tmp_path):
    q = tmp_path / "q.json"
    q.write_text("[]")
    p = subprocess.run(["python3", str(SCRIPTS / "felt-sense-ownership.py"), "--phase", "2", "--signals",
                        "--input", str(q)], capture_output=True, text=True, check=False)
    assert p.returncode == 2 and "--signals is a phase 3 lane" in p.stderr


def test_signals_uses_the_checkers_own_index_builder():
    src = (SCRIPTS / "blocked-signal-resolution-check.py").read_text(encoding="utf-8")
    assert "def load_goal_index():" in src
    assert "all_goals, goal_index, archive_read_failed = load_goal_index()" in src


def test_skill_gates_2_to_3_5_call_the_signals_lane():
    root = SCRIPTS.parents[1]
    skill = (root / ".claude/skills/felt-sense-checkin/SKILL.md").read_text(encoding="utf-8")
    assert "felt-sense-ownership.sh --phase 3 --json --grants --signals" in skill
    gates = skill.split("### Gate 2", 1)[1].split("## Phase 4", 1)[0]
    for heading in ("### Gate 3 —", "### Gate 3.5 —"):
        assert heading in gates
    for word in ("KEEP BLOCKED", "UNREADABLE", "RE-PROBE PREMISE", "CANDIDATE", "signals.error"):
        assert word in gates, word
    # The dated cases live in the rationale file, which the gates point to.
    rel = "core/config/rationale/felt-sense-block-signal-gates.md"
    assert rel in gates
    rationale = (root / rel).read_text(encoding="utf-8")
    for case in ("g-250-03-c", "g-335-262", "g-335-228", "g-335-902", "g-250-124", "guard-2620"):
        assert case in rationale and case not in gates, case


def test_skill_phase_2_and_5b_keep_the_rules_and_point_at_the_derivations():
    """Item 504 moved Phase 2's query-reading derivations and Phase 5b's --all-skills
    history to a rationale file. Every instruction stays in the skill."""
    root = SCRIPTS.parents[1]
    skill = (root / ".claude/skills/felt-sense-checkin/SKILL.md").read_text(encoding="utf-8")
    p2 = skill.split("**BOTH queries carry signal", 1)[1].split("### Multi-Agent Safety Rule", 1)[0]
    p5b = skill.split("### Phase 5b", 1)[1].split("## Phase 6", 1)[0]
    rel = "core/config/rationale/felt-sense-phase2-readings.md"
    assert rel in p2 and rel in p5b
    for rule in ("(guard-2467)", "never as \"no out-of-cycle work found\"",
                 "Append new readings THERE", "Record your instant beside your count",
                 "liveness-check.sh --agent <claimant>", "(guard-4128)",
                 "uname -r` VERBATIM", "discriminator is `outcome_note`",
                 "Probe field presence across STATUSES", "**(c) `claimed_by is null`",
                 "Read `executed_by` and the `outcome_note`"):
        assert rule in p2, rule
    assert "read the sub-population counts" in p5b and "--all-skills" in p5b
    rationale = (root / rel).read_text(encoding="utf-8")
    for history in ("91,652 B of snapshots", "rb-245 turned on its author",
                    "timing artifact", "Parse eval_json", "+46% assertion coverage"):
        assert history in rationale and history not in skill, history
    assert "aspirations-claim.sh --start" in rationale  # the dated note on 108-110


def test_skill_safety_rule_and_phase_3_keep_the_rules_and_point_at_the_history():
    """Item 523 moved the Multi-Agent Safety Rule's incident history (rule 1's measured
    reason, the g-115-683 Origin note, the 2026-05-13 sibling audit table) and Phase 3's
    dated cases (Step 3.0's g-250-03-c case, Gate 1's Origin note) to the two rationale
    files. Every rule, both headings the sid-ownership check slices on, and Gate 1's
    reason for writing its clauses out stay in the skill."""
    root = SCRIPTS.parents[1]
    skill = (root / ".claude/skills/felt-sense-checkin/SKILL.md").read_text(encoding="utf-8")
    p2_rel = "core/config/rationale/felt-sense-phase2-readings.md"
    gt_rel = "core/config/rationale/felt-sense-block-signal-gates.md"
    safety = skill.split("### Multi-Agent Safety Rule", 1)[1].split("## Phase 3", 1)[0]
    assert safety.count(p2_rel + "` § Multi-Agent Safety Rule") == 3
    for rule in ("Ownership is the\n   CONJUNCTION, not the name.**",
                 "`claimed_by == $MIND_AGENT` **AND** `claimed_by_sid == $MIND_SID`",
                 "the goal is\n   partner work — SKIP it.", "the g-115-683 partner race",
                 "### Sibling Scans Note", "Any new \"scan candidates → mutate\" pattern added to the framework MUST\n"
                 "apply the `claimed_by` check above before mutating goal state."):
        assert rule in safety, rule
    step30 = skill.split("### Step 3.0", 1)[1].split("### Gate 1", 1)[0]
    gate1 = skill.split("### Gate 1", 1)[1].split("### Gate 2", 1)[0]
    assert gt_rel + "` § Step 3.0 and Gate 1" in step30
    assert gt_rel + "` § Step 3.0 and\nGate 1" in gate1
    flat = " ".join(gate1.split())
    for kept in ("**written out here rather than inherited by reference**",
                 "a guard carried by REFERENCE is precisely the shape that keeps going missing in this file",
                 "Since 2026-12-18 both phases call the same script", "Same g-115-683 race class."):
        assert kept in flat, kept
    assert "the Origin note below" not in skill
    p2, gt = (root / p2_rel).read_text(encoding="utf-8"), (root / gt_rel).read_text(encoding="utf-8")
    assert "## Multi-Agent Safety Rule:" in p2 and "## Step 3.0 and Gate 1:" in gt
    for history in ("**Identical records, opposite verdict", "foreign=13/13", "zeta iter 6 session 28",
                    "03:33:07", "Audited 2026-05-13 (g-115-687)", "| Pattern present? |", "g-115-689 close"):
        assert history in p2 and history not in skill, history
    for history in ("Measured 2026-07-29, and the reason this step exists",
                    "because the lane had a premise step and no rule step", "Origin (g-335-315 window, 2026-07-27)",
                    "Phase 2, forty lines up", "which is why it survived two audits"):
        assert history in gt and history not in skill, history
