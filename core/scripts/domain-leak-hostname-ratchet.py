#!/usr/bin/env python3
"""domain-leak-hostname-ratchet -- advisory ratchet over box hostnames in the seed ().

Tracks ONE number: how many hit lines the box-hostname patterns find in the files the seed
ships. The number may shrink and never grow. A box hostname is dated provenance in a ledger or
a goal note and a leak in a rule, script, convention or config prose (guard-6792,
core/config/rationale/domain-term-classes.md, class C). The gate cannot block on it yet: the
backlog is large and blocking applies to ADDED lines only, after it is cleaned. This lane is
what keeps the backlog from growing while that happens, and it is the consumer that gives
`domain-leak-check.sh --hostnames` a reader.

THE MEASUREMENT IS THE GATE'S, NOT A COPY OF IT. `domain-leak-check.sh --hostnames-only
--verbose` owns the scan: the seed include-set, and the exemptions (marker, forged skill, test
file, the gate itself). Reimplementing them here would be a second scanner that drifts
silently, so this lane runs the gate and reads what it prints.

WHAT THE NUMBER IS MEASURED ON. The gate walks the working tree and keeps what the seed ships;
it does not read git. So two boxes at one commit read the same value only when neither has
edits or stray files under the scanned directories. The history row records `head`, `dirty`
(tracked files that differ from it) and `untracked` (files git does not know), so a floor
traces to the tree that set it. A regression read on a tree with either set is a lead to
re-run on a clean checkout, not a verdict.

VACUOUS-RUN GUARD (rb-245). A reading is recorded only when the gate's own output proves what
it measured: exit 0 or 1; a `MEASURED:` line naming exactly PATTERNS (a gate that never heard of
`--hostnames-only` ignores it and prints a clean zero); a `SCOPE:` line with a non-zero shipped
count (an unscoped run counts files the seed does not ship); and hit lines this lane can read
when the gate says it found some. Anything else raises `HostnameVoid`; that run is `skipped`
and the baseline is left UNTOUCHED, because a ratchet only shrinks and one blind run that
seeded a low value would pin the floor under every later honest reading. STATED LIMIT: the gate
does not print how many files it scanned, so a reading of 0 rests on its CLEAN line plus that
SCOPE count, not on a count of files read.

A CHANGED PREDICATE IS A NEW KEY. If the patterns, the scan directories or the exemptions
change, the number means something else; add a key named for the new generation instead of
reseeding this one (core/config/conventions/audit-baselines.md, "Seeding").

BASELINE MERGE HAZARD (guard-6633 / guard-7161): `merge_audit_baselines` merges `baseline` by
MIN. Do NOT hand-raise it when it regresses; the merge reverts it and every peer then reads a
false REGRESSED. Clean the line, or record the decision, but leave the number alone.

Exit 0 always (advisory) unless VERIFY_LEARNING_DRIFT_HARD_GATE=1.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from _paths import META_DIR  # type: ignore  # noqa: E402
from _fileops import locked_modify_yaml  # type: ignore  # noqa: E402
from _ratchet_delta import box_name, describe, reading_is_news, since_last_reading  # type: ignore  # noqa: E402
from _runtime_bash import bash_cmd  # type: ignore  # noqa: E402
import _domain_leak_marker_census as marker_census  # noqa: E402

import yaml  # type: ignore  # noqa: E402

PROJECT_ROOT = _HERE.parent.parent
GATE = _HERE / "domain-leak-check.sh"
BASELINES_PATH = META_DIR / "audit-baselines.yaml"
KEY = "domain_leak_hostname_hits"
# MUST equal HOSTNAME_PATTERNS in domain-leak-check.sh. The gate prints the list it used and
# parse() refuses a mismatch, so a changed pattern set cannot be recorded under this key.
PATTERNS = ("cc-[0-9][0-9]", "zc-[0-9][0-9]")
# The directories the gate scans (its SCAN_DIRS), for the by-directory table only.
SCAN_DIRS = ("core/config", "core/scripts", ".claude/rules", ".claude/skills",
             "mind_api/src", "mind_api/tests")
GATE_TIMEOUT_S = 300
SCOPE = ("hit lines of the box-hostname patterns " + ", ".join(PATTERNS)
         + " (grep -w, basic regex) that domain-leak-check.sh --hostnames-only finds in the "
         "files the seed ships under " + ", ".join(SCAN_DIRS)
         + "; the gate's own exemptions apply (exemption marker, forged skill, test file, the "
         "gate itself); a line that matches both series counts once per series")

_HEADER = re.compile(r"^=== Term: '(?P<term>[^']*)' ===$")
_HIT = re.compile(r"^(?P<path>.+?):(?P<line>\d+):")
_MEASURED = re.compile(r"^MEASURED: hostname patterns only: (?P<patterns>.*)$")
_SHIPPED = re.compile(r"^SCOPE: the seed ships (?P<n>\d+) files")


class HostnameVoid(RuntimeError):
    """The gate gave no reading that means what this lane's key means, so a count is vacuous."""


