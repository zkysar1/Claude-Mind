#!/usr/bin/env python3
"""wm_mirror_adopt: CW1a-adopt as one script ().

/start CW1a force-freshes the agent-wide working-memory mirror before a
cross-box worker forks it. Under own-cloud that pull is conflict-guarded: a
mirror that differs from its manifest baseline is skipped as local_ahead (exit
0, pulled=0), and CW1a folds that into CW1A_FRESH_RC=3. Until this script the
model carried out the adopt procedure of core/config/conventions/working-memory.md
by hand, and every grant-029 worker restart on 2026-10-30 stopped there.

One call classifies and, only when the evidence allows, repairs:

  classify  the local md5, the manifest baseline md5 and the store object
  HALT      unless the mirror is THREE-WAY (local != baseline AND store !=
            baseline) or provably a stale copy of a RETAINED store version
            (rb-100146: the local md5 equals the ETag of a non-latest version),
            or it differs from a store that still holds the baseline ONLY in its
            top-level session_start line (g-375-248: a worker /start's stamp)
  archive   copy the mirror to agents/<agent>/temp/wm-pre-adopt-<date>-<host>/,
            RECEIPT.md written FIRST (the sentinel temp-drain-purge honours),
            then read the copy back: md5 and size
  adopt     owncloud-pull.sh --only working-memory.yaml --adopt-store
  verify    re-read: the store equals local AND the baseline equals local

Exit codes: 0 adopted and verified, or already in sync (continue to CW1b);
2 usage; 3 HALT, nothing changed (the reason token says why); 4 a step failed
after the decision (the output names the archive, when one was made).
--check classifies and stops: it writes nothing.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from _runtime_bash import bash_cmd

SCRIPT_DIR = Path(__file__).resolve().parent
WM_NAME = "working-memory.yaml"
# CW-pre deletes these on a worker join. While either is present the local WM is
# the reducer's own file, not a mirror, and adopting the store would discard it.
REDUCER_FILES = ("running-session-id", "runner-token")
RC_OK, RC_USAGE, RC_HALT, RC_ERROR = 0, 2, 3, 4
PFX = "wm-mirror-adopt: "

HINTS = {
    "local-backend": "STORAGE_BACKEND is local: the file IS the store, so nothing can be adopted.",
    "reducer-files-present": "running-session-id or runner-token exists here, so the local working "
                             "memory is the reducer's own file, not a mirror. A worker join deletes "
                             "both first (CW-pre); the adopt refuses to discard a reducer's WM.",
    "no-local-mirror": "there is no local mirror file; the ordinary pull creates it.",
    "store-absent": "the store has no working-memory.yaml, so there is nothing to adopt.",
    "store-compare-indeterminate": "the store object cannot be compared by md5 (multipart ETag, or "
                                   "encoded with no recorded plaintext md5): the shape is unproven.",
    "no-baseline-entry": "the sync manifest has no baseline for the mirror: the shape is unproven.",
    "stale-pull": "local equals the baseline: the store moved on and nothing local is unpushed. "
                  "An ordinary pull refreshes it; re-run the CW1a pull.",
    "local-ahead": "the store still holds the baseline and local differs from it in more than "
                   "the top-level session_start line (or the store copy could not be read to "
                   "prove otherwise): the mirror carries writes that have not landed, and "
                   "adopting would destroy them. Do NOT adopt.",
    "unreadable": "a fact could not be read, so the shape is unproven.",
}


@dataclass
class Reading:
    backend: str = "own-cloud"
    reducer_files: tuple = ()
    error: str = ""                    # a fact could not be read: HALT, never a guess
    local_md5: str | None = None
    local_size: int | None = None
    baseline_md5: str | None = None
    store_exists: bool = False
    store_version: str | None = None
    store_size: int | None = None
    store_eq_local: bool | None = None       # None = cannot compare
    store_eq_baseline: bool | None = None
    retained: str = "skipped"          # nonlatest | latest | none | unavailable | skipped
    retained_note: str = ""
    stamp_only: bool | None = None     # None = not checked, or not provable
    stamp_note: str = ""


@dataclass
class Decision:
    action: str                        # ADOPT | IN-SYNC | HALT
    reason: str                        # for ADOPT: the proof tier


class ArchiveError(OSError):
    pass


def decide(r: Reading) -> Decision:
    """Classify a reading. The order is the safety argument: every branch that
    could discard unpushed local writes HALTs before the ADOPT branch is reached."""
    if r.backend == "local":
        return Decision("HALT", "local-backend")
    if r.reducer_files:
        return Decision("HALT", "reducer-files-present")
    if r.error:
        return Decision("HALT", "unreadable")
    if r.local_md5 is None:
        return Decision("HALT", "no-local-mirror")
    if not r.store_exists:
        return Decision("HALT", "store-absent")
    if r.store_eq_local is None:
        return Decision("HALT", "store-compare-indeterminate")
    if r.store_eq_local:
        return Decision("IN-SYNC", "local-equals-store")
    if r.baseline_md5 is None:
        return Decision("HALT", "no-baseline-entry")
    if r.local_md5 == r.baseline_md5:
        return Decision("HALT", "stale-pull")
    if r.retained == "latest":
        return Decision("IN-SYNC", "local-equals-latest-version")
    if r.store_eq_baseline is None:
        return Decision("HALT", "store-compare-indeterminate")
    proven = r.retained == "nonlatest"
    if r.store_eq_baseline and not proven:
        # : the one local write the adopt may discard. A worker's /start can stamp
        # session_start into the agent-wide mirror before its join. The field is the
        # reducer's (body-merge REDUCER_WINS_KEYS), and the adopt leaves the mirror as a
        # join without that stamp finds it. Every other differing byte still HALTs.
        if r.stamp_only:
            return Decision("ADOPT", "session-start-only")
        return Decision("HALT", "local-ahead")
    return Decision("ADOPT", "retained-version" if proven else "three-way")


def describe(r: Reading) -> list:
    return [
        f"backend={r.backend} reducer_files={','.join(r.reducer_files) or 'none'}"
        + (f" error={r.error}" if r.error else ""),
        f"local md5={r.local_md5} size={r.local_size}",
        f"baseline md5={r.baseline_md5}",
        f"store exists={r.store_exists} version={r.store_version} size={r.store_size} "
        f"eq_local={r.store_eq_local} eq_baseline={r.store_eq_baseline}",
        f"retained={r.retained}" + (f" ({r.retained_note})" if r.retained_note else ""),
    ] + ([f"stamp_only={r.stamp_only} ({r.stamp_note})"] if r.stamp_note else [])


# : a top-level session_start line whose value is a one-line scalar that opens nothing
# a following line could continue (no open quote, flow collection, block scalar, anchor, alias
# or tag). A nested session_start, a longer key, a line that merely mentions it, or an empty
# value is not a stamp line, so a difference there still counts.
STAMP_LINE = re.compile(
    rb"session_start:[ \t]+(?:null|~|'[^'\r\n]*'|\"[^\"\\\r\n]*\"|[0-9][0-9A-Za-z:.+\- ]*)[ \t]*\r?\n?")


def differs_only_in_stamp(local: bytes, store: bytes) -> bool:
    """True when the two differ, have the same number of lines, and every line that
    differs is a stamp line on both sides (g-375-248)."""
    a, b = local.splitlines(keepends=True), store.splitlines(keepends=True)
    return local != store and len(a) == len(b) and all(
        x == y or bool(STAMP_LINE.fullmatch(x) and STAMP_LINE.fullmatch(y)) for x, y in zip(a, b))


def _md5_file(p: Path) -> str:
    return hashlib.md5(p.read_bytes()).hexdigest()


def archive_local(local: Path, temp_dir: Path, r: Reading, d: Decision, *,
                  now: str, host: str, agent: str) -> Path:
    """Copy, never move (archive-before-delete.md). RECEIPT.md goes in FIRST: it is
    the sentinel temp-drain-purge honours, so the directory survives the 120-minute
    purge. The copy must read back equal in md5 AND size to the bytes that were
    classified, which also catches an edit landing between classify and archive."""
    temp_dir.mkdir(parents=True, exist_ok=True)
    base = f"wm-pre-adopt-{now[:10]}-{host}"
    dest, n = temp_dir / base, 1
    while dest.exists():                       # never clobber an earlier archive
        n += 1
        dest = temp_dir / f"{base}-{n}"
    dest.mkdir()
    receipt = dest / "RECEIPT.md"
    receipt.write_text(
        "# Working-memory mirror pre-adopt archive (wm-mirror-adopt, g-375-226)\n\n"
        f"- when: {now}Z  host: {host}  agent: {agent}\n"
        f"- original: agents/{agent}/session/{WM_NAME}\n"
        f"- local md5: {r.local_md5}  size: {r.local_size}\n"
        f"- manifest baseline md5: {r.baseline_md5}\n"
        f"- store version: {r.store_version}  size: {r.store_size}\n"
        f"- classification: {d.reason}"
        + (f" ({r.retained_note})" if r.retained == "nonlatest" else "") + "\n\n"
        "## Restore\n\n"
        f"The copy below is the mirror exactly as it was. To read it against the store:\n"
        f"`bash core/scripts/backend-cat.sh cat agents/{agent}/session/{WM_NAME} | diff - {WM_NAME}`.\n"
        f"Never restore it into agents/{agent}/session/ while a reducer is live: that file is a\n"
        "mirror of the reducer's store copy, and a restored copy is exactly the stale state this\n"
        "adopt removed. Recover individual entries from it by hand, through wm-*.sh.\n\n"
        "## Outcome\n\n(archive written; the adopt had not run when this was saved)\n",
        encoding="utf-8")
    copy = dest / WM_NAME
    shutil.copy2(local, copy)
    if _md5_file(copy) != r.local_md5 or copy.stat().st_size != r.local_size:
        raise ArchiveError(f"archive copy {copy} does not read back as the classified "
                           f"bytes (md5 {r.local_md5}, size {r.local_size}); the mirror "
                           "changed since it was classified, or the copy failed")
    return dest


def _append_outcome(archive: Path, text: str) -> None:
    try:
        with open(archive / "RECEIPT.md", "a", encoding="utf-8") as fh:
            fh.write(f"\n- {text}\n")
    except OSError:
        pass                                    # the output already carries it


def verified(r2: Reading) -> tuple:
    """The independent read-back: the store equals local AND the baseline equals
    local. The pull's own summary is not consulted."""
    if r2.error:
        return False, f"unreadable after the adopt: {r2.error}"
    if r2.local_md5 is None:
        return False, "no local mirror after the adopt"
    if r2.store_eq_local is not True:
        return False, "local still differs from the store"
    if r2.baseline_md5 != r2.local_md5:
        return False, "the baseline does not equal local"
    return True, "AGREE"


