"""test_aspirations_file_goalset.py — the batch goal-set filer's invariants ().

The filer exists for the moment filing goes wrong halfway, so that is what these
tests pin: an interrupted run resumes instead of filing twice, a duplication
refusal is reported and never overridden on the caller's behalf, an add that
errored is checked against the store before anything is claimed about it, and
independent goals still file behind a refused one.

Nothing here touches a daemon or a goal store. ``run`` takes its two daemon
calls as arguments, so an in-memory double stands in for them; the one place the
real daemon's semantics matter (the resume key is exact list membership on
``tags``) is pinned against the daemon's own matcher, and the production wiring
is pinned by capturing what it hands to ``_rt``.

Tests:
  1. validate_plan — each defect a plan can carry is named; a good plan is clean.
  2. topo_order / build_body — prerequisites first, ids swapped in, tag once.
  3. run — happy path, resume, repeat run, dry run.
  4. run — refusal (never auto-overridden, dependents skipped, independents file),
     explicit override, fatal refusal, ambiguity.
  5. run — transport failure that landed vs. did not land, lookup failures,
     an answer without an id, differences between what was sent and what landed.
  5b. The write-ahead hold (guard-7374): an add that was sent and never answered is
     recorded before it is sent, erased by any answer, and keeps that goal from being
     refiled until its window has run out; Holds itself. (main()'s wiring is in 7.)
  6. exit_code, and the real daemon matcher for the resume key.
  7. main() glue and the wrapper's argv/exit contract.
  8. End to end against the REAL add-goal and query handlers (in-process daemon
     over a temp world): the response and refusal shapes the unit double assumes
     are the ones the daemon produces, a chain files with its ids wired, and a
     re-run finds every goal by its tag instead of filing twice.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
PROJECT_ROOT = CORE_SCRIPTS.parent.parent
for _p in (CORE_SCRIPTS, PROJECT_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from _runtime_bash import bash_cmd  # noqa: E402  (guard-580/581: never bare "bash")
from _rt import RtError  # noqa: E402
from _daemon_fixture import DaemonFixture  # noqa: E402  (in-process daemon over a temp world)

WRAPPER =str(CORE_SCRIPTS / "aspirations-file-goalset.sh")


def _load():
    # aspirations-file-goalset.py is hyphenated — load via importlib for its symbols.
    spec = importlib.util.spec_from_file_location(
        "aspirations_file_goalset", CORE_SCRIPTS / "aspirations-file-goalset.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


fg = _load()
_REAL_HOLD_PATH = fg.hold_path       # kept for its own test; the fixture below replaces it


@pytest.fixture(autouse=True)
def hold_dir(tmp_path, monkeypatch):
    """Every test gets its own hold directory, so no test writes into the OS temp dir or
    inherits another test's unanswered add. Requested by name, it is that directory."""
    path = tmp_path / "holds"
    monkeypatch.setattr(fg, "hold_path", lambda plan_id: path / (plan_id + ".json"))
    return path


# ── builders and the daemon double ───────────────────────────────────────────

class Clock:
    """A settable stand-in for time.time, so a hold's window can be crossed without waiting."""

    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def goal(ref, *deps, **extra):
    g = {"ref": ref, "title": "Task " + ref, "description": "Do " + ref + "."}
    if deps:
        g["blocked_by"] = list(deps)
    g.update(extra)
    return g


def plan_of(*goals, **extra):
    p = {"plan_id": "widget-rollout", "aspiration": "asp-900",
         "defaults": {"origin_signal": "idea:widget-rollout", "participants": ["agent"]},
         "goals": list(goals)}
    p.update(extra)
    return p


def refusal(error, status=400, **extra):
    return RtError("daemon HTTP %s for POST /v1/aspirations/add-goal" % status,
                   status=status, body=json.dumps({"error": error, "gate": "x", **extra}))


class Store:
    """In-memory double for the add-goal and tag-query calls.

    script[ref] picks a behaviour for that goal's add:
      ("refuse", error[, body])  — a 4xx verdict; ``body`` is merged into the answer
      ("fail", landed)   — a transport error; the goal is stored iff ``landed``
      ("blank", landed)  — a 200 with no goal id; stored iff ``landed``
    """

    def __init__(self, existing=(), script=None):
        self.rows = list(existing)
        self.script = script or {}
        self.adds = []          # (ref, body, overrides), one entry per add call
        self.queries = []
        self.breaks_after_failed_add = False
        self._failed_add = False
        self.tamper = None
        self._seq = 0

    @staticmethod
    def ref_of(body):
        tag = next(t for t in body["tags"] if t.startswith("plan-ref:"))
        return tag.split("/", 1)[1]

    def _store(self, asp, source, body):
        self._seq += 1
        gid = "g-900-%02d" % self._seq
        row = dict(body, id=gid, goal_id=gid, asp_id=asp, source=source)
        self.rows.append(row)
        return gid, row

    def add(self, asp, body, source, overrides):
        ref = self.ref_of(body)
        self.adds.append((ref, body, overrides))
        mode = self.script.get(ref)
        if mode and mode[0] == "refuse":
            raise refusal(mode[1], **(mode[2] if len(mode) > 2 else {}))
        if mode and mode[0] in ("fail", "blank"):
            if mode[1]:
                self._store(asp, source, body)
            self._failed_add = True
            if mode[0] == "fail":
                raise RtError("daemon transport failure for POST /v1/aspirations/add-goal: "
                              "TimeoutError()")
            return {"ok": True}
        gid, row = self._store(asp, source, body)
        resp = {"ok": True, "goal_id": gid, "aspiration_id": asp, "source": source, "goal": row}
        return self.tamper(resp) if self.tamper else resp

    def query(self, tag):
        self.queries.append(tag)
        if self.breaks_after_failed_add and self._failed_add:
            raise RtError("daemon unreachable for GET /v1/aspirations/query")
        return [r for r in self.rows if tag in r.get("tags", [])]

    def run(self, plan, **kw):
        return fg.run(plan, add_fn=self.add, query_fn=self.query, **kw)


