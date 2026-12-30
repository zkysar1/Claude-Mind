#!/usr/bin/env python3
"""goal-precondition-set.py — store ONE structured precondition on a goal ().

THE GAP. A worker that releases a goal while a named gate is still shut must store
that gate as a machine-evaluable predicate in verification.preconditions (worker-loop
SKILL.md, release path). The only field writer, aspirations-update-goal.sh, refuses a
dotted path and REPLACES the whole verification object, so a hand-rolled write drops
every outcome, check or other precondition it did not rebuild (guard-2444). Four
Bodies on four goals spent their reads re-deriving that one write (g-374-703,
g-374-395, g-374-1243, g-374-1623). The last of them released without storing a new
wait, so the goal's old safety net, already in the past, kept passing and another
Body claimed the goal six minutes later.

WHAT IT DOES, in order; each step refuses rather than guesses:
  1. Reads the entry, a JSON object with a non-empty string id and a type that
     predicate.py owns, from --entry-file or --entry-stdin.
  2. Evaluates it once, live (predicate.evaluate with command_cache=False). An entry
     the evaluator cannot evaluate fails closed for ever (passed False, evaluable
     False), so storing it would freeze the goal: refused. An entry that PASSES now is
     stored with a warning, because it does not withhold the goal (holds_now false).
  3. Reads the goal's full record, exactly one live copy (goal-field-append.py's read).
  4. Builds the new verification from the one it read: the entry with the same id is
     replaced in place, or the entry is appended, STAMPED stored_at (the moment it is
     stored, naive UTC: the mark gates/stored_waits.py retires by, g-353-13715). An entry
     already stored as given is left alone, except one whose stamp is older than the goal's
     current claim: the claim crossed it and the next release would retire it, so storing
     it again re-arms it (action refreshed). Nothing else changes. A goal that holds none
     (null or absent) starts from {outcomes: [], checks: [], preconditions: []}
     (g-115-16247). A new or changed entry is also stamped `held_since`: the oldest of the
     goal's stall clocks, a stamp already on any of its waits, and now, so
     stalled-goal-ratchet.py can age the hold and a re-key cannot restart it (g-115-15099).
     A goal already holding an unstamped wait gets no `held_since`, since that hold is
     older by an unknown amount. An entry that differs from the stored one only by a stamp
     it does not restate (stored_at, held_since) is the stored wait and keeps both stamps; a new
     time limit renews the stored_at it has.
     A wait on an event is stamped `net_at` too, one step of the gates/net_backoff.py ladder
     after now or after the latest moment its command names: from then predicate.evaluate
     opens it and says that its event was NOT seen (g-353-13847). An entry may name its own
     `net_at`, under the backoff rule of any other clock, or, for a guard that has to stay
     shut, `no_limit: "<why, and who ends it>"`. Storing the same wait again starts a new limit
     when the old one has passed, is missing, or was crossed by the goal's current claim.
  4a. Refuses a store that leaves the goal with more LIVE entries (not yet spent) than the
     cap, core/config/aspirations.yaml stored_waits.max_per_goal, AND more than it held: a
     goal already over the cap can still be edited and cleaned, and nothing is evicted to
     make room. The daemon refuses the same write (update_goal Layer 0f); this is the same
     test client-side, so a daemon that predates it cannot let one through (rb-3051).
  4b. Refuses an entry whose clearing event is the goal's OWN pull request landing (a
     pr_merged or pr_ready wait, or a lone merge-probe command, on a PR this goal's record
     or the entry's own text ties to its branch, or whose head branch the code host reports
     as this goal's): the selector withholds a goal whose wait is unmet, so no Body can claim
     it when its merge turn opens (g-370-12187, g-374-2064 and PR 1222). The test is
     gates.defer_self_artifact.evaluate_precondition, the one the daemon's update-goal runs
     as Layer 0e; here it also gets the code host's word. The refusal names what to store
     instead, a seat-turn wait (dev-sequencer-waits-gate.sh). The one override is
     --force-defer "<who lands the PR and why>", passed on to the daemon. An unchanged
     entry is never refused: it introduces nothing.
  4e. Asked before 4c: refuses an entry whose command reads a board channel (--channel,
     --board-channel) that has no file, live, archived or dated, here or in the store.
     board-read.sh answers such a channel with rc 0, so the wait finds nothing for ever
     (g-306-858; g-378-18917 had such a wait). An existing but quiet channel passes.
     Override: --override-missing-channel "<why the channel is about to be created>". A board
     folder or store that cannot be read allows the entry, and an unchanged entry is never
     refused. One gate-firings row per wait it is asked about.
  4c. Refuses an entry whose command reads the board by a tag (--tag, --board-tag or
     --holder-tag) that nothing defines: not a goal id or pr-<n>, not named in any
     convention, and carried by no post on the channels the wait reads in the last 90
     days. Such a wait opens only if a poster happens to use the word (g-370-12294;
     g-374-1538 waited on 'prod-reading', which no post had carried). The refusal says
     to key the wait on where the answer lands: a reply to the ask, or, for a PR review,
     pr-verdict-head-wait.sh. Override: --override-undefined-tag "<why a post will carry
     it>". A check that cannot read the board or the conventions allows the entry, and an
     unchanged entry is never refused. Each wait it is asked about leaves one gate-firings
     row (block, override, pass or fail_open); a wait with no board tag leaves none.
  4d. Refuses an entry that calls opening-probe with --after plus --since (default 1d) earlier
     than a --safety-after still ahead: from then the probe answers UNMEASURED, so neither the
     awaited post nor the clock can open the wait until the safety time (g-378-19020). The
     refusal names the blind span and the --since that covers it. Override:
     --override-blind-window "<why>". An unchanged entry is never refused.
  4f. Asked first: refuses an entry whose check cannot START here (PredicateResult.launch_failed:
     the shell's rc 126 or 127). It reads as "not met yet" and can never see its event: g-391-433
     stood behind a world script called by its name in core/scripts. Not asked of a check that belongs
     to one box, i.e. a pin (gates/net_backoff.py is_pin; box_local true is one) or an entry beside
     one. An unchanged entry is never refused.
  5. Re-reads just before the write and refuses if verification moved. The daemon's
     field-sha256 compare covers text fields only, so this re-read is the guard here;
     a writer landing in the gap between it and the write is not caught.
  6. Writes the whole object with aspirations-update-goal.sh --value-stdin.
  7. Reads back and checks what the write could have broken: verification is an
     object (guard-6581), the entry is stored as given, every other entry is unchanged
     and in order, and PRE minus preconditions equals POST minus preconditions
     (guard-2444, compared with the PRE read, never with the object built here; for a
     goal that held none, PRE is the empty lists).

Usage:
  bash core/scripts/goal-precondition-set.sh [--source world|agent] <goal-id> \\
      (--entry-file <path> | --entry-stdin) [--dry-run] [--override-undefined-tag "<why>"]
      [--override-missing-channel "<why>"]
  bash core/scripts/goal-precondition-set.sh [--source world|agent] <goal-id> \\
      --retire-id <id> [--retire-id <id> ...] [--dry-run]

--retire-id removes the stored entries with those ids and changes nothing else (the way out
of the cap for a wait that has already passed, and for a pile stored before the stamp existed);
an id the goal does not hold is refused, and the read-back checks the rest is as it was.

Exit codes: 0 written, unchanged, or a clean --dry-run; 2 usage or a refused entry;
3 unsafe read; 4 verification is set but is not an object; 6 the write failed; 7 the read-back
did not match (the PRE object is printed for repair); 8 the store would leave the goal over the
stored-wait cap (nothing written); 9 verification moved before the write (nothing written; re-run).
"""
from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

