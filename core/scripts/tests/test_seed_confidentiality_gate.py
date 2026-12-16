"""test_seed_confidentiality_gate.py — : seed-transplant.sh refuses to commit private data.

The plant reaches `git commit` with whatever the destination holds after the swap:
the planted files AND everything the engine preserves from the destination's past
(its registry entries, its `.seed-backup-*` directories). That is how a client
registry entry stayed published long after the walk filter stopped copying it. The
scan (Step 12.4) therefore runs on the destination as it will be committed, before
`git add -A`.

Subprocess tests on purpose: the observable that matters is the PROCESS EXIT CODE
and the destination's git state, not a message string (see
test_seed_commit_refusal_exit_code.py for the incident that made that the rule).

EXIT VOCABULARY (SSOT: the EXIT CODES block in seed-transplant.sh)
  12  confidentiality scan BLOCKED
  13  confidentiality scan COULD NOT RUN / returned anything but clean|blocked

FIXTURE HYGIENE: this file ships in the seed and is scanned by the gate it tests;
every address-shaped literal is assembled from fragments (_j).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

from _runtime_bash import bash_cmd  # noqa: E402  (guard-580: never a bare "bash")

TRANSPLANT_SH = CORE_SCRIPTS / "seed-transplant.sh"


def _j(*parts: str) -> str:
    return "".join(parts)


NEUTRAL_NAME = "Framework Seed"
NEUTRAL_EMAIL = _j("noreply", "@", "framework-seed.invalid")
CONFIGURED_NAME = "Some Real Person"
CONFIGURED_EMAIL = _j("some.person", "@", "private-mail", ".net")
PERSON = _j("alice.wonder", "@", "private-mail", ".net")
CLIENT_STEM = "zz-fixture-client"      # not in the real registry => not declared public

# seed-transplant.sh hardcodes `--source "$PROJECT_ROOT"`, so every include must be a
# REAL file of this repo (same constraint, same two files, as the commit-refusal tests).
MANIFEST_YAML = """\
include:
  - path: .claude/rules/first-principles.md
    type: file
  - path: core/scripts/check-prerequisites.sh
    type: file
transformations: []
"""
# Every real manifest also plants .gitignore, which keeps the plant's own .seed-backup-*/ folders out of the commit and the
# scan. Without it the scan reads an orphan receipt of local paths, which on Windows carry the account name ().
REAL_PLANT_YAML = MANIFEST_YAML.replace("include:\n", "include:\n  - path: .gitignore\n    type: file\n")
SKIP_PREFLIGHT = ("test fixture: source publishability is orthogonal to the "
                  "destination confidentiality gate under test")


def _git(dest: Path, *args, check=True):
    return subprocess.run(["git", "-C", dest.as_posix(), *args], capture_output=True, text=True, check=check)


def _fixture(tmp_path: Path, files: dict | None = None, manifest_yaml: str = REAL_PLANT_YAML):
    dest = tmp_path / "dest"
    dest.mkdir(parents=True)
    _git(dest, "init", "-q")
    _git(dest, "config", "user.name", CONFIGURED_NAME)
    _git(dest, "config", "user.email", CONFIGURED_EMAIL)
    (dest / "README.md").write_text("pre-existing\n", encoding="utf-8")
    for rel, text in (files or {}).items():
        p = dest / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    _git(dest, "add", "-A")
    _git(dest, "commit", "-q", "-m", "pre-existing head")
    manifest = tmp_path / "manifest.yaml"
    manifest.write_text(manifest_yaml, encoding="utf-8")
    return dest, manifest


def _run_plant(dest: Path, manifest: Path, env_extra: dict | None = None):
    env = dict(os.environ)
    env.update(env_extra or {})
    return subprocess.run(
        bash_cmd(TRANSPLANT_SH, dest.as_posix(), "--force", "--commit", "--no-backup",
                 "--manifest", manifest.as_posix(), "--skip-preflight", SKIP_PREFLIGHT),
        capture_output=True, text=True, env=env)


def _head(dest: Path) -> str:
    return _git(dest, "rev-parse", "HEAD").stdout.strip()


def _identity(dest: Path, rev: str = "HEAD") -> list:
    return _git(dest, "log", "-1", "--format=%an%n%ae%n%cn%n%ce", rev).stdout.splitlines()


# ---------------------------------------------------------------- neutral identity
def test_plant_commit_carries_the_neutral_identity(tmp_path):
    dest, manifest = _fixture(tmp_path)
    before = _head(dest)
    r = _run_plant(dest, manifest)
    out = r.stdout + r.stderr
    assert r.returncode == 0, out[-3000:]
    assert _head(dest) != before, "the plant committed nothing, so the identity assertion would be vacuous"
    assert _identity(dest) == [NEUTRAL_NAME, NEUTRAL_EMAIL, NEUTRAL_NAME, NEUTRAL_EMAIL]


def test_neutral_identity_beats_the_configured_one_and_ambient_env(tmp_path):
    """Positive control for the test above: the destination IS configured with a
    personal identity (its pre-existing head shows it), and a hostile ambient env
    is set. A plant that merely inherited git's resolution would show them."""
    dest, manifest = _fixture(tmp_path)
    assert _identity(dest)[:2] == [CONFIGURED_NAME, CONFIGURED_EMAIL], "fixture identity not in effect"
    hostile = {"GIT_AUTHOR_NAME": "Hostile Author", "GIT_AUTHOR_EMAIL": _j("hostile", "@", "elsewhere.net"),
               "GIT_COMMITTER_NAME": "Hostile Committer", "GIT_COMMITTER_EMAIL": _j("hostile2", "@", "elsewhere.net")}
    r = _run_plant(dest, manifest, hostile)
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
    assert _identity(dest) == [NEUTRAL_NAME, NEUTRAL_EMAIL, NEUTRAL_NAME, NEUTRAL_EMAIL]
    log = _git(dest, "log", "--format=%an %ae %cn %ce").stdout
    assert "elsewhere" not in log.splitlines()[0]