def statuses(report):
    return {r["ref"]: r["status"] for r in report["goals"]}


def filed_refs(store):
    return [ref for ref, _, _ in store.adds]


# ── 1. validate_plan ─────────────────────────────────────────────────────────

def test_a_good_plan_has_no_errors():
    assert fg.validate_plan(plan_of(goal("a"), goal("b", "a", "g-12-34"))) == []


def _with(**changes):
    p = plan_of(goal("a"), goal("b", "a"))
    p.update(changes)
    return p


@pytest.mark.parametrize("plan, fragment", [
    ([], "JSON object"),
    (_with(plan_id="bad id!"), "plan_id"),
    (_with(aspiration="asp-x"), "aspiration"),
    (_with(goals=[]), "non-empty list"),
    (_with(defaults=["x"]), "defaults must be an object"),
    (_with(defaults={"blocked_by": ["a"]}), "defaults must not set"),
    (plan_of(goal("a"), goal("a")), "used twice"),
    (plan_of(goal("g-12-34")), "looks like a goal id"),
    (plan_of(goal("a", "ghost")), "neither a ref of this plan nor a goal id"),
    (plan_of(goal("a", id="g-1-1")), "id is assigned by the daemon"),
    (plan_of(goal("a", description="")), "description must be"),
    (plan_of(goal("a", title=None)), "title must be"),
    (plan_of(goal("a", tags="oops")), "tags must be a list"),
    (plan_of(goal("a", blocked_by="b")), "blocked_by must be a list"),
    (plan_of(goal("a", override_duplication="café is not a header")), "ASCII"),
    (plan_of(goal("a", override_duplication="two\nlines")), "one-line"),
    (plan_of(goal("a", override_duplication="  ")), "override_duplication"),
    (plan_of(goal("a", "b"), goal("b", "a")), "dependency cycle among: a, b"),
    (plan_of(goal("a", "a")), "dependency cycle among: a"),
])
def test_each_plan_defect_is_named(plan, fragment):
    errs = fg.validate_plan(plan)
    assert errs and any(fragment in e for e in errs), errs


def test_defaults_can_supply_the_required_text_fields():
    p = plan_of({"ref": "a"}, defaults={"title": "T", "description": "D"})
    assert fg.validate_plan(p) == []


# ── 2. topo_order / build_body ───────────────────────────────────────────────

def test_prerequisites_come_first_and_plan_order_breaks_ties():
    assert fg.topo_order(plan_of(goal("c", "a", "b"), goal("a"), goal("b"))) == ["a", "b", "c"]
    assert fg.topo_order(plan_of(goal("d"), goal("e"))) == ["d", "e"]


def test_a_cycle_is_an_error_naming_its_members():
    with pytest.raises(ValueError, match="a, b"):
        fg.topo_order(plan_of(goal("a", "b"), goal("b", "a"), goal("c")))


def test_body_drops_plan_only_keys_and_swaps_refs_for_ids():
    g = {**goal("b", "a", "g-5-6", override_duplication="checked by hand"),
         "origin_signal": "idea:x"}
    body = fg.build_body(g, "widget-rollout", {"a": "g-900-01"})
    assert body["blocked_by"] == ["g-900-01", "g-5-6"]
    assert "ref" not in body and "override_duplication" not in body
    assert body["origin_signal"] == "idea:x" and body["title"] == "Task b"


def test_body_has_no_blocked_by_when_the_goal_has_none():
    assert "blocked_by" not in fg.build_body(goal("a"), "p", {})


def test_the_resume_tag_is_appended_once_after_the_authors_tags():
    tag = "plan-ref:p/a"
    assert fg.build_body(goal("a", tags=["mine"]), "p", {})["tags"] == ["mine", tag]
    assert fg.build_body(goal("a", tags=[tag]), "p", {})["tags"] == [tag]
    assert fg.build_body(goal("a"), "p", {})["tags"] == [tag]


def test_defaults_sit_under_each_goal_and_the_goal_wins():
    p = plan_of(goal("a", participants=["user"]), goal("b"))
    merged = fg.merged_goals(p)
    assert merged["a"]["participants"] == ["user"]
    assert merged["b"]["participants"] == ["agent"]
    assert merged["a"]["origin_signal"] == "idea:widget-rollout"


# ── 3. run: happy path, resume, repeat, dry run ──────────────────────────────

CHAIN = lambda: plan_of(goal("c", "b"), goal("b", "a"), goal("a"), goal("d"))  # noqa: E731


