"""B15: owncloud-sync mirror sweep — exclusion policy + sync-decision + manifest.

Pure unit test with a FakeBackend (no S3, no moto): exercises _is_machine_local,
_etag_matches, _sync_one (in-sync skip / push-on-differ / push-on-absent /
conflict), and _sweep (dir pruning, dry-run plan, real push, manifest skip on
re-run). The fenced-PUT mechanics of the real backend are covered by moto in
test_owncloud_backend.py (test_mirror_put_*).

H4 (machine-2 gate) coverage: live-claim agent-dir scoping (H4a — _owned_agents
derives the owned set from the DDB runner claims; the sweep tests here monkeypatch
it directly) and the content-baseline stale-cache / conflict classifier (H4b) that
stops a second machine from pushing a stale cache over a peer's newer S3 bytes —
including the --full clobber path the If-Match fence alone does not cover."""
import hashlib
import os
import sys
import time
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]  # core/scripts
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

pytest.importorskip("boto3")  # optional: only the own-cloud storage backend (STORAGE_BACKEND=own-cloud) uses it
import owncloud_sync as _mod  # noqa: E402 — importable module (the daemon imports it too)
from owncloud_backend import ConflictError  # noqa: E402
from storage_backend import FileStat  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_multimachine_env(monkeypatch):
    """Sync ownership derives from STORAGE_BACKEND + the live DDB claims;
    _multi_machine() also honors MACHINE_MULTI. Default every test to the
    single-machine (local, unset) state so a runner shell that exports these
    cannot perturb results; tests exercising multi-machine behavior set them
    explicitly (or monkeypatch _owned_agents) inside the test body."""
    monkeypatch.delenv("MACHINE_MULTI", raising=False)
    monkeypatch.delenv("OWNERSHIP_STALE_SECONDS", raising=False)
    monkeypatch.delenv("STORAGE_BACKEND", raising=False)


def _md5(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


class FakeBackend:
    """Models S3 as a dict keyed by str(path), with a quoted ETag = md5(content),
    and a fence on mirror_put (expected_version must match current ETag)."""
    def __init__(self, roots):
        self._roots = roots
        self.s3 = {}          # str(path) -> bytes
        self.puts = []        # str(path) pushed

    def stat(self, path):
        b = self.s3.get(str(path))
        if b is None:
            return None
        return FileStat(version='"' + _md5(b) + '"', size=len(b), mtime_ns=0)

    def mirror_put(self, path, content, *, expected_version=None,
                   local_is_source=False):
        cur = self.s3.get(str(path))
        cur_etag = ('"' + _md5(cur) + '"') if cur is not None else None
        if expected_version is not None and expected_version != cur_etag:
            raise ConflictError(f"stale fence for {path}")
        self.s3[str(path)] = content
        self.puts.append(str(path))

    def refresh(self, path):
        # Models OwnCloudBackend.refresh: GET S3 -> materialize the local file.
        # No-op when absent remotely (matches _refresh returning the local path).
        b = self.s3.get(str(path))
        if b is None:
            return
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b)

    def list_dir(self, path):
        """Immediate child names under `path` among S3 keys — models the real
        backend's ListObjects+Delimiter='/' (owncloud_backend.list_dir). Used by
        pull_temp's prefix walk over the dynamically-named temp/ store."""
        prefix = str(path).replace("\\", "/").rstrip("/") + "/"
        names = set()
        for k in self.s3:
            kk = str(k).replace("\\", "/")
            if kk.startswith(prefix):
                names.add(kk[len(prefix):].split("/")[0])
        return sorted(names)

    def read_bytes(self, key):
        """Read raw bytes for a key from fake S3. Returns None if absent."""
        return self.s3.get(str(key))

    def read_authoritative_bytes(self, path):
        """Pure S3 read (/2179 contract): returns the S3 object's
        bytes and NEVER touches the local filesystem; raises FileNotFoundError
        when the object is absent (matches the real backend and LocalBackend).
        Added for the g-306-534 stale-local guard, which must compare local
        against S3 TRUTH — read_bytes here models the local-mirror read and
        would make the guard compare local-against-local (could never fire).
        Its absence on this double would also mask a guard regression: the
        lane's fail-open catch would swallow the AttributeError and every
        refuse-case test would silently pass via the admit path (guard-5501).
        """
        b = self.s3.get(str(path))
        if b is None:
            raise FileNotFoundError(str(path))
        return b

    def write_bytes(self, key, data):
        """Write raw bytes to fake S3 for a key (ownership-claim path)."""
        self.s3[str(key)] = data

    def list_objects(self, path):
        """Flat recursive [(rel_posix, etag, size)] under `path` — models the
        real backend's paginated ListObjectsV2 WITHOUT Delimiter
        (owncloud_backend.list_objects, g-115-2268). Walks the S3-SIDE dict,
        never the local filesystem (guard-919)."""
        prefix = str(path).replace("\\", "/").rstrip("/") + "/"
        out = []
        for k, b in self.s3.items():
            kk = str(k).replace("\\", "/")
            if kk.startswith(prefix):
                out.append((kk[len(prefix):], '"' + _md5(b) + '"', len(b)))
        return sorted(out)


# --- _is_machine_local policy ----------------------------------------------
@pytest.mark.parametrize("name,prefix,excluded", [
    ("node.md", "world", False),
    ("aspirations.jsonl", "world", False),
    ("self.md", "agents", False),
    ("evolution-log.jsonl", "meta", False),   # meta *-log = domain audit -> SYNC
    ("meta-log.jsonl", "meta", False),
    ("changelog.jsonl", "world", True),
    ("tree-update-log.jsonl", "world", True),  # world *-log = per-machine decision
    ("tree-update-log.jsonl", "meta", False),  # but only under world/
    ("x.lock", "world", True),
    ("foo.pyc", "agents", True),
    ("local-paths.conf", "agents", True),
    (".env.local", "agents", True),
    ("file-contention-telemetry.jsonl", "meta", True),
    (".fallback-stats.jsonl", "world", True),
])
def test_is_machine_local(name, prefix, excluded):
    assert _mod._is_machine_local(name, prefix) is excluded


# --- session-file sync policy (sync-by-default + manifest denylist) ---------
# Files under <agent>/session/ are classified by core/config/session-manifest.yaml
# sync_tier. These tests exercise the real repo manifest (the SSOT) + the
# fail-safe heuristic for unregistered files + the unreadable-manifest fallback.
_SROOT = Path("X:/agents") if os.name == "nt" else Path("/x/agents")


def _sml(name, *mid):
    """machine_local? for X:/agents/alpha/session/<mid...>/name."""
    fp = _SROOT.joinpath("alpha", "session", *mid, name)
    return _mod._is_machine_local(name, "agents", full_path=fp, root_path=_SROOT)


@pytest.mark.parametrize("name", [
    "agent-state", "agent-mode", "running-session-id", "runner-token",
    "runner-heartbeat", "loop-active", "stop-requested",
    "background-jobs.yaml", "pending-agents.yaml",   # registered machine_local (have ext)
    "retrieval-session.json", "context-budget.json", "aspirations-compact.json",
    "statusline-payload-keys.json",   # : every box rewrites it, so each keeps its own copy
    "recovery-notice",
])
def test_session_machine_local_excluded(name):
    # Liveness/identity/this-machine files must NEVER sync (phantom-runner risk).
    assert _sml(name) is True


@pytest.mark.parametrize("name", [
    "handoff.yaml", "working-memory.yaml", "pending-questions.yaml",
    "execution-diary.jsonl", "email-last-seen.txt", "reasoning-snapshot.yaml",
    "goal-reads.jsonl", "consolidation-lean-streak",
    # : cross-box Body handoff staging. These pin the session-manifest
    # GLOB entries, not just the classifier function — delete any of the three
    # and the corresponding case here goes RED (guard-1943: a green suite
    # certifies the FUNCTION, never the WIRING).
    "unit-abc123-wm.yaml",
    "unit-abc123-wm-baseline.yaml",
    "unit-abc123-wm.hash",
])
def test_session_continuity_syncs(name):
    # Accumulated cross-machine knowledge must reach S3 (pulled on machine-B).
    assert _sml(name) is False


def test_staged_body_merge_globs_sync():
    """: the three pending-body-merges staged files must all sync.

    Asserted at their REAL path (session/pending-body-merges/<name>) rather than
    bare session/, and paired with a machine-local control IN THE SAME TEST so a
    uniformly-passing result cannot be mistaken for a working assertion.

    `.hash` is the load-bearing case: it is absent from _SESSION_DATA_EXTS, so
    without the manifest glob it classifies machine-local and _put returns a
    successful-looking WriteResult while silently skipping the upload.
    """
    staged = ("unit-abc123-wm.yaml", "unit-abc123-wm-baseline.yaml",
              "unit-abc123-wm.hash")
    for name in staged:
        assert _sml(name, "pending-body-merges") is False, (
            "%s must sync — the cross-box Body handoff needs all three staged "
            "files to reach remote storage" % name)

    # CONTROL: an unregistered signal-shaped name in the same directory MUST
    # still classify machine-local. If this flips, the assertions above are
    # passing because everything passes, not because the globs are registered.
    assert _sml("brand-new-signal", "pending-body-merges") is True


def test_staged_body_merge_globs_registered():
    """: pin the manifest WIRING, because only one of three CAN be
    pinned behaviourally.

    Measured with core/scripts/mutation-proof-test.sh: deleting the
    `*-wm.hash` entry turns the classifier assertions RED (verdict PASS), but
    deleting `*-wm-baseline.yaml` does NOT (verdict "VACUOUS TEST"). The reason
    is that `.yaml` is already in _SESSION_DATA_EXTS, so the two .yaml globs
    would sync anyway via the unregistered-data-extension default — their
    classifier assertions are therefore correct but decorative, and cannot
    detect the registration being removed.

    This test asserts the registration STRUCTURALLY, so all three entries are
    genuinely pinned. guard-1943: a green suite certifies the FUNCTION, never
    the WIRING — this is the wiring half.
    """
    import yaml
    # NOTE parents[3], not [2]: this file sits one level deeper than
    # owncloud_sync.py (core/scripts/tests/ vs core/scripts/), so the [2] the
    # production loader uses would resolve to core/core/config here.
    mpath = (Path(__file__).resolve().parents[3]
             / "core" / "config" / "session-manifest.yaml")
    entries = yaml.safe_load(mpath.read_text(encoding="utf-8"))["files"]
    by_name = {e.get("file"): e for e in entries}

    for pat in ("*-wm.yaml", "*-wm-baseline.yaml", "*-wm.hash"):
        assert pat in by_name, (
            "session-manifest.yaml lost the %s glob — the cross-box Body "
            "handoff needs all three staged files registered (g-306-124)" % pat)
        e = by_name[pat]
        assert e.get("glob") is True, "%s must be marked glob: true" % pat
        assert e.get("sync_tier") == "continuity", (
            "%s must be sync_tier continuity, got %r" % (pat, e.get("sync_tier")))


@pytest.mark.parametrize("name", [
    "quiescence-audit.jsonl", "precheck-drops.jsonl", "streak-breaks.jsonl",
    "yaml-lint-errors.jsonl",
])
def test_session_ephemeral_syncs(name):
    # Ephemeral telemetry syncs opportunistically (not pulled, but harmless).
    assert _sml(name) is False


@pytest.mark.parametrize("name", [
    "brand-new-signal",        # extensionless -> signal-shaped -> stay local
    "future-marker",
    "weird.flag",              # unknown extension -> stay local (safe)
    "thing.lock",              # also caught by _EXCLUDE_GLOBS, but heuristic too
])
def test_session_unregistered_signal_shaped_stays_local(name):
    # Fail-safe: an unregistered file that is NOT a known data extension stays
    # local, so a not-yet-classified liveness file can never sync (phantom runner).
    assert _sml(name) is True


@pytest.mark.parametrize("name", [
    "brand-new-knowledge.yaml", "notes.txt", "audit.jsonl", "config.json",
])
def test_session_unregistered_data_extension_syncs(name):
    # Drift defense: an unregistered file WITH a known data extension syncs by
    # default, so knowledge accumulating in a new file is not silently lost.
    assert _sml(name) is False


def test_session_scratch_contents_machine_local():
    # scratch/ is the machine-local ad-hoc workspace — contents never sync,
    # even a data-extension file inside it.
    assert _sml("probe.json", "scratch") is True
    assert _sml("query-out.txt", "scratch", "sub") is True


def test_session_failsafe_unreadable_manifest_all_local(monkeypatch):
    # If the manifest cannot be loaded, EVERY session file is treated as
    # machine-local (safe pre-redesign behavior) — even a continuity file.
    monkeypatch.setattr(_mod, "_load_session_tiers", lambda: None)
    assert _sml("handoff.yaml") is True
    assert _sml("brand-new-knowledge.yaml") is True


def test_session_singular_walked_plural_pruned():
    # session (singular) is sync-by-default (NOT walk-pruned); sessions (plural,
    # per-SID scratch) stays walk-pruned. This is the load-bearing distinction.
    assert "session" not in _mod._EXCLUDE_DIRS
    assert "sessions" in _mod._EXCLUDE_DIRS


def test_reports_abolished_temp_included():
    # reports/ was abolished (user-directed, 2026-06-02): removed from the repo AND
    # from _EXCLUDE_DIRS. It is no longer a frozen archive — git history is its
    # archive, and the Phase-4 allowlist gate (path-resolution-hook.py) still DENIES
    # new reports/ writes so it cannot be recreated (see test_agent_dir_allowlist).
    # temp/ remains LIVE working docs -> sync-by-default (NOT excluded; pull_temp
    # resumes it cross-machine).
    assert "reports" not in _mod._EXCLUDE_DIRS
    assert "temp" not in _mod._EXCLUDE_DIRS


def test_sweep_keeps_temp(tmp_path, monkeypatch):
    # End-to-end: a temp/ working doc syncs to S3 (live staging). reports/ was
    # abolished 2026-06-02 and no longer exists to prune.
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    agents = tmp_path / "agents"
    tmp = agents / "alpha" / "temp" / "design-2026-06-02.md"
    tmp.parent.mkdir(parents=True)
    tmp.write_bytes(b"live working doc")
    be = FakeBackend([(agents, "agents")])
    _mod.sweep(be, only_root="agents", dry_run=False, use_manifest=False, full=True)
    puts = set(be.puts)
    assert str(tmp) in puts, "temp/ (live working docs) MUST sync to S3"


def _aml(*rel):
    """machine_local? for X:/agents/<rel...>."""
    return _mod._is_machine_local(rel[-1], "agents", full_path=_SROOT.joinpath(*rel),
                                  root_path=_SROOT)


def test_temp_scratch_is_machine_local_and_the_rest_of_temp_is_not():
    # One temp home (2026-11-09): per-session scratch lives at
    # <agent>/temp/scratch/<SID>/ and never syncs; temp/'s working docs and the
    # sweep's archives (temp/scratch-archive-*) do.
    assert _aml("alpha", "temp", "scratch", "sid-1", "run.log") is True
    assert _aml("alpha", "temp", "scratch", "sid-1", "deep", "x.json") is True
    assert _aml("alpha", "temp", "scratch", "loose.txt") is True
    assert _aml("alpha", "temp", "design.md") is False
    assert _aml("alpha", "temp", "scratch-archive-20261109T000000", "RECEIPT.md") is False
    assert _aml("alpha", "notes", "temp", "scratch", "x.md") is False, "only <agent>/temp"
    assert "scratch" not in _mod._EXCLUDE_DIRS, "scoped by path, never by name (rb-1450)"


