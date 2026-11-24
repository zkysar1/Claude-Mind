"""Two boxes, one tree node, different sections: the pair converges to identical
bytes because each box keeps the version it last reconciled with the store as the
merge BASE (g-115-10044).

Before g-115-10044 the tree-node merge handler was called with two arguments and
merged with an EMPTY base, so a section present on both sides that differed was a
conflict whichever box had edited it. Box A edits Alpha, box B edits Beta, and the
box that pushed second froze its node until a reader reconciled it (rb-8676,
guard-6585). Now each box's backend keeps, at every baseline stamp, the exact
bytes the manifest md5 names; a both-diverged push merges three-way against them.

These run the production shapes end to end against moto's real S3 conditional-write
semantics (the harness of test_sync_file_baseline_fast_path_g115_8029.py): the hook
lane (sync_file), the periodic sweep, the read-path pull (refresh) and the backend's
fenced merge loop, with ONE manifest and ONE snapshot store per simulated machine
(RUNTIME_DIR switched per machine), so every baseline is the machine's own, as in
production.

Every positive test has a negative partner that runs the SAME pair with the
snapshot removed. Those partners are the mutation proof's other half: drop the base
and the positive tests must fail the way today's code does, with the same
REFUSED text.
"""
import hashlib
import json
import shutil
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

moto = pytest.importorskip("moto")
boto3 = pytest.importorskip("boto3")
from moto import mock_aws  # noqa: E402

import coordination_merge as cm  # noqa: E402
import owncloud_backend as ocb  # noqa: E402
import owncloud_sync as ocs  # noqa: E402

BUCKET = "zds-data"
LOCKS = "example-lock-table"
SESSIONS = "example-sessions-table"
REGION = "us-east-2"
ENV_ID = "ayoai-mind"

NODE_REL = "knowledge/tree/system/g10044-two-box-node.md"
KEY = "world/" + NODE_REL


def _md5(b: bytes) -> str:
    return hashlib.md5(b).hexdigest()


def _node(last_updated: str, source: str, body: str) -> bytes:
    """A tree node shaped like the real ones: front matter every writer bumps, then sections."""
    return (
        "---\n"
        'topic: "Two-box node"\n'
        f"last_updated: '{last_updated}'\n"
        "last_update_trigger:\n"
        "  type: goal_execution\n"
        f'  source: "{source}"\n'
        "---\n\n"
        f"{body}"
    ).encode("utf-8")


def _body(alpha="alpha text v0", beta="beta text v0", gamma="gamma text v0", extra=""):
    parts = [f"## Alpha\n{alpha}\n", f"## Beta\n{beta}\n"]
    if gamma is not None:
        parts.append(f"## Gamma\n{gamma}\n")
    if extra:
        parts.append(extra)
    return "\n".join(parts)


def _plain(body: str) -> bytes:
    """A body edit that leaves the front matter alone, so the assertions below are about sections."""
    return _node("2026-11-01", "seed", body)


V0 = _plain(_body())


@pytest.fixture(autouse=True)
def _defaults(monkeypatch, tmp_path):
    monkeypatch.setenv("MACHINE_ID", "test-machine-ci")
    # Never the repo's real runtime dir, even before a test picks a machine.
    monkeypatch.setenv("RUNTIME_DIR", str(tmp_path / "_default_rt"))