def test_goals_file_in_dependency_order_with_assigned_ids_flowing_down():
    store = Store()
    report = store.run(CHAIN())
    assert filed_refs(store) == ["a", "b", "c", "d"]
    ids = {r["ref"]: r["goal_id"] for r in report["goals"]}
    bodies = {ref: body for ref, body, _ in store.adds}
    assert bodies["b"]["blocked_by"] == [ids["a"]]
    assert bodies["c"]["blocked_by"] == [ids["b"]]
    assert "blocked_by" not in bodies["a"]
    assert set(statuses(report).values()) == {"filed"}
    assert [r["ref"] for r in report["goals"]] == ["c", "b", "a", "d"]   # plan order
    assert report["counts"] == {"filed": 4} and fg.exit_code(report) == 0


def test_a_goal_already_in_the_store_is_adopted_not_filed_again():
    store = Store()
    store.run(plan_of(goal("a")))                          # the interrupted first run
    first_id = store.rows[0]["goal_id"]
    report = store.run(plan_of(goal("a"), goal("b", "a")))
    assert statuses(report) == {"a": "present", "b": "filed"}
    assert filed_refs(store) == ["a", "b"]                 # a: once, in the first run only
    assert store.adds[1][1]["blocked_by"] == [first_id]    # the dependent got the OLD id
    assert fg.exit_code(report) == 0


def test_running_a_finished_plan_again_files_nothing():
    store = Store()
    store.run(CHAIN())
    n = len(store.adds)
    report = store.run(CHAIN())
    assert len(store.adds) == n and report["counts"] == {"present": 4}


def test_dry_run_looks_up_everything_and_writes_nothing():
    store = Store()
    store.run(plan_of(goal("a")))
    n = len(store.adds)
    report = store.run(plan_of(goal("a"), goal("b", "a"), goal("c", "b")), dry_run=True)
    assert len(store.adds) == n
    assert statuses(report) == {"a": "present", "b": "would-file", "c": "would-file"}
    assert report["dry_run"] is True and fg.exit_code(report) == 0


def test_rows_from_the_other_queue_or_without_the_tag_do_not_count():
    tag = "plan-ref:widget-rollout/a"
    store = Store(existing=[
        {"goal_id": "g-1-1", "asp_id": "asp-900", "source": "agent", "tags": [tag]},
        {"goal_id": "g-1-2", "asp_id": "asp-900", "source": "world", "tags": ["other"]},
    ])
    store.query = lambda t: store.rows            # a server that over-matches
    report = store.run(plan_of(goal("a")))
    assert statuses(report) == {"a": "filed"}


# ── 4. run: refusals ─────────────────────────────────────────────────────────

def test_a_duplication_refusal_skips_dependents_but_independents_still_file():
    store = Store(script={"b": ("refuse", "goal_duplication_blocked")})
    report = store.run(plan_of(goal("a"), goal("b", "a"), goal("c", "b"), goal("d")))
    assert statuses(report) == {"a": "filed", "b": "refused", "c": "skipped-blocker", "d": "filed"}
    refused = next(r for r in report["goals"] if r["ref"] == "b")
    assert refused["error"] == "goal_duplication_blocked"
    assert fg.exit_code(report) == 4


def test_the_duplication_gate_is_never_overridden_on_the_callers_behalf():
    store = Store(script={"b": ("refuse", "goal_duplication_blocked")})
    store.run(plan_of(goal("a"), goal("b", "a")))
    assert [o for _, _, o in store.adds] == [None, None]
    assert len(store.adds) == 2                            # b was tried once, not retried


DUP_REFUSAL = {"gate_output": {
    "would_block": True,
    "checks": [
        {"name": "git_log_48h", "passed": True, "reason": "skipped", "matches": []},
        {"name": "pending_queue", "passed": False, "reason": "exact-title duplicate of 1 goal",
         "matches": [{"source": "world", "asp_id": "asp-900", "goal_id": "g-900-01",
                      "title": "Task a", "origin_signal": "user_directive",
                      "match_strategy": "title_exact"}]}],
    "reason": "exact-title duplicate of 1 pending/in-progress goal(s); retitle it or override"}}


def test_a_gate_refusal_reports_the_failing_checks_and_the_goals_it_collided_with():
    store = Store(script={"a": ("refuse", "goal_duplication_blocked", DUP_REFUSAL)})
    res = store.run(plan_of(goal("a")))["goals"][0]
    assert res["failing_checks"] == ["pending_queue"]
    assert res["matches"] == [{"goal_id": "g-900-01", "asp_id": "asp-900", "title": "Task a",
                               "match_strategy": "title_exact"}]
    assert res["detail"].startswith("exact-title duplicate")      # the gate's own words, not raw JSON


def test_a_refusal_without_gate_output_keeps_its_message_and_adds_no_findings():
    store = Store(script={"a": ("refuse", "unknown_goal_field", {"message": "no such field 'x'"})})
    res = store.run(plan_of(goal("a")))["goals"][0]
    assert res["error"] == "unknown_goal_field" and res["detail"] == "no such field 'x'"
    assert "failing_checks" not in res and "matches" not in res


def test_an_explicit_override_is_sent_for_that_goal_only_and_not_in_the_body():
    store = Store()
    store.run(plan_of(goal("a", override_duplication="same words, different work"), goal("b")))
    by_ref = {ref: (body, o) for ref, body, o in store.adds}
    assert by_ref["a"][1] == {"Duplication": "same words, different work"}
    assert by_ref["b"][1] is None
    assert "override_duplication" not in by_ref["a"][0]


