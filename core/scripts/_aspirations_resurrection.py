"""Pure predicate for RESURRECTED aspirations — the single source of truth
shared by the daemon's archive_sweep (which APPLIES the verdict:
mind_api/src/endpoints/aspirations_write.py::_reconcile_resurrected) and the
read-only scan behind the /verify-learning check
(core/scripts/aspirations-resurrection-scan.py). Keeping the predicate here
means the detector and the remedy cannot disagree about what a resurrection is.

THE CLASS (goal-completion audit, 2026-08-16). coordination_merge.merge_aspirations
is a UNION by aspiration id, so a record removed from the live file (retire /
complete / archive_sweep) has no representation a peer's merge can see; any
box still holding the pre-retirement copy re-adds it PRISTINE — goals back to
pending, no outcome_note, no last_modified. Measured: 9 of 29 live aspirations
were also present in the archive; 8 were resurrected retirements (7 asp-xw-*
cross-world stubs + asp-240).

THE PREDICATE. A live goal is a RESURRECTED copy when the archive holds the
same aspiration in a terminal status AND holds that goal id in a terminal
status, while the live copy is non-terminal, UNCLAIMED, and not modified after
the archive's terminal date. A RECURRING live copy is judged by the same test:
a stale snapshot of a re-homed monitor is a resurrection like any other, and
skipping it left the lane live beside the real monitor (g-115-13424). A live
goal that is already terminal is settled history and never counts for or
against the lane, even when the archive row no longer holds it (eviction takes
terminal goals out of the row). A live goal the archive never saw that is still
open, or one claimed / modified since, is POST-ARCHIVE WORK — a legitimate
reopen (asp-328 shape) that keeps the aspiration live and is never touched.

THE GUARDS (g-306-627, 2026-11-06). The predicate above cannot tell a stale copy from an
archive row that is itself the mistake: on 2026-11-06 a force-complete of the ACTIVE asp-115
wrote a completed archive row beside the live aspiration, and 2,488 of its 2,653 live goals
(68 of them recurring monitors) matched the pair test, because an open goal's archived twin
is `skipped` by the retirement's own auto-disposition, not by anyone's decision about that
goal. Left alone, the next archive_sweep would have skipped the whole backlog and turned the
monitors into non-recurring twins. Two refusals, both decided here so the sweep and the scan
read one verdict:
  * LIFE. The live copy shows work after the archive row was written, at full resolution
    (`last_selected` later than the row's, or a claimed goal). A date-only stamp cannot order
    same-day events; `last_selected` can.
  * WHOLESALE. More than WHOLESALE_PAIR_LIMIT pairs on one aspiration. The largest other
    archived row (2026-11-06) holds 89 goals, so no stale copy of a real lane reaches it.
    With life the row is stale against live work (`wholesale-alive`, the scan reads PASS and
    names it); without life it is a giant pristine resurrection that needs a person
    (`wholesale-pristine`, the scan reads FAIL). The sweep applies neither.
A recurring copy with life is also never overwritten when no OTHER live aspiration holds its
goal id open: overwriting it would leave the lane with no monitor at all.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Tuple

try:
    from _goal_census import TERMINAL_STATUSES  # type: ignore
except Exception:  # pragma: no cover - import-order guard for odd sys.path
    TERMINAL_STATUSES = frozenset(
        {"completed", "skipped", "expired", "decomposed", "superseded"})

TERMINAL_ASP_STATUSES = frozenset({"completed", "retired"})

# More pairs than this on ONE aspiration is not a stale-copy repair (module docstring, THE GUARDS).
WHOLESALE_PAIR_LIMIT = 100


def archive_terminal_stamp(asp: Dict[str, Any]) -> str:
    """The date (YYYY-MM-DD) an archived aspiration reached its terminal
    status — retired_at / completed_at / archived_at, first present."""
    for key in ("retired_at", "completed_at", "archived_at"):
        val = asp.get(key)
        if val:
            return str(val)[:10]
    return ""


def archive_by_id(archive: Iterable[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Last row per id wins (a legacy re-append leaves the newest last)."""
    out: Dict[str, Dict[str, Any]] = {}
    for rec in archive:
        if isinstance(rec, dict) and rec.get("id"):
            out[rec["id"]] = rec
    return out