def test_sweep_prunes_temp_scratch_but_not_a_deeper_dir_named_temp(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    agents = tmp_path / "agents"
    files = {"alpha/temp/scratch/sid-1/run.log": False,      # the one scratch home: pruned
             "alpha/temp/design.md": True,                    # temp working doc: syncs
             "alpha/notes/temp/scratch/kept.md": True}        # not <agent>/temp: syncs
    for rel in files:
        (agents / rel).parent.mkdir(parents=True, exist_ok=True)
        (agents / rel).write_bytes(b"x")
    be = FakeBackend([(agents, "agents")])
    _mod.sweep(be, only_root="agents", dry_run=False, use_manifest=False, full=True)
    puts = set(be.puts)
    for rel, synced in files.items():
        assert (str(agents / rel) in puts) is synced, rel


def test_a_file_directly_under_the_agents_root_is_never_mirrored(tmp_path, monkeypatch):
    # It is in no agent's dir, so no box holds a claim for it: git carries
    # agents/.gitignore, and every sweep's push of it was refused ().
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    agents = tmp_path / "agents"
    (agents / "alpha").mkdir(parents=True)
    (agents / ".gitignore").write_bytes(b"/*/journal/\n")
    (agents / "alpha" / "self.md").write_bytes(b"x")
    assert _aml(".gitignore") is True
    be = FakeBackend([(agents, "agents")])
    _mod.sweep(be, only_root="agents", dry_run=False, use_manifest=False, full=True)
    assert str(agents / ".gitignore") not in be.puts
    assert str(agents / "alpha" / "self.md") in be.puts


def test_non_session_agent_file_unaffected():
    # An agent file NOT under session/ (e.g. self.md, aspirations.jsonl) syncs
    # normally — the session policy must not leak into the rest of the agent dir.
    fp = _SROOT.joinpath("alpha", "self.md")
    assert _mod._is_machine_local("self.md", "agents", full_path=fp, root_path=_SROOT) is False
    fp2 = _SROOT.joinpath("alpha", "aspirations.jsonl")
    assert _mod._is_machine_local("aspirations.jsonl", "agents", full_path=fp2, root_path=_SROOT) is False


# --- health-ledger sync policy (health-ledger.md, 2026-06-03) ---------------
# The per-agent health ledger lives at agents/<agent>/health/<YYYY-MM-DD>.jsonl.
# It is DURABLE cross-machine signal state (the regression-detection record must
# be queryable from any machine), so it MUST sync to S3 — the OPPOSITE of
# .history (local CoW snapshots whose S3 copy is the bucket's own versioning, so
# .history is walk-pruned). The day-file basenames are dynamic dates, not in any
# exclude set; the *-log.jsonl rule is world-scoped; and the session-file policy
# fires only for rel_parts[1] == "session", whereas here it is "health".
def test_health_ledger_day_file_syncs():
    fp = _SROOT.joinpath("zeta", "health", "2026-06-03.jsonl")
    assert _mod._is_machine_local(
        "2026-06-03.jsonl", "agents", full_path=fp, root_path=_SROOT) is False
    # basename-only form (no path context) must also classify as syncable —
    # the date-stamped name matches no _EXCLUDE_NAMES / _EXCLUDE_GLOBS entry.
    assert _mod._is_machine_local("2026-06-03.jsonl", "agents") is False


def test_health_dir_not_walk_pruned_history_is():
    # health/ must be descended into (its contents sync); .history stays pruned.
    assert "health" not in _mod._EXCLUDE_DIRS
    assert ".history" in _mod._EXCLUDE_DIRS


def test_sweep_pushes_health_ledger(tmp_path, monkeypatch):
    # End-to-end through the real walk: a health day-file is pushed to S3.
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    agents = tmp_path / "agents"
    ledger = agents / "alpha" / "health" / "2026-06-03.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_bytes(b'{"agent":"alpha","composite":0.9466}\n')
    be = FakeBackend([(agents, "agents")])
    _mod.sweep(be, only_root="agents", dry_run=False, use_manifest=False, full=True)
    assert str(ledger) in set(be.puts), "health ledger MUST sync to S3 (durable signal state)"


# --- .history-derived siblings are pruned like .history itself () ---
@pytest.mark.parametrize("name,excluded", [
    (".history", True), (".history.pre-move", True), (".history-bak", True),
    ("history", False), ("health", False), ("conventions", False),
])
def test_is_excluded_dir_prefix(name, excluded):
    assert _mod._is_excluded_dir(name) is excluded


def test_sweep_does_not_push_history_tombstone(tmp_path, monkeypatch):
    # The measured incident shape: a renamed world/.history tombstone was ordinary
    # world content and one forced flush pushed 21,910 objects fleet-wide.
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    world = tmp_path / "world"
    tomb = world / ".history.pre-move" / "snapshots" / "x.json"
    keep = world / "conventions" / "a.md"
    for p in (tomb, keep):
        p.parent.mkdir(parents=True)
        p.write_bytes(b"{}\n")
    be = FakeBackend([(world, "world")])
    _mod.sweep(be, only_root="world", dry_run=False, use_manifest=False, full=True)
    assert str(keep) in set(be.puts), "positive control: ordinary world content must still push"
    assert str(tomb) not in set(be.puts), ".history-derived tombstone must be walk-pruned"


# --- _etag_matches ---------------------------------------------------------
def test_etag_matches_quoted():
    m = _md5(b"hello")
    assert _mod._etag_matches('"' + m + '"', m) is True
    assert _mod._etag_matches('"' + m + '"', _md5(b"other")) is False


def test_etag_multipart_never_matches():
    # multipart ETag ("...-N") can't be compared -> force a push.
    assert _mod._etag_matches('"abc123-4"', "abc123") is False


# --- _sync_one -------------------------------------------------------------
def test_sync_one_skips_in_sync(tmp_path):
    be = FakeBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"same")
    be.s3[str(f)] = b"same"               # already in sync
    stats = _new_stats()
    _mod._sync_one(be, f, dry_run=False, stats=stats)
    assert stats["in_sync"] == 1 and stats["pushed"] == 0 and be.puts == []


def test_sync_one_pushes_when_absent(tmp_path):
    be = FakeBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"local body")          # not on S3 (the gap)
    stats = _new_stats()
    _mod._sync_one(be, f, dry_run=False, stats=stats)
    assert stats["pushed"] == 1 and be.s3[str(f)] == b"local body"


def test_sync_one_pushes_when_differs(tmp_path):
    be = FakeBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"local NEW")
    be.s3[str(f)] = b"remote OLD"
    stats = _new_stats()
    _mod._sync_one(be, f, dry_run=False, stats=stats)
    assert stats["pushed"] == 1 and be.s3[str(f)] == b"local NEW"


def test_sync_one_dry_run_no_write(tmp_path):
    be = FakeBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"local body")
    stats = _new_stats()
    _mod._sync_one(be, f, dry_run=True, stats=stats)
    assert stats["would_push"] == 1 and be.puts == []


def test_sync_one_conflict_counted_not_raised(tmp_path):
    class Conflicter(FakeBackend):
        def mirror_put(self, path, content, *, expected_version=None,
                       local_is_source=False):
            raise ConflictError("concurrent")
    be = Conflicter([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"x")
    be.s3[str(f)] = b"y"
    stats = _new_stats()
    _mod._sync_one(be, f, dry_run=False, stats=stats)   # must not raise
    assert stats["conflicts"] == 1 and stats["pushed"] == 0


# ---  Part B: per-path WARN dedup -------------------------------

class _RefusingBackend(FakeBackend):
    """mirror_put always raises a non-ConflictError — the shape the 
    tripwire's RuntimeError reaches _sync_one's `except Exception` in."""
    def mirror_put(self, path, content, *, expected_version=None,
                   local_is_source=False):
        raise RuntimeError(
            "own-cloud PUT REFUSED (g-115-1875 test-isolation tripwire): "
            f"path {path} resolves under a tempfile/pytest temp dir.")


@pytest.fixture(autouse=True)
def _clean_refused_warn_window():
    """The dedup window is process-lifetime; each test starts from a cleared
    window so one test's armed stamp cannot suppress another's first WARN."""
    _mod._reset_refused_warn_window()
    yield
    _mod._reset_refused_warn_window()


def test_repeated_sweep_of_one_refused_path_logs_one_warn(capsys, tmp_path):
    """THE fix. A path refused on every sweep must print its WARN once per
    window, not once per sweep. Measured on cc-02 the tripwire refused 53
    paths ~210 times each, filling 95% of spawn.log; the fix makes that 53
    lines instead of ~11,000."""
    be = _RefusingBackend([(tmp_path, "world")])
    f = tmp_path / "pytest-of-root" / "pytest-78" / "seed.jsonl"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b'{"x":1}\n')
    for _ in range(5):
        stats = _new_stats()
        _mod._sync_one(be, f, dry_run=False, stats=stats)
    err = capsys.readouterr().err
    warn_lines = [ln for ln in err.splitlines()
                  if "PUT failed for" in ln and "pytest-of-root" in ln]
    assert len(warn_lines) == 1, (
        f"expected exactly 1 WARN over 5 sweeps, got {len(warn_lines)}: {err!r}")
    assert "pytest-of-root" in warn_lines[0]


def test_refused_path_still_counted_and_recorded_every_sweep(capsys, tmp_path):
    """Dedup must NOT touch the durable telemetry: the error COUNT and the
    error_paths IDENTITY list still record EVERY occurrence, so guard-1623's
    counter-vs-identity contract holds. Only the stderr LINE is throttled."""
    be = _RefusingBackend([(tmp_path, "world")])
    f = tmp_path / "pytest-of-root" / "pytest-78" / "seed.jsonl"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b'{"x":1}\n')
    stats = _new_stats()
    for _ in range(4):
        _mod._sync_one(be, f, dry_run=False, stats=stats)
    # The count and the identity list must reflect all 4 refusals, even though
    # only 1 WARN line printed (asserted by the test above).
    assert stats["errors"] == 4, (
        f"the durable count must still tally every refusal: {stats!r}")
    assert len(stats["error_paths"]) == 4, (
        f"the durable identity list must still record every refusal: {stats!r}")
    assert all(e["phase"] == "put" for e in stats["error_paths"]), stats


def test_distinct_refused_paths_each_log_their_own_warn(capsys, tmp_path):
    """Dedup is PER PATH: two different refused paths must each print, not be
    collapsed into one. A per-path key that accidentally keyed on the exception
    or a shared bucket would fail here."""
    be = _RefusingBackend([(tmp_path, "world")])
    f1 = tmp_path / "pytest-of-root" / "a.jsonl"
    f2 = tmp_path / "pytest-of-root" / "b.jsonl"
    for f in (f1, f2):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b'{"x":1}\n')
    stats = _new_stats()
    _mod._sync_one(be, f1, dry_run=False, stats=stats)
    _mod._sync_one(be, f2, dry_run=False, stats=stats)
    err = capsys.readouterr().err
    assert "a.jsonl" in err and "b.jsonl" in err, (
        f"each distinct refused path must log its own WARN: {err!r}")


def test_window_expiry_rearms_the_warn(capsys, tmp_path, monkeypatch):
    """After the window elapses the path warns again — the throttle is a WINDOW,
    not a permanent mute. Simulated by rolling the recorded stamp back past the
    window bound."""
    be = _RefusingBackend([(tmp_path, "world")])
    f = tmp_path / "pytest-of-root" / "pytest-78" / "seed.jsonl"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b'{"x":1}\n')
    stats = _new_stats()
    _mod._sync_one(be, f, dry_run=False, stats=stats)   # 1st: warns
    key = str(f)
    # Roll the stamp back beyond the window so the next sweep is "outside".
    with _mod._refused_warn_lock:
        _mod._refused_warn_last[key] = (
            _mod._refused_warn_last[key] - _mod._REFUSED_WARN_WINDOW_S - 1)
    _mod._sync_one(be, f, dry_run=False, stats=stats)   # 2nd: warns again
    err = capsys.readouterr().err
    warn_lines = [ln for ln in err.splitlines()
                  if "PUT failed for" in ln and "pytest-of-root" in ln]
    assert len(warn_lines) == 2, (
        f"a path outside the window must warn again: {err!r}")


def test_dedup_map_stays_bounded(tmp_path):
    """A pathological run must not grow the dedup map unbounded: the key cap
    evicts the oldest stamp when crossed."""
    _mod._reset_refused_warn_window()
    try:
        for i in range(_mod._REFUSED_WARN_KEYS_CAP + 25):
            _mod._warn_refused_path(
                f"/w/pytest-of-root/f{i}.jsonl", stats=_new_stats(),
                exc=RuntimeError("refused"))
        assert len(_mod._refused_warn_last) <= _mod._REFUSED_WARN_KEYS_CAP, (
            f"dedup map grew past the cap: {len(_mod._refused_warn_last)}")
    finally:
        _mod._reset_refused_warn_window()


def test_warn_refused_path_returns_printed_flag(tmp_path):
    """The helper reports whether it printed, so a caller (or test) can assert
    the throttle fired without scraping stderr."""
    _mod._reset_refused_warn_window()
    try:
        stats = _new_stats()
        exc = RuntimeError("refused")
        assert _mod._warn_refused_path("/w/x.md", stats=stats, exc=exc) is True
        assert _mod._warn_refused_path("/w/x.md", stats=stats, exc=exc) is False
        assert _mod._warn_refused_path("/w/y.md", stats=stats, exc=exc) is True
    finally:
        _mod._reset_refused_warn_window()


def _new_stats():
    return {"scanned": 0, "in_sync": 0, "pushed": 0, "would_push": 0,
            "conflicts": 0, "errors": 0, "skipped_unchanged": 0,
            "push_paths": []}


# --- _sweep (walk + prune + manifest) --------------------------------------
def _build_tree(tmp_path):
    world = tmp_path / "world"
    meta = tmp_path / "meta"
    agents = tmp_path / "agents"
    files = {
        world / "knowledge" / "node.md": b"node body",          # sync
        world / "board" / "general.jsonl": b'{"m":1}\n',         # sync
        world / "changelog.jsonl": b"audit\n",                   # excluded (name)
        world / "tree-log.jsonl": b"dec\n",                      # excluded (world *-log)
        world / ".history" / "snap.gz": b"\x1f\x8b",             # excluded (dir)
        world / "a.lock": b"",                                   # excluded (glob)
        meta / "evolution-log.jsonl": b"strat\n",                # sync (meta *-log)
        agents / "alpha" / "self.md": b"identity",               # sync
        agents / "alpha" / "local-paths.conf": b"WORLD=...",     # excluded (name)
        agents / "alpha" / "session" / "agent-state": b"RUNNING",  # excluded (session machine_local)
        agents / "alpha" / "sessions" / "SID1" / "x.json": b"{}",  # excluded (sessions/ walk-pruned)
    }
    for p, b in files.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b)
    roots = [(world, "world"), (meta, "meta"), (agents, "agents")]
    return roots


def _syncable(tmp_path):
    return {
        str(tmp_path / "world" / "knowledge" / "node.md"),
        str(tmp_path / "world" / "board" / "general.jsonl"),
        str(tmp_path / "meta" / "evolution-log.jsonl"),
        str(tmp_path / "agents" / "alpha" / "self.md"),
    }