def test_a_refusal_that_would_repeat_for_every_goal_halts_the_run():
    store = Store(script={"a": ("refuse", "aspiration_not_found")})
    report = store.run(plan_of(goal("a"), goal("b"), goal("c", "b")))
    assert statuses(report) == {"a": "refused", "b": "not-attempted", "c": "not-attempted"}
    assert filed_refs(store) == ["a"]
    assert fg.exit_code(report) == 4                       # a plan problem, not a re-run


def test_two_goals_carrying_one_tag_are_reported_and_never_guessed_at():
    tag = "plan-ref:widget-rollout/a"
    store = Store(existing=[
        {"goal_id": "g-1-1", "asp_id": "asp-900", "source": "world", "tags": [tag]},
        {"goal_id": "g-1-2", "asp_id": "asp-900", "source": "world", "tags": [tag]},
    ])
    report = store.run(plan_of(goal("a"), goal("b", "a")))
    assert statuses(report) == {"a": "refused", "b": "skipped-blocker"}
    assert report["goals"][0]["error"] == "ambiguous_plan_ref"
    assert "g-1-1" in report["goals"][0]["detail"] and store.adds == []


# ── 5. run: failures whose outcome is unknown ────────────────────────────────

def test_an_add_that_errored_but_landed_is_adopted_and_not_retried():
    store = Store(script={"b": ("fail", True)})
    report = store.run(plan_of(goal("a"), goal("b", "a"), goal("c", "b")))
    assert statuses(report) == {"a": "filed", "b": "landed", "c": "filed"}
    landed = next(r for r in report["goals"] if r["ref"] == "b")
    assert "errored" in landed["detail"]
    assert filed_refs(store).count("b") == 1
    assert store.adds[-1][1]["blocked_by"] == [landed["goal_id"]]
    assert fg.exit_code(report) == 0


def test_an_add_that_errored_and_did_not_land_halts_the_run_without_a_retry():
    store = Store(script={"b": ("fail", False)})
    report = store.run(plan_of(goal("a"), goal("b", "a"), goal("c", "b"), goal("d")))
    assert statuses(report) == {"a": "filed", "b": "failed", "c": "not-attempted",
                                "d": "not-attempted"}
    assert filed_refs(store) == ["a", "b"]
    assert "Timeout" in next(r for r in report["goals"] if r["ref"] == "b")["detail"]
    assert fg.exit_code(report) == 5
    # …and the very next run resumes: a is present, b onwards file.
    store.script.clear()
    again = store.run(plan_of(goal("a"), goal("b", "a"), goal("c", "b"), goal("d")))
    assert statuses(again) == {"a": "present", "b": "filed", "c": "filed", "d": "filed"}


def test_a_store_that_cannot_be_asked_files_nothing():
    def broken(tag):
        raise RtError("daemon unreachable for GET /v1/aspirations/query")
    adds = []
    report = fg.run(plan_of(goal("a"), goal("b")),
                    add_fn=lambda *a: adds.append(a), query_fn=broken)
    assert adds == []
    assert statuses(report) == {"a": "failed", "b": "not-attempted"}
    assert "lookup failed" in report["goals"][0]["detail"] and fg.exit_code(report) == 5


def test_if_the_check_after_a_failed_add_also_fails_the_outcome_is_not_claimed():
    store = Store(script={"a": ("fail", True)})
    store.breaks_after_failed_add = True
    report = store.run(plan_of(goal("a"), goal("b")))
    assert statuses(report) == {"a": "failed", "b": "not-attempted"}
    assert "outcome unknown" in report["goals"][1]["detail"]
    assert fg.exit_code(report) == 5


@pytest.mark.parametrize("landed, expected", [(True, "landed"), (False, "failed")])
def test_an_answer_without_a_goal_id_is_settled_by_asking_the_store(landed, expected):
    store = Store(script={"a": ("blank", landed)})
    report = store.run(plan_of(goal("a")))
    assert statuses(report) == {"a": expected}


def test_differences_between_what_was_sent_and_what_landed_are_reported():
    store = Store()

    def tamper(resp):
        resp["aspiration_id"] = "asp-901"
        resp["goal"] = dict(resp["goal"], blocked_by=["g-0-0"], origin_signal="investigate:x")
        resp["warnings"] = ["description is short"]
        return resp
    store.tamper = tamper
    report = store.run(plan_of(goal("a", "g-5-6")))
    res = report["goals"][0]
    assert res["status"] == "filed" and res["aspiration"] == "asp-901"
    text = " | ".join(res["warnings"])
    assert "asp-901" in text and "rerouted" in text
    assert "blocked_by stored as" in text and "origin_signal stored as" in text
    assert "description is short" in text


# ── 5b. the write-ahead hold for adds that were never answered (guard-7374) ──

def _holds(hold_dir, clock=None, plan_id="widget-rollout"):
    return fg.Holds(hold_dir / (plan_id + ".json"), now=clock or Clock())


def test_the_hold_is_recorded_before_the_add_is_sent_and_erased_once_it_is_answered(hold_dir):
    holds, store, at_send = _holds(hold_dir), Store(), []

    def add(asp, body, source, overrides):
        at_send.append(holds.remaining(Store.ref_of(body)))
        return store.add(asp, body, source, overrides)
    report = fg.run(plan_of(goal("a"), goal("b", "a")), add_fn=add, query_fn=store.query, holds=holds)
    assert statuses(report) == {"a": "filed", "b": "filed"}
    assert at_send == [fg.HOLD_SECONDS, fg.HOLD_SECONDS]          # in flight at the moment of sending
    assert not holds.path.exists()                                # nothing is unanswered afterwards