def parse(stdout: str) -> dict:
    """Counts from the gate's `--hostnames-only --verbose` stdout, or HostnameVoid."""
    measured = None
    shipped = None
    clean = False
    term = None
    unparsed = 0
    hit_lines = 0
    files: set[str] = set()
    by_series: dict[str, int] = {}
    by_dir: dict[str, int] = {}
    for raw in stdout.splitlines():
        line = raw.rstrip("\r")
        header = _HEADER.match(line)
        if header:
            term = header.group("term")
            if term not in PATTERNS:
                raise HostnameVoid("a hit block names the term %r, which is not one of %s"
                                   % (term, ", ".join(PATTERNS)))
            continue
        if term is not None:
            if not line:
                term = None
                continue
            hit = _HIT.match(line)
            if hit is None:
                unparsed += 1
                continue
            path = hit.group("path").replace("\\", "/")
            hit_lines += 1
            files.add(path)
            series = term.split("-", 1)[0]
            by_series[series] = by_series.get(series, 0) + 1
            where = next((d for d in SCAN_DIRS if "/%s/" % d in path), "other")
            by_dir[where] = by_dir.get(where, 0) + 1
            continue
        m = _MEASURED.match(line)
        if m:
            measured = m.group("patterns").split()
            continue
        m = _SHIPPED.match(line)
        if m:
            shipped = int(m.group("n"))
            continue
        if line.startswith("CLEAN:"):
            clean = True
    if measured is None:
        raise HostnameVoid("the gate printed no MEASURED line, so it ignored --hostnames-only "
                           "and its count is not the hostname count")
    if tuple(measured) != PATTERNS:
        raise HostnameVoid("the gate measured %s but this key counts %s; a different pattern "
                           "set needs a new key" % (" ".join(measured), " ".join(PATTERNS)))
    if not shipped:
        raise HostnameVoid("the gate printed no SCOPE line with a shipped-file count, so it "
                           "scanned unscoped or the seed include-set was empty")
    if unparsed:
        raise HostnameVoid("%d line(s) inside a hit block do not have the path:line: shape"
                           % unparsed)
    return {
        "hit_lines": hit_lines,
        "files": len(files),
        "by_series": dict(sorted(by_series.items())),
        "by_dir": dict(sorted(by_dir.items(), key=lambda kv: (-kv[1], kv[0]))),
        "shipped_files": shipped,
        "clean": clean,
    }