def test_sweep_pushes_only_syncable(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    roots = _build_tree(tmp_path)
    be = FakeBackend(roots)
    stats = _mod.sweep(be, only_root=None, dry_run=False,
                       use_manifest=True, full=True)
    assert set(be.puts) == _syncable(tmp_path)
    assert stats["pushed"] == 4


def test_sweep_dry_run_plans_no_write(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    roots = _build_tree(tmp_path)
    be = FakeBackend(roots)
    stats = _mod.sweep(be, only_root=None, dry_run=True,
                        use_manifest=True, full=True)
    assert stats["would_push"] == 4 and be.puts == []
    assert set(stats["push_paths"]) == _syncable(tmp_path)


def test_sweep_manifest_skips_unchanged_on_rerun(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    roots = _build_tree(tmp_path)
    be = FakeBackend(roots)
    _mod.sweep(be, only_root=None, dry_run=False, use_manifest=True, full=True)
    be.puts.clear()
    # second sweep (manifest active, not --full): unchanged files -> no HEAD/PUT
    stats = _mod.sweep(be, only_root=None, dry_run=False,
                        use_manifest=True, full=False)
    assert be.puts == [] and stats["pushed"] == 0
    assert stats["skipped_unchanged"] == 4


def test_sweep_manifest_repushes_changed_file(tmp_path, monkeypatch):
    # The complement to the skip test: a file whose CONTENT (and mtime) changed
    # since the last sync must bypass the manifest and re-push; unchanged peers
    # stay skipped. This is the path the daemon thread relies on every tick.
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    roots = _build_tree(tmp_path)
    be = FakeBackend(roots)
    _mod.sweep(be, only_root=None, dry_run=False, use_manifest=True, full=True)
    be.puts.clear()
    node = tmp_path / "world" / "knowledge" / "node.md"
    node.write_bytes(b"node body EDITED")          # content + mtime change
    os.utime(node, ns=(2_000_000_000_000_000_000, 2_000_000_000_000_000_000))  # distinct mtime
    stats = _mod.sweep(be, only_root=None, dry_run=False,
                       use_manifest=True, full=False)
    assert be.puts == [str(node)]                   # only the changed file
    assert be.s3[str(node)] == b"node body EDITED"  # new content reached S3
    assert stats["skipped_unchanged"] == 3          # the 3 unchanged peers


def test_sweep_only_root_filter(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    roots = _build_tree(tmp_path)
    be = FakeBackend(roots)
    _mod.sweep(be, only_root="agents", dry_run=False,
                use_manifest=False, full=True)
    assert be.puts == [str(tmp_path / "agents" / "alpha" / "self.md")]


def test_sweep_syncs_session_continuity_excludes_local_and_scratch(tmp_path, monkeypatch):
    # End-to-end through the real walk: a session/ continuity file (handoff.yaml)
    # IS pushed; a session/ machine_local file (agent-state) is NOT; session/
    # scratch/ contents are walk-pruned. Exercises the Phase-2 sweep changes
    # (session no longer in _EXCLUDE_DIRS, manifest-driven filter, scratch prune).
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    agents = tmp_path / "agents"
    sess = agents / "alpha" / "session"
    (sess / "scratch").mkdir(parents=True)
    (sess / "handoff.yaml").write_bytes(b"next_focus: x")          # continuity -> sync
    (sess / "agent-state").write_bytes(b"RUNNING")                 # machine_local -> excluded
    (sess / "scratch" / "tmp.json").write_bytes(b"{}")             # scratch -> pruned
    be = FakeBackend([(agents, "agents")])
    _mod.sweep(be, only_root="agents", dry_run=False, use_manifest=False, full=True)
    puts = set(be.puts)
    assert str(sess / "handoff.yaml") in puts
    assert str(sess / "agent-state") not in puts
    assert str(sess / "scratch" / "tmp.json") not in puts


# === H4: multi-machine ownership + freshness ===============================

# --- ownership + multi-machine signals -------------------------------------
def test_owned_agents_unset_is_none():
    assert _mod._owned_agents() is None                  # local backend => own all


def test_multi_machine_from_owncloud_backend(monkeypatch):
    # own-cloud is the multi-machine signal now: _owned_agents returns a set (not
    # None) under own-cloud, so _multi_machine() is True. Monkeypatch the resolver
    # so the test needs no live DDB backend.
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    monkeypatch.setattr(_mod, "_owned_agents", lambda be=None: set())
    assert _mod._multi_machine() is True


def test_multi_machine_explicit_flag(monkeypatch):
    monkeypatch.setenv("MACHINE_MULTI", "1")
    assert _mod._multi_machine() is True


def test_multi_machine_default_false():
    assert _mod._multi_machine() is False                # autouse fixture unsets


def test_manifest_entry_legacy_int():
    assert _mod._manifest_entry(123456789) == (123456789, None)


def test_manifest_entry_new_dict():
    assert _mod._manifest_entry({"mtime": 7, "md5": "abc"}) == (7, "abc")


def test_manifest_entry_none():
    assert _mod._manifest_entry(None) == (None, None)


def test_save_manifest_atomic_roundtrip_no_temp_residue(tmp_path, monkeypatch):
    """_save_manifest writes atomically (unique temp + os.replace) so the two
    concurrent in-daemon callers Phase 3 introduces (periodic sweep thread +
    flush endpoint) can never produce a truncated manifest. Asserts the write
    round-trips through _load_manifest, the overwrite (replace) path round-trips
    too, and the finally-block leaves NO .tmp residue behind."""
    rt = tmp_path / "rt"
    monkeypatch.setenv("RUNTIME_DIR", str(rt))
    m = {"world/a.md": {"mtime": 123, "md5": "abc"},
         "agents/alpha/session/handoff.yaml": {"mtime": 456, "md5": "def"}}
    _mod._save_manifest(m)
    assert _mod._load_manifest() == m
    p = _mod._manifest_path()
    assert p.exists()
    residue = [x.name for x in p.parent.iterdir() if x.name.endswith(".tmp")]
    assert residue == [], f"temp residue left behind: {residue}"
    # overwrite via the os.replace path: round-trips and still leaves no residue
    m2 = {"world/b.md": {"mtime": 789, "md5": "ghi"}}
    _mod._save_manifest(m2)
    assert _mod._load_manifest() == m2
    residue2 = [x.name for x in p.parent.iterdir() if x.name.endswith(".tmp")]
    assert residue2 == []


# --- continuity pull (_pull_one, the read-side inverse of _sync_one) --------
def _new_pull_stats():
    return {"scanned": 0, "pulled": 0, "in_sync": 0, "would_pull": 0,
            "s3_absent": 0, "local_ahead_skipped": 0, "multipart_deferred": 0,
            "errors": 0}


def test_pull_one_s3_absent_skips(tmp_path):
    be = FakeBackend([(tmp_path, "agents")])
    f = tmp_path / "alpha" / "session" / "handoff.yaml"
    stats = _new_pull_stats()
    out = _mod._pull_one(be, f, dry_run=False, stats=stats, baseline_md5=None)
    assert out is None and stats["s3_absent"] == 1 and stats["pulled"] == 0
    assert not f.exists()


def test_pull_one_local_absent_pulls(tmp_path):
    be = FakeBackend([(tmp_path, "agents")])
    f = tmp_path / "alpha" / "session" / "handoff.yaml"
    be.s3[str(f)] = b"from-other-machine"
    stats = _new_pull_stats()
    out = _mod._pull_one(be, f, dry_run=False, stats=stats, baseline_md5=None)
    assert stats["pulled"] == 1 and out == _md5(b"from-other-machine")
    assert f.read_bytes() == b"from-other-machine"


def test_pull_one_in_sync_skips(tmp_path):
    be = FakeBackend([(tmp_path, "agents")])
    f = tmp_path / "alpha" / "session" / "handoff.yaml"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"same")
    be.s3[str(f)] = b"same"
    stats = _new_pull_stats()
    out = _mod._pull_one(be, f, dry_run=False, stats=stats, baseline_md5=_md5(b"same"))
    assert stats["in_sync"] == 1 and stats["pulled"] == 0
    assert out == _md5(b"same")  # in-sync returns the md5 -> baseline stays recorded


def test_pull_one_local_at_baseline_s3_moved_pulls(tmp_path):
    """Machine-move case: local == baseline (untouched cache), S3 carries the
    other machine's newer flush -> pull."""
    be = FakeBackend([(tmp_path, "agents")])
    f = tmp_path / "alpha" / "session" / "handoff.yaml"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"old-m2-cache")
    be.s3[str(f)] = b"new-m1-flush"
    stats = _new_pull_stats()
    out = _mod._pull_one(be, f, dry_run=False, stats=stats,
                         baseline_md5=_md5(b"old-m2-cache"))
    assert stats["pulled"] == 1
    assert f.read_bytes() == b"new-m1-flush"
    # read-path stamp: the download records the NEW content as baseline (not the
    # stale old-m2-cache) -- else the next sweep would mis-classify local as ahead
    # of an already-reconciled S3 and refuse to pull the next peer flush.
    assert out == _md5(b"new-m1-flush")


def test_pull_one_local_ahead_not_clobbered(tmp_path):
    """Same-machine crash-restart case: local diverged from baseline (unpushed
    writes) -> NEVER clobber, even though S3 differs."""
    be = FakeBackend([(tmp_path, "agents")])
    f = tmp_path / "alpha" / "session" / "handoff.yaml"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"local-unpushed-edit")
    be.s3[str(f)] = b"older-s3"
    stats = _new_pull_stats()
    out = _mod._pull_one(be, f, dry_run=False, stats=stats,
                         baseline_md5=_md5(b"prior-baseline"))
    assert out is None and stats["local_ahead_skipped"] == 1 and stats["pulled"] == 0
    assert f.read_bytes() == b"local-unpushed-edit"  # NOT clobbered


def test_pull_one_no_baseline_local_present_pulls(tmp_path):
    """No baseline + local present + differs -> S3-authoritative at bind -> pull."""
    be = FakeBackend([(tmp_path, "agents")])
    f = tmp_path / "alpha" / "session" / "handoff.yaml"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"leftover")
    be.s3[str(f)] = b"s3-truth"
    stats = _new_pull_stats()
    out = _mod._pull_one(be, f, dry_run=False, stats=stats, baseline_md5=None)
    assert stats["pulled"] == 1
    assert f.read_bytes() == b"s3-truth"
    # read-path stamp: the no-baseline pull records the downloaded S3 content as
    # the new baseline, so the immediate re-pull settles to in-sync (idempotent).
    assert out == _md5(b"s3-truth")


def test_pull_one_dry_run_no_write(tmp_path):
    be = FakeBackend([(tmp_path, "agents")])
    f = tmp_path / "alpha" / "session" / "handoff.yaml"
    be.s3[str(f)] = b"x"
    stats = _new_pull_stats()
    out = _mod._pull_one(be, f, dry_run=True, stats=stats, baseline_md5=None)
    assert out is None and stats["would_pull"] == 1 and stats["pulled"] == 0
    assert not f.exists()


def test_pull_one_download_then_repull_settles_identical(tmp_path):
    """Read-path stamp idempotence: a download stamps the pulled bytes as the new
    baseline; feeding that stamp back into a second _pull_one (now local == S3)
    yields the in-sync verdict -- no second write, the same md5 returned. This is
    the 'download + identical verdicts' round-trip the machine-move pull relies
    on: the stamp returned by the pull MUST be exactly what makes the immediate
    re-pull a no-op, or the sync would oscillate (re-pull every cycle)."""
    be = FakeBackend([(tmp_path, "agents")])
    f = tmp_path / "alpha" / "session" / "handoff.yaml"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"old-m2-cache")
    be.s3[str(f)] = b"new-m1-flush"
    stats = _new_pull_stats()
    # First pull: local == baseline, S3 moved -> download + stamp new content.
    stamp = _mod._pull_one(be, f, dry_run=False, stats=stats,
                           baseline_md5=_md5(b"old-m2-cache"))
    assert stats["pulled"] == 1 and stamp == _md5(b"new-m1-flush")
    assert f.read_bytes() == b"new-m1-flush"
    # Second pull with the fresh stamp as baseline: local == S3 -> in-sync verdict,
    # nothing written, the same md5 returned (baseline stays recorded).
    stats2 = _new_pull_stats()
    again = _mod._pull_one(be, f, dry_run=False, stats=stats2, baseline_md5=stamp)
    assert stats2["in_sync"] == 1 and stats2["pulled"] == 0
    assert again == stamp == _md5(b"new-m1-flush")
    assert f.read_bytes() == b"new-m1-flush"  # untouched on the idempotent re-pull


def test_pull_continuity_end_to_end(tmp_path, monkeypatch):
    """Drives every manifest continuity name: pulls an absent file + an
    untouched-cache file whose S3 moved, protects a local-ahead file, and counts
    S3-absent ones. Counts derive from session-manifest.yaml (the SSOT) so
    registering a new continuity file doesn't rot a literal pin here."""
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setattr(_mod, "_SESSION_TIERS_LOADED", False)  # read real manifest fresh
    monkeypatch.setattr(_mod, "_SESSION_TIERS", None)
    agents_root = tmp_path / "agents"
    be = FakeBackend([(agents_root, "agents")])
    sess = agents_root / "alpha" / "session"
    sess.mkdir(parents=True)
    # handoff.yaml: local absent, S3 present -> pull
    be.s3[str(sess / "handoff.yaml")] = b"handoff-from-m1"
    # working-memory.yaml: local == baseline (untouched cache), S3 newer -> pull
    (sess / "working-memory.yaml").write_bytes(b"wm-old")
    be.s3[str(sess / "working-memory.yaml")] = b"wm-new-m1"
    # execution-diary.jsonl: local ahead of baseline (unpushed) -> NOT clobbered
    (sess / "execution-diary.jsonl").write_bytes(b"diary-local-ahead")
    be.s3[str(sess / "execution-diary.jsonl")] = b"diary-old-s3"
    _mod._save_manifest({
        "agents/alpha/session/working-memory.yaml": {"mtime": 1, "md5": _md5(b"wm-old")},
        "agents/alpha/session/execution-diary.jsonl": {"mtime": 1, "md5": _md5(b"diary-prior")},
    })
    stats = _mod.pull_continuity(be, "alpha")
    exact, _globs = _mod._load_session_tiers()
    n_continuity = sum(1 for t in exact.values() if t == "continuity")
    assert n_continuity >= 16  # sanity floor: manifest continuity set never shrinks silently
    assert stats["scanned"] == n_continuity
    assert set(stats["pulled_files"]) == {"handoff.yaml", "working-memory.yaml"}
    assert stats["pulled"] == 2
    assert stats["local_ahead_skipped"] == 1
    assert stats["s3_absent"] == n_continuity - 3  # all continuity names absent on S3 except the 3 seeded
    assert (sess / "handoff.yaml").read_bytes() == b"handoff-from-m1"
    assert (sess / "working-memory.yaml").read_bytes() == b"wm-new-m1"
    assert (sess / "execution-diary.jsonl").read_bytes() == b"diary-local-ahead"


def test_pull_continuity_failsafe_untrustworthy_manifest(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setattr(_mod, "_SESSION_TIERS_LOADED", True)
    monkeypatch.setattr(_mod, "_SESSION_TIERS", None)  # untrustworthy -> pull nothing
    be = FakeBackend([(tmp_path / "agents", "agents")])
    stats = _mod.pull_continuity(be, "alpha")
    assert "error" in stats and stats["pulled"] == 0 and stats["scanned"] == 0


# --- _sync_one baseline classification (H4b) -------------------------------
def test_sync_one_skips_stale_cache(tmp_path):
    """local == baseline (untouched cache), S3 moved (peer wrote) -> STALE -> skip,
    never clobber the peer's newer bytes."""
    be = FakeBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"v1")                          # local is the cached v1
    be.s3[str(f)] = b"v2-peer"                    # S3 moved to v2 by a peer
    stats = _new_stats()
    out = _mod._sync_one(be, f, dry_run=False, stats=stats,
                         baseline_md5=_md5(b"v1"), multi_machine=True)
    assert out is None                            # no baseline update on skip
    assert stats.get("stale_skipped") == 1 and stats["pushed"] == 0
    assert be.s3[str(f)] == b"v2-peer"            # peer bytes survive


def test_sync_one_pushes_legit_local_write(tmp_path):
    """local != baseline (we edited), S3 == baseline -> legit local write -> push."""
    be = FakeBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"v2-local")
    be.s3[str(f)] = b"v1"                         # S3 still at baseline v1
    stats = _new_stats()
    out = _mod._sync_one(be, f, dry_run=False, stats=stats,
                         baseline_md5=_md5(b"v1"), multi_machine=True)
    assert out == _md5(b"v2-local")
    assert stats["pushed"] == 1 and be.s3[str(f)] == b"v2-local"


def test_sync_one_skips_true_conflict(tmp_path):
    """both moved since baseline -> CONFLICT -> skip + warn, clobber neither side."""
    be = FakeBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"v2-local")
    be.s3[str(f)] = b"v2-peer"                    # both diverged from baseline v1
    stats = _new_stats()
    out = _mod._sync_one(be, f, dry_run=False, stats=stats,
                         baseline_md5=_md5(b"v1"), multi_machine=True)
    assert out is None
    assert stats.get("diverged_skipped") == 1 and stats["pushed"] == 0
    assert be.s3[str(f)] == b"v2-peer"


def test_sync_one_nobaseline_multimachine_skips(tmp_path):
    """diverged, no baseline, multi-machine -> cannot prove authority -> skip."""
    be = FakeBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"local")
    be.s3[str(f)] = b"remote"
    stats = _new_stats()
    out = _mod._sync_one(be, f, dry_run=False, stats=stats,
                         baseline_md5=None, multi_machine=True)
    assert out is None
    assert stats.get("nobaseline_skipped") == 1 and stats["pushed"] == 0
    assert be.s3[str(f)] == b"remote"


def test_sync_one_nobaseline_singlemachine_pushes(tmp_path):
    """diverged, no baseline, SINGLE machine -> local authoritative -> push
    (preserves the pre-H4 single-machine behavior)."""
    be = FakeBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"local")
    be.s3[str(f)] = b"remote"
    stats = _new_stats()
    out = _mod._sync_one(be, f, dry_run=False, stats=stats,
                         baseline_md5=None, multi_machine=False)
    assert out == _md5(b"local")
    assert stats["pushed"] == 1 and be.s3[str(f)] == b"local"


def test_sync_one_nobaseline_owncloud_reconciles_by_pull(tmp_path):
    """: diverged, no baseline, own-cloud authoritative -> PULL S3 -> local
    (adopt S3), NOT skip-forever. Never pushes (no clobber); returns S3's md5 as the
    adopted baseline so the next sweep settles to in-sync (deterministic)."""
    be = FakeBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"stale-local-cache")
    be.s3[str(f)] = b"S3-authoritative"
    stats = _new_stats()
    out = _mod._sync_one(be, f, dry_run=False, stats=stats,
                         baseline_md5=None, multi_machine=True,
                         own_cloud_authority=True)
    # Reconciled by pull: local now holds S3's bytes; S3 untouched (never pushed).
    assert f.read_bytes() == b"S3-authoritative"
    assert str(f) not in be.puts and be.s3[str(f)] == b"S3-authoritative"
    # Returns S3's md5 as the adopted baseline; counter incremented; not skipped.
    assert out == _md5(b"S3-authoritative")
    assert stats.get("nobaseline_reconciled") == 1
    assert stats.get("nobaseline_skipped", 0) == 0 and stats["pushed"] == 0


def test_sync_one_nobaseline_reconcile_settles_to_in_sync(tmp_path):
    """ determinism/termination: after the reconcile pull, a SECOND
    _sync_one on the same file (now local==S3) classifies in-sync — the reconcile
    does NOT re-fire every sweep (the indefinite-skip bug it replaces)."""
    be = FakeBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"stale-local-cache")
    be.s3[str(f)] = b"S3-authoritative"
    s1 = _new_stats()
    _mod._sync_one(be, f, dry_run=False, stats=s1, baseline_md5=None,
                   multi_machine=True, own_cloud_authority=True)
    # Second pass: local == S3 now -> in-sync, no reconcile, no push.
    s2 = _new_stats()
    out2 = _mod._sync_one(be, f, dry_run=False, stats=s2, baseline_md5=None,
                          multi_machine=True, own_cloud_authority=True)
    assert out2 == _md5(b"S3-authoritative")
    assert s2["in_sync"] == 1
    assert s2.get("nobaseline_reconciled", 0) == 0 and s2["pushed"] == 0


def test_sync_one_nobaseline_owncloud_dry_run_would_reconcile(tmp_path):
    """: dry-run counts nobaseline_would_reconcile and writes NOTHING —
    neither local nor S3 changes."""
    be = FakeBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"stale-local-cache")
    be.s3[str(f)] = b"S3-authoritative"
    stats = _new_stats()
    out = _mod._sync_one(be, f, dry_run=True, stats=stats,
                         baseline_md5=None, multi_machine=True,
                         own_cloud_authority=True)
    assert out is None
    assert stats.get("nobaseline_would_reconcile") == 1
    assert f.read_bytes() == b"stale-local-cache"   # local untouched (dry-run)
    assert str(f) not in be.puts and be.s3[str(f)] == b"S3-authoritative"


def test_sync_one_nobaseline_owncloud_refresh_failure_falls_back_to_skip(tmp_path):
    """: a transient refresh (S3 GET) failure must NOT crash or drop the
    local cache — it falls back to the conservative nobaseline_skipped so the next
    sweep retries."""
    be = FakeBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"stale-local-cache")
    be.s3[str(f)] = b"S3-authoritative"

    def _boom(path):
        raise RuntimeError("transient S3 GET failure")
    be.refresh = _boom
    stats = _new_stats()
    out = _mod._sync_one(be, f, dry_run=False, stats=stats,
                         baseline_md5=None, multi_machine=True,
                         own_cloud_authority=True)
    assert out is None
    assert stats.get("nobaseline_skipped") == 1
    assert stats.get("nobaseline_reconciled", 0) == 0
    # Local cache preserved (not dropped); S3 untouched.
    assert f.read_bytes() == b"stale-local-cache"
    assert be.s3[str(f)] == b"S3-authoritative"


def test_sync_one_nobaseline_multimachine_not_owncloud_still_skips(tmp_path):
    """ gating: multi-machine but NOT own-cloud (a pure local-backend
    MACHINE_MULTI test) has no single authority -> keeps the conservative skip.
    own_cloud_authority=False (its default), so the reconcile never fires off
    own-cloud — this pins the backward-compatible behavior."""
    be = FakeBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"local")
    be.s3[str(f)] = b"remote"
    stats = _new_stats()
    out = _mod._sync_one(be, f, dry_run=False, stats=stats,
                         baseline_md5=None, multi_machine=True,
                         own_cloud_authority=False)
    assert out is None
    assert stats.get("nobaseline_skipped") == 1
    assert stats.get("nobaseline_reconciled", 0) == 0
    assert be.s3[str(f)] == b"remote" and str(f) not in be.puts