def test_a_refusal_is_an_answer_so_it_leaves_no_hold(hold_dir):
    holds, store = _holds(hold_dir), Store(script={"a": ("refuse", "goal_duplication_blocked")})
    report = store.run(plan_of(goal("a")), holds=holds)
    assert statuses(report) == {"a": "refused"} and not holds.path.exists()


def test_a_server_error_is_an_answer_too_so_the_re_run_may_refile(hold_dir):
    holds, store, calls = _holds(hold_dir), Store(), []

    def add(asp, body, source, overrides):
        calls.append(Store.ref_of(body))
        if len(calls) == 1:
            raise RtError("daemon HTTP 500 for POST /v1/aspirations/add-goal", status=500, body="{}")
        return store.add(asp, body, source, overrides)
    plan = plan_of(goal("a"), goal("b", "a"))
    first = fg.run(plan, add_fn=add, query_fn=store.query, holds=holds)
    assert statuses(first) == {"a": "failed", "b": "not-attempted"}
    assert "server error" in first["goals"][1]["detail"] and not holds.path.exists()
    again = fg.run(plan, add_fn=add, query_fn=store.query, holds=holds)
    assert statuses(again) == {"a": "filed", "b": "filed"}


def test_an_add_that_errored_but_landed_leaves_no_hold(hold_dir):
    holds, store = _holds(hold_dir), Store(script={"a": ("fail", True)})
    assert statuses(store.run(plan_of(goal("a")), holds=holds)) == {"a": "landed"}
    assert not holds.path.exists()


def test_an_unanswered_add_is_not_refiled_until_its_window_has_run_out(hold_dir):
    clock = Clock()
    holds, store = _holds(hold_dir, clock), Store(script={"b": ("fail", False)})
    plan = plan_of(goal("a"), goal("b", "a"), goal("c", "b"))

    first = store.run(plan, holds=holds)
    assert statuses(first) == {"a": "filed", "b": "failed", "c": "not-attempted"}
    assert "not in this turn" in first["goals"][2]["detail"]
    assert holds.remaining("b") == fg.HOLD_SECONDS and holds.remaining("a") == 0

    store.script.clear()
    clock.t += 60
    second = store.run(plan, holds=holds)
    assert statuses(second) == {"a": "present", "b": "held", "c": "not-attempted"}
    assert filed_refs(store) == ["a", "b"]                        # the second run sent nothing
    assert fg.exit_code(second) == 5
    detail = second["goals"][1]["detail"]
    assert "~19 more min" in detail and "guard-7374" in detail and str(holds.path) in detail

    clock.t += fg.HOLD_SECONDS
    third = store.run(plan, holds=holds)
    assert statuses(third) == {"a": "present", "b": "filed", "c": "filed"}
    assert not holds.path.exists()


def test_an_unanswered_add_that_lands_late_is_found_by_its_tag_and_never_refiled(hold_dir):
    holds, store = _holds(hold_dir), Store(script={"b": ("fail", False)})
    plan = plan_of(goal("a"), goal("b", "a"), goal("c", "b"))
    store.run(plan, holds=holds)
    store.script.clear()
    late, _ = store._store("asp-900", "world", {"tags": [fg.tag_for("widget-rollout", "b")]})

    report = store.run(plan, holds=holds)
    assert statuses(report) == {"a": "present", "b": "present", "c": "filed"}
    assert next(r for r in report["goals"] if r["ref"] == "b")["goal_id"] == late
    assert filed_refs(store) == ["a", "b", "c"]                   # b was sent once; c only now
    assert store.adds[-1][1]["blocked_by"] == [late]
    assert not holds.path.exists()                                # finding it settled the hold


def test_a_run_killed_mid_add_leaves_the_hold_behind(hold_dir):
    holds, store = _holds(hold_dir), Store()

    def killed(*args):
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        fg.run(plan_of(goal("a")), add_fn=killed, query_fn=store.query, holds=holds)
    assert holds.remaining("a") == fg.HOLD_SECONDS
    report = store.run(plan_of(goal("a")), holds=holds)
    assert statuses(report) == {"a": "held"} and store.adds == []


def test_a_dry_run_reports_a_hold_but_never_touches_it(hold_dir):
    clock, store = Clock(), Store(script={"b": ("fail", False)})
    holds = _holds(hold_dir, clock)
    plan = plan_of(goal("a"), goal("b", "a"))
    store.run(plan, holds=holds)
    store.script.clear()
    holds.start("a")                                              # stale: a IS in the store
    before = holds.path.read_bytes()
    report = store.run(plan, dry_run=True, holds=holds)
    assert statuses(report) == {"a": "present", "b": "held"} and fg.exit_code(report) == 5
    assert holds.path.read_bytes() == before and len(store.adds) == 2
    store.run(plan, holds=holds)                                  # a real run drops the stale entry
    assert list(json.loads(holds.path.read_text(encoding="utf-8"))) == ["b"]