from _runtime_bash import bash_cmd  # noqa: E402  (guard-580/581: never bare "bash")
import predicate as _predicate  # noqa: E402  (owns the predicate types and the evaluator)
from gates import stored_waits as _wait_hygiene  # noqa: E402  (: the stamp, the retire rule, the cap)
from gates import net_backoff as _net_backoff  # noqa: E402  (: the time-net backoff ladder)
from _dt import parse_naive_iso  # noqa: E402
from _deferred_until import has_future_deferred_until  # noqa: E402
from _board_paths import channel_paths, live_name, segment_name  # noqa: E402  (the board's file names, one definition)


def _load_by_path(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# goal-field-append.py owns the full-record read rules (exactly one live copy,
# never a projected record, guard-1251); reuse them rather than keep a second copy.
_gfa = _load_by_path("goal_field_append", "goal-field-append.py")
# stalled-goal-ratchet.py owns the stamp's name and the stall clocks it ages a goal by.
_sgr = _load_by_path("stalled_goal_ratchet_for_pcs", "stalled-goal-ratchet.py")

RC_OK = 0
RC_USAGE = 2
RC_READ_UNSAFE = 3
RC_FIELD_SHAPE = 4
RC_WRITE_FAILED = 6
RC_VERIFY_FAILED = 7
RC_CAP = 8
RC_CONCURRENT_MODIFICATION = 9
RC_NET_BACKOFF = 10

# Where a goal that holds no verification (null or absent) starts from ().
NO_VERIFICATION = {"outcomes": [], "checks": [], "preconditions": []}


def _die(code: int, msg: str, **extra):
    print(json.dumps({"ok": False, "rc": code, "error": msg, **extra}, indent=2, ensure_ascii=False),
          file=sys.stderr)
    sys.exit(code)


# --- pure helpers (the regression tests call these directly) -------------------

def entry_problem(entry) -> "str | None":
    """Why this entry cannot be stored, or None. Shape only; evaluation is separate."""
    if not isinstance(entry, dict):
        return f"the entry must be a JSON object, got {type(entry).__name__}"
    pid = entry.get("id")
    if not isinstance(pid, str) or not pid.strip():
        return "the entry needs a non-empty string 'id' (it is the key a later write replaces by)"
    ptype = _predicate.normalize_check(entry).get("type")
    if ptype not in _predicate.PREDICATE_TYPES:
        return (f"unknown predicate type {entry.get('type')!r}; predicate.py knows: "
                + ", ".join(sorted(_predicate.PREDICATE_TYPES)))
    return None


def machine_bound_defaults(entry: dict) -> dict:
    """A file_check or host_is wait waits on THIS box's files or hostname, so it gets box_local
    true unless the caller says otherwise (g-378-20014). gates/stored_waits.py keeps a box_local
    wait out of the release retire; without the default a release of the claim that stored the
    wait retired the guard and another box could claim a goal it cannot serve. An explicit value
    from the caller always wins (box_local false stores the wait as retire-able on release)."""
    if _predicate.normalize_check(entry).get("type") in ("file_check", "host_is"):
        return {**entry, "box_local": entry.get("box_local", True)}
    return entry


def review_wait_defaults(entry: dict, goal_id: str, row: dict, now: str) -> dict:
    """A review_verdict entry with the goal it waits on and the instant it waits from
    (g-378-19061): when its review was asked for, else the claim the storing Body holds
    (gates/stored_waits.py review_since). So a verdict written after it opens the wait even if
    the Body has not read it, and one that was there before does not. With neither, now."""
    out = dict(entry)
    out.setdefault("goal_id", goal_id)
    if not out.get("since"):
        out["since"] = _wait_hygiene.review_since(row, goal_id, out["goal_id"]) or now
    return out


# A hand-written wait on a close-review verdict tends to open only on an APPROVE, which
# holds a rejected goal out of every walk; type review_verdict opens on any verdict.
_VERDICT_COMMAND = re.compile(r"close-reviews/|close[-_]review[-_](?:approved|verdict)")


def stamp_hold_start(row: dict, verification: dict, entry: dict, now: str) -> dict:
    """The entry with `held_since`: the oldest of the goal's stall clocks, any stamp on its
    stored waits, the caller's own, and `now`. Never newer than any of them.

    A goal that already stores a wait with no stamp gets none (unless the caller gives one):
    that hold began at an unknown earlier date, so a fresh defer clock or today's date would
    restart its age. The ratchet keeps its creation-date bound instead."""
    key = _sgr.WAIT_STAMP_FIELD
    if not entry.get(key) and not all(w.get(key) for w in _sgr.stored_waits(row)):
        return entry
    waits = verification.get("preconditions")
    seen = [row.get(f) for f in _sgr.STALL_CLOCK_FIELDS]
    seen += [w.get(key) for w in (waits if isinstance(waits, list) else []) if isinstance(w, dict)]
    seen += [entry.get(key), now]
    dated = [(parse_naive_iso(s), s) for s in seen if isinstance(s, str) and s]
    return {**entry, key: min((t, s) for t, s in dated if t is not None)[1]}


def same_wait(stored: dict, given: dict) -> bool:
    """Is `given` the stored wait, apart from the marks it does not restate?

    Six marks are the writer's, never content: `stored_at` (g-353-13715), `unmet_at_store`
    (g-378-18900), `confirmed_at` and `carried_at` (g-353-13847), which a caller never supplies, and
    `held_since` (g-115-15099) and `net_at` (g-353-13847), which a caller may."""
    may = (_sgr.WAIT_STAMP_FIELD, _net_backoff.NET_AT)
    drop = (*may, _wait_hygiene.UNMET_AT_STORE)
    return (_without_stamp({k: v for k, v in stored.items() if k not in drop})
            == _without_stamp({k: v for k, v in given.items() if k not in drop})
            and all(given.get(k) in (None, stored.get(k)) for k in may))


def with_time_limit(entry: dict, row: dict, now: str, crossed_limit: "str | None") -> dict:
    """The wait with the `net_at` it has to carry from `now` on (net_backoff.time_limit, ).

    `crossed_limit` is the stored limit of a wait that the goal's current claim has crossed: a Body
    looked and stores the wait again, which is a new wait, so that limit gives way to a new one."""
    def limit(wait):
        return _net_backoff.time_limit(wait, row.get("release_negatives") or [], datetime.fromisoformat(now),
                                       recurring=bool(row.get("recurring")))

    bare, net_at = _net_backoff.event_only(entry), limit(entry)
    if net_at == crossed_limit:
        net_at = limit(bare) or net_at
    return {**bare, _net_backoff.NET_AT: net_at} if net_at else bare


def merge_entry(verification: dict, entry: dict) -> "tuple[dict, str]":
    """The new verification object and the action taken: replaced, added or unchanged.

    Only verification['preconditions'] differs from the input; the input is not mutated.
    """
    new = copy.deepcopy(verification)
    pcs = new.get("preconditions")
    pcs = list(pcs) if isinstance(pcs, list) else []
    for i, cur in enumerate(pcs):
        if isinstance(cur, dict) and cur.get("id") == entry["id"]:
            if cur == entry:
                return new, "unchanged"
            pcs[i] = copy.deepcopy(entry)
            new["preconditions"] = pcs
            return new, "replaced"
    pcs.append(copy.deepcopy(entry))
    new["preconditions"] = pcs
    return new, "added"


def verify_post(pre: dict, post, entry: dict) -> "list[str]":
    """Problems with the stored verification, judged against the PRE read."""
    if not isinstance(post, dict):
        return [f"verification is stored as {type(post).__name__}, not an object (guard-6581)"]
    problems = []
    pre_rest = {k: v for k, v in pre.items() if k != "preconditions"}
    post_rest = {k: v for k, v in post.items() if k != "preconditions"}
    if pre_rest != post_rest:
        lost = sorted(set(pre_rest) - set(post_rest))
        changed = sorted(k for k in pre_rest if k in post_rest and pre_rest[k] != post_rest[k])
        problems.append(f"keys beside preconditions changed (lost {lost}, changed {changed}, guard-2444)")
    pre_pcs = pre.get("preconditions") if isinstance(pre.get("preconditions"), list) else []
    post_pcs = post.get("preconditions") if isinstance(post.get("preconditions"), list) else []
    stored = [p for p in post_pcs if isinstance(p, dict) and p.get("id") == entry["id"]]
    if len(stored) != 1 or stored[0] != entry:
        problems.append(f"entry {entry['id']!r} is not stored exactly once as given ({len(stored)} found)")
    others_pre = [p for p in pre_pcs if not (isinstance(p, dict) and p.get("id") == entry["id"])]
    others_post = [p for p in post_pcs if not (isinstance(p, dict) and p.get("id") == entry["id"])]
    if others_pre != others_post:
        problems.append("another precondition entry changed, was lost or moved")
    return problems


# --- stored waits: the stamp, the refresh and the retire () ---------------

def _without_stamp(entry: dict) -> dict:
    """The entry as a caller gave it: the writer's own marks, never the caller's.

    stored_at (g-353-13715), unmet_at_store (g-378-18900), and net_at, confirmed_at and carried_at
    (g-353-13847)."""
    return {k: v for k, v in entry.items()
            if k not in (_wait_hygiene.STAMP, _wait_hygiene.UNMET_AT_STORE, _net_backoff.NET_AT,
                         _net_backoff.CONFIRMED_AT, _wait_hygiene.CARRIED_AT)}


def plan_store(verification: dict, entry: dict, now: str, claimed_at=None) -> "tuple[dict, str]":
    """merge_entry for a STORE: the new verification and the action taken.

    The entry goes in stamped stored_at=now, the mark gates/stored_waits.py retires by. The
    writer's `unmet_at_store` mark (g-378-18900) rides along on the stored entry: it is
    stripped for the content comparison (`given`) but never from what is stored. Actions:
    added; replaced (same id, different content); unchanged (stored as given: nothing is
    written, and an entry with no stamp, one stored before the stamp existed or filed with the
    goal, gets none; main() still writes a time limit it lacks and that a guard is confirmed);
    refreshed (stored as given but stamped before the goal's
    CURRENT claim: that claim crossed it, so the next release would retire it unless it is
    box_local, and storing the same gate again means the Body wants it back).
    """
    given = _without_stamp(entry)
    pcs = verification.get("preconditions")
    for cur in pcs if isinstance(pcs, list) else []:
        if isinstance(cur, dict) and cur.get("id") == given["id"]:
            same = _without_stamp(cur) == given
            if same and not _wait_hygiene.is_crossed(cur, claimed_at):
                return copy.deepcopy(verification), "unchanged"
            new, _ = merge_entry(verification, _wait_hygiene.stamp(entry, now))
            return new, ("refreshed" if same else "replaced")
    new, _ = merge_entry(verification, _wait_hygiene.stamp(entry, now))
    return new, "added"


def retire_ids(verification: dict, ids: "list[str]") -> "tuple[dict, list[str]]":
    """The verification without the entries named by ids, and the ids that match no entry.

    Only verification['preconditions'] differs from the input; the input is not mutated.
    """
    new = copy.deepcopy(verification)
    pcs = new.get("preconditions")
    pcs = list(pcs) if isinstance(pcs, list) else []
    present = {p.get("id") for p in pcs if isinstance(p, dict)}
    new["preconditions"] = [p for p in pcs if not (isinstance(p, dict) and p.get("id") in ids)]
    return new, [i for i in ids if i not in present]


def verify_retire(pre: dict, post, ids: "list[str]") -> "list[str]":
    """Problems with the stored verification after a retire, judged against the PRE read."""
    if not isinstance(post, dict):
        return [f"verification is stored as {type(post).__name__}, not an object (guard-6581)"]
    problems = []
    if {k: v for k, v in pre.items() if k != "preconditions"} != {k: v for k, v in post.items() if k != "preconditions"}:
        problems.append("keys beside preconditions changed (guard-2444)")
    pre_pcs = pre.get("preconditions") if isinstance(pre.get("preconditions"), list) else []
    post_pcs = post.get("preconditions") if isinstance(post.get("preconditions"), list) else []
    want = [p for p in pre_pcs if not (isinstance(p, dict) and p.get("id") in ids)]
    if post_pcs != want:
        problems.append("the entries left are not the PRE entries minus the retired ids, in order")
    return problems


# --- store access ----------------------------------------------------------------

def _verification_in(row: dict, goal_id: str):
    """The verification object of a goal's full record, or None when it holds none (null or absent)."""
    v = row.get("verification")
    if v is not None and not isinstance(v, dict):
        _die(RC_FIELD_SHAPE, f"{goal_id} verification is a {type(v).__name__}, not an object "
                             "(guard-6581); this script will not replace it")
    return v


def _goal_state(goal_id: str, source: str):
    """(verification, claimed_at) from ONE read of the record: the goal's verification object, None
    when it holds none (null or absent), and the start of its current claim, None when unclaimed."""
    row = _gfa.read_goal(goal_id, source)
    return _verification_in(row, goal_id), row.get("claimed_at")


def _verification_of(goal_id: str, source: str):
    """The goal's verification object, or None when it holds none (null or absent)."""
    return _goal_state(goal_id, source)[0]


def _write(goal_id: str, source: str, verification: dict, force_defer: "str | None" = None,
           net_backoff: "str | None" = None):
    override = ["--force-defer", force_defer] if force_defer else []
    if net_backoff:
        # The daemon runs the same net-backoff gate (Layer 0g) and lifts it only on its
        # own header, so the override has to ride the write as well.
        override += ["--override-net-backoff", net_backoff]
    return _gfa._run(bash_cmd(SCRIPTS / "aspirations-update-goal.sh", "--source", source, *override,
                              goal_id, "verification", "--value-stdin"),
                     input=json.dumps(verification, ensure_ascii=False))


def _pr_facts(entry: dict) -> dict:
    """{pr number: {headRefName, title}} the code host reports for each pull request the wait
    ends on, or {} for any it cannot read (a gate that cannot run allows, guard-142).

    Lane 3 of evaluate_precondition: a Body records a PR against its head commit as often as
    against its branch, so the goal's own words miss most waits on its own PR, and the PR's own
    head branch does not (g-370-12187). The daemon never makes this call: no network in a write path."""
    facts: dict = {}
    try:
        from gates.defer_self_artifact import landing_prs
        repo = entry.get("repo")
        if not (isinstance(repo, str) and repo.strip()):
            m = re.search(r"--repo[\s=]+([\w.-]+/[\w.-]+)", str(entry.get("command") or ""))
            repo = m.group(1) if m else None
        for n in landing_prs(entry) if repo else []:
            res = _gfa._run(["gh", "pr", "view", n, "--repo", repo.strip(), "--json", "headRefName,title"],
                            timeout=20)
            got = json.loads(res.stdout) if res.returncode == 0 else None
            if isinstance(got, dict):
                facts[n] = got
    except Exception:
        pass
    return facts


def own_pr_wait_refusal(goal_id: str, source: str, entry: dict) -> "str | None":
    """Why this wait is refused as the goal's OWN pull request landing, or None ().

    The test is the daemon's Layer 0e, gates.defer_self_artifact.evaluate_precondition. It runs
    here as well because a daemon that predates the layer answers 200 (rb-3051) and a refusal
    before the write costs no store round trip, and because only this side can ask the code host
    which goal a PR's head branch names (_pr_facts). The goal's record and the host are read
    only for an entry that waits on a landing. A gate that cannot run allows (guard-142)."""
    try:
        from gates.defer_self_artifact import evaluate_precondition, landing_prs
        if not landing_prs(entry):
            return None
        verdict = evaluate_precondition(goal_id, entry, goal_record=_gfa.read_goal(goal_id, source),
                                        pr_facts=_pr_facts(entry))
    except Exception:
        return None
    return verdict["reason"] if verdict.get("refuse") else None


# --- step 4d: an opening-probe window that closes before its safety time () ----------
# The probe reads the board back --since (default 1d) and answers rc 4 (UNMEASURED) once that window
# starts later than --after, so between --after + --since and --safety-after the wait cannot open:
# not on the awaited post, and not yet on the clock.
_PROBE_ARG = re.compile(r"--(after|since|safety-after)(?:=|\s+)\\*[\"']?([0-9][0-9T:dh-]*)")


def probe_blind_span(entry: dict, now: datetime) -> "dict | None":
    """The first opening-probe call in the entry whose --after + --since is earlier than a
    --safety-after still ahead of now, or None. A call with no safety time, or with a value the
    probe itself would not read, is left alone."""
    for call in str(entry.get("command") or "").split("opening-probe")[1:]:
        args: dict = {}
        for flag, value in _PROBE_ARG.findall(re.split(r"\|\||&&", call)[0]):
            args[flag] = value
        since = re.fullmatch(r"(\d+)([dh])", args.get("since", "1d"))
        try:
            after = datetime.fromisoformat(args["after"])
            net = datetime.fromisoformat(args["safety-after"])
        except (KeyError, ValueError):
            continue
        if not since:
            continue
        hours = int(since.group(1)) * (24 if since.group(2) == "d" else 1)
        closes = after + timedelta(hours=hours)
        if closes < net and now < net:
            return {"after": args["after"], "since": args.get("since", "1d"),
                    "safety_after": args["safety-after"], "closes": closes.isoformat(timespec="seconds"),
                    "min_since": f"{-int(-(net - after).total_seconds() // 86400)}d"}
    return None


def blind_span_message(span: dict) -> str:
    return (f"REFUSED: the opening-probe wait is blind from {span['closes']} to {span['safety_after']}. "
            f"--since {span['since']} stops reaching --after {span['after']} at {span['closes']}, so from "
            f"then the probe answers rc 4 (UNMEASURED) and the goal stays hidden until the safety time. "
            f"Widen it to --since {span['min_since']} or more, or move --safety-after earlier. "
            f"Override: --override-blind-window \"<why the blind span is intended>\".")


# --- step 4c: a board tag nothing defines () --------------------------------------
# A wait keyed on a board tag that no convention defines and no post has carried opens only if a
# poster happens to use the word.  waited on 'prod-reading' (no post in 90 days, no
# safety time), so no selector could offer it again.
_TAG_FLAG = re.compile(r"--(?:tag|board-tag|holder-tag)(?:=|\s+)(?:\"([^\"]*)\"|'([^']*)'|([^\s\"';|&)]+))")
_CHANNEL_FLAG = re.compile(r"--(?:board-)?channel(?:=|\s+)[\"']?([a-z][\w-]*)")
_FAMILIES = (re.compile(r"g-\d+-[\w.-]+"),   # a goal id (board.md Tag Taxonomy: {goal-id})
             re.compile(r"pr-\d+"))          # a pull request number
CARRIED_SINCE = "90d"
CONVENTION_DIRS = (SCRIPTS.parent / "config" / "conventions",)


def board_tags(entry: dict) -> "list[str]":
    """The board tags the entry's command filters on (--tag, --board-tag, --holder-tag), in order, once each."""
    out: list = []
    for m in _TAG_FLAG.finditer(str(entry.get("command") or "")):
        t = next((g for g in m.groups() if g is not None), "").strip()
        if t and t not in out:
            out.append(t)
    return out


def _convention_text() -> str:
    """Every convention file's text, framework and domain. World conventions resolve through _paths."""
    dirs = list(CONVENTION_DIRS)
    try:
        import _paths
        world = getattr(_paths, "WORLD_DIR", None) or getattr(_paths, "WORLD_PATH", None)
        if world:
            dirs.append(Path(world) / "conventions")
    except Exception:
        pass
    parts = []
    for d in dirs:
        for f in sorted(Path(d).rglob("*.md")) if Path(d).is_dir() else []:
            parts.append(f.read_text(encoding="utf-8", errors="replace"))
    if not parts:
        raise OSError("no convention file was read")
    return "\n".join(parts)


def _board_carried(tag: str, channels: "list[str]") -> bool:
    """True when a post on one of `channels` carried `tag` in the last CARRIED_SINCE."""
    for ch in channels:
        res = _gfa._run(bash_cmd(SCRIPTS / "board-read.sh", "--channel", ch, "--tag", tag,
                                 "--since", CARRIED_SINCE, "--json"), timeout=120)
        if res.returncode != 0:
            raise OSError(f"board-read.sh rc={res.returncode} on {ch}")
        if any(ln.startswith("{") for ln in (res.stdout or "").splitlines()):
            return True
    return False


def tag_defined(tag: str, conventions: str) -> bool:
    """A tag is defined by a family pattern, or by a convention that names it (a 'prefix:' tag by its
    prefix): whole words only, so 'run' in a convention does not define 'run-result'."""
    if any(f.fullmatch(tag) for f in _FAMILIES):
        return True
    word = tag.split(":", 1)[0] + ":" if ":" in tag else tag
    return re.search(r"(?<![\w-])" + re.escape(word) + (r"" if word.endswith(":") else r"(?![\w-])"),
                     conventions) is not None


def board_tag_verdict(entry: dict) -> "tuple[str, str | None]":
    """The gate's decision on this wait, with its detail. ("noop", None): the command filters on no board
    tag, so the gate is not asked. ("pass", None): a family pattern or a convention defines every tag, or
    a post carried it in the last CARRIED_SINCE on a channel the wait reads. ("block", why): a tag nothing
    defines. ("fail_open", error): the conventions or the board could not be read, so the wait is
    allowed (guard-142)."""
    tags = board_tags(entry)
    if not tags:
        return "noop", None
    try:
        conventions = _convention_text()
        open_tags = [t for t in tags if not tag_defined(t, conventions)]
        channels = read_channels(entry) or ["coordination"]
        unknown = [t for t in open_tags if not _board_carried(t, channels)]
    except Exception as exc:
        return "fail_open", f"{type(exc).__name__}: {exc}"
    if not unknown:
        return "pass", None
    return "block", (f"the wait keys on board tag(s) {', '.join(repr(t) for t in unknown)}, which no convention defines "
            f"and no post on {', '.join(channels)} carried in the last {CARRIED_SINCE}: nothing posts it, so the "
            "wait opens only if a poster happens to use the word, or on its safety time, or never "
            "(g-370-12294; g-374-1538 waited on 'prod-reading' with no safety time). Key the wait on where the "
            "answer lands instead: a reply to the ask (its reply_to id), or, for a review of a pull request, "
            "a wait that reads the review at the pull request's current head (world/conventions/"
            "independent-pr-read.md, requester side). If the tag is real, define it in a convention first, "
            "or pass --override-undefined-tag \"<why>\".")


# --- step 4e: a board channel with no file () --------------------------------------
# board-read.sh answers a channel that has no file with rc 0 and "... is empty or does not
# exist.", so a wait on a mistyped name reads nothing for ever and its goal stays hidden until a
# safety time, or for good (). Asked before 4c, which would report the tags of a
# channel that does not exist as carried by no post.


def read_channels(entry: dict) -> "list[str]":
    """The board channels the entry's command reads (--channel, --board-channel), in order, once each."""
    return list(dict.fromkeys(_CHANNEL_FLAG.findall(str(entry.get("command") or ""))))


def _board_dir() -> Path:
    """The world's board folder. Raises OSError when it cannot be resolved or listed."""
    import _paths
    world = getattr(_paths, "WORLD_DIR", None) or getattr(_paths, "WORLD_PATH", None)
    if not world:
        raise OSError("the world folder is unresolved")
    board = Path(world) / "board"
    next(board.iterdir(), None)
    return board


def _channel_has_file(board: Path, channel: str) -> bool:
    """True when the channel has a file (live, archive or date segment) here or in the store. A
    channel with none here is pulled first, as the board reader pulls its own; a pull that fails
    raises OSError, so a store that cannot be read never reads as a missing channel."""
    if channel_paths(board, channel):
        return True
    from storage_backend import ensure_local_before_append
    today = datetime.now().date()
    for name in (live_name(channel), segment_name(channel, today),
                 segment_name(channel, today - timedelta(days=1))):
        err = ensure_local_before_append(board / name, op="precondition_channel_probe")
        if err:
            raise OSError(f"the store could not be read for {name}: {err}")
    return bool(channel_paths(board, channel))


def channel_file_verdict(entry: dict) -> "tuple[str, str | None]":
    """The gate's decision on this wait, with its detail. ("noop", None): the command reads no board
    channel, so the gate is not asked. ("pass", None): every channel it reads has a file. ("block",
    why): one has none. ("fail_open", error): the board folder or the store could not be read, so
    the wait is allowed (guard-142)."""
    channels = read_channels(entry)
    if not channels:
        return "noop", None
    try:
        board = _board_dir()
        missing = [c for c in channels if not _channel_has_file(board, c)]
    except Exception as exc:
        return "fail_open", f"{type(exc).__name__}: {exc}"
    if not missing:
        return "pass", None
    return "block", (f"the wait reads board channel(s) {', '.join(repr(c) for c in missing)}, which have "
            "no file in the board folder or the store: board-read.sh answers such a channel with rc 0, so "
            "the wait finds nothing and the goal stays hidden until a safety time, or for good "
            "(g-306-858). Correct the name (bash core/scripts/board-channels.sh lists the channels), or, "
            "for a channel about to be created, pass --override-missing-channel \"<why>\".")


def _evaluate(entry: dict) -> dict:
    r = _predicate.evaluate(_net_backoff.event_only(entry), command_cache=False)
    return {"passed": bool(r.passed), "evaluable": bool(r.evaluable), "reason": r.reason,
            "launch_failed": bool(r.launch_failed)}


def belongs_to_one_box(entry: dict, verification: dict) -> bool:
    """Is this check, or a wait beside it, bound to one box or agent? What fails here may run there."""
    waits = verification.get("preconditions")
    return any(isinstance(w, dict) and _net_backoff.is_pin(w)
               for w in [entry, *(waits if isinstance(waits, list) else [])])


def _store_cap():
    """The configured cap, or None when it cannot be read: a gate that cannot run allows (guard-142)."""
    try:
        from _config_overlay import merged_config
        return _wait_hygiene.cap_from_config(merged_config("aspirations.yaml"))
    except Exception:
        return None


def _retire(a) -> int:
    """--retire-id: remove the named stored entries, nothing else, and read the result back."""
    ids = list(dict.fromkeys(a.retire_id))
    pre, _claimed_at = _goal_state(a.goal_id, a.source)
    if pre is None:
        _die(RC_USAGE, f"{a.goal_id} holds no verification, so there is nothing to retire")
    new, missing = retire_ids(pre, ids)
    if missing:
        _die(RC_USAGE, f"not stored on {a.goal_id}: {missing}; stored ids: "
                       f"{[p.get('id') for p in pre.get('preconditions') or [] if isinstance(p, dict)]}")
    out = {"ok": True, "goal": a.goal_id, "action": "retired", "retired": ids, "written": False,
           "dry_run": a.dry_run,
           "preconditions_ids": [p.get("id") for p in new.get("preconditions") or [] if isinstance(p, dict)]}
    if a.dry_run:
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return RC_OK
    if _verification_of(a.goal_id, a.source) != pre:
        _die(RC_CONCURRENT_MODIFICATION, f"verification on {a.goal_id} changed since it was read. "
                                         "NOTHING WAS WRITTEN; re-run to rebuild from the new value.")
    res = _write(a.goal_id, a.source, new)
    if res.returncode != 0:
        _die(RC_WRITE_FAILED, f"aspirations-update-goal.sh rc={res.returncode}: "
                              f"{(res.stderr or res.stdout or '').strip()[:600]}")
    post = _gfa.read_goal(a.goal_id, a.source).get("verification")
    problems = verify_retire(pre, post, ids)
    if problems:
        _die(RC_VERIFY_FAILED, "the read-back does not match: " + "; ".join(problems)
             + ". Restore with the pre_verification object below.", pre_verification=pre)
    out["written"] = True
    out["preconditions_ids"] = [p.get("id") for p in post.get("preconditions") or [] if isinstance(p, dict)]
    out["confirm_read"] = "agreed"
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return RC_OK


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="goal-precondition-set",
                                 description="Store ONE structured precondition on a goal, merge-safe.")
    ap.add_argument("--source", default="world", choices=("world", "agent"))
    ap.add_argument("goal_id")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--entry-file")
    src.add_argument("--entry-stdin", action="store_true")
    src.add_argument("--retire-id", action="append", metavar="ID",
                     help="remove the stored entry with this id and change nothing else; repeat per id")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force-defer", metavar="WHO_AND_WHY",
                    help="override the own-pull-request refusal: one line saying who lands the PR "
                         "and why no Body of this goal has to run the merge")
    ap.add_argument("--override-undefined-tag", metavar="WHY",
                    help="override the board-tag refusal: one line saying why a post will carry the tag")
    ap.add_argument("--override-net-backoff", metavar="WHY",
                    help="override the time-net backoff refusal (g-378-18928): one line saying "
                         "why this clock IS the real gate for this goal")
    ap.add_argument("--override-blind-window", metavar="WHY",
                    help="override the opening-probe blind-span refusal (g-378-19020): one line saying "
                         "why the wait may stay shut until its safety time")
    ap.add_argument("--override-missing-channel", metavar="WHY",
                    help="override the missing-channel refusal (g-306-858): one line saying why the "
                         "channel is about to be created")
    a = ap.parse_args(argv)
    if a.override_blind_window is not None and (not a.override_blind_window.strip()
                                                or "\n" in a.override_blind_window):
        _die(RC_USAGE, "--override-blind-window needs one line saying why the blind span is intended")
    if a.force_defer is not None and (not a.force_defer.strip() or "\n" in a.force_defer):
        _die(RC_USAGE, "--force-defer needs one line saying who lands the pull request and why")
    if a.override_undefined_tag is not None and (not a.override_undefined_tag.strip()
                                                 or "\n" in a.override_undefined_tag):
        _die(RC_USAGE, "--override-undefined-tag needs one line saying why a post will carry the tag")
    if a.override_net_backoff is not None and (not a.override_net_backoff.strip()
                                               or "\n" in a.override_net_backoff):
        _die(RC_USAGE, "--override-net-backoff needs one line saying why this clock is the real gate")
    if a.override_missing_channel is not None and (not a.override_missing_channel.strip()
                                                   or "\n" in a.override_missing_channel):
        _die(RC_USAGE, "--override-missing-channel needs one line saying why the channel is about to "
                       "be created")
    if a.retire_id:
        return _retire(a)

    try:
        raw = sys.stdin.read() if a.entry_stdin else Path(a.entry_file).read_text(encoding="utf-8")
    except OSError as exc:
        _die(RC_USAGE, f"cannot read the entry: {exc}")
    try:
        entry = json.loads(raw)
    except json.JSONDecodeError as exc:
        _die(RC_USAGE, f"the entry is not valid JSON: {exc}")
    why = entry_problem(entry)
    if why:
        _die(RC_USAGE, why)
    if _predicate.normalize_check(entry).get("type") == "review_verdict":
        entry = review_wait_defaults(entry, a.goal_id, _gfa.read_goal(a.goal_id, a.source),
                                     datetime.now().isoformat(timespec="seconds"))
    # : a file_check / host_is wait is this box's verdict; box_local true by default
    # so the release retire in gates/stored_waits.py never retires it. Before evaluation, so the
    # held lookup and the stored payload both carry the default.
    entry = machine_bound_defaults(entry)

    # : refuse a command the shell cannot PARSE, before any evaluation.
    # The dry run answered ok:true for such an entry because predicate.evaluate() ran
    # the broken command, got rc=2, and reported evaluable=True passed=False — the
    # setter read that as "evaluable, just unmet" and stored it. bash -n parses without
    # executing, so a syntax error is a STATIC defect of the entry text, not a world
    # verdict: refuse it at write time with the error named, and the dry run refuses
    # it too (same code path, --dry-run only changes what happens after this point).
    norm = _predicate.normalize_check(entry)
    if norm.get("type") in ("command_succeeds", "metric_threshold"):
        parse_err = _predicate.syntax_error(norm.get("command") or "")
        if parse_err:
            _die(RC_USAGE, f"the entry's command cannot be parsed (bash -n): {parse_err} — "
                           f"fix the command before storing it; a precondition whose text the "
                           f"shell cannot parse can never open its gate",
                 evaluation={"passed": False, "evaluable": False, "reason": parse_err})
    if norm.get("type") == "command_succeeds" and _VERDICT_COMMAND.search(norm.get("command") or ""):
        print("goal-precondition-set: NOTE this command reads a close-review verdict. Prefer "
              '{"id": "...", "type": "review_verdict"}: it opens on ANY verdict written after '
              "the claim, so a REJECT returns the goal for rework; a command that opens only "
              "on an APPROVE hides a rejected goal.", file=sys.stderr)

    ev = _evaluate(entry)
    if not ev["evaluable"]:
        _die(RC_USAGE, "the evaluator cannot evaluate this entry, so it would fail closed and "
                       f"withhold the goal for ever: {ev['reason']}", evaluation=ev)

    row = _gfa.read_goal(a.goal_id, a.source)
    pre = _verification_in(row, a.goal_id)
    claimed_at = row.get("claimed_at")
    base = NO_VERIFICATION if pre is None else pre
    now = datetime.now().isoformat(timespec="seconds")
    waits = base.get("preconditions")
    held = next((w for w in (waits if isinstance(waits, list) else [])
                 if isinstance(w, dict) and w.get("id") == entry["id"]), None)
    given_limit = entry.get(_net_backoff.NET_AT)
    stale_mark = False
    if held is not None and same_wait(held, entry):
        entry = held
        if ev["passed"] and _wait_hygiene.UNMET_AT_STORE in held:
            # The held wait was UNMET when it was first stored and passes now: the old
            # mark would keep giving the goal the short recheck floor though the wait is
            # no longer a gate. Drop it, as a first store of a passing wait never sets it.
            entry = {k: v for k, v in held.items() if k != _wait_hygiene.UNMET_AT_STORE}
            stale_mark = True
        if _net_backoff.guard_reason(held):  # its reason still holds: stuck-goal-census.py asks once a week
            entry = {**entry, _net_backoff.CONFIRMED_AT: now}
            stale_mark = True
    else:
        entry = stamp_hold_start(row, base, entry, now)
        if not ev["passed"]:
            # : this wait was UNMET at store time — a real gate. Mark it so
            # the recheck sweep gives the goal a short floor instead of --max-age-hours
            # when the gate opens minutes later. A wait that already passes is NOT
            # marked: it is not a gate, and only the age floor holds the goal, so it
            # must keep the full floor.
            entry = dict(entry)
            entry[_wait_hygiene.UNMET_AT_STORE] = True
    crossed_limit = held.get(_net_backoff.NET_AT) if _wait_hygiene.is_crossed(held, claimed_at) else None
    entry = with_time_limit(entry, row, now, crossed_limit)
    limit = entry.get(_net_backoff.NET_AT)
    stale_mark = stale_mark or (held is not None and limit != held.get(_net_backoff.NET_AT))
    new, action = plan_store(base, entry, now, claimed_at)
    introduced = action != "unchanged"  # a mark-only refresh is not: the refusals below pass it by
    stored = _wait_hygiene.stamp(entry, now)
    if stale_mark and action == "unchanged":
        # plan_store compares without the writer's marks, so a mark-only change reads
        # as unchanged and would never be written. Store it as a refresh. A wait with no
        # stamp gets none by that: the end of a later claim would retire it ().
        if _wait_hygiene.STAMP not in held:
            stored = entry
        new, _ = merge_entry(base, stored)
        action = "refreshed"
    if introduced and ev.get("launch_failed") and not belongs_to_one_box(entry, base):
        try:
            import _gate_log
            _gate_log.log("precondition-cannot-start", "block", caller="goal-precondition-set",
                          payload=entry, extra={"goal_id": a.goal_id})
        except Exception:
            pass
        _die(RC_USAGE, f"{a.goal_id}: the check of wait {entry['id']} cannot start here, so it would never see "
                       f"what it waits for. NOTHING WAS WRITTEN. The shell said: {ev['reason']}. The usual cause: "
                       "a script of the world is called as 'bash world/scripts/<name>', one of the framework as "
                       "'bash core/scripts/<name>'. A script that is new may not be on this machine yet: pull "
                       "first. A check that can run on one other machine only takes \"box_local\": true.",
             evaluation=ev)
    if introduced and a.force_defer is None:
        why = own_pr_wait_refusal(a.goal_id, a.source, entry)
        if why:
            try:  # : this refusal never reaches the daemon, so Layer 0e cannot log it
                import _gate_log
                _gate_log.log("precondition-self-artifact", "block", caller="goal-precondition-set",
                              payload=entry, extra={"goal_id": a.goal_id, "layer": "client"})
            except Exception:
                pass
            print(why, file=sys.stderr)
            _die(RC_USAGE, f"{a.goal_id}: the wait is on the goal's own pull request. NOTHING WAS WRITTEN.")
    if action != "unchanged":
        cap = _wait_hygiene.evaluate_cap(base, new, _store_cap(), claimed_at=claimed_at, goal_id=a.goal_id)
        if cap["refuse"]:
            print(cap["message"], file=sys.stderr)
            _die(RC_CAP, f"{a.goal_id}: the goal is at its stored-wait cap. NOTHING WAS WRITTEN.",
                 live=cap["live_old"], cap=cap["cap"])
    # : a time safety net may not re-offer a goal inside its backoff. A goal handed
    # back not-due repeatedly, with a stored wait that opens on a CLOCK (--safety-after inside a
    # command, or an after_time with no event behind it), re-offers on the clock, not on the
    # event; the selector's 12 h hold does not bound it because wait_anchors reads after_time.
    # anchor and --after, not --safety-after, so any anchor at or after the release LIFTS the
    # hold. gates/net_backoff.py bounds the net itself: the newest not-due hand-back + a ladder
    # (24/48/96 h by hand-back count since the last progress entry). A recurring goal's interval
    # IS its gate, so it is exempt. An override names why the clock IS the real gate.
    if action != "unchanged":
        verdict = _net_backoff.evaluate_net_backoff(
            entry, row.get("release_negatives"),
            recurring=bool(row.get("recurring")), goal_id=a.goal_id, held=held)
        if verdict["refuse"]:
            decision = "override" if a.override_net_backoff is not None else "block"
            try:  # the same gate-firings row a board-tag refusal leaves ()
                import _gate_log
                _gate_log.log("precondition-net-backoff", decision, caller="goal-precondition-set",
                              payload=entry, trigger_matched=verdict["earliest_net_label"],
                              override_reason=a.override_net_backoff if decision == "override" else None,
                              extra={"goal_id": a.goal_id, "layer": "client"})
            except Exception:
                pass
            if decision == "override":
                print(f"NOTE: net backoff overridden ({a.override_net_backoff}); storing the "
                      f"wait whose earliest clock {verdict['earliest_net']} is inside the "
                      f"{verdict['required_hours']:g} h backoff.", file=sys.stderr)
            else:
                print(verdict["message"], file=sys.stderr)
                if not a.dry_run:  # a dry run stores nothing, so it tells nothing ()
                    try:
                        from gates.notify_goal import notify_refusal
                        notify_refusal(
                            a.goal_id, "precondition-net-backoff", str(entry.get("id")),
                            f"wait {entry.get('id')} was refused: its clock {verdict['earliest_net']} opens "
                            f"inside the {verdict['required_hours']:g} h backoff (minimum net "
                            f"{verdict['minimum_net']}). That call stored nothing.", source=a.source)
                    except Exception as e:  # telling is not part of the refusal
                        print(f"NOTE: the goal was not told of this refusal ({e}).", file=sys.stderr)
                _die(RC_NET_BACKOFF, f"{a.goal_id}: the stored wait opens inside the goal's "
                                     "net backoff. NOTHING WAS WRITTEN.",
                     required_hours=verdict["required_hours"],
                     minimum_net=verdict["minimum_net"])
    if introduced:  # before 4c, which would report a missing channel's tags as uncarried
        decision, detail = channel_file_verdict(entry)
        if decision == "block" and a.override_missing_channel is not None:
            decision = "override"
        if decision != "noop":  # one row per introduced wait that reads a board channel
            try:
                import _gate_log
                _gate_log.log("precondition-missing-channel", decision, caller="goal-precondition-set",
                              payload=entry, trigger_matched=",".join(read_channels(entry)),
                              override_reason=a.override_missing_channel if decision == "override" else None,
                              gate_error=detail if decision == "fail_open" else None,
                              extra={"goal_id": a.goal_id})
            except Exception:
                pass
        if decision == "fail_open":
            print(f"NOTE: the board-channel check could not run ({detail}); allowing.", file=sys.stderr)
        if decision == "block":
            print(detail, file=sys.stderr)
            _die(RC_USAGE, f"{a.goal_id}: the wait reads a board channel that has no file. NOTHING WAS WRITTEN.")
    if introduced:
        decision, detail = board_tag_verdict(entry)
        if decision == "block" and a.override_undefined_tag is not None:
            decision = "override"
        if decision != "noop":  # one row per introduced wait that filters on a board tag
            try:
                import _gate_log
                _gate_log.log("precondition-undefined-tag", decision, caller="goal-precondition-set",
                              payload=entry, trigger_matched=",".join(board_tags(entry)),
                              override_reason=a.override_undefined_tag if decision == "override" else None,
                              gate_error=detail if decision == "fail_open" else None,
                              extra={"goal_id": a.goal_id})
            except Exception:
                pass
        if decision == "fail_open":
            print(f"NOTE: the board-tag check could not run ({detail}); allowing.", file=sys.stderr)
        if decision == "block":
            print(detail, file=sys.stderr)
            _die(RC_USAGE, f"{a.goal_id}: the wait keys on a board tag nothing defines. NOTHING WAS WRITTEN.")
    if introduced:
        span = probe_blind_span(entry, datetime.now())
        if span:
            decision = "override" if a.override_blind_window is not None else "block"
            try:  # one gate-firings row per refusal or override ()
                import _gate_log
                _gate_log.log("precondition-blind-window", decision, caller="goal-precondition-set",
                              payload=entry, trigger_matched=f"--since {span['since']}",
                              override_reason=a.override_blind_window if decision == "override" else None,
                              extra={"goal_id": a.goal_id})
            except Exception:
                pass
            if decision == "block":
                print(blind_span_message(span), file=sys.stderr)
                _die(RC_USAGE, f"{a.goal_id}: the wait cannot open for part of its life. NOTHING WAS WRITTEN.",
                     blind_from=span["closes"], safety_after=span["safety_after"], min_since=span["min_since"])
    # A stored entry with selector_skip true is dropped by predicate.evaluate_all before
    # evaluation when include_skippable=False, which is what goal-selector.py
    # passes. The selector never sees it, so it
    # cannot withhold the goal: report holds_now false and warn the caller ().
    has_selector_skip = isinstance(entry, dict) and bool(entry.get("selector_skip"))
    holds = not ev["passed"] and not has_selector_skip
    out = {"ok": True, "goal": a.goal_id, "entry_id": entry["id"], "action": action,
           "holds_now": holds, "evaluation": ev, "written": False}
    if limit:
        out[_net_backoff.NET_AT] = limit
        if limit not in (given_limit, (held or {}).get(_net_backoff.NET_AT)) \
                and entry.get("type") != _net_backoff.GOAL_WAIT:  # that one holds while the goal is open
            print("NOTE: " + _net_backoff.limit_note([entry["id"] + " at " + limit]), file=sys.stderr)
    if has_selector_skip:
        print(f"WARNING: {entry['id']} has selector_skip true, so the selector drops it before "
              f"evaluation (include_skippable=False) and it does not withhold {a.goal_id}; "
              f"holds_now is false regardless of the live evaluation.", file=sys.stderr)
    elif ev["passed"]:
        print(f"WARNING: {entry['id']} passes now ({ev['reason']}), so it does not withhold "
              f"{a.goal_id}; a wait needs a predicate that fails until its gate opens.", file=sys.stderr)
    # : the selector drops a goal whose deferred_until is still ahead before it
    # evaluates any stored wait (_deferred_until.py is the SSOT), so a command wait cannot
    # wake it before that date: a reply, TURN or holder-tag cue waits for the clock instead.
    if (not has_selector_skip and _predicate.normalize_check(entry).get("type") == "command_succeeds"
            and has_future_deferred_until(row)):
        print(f"WARNING: {a.goal_id} carries a future deferred_until ({row.get('deferred_until')}), "
              f"so the selector hides it until then and {entry['id']} cannot wake it earlier. Clear "
              "deferred_until, or keep it only when that date is the real gate.", file=sys.stderr)
    if action == "unchanged" or a.dry_run:
        out["dry_run"] = a.dry_run
        out["preconditions_ids"] = [p.get("id") for p in new.get("preconditions") or [] if isinstance(p, dict)]
        print(json.dumps(out, indent=2, ensure_ascii=False))
        return RC_OK

    if _verification_of(a.goal_id, a.source) != pre:
        _die(RC_CONCURRENT_MODIFICATION, f"verification on {a.goal_id} changed since it was read. "
                                         "NOTHING WAS WRITTEN; re-run to rebuild from the new value.")
    res = _write(a.goal_id, a.source, new, a.force_defer, a.override_net_backoff)
    if res.returncode != 0:
        _die(RC_WRITE_FAILED, f"aspirations-update-goal.sh rc={res.returncode}: "
                              f"{(res.stderr or res.stdout or '').strip()[:600]}")
    post = _gfa.read_goal(a.goal_id, a.source).get("verification")
    problems = verify_post(base, post, stored)
    if problems:
        _die(RC_VERIFY_FAILED, "the read-back does not match: " + "; ".join(problems)
             + ". Restore with the pre_verification object below.", pre_verification=pre)
    out["written"] = True
    if _wait_hygiene.STAMP in stored:
        out["stored_at"] = now
    out["preconditions_ids"] = [p.get("id") for p in post.get("preconditions") or [] if isinstance(p, dict)]
    out["confirm_read"] = "agreed"
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return RC_OK


if __name__ == "__main__":
    sys.exit(main())