def test_sync_one_absent_pushes_even_multimachine(tmp_path):
    """S3 absent -> new local content -> push (no peer bytes to clobber), any mode."""
    be = FakeBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"brand new")
    stats = _new_stats()
    out = _mod._sync_one(be, f, dry_run=False, stats=stats,
                         baseline_md5=None, multi_machine=True)
    assert out == _md5(b"brand new")
    assert stats["pushed"] == 1 and be.s3[str(f)] == b"brand new"


# --- multipart ETag handling (uncomparable -> honest defer, never clobber) --
class _MultipartBackend(FakeBackend):
    """Like FakeBackend but reports + fences on a MULTIPART etag ('<md5>-2') for
    every object — the case an md5-based comparison cannot resolve. Fencing stays
    self-consistent (stat and mirror_put use the same etag form) so a single-part
    PUT fence is not spuriously rejected."""
    def _etag(self, b):
        return '"' + _md5(b) + '-2"'

    def stat(self, path):
        b = self.s3.get(str(path))
        if b is None:
            return None
        return FileStat(version=self._etag(b), size=len(b), mtime_ns=0)

    def mirror_put(self, path, content, *, expected_version=None,
                   local_is_source=False):
        cur = self.s3.get(str(path))
        cur_etag = self._etag(cur) if cur is not None else None
        if expected_version is not None and expected_version != cur_etag:
            raise ConflictError(f"stale fence for {path}")
        self.s3[str(path)] = content
        self.puts.append(str(path))


def test_etag_is_multipart():
    assert _mod._etag_is_multipart('"abc123-2"') is True
    assert _mod._etag_is_multipart('"abc123"') is False
    assert _mod._etag_is_multipart("") is False


def test_sync_one_multipart_multimachine_defers_no_clobber(tmp_path):
    """A genuine local write to a file whose S3 ETag is multipart must NOT be
    mislabeled CONFLICT and dropped, and must NEVER clobber S3 -> honest defer.
    (Regression for the fresh-eyes finding: multipart etag -> false CONFLICT.)"""
    be = _MultipartBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"v2-local")                    # we edited locally
    be.s3[str(f)] = b"v1-peer"                    # S3 present, multipart etag
    stats = _new_stats()
    out = _mod._sync_one(be, f, dry_run=False, stats=stats,
                         baseline_md5=_md5(b"v1"), multi_machine=True)
    assert out is None
    assert stats.get("multipart_deferred") == 1
    assert stats["pushed"] == 0 and stats.get("diverged_skipped", 0) == 0
    assert be.puts == [] and be.s3[str(f)] == b"v1-peer"   # peer bytes survive


def test_sync_one_multipart_singlemachine_pushes(tmp_path):
    """Single-machine: no peer to clobber -> local authoritative -> push even
    though the S3 etag is multipart (uncomparable)."""
    be = _MultipartBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"local")
    be.s3[str(f)] = b"remote"
    stats = _new_stats()
    out = _mod._sync_one(be, f, dry_run=False, stats=stats,
                         baseline_md5=_md5(b"base"), multi_machine=False)
    assert out == _md5(b"local")
    assert stats["pushed"] == 1 and be.s3[str(f)] == b"local"


def test_pull_one_multipart_local_at_baseline_pulls(tmp_path):
    """: local == baseline but the S3 ETag is multipart (uncomparable)
    and S3 moved -> PULL. local==baseline proves nothing unpushed is masked, so the
    multipart object is S3-authoritative and safe to adopt -- the read-path twin of
    the 2026-07-02 _overwrite_decision freeze-avoidance fix (owncloud_backend.py
    L814-828). Before the baseline-gate-first reorder this DEFERRED unconditionally
    at bind, freezing the file behind a stale cache until the next force_fresh read
    healed it via _overwrite_decision. Supersedes the prior
    test_pull_one_multipart_etag_defers_no_clobber, whose local==baseline defer was
    exactly the over-conservatism this goal removes."""
    be = _MultipartBackend([(tmp_path, "agents")])
    f = tmp_path / "alpha" / "session" / "handoff.yaml"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"old-m2-cache")           # local == baseline (untouched cache)
    be.s3[str(f)] = b"new-m1-multipart"      # S3 moved; stat() reports it multipart
    stats = _new_pull_stats()
    out = _mod._pull_one(be, f, dry_run=False, stats=stats,
                         baseline_md5=_md5(b"old-m2-cache"))
    assert stats["pulled"] == 1 and stats["multipart_deferred"] == 0
    assert f.read_bytes() == b"new-m1-multipart"   # S3 adopted, not deferred
    assert out == _md5(b"new-m1-multipart")        # new content stamped as baseline


def test_pull_one_multipart_no_baseline_pulls(tmp_path):
    """ companion: no baseline + local present + S3 multipart ->
    S3-authoritative at bind -> PULL (matches _overwrite_decision L852-854). Before
    the reorder the unconditional multipart defer ran first and skipped it."""
    be = _MultipartBackend([(tmp_path, "agents")])
    f = tmp_path / "alpha" / "session" / "handoff.yaml"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"leftover")
    be.s3[str(f)] = b"s3-multipart-truth"
    stats = _new_pull_stats()
    out = _mod._pull_one(be, f, dry_run=False, stats=stats, baseline_md5=None)
    assert stats["pulled"] == 1 and stats["multipart_deferred"] == 0
    assert f.read_bytes() == b"s3-multipart-truth"
    assert out == _md5(b"s3-multipart-truth")


def test_pull_one_multipart_local_ahead_still_deferred(tmp_path):
    """ invariant: multipart is deferred ONLY when local != baseline.
    Local diverged from baseline (unpushed writes) AND S3 is multipart
    (uncomparable) -> cannot classify AND must not clobber -> DEFER, local intact.
    The reorder preserves this rb-2096 protection (the sole surviving bind-time
    multipart defer -- what the retired defers-no-clobber test guarded, now scoped
    to the case where deferring is genuinely correct)."""
    be = _MultipartBackend([(tmp_path, "agents")])
    f = tmp_path / "alpha" / "session" / "handoff.yaml"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"local-unpushed-edit")    # local != baseline
    be.s3[str(f)] = b"s3-multipart"
    stats = _new_pull_stats()
    out = _mod._pull_one(be, f, dry_run=False, stats=stats,
                         baseline_md5=_md5(b"prior-baseline"))
    assert out is None and stats["multipart_deferred"] == 1 and stats["pulled"] == 0
    assert f.read_bytes() == b"local-unpushed-edit"   # NOT clobbered


# --- sweep --full clobber prevention (the money tests) ---------------------
def test_sweep_full_does_not_clobber_peer_write(tmp_path, monkeypatch):
    """THE machine-2 hazard: a file this machine only CACHED (local == last sync)
    that a PEER then moved on S3 must NOT be pushed back stale by a --full sweep.
    The baseline md5 catches it; the If-Match fence alone would not."""
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("MACHINE_MULTI", "1")
    roots = _build_tree(tmp_path)
    be = FakeBackend(roots)
    _mod.sweep(be, only_root=None, dry_run=False, use_manifest=True, full=True)
    node = tmp_path / "world" / "knowledge" / "node.md"
    assert be.s3[str(node)] == b"node body"
    be.puts.clear()
    be.s3[str(node)] = b"PEER NEWER BYTES"        # a peer moved S3; local unchanged
    stats = _mod.sweep(be, only_root=None, dry_run=False,
                       use_manifest=True, full=True)
    assert str(node) not in be.puts
    assert be.s3[str(node)] == b"PEER NEWER BYTES"   # peer bytes survive --full
    assert stats["stale_skipped"] >= 1


def test_sweep_full_pushes_legit_local_edit_multimachine(tmp_path, monkeypatch):
    """Complement: on machine-2, a file WE edited (local != baseline, S3 ==
    baseline) still pushes on --full — proves the stale-skip is not over-broad."""
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("MACHINE_MULTI", "1")
    roots = _build_tree(tmp_path)
    be = FakeBackend(roots)
    _mod.sweep(be, only_root=None, dry_run=False, use_manifest=True, full=True)
    node = tmp_path / "world" / "knowledge" / "node.md"
    be.puts.clear()
    node.write_bytes(b"node body EDITED HERE")    # WE edited; S3 still at baseline
    stats = _mod.sweep(be, only_root=None, dry_run=False,
                       use_manifest=True, full=True)
    assert str(node) in be.puts
    assert be.s3[str(node)] == b"node body EDITED HERE"


def test_sweep_owncloud_reconciles_nobaseline_by_pull_no_clobber(tmp_path, monkeypatch):
    """H4c /  + : under own-cloud the periodic sweep must NEVER
    PUSH a no-baseline local file that DIVERGES from a PRESENT S3 object (pushing a
    fresh-clone init-mind default would CLOBBER the learned S3 state). Pre-g-328-22
    the sweep DEFERRED indefinitely (nobaseline_skipped) — clobber-safe, but the
    cache stayed frozen on the stale local default ~24h+ (root cause #3 of the
    2026-07-04 fleet-wedge). g-328-22 replaces the indefinite skip with a
    DETERMINISTIC S3-authoritative reconcile: PULL S3 -> local (still never pushes,
    so S3 is still never clobbered) and adopt the baseline, so the agent runs on the
    learned S3 state rather than the fresh-clone default. S3-ABSENT files still push
    (first bootstrap intact)."""
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    # Own-all (None) so the agents-dir prune does not fire — this test targets the
    # WORLD/META no-baseline reconcile, driven by the sweep's own-cloud flag, not by
    # agent ownership. With _owned_agents -> None, _multi_machine is False, so the
    # behavior below comes purely from the own-cloud branch.
    monkeypatch.setattr(_mod, "_owned_agents", lambda be=None: None)
    assert _mod._multi_machine() is False          # precondition: would push pre-H4
    roots = _build_tree(tmp_path)
    be = FakeBackend(roots)
    # S3 already holds AUTHORITATIVE learned content for node.md (diverges from the
    # local default b"node body"); NO manifest baseline (use_manifest=False).
    node = tmp_path / "world" / "knowledge" / "node.md"
    s3_authoritative = b"S3 LEARNED AUTHORITATIVE META (adopt me)"
    be.s3[str(node)] = s3_authoritative
    # self.md is ABSENT on S3 -> the first-bootstrap push path must still fire.
    self_md = tmp_path / "agents" / "alpha" / "self.md"
    stats = _mod.sweep(be, only_root=None, dry_run=False,
                       use_manifest=False, full=True)
    # Clobber prevention: a no-baseline file diverging from PRESENT S3 is NEVER
    # pushed — S3 keeps its authoritative bytes.
    assert str(node) not in be.puts
    assert be.s3[str(node)] == s3_authoritative
    # Deterministic reconcile (): the sweep PULLED S3 -> local, so the local
    # cache now holds the authoritative bytes (no longer the stale local default).
    assert node.read_bytes() == s3_authoritative
    assert stats.get("nobaseline_reconciled", 0) >= 1
    # First bootstrap intact: an S3-absent governed file still pushes under own-cloud.
    assert str(self_md) in be.puts
    assert be.s3[str(self_md)] == b"identity"


# --- sweep agent-dir ownership scoping (H4a) -------------------------------
def test_sweep_prunes_unowned_agent_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setattr(_mod, "_owned_agents", lambda be=None: {"alpha"})
    roots = _build_tree(tmp_path)
    bravo = tmp_path / "agents" / "bravo" / "self.md"   # a peer agent we don't own
    bravo.parent.mkdir(parents=True, exist_ok=True)
    bravo.write_bytes(b"bravo identity")
    be = FakeBackend(roots)
    stats = _mod.sweep(be, only_root=None, dry_run=False,
                       use_manifest=True, full=True)
    assert str(tmp_path / "agents" / "alpha" / "self.md") in be.puts
    assert str(bravo) not in be.puts              # pruned (peer cache)
    assert stats["pruned_agents"] == 1
    # WHICH dir was pruned, not just how many (guard-1579 — owncloud-flush.sh
    # prints the names so an operator can tell whether the dir they just wrote
    # to is the unpushable one).
    assert stats["pruned_agent_names"] == ["bravo"]
    # The name list must never disagree with the count it explains: both are
    # derived from the same keep list, and this pins that invariant so a future
    # edit cannot advance one without the other.
    assert len(stats["pruned_agent_names"]) == stats["pruned_agents"]


def test_sweep_owns_all_agents_when_unset(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    roots = _build_tree(tmp_path)                 # local backend (fixture) => own all
    bravo = tmp_path / "agents" / "bravo" / "self.md"
    bravo.parent.mkdir(parents=True, exist_ok=True)
    bravo.write_bytes(b"bravo identity")
    be = FakeBackend(roots)
    stats = _mod.sweep(be, only_root=None, dry_run=False,
                       use_manifest=True, full=True)
    assert str(tmp_path / "agents" / "alpha" / "self.md") in be.puts
    assert str(bravo) in be.puts                  # own all agents (local backend)
    assert stats["pruned_agents"] == 0
    # Non-vacuity control for the two assertions above: the name list is EMPTY
    # when nothing is pruned, so a name-collector that blindly recorded every
    # dir it walked would fail here rather than passing both directions.
    assert stats["pruned_agent_names"] == []


# --- sweep per-agent flush scope (§6 /stop flush — ) --------------
def test_sweep_only_agent_scopes_to_one_owned_dir(tmp_path, monkeypatch):
    """only_agent=<name> flushes exactly agents/<name>/ and prunes every sibling
    agent dir — the per-agent /stop flush scope (design §6). With own-all
    (local backend), the only_agent narrowing alone drops siblings."""
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    roots = _build_tree(tmp_path)                 # local backend => own all
    bravo = tmp_path / "agents" / "bravo" / "self.md"
    bravo.parent.mkdir(parents=True, exist_ok=True)
    bravo.write_bytes(b"bravo identity")
    be = FakeBackend(roots)
    stats = _mod.sweep(be, only_root="agents", dry_run=False,
                       use_manifest=True, full=True, only_agent="alpha")
    assert str(tmp_path / "agents" / "alpha" / "self.md") in be.puts
    assert str(bravo) not in be.puts              # sibling pruned by only_agent
    assert stats["pruned_agents"] == 1            # bravo pruned, alpha kept
    # Names are collected on the only_agent narrowing too, not just the
    # owned-prune — the two filters share one keep list.
    assert stats["pruned_agent_names"] == ["bravo"]


def test_sweep_only_agent_never_pushes_unowned_target(tmp_path, monkeypatch):
    """SAFETY (§6): naming an UNOWNED agent in only_agent yields an EMPTY flush.
    The ownership filter drops the dir BEFORE the only_agent narrowing, so a
    mis-targeted per-agent flush can never push a peer's stale cache — even when
    --agent explicitly names that peer."""
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setattr(_mod, "_owned_agents", lambda be=None: {"alpha"})  # own only alpha
    roots = _build_tree(tmp_path)
    bravo = tmp_path / "agents" / "bravo" / "self.md"    # a peer we do NOT own
    bravo.parent.mkdir(parents=True, exist_ok=True)
    bravo.write_bytes(b"bravo identity")
    be = FakeBackend(roots)
    _mod.sweep(be, only_root="agents", dry_run=False,
               use_manifest=True, full=True, only_agent="bravo")
    assert be.puts == []                          # unowned target => nothing pushed
    assert str(bravo) not in be.puts              # peer cache never clobbered


def test_sweep_only_agent_none_preserves_full_owned_walk(tmp_path, monkeypatch):
    """only_agent=None (the default — full-owned /stop flush) is byte-identical
    to the pre-g-1339 behavior: every owned agent dir is walked."""
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    roots = _build_tree(tmp_path)                 # own all (unset)
    bravo = tmp_path / "agents" / "bravo" / "self.md"
    bravo.parent.mkdir(parents=True, exist_ok=True)
    bravo.write_bytes(b"bravo identity")
    be = FakeBackend(roots)
    _mod.sweep(be, only_root="agents", dry_run=False,
               use_manifest=True, full=True, only_agent=None)
    assert str(tmp_path / "agents" / "alpha" / "self.md") in be.puts
    assert str(bravo) in be.puts                  # default => all owned agents flushed


# --- sync_file ownership (H4a, single-file PostToolUse path) ----------------
def test_sync_file_skips_unowned_agent(tmp_path, monkeypatch):
    monkeypatch.setattr(_mod, "_owned_agents", lambda be=None: {"alpha"})
    agents = tmp_path / "agents"
    bravo = agents / "bravo" / "self.md"
    bravo.parent.mkdir(parents=True, exist_ok=True)
    bravo.write_bytes(b"bravo body")
    be = FakeBackend([(agents, "agents")])
    rc = _mod.sync_file(be, bravo, dry_run=False)
    assert rc == 0 and be.puts == []              # peer file never pushed


def test_sync_file_pushes_owned_agent(tmp_path, monkeypatch):
    monkeypatch.setattr(_mod, "_owned_agents", lambda be=None: {"alpha"})
    agents = tmp_path / "agents"
    alpha = agents / "alpha" / "self.md"
    alpha.parent.mkdir(parents=True, exist_ok=True)
    alpha.write_bytes(b"alpha body")
    be = FakeBackend([(agents, "agents")])
    _mod.sync_file(be, alpha, dry_run=False)
    assert be.puts == [str(alpha.resolve())]      # owned file pushed


def test_sync_file_skips_session_machine_local(tmp_path):
    # The PostToolUse single-file path must NOT push a session machine_local
    # file (liveness/identity) — same denylist as the sweep.
    agents = tmp_path / "agents"
    f = agents / "alpha" / "session" / "agent-state"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"RUNNING")
    be = FakeBackend([(agents, "agents")])
    rc = _mod.sync_file(be, f, dry_run=False)
    assert rc == 0 and be.puts == []