@pytest.fixture
def cloud(monkeypatch, tmp_path):
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
              "AWS_SECURITY_TOKEN", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(k, "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        ddb = boto3.client("dynamodb", region_name=REGION)
        s3.create_bucket(
            Bucket=BUCKET,
            CreateBucketConfiguration={"LocationConstraint": REGION})
        for table, key in ((LOCKS, "lock_key"), (SESSIONS, "session_key")):
            ddb.create_table(
                TableName=table,
                KeySchema=[{"AttributeName": key, "KeyType": "HASH"}],
                AttributeDefinitions=[
                    {"AttributeName": key, "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST")
        yield {"s3": s3, "ddb": ddb, "root": tmp_path}


def _machine(cloud, machine_id):
    """One simulated machine: its own world cache root and backend, sharing the mock
    S3/DDB with every other machine (root_map so all map to the SAME `<env>/world/...`
    key, the shape two writers actually collide on)."""
    world_root = cloud["root"] / machine_id / "world"
    world_root.mkdir(parents=True, exist_ok=True)
    be = ocb.OwnCloudBackend(
        env_id=ENV_ID, bucket=BUCKET, lock_table=LOCKS,
        sessions_table=SESSIONS, root_map=[(world_root, "world")],
        machine_id=machine_id, region=REGION,
        s3=cloud["s3"], ddb=cloud["ddb"])
    node = world_root / NODE_REL
    node.parent.mkdir(parents=True, exist_ok=True)
    return be, node


def _act_as(monkeypatch, cloud, machine_id):
    """Point the sync manifest AND the snapshot store at THIS machine's runtime dir
    (both read RUNTIME_DIR at call time, so switching the variable switches machines)."""
    monkeypatch.setenv("RUNTIME_DIR",
                       str(cloud["root"] / machine_id / "_owncloud_rt"))


def _manifest(cloud, machine_id) -> dict:
    from _manifest_read import read_manifest
    p = cloud["root"] / machine_id / "_owncloud_rt" / "owncloud-sync-manifest.json"
    return read_manifest(p, {})


def _snap(cloud, monkeypatch, machine_id) -> dict:
    """md5 -> bytes for every snapshot `machine_id` holds of the node."""
    _act_as(monkeypatch, cloud, machine_id)
    d = ocs._merge_base_dir(KEY)
    return ({p.name[:-len(".base")]: p.read_bytes() for p in d.glob("*.base")}
            if d.is_dir() else {})


def _drop_snapshots(cloud, monkeypatch, machine_id):
    """What a fresh box, a wiped runtime dir, or a node last reconciled before
    g-115-10044 landed looks like: the baseline is there and its bytes are not."""
    _act_as(monkeypatch, cloud, machine_id)
    assert _snap(cloud, monkeypatch, machine_id), "no snapshot to drop (control)"
    shutil.rmtree(cloud["root"] / machine_id / "_owncloud_rt" / ocs._MERGE_BASE_DIRNAME)
    assert _snap(cloud, monkeypatch, machine_id) == {}


def _s3_body(cloud, be, path) -> bytes:
    key = be._s3_key(path)
    return cloud["s3"].get_object(Bucket=BUCKET, Key=key)["Body"].read()


def _push(be, path):
    stats: dict = {}
    rc = ocs.sync_file(be, path, dry_run=False, stats_out=stats)
    return rc, stats


def _sweep(be, monkeypatch):
    monkeypatch.setattr(ocs, "_owned_agents", lambda be=None: None)
    monkeypatch.setattr(ocs, "_holder_since_map", lambda be=None: {})
    return ocs.sweep(be, only_root="world", dry_run=False,
                     use_manifest=True, full=False)


def _seed_both_boxes(cloud, monkeypatch, v0=V0):
    """A pushes v0 and B pulls it: both boxes now hold v0 as the version they last
    reconciled with the store, which is where every real divergence starts."""
    be_a, node_a = _machine(cloud, "A")
    be_b, node_b = _machine(cloud, "B")
    _act_as(monkeypatch, cloud, "A")
    node_a.write_bytes(v0)
    rc, st = _push(be_a, node_a)
    assert rc == 0 and st.get("pushed") == 1, st
    _act_as(monkeypatch, cloud, "B")
    be_b.refresh(node_b)
    assert node_b.read_bytes() == v0
    assert _manifest(cloud, "B")[KEY]["md5"] == _md5(v0)
    return be_a, node_a, be_b, node_b


def _diverge(cloud, monkeypatch, capsys, boxes, a_bytes, b_bytes):
    """A edits and pushes through its hook (S3 is at A's baseline, so the fenced fast
    path); then B, whose own edit is still unpushed, pushes. Returns B's (rc, stats, stderr)."""
    be_a, node_a, be_b, node_b = boxes
    _act_as(monkeypatch, cloud, "A")
    node_a.write_bytes(a_bytes)
    rc, st = _push(be_a, node_a)
    assert rc == 0 and st.get("pushed") == 1, st
    assert _s3_body(cloud, be_a, node_a) == a_bytes
    _act_as(monkeypatch, cloud, "B")
    capsys.readouterr()
    node_b.write_bytes(b_bytes)
    rc, st = _push(be_b, node_b)
    return rc, st, capsys.readouterr().err


A_EDIT = "alpha text edited by A"
B_EDIT = "beta text edited by B"


# ----------------------------------------------------------- convergence --------
def test_two_boxes_editing_different_sections_converge_to_identical_bytes(
        cloud, monkeypatch, capsys):
    boxes = _seed_both_boxes(cloud, monkeypatch)
    be_a, node_a, be_b, node_b = boxes
    a1, b1 = _plain(_body(alpha=A_EDIT)), _plain(_body(beta=B_EDIT))

    rc, st, err = _diverge(cloud, monkeypatch, capsys, boxes, a1, b1)

    assert rc == 0, err
    assert st.get("diverged_merged") == 1 and st.get("errors", 0) == 0, st
    assert "REFUSED" not in err
    merged = _s3_body(cloud, be_b, node_b)
    assert A_EDIT.encode() in merged and B_EDIT.encode() in merged
    assert b"gamma text v0" in merged, "the section neither box touched survives"
    assert b"<<<<<<<" not in merged and b">>>>>>>" not in merged
    assert node_b.read_bytes() == merged          # B's mirror converged with the store

    # A's next read picks the merge up: the box that pushed second computed it and
    # the box that pushed first only pulls it. Identical BYTES, not merely content.
    _act_as(monkeypatch, cloud, "A")
    be_a.refresh(node_a)
    assert node_a.read_bytes() == node_b.read_bytes() == merged


def test_the_same_pair_without_a_snapshot_freezes_exactly_as_before(
        cloud, monkeypatch, capsys):
    """The partner of the test above, and its mutation twin: with the snapshot gone
    this is today's behavior, so a green here AND a green above is impossible."""
    boxes = _seed_both_boxes(cloud, monkeypatch)
    be_a, node_a, be_b, node_b = boxes
    _drop_snapshots(cloud, monkeypatch, "B")
    a1, b1 = _plain(_body(alpha=A_EDIT)), _plain(_body(beta=B_EDIT))

    rc, st, err = _diverge(cloud, monkeypatch, capsys, boxes, a1, b1)

    assert rc == 1
    assert st.get("errors", 0) >= 1 and st.get("pushed", 0) == 0, st
    assert "union-merge push failed" in err and "REFUSED" in err
    assert _s3_body(cloud, be_b, node_b) == a1, "S3 keeps A's edit, untouched"
    assert node_b.read_bytes() == b1, "B keeps its own edit, untouched (frozen)"


def test_front_matter_bumps_from_both_boxes_converge_too(cloud, monkeypatch, capsys):
    # The realistic shape: EVERY writer bumps last_updated and the trigger, so the
    # pair differs in front matter AND in two different sections.
    boxes = _seed_both_boxes(cloud, monkeypatch)
    be_a, node_a, be_b, node_b = boxes
    a1 = _node("2026-11-02", "box A", _body(alpha=A_EDIT))
    b1 = _node("2026-11-03", "box B", _body(beta=B_EDIT))

    rc, st, err = _diverge(cloud, monkeypatch, capsys, boxes, a1, b1)

    assert rc == 0, err
    assert st.get("diverged_merged") == 1, st
    merged = _s3_body(cloud, be_b, node_b)
    assert A_EDIT.encode() in merged and B_EDIT.encode() in merged
    assert b"2026-11-03" in merged, "the later last_updated wins"
    _act_as(monkeypatch, cloud, "A")
    be_a.refresh(node_a)
    assert node_a.read_bytes() == node_b.read_bytes() == merged


def test_a_section_both_boxes_edited_still_refuses_even_with_a_base(
        cloud, monkeypatch, capsys):
    boxes = _seed_both_boxes(cloud, monkeypatch)
    be_a, node_a, be_b, node_b = boxes
    a1 = _plain(_body(alpha="alpha edited by A"))
    b1 = _plain(_body(alpha="alpha edited by B"))
    assert _snap(cloud, monkeypatch, "B"), "the base exists, so this refusal is not for want of one"

    rc, st, err = _diverge(cloud, monkeypatch, capsys, boxes, a1, b1)

    assert rc == 1 and "REFUSED" in err
    assert _s3_body(cloud, be_b, node_b) == a1
    assert node_b.read_bytes() == b1


# --------------------------------------------- the resurrection residual (outcome 5)
@pytest.mark.parametrize("with_snapshot", [True, False], ids=["with-base", "without-base"])
def test_a_deliberate_section_eviction_is_honored_with_a_base_and_resurrected_without(
        cloud, monkeypatch, capsys, with_snapshot):
    """ / guard-3645. A removes a section on purpose; B, which still holds it
    unchanged from the base, only APPENDS a new section. Base-less, B's copy of the
    evicted section reads as a section B added, so the union brings it back. With the
    base it reads as what it is, an unedited copy of something A deleted."""
    boxes = _seed_both_boxes(cloud, monkeypatch)
    be_a, node_a, be_b, node_b = boxes
    if not with_snapshot:
        _drop_snapshots(cloud, monkeypatch, "B")
    a1 = _plain(_body(gamma=None))                                  # A evicts Gamma
    b1 = _plain(_body(extra="## Delta\nnew section from B\n"))      # B appends Delta

    rc, st, err = _diverge(cloud, monkeypatch, capsys, boxes, a1, b1)

    assert rc == 0, err                       # no conflict either way: only the OUTCOME differs
    merged = _s3_body(cloud, be_b, node_b)
    assert b"new section from B" in merged
    if with_snapshot:
        assert b"gamma text v0" not in merged, "the eviction must stand"
    else:
        assert b"gamma text v0" in merged, "base-less, the evicted section comes back"
    _act_as(monkeypatch, cloud, "A")
    be_a.refresh(node_a)
    assert node_a.read_bytes() == node_b.read_bytes() == merged


# ------------------------------------------------- the snapshot follows the stamps --
def test_a_snapshot_is_kept_at_every_baseline_stamp_and_only_for_base_taking_stores(
        cloud, monkeypatch, capsys):
    be_a, node_a = _machine(cloud, "A")
    be_b, node_b = _machine(cloud, "B")

    _act_as(monkeypatch, cloud, "A")
    node_a.write_bytes(V0)
    assert _push(be_a, node_a)[0] == 0
    assert _snap(cloud, monkeypatch, "A") == {_md5(V0): V0}, "a plain PUT stamps"

    _act_as(monkeypatch, cloud, "B")
    be_b.refresh(node_b)
    assert _snap(cloud, monkeypatch, "B") == {_md5(V0): V0}, "a pull stamps"

    a1, b1 = _plain(_body(alpha=A_EDIT)), _plain(_body(beta=B_EDIT))
    rc, st, err = _diverge(cloud, monkeypatch, capsys, (be_a, node_a, be_b, node_b), a1, b1)
    assert rc == 0, err
    assert _snap(cloud, monkeypatch, "A") == {_md5(a1): a1}, \
        "the fenced fast path stamps, and one blob per path replaces the old"
    merged = _s3_body(cloud, be_b, node_b)
    assert _snap(cloud, monkeypatch, "B") == {_md5(merged): merged}, "a merged PUT stamps"

    _act_as(monkeypatch, cloud, "A")
    be_a.refresh(node_a)
    assert _snap(cloud, monkeypatch, "A") == {_md5(merged): merged}, "the pull stamps again"

    # Every other markdown store keeps none: only a handler that takes a base needs one.
    other = node_a.parents[3] / "conventions" / "g10044-not-a-tree-node.md"
    other.parent.mkdir(parents=True, exist_ok=True)
    be_a.write_bytes(other, b"# not a tree node\n")
    root = cloud["root"] / "A" / "_owncloud_rt" / ocs._MERGE_BASE_DIRNAME
    assert len(list(root.iterdir())) == 1, "a store without a base-taking handler got a blob"


def test_the_backend_hands_over_a_base_only_when_every_proof_holds(cloud, monkeypatch):
    """_merge_base_for's three proofs. Each negative follows a positive control, so a
    None cannot be a base that was simply never available."""
    be_a, node_a, be_b, node_b = _seed_both_boxes(cloud, monkeypatch)    # acting as B
    handler = cm.merge_tree_node_md

    def base_for(content=V0, h=handler, be=be_b, node=node_b):
        return be._merge_base_for(node, node, content, h)

    assert base_for() == V0, "every proof holds"
    # The mirror is not what the caller read: the read predates the baseline, so the
    # base would be NEWER than the content and the merge would revert a peer's edit.
    assert base_for(content=V0 + b"\n## Moved\nx\n") is None
    # A handler that does not say it takes a base is never handed one.
    assert base_for(h=lambda ours, theirs: ours) is None
    # No manifest baseline at all (a box that never synced the node).
    be_c, node_c = _machine(cloud, "C")
    _act_as(monkeypatch, cloud, "C")
    node_c.write_bytes(V0)
    assert KEY not in _manifest(cloud, "C")
    assert base_for(be=be_c, node=node_c) is None
    # A snapshot whose bytes do not hash to the md5 that names it.
    _act_as(monkeypatch, cloud, "B")
    blob = next(ocs._merge_base_dir(KEY).glob("*.base"))
    blob.write_bytes(b"tampered")
    assert base_for() is None
    blob.write_bytes(V0)
    assert base_for() == V0, "restored: the control again"
    # A baseline whose snapshot is simply missing.
    blob.unlink()
    assert base_for() is None


# ------------------------------------------------------------ the other lanes ---
def test_a_baseline_with_no_snapshot_gets_one_at_the_next_sweep_and_then_merges(
        cloud, monkeypatch, capsys):
    boxes = _seed_both_boxes(cloud, monkeypatch)
    be_a, node_a, be_b, node_b = boxes
    _drop_snapshots(cloud, monkeypatch, "B")          # a baseline stamped before the feature

    stats = _sweep(be_b, monkeypatch)
    assert stats.get("merge_base_captured") == 1, stats
    assert _snap(cloud, monkeypatch, "B") == {_md5(V0): V0}

    a1, b1 = _plain(_body(alpha=A_EDIT)), _plain(_body(beta=B_EDIT))
    rc, st, err = _diverge(cloud, monkeypatch, capsys, boxes, a1, b1)
    assert rc == 0, err
    merged = _s3_body(cloud, be_b, node_b)
    assert A_EDIT.encode() in merged and B_EDIT.encode() in merged


def test_the_sweep_reconciles_the_pair_within_two_ticks(cloud, monkeypatch):
    """The nearest in-process proxy for the live measurement: tick 1 on the box that
    holds the unpushed edit merges and pushes; tick 2 on the other box pulls."""
    be_a, node_a, be_b, node_b = _seed_both_boxes(cloud, monkeypatch)
    a1, b1 = _plain(_body(alpha=A_EDIT)), _plain(_body(beta=B_EDIT))

    _act_as(monkeypatch, cloud, "A")
    node_a.write_bytes(a1)
    rc, st = _push(be_a, node_a)                    # A's hook lands its edit
    assert rc == 0 and st.get("pushed") == 1, st
    _act_as(monkeypatch, cloud, "B")
    node_b.write_bytes(b1)                           # B's edit is on disk, unpushed

    stats = _sweep(be_b, monkeypatch)                # tick 1, on B
    assert stats.get("diverged_merged") == 1 and not stats.get("errors"), stats
    merged = _s3_body(cloud, be_b, node_b)
    assert A_EDIT.encode() in merged and B_EDIT.encode() in merged
    assert node_b.read_bytes() == merged

    _act_as(monkeypatch, cloud, "A")                 # tick 2, on A
    monkeypatch.setenv("STORAGE_BACKEND", "own-cloud")
    stats = _sweep(be_a, monkeypatch)
    assert stats.get("stale_pulled") == 1, stats
    assert node_a.read_bytes() == node_b.read_bytes() == merged
    # The pull restamped A's baseline, so the next divergence has its base too.
    assert _snap(cloud, monkeypatch, "A") == {_md5(merged): merged}


def test_the_sweeps_own_baseline_stamp_keeps_a_snapshot_too(cloud, monkeypatch):
    """A node this machine never stamped (a copy shipped by git or rehydrated, equal
    to the store) gets its baseline from the SWEEP, not from a backend write, and that
    stamp must keep the bytes it names as well."""
    be_a, node_a = _machine(cloud, "A")
    be_d, node_d = _machine(cloud, "D")
    _act_as(monkeypatch, cloud, "A")
    node_a.write_bytes(V0)
    assert _push(be_a, node_a)[0] == 0

    _act_as(monkeypatch, cloud, "D")
    node_d.write_bytes(V0)                           # equal to the store, never stamped here
    assert KEY not in _manifest(cloud, "D")
    assert _snap(cloud, monkeypatch, "D") == {}

    stats = _sweep(be_d, monkeypatch)
    assert _manifest(cloud, "D")[KEY]["md5"] == _md5(V0), stats     # the sweep stamped it
    assert stats.get("merge_base_captured") == 1, stats
    assert _snap(cloud, monkeypatch, "D") == {_md5(V0): V0}


def test_a_412_mid_merge_remerges_the_same_body_against_the_same_base(
        cloud, monkeypatch, capsys):
    """A third box lands between B's GET and B's fenced PUT. The retry re-GETs the
    REMOTE and merges the SAME outgoing body against the SAME base: the one pairing
    that stays consistent. (A retry that dropped the base would refuse here.)"""
    be_a, node_a, be_b, node_b = _seed_both_boxes(cloud, monkeypatch)
    a1, b1 = _plain(_body(alpha=A_EDIT)), _plain(_body(beta=B_EDIT))
    c1 = _plain(_body(alpha=A_EDIT, gamma="gamma text edited by C"))   # built on A's version

    _act_as(monkeypatch, cloud, "A")
    node_a.write_bytes(a1)
    rc, st = _push(be_a, node_a)
    assert rc == 0 and st.get("pushed") == 1, st
    _act_as(monkeypatch, cloud, "B")
    node_b.write_bytes(b1)

    calls = []

    def recording(ours, theirs, base=None):
        calls.append((ours, theirs, base))
        return cm.merge_tree_node_md(ours, theirs, base=base)

    recording.takes_base = True
    monkeypatch.setattr(ocb, "_coordination_merge_handler", lambda p: recording)
    monkeypatch.setattr(ocb, "_conflict_backoff", lambda attempt: 0)

    real_get = be_b._get_remote_raw
    seen = {"n": 0}

    def racing_get(key):
        out = real_get(key)
        seen["n"] += 1
        if seen["n"] == 1:      # a third box lands after B read, before B's fenced PUT
            cloud["s3"].put_object(Bucket=BUCKET, Key=key, Body=c1)
        return out

    monkeypatch.setattr(be_b, "_get_remote_raw", racing_get)

    capsys.readouterr()
    rc, st = _push(be_b, node_b)
    err = capsys.readouterr().err
    assert rc == 0, err
    assert len(calls) == 2, "the first fenced PUT must 412 and the merge must run again"
    assert calls[0][0] == calls[1][0] == b1, "the same outgoing body on every attempt"
    assert calls[0][2] == calls[1][2] == V0, "the same base on every attempt"
    assert calls[0][1] == a1 and calls[1][1] == c1, "a different remote each time"
    merged = _s3_body(cloud, be_b, node_b)
    for piece in (A_EDIT, B_EDIT, "gamma text edited by C"):
        assert piece.encode() in merged
