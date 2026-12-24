#!/usr/bin/env python3
"""By-set verification of one jsonl-hygiene --apply run, against pre-apply copies.

Promoted from the g-115-1651 occ-65→93 audit-reports kit (verify.py).

usage: py -3 store_hygiene_verify.py <sweep scratch dir>

Reads (all in the scratch dir): apply.json, copylist.tsv, pre-manifest.tsv, pre/<flat>, apply.log.
For every store the apply acted on it computes, from bytes on disk and not from the report:
  removed   = pre-apply copy minus live-after, as a multiset (walked from the end so a kept
              twin claims its copy first)
  front     = removed set is exactly the first N lines of the copy and the survivors are
              byte-identical and in order at the front of live-after (rotate / cap)
  missing   = removed lines absent from the archive sibling (rotate / compact) or from the
              helper's own pre-write snapshot (cap), byte for byte, as a multiset
  tail      = the archive's last N lines equal the removed slice, in order (rotate / compact)
  control   = the increase in `missing` when ONE line that occurs exactly once in both the
              removed slice and the archive is dropped from the stream and the detector re-runs
              (expected 1: proves the detector can see a loss)
  snap      = archive snapshot identity: snapshot_lines + dropped - archive_skipped == archive after
Compaction stores are also decomposed by id. Refused stores are checked by prefix sha256.
A store the sweep raised on is a failing row.
"""
import hashlib
import json
import sys
from collections import Counter, deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _history_store as hs  # noqa: E402
from _fileops import resolve_base_dir  # noqa: E402
from _paths import META_DIR, WORLD_DIR, agents_root  # noqa: E402

D = Path(sys.argv[1])


def norm(p):
    return str(p).replace("\\", "/")


# The folders the sweep itself resolves, wherever this box keeps them.
ROOTS = (("world", norm(WORLD_DIR) + "/"), ("meta", norm(META_DIR) + "/"), ("agents", norm(agents_root()) + "/"))


def rel_of(p):
    n = norm(p)
    for tier, root in ROOTS:
        if n.lower().startswith(root.lower()):
            return tier + "/" + n[len(root):]
    raise SystemExit("path outside world/meta/agents: " + n)


apply_doc = json.load(open(D / "apply.json", encoding="utf-8"))
for _r in apply_doc["reports"]:
    if _r.get("path"):
        _r["path"] = norm(_r["path"])
    if _r.get("archive"):
        _r["archive"] = norm(_r["archive"])
rows = {r["path"]: r for r in apply_doc["reports"]}
log = {}
for ln in open(D / "apply.log", encoding="utf-8"):
    k, _, v = ln.strip().partition(" ")
    log[k] = v
apply_start = log.get("apply_start", "unknown").split()[0]
since = apply_start.replace(":", "-")
print(f"apply window starts {apply_start} (manifest prefix {since})")

pre_manifest = {}
for ln in open(D / "pre-manifest.tsv", encoding="utf-8"):
    kind, flat, size, lines, sha, path = ln.rstrip("\n").split("\t")
    pre_manifest[path] = dict(kind=kind, flat=flat, size=int(size), lines=int(lines), sha=sha)


def read_lines(p):
    with open(p, "rb") as f:
        return f.readlines()


def removed_multiset(pre, post):
    pc = Counter(post)
    flags = [False] * len(pre)
    for i in range(len(pre) - 1, -1, -1):
        l = pre[i]
        if pc.get(l, 0) > 0:
            pc[l] -= 1
        else:
            flags[i] = True
    removed = [pre[i] for i, f in enumerate(flags) if f]
    leftover = sum(pc.values())
    return removed, flags, leftover