def test_sync_file_pushes_session_continuity(tmp_path):
    # A session continuity file (handoff.yaml) IS pushed by the single-file path.
    agents = tmp_path / "agents"
    f = agents / "alpha" / "session" / "handoff.yaml"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"next_focus: x")
    be = FakeBackend([(agents, "agents")])
    _mod.sync_file(be, f, dry_run=False)
    assert be.puts == [str(f.resolve())]


# --- sync_file dir-exclusion () -----------------------------------
# The single-file lane must skip every path the sweep walk-prunes via
# _EXCLUDE_DIRS, answering machine_local (the push hook's by-design verdict).
@pytest.mark.parametrize("root_name,rel", [
    ("agents", "alpha/sessions/sid-1/scratch/f.txt"),
    ("world", "presence/alpha.jsonl"),
    ("world", ".history/knowledge/node.md"),
    ("world", ".history.pre-move/knowledge/node.md"),   #  prefix form
])
def test_sync_file_skips_excluded_dir_as_machine_local(tmp_path, monkeypatch,
                                                       root_name, rel):
    monkeypatch.setattr(_mod, "_owned_agents", lambda be=None: {"alpha"})
    root = tmp_path / root_name
    f = root / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"box-local")
    be = FakeBackend([(root, root_name)])
    stats = {}
    rc = _mod.sync_file(be, f, dry_run=False, stats_out=stats)
    assert rc == 0 and be.puts == []
    assert stats.get("reason") == "machine_local"


def test_sync_file_pushes_world_file_outside_excluded_dirs(tmp_path):
    # Control for the world rows above: the same root pushes an ordinary file,
    # so their skips come from the dir check, not from the fixture.
    world = tmp_path / "world"
    f = world / "knowledge" / "node.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(b"shared")
    be = FakeBackend([(world, "world")])
    _mod.sync_file(be, f, dry_run=False)
    assert be.puts == [str(f.resolve())]


def test_sync_file_peer_session_scratch_is_machine_local_not_peer_agent(tmp_path,
                                                                        monkeypatch):
    # On a box that does not own bravo, bravo's session scratch must answer
    # machine_local (quiet, by design), not peer_agent (the hook's "Nothing
    # delivers it" advisory). The self.md arm keeps H4a itself pinned.
    monkeypatch.setattr(_mod, "_owned_agents", lambda be=None: {"alpha"})
    agents = tmp_path / "agents"
    scratch = agents / "bravo" / "sessions" / "sid-9" / "scratch" / "f.txt"
    peer = agents / "bravo" / "self.md"
    for p in (scratch, peer):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    be = FakeBackend([(agents, "agents")])
    reasons = {}
    for p in (scratch, peer):
        stats = {}
        _mod.sync_file(be, p, dry_run=False, stats_out=stats)
        reasons[p.name] = stats.get("reason")
    assert reasons == {"f.txt": "machine_local", "self.md": "peer_agent"}
    assert be.puts == []


# === Phase 7: end-to-end capstone — flush -> machine-move -> pull ===========
# The push-side (sweep) and pull-side (pull_continuity) are each unit-tested
# above in isolation. These two capstone tests chain them through ONE
# FakeBackend S3 store so a regression that breaks the HANDOFF between the two
# sides — e.g. a key-shape mismatch where _sync_one writes be.s3[K1] but
# _pull_one stats be.s3[K2] — is caught. They drive the EXACT argument tuple the
# production flush endpoint uses (only_root=None, dry_run=False,
# use_manifest=True, full=False — the SSOT shared with the periodic sweep
# thread); with a single agents root registered, only_root=None walks just it.

def test_e2e_flush_then_pull_round_trips_continuity(tmp_path, monkeypatch):
    """machine-1 /stop flush -> machine move -> machine-2 /start pull.

    Drives ALL THREE tiers in one round-trip so the pull's continuity-tier
    filter is load-bearing within this single test:
      - handoff.yaml (continuity)  survives the move, resumes byte-identical.
      - agent-state (machine_local) never reaches S3 -> no phantom RUNNING on m2.
      - quiescence-audit.jsonl (ephemeral) DOES reach S3 (the flush mirrors it)
        but is NOT pulled — proving the pull excludes a non-continuity file that
        is genuinely present in S3, not merely one that was never pushed.
    This is the user's exact failure scenario — stop alpha on m1, start alpha on
    m2 — proven closed across all three steps."""
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setattr(_mod, "_SESSION_TIERS_LOADED", False)  # real manifest fresh
    monkeypatch.setattr(_mod, "_SESSION_TIERS", None)
    agents_root = tmp_path / "agents"
    be = FakeBackend([(agents_root, "agents")])
    sess = agents_root / "alpha" / "session"
    sess.mkdir(parents=True)
    handoff = sess / "handoff.yaml"
    state = sess / "agent-state"
    eph = sess / "quiescence-audit.jsonl"
    body = b"session: 50\nnext_focus: session-continuity\n"
    handoff.write_bytes(body)          # continuity    -> must cross machines
    state.write_bytes(b"RUNNING")      # machine_local  -> must NOT cross machines
    eph.write_bytes(b'{"q":1}\n')      # ephemeral      -> synced, NOT pulled

    # --- machine-1: /stop graceful flush (D6.7), exact production args -------
    _mod.sweep(be, only_root=None, dry_run=False, use_manifest=True, full=False)
    assert str(handoff) in be.s3, "continuity handoff.yaml must reach S3"
    assert str(eph) in be.s3, "ephemeral file must reach S3 (mirrored, not pulled)"
    assert str(state) not in be.s3, "machine_local agent-state must NOT reach S3"

    # --- machine move: a fresh machine has no local session state -----------
    handoff.unlink()
    state.unlink()
    eph.unlink()

    # --- machine-2: /start continuity pull (Step 2.6) -----------------------
    stats = _mod.pull_continuity(be, "alpha")
    assert "error" not in stats
    assert "handoff.yaml" in stats["pulled_files"]
    assert handoff.read_bytes() == body, "handoff resumes byte-identical on m2"
    # the liveness marker did NOT cross -> no phantom runner on the new machine
    assert "agent-state" not in stats["pulled_files"]
    assert not state.exists()
    # the ephemeral file WAS in S3 yet the continuity-tier filter excluded it
    # from the pull -> it is the filter, not absence-from-S3, doing the work
    assert "quiescence-audit.jsonl" not in stats["pulled_files"]
    assert not eph.exists(), "ephemeral present in S3 must STILL not be pulled"


def test_e2e_ephemeral_synced_but_not_pulled(tmp_path, monkeypatch):
    """The third tier: ephemeral telemetry (obligation-audit.jsonl) IS mirrored
    to S3 by the flush sweep (so a dead machine's telemetry is not lost) but is
    NOT in the continuity pull-set, so a fresh machine does not re-materialize
    it — by design, ephemeral telemetry is per-machine and harmless to leave
    behind. This guards against an over-broad pull that would resurrect
    machine-1's transient telemetry onto machine-2."""
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setattr(_mod, "_SESSION_TIERS_LOADED", False)
    monkeypatch.setattr(_mod, "_SESSION_TIERS", None)
    agents_root = tmp_path / "agents"
    be = FakeBackend([(agents_root, "agents")])
    sess = agents_root / "alpha" / "session"
    sess.mkdir(parents=True)
    eph = sess / "obligation-audit.jsonl"   # sync_tier == ephemeral
    eph.write_bytes(b'{"obligation":"x","ts":1}\n')

    # flush: ephemeral IS mirrored (ephemeral -> not machine_local -> syncs)
    _mod.sweep(be, only_root=None, dry_run=False, use_manifest=True, full=False)
    assert str(eph) in be.s3, "ephemeral file must be mirrored by the flush sweep"

    # machine move
    eph.unlink()

    # pull: ephemeral is NOT in the continuity pull-set -> not restored
    stats = _mod.pull_continuity(be, "alpha")
    assert "error" not in stats
    assert "obligation-audit.jsonl" not in stats["pulled_files"]
    assert not eph.exists(), "ephemeral must NOT be pulled on a machine-move"


# === Phase 5 (file-model): temp/ working-doc store cross-machine pull ========
# temp/ filenames are dynamic timestamps (not manifest-enumerable like the
# session continuity set), so pull_temp lists S3 by prefix and _pull_one()'s
# each, reusing the same no-clobber baseline gate. These prove the prefix walk,
# the drained/ recursion, the no-clobber inheritance, and the shared-manifest
# wiring into pull_continuity (the single-save invariant).

def test_pull_temp_local_absent_pulls(tmp_path):
    """Fresh machine-move: S3 holds a temp working doc, local temp/ is empty ->
    pull it down so 'search through temp' works on the new machine."""
    agents_root = tmp_path / "agents"
    be = FakeBackend([(agents_root, "agents")])
    f = agents_root / "alpha" / "temp" / "design-2026-06-02.md"
    be.s3[str(f)] = b"design body from m1"
    stats = _mod.pull_temp(be, "alpha", _manifest={}, _new_manifest={})
    assert stats["scanned"] == 1 and stats["pulled"] == 1
    assert stats["pulled_files"] == ["temp/design-2026-06-02.md"]
    assert f.read_bytes() == b"design body from m1"


def test_pull_temp_in_sync_skips(tmp_path):
    """Local == S3 -> already current -> no pull, no clobber."""
    agents_root = tmp_path / "agents"
    be = FakeBackend([(agents_root, "agents")])
    f = agents_root / "alpha" / "temp" / "audit.md"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"same")
    be.s3[str(f)] = b"same"
    stats = _mod.pull_temp(be, "alpha", _manifest={}, _new_manifest={})
    assert stats["in_sync"] == 1 and stats["pulled"] == 0


def test_pull_temp_local_ahead_not_clobbered(tmp_path):
    """Unpushed local temp edit (local diverged from baseline) -> NEVER clobber,
    even though S3 differs. Inherits _pull_one's local-ahead guard via the
    manifest baseline keyed by the temp/ rel-key."""
    agents_root = tmp_path / "agents"
    be = FakeBackend([(agents_root, "agents")])
    f = agents_root / "alpha" / "temp" / "notes.md"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"local-unpushed-edit")
    be.s3[str(f)] = b"older-s3"
    rel = "agents/alpha/temp/notes.md"
    stats = _mod.pull_temp(
        be, "alpha",
        _manifest={rel: {"mtime": 1, "md5": _md5(b"prior-baseline")}},
        _new_manifest={})
    assert stats["local_ahead_skipped"] == 1 and stats["pulled"] == 0
    assert f.read_bytes() == b"local-unpushed-edit"  # NOT clobbered


def test_pull_temp_drained_subdir_pulled(tmp_path):
    """The one sanctioned subdir (drained/) is recursed: a drained audit file in
    S3 is pulled so the drain audit trail survives a machine-move."""
    agents_root = tmp_path / "agents"
    be = FakeBackend([(agents_root, "agents")])
    flat = agents_root / "alpha" / "temp" / "live.md"
    drained = agents_root / "alpha" / "temp" / "drained" / "2026-05-old.md"
    be.s3[str(flat)] = b"live doc"
    be.s3[str(drained)] = b"already-drained doc"
    stats = _mod.pull_temp(be, "alpha", _manifest={}, _new_manifest={})
    assert stats["pulled"] == 2
    assert set(stats["pulled_files"]) == {"temp/live.md", "temp/drained/2026-05-old.md"}
    assert drained.read_bytes() == b"already-drained doc"


def test_pull_temp_never_pulls_session_scratch(tmp_path):
    """temp/scratch/ is machine-local (one temp home, 2026-11-09): a remote copy is
    a leftover from before the exclusion, and pulling it would resurrect what
    housekeeping lane S deleted. Same fixture shape as the drained/ test above."""
    agents_root = tmp_path / "agents"
    be = FakeBackend([(agents_root, "agents")])
    loose = agents_root / "alpha" / "temp" / "scratch" / "old-dump.json"
    live = agents_root / "alpha" / "temp" / "live.md"
    be.s3[str(loose)] = b"{}"
    be.s3[str(live)] = b"live doc"
    stats = _mod.pull_temp(be, "alpha", _manifest={}, _new_manifest={})
    assert stats["pulled_files"] == ["temp/live.md"]
    assert not loose.exists()


def test_pull_temp_drained_twin_root_skipped(tmp_path):
    """: a root key temp/<name> whose drained twin temp/drained/<name>
    also exists on S3 is a STALE pre-drain leftover (the sync layer has no
    move/delete propagation). pull_temp must SKIP the root twin — pulling it would
    RESURRECT the drained file at the root on every /start (the drain treadmill).
    The drained copy IS still pulled (archive survives) and a genuine non-twinned
    root file still pulls (no over-veto)."""
    agents_root = tmp_path / "agents"
    be = FakeBackend([(agents_root, "agents")])
    temp = agents_root / "alpha" / "temp"
    root_twin = temp / "felt-sense-2026-07-08.md"                 # stale root leftover
    drained_twin = temp / "drained" / "felt-sense-2026-07-08.md"  # live archive
    genuine = temp / "fresh-brief.md"                             # real cross-box doc
    be.s3[str(root_twin)] = b"stale pre-drain body"
    be.s3[str(drained_twin)] = b"drained archive body"
    be.s3[str(genuine)] = b"genuine cross-box doc"
    stats = _mod.pull_temp(be, "alpha", _manifest={}, _new_manifest={})
    assert stats["skipped_drained_twins"] == 1
    assert not root_twin.exists(), "stale root twin must NOT be resurrected"
    assert drained_twin.read_bytes() == b"drained archive body"
    assert genuine.read_bytes() == b"genuine cross-box doc"
    assert set(stats["pulled_files"]) == {
        "temp/drained/felt-sense-2026-07-08.md", "temp/fresh-brief.md"}


def test_pull_temp_local_drained_twin_vetoes_root(tmp_path):
    """The drain->remote-push window: a file drained LOCALLY
    (temp/drained/<name> exists on disk) but not yet pushed to the remote
    drained/ prefix, while the remote root twin temp/<name> still exists. The
    LOCAL drained twin must veto the root pull so the just-drained file is not
    resurrected before its drained copy reaches S3."""
    agents_root = tmp_path / "agents"
    be = FakeBackend([(agents_root, "agents")])
    temp = agents_root / "alpha" / "temp"
    (temp / "drained").mkdir(parents=True)
    (temp / "drained" / "note.md").write_bytes(b"locally drained")  # local only
    be.s3[str(temp / "note.md")] = b"stale remote root twin"        # remote root
    stats = _mod.pull_temp(be, "alpha", _manifest={}, _new_manifest={})
    assert stats["skipped_drained_twins"] == 1
    assert stats["pulled"] == 0
    assert not (temp / "note.md").exists(), "local drained twin must veto root pull"


def test_pull_temp_empty_no_error(tmp_path):
    """No temp/ objects in S3 -> empty prefix listing -> scanned 0, no error
    (the common single-machine / fresh-agent case)."""
    agents_root = tmp_path / "agents"
    be = FakeBackend([(agents_root, "agents")])
    stats = _mod.pull_temp(be, "alpha", _manifest={}, _new_manifest={})
    assert stats["scanned"] == 0 and stats["pulled"] == 0
    assert "error" not in stats and stats["errors"] == 0


def test_pull_temp_updates_shared_manifest_in_place(tmp_path):
    """pull_temp mutates the passed _new_manifest in place (rather than saving its
    own) so pull_continuity's single _save_manifest persists BOTH the session and
    temp baselines — the double-save-clobber hazard this wiring guards against."""
    agents_root = tmp_path / "agents"
    be = FakeBackend([(agents_root, "agents")])
    f = agents_root / "alpha" / "temp" / "x.md"
    be.s3[str(f)] = b"pulled body"
    new_manifest = {"agents/alpha/session/handoff.yaml": {"mtime": 9, "md5": "sess"}}
    _mod.pull_temp(be, "alpha", _manifest={}, _new_manifest=new_manifest)
    # session entry preserved AND temp entry added to the SAME dict object
    assert new_manifest["agents/alpha/session/handoff.yaml"] == {"mtime": 9, "md5": "sess"}
    assert new_manifest["agents/alpha/temp/x.md"]["md5"] == _md5(b"pulled body")


def _seed_continuity_plus_temp(tmp_path, monkeypatch):
    """Shared fixture body for the include_temp pair below: one continuity file
    and one temp working doc, both present ONLY on S3 (the machine-move shape)."""
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setattr(_mod, "_SESSION_TIERS_LOADED", False)  # real manifest fresh
    monkeypatch.setattr(_mod, "_SESSION_TIERS", None)
    agents_root = tmp_path / "agents"
    be = FakeBackend([(agents_root, "agents")])
    sess = agents_root / "alpha" / "session"
    sess.mkdir(parents=True)
    be.s3[str(sess / "handoff.yaml")] = b"handoff-from-m1"          # continuity
    be.s3[str(agents_root / "alpha" / "temp" / "brief.md")] = b"brief body"  # temp
    return be, agents_root, sess


def test_pull_continuity_also_pulls_temp_when_opted_in(tmp_path, monkeypatch):
    """Integration: with include_temp=True a continuity session file AND a temp
    working doc both cross the machine-move in one call, both appear in
    pulled_files, and the temp sub-stats are exposed."""
    be, agents_root, sess = _seed_continuity_plus_temp(tmp_path, monkeypatch)
    stats = _mod.pull_continuity(be, "alpha", include_temp=True)
    assert "error" not in stats
    assert "handoff.yaml" in stats["pulled_files"]
    assert "temp/brief.md" in stats["pulled_files"]
    assert stats["temp"]["pulled"] == 1
    assert (agents_root / "alpha" / "temp" / "brief.md").read_bytes() == b"brief body"
    assert (sess / "handoff.yaml").read_bytes() == b"handoff-from-m1"