def test_a_hold_that_cannot_be_recorded_stops_the_run_before_anything_is_sent(tmp_path):
    (tmp_path / "blocker").write_text("a file where the hold directory should be", encoding="utf-8")
    holds, store = fg.Holds(tmp_path / "blocker" / "p.json"), Store()
    report = store.run(plan_of(goal("a"), goal("b")), holds=holds)
    assert statuses(report) == {"a": "failed", "b": "not-attempted"}
    assert store.adds == [] and "nothing was sent" in report["goals"][0]["detail"]
    assert fg.exit_code(report) == 5


def test_a_hold_counts_down_from_the_send_and_lapses_after_the_window(hold_dir):
    clock = Clock()
    holds = _holds(hold_dir, clock)
    assert holds.remaining("a") == 0
    holds.start("a")
    assert holds.remaining("a") == fg.HOLD_SECONDS
    clock.t += 100
    assert holds.remaining("a") == fg.HOLD_SECONDS - 100 and holds.remaining("b") == 0
    clock.t += fg.HOLD_SECONDS
    assert holds.remaining("a") == 0


def test_a_clock_stepped_backwards_cannot_stretch_a_hold(hold_dir):
    clock = Clock()
    holds = _holds(hold_dir, clock)
    holds.start("a")
    clock.t -= 3600
    assert holds.remaining("a") == fg.HOLD_SECONDS


def test_an_unreadable_hold_file_holds_nothing_and_the_next_start_replaces_it(hold_dir):
    holds = _holds(hold_dir)
    hold_dir.mkdir()
    holds.path.write_text("{not json", encoding="utf-8")
    assert holds.remaining("a") == 0
    holds.start("a")
    assert holds.remaining("a") == fg.HOLD_SECONDS


def test_the_default_holds_are_inert():
    holds = fg.Holds()
    holds.start("a")
    holds.clear("a")
    assert holds.remaining("a") == 0


def test_the_hold_file_lives_in_the_os_temp_dir_per_agent_and_plan(monkeypatch):
    monkeypatch.setenv("MIND_AGENT", "alpha")
    assert _REAL_HOLD_PATH("widget-rollout") == \
        Path(tempfile.gettempdir()) / "ayoai-goalset-holds-alpha" / "widget-rollout.json"
    monkeypatch.delenv("MIND_AGENT")
    assert _REAL_HOLD_PATH("p").parent.name == "ayoai-goalset-holds-shared"


# ── 6. exit_code, and the resume key against the real daemon matcher ─────────

@pytest.mark.parametrize("counts, code", [
    ({}, 0), ({"filed": 2, "present": 1, "landed": 1}, 0), ({"would-file": 3}, 0),
    ({"refused": 1}, 4), ({"skipped-blocker": 1}, 4), ({"refused": 1, "not-attempted": 2}, 4),
    ({"failed": 1}, 5), ({"not-attempted": 2}, 5), ({"filed": 1, "failed": 1}, 5),
    ({"held": 1}, 5), ({"present": 1, "held": 1, "not-attempted": 1}, 5), ({"refused": 1, "held": 1}, 4),
])
def test_exit_code_tells_fix_the_plan_from_just_re_run(counts, code):
    assert fg.exit_code({"counts": counts}) == code


def test_the_resume_key_is_exact_list_membership_in_the_daemons_own_matcher():
    from mind_api.src.endpoints import aspirations_query as q
    tagged = {"id": "g-1-1", "tags": ["mine", fg.tag_for("p", "r")]}
    assert q._goal_matches(tagged, None, ("tags", fg.tag_for("p", "r")), None)
    assert not q._goal_matches(tagged, None, ("tags", fg.tag_for("p", "r2")), None)
    assert not q._goal_matches(tagged, None, ("tags", "plan-ref:p"), None)   # no substring
    assert not q._goal_matches({"id": "g-1-2"}, None, ("tags", fg.tag_for("p", "r")), None)


def test_every_tag_the_filer_sends_is_a_registered_goal_field():
    from _goal_fields import GOAL_KNOWN_FIELDS
    assert "tags" in GOAL_KNOWN_FIELDS


# ── 7. production wiring, main(), and the wrapper contract ───────────────────

def test_the_production_lookup_asks_for_an_exact_tag_match_with_full_records(monkeypatch):
    seen = {}

    def fake_rt_call(method, path, query=None, body=None, headers=None):
        seen.update(method=method, path=path, query=query)
        return "[]"
    monkeypatch.setattr(fg._rt, "rt_call", fake_rt_call)
    assert fg._daemon_query("plan-ref:p/r") == []
    assert seen == {"method": "GET", "path": "/v1/aspirations/query", "query": {
        "goal_field_name": "tags", "goal_field_value": "plan-ref:p/r", "full": "true"}}
    monkeypatch.setattr(fg._rt, "rt_call", lambda *a, **k: '{"error": "x"}')
    with pytest.raises(ValueError, match="not a list"):
        fg._daemon_query("plan-ref:p/r")


def test_the_production_add_hands_the_override_to_the_daemon_client(monkeypatch):
    seen = {}

    def fake_add(asp_id, record, source="world", overrides=None):
        seen.update(asp_id=asp_id, record=record, source=source, overrides=overrides)
        return {"ok": True}
    monkeypatch.setattr(fg._rt, "aspirations_add_goal", fake_add)
    fg._daemon_add("asp-9", {"title": "t"}, "world", {"Duplication": "why"})
    assert seen == {"asp_id": "asp-9", "record": {"title": "t"}, "source": "world",
                    "overrides": {"Duplication": "why"}}