def run(gw, *, check_only: bool = False, out=print) -> int:
    r = gw.read()
    d = decide(r)
    for line in describe(r):
        out(PFX + line)
    out(f"{PFX}DECISION={d.action} reason={d.reason}")
    if d.action == "HALT":
        out(f"{PFX}RESULT=HALT reason={d.reason}")
        out(f"{PFX}next: {HINTS[d.reason]}")
        return RC_HALT
    if d.action == "IN-SYNC":
        out(f"{PFX}RESULT=IN-SYNC reason={d.reason}")
        return RC_OK
    if check_only:
        out(f"{PFX}RESULT=WOULD-ADOPT reason={d.reason}")
        return RC_OK
    try:
        arch = archive_local(gw.local_path, gw.temp_dir, r, d,
                             now=gw.now(), host=gw.host(), agent=gw.agent)
    except OSError as e:
        out(f"{PFX}RESULT=FAILED step=archive nothing adopted: {e}")
        return RC_ERROR
    out(f"{PFX}archive={arch} (copy read back: md5 and size equal)")
    rc, text = gw.adopt()
    out(f"{PFX}pull rc={rc}" + (f" | {text.splitlines()[-1]}" if text else ""))
    if rc != 0:
        msg = f"step=pull rc={rc}; the mirror and baseline are in an unknown state, run --check"
        _append_outcome(arch, f"FAILED: {msg}")
        out(f"{PFX}RESULT=FAILED {msg} archive={arch}")
        return RC_ERROR
    ok, why = verified(gw.read())
    if not ok:
        _append_outcome(arch, f"FAILED verification: {why}")
        out(f"{PFX}RESULT=FAILED step=verify {why} archive={arch}")
        return RC_ERROR
    _append_outcome(arch, f"ADOPTED {gw.now()}Z: local equals the store, baseline {why}")
    out(f"{PFX}RESULT=ADOPTED reason={d.reason} baseline={why} archive={arch}")
    return RC_OK