def test_pull_continuity_skips_temp_by_default(tmp_path, monkeypatch):
    """ regression pin — THE DEFAULT. Identical seed to the opt-in test
    above; the ONLY difference is the absent include_temp. temp/ is not
    continuity-tier (session-manifest.yaml does not list it), and sweeping it by
    default made the /start pull's cost scale with scratch population rather than
    with the continuity set: measured cc-04 2026-08-02, scanned=1590 / 164.6s
    against a 90s ceiling, with 123 of 125 pulled files being temp scratch.

    Asserting on `scanned` (not just pulled_files) is the load-bearing half: the
    cost being fixed is the S3 prefix LIST plus a fetch per object, so a version
    that swept temp/ and merely declined to WRITE the files would still be slow
    and would still pass a pulled_files-only assertion."""
    be, agents_root, sess = _seed_continuity_plus_temp(tmp_path, monkeypatch)
    stats = _mod.pull_continuity(be, "alpha")
    assert "error" not in stats
    assert "handoff.yaml" in stats["pulled_files"], "continuity still resumes"
    assert (sess / "handoff.yaml").read_bytes() == b"handoff-from-m1"
    # the temp doc is present on S3 and STILL not pulled -> it is the default,
    # not absence-from-S3, doing the work (mirrors the ephemeral-tier test above)
    assert "temp/brief.md" not in stats["pulled_files"]
    assert not (agents_root / "alpha" / "temp" / "brief.md").exists()
    assert "temp" not in stats, "no temp sub-stats when the sweep never ran"
    exact, _globs = _mod._load_session_tiers()
    n_continuity = sum(1 for t in exact.values() if t == "continuity")
    assert stats["scanned"] == n_continuity, (
        "scanned must be bounded by the manifest continuity set, not by temp/")


def test_pull_temp_list_dir_failure_counts_error_no_crash(tmp_path):
    """A network/credential failure listing the temp/ prefix is counted +
    surfaced, never crashes the surrounding /start pull (non-fatal — session
    resume is the critical path)."""
    agents_root = tmp_path / "agents"

    class _Raises(FakeBackend):
        def list_dir(self, path):
            raise OSError("network down")

    be = _Raises([(agents_root, "agents")])
    stats = _mod.pull_temp(be, "alpha", _manifest={}, _new_manifest={})
    assert stats["errors"] == 1 and stats["scanned"] == 0 and stats["pulled"] == 0
    assert "error" in stats


def test_pull_temp_dry_run_no_side_effects(tmp_path):
    """dry_run lists what WOULD pull but materializes nothing on disk and writes
    no manifest entry."""
    agents_root = tmp_path / "agents"
    be = FakeBackend([(agents_root, "agents")])
    f = agents_root / "alpha" / "temp" / "x.md"
    be.s3[str(f)] = b"would pull"
    new_manifest = {}
    stats = _mod.pull_temp(be, "alpha", dry_run=True, _manifest={}, _new_manifest=new_manifest)
    assert stats["would_pull"] == 1 and stats["pulled"] == 0
    assert not f.exists()            # nothing materialized
    assert new_manifest == {}        # no baseline written in dry-run


# --- fresh-box firmware materialization () -------------------------
def _fw_backend(tmp_path, files):
    """FakeBackend with a `world` root; `files` maps rel-path-under-world -> bytes,
    seeded into fake S3 ONLY (local absent — the fresh-box case materialize_firmware
    exists to fix)."""
    world = tmp_path / "world"
    be = FakeBackend([(world, "world")])
    for rel, content in files.items():
        be.s3[str(world / rel)] = content
    return be, world


def test_materialize_firmware_local_backend_noop(tmp_path, monkeypatch):
    # STORAGE_BACKEND unset by the autouse fixture -> local -> pure no-op, no marker.
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    be, world = _fw_backend(tmp_path, {"scripts/email-send.sh": b"x"})
    stats = _mod.materialize_firmware(be, tmp_path)
    assert stats["skipped"] == "local backend (no-op)"
    assert stats["pulled"] == 0
    assert not (world / "scripts" / "email-send.sh").exists()
    assert not (tmp_path / "mind_api" / "state" / ".firmware-materialized").exists()


def test_materialize_firmware_pulls_world_scripts(tmp_path, monkeypatch):
    # own-cloud + no marker -> the two verified day-1 breakage scripts materialize
    # locally + the one-time marker is written.
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    be, world = _fw_backend(tmp_path, {
        "scripts/email-send.sh": b"#!/usr/bin/env bash\necho send\n",
        "scripts/output-style-mode-guard.sh": b"#!/usr/bin/env bash\nexit 0\n",
    })
    stats = _mod.materialize_firmware(be, tmp_path)
    assert stats["skipped"] is None
    assert stats["pulled"] == 2
    assert (world / "scripts" / "email-send.sh").read_bytes().startswith(b"#!/usr/bin/env bash")
    assert (world / "scripts" / "output-style-mode-guard.sh").exists()
    assert "world/scripts" in stats["materialized_roots"]
    assert (tmp_path / "mind_api" / "state" / ".firmware-materialized").exists()


def test_materialize_firmware_pulls_world_conventions(tmp_path, monkeypatch):
    # : a fresh box's first session ran 17 minutes without its conventions,
    # and load-conventions.sh says nothing about a name it cannot find on the mirror.
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    be, world = _fw_backend(tmp_path, {"conventions/post-execution.md": b"# Post-Execution\n"})
    stats = _mod.materialize_firmware(be, tmp_path)
    assert stats["pulled"] == 1
    assert (world / "conventions" / "post-execution.md").read_bytes() == b"# Post-Execution\n"


def test_materialize_firmware_marker_skips_rerun_inside_window(tmp_path, monkeypatch):
    # A re-run INSIDE the recheck window is a one-stat no-op — the marker is a COST
    # throttle, so a script added to S3 seconds after the first materialization is
    # not pulled until the window elapses. (Before  this skip was
    # PERMANENT; the assertion below now pins the window, not "forever".)
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    be, world = _fw_backend(tmp_path, {"scripts/email-send.sh": b"x"})
    _mod.materialize_firmware(be, tmp_path)  # first run writes the marker
    be.s3[str(world / "scripts" / "new.sh")] = b"new"
    stats = _mod.materialize_firmware(be, tmp_path)
    assert stats["skipped"].startswith("within recheck window")
    assert stats["recheck"] is False
    assert stats["pulled"] == 0
    assert not (world / "scripts" / "new.sh").exists()


def test_materialize_firmware_force_ignores_marker(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    be, world = _fw_backend(tmp_path, {"scripts/email-send.sh": b"x"})
    _mod.materialize_firmware(be, tmp_path)  # marker written
    be.s3[str(world / "scripts" / "new.sh")] = b"new"
    stats = _mod.materialize_firmware(be, tmp_path, force=True)
    assert stats["skipped"] is None
    assert (world / "scripts" / "new.sh").exists()


def _age_marker(tmp_path, seconds):
    """Backdate the machine-local materialize marker by `seconds`. This is how a
    box that has been AWAY (wedged, powered off, restored from a clone) looks on
    its next daemon start — the artifact staled and the effect measured are both
    box-local, so the probe stays in scope (guard-2585)."""
    marker = tmp_path / "mind_api" / "state" / ".firmware-materialized"
    st = marker.stat()
    os.utime(marker, (st.st_atime - seconds, st.st_mtime - seconds))
    return marker


def test_materialize_firmware_rechecks_after_marker_ages_out(tmp_path, monkeypatch):
    #  OUTCOME 1: a box whose world/scripts mirror is stale refetches on
    # its next start. Before/after probe — the SAME local path holds the old bytes
    # before the aged-out run and the store's bytes after it.
    # OUTCOME 2: the refresh covers the firmware subtrees only (asserted on
    # materialized_roots), not continuity-tier session files.
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    be, world = _fw_backend(tmp_path, {"scripts/email-send.sh": b"#!/bin/sh\nv1\n"})
    _mod.materialize_firmware(be, tmp_path)
    local = world / "scripts" / "email-send.sh"
    assert local.read_bytes() == b"#!/bin/sh\nv1\n"          # BEFORE

    # The fleet moved the script forward while this box was away.
    be.s3[str(local)] = b"#!/bin/sh\nv2\n"
    be.s3[str(world / "scripts" / "added-while-away.sh")] = b"new\n"
    _age_marker(tmp_path, _mod._FIRMWARE_RECHECK_SECONDS + 60)

    stats = _mod.materialize_firmware(be, tmp_path)
    assert stats["skipped"] is None
    assert stats["recheck"] is True
    assert stats["marker_age_seconds"] >= _mod._FIRMWARE_RECHECK_SECONDS
    assert local.read_bytes() == b"#!/bin/sh\nv2\n"          # AFTER — refetched
    assert (world / "scripts" / "added-while-away.sh").exists()
    assert stats["materialized_roots"] == ["world/conventions", "world/scripts"]


def test_materialize_firmware_recheck_on_fresh_box_pulls_nothing(tmp_path, monkeypatch):
    #  OUTCOME 3 (negative control): a box that is ALREADY current pays
    # the walk but refetches nothing, so the caller — which prints only when
    # `pulled` or `errors` is non-zero — stays silent.
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    be, world = _fw_backend(tmp_path, {
        "scripts/email-send.sh": b"a\n", "scripts/output-style-mode-guard.sh": b"b\n"})
    first = _mod.materialize_firmware(be, tmp_path)
    assert first["pulled"] == 2
    _age_marker(tmp_path, _mod._FIRMWARE_RECHECK_SECONDS + 60)

    stats = _mod.materialize_firmware(be, tmp_path)   # nothing changed in S3
    assert stats["recheck"] is True
    assert stats["pulled"] == 0                       # no unnecessary refetch
    assert stats["in_sync"] == 2                      # both compared, both current
    assert stats["errors"] == 0


def test_materialize_firmware_recheck_restamps_marker(tmp_path, monkeypatch):
    # A clean recheck RE-STAMPS the marker, restarting the window. Without this the
    # first expiry would make every subsequent daemon start walk S3 forever, which
    # is the cost the marker exists to bound.
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    be, world = _fw_backend(tmp_path, {"scripts/email-send.sh": b"x"})
    _mod.materialize_firmware(be, tmp_path)
    marker = _age_marker(tmp_path, _mod._FIRMWARE_RECHECK_SECONDS + 60)
    aged_mtime = marker.stat().st_mtime

    assert _mod.materialize_firmware(be, tmp_path)["recheck"] is True
    assert marker.stat().st_mtime > aged_mtime        # window restarted
    # ...and the very next start is back to the one-stat skip.
    assert _mod.materialize_firmware(be, tmp_path)["skipped"].startswith(
        "within recheck window")


def test_materialize_firmware_unreadable_marker_materializes(tmp_path, monkeypatch):
    # A marker that cannot be stat'd is treated as ABSENT (materialize), never as
    # "recently materialized" — an unreadable throttle must not pin a box to stale
    # scripts. Absent marker == the fresh-box path, so recheck stays False.
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    be, world = _fw_backend(tmp_path, {"scripts/email-send.sh": b"x"})
    stats = _mod.materialize_firmware(be, tmp_path)
    assert stats["marker_age_seconds"] is None and stats["recheck"] is False
    assert stats["pulled"] == 1


def test_materialize_firmware_no_clobber_unpushed_local(tmp_path, monkeypatch):
    # A local script with unpushed edits (local != manifest baseline) must NOT be
    # clobbered by the S3 copy — the _pull_one no-clobber gate is load-bearing here.
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    be, world = _fw_backend(tmp_path, {"scripts/edit.sh": b"S3 VERSION"})
    local = world / "scripts" / "edit.sh"
    local.parent.mkdir(parents=True)
    local.write_bytes(b"LOCAL UNPUSHED EDIT")
    # The baseline goes in the manifest FILE: the pass reads it strictly
    # (), and a patched _load_manifest went inert (guard-6894).
    _mod._save_manifest({"world/scripts/edit.sh": {"mtime": 0, "md5": _md5(b"ORIGINAL")}})
    stats = _mod.materialize_firmware(be, tmp_path)
    assert stats["local_ahead_skipped"] == 1
    assert stats["pulled"] == 0
    assert local.read_bytes() == b"LOCAL UNPUSHED EDIT"  # preserved, not clobbered


def test_materialize_firmware_marker_not_written_on_error(tmp_path, monkeypatch):
    # A per-file S3 error is counted (fail-open) but the one-time marker is NOT
    # written, so the next daemon start retries rather than masking the gap forever.
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")

    class Erroring(FakeBackend):
        def stat(self, path):
            if str(path).endswith("boom.sh"):
                raise RuntimeError("S3 HEAD failed")
            return super().stat(path)

    world = tmp_path / "world"
    be = Erroring([(world, "world")])
    be.s3[str(world / "scripts" / "boom.sh")] = b"x"
    stats = _mod.materialize_firmware(be, tmp_path)
    assert stats["errors"] >= 1
    assert not (tmp_path / "mind_api" / "state" / ".firmware-materialized").exists()


def test_materialize_firmware_excludes_pyc_and_pycache(tmp_path, monkeypatch):
    # *.pyc (glob) + __pycache__/ (dir) must never be materialized — honors the
    # same exclusion policy as the push sweep.
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    be, world = _fw_backend(tmp_path, {
        "scripts/keep.sh": b"keep",
        "scripts/skip.pyc": b"compiled",
        "scripts/__pycache__/mod.pyc": b"cache",
    })
    stats = _mod.materialize_firmware(be, tmp_path)
    assert (world / "scripts" / "keep.sh").exists()
    assert not (world / "scripts" / "skip.pyc").exists()
    assert not (world / "scripts" / "__pycache__" / "mod.pyc").exists()
    assert stats["pulled"] == 1


def test_materialize_firmware_recurses_extensionless_subdir(tmp_path, monkeypatch):
    # Robustness of the list_dir-based dir/file split (NOT extension-routing): a
    # `.python-shim/` subdir with an extensionless leaf `python3` must recurse +
    # pull — the exact shape an extension heuristic would mis-handle.
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    be, world = _fw_backend(tmp_path, {
        "scripts/top.sh": b"top",
        "scripts/.python-shim/python3": b"#!shim",
    })
    stats = _mod.materialize_firmware(be, tmp_path)
    assert (world / "scripts" / "top.sh").exists()
    assert (world / "scripts" / ".python-shim" / "python3").read_bytes() == b"#!shim"
    assert stats["pulled"] == 2


# --- fresh-box bootstrap pull (durable closer) -----------------------------
def _bootstrap_backend(tmp_path, world_files=None, meta_files=None):
    """FakeBackend with world+meta roots; *_files map rel-path-under-root -> bytes,
    seeded into fake S3 ONLY (local absent — the fresh-box case pull_bootstrap
    exists to fix)."""
    world = tmp_path / "world"
    meta = tmp_path / "meta"
    be = FakeBackend([(world, "world"), (meta, "meta")])
    for rel, content in (world_files or {}).items():
        be.s3[str(world / rel)] = content
    for rel, content in (meta_files or {}).items():
        be.s3[str(meta / rel)] = content
    return be, world, meta


def test_pull_bootstrap_local_backend_noop(tmp_path, monkeypatch):
    # STORAGE_BACKEND unset by the autouse fixture -> local -> pure no-op.
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    be, world, meta = _bootstrap_backend(tmp_path, {".initialized": b""})
    stats = _mod.pull_bootstrap(be)
    assert stats["skipped"] == "local backend (no-op)"
    assert stats["pulled"] == 0
    assert not (world / ".initialized").exists()


def test_pull_bootstrap_pulls_world_and_meta(tmp_path, monkeypatch):
    # own-cloud -> the full shared world/+meta/ state (incl .initialized + the
    # tree) materializes locally, so init's idempotency gate sees the TRUE state
    # instead of re-seeding empty stubs ( / BLOCKER 9).
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    be, world, meta = _bootstrap_backend(
        tmp_path,
        world_files={
            ".initialized": b"",
            "knowledge/tree/_tree.yaml": b"nodes: {}\n",
            "program.md": b"# The Program\n",
        },
        meta_files={
            ".initialized": b"",
            "goal-selection-strategy.yaml": b"selection_heuristics: []\n",
        },
    )
    stats = _mod.pull_bootstrap(be)
    assert stats["skipped"] is None
    assert stats["pulled"] == 5
    assert (world / ".initialized").exists()                # the gate-fixing file
    assert (world / "knowledge" / "tree" / "_tree.yaml").read_bytes().startswith(b"nodes:")
    assert (world / "program.md").exists()
    assert (meta / ".initialized").exists()
    assert (meta / "goal-selection-strategy.yaml").exists()
    assert stats["pulled_roots"] == ["meta", "world"]


def test_pull_bootstrap_leaves_big_folders_and_takes_the_marker_last(tmp_path, monkeypatch):
    """init WAITS for this pull, so a huge archive folder is left to the daemon's sweep, and
    the marker init's gate reads comes last: a first start cut short after two minutes had
    pulled it first and closed the gate on a near-empty mirror (2026-12-22)."""
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    monkeypatch.setattr(_mod, "_BOOTSTRAP_FOLDER_MAX", 2)
    be, world, meta = _bootstrap_backend(tmp_path, world_files={
        ".initialized": b"", "program.md": b"x", "conventions/a.md": b"a",
        "audit-reports/1.md": b"1", "audit-reports/2.md": b"2", "audit-reports/3.md": b"3"})
    stats = _mod.pull_bootstrap(be, only_root="world")
    assert stats["pulled_files"] == ["world/program.md", "world/conventions/a.md",
                                     "world/.initialized"]
    assert stats["left_to_sweep"] == {"world/audit-reports": 3} and stats["errors"] == 0
    # what it left is the sweep's: the daemon's pull brings it
    assert _mod.pull_sweep(be)["pulled"] == 3 and (world / "audit-reports" / "3.md").exists()


def test_pull_bootstrap_with_an_error_leaves_the_gate_open(tmp_path, monkeypatch):
    """init refuses to go on when the pull reports an error, and says the gate stays open until
    one clean pull. That holds only while the marker is not local."""
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    be, world, meta = _bootstrap_backend(tmp_path, world_files={
        ".initialized": b"", "conventions/a.md": b"a", "conventions/b.md": b"b"})
    whole = be.refresh

    def cut(path):
        if Path(path).name == "a.md":
            raise OSError("connection lost")
        whole(path)
    monkeypatch.setattr(be, "refresh", cut)
    stats = _mod.pull_bootstrap(be, only_root="world")
    assert stats["errors"] == 1 and (world / "conventions" / "b.md").exists()
    assert not (world / ".initialized").exists()
    monkeypatch.setattr(be, "refresh", whole)
    assert _mod.pull_bootstrap(be, only_root="world")["errors"] == 0
    assert (world / "conventions" / "a.md").exists() and (world / ".initialized").exists()


def test_pull_bootstrap_only_root_limits_scope(tmp_path, monkeypatch):
    # only_root="world" pulls ONLY world (the per-script --root wiring); meta is
    # untouched.
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    be, world, meta = _bootstrap_backend(
        tmp_path,
        world_files={".initialized": b"", "program.md": b"x"},
        meta_files={".initialized": b"", "meta-log.jsonl": b"{}\n"},
    )
    stats = _mod.pull_bootstrap(be, only_root="world")
    assert stats["pulled_roots"] == ["world"]
    assert (world / ".initialized").exists()
    assert not (meta / ".initialized").exists()             # meta NOT pulled


def test_pull_bootstrap_honors_exclusions(tmp_path, monkeypatch):
    # A WHOLE-ROOT pull must still prune _EXCLUDE_DIRS (.history/) and
    # _EXCLUDE_NAMES (world changelog.jsonl) — the differentiator from firmware's
    # narrow world/scripts scope. Only the governed leaf pulls.
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    be, world, meta = _bootstrap_backend(
        tmp_path,
        world_files={
            "aspirations.jsonl": b"{}\n",            # governed -> pull
            "changelog.jsonl": b"{}\n",              # _EXCLUDE_NAMES -> skip
            ".history/knowledge/tree/old.md": b"x",  # _EXCLUDE_DIRS -> pruned
        },
    )
    stats = _mod.pull_bootstrap(be, only_root="world")
    assert (world / "aspirations.jsonl").exists()
    assert not (world / "changelog.jsonl").exists()
    assert not (world / ".history" / "knowledge" / "tree" / "old.md").exists()
    assert stats["pulled"] == 1


def test_pull_bootstrap_no_clobber_unpushed_local(tmp_path, monkeypatch):
    # The _pull_one no-clobber baseline gate protects a genuine unpushed local
    # edit (local != manifest baseline) from being overwritten by the S3 copy.
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    be, world, meta = _bootstrap_backend(tmp_path, world_files={"program.md": b"S3 VERSION"})
    local = world / "program.md"
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_bytes(b"LOCAL UNPUSHED EDIT")
    # The baseline goes in the manifest FILE: the pass reads it strictly
    # (), and a patched _load_manifest went inert (guard-6894).
    _mod._save_manifest({"world/program.md": {"mtime": 0, "md5": _md5(b"ORIGINAL")}})
    stats = _mod.pull_bootstrap(be, only_root="world")
    assert stats["local_ahead_skipped"] == 1
    assert stats["pulled"] == 0
    assert local.read_bytes() == b"LOCAL UNPUSHED EDIT"     # preserved, not clobbered


def test_pull_bootstrap_no_marker_reruns(tmp_path, monkeypatch):
    # Unlike materialize_firmware, pull_bootstrap is NOT marker-gated: a second
    # run re-scans S3 (idempotent via manifest+baseline) and pulls a newly-added
    # file. The caller's local .initialized gate is the freshness signal, not a
    # per-box marker.
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    be, world, meta = _bootstrap_backend(tmp_path, world_files={"program.md": b"x"})
    _mod.pull_bootstrap(be, only_root="world")
    be.s3[str(world / "sources.yaml")] = b"sources: []\n"
    stats = _mod.pull_bootstrap(be, only_root="world")
    assert (world / "sources.yaml").exists()                # re-scan pulled it
    assert stats["pulled"] == 1


# --- : pre-pull .history snapshot ---------------------------------
# The no-baseline pull branches (_pull_one "S3-authoritative at bind" and
# _sync_one's  reconcile) are the one shape where a pull can destroy
# content nothing else holds. These pin: snapshot fires BEFORE the overwrite
# with the pre-pull bytes, ONLY on those branches, and never blocks the pull.

def _capture_snapshots(monkeypatch):
    """Recorder for _snapshot_before_pull that captures the ON-DISK bytes at
    call time — the invariant under test is snapshot-BEFORE-overwrite."""
    calls = []

    def fake(full):
        p = Path(full)
        calls.append((p, p.read_bytes() if p.exists() else None))

    monkeypatch.setattr(_mod, "_snapshot_before_pull", fake)
    return calls


def test_pull_one_nobaseline_snapshots_pre_pull_bytes(tmp_path, monkeypatch):
    """The  incident shape: authored local bytes, no baseline, S3
    holds a stale object -> the pull proceeds (designed reconcile) but the
    authored bytes are snapshotted FIRST."""
    calls = _capture_snapshots(monkeypatch)
    be = FakeBackend([(tmp_path, "world")])
    f = tmp_path / "scripts" / "scanner.py"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"authored-local-fix")
    be.s3[str(f)] = b"stale-s3-object"
    stats = _new_pull_stats()
    _mod._pull_one(be, f, dry_run=False, stats=stats, baseline_md5=None)
    assert stats["pulled"] == 1 and f.read_bytes() == b"stale-s3-object"
    assert calls == [(f, b"authored-local-fix")], (
        "snapshot must fire exactly once, BEFORE refresh, with the local bytes")