def _raw_pairs(live_asp: Dict[str, Any], arch: Dict[str, Any]
               ) -> Tuple[List[Tuple[Dict[str, Any], Dict[str, Any]]], bool]:
    """The per-goal pair test, before any aspiration-level guard: for one live
    aspiration and its archive row, return
    ([(live_goal, archived_goal), ...] resurrected pairs, post_archive_work).
    Empty pairs + False means "not a resurrection at all"."""
    if arch.get("status") not in TERMINAL_ASP_STATUSES:
        return [], False
    stamp = archive_terminal_stamp(arch)
    arch_goals = {g.get("id"): g for g in (arch.get("goals") or [])
                  if isinstance(g, dict)}
    post_archive_work = False
    pairs: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    for g in live_asp.get("goals") or []:
        if not isinstance(g, dict):
            continue
        if g.get("status") in TERMINAL_STATUSES:
            continue
        ag = arch_goals.get(g.get("id"))
        if ag is None:
            post_archive_work = True
            continue
        if ag.get("status") not in TERMINAL_STATUSES:
            continue
        if g.get("claimed_by"):
            post_archive_work = True
            continue
        lm = str(g.get("last_modified") or "")[:10]
        if stamp and lm and lm > stamp:
            post_archive_work = True
            continue
        pairs.append((g, ag))
    return pairs, post_archive_work


class Assessment(NamedTuple):
    """One live aspiration judged against its archive row, guards applied.

    `pairs` is what a sweep may re-disposition (empty when guarded); `pair_count` is what the
    per-goal test found before the guards; `guard` is "", "wholesale-alive" or
    "wholesale-pristine"; `life` is the evidence of work after the archive row;
    `kept_recurring` names recurring goal ids left alone because their copy is the lane's
    only live monitor."""
    pairs: List[Tuple[Dict[str, Any], Dict[str, Any]]]
    post_archive_work: bool
    pair_count: int
    guard: str
    life: List[str]
    kept_recurring: List[str]


def _full_ts(val: Any) -> str:
    """A full-resolution ISO timestamp (YYYY-MM-DDTHH:MM:SS...) or "" — a date-only
    stamp cannot order two events on the same day."""
    s = str(val or "")
    return s if len(s) >= 19 and s[10] == "T" else ""


def life_after_archive(live_asp: Dict[str, Any], arch: Dict[str, Any]) -> List[str]:
    """Evidence, at full resolution, that the live copy was worked after the archive
    row was written. Empty means the live copy looks like a stale snapshot. A stale
    snapshot predates the row, so its own `last_selected` cannot be later than the row's."""
    out: List[str] = []
    live_sel, arch_sel = _full_ts(live_asp.get("last_selected")), _full_ts(arch.get("last_selected"))
    if live_sel and arch_sel and live_sel > arch_sel:
        out.append(f"selected {live_sel}, after the archive row's {arch_sel}")
    held = sum(1 for g in live_asp.get("goals") or []
               if isinstance(g, dict) and (g.get("claimed_by") or g.get("status") == "in-progress"))
    if held:
        out.append(f"{held} claimed or in-progress goal(s)")
    return out


def open_homes(items: Iterable[Dict[str, Any]]) -> Dict[str, List[str]]:
    """goal id -> ids of the live aspirations holding that goal NON-TERMINAL. A
    superseded pointer is terminal, so a re-homed goal's old address is not a home.

    A record with no id is skipped (g-306-633 F-D): two id-less open goals would otherwise
    read as a duplicate home with goal id None, and an id-less aspiration put None beside
    string ids, which raised TypeError in the sorted() of `find_duplicate_homes`."""
    homes: Dict[str, List[str]] = {}
    for a in items:
        if not isinstance(a, dict) or not a.get("id"):
            continue
        for g in a.get("goals") or []:
            if isinstance(g, dict) and g.get("id") and g.get("status") not in TERMINAL_STATUSES:
                homes.setdefault(g["id"], []).append(a["id"])
    return homes


