#!/usr/bin/env python3
"""carrier-remote-split.py — does any box push its work to a remote the reducer never reads?

WHY THIS EXISTS (2026-12-12, bravo, owner-directed deep dive):
  A worker Body pushes its carrier ref (refs/workers/<agent>/<sid>) and every box
  pushes its host report (refs/hosts/<hostname>) to ITS OWN `origin`. The reducer
  consumes carriers from ITS `origin` (worker-ref-consume.sh fetches origin only).
  When one box's `origin` is a different store -- a mirror whose sync back to the
  primary covers branches and tags but not these namespaces -- every check on that
  box passes: the push succeeds, `git ls-remote origin` reads the ref back, and
  `worker_execute.py check-outputs --verify-delivery` says VERIFIED, because all
  three read the box's own origin. Nothing ever consumes the work, and the goals
  close completed on commits that never reach main.

  Measured that day: exactly one host's report existed on the secondary remote and
  not on the primary; 15 carriers held 115 commits that were on no primary ref and
  not on main; 26 goals had closed completed on them over two weeks. No existing
  check compared the two remotes: commit-reachability.py, worker-ref-consume.sh and
  the landing sweep all read the primary only, so the commits were not even
  objects where they looked.

WHAT IT READS: `git ls-remote` of the primary remote and of every other configured
remote (names and tips only; nothing local changes), then reports:
  hosts    -- refs/hosts/* on a secondary remote and absent from the primary. Each
              is a box whose pushes reach the secondary only.
  carriers -- refs/workers/* on a secondary remote and absent from the primary. A
              secondary-only carrier whose tip is already on the primary's branch is
              an expected leftover (a mirror that never propagates deletions keeps
              retired refs). One whose tip is NOT is work the reducer cannot see.
              Telling the two apart needs the tip objects: --fetch-dir <dir> fetches
              them into a scratch bare repo there (objects borrowed from this repo
              through alternates), never into this repo.
  same ref, newer tip -- a ref on BOTH remotes whose secondary tip differs. A host
              report is one ref per box, rewritten on every push, so a box that
              pushed to the primary before its origin moved to the mirror leaves a
              frozen copy on the primary and every later push lands on the mirror
              only; a carrier whose sid the primary already held does the same.
              With --fetch-dir, a secondary tip that is not an ancestor of the
              primary's tip for that ref (nor, for a carrier, on the primary's
              branch) is a split. Without it they are counted, unclassified
              (research desk, 2026-12-12).

EXIT: 0 no split | 1 split (a secondary-only host report, or with --fetch-dir an
unmerged secondary-only carrier) | 2 usage | 3 a read failed, or there is no
secondary remote to compare. A read it could not make is never reported as clean:
a box with one remote cannot see the split at all (guard-6047).

Remote URLs are never printed: a URL can carry an account or repository name.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

HOSTS = "refs/hosts/"
WORKERS = "refs/workers/"
_URLISH = re.compile(r"\S+://\S+|\S+@\S+:\S+|'[^']*'")  # git quotes the repo it names


def _git(repo, *args, timeout=120):
    try:
        p = subprocess.run(["git", "-C", str(repo), *args],
                           capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return 99, "", type(exc).__name__
    return p.returncode, p.stdout, p.stderr


def _scrub(text):
    """Last stderr line with anything URL-shaped replaced, for error reports."""
    lines = [l for l in (text or "").strip().splitlines() if l.strip()]
    return _URLISH.sub("<url>", lines[-1])[:200] if lines else ""


def ls_remote(repo, remote, prefix):
    """{ref: sha} under prefix on remote, or None when the read failed."""
    rc, out, err = _git(repo, "ls-remote", remote, prefix + "*")
    if rc != 0:
        return None, f"ls-remote {remote} {prefix}* failed (rc {rc}): {_scrub(err)}"
    refs = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].startswith(prefix):
            refs[parts[1]] = parts[0]
    return refs, ""


def _scratch(repo, fetch_dir):
    """A bare repo at fetch_dir borrowing this repo's objects. Returns its path."""
    d = Path(fetch_dir)
    if not (d / "HEAD").exists():
        rc, _, err = _git(".", "init", "-q", "--bare", str(d))
        if rc != 0:
            raise RuntimeError(f"cannot create scratch repo: {_scrub(err)}")
    rc, objs, _ = _git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if rc == 0 and objs.strip():
        (d / "objects" / "info").mkdir(parents=True, exist_ok=True)
        (d / "objects" / "info" / "alternates").write_text(
            str(Path(objs.strip()) / "objects") + "\n")
    return d


def _urls(repo, primary, secondary):
    urls = {}
    for r in (primary, secondary):
        rc, url, err = _git(repo, "remote", "get-url", r)
        if rc != 0:
            raise RuntimeError(f"remote {r} has no URL: {_scrub(err)}")
        urls[r] = url.strip()
    return urls


