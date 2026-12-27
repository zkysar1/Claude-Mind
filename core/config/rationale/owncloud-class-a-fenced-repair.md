# Rationale — reconcile-owncloud-conflicts class (a): the fenced hand repair

Moved word for word from `.claude/skills/reconcile-owncloud-conflicts/SKILL.md`, section
"Class (a) — merge-registered path: the fenced repair" (LLM-reduction item 511), so a
load of the skill carries the helper call and what to do with its result, not the
procedure the helper already runs. `core/scripts/reconcile-tree-wedge.sh` runs it. Read
this file when the skill sends you here: the helper is missing or fails, exits 4 (a true
UNION or another hand decision) or exits 5 (the repair did not verify).

Still in the skill, and read with this file: the tells, the "Every route that runs the
union re-refuses" paragraph, "Cheapest first", and the
guard-5369 read-back rule ("Read back — but NEVER conclude the push failed from a
single negative read"), which a6(a) and the skeleton's last line below point to as
"guard-5369 below". Step 0, Step 4 and Error handling, named below, are the skill's
sections.

Do the repair in ONE process through `storage_backend.get_backend()`
— per-file `backend-cat.sh` subprocesses stalled for minutes on a backlog
(rb-9443) — and one file at a time. The one-command helper is `bash core/scripts/reconcile-tree-wedge.sh --path <node> [--apply]`
(dry-run by default; it refuses a true union, g-249-50); this section is the procedure it runs.

**a1 — a `---` on ONE side only (guard-4778 D, corrected 2026-11-22, rb-101850).** A
bare `---` line has no meaning to the handler: it never makes a side undecodable (the
handler refuses only on a UnicodeDecodeError or a section conflict), and a `---` that
both sides carry merges like any other line, so `grep -c '^---$'` above 2 proves
nothing. It matters only when your edit APPENDED it at the end of an existing section:
that section then differs between the sides, the same-heading divergence of a3. In
that case delete the appended line (a `## ` heading already separates the sections)
and the ORDINARY push lands: no fenced write at all.

**a2 — read the authoritative side and its ETag in ONE call.**
`store, etag = be._get_remote_raw(be._s3_key(<ABSOLUTE path>))` returns
`(plaintext bytes, quoted ETag)` from a single GET, bypasses the no-clobber guard,
and touches neither the local cache nor the fence. The fence of a5 is THIS etag,
not a later `be.stat()`: a stat taken after the diff fences a version you never
diffed, so a peer write landing between the two is overwritten with no 412. Assert
`md5(store) == etag.strip('"')`, which proves the read is the object and not a
mirror, and save `store` beside your work before any write. Read the local file
with a plain `open(path, "rb")`. Do NOT call `be.read_text`/`read_bytes` on the
path in this process: both go through `_refresh`, a both-diverged read adds the key
to the backend's `_diverged_keys`, and `_put` then sends even a fenced write down
the union lane; and `read_bytes(force_fresh=True)` serves the LOCAL bytes in
exactly that state (guard-6459 4).

**a3 — name the conflict, then pick the repair.** One call separates the causes of
a tree-node refusal (guard-6459):
`from _section_merge import merge_sections; merged, conflicts = merge_sections('', local_text, store_text)`.
`['<preamble>']` is front matter that differs (guard-4778 E; guard-5177: on 15 of
16 frozen nodes the store-only content was 100% front matter, ZERO body lines);
`[]` beside a live refusal means the handler would have merged these bytes, so check
that both sides decode as UTF-8 (its only other refusal) and that you diffed the bytes
the push merged (a2's store read, the local file as it is now; rb-101850); a heading
string is a BODY section that differs. The handler merges only purely additive divergence: a differing body
under a shared heading refuses, even a one-sided edit (guard-6585), and a row
appended under a node's last `## ` section can never pass the union, so there the
fenced put is the permanent write path (guard-6459 1). Then pick ONE:

- **ADOPT** when the mirror's md5 equals the ETag of a NONCURRENT version in
  `be._composite_object_versions(key)` (newest first, a dict per version with
  `etag`): the mirror is a pure stale pull, ZERO local authorship, and adopting is
  lossless. Archive the pre-refresh mirror (`archive-before-delete.md`),
  byte-install the store bytes over it, run ONE `owncloud-flush.sh`. No fenced put
  (rb-12984, where the owner rewrote lines in place so neither side is a prefix of
  the other).
- **ALREADY LANDED** when store == payload: success, nothing to push.
- **LOCAL-WINS** when difflib's opcodes of store lines against payload lines are
  all `insert`, or `replace`/`delete` of exactly the store lines this edit
  deliberately changes (the old `last_updated`/`source` lines): continue at a4. Run
  the which-side-is-stale check of Step 4 first (guard-4949).
- **UNION** when the store holds BODY lines the payload lacks: hand-union per
  Step 4's table, with the CURRENT store bytes from a2 as the base, never a
  session-old copy (rb-9284: archives drift, and the drift carried the newest
  content), and `cmp` first (guard-5186, below). Then push the union as the payload.
- **CARVE/ROLLUP** when the store holds sections the payload removed on purpose:
  the union is additive and cannot represent a delete, so every push re-adds them
  (guard-4778 C, rb-9432). PROVE each store-only section is preserved in its
  archive before the whole-object push.

**a4 — the abort predicate, over the EXACT payload bytes (guard-1074).** Encode the
safety argument as code that runs on the bytes you will pass to `mirror_put`, not
on an earlier copy and not as a judgement: the store bytes are the ones you diffed
(md5, size), every store-only line is on an explicit allowlist, and the added-line
count equals the count you meant to add. Any miss stops the push; re-run from a2.

**a5 — the fenced put.** `be.mirror_put(<ABSOLUTE path>, payload,
expected_version=etag, local_is_source=<payload is the local file's own bytes>)`,
the etag UNMODIFIED from a2 (quotes included). `expected_version` is not optional
on this class: without it `mirror_put` clears the fence, `_put` finds an existing
object with a registered handler, takes the merge branch, and refuses again
(guard-6459 3). With it the write is a direct If-Match PUT that bypasses the union.
**A normal return is NOT success here.** A lost fence (412) on a registered path
does not raise `ConflictError` the way it does on class (b): `_put` hands it to the
union lane, which refuses (`ConflictError`, `coordination merge REFUSED`), or
merges the peer's concurrent write into the result (normal return, store differs
from your payload), or finds the union adds nothing (normal return, nothing
written). The read-back of a6 decides, never the return value. A `ConflictError`
means re-read from a2; never retry the same bytes in a loop.

**a6 — verify four ways; the write echo proves nothing.** (a) Independent raw
read-back: `md5(be._get_remote_raw(key)[0])` equals the payload md5 (a direct GET;
the cached readers can lag, see guard-5369 below). (b)
`bash core/scripts/backend-cat.sh head <path> --exit-on-drift` returns rc 0 (3 =
drift, 4 = indeterminate). (c) `bash core/scripts/owncloud-flush.sh` exits 0 (a non-zero
exit code means the daemon was unreachable or the sweep reported errors) and its summary
line carries `conflicts=0` and `errors=0` (separate fields: `skipped_unchanged=` and
`pruned_agents=` sit between them) and the path is gone from
`mind_api/state/owncloud-conflict-streaks.json`; the put stamps the baseline itself
(rb-9432), and an older measurement needed `os.utime` on the local file before the
flush to clear a stuck entry (rb-9281). (d) On a tree node whose front matter you
touched, re-read it and assert YOUR text sits under YOUR key: the handler can swap
`source` and `prior_source_N` (guard-6230).

**The skeleton for a2–a6.** It is a DRY RUN until `APPLY=1`: run it as written
first, then put `APPLY=1` in front of `PYTHONPATH`. Set `ALLOWED_STORE_ONLY` (bytes
lines) and `EXPECT_ADDED` before it can pass; `None` fails on purpose. Verified live
2026-10-27 (alpha worker) on an in-sync tree node: the already-landed,
insert-only, changed-line and wrong-count scenarios each behave as annotated and
the store's ETag did not move. The `APPLY=1` write was not run there. Its call
shape is the one that repaired a merge-registered freeze in g-115-8757, g-115-151,
g-376-216 and g-353-03, landing first try in g-115-151 and g-353-03 (`WriteResult`
`fallback_used=False`, `retry_count=0` is recorded for g-353-03 and in guard-4778).
An earlier form of the call was verified live 2026-09-06 against
`core/scripts/storage_backend.py` + `owncloud_backend.py`.

```
Bash: cd <repo-root> && PYTHONPATH=core/scripts py -3 - <<'PY'
import difflib, hashlib, os, sys
import storage_backend as sb
from owncloud_backend import ConflictError            # NOT importable from storage_backend
P = "<ABSOLUTE path of the governed file>"            # _s3_key and mirror_put reject the virtual world/ form
md5 = lambda b: hashlib.md5(b).hexdigest()
be = sb.get_backend()                                 # the own-cloud backend; STORAGE_BACKEND=local has no mirror_put
key = be._s3_key(P)
store, etag = be._get_remote_raw(key)                 # a2: (plaintext bytes, quoted ETag) from ONE GET; (b"", None) = absent
assert etag, "absent on S3: not a freeze, an ordinary first push creates it"
assert md5(store) == etag.strip('"'), "read is not the single-part object: use _owncloud_codec.content_matches with be.stat(P).plain_md5"
open("<ABS-scratch>/store-side", "wb").write(store)    # keep the authoritative bytes before any write
local = open(P, "rb").read()                          # a plain read: never be.read_text/read_bytes here
payload = local                                       # or the hand-made union: open("<ABS-scratch>/union", "rb").read()
sl, pl = store.splitlines(True), payload.splitlines(True)
ops = [o for o in difflib.SequenceMatcher(None, sl, pl, autojunk=False).get_opcodes() if o[0] != "equal"]
if not ops:
    print("ALREADY LANDED: store == payload, nothing to push"); sys.exit(0)
ALLOWED_STORE_ONLY = set()                            # a4: bytes lines this edit deliberately replaces, e.g. {b"last_updated: 2026-10-20\n"}
EXPECT_ADDED = None                                   # a4: how many lines this edit adds; None fails on purpose
store_only = [l for t, i1, i2, j1, j2 in ops if t in ("delete", "replace") for l in sl[i1:i2]]
added = sum(j2 - j1 for t, i1, i2, j1, j2 in ops if t in ("insert", "replace"))
assert all(l in ALLOWED_STORE_ONLY for l in store_only), f"store holds lines this edit did not replace: {store_only[:3]}"
assert added == EXPECT_ADDED, f"adds {added} lines, expected {EXPECT_ADDED}"
if os.environ.get("APPLY") != "1":
    print("DRY RUN: predicate passed; rerun with APPLY=1 to write"); sys.exit(0)
try:                                                  # a5: expected_version is the etag of the bytes diffed above
    be.mirror_put(P, payload, expected_version=etag, local_is_source=(payload == local))
except ConflictError as e:
    sys.exit(f"fence lost or merge refused, nothing written: {e}")
back = be._get_remote_raw(key)[0]                     # a6(a): a normal return above is NOT success
print("MATCH" if md5(back) == md5(payload) else "MISMATCH: re-read once more before concluding (guard-5369)")
PY
```

Four things that are not on the `StorageBackend` Protocol, each of which bites
silently:

- `mirror_put` is **own-cloud-only** (`OwnCloudBackend`). Under a pinned
  `STORAGE_BACKEND=local` — which every suite run mandates (guard-955) — it raises
  `AttributeError`, which is not a sync failure and must not be read as one.
- `ConflictError` is **not importable from `storage_backend`** (`ImportError` at the
  import line); import it from `owncloud_backend`.
- The ETag, from `stat().version` or from `_get_remote_raw`, is the **quoted**
  token (`"30137d63…"`). Pass it through verbatim as `expected_version` —
  `mirror_put` fences on If-Match, which wants the quoted form (rb-12870). Compare
  it to an md5 only after `.strip('"')`, and only for a plain single-part object: on
  a gzip-encoded object the ETag digests the COMPRESSED bytes, so use
  `_owncloud_codec.content_matches(etag, st.plain_md5, md5)`, which prefers the
  writer-recorded `plain_md5`, falls back to the ETag==md5 rule, and returns False
  for any multipart (`<hex>-N`) ETag.
- `_s3_key` and `mirror_put` take the **ABSOLUTE** path: the virtual `world/...`
  form raises `ValueError: ... is not under any configured root` and writes nothing
  (rb-10220). `coordination_merge`, `_section_merge` and `owncloud_backend` live in
  `core/scripts`, not `mind_api/src`: set `PYTHONPATH=core/scripts`. (Three round
  trips were lost here before this was written down: `from _paths import
  world_path` — no such name — a guessed backend constructor, and
  `st.get("version")` — `FileStat` is an OBJECT, not a dict.)

**Before any hand-union, `cmp` the store side against your PRE-EDIT copy**
(guard-5186). The refusal text `declined to reconcile diverged content
(same-heading divergence)` describes the HANDLER POLICY, not observed state — it
fires on a ONE-SIDED change too. If the store side is byte-identical to your
pre-edit copy there is nothing to union, and the fenced put above is safe as-is.
