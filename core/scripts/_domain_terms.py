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
    return _terms_of(p.read_text(encoding="utf-8", errors="replace"))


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


def registry_terms(project_root) -> list[str]:
    """Registry environment ids that are peers of this deployment, sorted."""
    root = Path(project_root)
    skip = {GENERIC_ENV_ENTRY[: -len(".yaml")].lower(), root.resolve().name.lower()}
    own = _own_environment_id(root)
    if own:
        skip.add(own)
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