def assess(live_asp: Dict[str, Any], arch: Dict[str, Any],
           homes: Optional[Dict[str, List[str]]] = None) -> Assessment:
    """`_raw_pairs` plus the aspiration-level guards (module docstring, THE GUARDS).
    `homes` is `open_homes(<every live aspiration>)`; without it no other home is known,
    which protects every recurring copy that has life."""
    pairs, paw = _raw_pairs(live_asp, arch)
    if not pairs:
        return Assessment([], paw, 0, "", [], [])
    life = life_after_archive(live_asp, arch)
    kept: List[str] = []
    if life:
        me = live_asp.get("id")
        sole = {g.get("id") for g, _ in pairs
                if g.get("recurring")
                and not [h for h in (homes or {}).get(g.get("id"), []) if h != me]}
        if sole:
            kept = sorted(sole)
            pairs = [(g, ag) for g, ag in pairs if g.get("id") not in sole]
            paw = True  # a monitor kept live is live work: never re-mark the aspiration for archival
    n = len(pairs)
    if n > WHOLESALE_PAIR_LIMIT:
        return Assessment([], True if life else paw, n,
                          "wholesale-alive" if life else "wholesale-pristine", life, kept)
    return Assessment(pairs, paw, n, "", life, kept)


def classify(live_asp: Dict[str, Any], arch: Dict[str, Any],
             homes: Optional[Dict[str, List[str]]] = None
             ) -> Tuple[List[Tuple[Dict[str, Any], Dict[str, Any]]], bool]:
    """For one live aspiration and its archive row, return
    ([(live_goal, archived_goal), ...] resurrected pairs, post_archive_work), guards
    applied (see `assess`). Empty pairs + False means "not a resurrection at all"."""
    a = assess(live_asp, arch, homes)
    return a.pairs, a.post_archive_work


def find_resurrected(items: Iterable[Dict[str, Any]],
                     archive: Iterable[Dict[str, Any]]
                     ) -> List[Dict[str, Any]]:
    """Read-only sweep over the live store: one entry per live aspiration
    carrying resurrected goals — {asp_id, arch_status, stamp, goal_ids,
    post_archive_work, would_rearchive}."""
    items = [a for a in items if isinstance(a, dict)]
    by_id = archive_by_id(archive)
    homes = open_homes(items)
    out: List[Dict[str, Any]] = []
    for a in items:
        arch = by_id.get(a.get("id"))
        if not arch:
            continue
        pairs, paw = classify(a, arch, homes)
        if not pairs:
            continue
        resurrected_ids = {g.get("id") for g, _ in pairs}
        still_open = [g.get("id") for g in a.get("goals") or []
                      if isinstance(g, dict) and not g.get("recurring")
                      and g.get("status") not in TERMINAL_STATUSES
                      and g.get("id") not in resurrected_ids]
        out.append({
            "asp_id": a.get("id"),
            "arch_status": arch.get("status"),
            "stamp": archive_terminal_stamp(arch),
            "goal_ids": sorted(resurrected_ids),
            "post_archive_work": paw,
            "would_rearchive": (not paw and not still_open),
        })
    return out


def find_guarded(items: Iterable[Dict[str, Any]],
                 archive: Iterable[Dict[str, Any]]
                 ) -> List[Dict[str, Any]]:
    """Read-only: the live aspirations the guards stopped a sweep from touching —
    {asp_id, arch_status, stamp, live_status, guard, pair_count, life, kept_recurring}.
    `guard` is "wholesale-alive", "wholesale-pristine", or "sole-monitor" (no wholesale
    refusal, but recurring copies with life were left alone)."""
    items = [a for a in items if isinstance(a, dict)]
    by_id = archive_by_id(archive)
    homes = open_homes(items)
    out: List[Dict[str, Any]] = []
    for a in items:
        arch = by_id.get(a.get("id"))
        if not arch:
            continue
        res = assess(a, arch, homes)
        if not res.guard and not res.kept_recurring:
            continue
        out.append({
            "asp_id": a.get("id"),
            "arch_status": arch.get("status"),
            "stamp": archive_terminal_stamp(arch),
            "live_status": a.get("status"),
            "guard": res.guard or "sole-monitor",
            "pair_count": res.pair_count,
            "life": res.life,
            "kept_recurring": res.kept_recurring,
        })
    return out


def find_duplicate_homes(items: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Read-only: goal ids held NON-TERMINAL by two or more live aspirations — the state a
    union merge leaves when a re-home or a completion lands on one box and a peer's stale
    copy of the source aspiration comes back (g-306-627: 69 recurring monitors, asp-115 and
    asp-353, double-counted by every census). One entry per id: {goal_id, aspirations}."""
    homes = open_homes(items)
    return [{"goal_id": gid, "aspirations": sorted(set(h))}
            for gid, h in sorted(homes.items(), key=lambda kv: str(kv[0]))
            if len(set(h)) > 1]
