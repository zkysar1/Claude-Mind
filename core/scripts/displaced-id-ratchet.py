#!/usr/bin/env python3
"""displaced-id-ratchet.py — advisory baseline ratchet over displaced-id-audit.py ().

WHY. displaced-id-audit.py is the only detector of a citation that still resolves cleanly to an
unrelated record after a collision-reid merge (a stale reference does not dangle). Its two lane
rules (DANGLING >= 1, stale citations >= 1) fire on a STANDING reading, so the lane re-fired on
every box every day with no owner, and the audit itself needs 2 to 8 minutes under load against
the deferrable lane's 100 s cap (g-378-15634), so about a third of its starts were killed.

SHAPE (decided: msg-20261124-051517-alpha-1570, baseline ratchet).
  * The ratchet metric is the WINDOW citations of UNRELATED events (next bullet) plus DANGLING
    events that are not in KNOWN_LOST. It may fall and may not grow.
  * A citation of the current occupant of a displaced id does NOT raise the total (g-306-814,
    decided 2026-12-24). The merge keeps the earlier-created record at the id, so only a citation
    dated between the moved record's creation and the move can mean the moved record. The audit
    lists those per event as `window_where` (closing at a recorded move time, else STALE_WINDOW_H
    later), less each record's own `id` and `displaced_from`. Citations dated outside the window
    and prose or code citations, which carry no date, are reported and never gated. A stale
    citation written after the window reads by date like a correct one, so the total does not
    catch it, and an event whose moved record carries no creation stamp gates nothing. Measured
    2026-12-24: no event's move time was recorded, 1 of 36 UNRELATED events had no creation
    stamp, and of the 9 citations that raised the floor from 1131 to 1137, 6 named the occupant,
    3 were meta mentions, none stale.
  * The row that sets or lowers the floor carries the cells it counted (`inventory`, per old id and
    file), and a reading above the floor prints the cells added and removed since. They ride inside
    the history row because the merge takes any other new key whole from one side
    (core/config/conventions/audit-baselines.md, "Merge across boxes"); the cap keeps that row.
  * KNOWN_LOST are winners lost before the earliest retained guardrail history snapshot
    (2026-10-06), explained on g-378-15187: guard-1674 (loser guard-1782) and guard-1861 (losers
    guard-2435 and guard-2436). They are named here so the lane stops re-firing on them.
  * The audit's own reading is CACHED, never run inside the lane. This script reads
    `displaced-id-audit.py --json` output from a machine-local cache file. When the cache is
    missing or older than MAX_AGE_H it starts ONE detached refresh and still reports from the
    old reading (stale-while-revalidate). No cache at all reads SKIPPED, which is not clean.
  * Each history row names the box that read it (`hostname`) and the age of the cached audit
    reading it rests on (`reading_age_h`), and the lane prints the change since THIS box's last
    reading, as the other precheck ratchet lanes do (_ratchet_delta.py). Both fields sit INSIDE the
    row, which the merge unions by content, so they need no rollout order.
  * A reading that repeats this box's last row (same total, verdict and breakdown, under 24 h old)
    and moves no baseline writes nothing: no row and no rewrite of the baselines file
    (reading_is_news, g-374-17111). The reading line and the change-since line still print.
  * The metric counts only citations on files EVERY box holds (g-318-245, measured 2026-12-16). The
    baseline is MIN-merged across boxes while the audit reads the checkout and mirrors of the box
    that runs it, so a count that includes what only some boxes hold put the floor at the lowest box
    and read REGRESSED on the others with nothing regressed. A box keeps only as many board date
    segments as its retention allows, so their citations are reported as `box_local_citations` and
    left out of the floor.
  * Every change of metric takes a fresh key, because a MIN merge cannot raise a floor
    (guard-6633@ayoai-mind): `displaced_id_stale_citations` holds 1129,
    `displaced_id_portable_citations` 349 and `displaced_id_full_reading_citations` the count of
    every UNRELATED citation, as gated before g-306-814.
  * A box that reads less than the corpus may not set or lower the floor (g-378-19778). On
    2026-12-23 one partial box recorded 349 against a floor of 1131 (15 new dangling ids), the
    merge kept the minimum, and every full box read REGRESSED from then on. A reading below the
    floor, or a first reading, is HELD (printed and recorded, floor unchanged) when it carries a
    new dangling id or is more than 10 percent and more than FLOOR_SLACK below the floor. A rise
    still reads REGRESSED. A repair that large needs a fresh key, not a lower floor.

Exit 0 always (advisory) unless VERIFY_LEARNING_DRIFT_HARD_GATE=1 and regressed; 2 on error.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
from _paths import META_DIR  # type: ignore
from _fileops import locked_modify_yaml  # type: ignore
from _ratchet_delta import box_name, describe, reading_is_news, since_last_reading  # type: ignore
from _board_paths import segment_parent  # type: ignore

BASELINES_PATH = META_DIR / "audit-baselines.yaml"
KEY = "displaced_id_window_citations"
HISTORY_CAP = 50
# A reading this far under the floor comes from a box that reads less of the corpus, not from
# repairs: boxes that hold the whole corpus agree (1133 on each of four, ), and the
# partial box of 2026-12-23 read 349 against 1131.
FLOOR_MIN_SHARE = 0.9
# ... and it must also be this many citations under: the window count is small (35 on the
# 2026-12-24 reading, ), so the share alone would hold an ordinary repair of four.
FLOOR_SLACK = 10
KNOWN_LOST = frozenset({"guard-1674", "guard-1861"})
MAX_AGE_H = 12.0
LOCK_STALE_S = 1800
CACHE_DIR = Path(os.environ.get("DISPLACED_ID_CACHE_DIR") or (_HERE.parent / "logs"))
CACHE = CACHE_DIR / "displaced-id-audit-reading.json"
LOCK = CACHE_DIR / "displaced-id-audit-reading.refreshing"
AUDIT = _HERE / "displaced-id-audit.py"


def refresh_blocking(audit=AUDIT, cache=CACHE, lock=LOCK):
    """Run the audit and publish its JSON atomically. Returns the audit's rc."""
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_name(cache.name + ".tmp.%d" % os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            rc = subprocess.run([sys.executable, str(audit), "--json"], stdout=fh,
                                stderr=subprocess.DEVNULL).returncode
        if rc == 0 and tmp.stat().st_size > 0:
            json.loads(tmp.read_text(encoding="utf-8"))  # a truncated reading never replaces a good one
            os.replace(tmp, cache)
        else:
            rc = rc or 3
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
        try:
            lock.unlink()
        except OSError:
            pass
    return rc


def start_refresh(cache=CACHE, lock=LOCK):
    """Start ONE detached refresh unless a live lock exists. Returns True when started."""
    cache.parent.mkdir(parents=True, exist_ok=True)
    try:
        if lock.exists() and time.time() - lock.stat().st_mtime < LOCK_STALE_S:
            return False
        lock.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        return False
    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--refresh"],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    return True


_CELL_COUNT = re.compile(r"\((\d+)\)$")


def window_cells(events):
    """({"old id|records:file": n}, box_local) over the window citations of UNRELATED events.

    The audit names each in `window_where` as `label:rel(n)`. A board date segment is held by
    some boxes only (the board reader names them with `segment_parent`), so it is counted apart.
    """
    kept, local = Counter(), 0
    for e in events:
        if e.get("cls") != "UNRELATED":
            continue
        for cell in e.get("window_where") or []:
            m = _CELL_COUNT.search(cell)
            if not m:
                continue
            site, n = cell[:m.start()], int(m.group(1))
            if segment_parent(site.partition(":")[2].split("/")[-1]):
                local += n
            else:
                kept["%s|%s" % (e.get("old"), site)] += n
    return dict(kept), local


def measure(reading):
    """Reduce an audit --json reading to the ratchet's numbers."""
    events = reading.get("events") or []
    dangling = sorted({str(e.get("old")) for e in events if e.get("cls") == "DANGLING"})
    new_dangling = [d for d in dangling if d not in KNOWN_LOST]
    unrelated_all = int((reading.get("citations_by_cls") or {}).get("UNRELATED", 0))
    inventory, local = window_cells(events)
    window = sum(inventory.values())
    if window + local > unrelated_all:
        raise ValueError("window citations %d exceed the UNRELATED total %d" % (window + local, unrelated_all))
    return {"total": window + len(new_dangling),
            "breakdown": {"window_citations": window, "box_local_citations": local,
                          "new_dangling": len(new_dangling),
                          "known_lost_dangling": len(dangling) - len(new_dangling)},
            "new_dangling_ids": new_dangling,
            "outside_window": unrelated_all - window - local,
            "inventory": inventory,
            "control_hits": reading.get("control_hits")}


def floor_row(history, floor):
    """The newest row carrying the cells of a floor of `floor`, or None."""
    rows = [r for r in history if isinstance(r, dict) and r.get("inventory") is not None
            and r.get("drift_total") == floor]
    return max(rows, key=lambda r: str(r.get("recorded_at") or ""), default=None)


def capped(history, floor):
    """The last HISTORY_CAP rows, always with the floor's row: a merged history is ordered by
    content, not by time, so a positional cut could drop it."""
    out = history[-HISTORY_CAP:]
    keep = floor_row(history, floor)
    if keep is not None and keep not in out:
        out = [keep] + out[1:]
    return out


def cell_changes(before, after):
    """(added, removed) lists between two inventories, one entry per changed cell."""
    moved = [(k, after.get(k, 0) - before.get(k, 0)) for k in sorted(set(before) | set(after))]
    return (["%s (+%d)" % (k, d) for k, d in moved if d > 0],
            ["%s (%d)" % (k, d) for k, d in moved if d < 0])


def held_reason(prior, cur, new_dangling):
    """Why this reading may not set or lower the floor, or None when it may ()."""
    if new_dangling:
        return "%d new dangling ids, which a box that reads less of the corpus also shows" % new_dangling
    if prior is not None and cur < prior * FLOOR_MIN_SHARE and prior - cur > FLOOR_SLACK:
        return "%.0f percent below the floor" % (100.0 * (prior - cur) / prior)
    return None


def verdict_for(prior, cur, new_dangling=0):
    if prior is not None and cur >= prior:
        return ("regressed" if cur > prior else "stable"), prior  # the baseline never rises
    if held_reason(prior, cur, new_dangling):
        return "held", prior  # printed and recorded; the floor does not move
    return ("seeded" if prior is None else "ratcheted"), cur


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="report without touching the baseline")
    ap.add_argument("--refresh", action="store_true", help="run the audit now and publish the cache")
    a = ap.parse_args()
    if a.refresh:
        return refresh_blocking()
    try:
        age_h = (time.time() - CACHE.stat().st_mtime) / 3600.0 if CACHE.is_file() else None
    except OSError:
        age_h = None
    started = False
    if age_h is None or age_h > MAX_AGE_H:
        started = start_refresh()
    if age_h is None:
        print("[displaced-id-ratchet] SKIPPED: no cached audit reading yet; detached refresh %s "
              "(the audit takes 2 to 8 minutes under load)" % ("started" if started else "already running"))
        return 0
    try:
        reading = json.loads(CACHE.read_text(encoding="utf-8"))
        if not reading.get("control_hits"):
            raise ValueError("positive control read 0: the audit's regex is broken, reading is meaningless")
        # A reading from an audit without window cells would measure 0 and seed a floor of 0.
        dated = all("window_where" in e for e in reading.get("events") or [] if e.get("cls") == "UNRELATED")
        cur = measure(reading) if dated else None
    except Exception as e:
        print("[displaced-id-ratchet] ERROR: cached reading unusable: %s: %s" % (type(e).__name__, e))
        return 2
    if cur is None:
        started = started or start_refresh()
        print("[displaced-id-ratchet] SKIPPED: the cached reading has no window cells (an older audit "
              "wrote it); detached refresh %s" % ("started" if started else "already running"))
        return 0
    now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    cap = {}
    host = box_name()

    def _modify(b):
        if not isinstance(b, dict):
            b = {}
        entry = b.get(KEY) or {}
        prior_baseline = entry.get("baseline")
        v, nb = verdict_for(prior_baseline, cur["total"], cur["breakdown"]["new_dangling"])
        hist = entry.get("history") or []
        cap["floor_row"] = floor_row(hist, prior_baseline)
        # The row names the box (hostname) and the age of the cached audit reading it rests on
        # (reading_age_h). Both sit INSIDE the row, which the merge content-unions, so rollout
        # order is free and a box's first run after the change is news. Without a hostname a
        # per-box reading_is_news finds no earlier row for any box and calls every run news
        # (); the age field is 's.
        row = {"recorded_at": now_iso, "drift_total": cur["total"], "verdict": v,
               "hostname": host, "breakdown": dict(cur["breakdown"]),
               "reading_age_h": round(age_h, 2)}
        if v in ("seeded", "ratcheted"):
            row["inventory"] = dict(cur["inventory"])   # the floor's cells ()
        # This box's previous reading, read BEFORE the new row is appended.
        captured_since = since_last_reading(hist, cur["total"], host, now_iso)
        if (not reading_is_news(hist, host, cur["total"], v, now_iso,
                                breakdown=row["breakdown"])
                and nb == prior_baseline):
            # Non-news reading, unmoved baseline: write NOTHING (). The
            # reading line still prints and the exit code is unchanged.
            cap.update(verdict=v, baseline=nb, since=captured_since)
            return b
        hist.append(row)
        b[KEY] = {"baseline": nb, "last_recorded": now_iso, "last_verdict": v,
                  "history": capped(hist, nb)}
        cap.update(verdict=v, baseline=nb, since=captured_since)
        return b

    if a.dry_run:
        entry = {}
        try:
            import yaml  # type: ignore
            if BASELINES_PATH.is_file():
                entry = (yaml.safe_load(BASELINES_PATH.read_text(encoding="utf-8")) or {}).get(KEY) or {}
        except Exception:
            entry = {}
        if not isinstance(entry, dict):
            entry = {}
        cap.update(verdict="dry-run", baseline=entry.get("baseline"),
                   floor_row=floor_row(entry.get("history") or [], entry.get("baseline")),
                   since=since_last_reading(entry.get("history"), cur["total"], box_name(), now_iso))
    else:
        try:
            # skip_if_unchanged: a non-news reading with an unmoved baseline returns the data
            # untouched and nothing is written — no rewrite, no snapshot, no changelog ().
            locked_modify_yaml(BASELINES_PATH, _modify, initial={}, skip_if_unchanged=True)
        except Exception as e:
            print("[displaced-id-ratchet] ERROR: baseline not persisted: %s" % e)
            return 2
    msg = "drift %d (window citations %d + new dangling %d) against baseline %s; reading %.1f h old%s" % (
        cur["total"], cur["breakdown"]["window_citations"], cur["breakdown"]["new_dangling"],
        cap["baseline"], age_h, ", refresh started" if started else "")
    msg += "; %d citations outside the window not gated" % cur["outside_window"]
    if cur["breakdown"]["box_local_citations"]:
        msg += "; %d box-local citations not counted" % cur["breakdown"]["box_local_citations"]
    if cap["verdict"] == "held":
        msg += "; floor left unchanged: " + held_reason(cap["baseline"], cur["total"],
                                                        cur["breakdown"]["new_dangling"])
    # A reading above the floor names what moved since the row that set it ().
    above = cap["baseline"] is not None and cur["total"] > cap["baseline"]
    floor = cap.get("floor_row") if above else None
    added, removed = cell_changes(floor["inventory"], cur["inventory"]) if floor else (None, None)
    if a.json:
        print(json.dumps({"verdict": cap["verdict"], "baseline": cap["baseline"], "current": cur,
                          "added": added, "removed": removed,
                          "reading_age_h": round(age_h, 2), "refresh_started": started,
                          "since_last_reading": cap.get("since")}, indent=1))
    else:
        tag = "REGRESSED" if cap["verdict"] == "regressed" else cap["verdict"].upper()
        print("[displaced-id-ratchet] %s: %s" % (tag, msg))
        if cap.get("since"):
            print("  since last reading: %s" % describe(cap["since"]))
        if cur["new_dangling_ids"]:
            print("  new dangling ids: " + ", ".join(cur["new_dangling_ids"]))
        if above and not floor:
            print("  cells since the floor: unknown (no history row carries the floor's cells)")
        for word, cells in (("added", added), ("removed", removed)):
            if cells:
                more = " and %d more (--json lists all)" % (len(cells) - 20) if len(cells) > 20 else ""
                print("  %s since the floor: %s%s" % (word, ", ".join(cells[:20]), more))
    if os.environ.get("VERIFY_LEARNING_DRIFT_HARD_GATE") == "1":
        return 1 if cap["verdict"] == "regressed" else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
