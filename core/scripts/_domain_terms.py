"""_domain_terms.py -- the EFFECTIVE domain-term list: the static blocklist file plus the
peer deployment ids derived from the environment registry at RUN TIME (g-115-10427).

Why it exists: the shipped blocklist used to LIST the peer deployments' ids, so the framework
tier named exactly the names it was meant to keep out (owner directive 2026-10-21,
g-115-13016). The ids are now read from core/config/environments/*.yaml when a check runs.
The file keeps only the terms nothing derives, and a planted tree (whose registry holds only
the generic entry) ships no peer id at all.

Excluded from the derivation, by measurement (the blocklist file's own history):
  * `local`   -- the generic entry; collides with ordinary English and local-path prose.
  * THIS deployment's own id -- it rides in every absolute path on the box. Taken from the
    project directory's name and from ENVIRONMENT_ID (the variable, else the project's
    .env.local, the order _paths resolves it in).

Fail-open on the DERIVED half only: an unreadable registry yields no derived terms (the
registry reader's own contract), never an abort, and the static file still applies. A
missing static file still raises, exactly as every consumer behaved before.

CLI (for shell consumers): `python3 _domain_terms.py [project_root]` prints the static file
text followed by a derived block, LF-only, so a `while read` loop sees one term per line.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _peer_registry import GENERIC_ENV_ENTRY, load_env_registry  # noqa: E402

BLOCKLIST_REL = Path("core") / "config" / "domain-term-blocklist.txt"
REGISTRY_REL = Path("core") / "config" / "environments"
_ENV_LINE_RX = re.compile(r"^\s*(?:export\s+)?ENVIRONMENT_ID\s*=\s*(.*)$")


def _terms_of(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        t = line.strip()
        if t and not t.startswith("#"):
            out.append(t)
    return out


def static_terms(project_root) -> list[str]:
    p = Path(project_root) / BLOCKLIST_REL
    # utf-8-sig: an editor's byte-order mark would otherwise glue itself to the first term
    return _terms_of(p.read_text(encoding="utf-8-sig", errors="replace"))


def _own_environment_id(root: Path) -> str:
    """This deployment's own id: the ENVIRONMENT_ID variable, else the project's .env.local
    (or .mind-data/.env.local). Empty when none names one."""
    value = (os.environ.get("ENVIRONMENT_ID") or "").strip()
    for cand in (root / ".env.local", root / ".mind-data" / ".env.local"):
        if value:
            break
        try:
            for line in cand.read_text(encoding="utf-8", errors="replace").splitlines():
                m = _ENV_LINE_RX.match(line)
                if m:
                    value = m.group(1).strip().strip("\"'")
                    break
        except OSError:
            continue
    return value.lower()


def _main_checkout_root(root: Path) -> Path:
    """The MAIN checkout this root belongs to, or None when it cannot be resolved.

    A linked worktree's own folder is not named after the deployment and holds no
    .env.local (git-ignored, guard-5253), so registry_terms must resolve the own
    name from the MAIN checkout instead (g-378-18506). `git rev-parse
    --git-common-dir` gives the shared .git dir; its parent is the main checkout.
    FAIL-OPEN: any unreadable/absent git answer yields None, never an abort — the
    caller then falls back to the root's own folder name, exactly as before.
    Guard-5267: `git -C` searches ancestors, so a folder that is not a repo root
    answers with the enclosing repo; we resolve to an ABSOLUTE common-dir and take
    its parent, which is correct for both the main checkout (own .git) and a linked
    worktree (the shared .git under the main checkout)."""
    try:
        r = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--git-common-dir"],
            capture_output=True, text=True, timeout=10)
        if r.returncode != 0:
            return None
        common = Path(r.stdout.strip())
        if not common.is_absolute():
            common = (root / common).resolve()
        # The common dir is <main-checkout>/.git (or a worktree admin dir under it);
        # its parent is the main checkout root.
        main = common.parent
        return main if main.is_dir() else None
    except Exception:
        return None


def _own_folder_name(root: Path) -> str:
    """This deployment's own id implied by a checkout FOLDER NAME, resolved from the
    MAIN checkout when this root is a linked worktree, else from the root itself
    (g-378-18506). Empty when neither names one."""
    main = _main_checkout_root(root)
    if main is not None and main.resolve() != Path(root).resolve():
        # A linked worktree: read the own name from the main checkout's folder and
        # its .env.local, which the worktree itself does not carry.
        return _own_environment_id(main) or main.resolve().name.lower()
    return Path(root).resolve().name.lower()


def registry_terms(project_root) -> list[str]:
    """Registry environment ids that are peers of this deployment, sorted."""
    root = Path(project_root)
    skip = {GENERIC_ENV_ENTRY[: -len(".yaml")].lower(), _own_folder_name(root)}
    own = _own_environment_id(root)
    if own:
        skip.add(own)
    # The own name resolved from the main checkout (): a linked worktree
    # carries neither the deployment-named folder nor .env.local, so without this the
    # deployment's own id would read as a peer and the domain-leak gate would refuse
    # the <id>@<own> citation form check-bare-store-ids requires.
    main = _main_checkout_root(root)
    if main is not None:
        main_own = _own_environment_id(main)
        if main_own:
            skip.add(main_own)
    registry = load_env_registry(root / REGISTRY_REL)
    return sorted(e for e in registry if e.lower() not in skip)


def effective_terms(project_root) -> list[str]:
    """Static terms first, then the derived ids; a term in both appears once."""
    terms = static_terms(project_root)
    seen = set(terms)
    for t in registry_terms(project_root):
        if t not in seen:
            terms.append(t)
            seen.add(t)
    return terms


def effective_text(project_root) -> str:
    text = (Path(project_root) / BLOCKLIST_REL).read_text(encoding="utf-8", errors="replace")
    derived = [t for t in registry_terms(project_root) if t not in set(_terms_of(text))]
    if not text.endswith("\n"):
        text += "\n"
    return text + "# --- registry-derived peer deployment ids (run time, g-115-10427) ---\n" + "".join(
        t + "\n" for t in derived)


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    root = Path(argv[0]) if argv else Path(__file__).resolve().parents[2]
    sys.stdout.buffer.write(effective_text(root).encode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
