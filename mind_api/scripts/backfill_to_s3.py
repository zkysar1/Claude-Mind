#!/usr/bin/env python3
"""s6 backfill — one-time migration of local world/ + meta/ + agents/ files to S3.

Walks the three governed roots and uploads each file to
``s3://<bucket>/<env-id>/<prefix>/<rel>`` using the SAME key scheme as
``OwnCloudBackend`` (single source of truth: we construct one and reuse
``_s3_key`` + its scoped S3 client). This is step **s6** of the Lodestar own-cloud
cutover.

It does NOT flip ``STORAGE_BACKEND`` and does NOT touch any local file — that
(the actual cutover) is **s7**, a separate deliberate step. Run this AFTER
``provision_aws.py`` has created the bucket, with the env-id you intend to seed.

Roots + prefixes (mirrors ``OwnCloudBackend._resolve_root_map`` exactly):
  WORLD_PATH -> "world",  META_PATH -> "meta",  PROJECT_ROOT/agents -> "agents".

Excluded by default (transient / regenerable / never-in-S3):
  *.lock, *.tmp, *.corrupt, .history/, __pycache__/, .git/  (override with flags).

Credentials: the scoped MIND_AWS_* keys from .env.local (NEVER the root AWS_*).
Refuses to run on the default boto3 chain unless --allow-default-chain (the same
fail-closed posture as OwnCloudBackend.from_env).

Usage:
  python mind_api/scripts/backfill_to_s3.py                      # dry-run plan
  python mind_api/scripts/backfill_to_s3.py --apply              # upload (skip existing)
  python mind_api/scripts/backfill_to_s3.py --apply --overwrite  # upload all, clobber
  python mind_api/scripts/backfill_to_s3.py --verify             # compare S3 vs local
  python mind_api/scripts/backfill_to_s3.py --env-id other-env --apply   # seed a 2nd env
"""
import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "core" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

DEFAULT_ENV_LOCAL = REPO_ROOT / ".env.local"
EXCLUDE_SUFFIXES = {".lock", ".tmp", ".corrupt"}
EXCLUDE_DIRNAMES = {".history", "__pycache__", ".git"}


def load_env_local(env_local):
    """Parse KEY=VALUE lines from .env.local (comments/blanks skipped)."""
    out = {}
    p = Path(env_local)
    if not p.exists():
        return out
    for line in p.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k, v = s.split("=", 1)
            out[k.strip()] = (v.strip().split()[0] if v.strip() else "")
    return out


def resolve_roots(args):
    """The three governed roots -> logical prefixes, longest-first. Prefer CLI
    args; otherwise resolve via _paths (the canonical local-paths.conf chain)."""
    world = args.world
    meta = args.meta
    agents = args.agents_root
    if not (world and meta):
        try:
            import _paths  # canonical resolution from local-paths.conf
            world = world or (str(_paths.WORLD_DIR) if _paths.WORLD_DIR else None)
            meta = meta or (str(_paths.META_DIR) if getattr(_paths, "META_DIR", None) else None)
        except Exception as e:
            print(f"WARN: could not import _paths for root resolution: {e}", file=sys.stderr)
    agents = agents or str(REPO_ROOT / "agents")
    roots = []
    if world:
        roots.append((Path(world), "world"))
    if meta:
        roots.append((Path(meta), "meta"))
    roots.append((Path(agents), "agents"))
    if not world and not meta:
        sys.exit("ERROR: could not resolve WORLD/META roots — pass --world/--meta "
                 "or run where _paths can read local-paths.conf")
    return roots


def iter_files(root, include_history):
    """Yield files under `root`, skipping excluded dirs/suffixes."""
    for p in root.rglob("*"):
        if p.is_dir():
            continue
        parts = set(p.relative_to(root).parts)
        if parts & EXCLUDE_DIRNAMES and not (include_history and ".history" in parts):
            continue
        if p.suffix in EXCLUDE_SUFFIXES:
            continue
        yield p


