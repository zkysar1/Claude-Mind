#!/usr/bin/env python3
"""displaced-id-ratchet.py — advisory baseline ratchet over displaced-id-audit.py ().

WHY. displaced-id-audit.py is the only detector of a citation that still resolves cleanly to an
unrelated record after a collision-reid merge (a stale reference does not dangle). Its two lane
rules (DANGLING >= 1, stale citations >= 1) fire on a STANDING reading, so the lane re-fired on
every box every day with no owner, and the audit itself needs 2 to 8 minutes under load against
the deferrable lane's 100 s cap (g-378-15634), so about a third of its starts were killed.

SHAPE (decided: msg-20261124-051517-alpha-1570, baseline ratchet).
  * The ratchet metric is UNRELATED-class stale citations plus DANGLING events that are not in
    KNOWN_LOST. It may fall and may not grow: a new citation of a displaced id, or a new
    unexplained dangling id, is the regression, and a standing reading is not.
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
    and read REGRESSED on the others with nothing regressed. Two kinds of file differ per box: a
    board date segment (a box keeps as many as its retention allows) and a `_tmp_*` directory a test
    left under the checkout. On one store state four boxes read 1134 to 1162, and every box count
    less those two kinds was 1133. They are reported as `box_local_citations` and left out of the
    floor. The floor has its OWN key: the earlier one (`displaced_id_stale_citations`) holds 1129,
    below the corrected count, and a MIN merge cannot raise a floor, so reusing it would read
    REGRESSED on every box (guard-6633@ayoai-mind).
  * A box that reads less than the corpus may not set or lower the floor (g-378-19778). On
    2026-12-23 one partial box recorded 349 against a floor of 1131 (15 new dangling ids), the
    merge kept the minimum, and every full box read REGRESSED from then on. A reading below the
    floor, or a first reading, is HELD (printed and recorded, floor unchanged) when it carries a
    new dangling id or is more than 10 percent below the floor. A rise still reads REGRESSED. A
    repair that large needs a fresh key, not a lower floor. The floor moved to a new key again:
    `displaced_id_portable_citations` holds the 349.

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
KEY = "displaced_id_full_reading_citations"
# A reading this far under the floor comes from a box that reads less of the corpus, not from
# repairs: boxes that hold the whole corpus agree (1133 on each of four, ), and the
# partial box of 2026-12-23 read 349 against 1131.
FLOOR_MIN_SHARE = 0.9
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


def box_local_citations(events):
    """Citations on UNRELATED events that sit in files only SOME boxes hold ().

    The audit names each citation site as a `where` cell, `label:rel(n)`. A cell is box-local when
    it is a board date segment (the board reader names them with `segment_parent`) or lies under a
    `_tmp_*` directory. Every other cell, such as a record store, the live board file or a tracked
    file, is held by every box and counts.
    """
    local = 0
    for e in events:
        if e.get("cls") != "UNRELATED":
            continue
        for cell in e.get("where") or []:
            m = _CELL_COUNT.search(cell)
            if not m:
                continue
            label, _, rel = cell[:m.start()].partition(":")
            parts = rel.split("/")
            if (label == "records" and segment_parent(parts[-1])) \
                    or any(p.startswith("_tmp_") for p in parts):
                local += int(m.group(1))
    return local


def measure(reading):
    """Reduce an audit --json reading to the ratchet's numbers."""
    events = reading.get("events") or []
    dangling = sorted({str(e.get("old")) for e in events if e.get("cls") == "DANGLING"})
    new_dangling = [d for d in dangling if d not in KNOWN_LOST]
    unrelated_all = int((reading.get("citations_by_cls") or {}).get("UNRELATED", 0))
    local = box_local_citations(events)
    if local > unrelated_all:
        raise ValueError("box-local citations %d exceed the UNRELATED total %d" % (local, unrelated_all))
    unrelated = unrelated_all - local
    return {"total": unrelated + len(new_dangling),
            "breakdown": {"unrelated_citations": unrelated, "box_local_citations": local,
                          "new_dangling": len(new_dangling),
                          "known_lost_dangling": len(dangling) - len(new_dangling)},
            "new_dangling_ids": new_dangling,
            "control_hits": reading.get("control_hits")}


def held_reason(prior, cur, new_dangling):
    """Why this reading may not set or lower the floor, or None when it may ()."""
    if new_dangling:
        return "%d new dangling ids, which a box that reads less of the corpus also shows" % new_dangling
    if prior is not None and cur < prior * FLOOR_MIN_SHARE:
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
        cur = measure(reading)
    except Exception as e:
        print("[displaced-id-ratchet] ERROR: cached reading unusable: %s: %s" % (type(e).__name__, e))
        return 2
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
        # The row names the box (hostname) and the age of the cached audit reading it rests on
        # (reading_age_h). Both sit INSIDE the row, which the merge content-unions, so rollout
        # order is free and a box's first run after the change is news. Without a hostname a
        # per-box reading_is_news finds no earlier row for any box and calls every run news
        # (); the age field is 's.
        row = {"recorded_at": now_iso, "drift_total": cur["total"], "verdict": v,
               "hostname": host, "breakdown": dict(cur["breakdown"]),
               "reading_age_h": round(age_h, 2)}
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
                  "history": hist[-50:]}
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
                   since=since_last_reading(entry.get("history"), cur["total"], box_name(), now_iso))
    else:
        try:
            # skip_if_unchanged: a non-news reading with an unmoved baseline returns the data
            # untouched and nothing is written — no rewrite, no snapshot, no changelog ().
            locked_modify_yaml(BASELINES_PATH, _modify, initial={}, skip_if_unchanged=True)
        except Exception as e:
            print("[displaced-id-ratchet] ERROR: baseline not persisted: %s" % e)
            return 2
    msg = "drift %d (unrelated citations %d + new dangling %d) against baseline %s; reading %.1f h old%s" % (
        cur["total"], cur["breakdown"]["unrelated_citations"], cur["breakdown"]["new_dangling"],
        cap["baseline"], age_h, ", refresh started" if started else "")
    if cur["breakdown"]["box_local_citations"]:
        msg += "; %d box-local citations not counted" % cur["breakdown"]["box_local_citations"]
    if cap["verdict"] == "held":
        msg += "; floor left unchanged: " + held_reason(cap["baseline"], cur["total"],
                                                        cur["breakdown"]["new_dangling"])
    if a.json:
        print(json.dumps({"verdict": cap["verdict"], "baseline": cap["baseline"], "current": cur,
                          "reading_age_h": round(age_h, 2), "refresh_started": started,
                          "since_last_reading": cap.get("since")}, indent=1))
    else:
        tag = "REGRESSED" if cap["verdict"] == "regressed" else cap["verdict"].upper()
        print("[displaced-id-ratchet] %s: %s" % (tag, msg))
        if cap.get("since"):
            print("  since last reading: %s" % describe(cap["since"]))
        if cur["new_dangling_ids"]:
            print("  new dangling ids: " + ", ".join(cur["new_dangling_ids"]))
    if os.environ.get("VERIFY_LEARNING_DRIFT_HARD_GATE") == "1":
        return 1 if cap["verdict"] == "regressed" else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