def scan_stream(lines_iter, removed_counter, n_tail, skip_line=None):
    need = Counter(removed_counter)
    hits = Counter()
    tail = deque(maxlen=n_tail) if n_tail else deque(maxlen=1)
    skipped = False
    n = 0
    for line in lines_iter:
        n += 1
        if n_tail:
            tail.append(line)
        if skip_line is not None and not skipped and line == skip_line:
            skipped = True
            continue
        if line in removed_counter:
            hits[line] += 1
            if need.get(line, 0) > 0:
                need[line] -= 1
    missing = sum(v for v in need.values() if v > 0)
    return missing, hits, list(tail), n


def file_iter(p):
    with open(p, "rb") as f:
        for line in f:
            yield line


def pick_control(removed_counter, hits):
    for line, c in removed_counter.items():
        if c == 1 and hits.get(line, 0) == 1:
            return line
    return None


def snapshots_in_window(abs_path):
    base = resolve_base_dir(abs_path)
    out = []
    for m in hs._list_manifest_files(base, abs_path):
        mm = hs._read_manifest(m)
        if (mm.get("timestamp") or "") >= since:
            out.append((m.name, mm))
    return out


def snap_bytes(abs_path, name, mm):
    base = resolve_base_dir(abs_path)
    try:
        b = hs.restore(abs_path, name, base)
    except Exception as ex:  # noqa: BLE001
        return None, f"restore failed: {type(ex).__name__}: {ex}"
    ok = hashlib.sha256(b).hexdigest() == mm.get("hash")
    return b, ("hash ok" if ok else "HASH MISMATCH")