def run_gate(root: Path = PROJECT_ROOT) -> tuple[int, str, str]:
    """(exit code, stdout, stderr) of the gate's measurement form."""
    try:
        done = subprocess.run(bash_cmd(GATE, "--hostnames-only", "--verbose"), cwd=str(root),
                              capture_output=True, timeout=GATE_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        raise HostnameVoid("cannot run the gate: %s" % exc) from exc
    return (done.returncode, done.stdout.decode("utf-8", "replace"),
            done.stderr.decode("utf-8", "replace"))


def provenance(root: Path = PROJECT_ROOT) -> dict:
    """The tree the gate read. `dirty` and `untracked` are why the seed include-set matters:
    it is a directory walk, so an untracked file under a scanned directory moves the count."""
    prov = marker_census.provenance(root)
    raw = marker_census._git(root, "ls-files", "--others", "--exclude-standard", "-z",
                             "--", *marker_census.SCOPE_ROOTS)
    prov["untracked"] = len(marker_census._names(raw))
    return prov


def measure(root: Path = PROJECT_ROOT) -> tuple[dict, dict]:
    """The counts and the tree they were read on. Raises HostnameVoid when the gate cannot be
    trusted for this run."""
    rc, out, err = run_gate(root)
    if rc not in (0, 1):
        raise HostnameVoid("the gate exited %d (%s)" % (rc, (err.strip() or out.strip())[-160:]))
    counts = parse(out)
    if rc == 0 and (counts["hit_lines"] or not counts["clean"]):
        raise HostnameVoid("the gate exited 0 but its output is not a clean report "
                           "(%d hit line(s), CLEAN line %s)"
                           % (counts["hit_lines"], "present" if counts["clean"] else "absent"))
    if rc == 1 and not counts["hit_lines"]:
        raise HostnameVoid("the gate reported leaks but its output holds no hit line this lane "
                           "can read")
    return counts, provenance(root)


def _series_text(by_series: dict) -> str:
    return ", ".join("%s %d" % (k, v) for k, v in by_series.items()) or "none"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--json", action="store_true", help="Emit JSON")
    args = ap.parse_args()

    now_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    try:
        counts, prov = measure()
    except HostnameVoid as e:
        try:
            existing = yaml.safe_load(BASELINES_PATH.read_text(encoding="utf-8")) or {}
        except Exception:  # noqa: BLE001
            existing = {}
        prior = (existing.get(KEY) or {}).get("baseline")
        message = (f"the gate gave no usable reading ({e}), so any count would be vacuous. "
                   f"Baseline left UNTOUCHED at {prior}.")
        result = {"verdict": "skipped", "baseline": prior, "current": None,
                  "message": message}
        print(json.dumps(result, indent=2) if args.json
              else f"[domain-leak-hostname-ratchet] SKIPPED: {message}")
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"ERROR: hostname measurement failed: {e}", file=sys.stderr)
        return 2

    current = int(counts["hit_lines"])
    breakdown = {
        "hit_lines": current,
        "files": counts["files"],
        "by_series": counts["by_series"],
        "by_dir": counts["by_dir"],
        "shipped_files": counts["shipped_files"],
        "head": prov["head"],
        "dirty": prov["dirty"],
        "untracked": prov["untracked"],
    }
    tree = (f"read at {prov['head'][:10]} with {prov['dirty']} modified and "
            f"{prov['untracked']} untracked file(s) in scope")
    captured: dict = {}

    def _modify(baselines):
        # Read the prior INSIDE the lock so the verdict and the committed write
        # see the same value. Sibling ratchets share this file ().
        if not isinstance(baselines, dict):
            baselines = {}
        entry = baselines.get(KEY) or {}
        prior_baseline = entry.get("baseline")

        if prior_baseline is None:
            verdict = "seeded"
            new_baseline = current
            message = (f"Seeded baseline at {current} hit line(s) in {counts['files']} "
                       f"file(s) (by series: {_series_text(counts['by_series'])}); {tree}.")
        elif current > prior_baseline:
            verdict = "regressed"
            new_baseline = prior_baseline  # never raise the baseline
            message = (f"WARN: box-hostname hit lines grew from {prior_baseline} to {current} "
                       f"(+{current - prior_baseline}). A rise is a new hostname in a rule, "
                       f"script, convention or config. See where with `bash core/scripts/"
                       f"domain-leak-check.sh --hostnames-only --verbose`. Do NOT hand-raise "
                       f"this baseline (guard-7161: the MIN merge reverts it and every peer "
                       f"then reads a false REGRESSED) -- genericize the new line, then "
                       f"re-run. This reading was {tree}.")
        elif current < prior_baseline:
            verdict = "ratcheted"
            new_baseline = current
            message = (f"OK: box-hostname hit lines shrank from {prior_baseline} to {current} "
                       f"(-{prior_baseline - current}). Baseline ratcheted down.")
        else:
            verdict = "stable"
            new_baseline = prior_baseline
            message = f"OK: box-hostname hit lines stable at baseline {current}."

        history = entry.get("history") or []
        # Read this box's previous reading BEFORE the new row is appended.
        host = box_name()
        captured["since"] = since_last_reading(history, current, host, now_iso)
        if (not reading_is_news(history, host, current, verdict, now_iso,
                                breakdown=breakdown)
                and new_baseline == prior_baseline):
            # Non-news reading, unmoved baseline: write NOTHING (). The
            # STABLE/REGRESSED line and the since-last-reading line still print.
            captured.update(verdict=verdict, new_baseline=new_baseline, message=message)
            return baselines
        history.append({
            "recorded_at": now_iso,
            "drift_total": current,
            "verdict": verdict,
            "hostname": host,
            "breakdown": breakdown,
        })
        history = history[-50:]
        baselines[KEY] = {
            "baseline": new_baseline,
            # WHICH POPULATION this number counts, so a future reader who
            # repoints the gate cannot silently make the history incomparable.
            "scope": SCOPE,
            "last_recorded": now_iso,
            "last_verdict": verdict,
            "history": history,
        }
        captured.update(verdict=verdict, new_baseline=new_baseline, message=message)
        return baselines

    try:
        # skip_if_unchanged: a non-news reading with an unmoved baseline returns the data
        # untouched and nothing is written — no rewrite, no snapshot, no changelog ().
        locked_modify_yaml(BASELINES_PATH, _modify, initial={}, skip_if_unchanged=True)
    except Exception as e:  # noqa: BLE001
        print(f"WARN: could not persist baseline to {BASELINES_PATH}: {e}",
              file=sys.stderr)
        # OVERWRITE, never setdefault: _modify populated `captured` before the
        # write, so reporting it now would claim a write that did not happen.
        computed = captured.get("verdict")
        captured["verdict"] = "error"
        captured["new_baseline"] = None
        captured["message"] = (
            f"baseline operation FAILED and nothing was persisted: {e}"
            + (f" (the computed verdict was '{computed}' -- it did NOT take "
               f"effect)" if computed else ""))

    result = {
        "verdict": captured["verdict"],
        "baseline": captured["new_baseline"],
        "current": breakdown,
        "message": captured["message"],
        "since_last_reading": captured.get("since"),
    }
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"[domain-leak-hostname-ratchet] {captured['verdict'].upper()}: "
              f"{captured['message']}")
        if captured.get("since"):
            print(f"[domain-leak-hostname-ratchet] since last reading: "
                  f"{describe(captured['since'])}")

    if (captured["verdict"] in ("regressed", "error")
            and os.environ.get("VERIFY_LEARNING_DRIFT_HARD_GATE") == "1"):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