def test_pull_one_baseline_pull_no_snapshot(tmp_path, monkeypatch):
    """local == baseline (untouched cache) -> pull loses nothing unique -> no
    snapshot (keeps the .history store free of worthless cache copies)."""
    calls = _capture_snapshots(monkeypatch)
    be = FakeBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"old-cache")
    be.s3[str(f)] = b"peer-flush"
    stats = _new_pull_stats()
    _mod._pull_one(be, f, dry_run=False, stats=stats,
                   baseline_md5=_md5(b"old-cache"))
    assert stats["pulled"] == 1 and f.read_bytes() == b"peer-flush"
    assert calls == []


def test_pull_one_local_absent_no_snapshot(tmp_path, monkeypatch):
    calls = _capture_snapshots(monkeypatch)
    be = FakeBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    be.s3[str(f)] = b"only-copy"
    stats = _new_pull_stats()
    _mod._pull_one(be, f, dry_run=False, stats=stats, baseline_md5=None)
    assert stats["pulled"] == 1 and calls == []


def test_pull_one_dry_run_no_snapshot(tmp_path, monkeypatch):
    """--dry-run must stay side-effect-free: no pull, no snapshot."""
    calls = _capture_snapshots(monkeypatch)
    be = FakeBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"authored")
    be.s3[str(f)] = b"s3"
    stats = _new_pull_stats()
    stats["would_pull"] = 0
    _mod._pull_one(be, f, dry_run=True, stats=stats, baseline_md5=None)
    assert stats["would_pull"] == 1 and f.read_bytes() == b"authored"
    assert calls == []


def test_sync_one_reconcile_snapshots_pre_pull_bytes(tmp_path, monkeypatch):
    """ reconcile (periodic-sweep twin of the bind-time pull): same
    snapshot-first contract."""
    calls = _capture_snapshots(monkeypatch)
    be = FakeBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"stale-local-cache")
    be.s3[str(f)] = b"S3-authoritative"
    stats = _new_stats()
    _mod._sync_one(be, f, dry_run=False, stats=stats,
                   baseline_md5=None, multi_machine=True,
                   own_cloud_authority=True)
    assert f.read_bytes() == b"S3-authoritative"
    assert stats.get("nobaseline_reconciled") == 1
    assert calls == [(f, b"stale-local-cache")]


def test_snapshot_failure_never_blocks_pull(tmp_path, monkeypatch):
    """Fail-open contract: a raising save_history (real _snapshot_before_pull,
    lazy-imported seam patched) must not stop the reconcile pull."""
    import _fileops

    def boom(*a, **k):
        raise RuntimeError("history store unavailable")

    monkeypatch.setattr(_fileops, "save_history", boom)
    monkeypatch.setattr(_fileops, "resolve_base_dir", lambda p: tmp_path)
    be = FakeBackend([(tmp_path, "world")])
    f = tmp_path / "a.md"
    f.write_bytes(b"authored")
    be.s3[str(f)] = b"s3-wins"
    stats = _new_pull_stats()
    out = _mod._pull_one(be, f, dry_run=False, stats=stats, baseline_md5=None)
    assert stats["pulled"] == 1 and f.read_bytes() == b"s3-wins"
    assert out == _md5(b"s3-wins")


def test_snapshot_end_to_end_history_store(tmp_path, monkeypatch):
    """Real save_history against a tmp base: the pre-pull bytes land in the
    base's .history/ CAS store (restorable), not just in a recorder."""
    import _fileops

    monkeypatch.setattr(_fileops, "resolve_base_dir", lambda p: tmp_path)
    f = tmp_path / "scripts" / "scanner.py"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"authored-local-fix")
    _mod._snapshot_before_pull(f)
    hist = tmp_path / ".history"
    assert hist.is_dir(), ".history store must be created by the snapshot"
    landed = [p for p in hist.rglob("*") if p.is_file()]
    assert landed, "snapshot must write at least one artifact into .history/"


# --- : pull sweep (Gap A) + stale-pull (Gap B) + conflict streaks (Gap C)
def _prime_baselines(be, monkeypatch, tmp_path):
    """Initial full sweep to establish manifest baselines for the local tree."""
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    _mod.sweep(be, only_root=None, dry_run=False, use_manifest=True, full=True)
    be.puts.clear()


def test_pull_sweep_materializes_peer_created_file(tmp_path, monkeypatch):
    """Gap A2: a file that exists ONLY in S3 (peer-created, never pulled here)
    is invisible to the local-walk push sweep forever; pull_sweep materializes
    it and registers a manifest baseline."""
    roots = _build_tree(tmp_path)
    be = FakeBackend(roots)
    _prime_baselines(be, monkeypatch, tmp_path)
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    peer = tmp_path / "world" / "knowledge" / "peer-node.md"
    be.s3[str(peer)] = b"peer wrote this on another box"
    stats = _mod.pull_sweep(be)
    assert peer.read_bytes() == b"peer wrote this on another box"
    assert stats["pulled"] == 1
    assert "world/knowledge/peer-node.md" in stats["pulled_files"]
    manifest = _mod._load_manifest()
    entry = manifest.get("world/knowledge/peer-node.md")
    assert entry and entry["md5"] == _md5(b"peer wrote this on another box")


def test_pull_sweep_heals_local_mtime_unchanged_s3_moved(tmp_path, monkeypatch):
    """The goal's NAMED regression case (Gap A1): local file untouched (mtime
    manifest-skips it on the push sweep) while a peer moved S3 — the push
    sweep alone never re-examines it; pull_sweep pulls the peer bytes and
    advances the baseline."""
    roots = _build_tree(tmp_path)
    be = FakeBackend(roots)
    _prime_baselines(be, monkeypatch, tmp_path)
    node = tmp_path / "world" / "knowledge" / "node.md"
    be.s3[str(node)] = b"peer-advanced body"          # S3 moved; local untouched
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    # Push sweep proves Gap A1: mtime unchanged -> skipped, stale bytes stay.
    push_stats = _mod.sweep(be, only_root=None, dry_run=False,
                            use_manifest=True, full=False)
    assert push_stats["skipped_unchanged"] >= 1
    assert node.read_bytes() == b"node body"          # still stale
    # Pull sweep heals it.
    stats = _mod.pull_sweep(be)
    assert node.read_bytes() == b"peer-advanced body"
    assert stats["pulled"] == 1
    manifest = _mod._load_manifest()
    assert manifest["world/knowledge/node.md"]["md5"] == _md5(b"peer-advanced body")
    # Idempotent: second pull is pure in-sync (ETag pre-filter, no re-pull).
    stats2 = _mod.pull_sweep(be)
    assert stats2["pulled"] == 0 and stats2["in_sync"] >= 1


def test_pull_sweep_never_clobbers_local_ahead(tmp_path, monkeypatch):
    """Local has unpushed authored changes (differs from baseline) while S3
    also moved — _pull_one's local-ahead guard must keep the local bytes."""
    roots = _build_tree(tmp_path)
    be = FakeBackend(roots)
    _prime_baselines(be, monkeypatch, tmp_path)
    node = tmp_path / "world" / "knowledge" / "node.md"
    node.write_bytes(b"my unpushed local edit")
    be.s3[str(node)] = b"peer bytes"
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    stats = _mod.pull_sweep(be)
    assert node.read_bytes() == b"my unpushed local edit"
    assert stats["pulled"] == 0
    assert stats["local_ahead_skipped"] == 1


def test_pull_sweep_skips_machine_local_and_excluded(tmp_path, monkeypatch):
    """S3 keys under _EXCLUDE_DIRS segments or with machine-local basenames
    must never pull (the flat LIST bypasses walk-pruning — pull_sweep filters
    them itself; pulling e.g. changelog.jsonl would clobber a per-machine
    append log with a peer's)."""
    roots = _build_tree(tmp_path)
    be = FakeBackend(roots)
    _prime_baselines(be, monkeypatch, tmp_path)
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    w = tmp_path / "world"
    be.s3[str(w / "changelog.jsonl")] = b"peer audit log"        # machine-local name
    be.s3[str(w / ".history" / "snap2.gz")] = b"\x1f\x8b"        # excluded dir
    be.s3[str(w / "sessions" / "S9" / "x.json")] = b"{}"         # excluded dir
    stats = _mod.pull_sweep(be)
    assert not (w / "sessions").exists()
    assert not (w / ".history" / "snap2.gz").exists()
    assert (w / "changelog.jsonl").read_bytes() == b"audit\n"    # untouched
    assert stats["pulled"] == 0
    assert stats["skipped_machine_local"] >= 3


def test_pull_sweep_in_sync_prefilter_skips_head(tmp_path, monkeypatch):
    """When every S3 ETag equals this box's baseline, the pull sweep must cost
    LIST-only — zero per-file HEADs (stat calls)."""
    roots = _build_tree(tmp_path)
    be = FakeBackend(roots)
    _prime_baselines(be, monkeypatch, tmp_path)
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    calls = {"stat": 0}
    orig_stat = be.stat
    be.stat = lambda p: (calls.__setitem__("stat", calls["stat"] + 1),
                         orig_stat(p))[1]
    stats = _mod.pull_sweep(be)
    assert stats["pulled"] == 0
    assert calls["stat"] == 0, "in-sync pre-filter must avoid per-file HEADs"
    assert stats["in_sync"] == stats["scanned"] > 0


def test_pull_sweep_takes_meta_and_small_folders_first(tmp_path, monkeypatch):
    """In listing order a new box pulled audit-reports/ (202,987 files) before conventions/ and
    meta/, so it ran for hours without the files its agents read (2026-12-22)."""
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    be, world, meta = _bootstrap_backend(
        tmp_path,
        world_files={"audit-reports/1.md": b"1", "audit-reports/2.md": b"2",
                     "audit-reports/3.md": b"3", "conventions/a.md": b"a",
                     "knowledge/k1.md": b"k", "knowledge/k2.md": b"kk", "program.md": b"p"},
        meta_files={"meta.yaml": b"m"})
    stats = _mod.pull_sweep(be)
    assert stats["pulled_files"] == [
        "meta/meta.yaml", "world/program.md", "world/conventions/a.md",
        "world/knowledge/k1.md", "world/knowledge/k2.md",
        "world/audit-reports/1.md", "world/audit-reports/2.md", "world/audit-reports/3.md"]
    assert stats["left_to_sweep"] == {}, "the daemon's sweep leaves nothing out"


def test_pull_sweep_stops_at_its_time_limit_and_the_next_pass_goes_on(tmp_path, monkeypatch):
    """The daemon's pull shares a thread with its push: behind one box's first pull nothing was
    pushed for 2 h 17 min (2026-12-22). A pass that runs out of time says so and is not a full
    pull, so it writes no verdict for the box; the next one fetches the rest."""
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    be, world, meta = _bootstrap_backend(
        tmp_path, world_files={f"audit-reports/{i}.md": b"x" for i in range(5)})
    real, fetch = _mod.time, be.refresh

    class _Clock:
        now = 0.0

        def __getattr__(self, name):
            return getattr(real, name)

        def monotonic(self):
            return self.now
    clock = _Clock()

    def slow(path):
        clock.now += 10
        fetch(path)
    monkeypatch.setattr(_mod, "time", clock)
    monkeypatch.setattr(be, "refresh", slow)
    first = _mod.pull_sweep(be, budget_s=25)
    assert first["stopped_early"] and first["pulled"] == 3
    assert not _mod._pull_errors_path().exists()
    second = _mod.pull_sweep(be, budget_s=25)
    assert not second["stopped_early"] and second["pulled"] == 2 and second["in_sync"] == 3
    assert _mod._pull_errors_path().exists()