def _wire(monkeypatch, store):
    monkeypatch.setattr(fg, "_daemon_add", store.add)
    monkeypatch.setattr(fg, "_daemon_query", store.query)
    monkeypatch.setenv("RT_CURL_TIMEOUT", "30")
    monkeypatch.delenv("RT_CURL_TIMEOUT")


def test_main_prints_the_report_and_sets_a_generous_request_timeout(tmp_path, monkeypatch, capsys):
    store = Store()
    _wire(monkeypatch, store)
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan_of(goal("a"), goal("b", "a"))), encoding="utf-8")
    assert fg.main([str(path)]) == 0
    out, err = capsys.readouterr()
    report = json.loads(out)
    assert report["counts"] == {"filed": 2} and report["plan_id"] == "widget-rollout"
    assert "filed=2" in err
    assert fg.os.environ["RT_CURL_TIMEOUT"] == "300"


def test_main_keeps_a_timeout_the_caller_chose(tmp_path, monkeypatch):
    _wire(monkeypatch, Store())
    monkeypatch.setenv("RT_CURL_TIMEOUT", "45")
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan_of(goal("a"))), encoding="utf-8")
    fg.main([str(path), "--dry-run"])
    assert fg.os.environ["RT_CURL_TIMEOUT"] == "45"


def test_main_remembers_an_unanswered_add_between_runs(tmp_path, monkeypatch, capsys, hold_dir):
    store = Store(script={"a": ("fail", False)})
    _wire(monkeypatch, store)
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan_of(goal("a"), goal("b", "a"))), encoding="utf-8")
    assert fg.main([str(path)]) == 5
    assert (hold_dir / "widget-rollout.json").exists()            # keyed by the plan's own id
    capsys.readouterr()
    store.script.clear()
    assert fg.main([str(path)]) == 5
    report = json.loads(capsys.readouterr().out)
    assert report["counts"] == {"held": 1, "not-attempted": 1}
    assert filed_refs(store) == ["a"]                             # the second run sent nothing