results = []
print()
for path, r in rows.items():
    act = r.get("action")
    if act == "error":  # nothing bounded this store, so the verdict may not read PASS over it
        results.append(dict(store=rel_of(path), action=act, error=f"the sweep raised: {r.get('error')}"))
        continue
    if act not in ("rotated", "capped", "compacted"):
        continue
    meta = pre_manifest.get(path)
    rel = rel_of(path)
    out = dict(store=rel, action=act, mode=r.get("mode"), report_dropped=r.get("dropped"),
               report_kept=r.get("kept"), report_total=r.get("total"),
               live_dropped=r.get("live_dropped"), archive_skipped=r.get("archive_skipped"))
    if not meta:
        out["error"] = "no pre-apply copy"
        results.append(out)
        continue
    pre = read_lines(D / "pre" / meta["flat"])
    post = read_lines(path)
    removed, flags, leftover = removed_multiset(pre, post)
    if act == "compacted":
        post_ids = set()
        for l in post:
            try:
                post_ids.add(json.loads(l).get("id"))
            except Exception:  # noqa: BLE001
                pass
        removed = []
        for l in pre:
            try:
                i = json.loads(l).get("id")
            except Exception:  # noqa: BLE001
                i = None
            if i not in post_ids:
                removed.append(l)
    n = len(removed)
    out.update(pre=len(pre), pre_sha256=meta["sha"], live_after=len(post), removed=n,
               appended_or_edited_since_copy=leftover, copy_lines_recorded=meta["lines"])
    out["report_matches_copy"] = (r.get("total") is not None and r.get("total") >= len(pre))
    front = all(flags[:n]) and not any(flags[n:]) and pre[n:] == post[:len(pre) - n]
    out["front_slice_and_survivors_identical"] = bool(front)
    rc = Counter(removed)
    if act in ("rotated", "compacted"):
        arch = r.get("archive")
        out["archive"] = rel_of(arch) if arch else None
        missing, hits, tail, alines = scan_stream(file_iter(arch), rc, n)
        ctl_line = pick_control(rc, hits)
        if ctl_line is None:
            ctl = "n/a"
        else:
            m2, _, _, _ = scan_stream(file_iter(arch), rc, 0, skip_line=ctl_line)
            ctl = m2 - missing
        out.update(archive_after=alines, missing_from_archive=missing,
                   archive_tail_equals_removed=(tail == removed), control=ctl)
        snaps = snapshots_in_window(arch)
        if snaps:
            name, mm = snaps[-1]
            b, verdict = snap_bytes(arch, name, mm)
            if b is not None:
                snap_lines = b.count(b"\n") + (0 if b.endswith(b"\n") or not b else 1)
                expected = snap_lines + (r.get("dropped") or 0) - (r.get("archive_skipped") or 0)
                out["archive_snapshot"] = dict(manifest=name, snapshot_lines=snap_lines, expected=expected,
                                               after=alines,
                                               verdict=("OK" if expected == alines else "MISMATCH") + ", " + verdict,
                                               manifests_in_window=len(snaps))
            else:
                out["archive_snapshot"] = dict(manifest=name, verdict=verdict)
        else:
            out["archive_snapshot"] = dict(verdict="none in window (archive absent before, or snapshot-blacklisted)")
    else:  # capped
        snaps = snapshots_in_window(path)
        out["store_snapshots_in_window"] = len(snaps)
        if snaps:
            name, mm = snaps[-1]
            b, verdict = snap_bytes(path, name, mm)
            if b is not None:
                slines = b.splitlines(keepends=True)
                missing, hits, _, _ = scan_stream(iter(slines), rc, 0)
                ctl_line = pick_control(rc, hits)
                ctl = "n/a" if ctl_line is None else scan_stream(iter(slines), rc, 0, skip_line=ctl_line)[0] - missing
                pre_bytes = b"".join(pre)
                out["cap_snapshot"] = dict(manifest=name, lines=len(slines), bytes=len(b), verdict=verdict,
                                           missing_from_snapshot=missing, control=ctl,
                                           begins_with_copy=b.startswith(pre_bytes),
                                           appended_between_copy_and_write=len(slines) - len(pre))
            else:
                out["cap_snapshot"] = dict(manifest=name, verdict=verdict)
        else:
            out["cap_snapshot"] = dict(verdict="NO SNAPSHOT IN WINDOW")
        out["live_after_vs_kept"] = dict(report_kept=r.get("kept"), measured=len(post),
                                          delta=len(post) - (r.get("kept") or 0))
    if act == "compacted":
        def parse(lines):
            d, bad = {}, 0
            for l in lines:
                try:
                    o = json.loads(l)
                    d.setdefault(o.get("id"), []).append(l)
                except Exception:  # noqa: BLE001
                    bad += 1
            return d, bad
        pre_id, bad1 = parse(pre)
        post_id, bad2 = parse(post)
        dropped_ids = [i for i in pre_id if i not in post_id]
        modified = [i for i in pre_id if i in post_id and pre_id[i] != post_id[i]]
        tail_objs = []
        for l in tail:
            try:
                tail_objs.append(json.loads(l))
            except Exception:  # noqa: BLE001
                tail_objs.append({})
        tail_ids = [o.get("id") for o in tail_objs]
        out["by_id"] = dict(ids_pre=len(pre_id), ids_after=len(post_id), unparsable=bad1 + bad2,
                            dropped=len(dropped_ids), modified_in_place=len(modified),
                            archive_tail_ids_equal_dropped=(sorted(map(str, tail_ids)) == sorted(map(str, dropped_ids))),
                            dropped_still_live=[i for i in dropped_ids if i in post_id],
                            byte_identical_to_copy=sum(1 for i in dropped_ids if all(l in tail for l in pre_id[i])),
                            archived_statuses=dict(Counter(o.get("status") for o in tail_objs)),
                            dropped_ids=dropped_ids)
    results.append(out)

refused = []
for path, r in rows.items():
    if r.get("action") != "refused-no-recovery-layer":
        continue
    meta = pre_manifest[path]
    with open(path, "rb") as f:
        head = f.read(meta["size"])
    refused.append(dict(store=rel_of(path), pre_bytes=meta["size"], pre_lines=meta["lines"],
                        now_bytes=Path(path).stat().st_size,
                        prefix_unchanged=hashlib.sha256(head).hexdigest() == meta["sha"],
                        owner_goal=r.get("owner_goal")))

json.dump(dict(results=results, refused=refused), open(D / "verify.json", "w", encoding="utf-8"),
          indent=1, default=str)

