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

Exit 0 always (advisory) unless VERIFY_LEARNING_DRIFT_HARD_GATE=1 and regressed; 2 on error.
"""
from __future__ import annotations

import argparse
import json
import os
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

BASELINES_PATH = META_DIR / "audit-baselines.yaml"
KEY = "displaced_id_stale_citations"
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


def measure(reading):
    """Reduce an audit --json reading to the ratchet's numbers."""
    events = reading.get("events") or []
    dangling = sorted({str(e.get("old")) for e in events if e.get("cls") == "DANGLING"})
    new_dangling = [d for d in dangling if d not in KNOWN_LOST]
    unrelated = int((reading.get("citations_by_cls") or {}).get("UNRELATED", 0))
    return {"total": unrelated + len(new_dangling),
            "breakdown": {"unrelated_citations": unrelated, "new_dangling": len(new_dangling),
                          "known_lost_dangling": len(dangling) - len(new_dangling)},
            "new_dangling_ids": new_dangling,
            "control_hits": reading.get("control_hits")}


def verdict_for(prior, cur):
    if prior is None:
        return "seeded", cur
    if cur > prior:
        return "regressed", prior  # the baseline never rises
    if cur < prior:
        return "ratcheted", cur
    return "stable", prior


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
        v, nb = verdict_for(prior_baseline, cur["total"])
        hist = entry.get("history") or []
        # The hostname is part of the row (the SPEC GAP: this lane wrote rows with NO
        # hostname, so a per-box reading_is_news found no earlier row for any box and
        # called every run news; ). The merge content-unions rows, so rollout
        # order is free and a box's first run after the change is news.
        row = {"recorded_at": now_iso, "drift_total": cur["total"], "verdict": v,
               "hostname": host, "breakdown": dict(cur["breakdown"])}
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
        prior = None
        try:
            import yaml  # type: ignore
            if BASELINES_PATH.is_file():
                prior = ((yaml.safe_load(BASELINES_PATH.read_text(encoding="utf-8")) or {}).get(KEY) or {}).get("baseline")
        except Exception:
            prior = None
        cap.update(verdict="dry-run", baseline=prior)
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
    if a.json:
        print(json.dumps({"verdict": cap["verdict"], "baseline": cap["baseline"], "current": cur,
                          "reading_age_h": round(age_h, 2), "refresh_started": started}, indent=1))
    else:
        tag = "REGRESSED" if cap["verdict"] == "regressed" else cap["verdict"].upper()
        print("[displaced-id-ratchet] %s: %s" % (tag, msg))
        if cur["new_dangling_ids"]:
            print("  new dangling ids: " + ", ".join(cur["new_dangling_ids"]))
    if os.environ.get("VERIFY_LEARNING_DRIFT_HARD_GATE") == "1":
        return 1 if cap["verdict"] == "regressed" else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