class _IsolatedFakeBackend(FakeBackend):
    """FakeBackend plus the isolated lister the real backend has ().

    The S3-side dict is split into the root's own keys and its top-level children the way
    OwnCloudBackend.list_objects_isolated does it. A child named in failing raises after
    rows_before of its rows, so a test can see what the sweep keeps of it, and a root named in
    split_fails raises from the lister itself (the split listing failed). The flat walk is a
    tripwire: a sweep that still calls it on a backend that isolates is not isolating."""

    def __init__(self, roots, failing=(), rows_before=0, split_fails=()):
        super().__init__(roots)
        self.failing = set(failing)
        self.rows_before = rows_before
        self.split_fails = set(split_fails)
        self.skip_dir_seen = None

    def list_objects(self, path):
        raise AssertionError("pull_sweep walked the root flat on a backend that isolates")

    def list_objects_isolated(self, path, skip_dir=None):
        self.skip_dir_seen = skip_dir
        if Path(path).name in self.split_fails:
            raise TimeoutError("split page timed out")
        prefix = str(path).replace("\\", "/").rstrip("/") + "/"
        rows, failures, seen = [], [], {}
        for k, b in sorted(self.s3.items()):
            kk = str(k).replace("\\", "/")
            if not kk.startswith(prefix):
                continue
            rel = kk[len(prefix):]
            child = rel.split("/")[0] if "/" in rel else None
            if child is not None and skip_dir is not None and skip_dir(child):
                continue
            if child in self.failing:
                seen[child] = seen.get(child, 0) + 1
                if seen[child] > self.rows_before:
                    if seen[child] == self.rows_before + 1:
                        failures.append((child, TimeoutError("page never answered")))
                    continue
            rows.append((rel, '"' + _md5(b) + '"', len(b)))
        return rows, failures


def test_pull_sweep_failed_child_listing_costs_only_that_child(tmp_path, monkeypatch, capsys):
    """: one page that never answers used to raise out of the flat walk and drop the
    WHOLE root, including children that sort after it. With the isolated lister the failed child
    is named in the error list and every other child still pulls."""
    roots = _build_tree(tmp_path)
    be = _IsolatedFakeBackend(roots, failing=("audit-reports",))
    _prime_baselines(be, monkeypatch, tmp_path)
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    w = tmp_path / "world"
    be.s3[str(w / "audit-reports" / "g-1" / "slow.md")] = b"behind the slow page"
    be.s3[str(w / "knowledge" / "peer-node.md")] = b"peer wrote this"
    be.s3[str(w / "board" / "peer.jsonl")] = b'{"m":2}\n'
    stats = _mod.pull_sweep(be)
    assert (w / "knowledge" / "peer-node.md").read_bytes() == b"peer wrote this"
    assert (w / "board" / "peer.jsonl").read_bytes() == b'{"m":2}\n'
    assert not (w / "audit-reports").exists()
    assert stats["pulled"] == 2
    assert stats["errors"] == 1
    err = stats["error_paths"][0]
    assert err["path"] == str(w / "audit-reports")
    assert err["phase"] == "pull-sweep-list" and err["exc"] == "TimeoutError"
    assert "world" not in stats["pulled_roots"]     # the root was listed INCOMPLETE
    assert "meta" in stats["pulled_roots"]
    assert "audit-reports" in capsys.readouterr().err   # the operator-visible line names the child


def test_pull_sweep_keeps_rows_listed_before_a_child_failed(tmp_path, monkeypatch):
    """The rows a failing child listed before its failing page are real objects: they pull."""
    roots = _build_tree(tmp_path)
    be = _IsolatedFakeBackend(roots, failing=("audit-reports",), rows_before=1)
    _prime_baselines(be, monkeypatch, tmp_path)
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    w = tmp_path / "world"
    be.s3[str(w / "audit-reports" / "a.md")] = b"first page"
    be.s3[str(w / "audit-reports" / "b.md")] = b"second page never answers"
    stats = _mod.pull_sweep(be)
    assert (w / "audit-reports" / "a.md").read_bytes() == b"first page"
    assert not (w / "audit-reports" / "b.md").exists()
    assert stats["errors"] == 1 and stats["pulled"] == 1


def test_pull_sweep_hands_the_lister_its_walk_exclusion(tmp_path, monkeypatch):
    """.composite/ (backend-private segment objects) is about a quarter of the world listing and
    the sweep discarded every row of it after listing it: the exclusion predicate must reach the
    lister so those pages are never requested."""
    roots = _build_tree(tmp_path)
    be = _IsolatedFakeBackend(roots)
    _prime_baselines(be, monkeypatch, tmp_path)
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    w = tmp_path / "world"
    be.s3[str(w / ".composite" / "aspirations.jsonl" / "asp-1" / "0.abc.jsonl")] = b"segment"
    stats = _mod.pull_sweep(be)
    assert be.skip_dir_seen is _mod._is_excluded_dir
    assert not (w / ".composite").exists()
    assert stats["errors"] == 0


def test_pull_sweep_split_failure_still_costs_only_that_root(tmp_path, monkeypatch):
    """The split listing failing raises out of the lister: that root is recorded, as before
    g-115-15635, and the next root still pulls."""
    roots = _build_tree(tmp_path)
    be = _IsolatedFakeBackend(roots, split_fails=("world",))
    _prime_baselines(be, monkeypatch, tmp_path)
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    be.s3[str(tmp_path / "meta" / "peer.yaml")] = b"meta peer"
    stats = _mod.pull_sweep(be)
    assert (tmp_path / "meta" / "peer.yaml").read_bytes() == b"meta peer"
    assert stats["errors"] == 1
    assert stats["error_paths"][0]["path"] == str(tmp_path / "world")
    assert stats["pulled_roots"] == ["meta"]


def test_pull_sweep_noop_on_local_backend(tmp_path, monkeypatch):
    roots = _build_tree(tmp_path)
    be = FakeBackend(roots)
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    stats = _mod.pull_sweep(be)  # STORAGE_BACKEND unset -> local
    assert stats["skipped"] == "local backend (no-op)"
    assert stats["scanned"] == 0


def test_sync_one_stale_pulls_under_own_cloud_authority(tmp_path):
    """Gap B: local == baseline + S3 moved. Under own-cloud authority this is
    the provably-safe pull (baseline proves nothing unpushed) — heal instead
    of skip; baseline advances to the pulled content."""
    f = tmp_path / "world" / "store.md"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"old agreed content")
    baseline = _md5(b"old agreed content")
    be = FakeBackend([(tmp_path / "world", "world")])
    be.s3[str(f)] = b"peer moved this"
    stats = {"errors": 0, "in_sync": 0}
    new_md5 = _mod._sync_one(be, f, dry_run=False, stats=stats,
                             baseline_md5=baseline, multi_machine=True,
                             own_cloud_authority=True)
    assert f.read_bytes() == b"peer moved this"
    assert stats["stale_pulled"] == 1
    assert new_md5 == _md5(b"peer moved this")


def test_sync_one_stale_dry_run_counts_would_pull(tmp_path):
    f = tmp_path / "world" / "store.md"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"old agreed content")
    be = FakeBackend([(tmp_path / "world", "world")])
    be.s3[str(f)] = b"peer moved this"
    stats = {"errors": 0, "in_sync": 0}
    out = _mod._sync_one(be, f, dry_run=True, stats=stats,
                         baseline_md5=_md5(b"old agreed content"),
                         multi_machine=True, own_cloud_authority=True)
    assert out is None
    assert stats["stale_would_pull"] == 1
    assert f.read_bytes() == b"old agreed content"   # dry-run: untouched


def test_sync_one_stale_still_skips_without_own_cloud_authority(tmp_path):
    """Multi-machine but NOT own-cloud: no single authority — the conservative
    STALE skip is preserved (pre-g-115-2268 behavior)."""
    f = tmp_path / "world" / "store.md"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"old agreed content")
    be = FakeBackend([(tmp_path / "world", "world")])
    be.s3[str(f)] = b"peer moved this"
    stats = {"errors": 0, "in_sync": 0}
    out = _mod._sync_one(be, f, dry_run=False, stats=stats,
                         baseline_md5=_md5(b"old agreed content"),
                         multi_machine=True, own_cloud_authority=False)
    assert out is None
    assert stats["stale_skipped"] == 1
    assert f.read_bytes() == b"old agreed content"


def test_conflict_streaks_surface_after_threshold(tmp_path, monkeypatch):
    """Gap C: a both-diverged file is conflict-skipped every sweep; after
    _CONFLICT_STREAK_THRESHOLD consecutive sweeps it surfaces in
    stats['conflict_persistent'] and the machine-local streak file. Resolving
    the conflict drops it from the streak file automatically."""
    roots = _build_tree(tmp_path)
    be = FakeBackend(roots)
    _prime_baselines(be, monkeypatch, tmp_path)
    node = tmp_path / "world" / "knowledge" / "node.md"
    node.write_bytes(b"local divergent edit")                    # local moved
    os.utime(node, ns=(2_000_000_000_000_000_000,) * 2)          # bypass mtime-skip
    be.s3[str(node)] = b"peer divergent edit"                    # S3 moved too
    results = []
    for _ in range(_mod._CONFLICT_STREAK_THRESHOLD):
        stats = _mod.sweep(be, only_root=None, dry_run=False,
                           use_manifest=True, full=False)
        results.append(list(stats.get("conflict_persistent") or []))
        assert stats["diverged_skipped"] == 1
    assert results[:-1] == [[] for _ in results[:-1]], \
        "below threshold: no persistent surfacing"
    assert results[-1] == [str(node)], "at threshold: surfaced"
    streaks = __import__("json").loads(
        _mod._conflict_streaks_path().read_text())
    assert streaks[str(node)] == _mod._CONFLICT_STREAK_THRESHOLD
    # Resolve the conflict (adopt S3 bytes locally) -> next sweep pushes/agrees
    # and the streak entry drops out.
    node.write_bytes(b"peer divergent edit")
    os.utime(node, ns=(3_000_000_000_000_000_000,) * 2)
    _mod.sweep(be, only_root=None, dry_run=False, use_manifest=True, full=False)
    streaks = __import__("json").loads(
        _mod._conflict_streaks_path().read_text())
    assert str(node) not in streaks


def test_scoped_sweep_keeps_out_of_scope_streaks_and_markers(tmp_path, monkeypatch):
    """: an agents-scoped sweep (the /stop flush, ?agent=) walks one
    agent dir, so it must leave a world wedge's streak and alert marker as it
    found them. Its whole-map write used to drop both, restarting the count
    and re-arming an alert already posted."""
    roots = _build_tree(tmp_path)
    be = FakeBackend(roots)
    _prime_baselines(be, monkeypatch, tmp_path)
    posts = []
    monkeypatch.setattr(_mod, "_post_conflict_alert",
                        lambda path, streak: posts.append(path) or True)
    node = tmp_path / "world" / "knowledge" / "node.md"
    node.write_bytes(b"local divergent edit")
    os.utime(node, ns=(2_000_000_000_000_000_000,) * 2)
    be.s3[str(node)] = b"peer divergent edit"

    def streaks():
        return __import__("json").loads(_mod._conflict_streaks_path().read_text())

    n = _mod._CONFLICT_ALERT_THRESHOLD
    for _ in range(n):
        _mod.sweep(be, only_root=None, dry_run=False, use_manifest=True, full=False)
    before = streaks()
    assert before[str(node)] == n
    assert str(node) in before[_mod._CONFLICT_ALERTED_KEY]
    assert posts == [str(node)]
    _mod.sweep(be, only_root="agents", dry_run=False, use_manifest=True,
               full=True, only_agent="alpha")
    assert streaks() == before, "the agents-scoped sweep never walked world/"
    _mod.sweep(be, only_root=None, dry_run=False, use_manifest=True, full=False)
    assert streaks()[str(node)] == n + 1
    assert posts == [str(node)], "one alert per episode, not one per scoped flush"


def test_agent_scoped_sweep_keeps_a_sibling_agents_streak(tmp_path, monkeypatch):
    """The scope narrows agents/ to the one agent the sweep walked, as the walk
    does, so an alpha flush leaves bravo's wedge streak alone (g-115-13023)."""
    roots = _build_tree(tmp_path)
    bravo = tmp_path / "agents" / "bravo" / "self.md"
    bravo.parent.mkdir(parents=True, exist_ok=True)
    bravo.write_bytes(b"bravo identity")
    be = FakeBackend(roots)
    _prime_baselines(be, monkeypatch, tmp_path)
    bravo.write_bytes(b"local divergent edit")
    os.utime(bravo, ns=(2_000_000_000_000_000_000,) * 2)
    be.s3[str(bravo)] = b"peer divergent edit"
    _mod.sweep(be, only_root=None, dry_run=False, use_manifest=True, full=False)
    _mod.sweep(be, only_root="agents", dry_run=False, use_manifest=True,
               full=True, only_agent="alpha")
    streaks = __import__("json").loads(_mod._conflict_streaks_path().read_text())
    assert streaks == {str(bravo): 1}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))


# ---  ITEM B: pull_continuity(only=) CONFINEMENT --------------------
# The security-shaped half. `only` must NEVER widen the pull beyond the
# continuity tier, and a happy-path test cannot see a widening bug: it would
# pull MORE and still look like a successful pull.
#
# guard-3134 / guard-4166 govern the shape of these tests. Asserting scanned==0
# is an ABSENCE assertion, and an absence assertion over a structurally-empty
# collection passes identically whether confinement works or the whole tier was
# deleted — that guardrail's canonical incident is in THIS file. So each case
# below is paired with a POSITIVE CONTROL proving the same fixture DOES select
# when a real continuity name is requested. The control is what makes the zero
# mean something.
#
# The mutation expectation is stated per-test, per guard-4166: under a mutant
# that drops the `n in wanted` intersection, the two confinement tests go RED
# and the positive control STAYS GREEN. A control that flips with them would be
# a third copy of the same assertion, not a control.

def _only_fixture(tmp_path, monkeypatch):
    """An agent whose session dir has a REAL continuity file seeded on S3.

    Shared by the confinement cases and their positive control so all three run
    against an identically-populated backend — otherwise the zeros could come
    from the fixture rather than from the filter.
    """
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "rt"))
    monkeypatch.setenv("STORAGE_BACKEND", "local")   # guard-955
    monkeypatch.setattr(_mod, "_SESSION_TIERS_LOADED", False)
    monkeypatch.setattr(_mod, "_SESSION_TIERS", None)
    agents_root = tmp_path / "agents"
    be = FakeBackend([(agents_root, "agents")])
    sess = agents_root / "alpha" / "session"
    sess.mkdir(parents=True)
    be.s3[str(sess / "handoff.yaml")] = b"handoff-from-m1"
    return be, sess


def test_only_positive_control_a_real_continuity_name_does_select(tmp_path, monkeypatch):
    """THE CONTROL (guard-3134): this fixture CAN select, so a zero elsewhere is real.

    Under the confinement mutant this test must stay GREEN — that asymmetry is
    the evidence the two tests below are measuring the filter (guard-4166).
    """
    be, sess = _only_fixture(tmp_path, monkeypatch)
    stats = _mod.pull_continuity(be, "alpha", only={"handoff.yaml"})
    # DELIBERATELY NOT asserting scanned == 1 here. That couples the control to
    # the very property the cases below test, so a widening mutant flips it too
    # — and a control that goes red with its cases is a third copy of the same
    # assertion, not a control (guard-4166). Measured: under the intersection
    # mutant this scanned 21. What the control must show is that the FIXTURE can
    # produce a pull at all, which is true whether or not the filter confines.
    assert stats["pulled"] == 1, (
        "the positive control must PULL — if this is 0 the fixture is empty and "
        f"every absence assertion below is vacuous: {stats!r}")
    assert stats["pulled_files"] == ["handoff.yaml"], stats
    assert "requested_missing" not in stats, (
        f"a real continuity name must not be reported missing: {stats!r}")


def test_only_a_machine_tier_name_selects_nothing_and_reports_missing(tmp_path, monkeypatch):
    """A machine-tier name must not escape the continuity tier."""
    be, sess = _only_fixture(tmp_path, monkeypatch)
    exact, _globs = _mod._load_session_tiers()
    # The tier is "machine_local" in session-manifest.yaml, NOT "machine". The
    # first draft of this test used "machine" and the anti-vacuity assertion
    # below caught it — without that assertion the empty list would have made
    # only={} select nothing for the WRONG reason and the test would have gone
    # green on a fixture that proved nothing (guard-3134, exactly).
    machine = sorted(n for n, t in exact.items() if t == "machine_local")
    assert machine, "no machine_local names in the manifest — this test would be vacuous"
    target = machine[0]
    stats = _mod.pull_continuity(be, "alpha", only={target})
    assert stats["scanned"] == 0, (
        f"only={target!r} is machine-tier and must select NOTHING; a nonzero "
        f"scan means `only` widened past the continuity tier: {stats!r}")
    assert stats["pulled"] == 0
    assert stats.get("requested_missing") == [target], (
        "the caller must get a VISIBLE signal rather than a silent empty pull: "
        f"{stats!r}")


def test_only_an_unknown_name_selects_nothing_and_reports_missing(tmp_path, monkeypatch):
    """An unknown name selects nothing — the same confinement, no manifest help."""
    be, sess = _only_fixture(tmp_path, monkeypatch)
    stats = _mod.pull_continuity(be, "alpha", only={"no-such-file.yaml"})
    assert stats["scanned"] == 0, (
        f"an unknown name must select NOTHING, not fall through: {stats!r}")
    assert stats["pulled"] == 0
    assert stats.get("requested_missing") == ["no-such-file.yaml"], stats


def test_only_mixing_a_valid_and_an_invalid_name_confines_to_the_valid_one(tmp_path, monkeypatch):
    """The mixed case is where a widening bug hides: the valid name makes the
    pull look successful while the invalid one silently rides along."""
    be, sess = _only_fixture(tmp_path, monkeypatch)
    stats = _mod.pull_continuity(be, "alpha", only={"handoff.yaml", "no-such-file.yaml"})
    assert stats["scanned"] == 1, (
        f"exactly the ONE valid name may be scanned: {stats!r}")
    assert stats.get("requested_missing") == ["no-such-file.yaml"], stats
    assert sorted(stats["only"]) == ["handoff.yaml", "no-such-file.yaml"], (
        "`only` echoes what was REQUESTED (not what was selected) so the caller "
        f"can diff the two: {stats!r}")