def _fetch_prefix(d, url, prefix, dest, what):
    # Glob refspec on purpose, as below: naming one dropped ref makes the fetch fatal.
    rc, _, err = _git(d, "fetch", "-q", url, f"+{prefix}*:{dest}*", timeout=600)
    if rc != 0:
        raise RuntimeError(f"fetch of {what} failed: {_scrub(err)}")


def classify_hosts(repo, fetch_dir, primary, secondary, shared):
    """Host refs on both remotes at different tips: {ref: (secondary tip, primary tip)}.
    Return the names whose secondary tip is NOT an ancestor of the primary's tip: the
    box's newer reports reach the secondary only."""
    d = _scratch(repo, fetch_dir)
    urls = _urls(repo, primary, secondary)
    _fetch_prefix(d, urls[secondary], HOSTS, f"refs/split/{secondary}/hosts/", f"{secondary} host reports")
    _fetch_prefix(d, urls[primary], HOSTS, "refs/split/primary/hosts/", f"{primary} host reports")
    return sorted(ref[len(HOSTS):] for ref, (sec, pri) in shared.items()
                  if _git(d, "merge-base", "--is-ancestor", sec, pri)[0] != 0)


def classify_carriers(repo, fetch_dir, primary, secondary, branch, refs, pri_tips=None):
    """Fetch the secondary's carriers and the primary's branch into the scratch
    repo; return ([unmerged rows], merged_count) for the given refs. pri_tips holds the
    primary's own tip for a ref it also holds: a secondary tip on that tip is not a split."""
    d = _scratch(repo, fetch_dir)
    pri_tips = pri_tips or {}
    urls = _urls(repo, primary, secondary)
    # Glob refspecs on purpose: naming one ref the remote has since dropped makes
    # the whole fetch fatal and updates nothing.
    rc, _, err = _git(d, "fetch", "-q", urls[secondary],
                      f"+{WORKERS}*:refs/split/{secondary}/workers/*", timeout=600)
    if rc != 0:
        raise RuntimeError(f"fetch of {secondary} carriers failed: {_scrub(err)}")
    rc, _, err = _git(d, "fetch", "-q", urls[primary],
                      f"+refs/heads/{branch}:refs/split/primary/{branch}", timeout=600)
    if rc != 0:
        raise RuntimeError(f"fetch of {primary} {branch} failed: {_scrub(err)}")
    if pri_tips:
        _fetch_prefix(d, urls[primary], WORKERS, "refs/split/primary/workers/", f"{primary} carriers")
    base = f"refs/split/primary/{branch}"
    unmerged, merged = [], 0
    for ref in sorted(refs):
        tip = refs[ref]
        if _git(d, "merge-base", "--is-ancestor", tip, base)[0] == 0 or (
                ref in pri_tips and _git(d, "merge-base", "--is-ancestor", tip, pri_tips[ref])[0] == 0):
            merged += 1
            continue
        rc, cnt, _ = _git(d, "rev-list", "--no-merges", "--count", tip, "^" + base)
        rc2, when, _ = _git(d, "log", "-1", "--format=%cI", tip)
        unmerged.append({"ref": ref[len(WORKERS):], "tip": tip[:12],
                         "commits_not_on_branch": int(cnt.strip()) if rc == 0 else None,
                         "tip_date": when.strip()[:16] if rc2 == 0 else None})
    return unmerged, merged


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[2]))
    ap.add_argument("--primary", default="origin",
                    help="the remote the reducer consumes carriers from (default origin)")
    ap.add_argument("--remote", action="append", default=None,
                    help="a secondary remote to compare (repeatable; default every other remote)")
    ap.add_argument("--branch", default="main", help="the primary's integration branch")
    ap.add_argument("--fetch-dir", default=None,
                    help="scratch bare repo for classifying secondary-only carriers")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    rc, out, err = _git(a.repo, "remote")
    if rc != 0:
        print(f"carrier-remote-split: not a git repo or git unavailable: {_scrub(err)}",
              file=sys.stderr)
        return 3
    remotes = out.split()
    if a.primary not in remotes:
        print(f"carrier-remote-split: no remote named {a.primary}", file=sys.stderr)
        return 2
    secondaries = a.remote or [r for r in remotes if r != a.primary]
    unknown = [r for r in secondaries if r not in remotes or r == a.primary]
    if unknown:
        print(f"carrier-remote-split: not a secondary remote here: {', '.join(unknown)}",
              file=sys.stderr)
        return 2

    report = {"primary": a.primary, "secondaries": {}, "errors": []}
    if not secondaries:
        report["errors"].append(f"no secondary remote beside {a.primary}: nothing to "
                                f"compare, so this run is no reading")
    pri = {}
    for prefix in (HOSTS, WORKERS):
        refs, e = ls_remote(a.repo, a.primary, prefix)
        if refs is None:
            report["errors"].append(e)
        pri[prefix] = refs or {}
    split = False
    for sec in secondaries:
        row = {}
        for prefix, key in ((HOSTS, "hosts"), (WORKERS, "carriers")):
            refs, e = ls_remote(a.repo, sec, prefix)
            if refs is None:
                report["errors"].append(e)
                continue
            only = {r: s for r, s in refs.items() if r not in pri[prefix]}
            # the same ref on both remotes at another tip: the primary may hold a frozen copy
            moved = {r: (s, pri[prefix][r]) for r, s in refs.items()
                     if r in pri[prefix] and pri[prefix][r] != s}
            row[key + "_total"] = len(refs)
            row[key + "_tip_differs"] = len(moved)
            if key == "hosts":
                row["hosts_only_here"] = sorted(r[len(HOSTS):] for r in only)
                split = split or bool(only)
                if moved and a.fetch_dir:
                    try:
                        ahead = classify_hosts(a.repo, a.fetch_dir, a.primary, sec, moved)
                    except RuntimeError as exc:
                        report["errors"].append(str(exc))
                        continue
                    row["hosts_ahead_here"] = ahead
                    split = split or bool(ahead)
            else:
                row["carriers_only_here"] = len(only)
                if (only or moved) and a.fetch_dir:
                    try:
                        unmerged, merged = classify_carriers(
                            a.repo, a.fetch_dir, a.primary, sec, a.branch,
                            {**only, **{r: t[0] for r, t in moved.items()}},
                            {r: t[1] for r, t in moved.items()})
                    except RuntimeError as exc:
                        report["errors"].append(str(exc))
                        continue
                    row["carriers_only_here_merged"] = merged
                    row["carriers_only_here_unmerged"] = unmerged
                    split = split or bool(unmerged)
        report["secondaries"][sec] = row

    # verdict + summary: the detection-monitor runner reads these (json_key verdict,
    # summary_keys summary); carrier names are shortened to agent/<8 chars of sid>.
    report["verdict"] = "NO_SIGNAL" if report["errors"] else ("ALERT" if split else "PASS")
    summary = []
    for sec, row in report["secondaries"].items():
        if row.get("hosts_only_here"):
            summary.append(f"{len(row['hosts_only_here'])} host(s) push to {sec}, not "
                           f"{a.primary}: {', '.join(row['hosts_only_here'])}")
        if row.get("hosts_ahead_here"):
            summary.append(f"{len(row['hosts_ahead_here'])} host(s) report newer on {sec} than on "
                           f"{a.primary}: {', '.join(row['hosts_ahead_here'])}")
        um = row.get("carriers_only_here_unmerged") or []
        if um:
            short = sorted({u["ref"].split("/", 1)[0] + "/" + u["ref"].split("/", 1)[-1][:8]
                            for u in um})
            summary.append(f"{len(um)} carrier(s) only on {sec} and not on {a.primary}/"
                           f"{a.branch}: {', '.join(short)}")
    report["summary"] = summary + [f"read failed: {e}" for e in report["errors"]]

    if a.json:
        print(json.dumps(report, indent=2))
    else:
        for sec, row in report["secondaries"].items():
            hosts = row.get("hosts_only_here", [])
            print(f"{sec}: host reports {row.get('hosts_total', '?')}, on {sec} only: "
                  f"{len(hosts)}{' -> ' + ', '.join(hosts) if hosts else ''}")
            for h in hosts:
                print(f"  SPLIT: {h} pushes to {sec}, not {a.primary}: its carriers never "
                      f"reach a reducer that reads {a.primary}")
            for h in row.get("hosts_ahead_here", []):
                print(f"  SPLIT: {h}'s report on {sec} is newer than the copy on {a.primary}: "
                      f"it now pushes to {sec}, not {a.primary}")
            if row.get("hosts_tip_differs") and "hosts_ahead_here" not in row:
                print(f"{sec}: host reports on both remotes at another tip: "
                      f"{row['hosts_tip_differs']} (unclassified: re-run with --fetch-dir)")
            n = row.get("carriers_only_here")
            if n is None:
                continue
            m = row.get("carriers_tip_differs") or 0
            line = f"{sec}: carrier refs {row.get('carriers_total', '?')}, on {sec} only: {n}"
            if m:
                line += f", on both at another tip: {m}"
            if "carriers_only_here_unmerged" in row:
                um = row["carriers_only_here_unmerged"]
                line += (f" ({row['carriers_only_here_merged']} already on {a.primary}/"
                         f"{a.branch}, {len(um)} NOT)")
                print(line)
                for u in um:
                    print(f"  UNMERGED: {u['ref']} tip {u['tip']} ({u['tip_date']}): "
                          f"{u['commits_not_on_branch']} commit(s) not on {a.primary}/{a.branch}")
            else:
                print(line + (" (unclassified: re-run with --fetch-dir to split merged "
                              "leftovers from unmerged work)" if n or m else ""))
        for e in report["errors"]:
            print(f"READ FAILED: {e}", file=sys.stderr)
    if report["errors"]:
        return 3
    return 1 if split else 0


if __name__ == "__main__":
    sys.exit(main())