def test_main_refuses_an_invalid_plan_before_any_daemon_call(tmp_path, monkeypatch, capsys):
    def boom(*a, **k):
        raise AssertionError("the daemon must not be touched for an invalid plan")
    monkeypatch.setattr(fg, "_daemon_add", boom)
    monkeypatch.setattr(fg, "_daemon_query", boom)
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan_of(goal("a", "b"), goal("b", "a"))), encoding="utf-8")
    assert fg.main([str(path)]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "dependency cycle" in err and "nothing was written" in err
    assert fg.main([str(tmp_path / "missing.json")]) == 1


def _wrapper(*args, stdin=None):
    return subprocess.run(bash_cmd(WRAPPER, *args), input=stdin, capture_output=True, text=True)


def test_wrapper_reads_a_plan_from_stdin_and_rejects_a_bad_one_with_exit_1():
    proc = _wrapper("-", stdin=json.dumps(plan_of(goal("a", "b"), goal("b", "a"))))
    assert proc.returncode == 1 and proc.stdout == ""
    assert "dependency cycle among: a, b" in proc.stderr


def test_wrapper_refuses_unknown_flags_with_exit_2():
    proc = _wrapper("--no-such-flag", "-", stdin="{}")
    assert proc.returncode == 2
    assert _wrapper().returncode == 2                      # the plan argument is required


# ── 8. End to end against the real handlers ──────────────────────────────────

def _temp_world(tmp):
    world = Path(tmp) / "world"
    world.mkdir()
    asp = {"id": "asp-900", "title": "Goal-set filing fixture", "motivation": "end-to-end test",
           "scope": "project", "priority": "MEDIUM", "status": "active",
           "created": "2026-05-01T00:00:00", "goals": []}
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _real_plan(**extra):
    rows = [("schema", "Provision the widget catalog schema",
             "Create the tables the catalog service reads."),
            ("loader", "Backfill gadget telemetry counters",
             "Replay historical counters into the new tables."),
            ("cutover", "Switch ingest traffic to the new tables",
             "Flip the ingest writers once the replay has finished."),
            ("docs", "Document the retention policy",
             "Write the operator page describing how long rows are kept.")]
    goals = [{"ref": r, "title": t, "description": d} for r, t, d in rows]
    goals[1]["blocked_by"] = ["schema"]
    goals[2]["blocked_by"] = ["loader"]
    plan = {"plan_id": "catalog-move", "aspiration": "asp-900",
            "defaults": {"priority": "MEDIUM", "participants": ["agent"],
                         "origin_signal": "user_directive",
                         "verification": {"outcomes": ["the work is observable"],
                                          "checks": [], "preconditions": []}},
            "goals": goals}
    plan.update(extra)
    return plan


def _file_for_real(tmp, monkeypatch, capsys, plan, *flags):
    """fg.main() over HTTP against the in-process daemon the caller has open."""
    monkeypatch.delenv("RT_PORT_FILE", raising=False)    # _rt must follow the fixture's RT_DIR
    monkeypatch.setenv("RT_CURL_TIMEOUT", "60")          # main() would set 120; restored at teardown
    path = Path(tmp) / "plan.json"
    path.write_text(json.dumps(plan), encoding="utf-8")
    capsys.readouterr()
    rc = fg.main([str(path), *flags])
    out, _ = capsys.readouterr()
    return rc, json.loads(out)


def _stored_goals(world):
    asp = json.loads((world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines()[0])
    return asp["goals"]


def _stored_by_ref(world):
    return {next(t for t in g["tags"] if t.startswith("plan-ref:")).split("/", 1)[1]: g
            for g in _stored_goals(world)}


def test_end_to_end_a_chain_files_with_ids_wired_and_a_rerun_files_nothing(
        monkeypatch, capsys, hold_dir):
    with tempfile.TemporaryDirectory() as tmp:
        world = _temp_world(tmp)
        with DaemonFixture(world):
            rc, first = _file_for_real(tmp, monkeypatch, capsys, _real_plan())
            assert rc == 0 and first["counts"] == {"filed": 4}, first
            assert list(hold_dir.glob("*")) == []     # the daemon answered every add: no hold survives
            stored = _stored_by_ref(world)
            assert set(stored) == {"schema", "loader", "cutover", "docs"}
            assert stored["loader"]["blocked_by"] == [stored["schema"]["id"]]
            assert stored["cutover"]["blocked_by"] == [stored["loader"]["id"]]
            assert stored["loader"]["blocked_since"] and stored["cutover"]["blocked_since"]
            assert not stored["schema"].get("blocked_by") and not stored["docs"].get("blocked_by")
            assert {r["ref"]: r["goal_id"] for r in first["goals"]} == \
                {ref: g["id"] for ref, g in stored.items()}
            assert all(g["origin_signal"] == "user_directive" for g in stored.values())

            rc2, again = _file_for_real(tmp, monkeypatch, capsys, _real_plan())
            assert rc2 == 0 and again["counts"] == {"present": 4}, again
            assert len(_stored_goals(world)) == 4           # counted directly: no goal twice
            assert {r["ref"]: r["goal_id"] for r in again["goals"]} == \
                {ref: g["id"] for ref, g in stored.items()}

            # a dry run over the filed plan reads the same ids back and writes nothing
            rc3, dry = _file_for_real(tmp, monkeypatch, capsys, _real_plan(), "--dry-run")
            assert rc3 == 0 and dry["counts"] == {"present": 4}
            assert len(_stored_goals(world)) == 4


def test_end_to_end_the_daemons_own_refusal_is_classified_and_independents_still_file(
        monkeypatch, capsys):
    plan = _real_plan()
    plan["goals"][3]["not_a_goal_field"] = "x"           # the add-goal handler refuses unknown fields
    with tempfile.TemporaryDirectory() as tmp:
        world = _temp_world(tmp)
        with DaemonFixture(world):
            rc, rep = _file_for_real(tmp, monkeypatch, capsys, plan)
            assert rc == 4, rep
            assert statuses(rep) == {"schema": "filed", "loader": "filed", "cutover": "filed",
                                     "docs": "refused"}
            docs = next(r for r in rep["goals"] if r["ref"] == "docs")
            assert docs["error"] == "unknown_goal_field", docs
            assert set(_stored_by_ref(world)) == {"schema", "loader", "cutover"}


def test_end_to_end_a_real_duplication_refusal_names_the_match_and_only_a_named_override_files_it(
        monkeypatch, capsys):
    with tempfile.TemporaryDirectory() as tmp:
        world = _temp_world(tmp)
        with DaemonFixture(world):
            rc, _ = _file_for_real(tmp, monkeypatch, capsys, _real_plan())
            assert rc == 0
            first = _stored_by_ref(world)

            # The same work restated under a new plan_id: the real gate refuses it, and says why.
            rc, rep = _file_for_real(tmp, monkeypatch, capsys, _real_plan(plan_id="catalog-move-2"))
            assert rc == 4, rep
            schema = next(r for r in rep["goals"] if r["ref"] == "schema")
            assert schema["status"] == "refused" and schema["error"] == "goal_duplication_blocked"
            assert schema["failing_checks"] == ["pending_queue"]
            assert [m["goal_id"] for m in schema["matches"]] == [first["schema"]["id"]]
            assert "duplicate" in schema["detail"]
            assert len(_stored_goals(world)) == 4         # nothing was overridden on the caller's behalf

            # Naming each match in a per-goal override is what files them, wired to the new ids.
            plan = _real_plan(plan_id="catalog-move-2")
            for g in plan["goals"]:
                g["override_duplication"] = "Read %s: same wording, second rollout wave" % \
                    first[g["ref"]]["id"]
            rc, rep = _file_for_real(tmp, monkeypatch, capsys, plan)
            assert rc == 0 and rep["counts"] == {"filed": 4}, rep
            by_id = {g["id"]: g for g in _stored_goals(world)}
            assert len(by_id) == 8
            new = {r["ref"]: r["goal_id"] for r in rep["goals"]}
            assert by_id[new["loader"]]["blocked_by"] == [new["schema"]]


def test_end_to_end_a_missing_aspiration_halts_the_run_at_the_first_goal(monkeypatch, capsys):
    with tempfile.TemporaryDirectory() as tmp:
        world = _temp_world(tmp)
        with DaemonFixture(world):
            rc, rep = _file_for_real(tmp, monkeypatch, capsys, _real_plan(aspiration="asp-901"))
            assert rc == 4, rep
            assert statuses(rep) == {"schema": "refused", "loader": "not-attempted",
                                     "cutover": "not-attempted", "docs": "not-attempted"}
            assert rep["goals"][0]["error"] == "aspiration_not_found", rep["goals"][0]
            assert _stored_by_ref(world) == {}