# human table
print(f"{'store':58} {'pre':>8} {'after':>8} {'removed':>8} {'missing':>8} {'front':>5} {'tail':>5} {'ctl':>4}")
for o in results:
    if "error" in o:
        print(o["store"], o["error"])
        continue
    if o["action"] == "capped":
        cs = o["cap_snapshot"]
        print(f"{o['store']:58} {o['pre']:>8} {o['live_after']:>8} {o['removed']:>8} "
              f"{str(cs.get('missing_from_snapshot')):>8} "
              f"{'yes' if o['front_slice_and_survivors_identical'] else 'NO':>5} {'-':>5} "
              f"{str(cs.get('control')):>4}   snapshot: {cs.get('verdict')}; "
              f"begins_with_copy={cs.get('begins_with_copy')}; "
              f"appended_before_write={cs.get('appended_between_copy_and_write')}")
    else:
        front_s = "n/a" if o["action"] == "compacted" else ("yes" if o["front_slice_and_survivors_identical"] else "NO")
        print(f"{o['store']:58} {o['pre']:>8} {o['live_after']:>8} {o['removed']:>8} "
              f"{o['missing_from_archive']:>8} {front_s:>5} "
              f"{'yes' if o['archive_tail_equals_removed'] else 'NO':>5} {str(o['control']):>4}")
print()
print("archive snapshot identity (snapshot_lines + dropped - archive_skipped == archive after):")
for o in results:
    if "archive_snapshot" in o:
        s = o["archive_snapshot"]
        print(f"  {o['store']:58} {o['action']:9} dropped={o['report_dropped']:>6} "
              f"skipped={o['archive_skipped']} snap={s.get('snapshot_lines')} "
              f"expected={s.get('expected')} after={s.get('after')} -> {s.get('verdict')}")
print()
for o in results:
    if "by_id" in o:
        b = o["by_id"]
        print(f"by id {o['store']}: ids pre={b['ids_pre']} after={b['ids_after']} "
              f"unparsable={b['unparsable']} dropped={b['dropped']} "
              f"modified_in_place={b['modified_in_place']} "
              f"archive_tail_ids_equal_dropped={b['archive_tail_ids_equal_dropped']} "
              f"dropped_still_live={b['dropped_still_live']} "
              f"byte_identical_to_copy={b['byte_identical_to_copy']} of {b['dropped']} "
              f"statuses={b['archived_statuses']} ids={b['dropped_ids']}")
print()
print("appended or edited in place since the copy (live-after lines the copy did not claim):")
for o in results:
    if "error" not in o:
        print(f"  {o['store']:58} {o['appended_or_edited_since_copy']}")
print()
print("refused stores:")
for x in refused:
    print("  ", x)

# : a failing row is a non-zero exit, so the wrapper's SWEEP_VERIFY cannot read PASS over it.
failures = []
for o in results:
    if "error" in o:
        failures.append((o.get("store"), o["error"]))
        continue
    if o["action"] == "capped":
        cs = o["cap_snapshot"]
        if cs.get("missing_from_snapshot") or cs.get("control") != 1:
            failures.append((o["store"], "capped snapshot missing rows or control != 1"))
        continue
    if o["missing_from_archive"] or o["control"] != 1:
        failures.append((o["store"], "rows missing from the archive or control != 1"))
    elif o["action"] != "compacted" and not o["front_slice_and_survivors_identical"]:
        failures.append((o["store"], "front slice or survivors differ"))
    elif not o["archive_tail_equals_removed"]:
        failures.append((o["store"], "archive tail differs from the removed rows"))
for x in refused:
    if not x["prefix_unchanged"]:
        failures.append((x["store"], "refused store prefix changed"))
print()
print(f"VERIFY_FAILURES={len(failures)}")
print(f"VERIFY_REFUSED={len(refused)}")
for s, why in failures:
    print(f"  FAIL {s}: {why}")
sys.exit(1 if failures else 0)