class RealGateway:
    """Every read and write the script makes against the box. Tests replace it."""

    def __init__(self, agent: str, be=None):
        from _paths import agent_dir, agent_state_dir
        self.agent = agent
        self.state_dir = agent_state_dir(agent)
        self.local_path = self.state_dir / WM_NAME
        self.temp_dir = agent_dir(agent) / "temp"
        if be is None:
            from storage_backend import get_backend
            be = get_backend()
        self.be = be

    def now(self) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())

    def host(self) -> str:
        return socket.gethostname()

    def read(self) -> Reading:
        be = self.be
        r = Reading(backend=getattr(be, "name", "?"),
                    reducer_files=tuple(n for n in REDUCER_FILES
                                        if (self.state_dir / n).exists()))
        if r.backend == "local":
            return r
        try:
            import owncloud_sync as o
            try:
                data = self.local_path.read_bytes()
                r.local_md5, r.local_size = hashlib.md5(data).hexdigest(), len(data)
            except FileNotFoundError:
                pass
            rel = be._rel(self.local_path)
            r.baseline_md5 = o._manifest_entry(o._load_manifest_strict().get(rel))[1] or None
            st = be.stat(self.local_path)
            if st is not None:
                r.store_exists = True
                r.store_version, r.store_size = str(st.version).strip('"'), st.size
                if r.local_md5:
                    r.store_eq_local = self._compare(o, st, rel, r.local_md5)
                if r.baseline_md5:
                    r.store_eq_baseline = self._compare(o, st, rel, r.baseline_md5)
            if (r.local_md5 and r.baseline_md5 and r.store_eq_local is False
                    and r.local_md5 != r.baseline_md5):
                r.retained, r.retained_note = self._retained(o, r.local_md5)
                if r.store_eq_baseline and r.retained not in ("nonlatest", "latest"):
                    r.stamp_only, r.stamp_note = self._stamp_only(r, data)
        except Exception as e:  # noqa: BLE001 - an unreadable fact HALTs, it is never guessed
            r.error = f"{type(e).__name__}: {e}"[:200]
        return r

    def _compare(self, o, st, rel: str, md5: str):
        """True/False, or None when no md5 compare exists. Same branches, same
        order as backend-cat.sh head, which prints this verdict for operators."""
        if getattr(st, "plain_md5", None):
            return o._content_matches(st, md5)
        if "-" in str(st.version or "").strip('"'):
            return None                                      # multipart ETag
        try:
            from _owncloud_codec import should_encode
            if should_encode(rel, getattr(self.be, "env_id", None)):
                return None                                  # encoded, no plaintext md5
        except Exception:  # noqa: BLE001 - backend-cat.sh reads the same predicate fail-open
            pass
        return o._content_matches(st, md5)

    def _retained(self, o, local_md5: str) -> tuple:
        """Does the store still retain a version whose ETag is the local md5? The
        listing proves it without reading an old version, which agent boxes are
        often denied (guard-2464). Same proof as owncloud_sync._version_identity_adopt."""
        be = self.be
        lister = getattr(be, "_composite_object_versions", None)
        if lister is None or not hasattr(be, "_s3_key"):
            return "unavailable", "backend has no version listing"
        try:
            chain = lister(be._s3_key(self.local_path))
        except Exception as e:  # noqa: BLE001 - a denied listing proves nothing
            return "unavailable", f"{type(e).__name__}: {e}"[:160]
        if not chain:
            return "unavailable", "the store lists no versions"
        if next((v for v in chain if v["is_latest"]), chain[0])["marker"]:
            return "unavailable", "the latest entry is a delete marker"
        hit = next((v for v in chain
                    if not v["marker"] and o._etag_matches(v["etag"], local_md5)), None)
        if hit is None:
            return "none", f"{len(chain)} versions listed"
        at = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(hit["last_modified"]))
        note = f"matches version {hit['version_id']} of {at}Z"
        return ("latest" if hit["is_latest"] else "nonlatest"), note

    def _stamp_only(self, r: Reading, local: bytes) -> tuple:
        """: do the classified local bytes differ from the store object only in
        their top-level session_start line? One raw GET, never the local cache, and the
        bytes must be the classified object: their md5 equals the baseline the store
        compared equal to."""
        be = self.be
        raw = getattr(be, "_get_remote_raw", None)
        if raw is None or not hasattr(be, "_s3_key"):
            return None, "backend has no raw read"
        try:
            store, etag = raw(be._s3_key(self.local_path))
        except Exception as e:  # noqa: BLE001 - an unread store copy proves nothing
            return None, f"{type(e).__name__}: {e}"[:160]
        if not etag:
            return None, "the raw read found no store object"
        if hashlib.md5(store).hexdigest() != r.baseline_md5:
            return None, "the bytes read are not the classified store object"
        if differs_only_in_stamp(local, store):
            return True, "local differs from the store only in its top-level session_start line"
        return False, "local differs from the store in more than its session_start line"

    def adopt(self) -> tuple:
        cmd = bash_cmd(SCRIPT_DIR / "owncloud-pull.sh", "--agent", self.agent,
                       "--only", WM_NAME, "--adopt-store", WM_NAME)
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        except (OSError, subprocess.TimeoutExpired) as e:
            return 1, f"{type(e).__name__}: {e}"[:200]
        return p.returncode, (p.stdout + p.stderr).strip()


def main(argv=None, gw=None) -> int:
    ap = argparse.ArgumentParser(
        prog="wm-mirror-adopt",
        description="Adopt the store's working-memory.yaml over a diverged mirror, "
                    "archive first, only on proof (CW1a-adopt).")
    ap.add_argument("--agent", help="agent name (default: $MIND_AGENT)")
    ap.add_argument("--check", action="store_true", help="classify only; write nothing")
    ns = ap.parse_args(argv)
    agent = ns.agent or os.environ.get("MIND_AGENT")
    if not agent:
        print(f"{PFX}--agent <name> is required (or MIND_AGENT)", file=sys.stderr)
        return RC_USAGE
    if gw is None:
        try:
            gw = RealGateway(agent)
        except Exception as e:  # noqa: BLE001 - no backend means nothing was read or changed
            print(f"{PFX}RESULT=HALT reason=unreadable ({type(e).__name__}: {e})")
            print(f"{PFX}next: {HINTS['unreadable']}")
            return RC_HALT
    return run(gw, check_only=ns.check)


if __name__ == "__main__":
    sys.exit(main())