def test_commit_subject_signature_is_unchanged(tmp_path):
    """promotion-preflight.py greps `^chore: sync framework` to find this commit;
    the identity change must not have touched the subject."""
    dest, manifest = _fixture(tmp_path)
    assert _run_plant(dest, manifest).returncode == 0
    assert _git(dest, "log", "-1", "--format=%s").stdout.startswith("chore: sync framework")


# ---------------------------------------------------------------- the gate: BLOCKED => 12, nothing staged
def _assert_refused(dest: Path, before: str, r):
    out = r.stdout + r.stderr
    assert "Scanning the staged tree" in out, ("the plant never reached Step 12.4, so the rc assertion "
                                                "would be vacuous:\n" + out[-3000:])
    assert r.returncode == 12, f"expected exit 12 (scan BLOCKED), got {r.returncode}\n{out[-3000:]}"
    assert "BLOCKED" in out and "REFUSE" in out
    assert _head(dest) == before, "a refused plant moved HEAD"
    assert _git(dest, "diff", "--cached", "--name-only").stdout.strip() == "", \
        "a refused plant left files STAGED; the scan must run before `git add -A`"
    assert "chore: sync framework" not in _git(dest, "log", "--format=%s").stdout


def test_preserved_client_registry_entry_blocks_the_plant(tmp_path):
    """The incident path: the walk filter no longer copies a client entry, but the
    destination's existing copy is preserved and then committed again."""
    dest, manifest = _fixture(tmp_path, {f"core/config/environments/{CLIENT_STEM}.yaml":
                                         f"environment_id: {CLIENT_STEM}\nbackend: local\n"})
    before = _head(dest)
    _assert_refused(dest, before, _run_plant(dest, manifest))


def test_preserved_backup_directory_carrying_a_personal_address_blocks_the_plant(tmp_path):
    dest, manifest = _fixture(tmp_path, {".seed-backup-20260101-000000/old/contact.txt": PERSON + "\n"})
    before = _head(dest)
    _assert_refused(dest, before, _run_plant(dest, manifest))


def test_removing_the_leak_lets_the_same_plant_through(tmp_path):
    """The other direction, on the same fixture: without the leak the gate must not
    refuse, or it would block every promotion forever."""
    dest, manifest = _fixture(tmp_path, {".seed-backup-20260101-000000/old/contact.txt": PERSON + "\n"})
    assert _run_plant(dest, manifest).returncode == 12
    _git(dest, "rm", "-r", "-q", ".seed-backup-20260101-000000")
    _git(dest, "commit", "-q", "-m", "redact")
    before = _head(dest)
    r = _run_plant(dest, manifest)
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
    assert _head(dest) != before and "PASS: confidentiality scan CLEAN" in r.stdout + r.stderr


def test_an_owner_term_from_the_overlay_blocks_the_plant_and_removing_it_lets_it_through(tmp_path):
    """: the deployment's own sentinels are an optional term source of the SAME scan, so a
    preserved file that carries one refuses at Step 12.4 with nothing staged, and the same plant passes
    once it is gone. Synthetic term; the world is a tmp dir, so no real list is read."""
    world = tmp_path / "world"
    (world / "config").mkdir(parents=True)
    (world / "config" / "seed-local-scrub.yaml").write_text(
        "rules: []\nsentinels:\n  - zz-fixture-owner\n", encoding="utf-8")
    env = {"MIND_WORLD": world.as_posix()}
    # no .gitignore here: the refusal below is read from the plant's own orphan archive
    dest, manifest = _fixture(tmp_path, {"docs/notes.md": "written by ZZ-Fixture-Owner\n"}, manifest_yaml=MANIFEST_YAML)
    _assert_refused(dest, _head(dest), _run_plant(dest, manifest, env))
    _git(dest, "rm", "-q", "docs/notes.md")
    _git(dest, "commit", "-q", "-m", "redact")
    # The refused plant archived the file as an orphan inside the destination, and this scratch repo does not
    # ignore `.seed-backup*` (the scan reads what the commit would carry), so that copy is the leak too.
    for orphan_archive in dest.glob(".seed-backup-orphans-*"):
        shutil.rmtree(orphan_archive)
    before = _head(dest)
    r = _run_plant(dest, manifest, env)
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
    assert _head(dest) != before and "PASS: confidentiality scan CLEAN" in r.stdout + r.stderr


# ---------------------------------------------------------------- structural pin (never sufficient alone)
def test_gate_arm_is_fail_closed_and_precedes_staging():
    """The behavioral tests above are the proof; this pins the one shape they cannot
    see: any scanner code other than clean/blocked must refuse, not fall through."""
    src = TRANSPLANT_SH.read_text(encoding="utf-8")
    code = [ln for ln in src.splitlines() if not ln.lstrip().startswith("#")]
    text = "\n".join(code)
    call = text.index("confidentiality-scan.sh")
    assert "--gate" in text[call:call + 120], "the scan must be invoked in --gate mode"
    assert call < text.index('git -C "$DEST" add -A'), "the scan must precede `git add -A`"
    block = text[text.index("case $SCAN_RC in"):text.index("esac", text.index("case $SCAN_RC in"))]
    assert re.search(r"^\s*0\)", block, re.M) and re.search(r"^\s*12\)", block, re.M)
    default_arm = block[block.index("*)"):]
    assert "exit 13" in default_arm, "the default arm must refuse with 13"
    assert "exit 12" in block[block.index("12)"):block.index("*)")]
