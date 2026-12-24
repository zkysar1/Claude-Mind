"""Per-agent path resolution for the runtime daemon.

The daemon receives the agent name on every request via the `X-Mind-Agent`
header. Each agent has its own `<agent>/local-paths.conf` describing where
WORLD_DIR and META_DIR live (typically a shared external drive). This module
parses those confs lazily and caches the result keyed by agent name.

Why not import `_paths.py` from core/scripts/? Because that module bakes the
agent context into module-level constants at import time, and the daemon
serves many agents from one process. We need per-request resolution.
"""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path
from typing import Dict, NamedTuple, Optional

# Single source of truth for path absolutization lives in
# core/scripts/_path_helpers.py. Daemon and CLI tiers share it. Add
# core/scripts/ to sys.path once at module load so the import is direct.
_SCRIPTS_DIR = str(Path(__file__).resolve().parents[2] / "core" / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
from _path_helpers import (  # noqa: E402
    absolutize,
    assert_not_cruft,
    CruftPathRefused,
)


# --- Agent-dir resolution (Phase 2.5.C/D) ---
# Empty string = agent dirs at PROJECT_ROOT (legacy layout, pre-2026-05-19).
# Currently "agents" — agent dirs live at PROJECT_ROOT/agents/<name>.
# AGENTS_PARENT_DIR MUST stay in sync across all 3 resolver layers:
#   core/scripts/_paths.py
#   core/scripts/_paths.sh
#   mind_api/src/agent_paths.py  (this file)
# Plus 2 import-cycle-proof inlined copies:
#   core/scripts/_agents.py
#   core/scripts/path-resolution-hook.py
# See CLAUDE.md "Agent-dir Resolution" section.
AGENTS_PARENT_DIR = "agents"

# --- Per-session dirs (Phase 2.6) ---
# Each agent has agents/<name>/sessions/<SID>/ for per-session snapshot
# state (binding, runner-token, scratch, iteration-checkpoint, etc.).
# Cross-session state stays in agents/<name>/session/ (singular).
SESSIONS_DIRNAME = "sessions"
SESSION_DIRNAME = "session"


# --- Resolution ------------------------------------------------------------

class Tenant(NamedTuple):
    """H9-light: named pair of (world_path, meta_path) — the Phase-5 abstraction seam.

    A tenant is the unit that selects which (WORLD, META) the daemon serves
    for a given request. Today there is exactly one tenant per agent (the
    default tenant, derived from `<agent>/local-paths.conf`). The
    X-Mind-Tenant header captured by `server.py` into `ctx.tenant` is
    propagated but not yet used to select a different (world, meta) pair.

    H5 (multi-tenant runtime, post-stop) will extend AgentPathResolver to
    map a tenant identifier from the header to a non-default Tenant. The
    type defined here is the seam that makes that extension possible
    without re-touching the world/ or meta/ packages.

    Construct via `AgentPaths.tenant` (the default path) or directly when
    an alternate (world, meta) pair is needed for testing.
    """
    world_path: Path
    meta_path: Path


class AgentPaths:
    """Resolved paths for a specific agent.

    `world` and `meta` come from the agent's local-paths.conf; `agent` is
    always PROJECT_ROOT/<agent-name>. None of the directories are required to
    exist (the caller is responsible for handling missing files).
    """

    __slots__ = ("agent_name", "world", "meta", "agent", "project_root")

    def __init__(self, agent_name: str, world: Path, meta: Path, agent: Path,
                 project_root: Path):
        self.agent_name = agent_name
        self.world = world
        self.meta = meta
        self.agent = agent
        # project_root is the framework repo root (parent of core/). Carried
        # explicitly so daemon endpoints can invoke gates that need the repo
        # path (uncommitted-work git probe, goal-duplication git log + target-
        # state scan) without re-deriving via Path manipulation.
        self.project_root = project_root

    def __repr__(self) -> str:  # pragma: no cover — diagnostic only
        return (f"AgentPaths(agent={self.agent_name!r}, world={self.world}, "
                f"meta={self.meta}, agent={self.agent}, "
                f"project_root={self.project_root})")

    @property
    def tenant(self) -> "Tenant":
        """The default Tenant for this agent — pair of (world, meta) paths.

        H9-light seam: callers needing only the (world, meta) pair (e.g.,
        the world-service and meta-service modules under mind_api/src/world
        and mind_api/src/meta) can request `paths.tenant` and stay agnostic
        to the rest of AgentPaths. See `Tenant` for the H5 evolution path.
        """
        return Tenant(world_path=self.world, meta_path=self.meta)

    @property
    def sessions_root(self) -> Path:
        """Parent dir for per-session dirs: agents/<name>/sessions/."""
        return self.agent / SESSIONS_DIRNAME

    def session_dir(self, sid: str) -> Path:
        """Per-session dir for a given sid: agents/<name>/sessions/<sid>/."""
        return self.sessions_root / sid

    @property
    def state_dir(self) -> Path:
        """Cross-session state dir (the singular 'session/'): agents/<name>/session/."""
        return self.agent / SESSION_DIRNAME

    def body_wm_path(self, unit_key: str) -> Path:
        """Per-Body working-memory path: agents/<name>/sessions/<unitKey>/working-memory.yaml.

        The raw per-Body WM location (Phase 1A, Mind/Body convergence — g-306-61).
        A Body is a forked instance of the Mind keyed by unitKey (locally the
        session SID). See the `mind-engine-identity-bridge` tree node.
        """
        return self.session_dir(unit_key) / "working-memory.yaml"

    def wm_path(self, unit_key: Optional[str] = None) -> Path:
        """Effective working-memory path with reducer-aware per-Body routing
        (Phase 1A, g-306-61; reducer-aware, g-306-62).

        Routes to the per-Body WM (`body_wm_path`) when `unit_key` names a Body
        whose forked body-WM-FILE exists (`sessions/<unitKey>/working-memory.yaml`);
        otherwise the agent-wide WM (`state_dir/working-memory.yaml`).

        The activation signal is the body-WM-FILE, NOT the body-manifest. /start
        FORK-BODY writes a manifest for EVERY Body but `cp`s the WM (creating the
        body-WM-file) ONLY for a NON-reducer Body. The REDUCER (the Body holding
        running-session-id) gets a manifest but no body-WM-file, so it stays on
        the agent-wide WM. Backward-compatible: with one Body (the reducer), or
        no `unit_key`, this collapses to today's agent-wide path — inert until a
        2nd Body forks, with no dependency on the Phase 1C merge for the
        single-Body case. See conventions/session-state.md "Phase 1B".
        """
        if unit_key:
            if self.body_wm_path(unit_key).exists():
                return self.body_wm_path(unit_key)
        return self.state_dir / "working-memory.yaml"

    def retrieval_session_path(self, unit_key: Optional[str] = None) -> Path:
        """Effective retrieval-session manifest path with reducer-aware per-Body
        routing (Phase 1D, g-306-64).

        Sibling of `wm_path` for the retrieve endpoint's utilization manifest.
        Routes to the per-Body manifest
        (`sessions/<unitKey>/body-retrieval-session.json`) when `unit_key` names
        a Body whose forked body-WM-FILE exists; otherwise the agent-wide
        `state_dir/retrieval-session.json`. SAME activation signal as `wm_path`
        (the forked body-WM-file), so a reducer/observer — or no `unit_key` —
        collapses to today's agent-wide path, inert until a 2nd Body forks. This
        keeps concurrent Bodies from clobbering each other's retrieval/
        utilization audit trail.

        CONSUMERS NOW AGREE WITH THIS WRITER (g-115-6653, 2026-08-19). Until
        then every consumer composed `AGENT_DIR/"session"/"retrieval-session.json"`
        by hand, so on a worker Body they read a file this method never returns —
        utilization-feedback reported `goal_mismatch` and phase-4-26-gate went
        fail-open GREEN against a live 48-item manifest one directory away. All
        nine sites (utilization-feedback, phase-4-26-gate, exhaustive-search-gate,
        compounding-events, pre-apply-consult-gate, iteration-close x3,
        utilization-gate) now route through the CLI mirrors
        `_paths.py::retrieval_session_path` / `_paths.sh::retrieval_session_path`,
        pinned against this method by
        core/scripts/tests/test_retrieval_session_path_parity.py. Change one side
        and that parity test fails — which is the point, because a writer and its
        readers drifting apart silently is exactly what this cost.
        """
        if unit_key:
            if self.body_wm_path(unit_key).exists():
                return self.session_dir(unit_key) / "body-retrieval-session.json"
        return self.state_dir / "retrieval-session.json"

    @property
    def agents_root(self) -> Path:
        """Directory containing all agent subdirs: PROJECT_ROOT/agents/ (or
        PROJECT_ROOT if legacy AGENTS_PARENT_DIR==''). Mirrors _paths.agents_root()
        (CLI SSOT) and AgentPathResolver._agents_root(). Endpoints that glob across
        ALL agents (e.g. skill_discovery journal/companion-script sources) MUST use
        this — NEVER ctx.paths.project_root.glob("*/...") (agents/ glob-drift bug
        class: depth-1 matches nothing post-relocation; g-115-1405)."""
        return self.project_root / AGENTS_PARENT_DIR if AGENTS_PARENT_DIR else self.project_root


def _parse_conf(conf_path: Path) -> Dict[str, str]:
    """Parse a local-paths.conf file into a dict. Mirrors _paths.py:_parse_conf."""
    out: Dict[str, str] = {}
    try:
        text = conf_path.read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("\"", "'"):
            val = val[1:-1]
        out[key.strip()] = val
    return out


class AgentPathResolver:
    """Caches `AgentPaths` keyed by agent name. Thread-safe.

    The cache is invalidated only by `clear_cache()`. In practice, an agent's
    local-paths.conf is written once at /start time and never changes for the
    life of the daemon. If it does change, restart the daemon — the cost is
    one cold call.
    """

    def __init__(self, project_root: Path):
        self.project_root = project_root
        self._cache: Dict[str, AgentPaths] = {}
        self._lock = threading.Lock()

    def resolve(self, agent_name: Optional[str]) -> AgentPaths:
        """Resolve paths for `agent_name`.

        When `agent_name` is None or empty, falls back to the first agent that
        has a local-paths.conf. This matches the behaviour of _paths.py for
        hook contexts where MIND_AGENT is not set.
        """
        key = (agent_name or "").strip()
        if not key:
            key = self._first_available_agent()

        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                return cached

        resolved = self._resolve_uncached(key)
        with self._lock:
            self._cache[key] = resolved
        return resolved

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    # --- internals ---

    def _agents_root(self) -> Path:
        """Directory containing all agent subdirs."""
        if AGENTS_PARENT_DIR:
            return self.project_root / AGENTS_PARENT_DIR
        return self.project_root

    def _agent_dir(self, name: str) -> Path:
        """Filesystem path for an individual agent's dir."""
        return self._agents_root() / name

    def _first_available_agent(self) -> str:
        """Find the first agent whose local-paths.conf resolves a WORLD_PATH.

        Empty string if none. Skips empty or partial confs (e.g. an abandoned
        `/start <agent>` that created the agent dir + an empty local-paths.conf
        at Phase A2 but never completed Phase B path config) so a misconfigured
        agent sorting first does NOT poison agent-less resolution. Mirrors the
        _paths.py / _paths.sh first-available-conf fix (2026-06-14: an empty
        agents/delta/local-paths.conf sorted before omni's, making agent-less
        daemon requests — including /v1/admin/health — resolve agent='delta'
        and raise WORLD_PATH-unresolved, which read as a daemon-down 500 and
        triggered a kill-and-respawn death spiral).

        It also passes over an agent whose SERVED roots are unresolved or do
        not exist (g-115-11554), because _resolve_uncached refuses those: a
        stale throwaway conf sorting first would otherwise fail every
        agent-less request that touches paths. The probe asks _resolve_src,
        never the raw WORLD_PATH: an env override or a .mind-data/ root is
        served instead of the conf's value, so it is the same for every
        candidate, and a missing one is refused for all of them, which is the
        point. When no candidate passes, the first one with a WORLD_PATH is
        returned, so the refusal names a real agent."""
        first = ""
        for conf_path in sorted(self._agents_root().glob("*/local-paths.conf")):
            conf = _parse_conf(conf_path)
            if not conf.get("WORLD_PATH"):
                continue
            first = first or conf_path.parent.name
            world_src = self._resolve_src(conf, "MIND_WORLD", "WORLD_PATH", "world")
            meta_src = self._resolve_src(conf, "MIND_META", "META_PATH", "meta")
            if world_src and meta_src and not self._missing_roots(
                    absolutize(world_src, self.project_root),
                    absolutize(meta_src, self.project_root)):
                return conf_path.parent.name
        return first

    def _resolve_uncached(self, agent_name: str) -> AgentPaths:
        """Compute paths for `agent_name` without touching the cache.

        Resolution order matches _paths.py (plan v1 step 0.1 hard-cut):
          - env override MIND_WORLD wins for world; MIND_META wins for meta
          - else local-paths.conf entries WORLD_PATH / META_PATH
          - else raise RuntimeError (NO PROJECT_ROOT/world|meta fallback)

        Single source of truth: world/meta MUST come from env or conf. A
        PROJECT_ROOT mirror is the cruft failure mode this resolver refuses.
        """
        # local-paths.conf — may not exist (e.g. bare daemon test with no agents)
        conf = {}
        if agent_name:
            conf_path = self._agent_dir(agent_name) / "local-paths.conf"
            conf = _parse_conf(conf_path) if conf_path.exists() else {}
        else:
            # No agent_name: try first available conf (hook contexts without
            # an X-Mind-Agent header). If none exists, world/meta resolution
            # below raises — matches CLI behavior.
            for cand in sorted(self._agents_root().glob("*/local-paths.conf")):
                conf = _parse_conf(cand)
                if conf:
                    break

        world_src = self._resolve_src(conf, "MIND_WORLD", "WORLD_PATH", "world")
        if not world_src:
            raise RuntimeError(
                f"agent_paths: WORLD_PATH unresolved for agent={agent_name!r} "
                f"(no MIND_WORLD env, no .mind-data/ root, no WORLD_PATH in "
                f"local-paths.conf). Plan v1 step 0.1: no PROJECT_ROOT/world fallback."
            )
        meta_src = self._resolve_src(conf, "MIND_META", "META_PATH", "meta")
        if not meta_src:
            raise RuntimeError(
                f"agent_paths: META_PATH unresolved for agent={agent_name!r} "
                f"(no MIND_META env, no .mind-data/ root, no META_PATH in "
                f"local-paths.conf). Plan v1 step 0.1: no PROJECT_ROOT/meta fallback."
            )
        if not agent_name:
            raise RuntimeError(
                "agent_paths: agent_name empty — daemon must receive a valid "
                "X-Mind-Agent header. No PROJECT_ROOT fallback for agent dir."
            )

        world = absolutize(world_src, self.project_root)
        meta = absolutize(meta_src, self.project_root)
        # : a root that resolves but does not exist is refused, not
        # served. Measured on a Windows box: a daemon recycled from a shell that
        # exported MSYS_NO_PATHCONV=1 served a phantom, empty C:/c/... world for
        # 7 minutes with rc=0 and empty results, and one write landed there. A
        # refusal is never cached (resolve() caches only successes), so the
        # next request re-resolves once the root exists.
        missing = self._missing_roots(world, meta)
        if missing:
            raise RuntimeError(
                "agent_paths: "
                + "; ".join(f"{name} root {path} does not exist" for name, path in missing)
                + f" (agent={agent_name!r}). Refusing to serve it: a missing root "
                "reads as an empty store, so every read answers 'nothing found' and a "
                "write lands in a tree nobody reads (g-115-11554). Create the root "
                "(init-world.sh / init-meta.sh) or fix MIND_WORLD / MIND_META / "
                "local-paths.conf, then restart the daemon: it keeps the paths that it was "
                "started with (mind-api-start.sh --restart)."
            )
        agent_dir = self._agent_dir(agent_name)

        return AgentPaths(
            agent_name=agent_name,
            world=world,
            meta=meta,
            agent=agent_dir,
            project_root=self.project_root,
        )

    def _resolve_src(self, conf: Dict[str, str], env_key: str, conf_key: str,
                     subdir: str) -> Optional[str]:
        """The root a request is served from: 1. env override -> 2/3.
        .mind-data/ (.env.local | bare default, when the dir exists) ->
        4. local-paths.conf -> None (the caller raises).

        asp-330 M1 (g-330-01): .mind-data/ local storage root. Symmetric to
        _paths.py _resolve_tier and the _paths.sh .mind-data/ block (3 resolver
        layers, no shared code). When PROJECT_ROOT/.mind-data/ exists it is the
        local storage root by convention (world -> .mind-data/world,
        meta -> .mind-data/meta); an optional .mind-data/.env.local overrides
        per-tier paths. GATED on the dir existing, so a configured daemon
        (external local-paths.conf, no .mind-data/) resolves exactly as before.
        """
        val = os.environ.get(env_key)
        if val:
            return val
        mind_data = self.project_root / ".mind-data"
        if mind_data.is_dir():
            env_local = mind_data / ".env.local"
            val = (_parse_conf(env_local) if env_local.exists() else {}).get(conf_key)
            if val:
                return val
            return str(mind_data / subdir)
        return conf.get(conf_key)

    @staticmethod
    def _missing_roots(world: Path, meta: Path) -> "list[tuple[str, Path]]":
        """The served roots that do not exist, as (name, path) ().

        Local storage only: under own-cloud the local tree is a read-through
        cache, so a missing directory proves nothing about the store (guard-980).
        """
        if os.environ.get("STORAGE_BACKEND", "local").strip().lower() == "own-cloud":
            return []
        return [(name, path) for name, path in (("world", world), ("meta", meta))
                if not path.is_dir()]