def err_code(e):
    return e.response["Error"]["Code"]


def main():
    ap = argparse.ArgumentParser(description="Backfill local world/meta/agents files to S3 (s6).")
    ap.add_argument("--apply", action="store_true", help="execute uploads (default: dry-run plan)")
    ap.add_argument("--verify", action="store_true", help="compare S3 objects against local (no upload)")
    ap.add_argument("--overwrite", action="store_true", help="re-upload even if the S3 key exists (default: skip existing)")
    ap.add_argument("--include-history", action="store_true", help="also upload .history/ snapshots (large)")
    ap.add_argument("--env-id", default=None, help="env-id key prefix (default: ENVIRONMENT_ID or ayoai-mind)")
    ap.add_argument("--bucket", default=None, help="S3 bucket (or STORAGE_S3_BUCKET in .env.local); REQUIRED — no lodestar-* default")
    ap.add_argument("--region", default=None, help="AWS region (default: AWS_DEFAULT_REGION or us-east-2)")
    ap.add_argument("--world", default=None)
    ap.add_argument("--meta", default=None)
    ap.add_argument("--agents-root", default=None)
    ap.add_argument("--allow-default-chain", action="store_true",
                    help="permit the default boto3 cred chain (instance-role); else require MIND_AWS_*")
    ap.add_argument("--env-local", default=str(DEFAULT_ENV_LOCAL))
    args = ap.parse_args()

    from botocore.exceptions import ClientError
    from owncloud_backend import OwnCloudBackend

    env = load_env_local(args.env_local)
    akid = env.get("MIND_AWS_ACCESS_KEY_ID")
    asec = env.get("MIND_AWS_SECRET_ACCESS_KEY")
    if not (akid and asec) and not args.allow_default_chain:
        sys.exit("ERROR: MIND_AWS_* not found in .env.local. Refusing the default "
                 "boto3 chain (it resolves the root AWS_* lambda keys). Set MIND_AWS_* "
                 "or pass --allow-default-chain for an instance-role deployment.")

    env_id = args.env_id or env.get("ENVIRONMENT_ID") or "ayoai-mind"
    # Resource names are REQUIRED — no lodestar-* default (N4, 2026-06-05). An
    # operator who forgets STORAGE_* must FAIL FAST here, not silently backfill
    # into the OLD bucket. Matches the daemon's hard-required os.environ[STORAGE_*].
    bucket = args.bucket or env.get("STORAGE_S3_BUCKET")
    if not bucket:
        sys.exit("ERROR: S3 bucket not provided. Pass --bucket or set STORAGE_S3_BUCKET "
                 "in .env.local. (No lodestar-* default — refusing to fall back to the "
                 "old bucket; matches the daemon's hard-required STORAGE_* contract.)")
    lock_table = env.get("STORAGE_DDB_LOCK_TABLE")
    sessions_table = env.get("STORAGE_DDB_SESSIONS_TABLE")
    if not (lock_table and sessions_table):
        sys.exit("ERROR: STORAGE_DDB_LOCK_TABLE / STORAGE_DDB_SESSIONS_TABLE missing in "
                 ".env.local (no lodestar-* default). Backfill does not call the DDB tables, "
                 "but it constructs OwnCloudBackend which carries them; set both.")
    region = args.region or env.get("AWS_DEFAULT_REGION") or "us-east-2"
    roots = resolve_roots(args)

    # Reuse OwnCloudBackend purely for _s3_key (the env-id/prefix/rel scheme) and
    # its scoped S3 client. lock/sessions tables are unused by backfill.
    backend = OwnCloudBackend(
        env_id=env_id, bucket=bucket,
        lock_table=lock_table,
        sessions_table=sessions_table,
        root_map=[(r, p) for r, p in roots], region=region,
        # Explicit machine_id (vs the "unknown" __init__ default): backfill never
        # acquires DDB locks (see note above), so the lock-holder value is moot
        # today — but set it so a future lock-using extension can't inherit the
        # non-unique "unknown" that the G5 guard exists to prevent.
        machine_id=env.get("MACHINE_ID") or "backfill",
        aws_access_key_id=akid, aws_secret_access_key=asec)

    mode = "VERIFY" if args.verify else ("APPLY" if args.apply else "DRY-RUN")
    print(f"=== Lodestar backfill [{mode}]  bucket={bucket}  env-id={env_id}  region={region} ===")
    for r, p in roots:
        print(f"  root: {r}  ->  {env_id}/{p}/")

    uploaded = skipped = verified_ok = missing = mismatch = errors = total = 0
    unreadable = 0
    unreadable_paths = []
    for root, _prefix in roots:
        if not root.exists():
            print(f"  (root absent on disk, skipped): {root}", file=sys.stderr)
            continue
        for f in iter_files(root, args.include_history):
            total += 1
            try:
                key = backend._s3_key(f)
            except ValueError as e:
                print(f"  SKIP (no root match): {f} ({e})", file=sys.stderr)
                errors += 1
                continue
            try:
                size = f.stat().st_size
            except OSError as e:
                unreadable += 1
                unreadable_paths.append((str(f), len(str(f)), type(e).__name__))
                print(f"  UNREADABLE (skipped, NOT migrated): {f} "
                      f"[len={len(str(f))}, {type(e).__name__}]", file=sys.stderr)
                continue
            if args.verify:
                try:
                    h = backend.s3.head_object(Bucket=bucket, Key=key)
                    if int(h["ContentLength"]) != size:
                        print(f"  MISMATCH {key}: s3={h['ContentLength']} local={size}")
                        mismatch += 1
                    else:
                        verified_ok += 1
                except ClientError as e:
                    if err_code(e) in ("404", "NoSuchKey", "NotFound"):
                        print(f"  MISSING {key}")
                        missing += 1
                    else:
                        raise
                continue
            # dry-run / apply
            if not args.overwrite:
                try:
                    backend.s3.head_object(Bucket=bucket, Key=key)
                    skipped += 1
                    continue  # already in S3
                except ClientError as e:
                    if err_code(e) not in ("404", "NoSuchKey", "NotFound"):
                        raise
            if args.apply:
                try:
                    body = f.read_bytes()
                except OSError as e:
                    unreadable += 1
                    unreadable_paths.append((str(f), len(str(f)), type(e).__name__))
                    print(f"  UNREADABLE (skipped, NOT migrated): {f} "
                          f"[len={len(str(f))}, {type(e).__name__}]", file=sys.stderr)
                    continue
                backend.s3.put_object(Bucket=bucket, Key=key, Body=body)
                uploaded += 1
            else:
                print(f"  WOULD UPLOAD  {key}  ({size} bytes)")
                uploaded += 1  # counts as "planned"

    print(f"\n--- {mode} summary ---  scanned={total}")
    if args.verify:
        print(f"  verified_ok={verified_ok}  missing={missing}  mismatch={mismatch}  errors={errors}")
    else:
        label = "uploaded" if args.apply else "planned"
        print(f"  {label}={uploaded}  skipped_existing={skipped}  errors={errors}")
    print(f"  UNREADABLE_COUNT={unreadable}")
    if unreadable_paths:
        print("  WARNING UNREADABLE — NOT migrated (stat/read failed; likely OneDrive "
              "online-only beyond Windows MAX_PATH 260). The S3 copy is INCOMPLETE "
              "until these are remediated (shorten path / hydrate from OneDrive web):")
        for p, ln, ename in unreadable_paths:
            print(f"      [{ename} len={ln}] {p}")
    if not args.apply and not args.verify:
        print("DRY-RUN — re-run with --apply to upload. This does NOT flip "
              "STORAGE_BACKEND; the cutover (s7) is a separate step.")


if __name__ == "__main__":
    main()
