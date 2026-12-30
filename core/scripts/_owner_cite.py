"""Owner-ask proofs for P7 enforcement (core/config/conventions/goal-schemas.md,
owner_ask_provenance) and for an owner promote (gates/candidate_transition.promote_check).

An owner head in origin_signal (_goal_source.infer() == "user") filed from a session no
person is at counts as the owner's ask only when its `owner_cites` names a record that
proves the owner asked for THIS goal. check() reads the comma- or whitespace-separated
tokens (the first MAX_CITE_TOKENS, within MAX_CITE_CHARS) and answers (True, why) on the
first one that resolves, else (False, why each token failed); the add path stamps that why
as the provenance reason. verified() is its yes or no. The tokens:

  g-NNN-NN        a goal the owner filed (an owner head whose own stamp reads interactive,
                  cited or user_context, and not one that quotes nothing the owner typed) on
                  the same aspiration, in the same store, as the goal being filed: the
                  owner's ask that goal is part of
  booking:<key>   the live booked run with that key (booked_run.py), for a goal filed into
                  that booking's own aspiration (tagged booked-run:<key>)
  inbound:<name>  a directive the inbound drain claimed on this box: the record file of
                  that name (percent-encoded, as the drain writes it; an absolute path to
                  the record also works) in a processing/ or processed/ lane of
                  $INBOUND_SPOOL_ROOT/$INBOUND_ENVIRONMENT_KEY (the variables the drain
                  reads; a vessel's daemon gets them from its EnvironmentFile), of kind
                  "directive", whose text is exactly what opens the goal's description, up
                  to the drain's footer
  prompt:<id>     a message the owner typed into the filing session itself, which the
                  UserPromptSubmit hook recorded (_owner_prompt): at most a day old, sent by
                  a person as the session's transcript shows, and quoted in the goal

A board message is not a proof (removed 2026-12-01): the board takes a post's author from
its caller, the owner's words reach the board only as an agent's relay, and every non-agent
author on the live board was a peer deployment's agent or an automation. An ask the owner
makes in chat is anchored by the goal that interactive session files.

names_goal() answers the promote door: an agent's promoted_by owner is the owner's when a
cite names a goal the owner filed whose title or description names the promoted goal.

Each check reads something the filer cannot produce by typing an id: a stamp only the add
path writes, a booking file only the launcher writes, a spool record only the drain claims,
a prompt record only the UserPromptSubmit hook writes. The agent's own tools may not write
any of them (bash-store-write-guard, path-resolution-hook; P7 review, 2026-12-01), so a
forged one takes a process that writes outside those tools, which this does not close, and
goal-schemas.md says so. A cite it cannot read proves nothing: the goal is parked as a
candidate, never lost.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

import _owner_prompt
from _goal_source import infer, owner_label_unproven

#: inbound_drain.PROCESSING and PROCESSED; test_owner_ask_provenance pins them equal
INBOUND_LANES = ("processing", "processed")
#: inbound_drain.SPOOL_ROOT_ENV and the key inbound-drain-default.sh drains; the tests pin both
SPOOL_ROOT_ENV = "INBOUND_SPOOL_ROOT"
ENVIRONMENT_KEY_ENV = "INBOUND_ENVIRONMENT_KEY"
#: how inbound_drain opens the footer it writes after a directive's text
DRAIN_FOOTER = "\n\n---\nFiled by mind-inbound-drain"
#: the stamp kinds of a goal the owner filed (_goal_source.owner_ask_provenance)
_OWNER_KINDS = ("interactive", "cited", "user_context")
#: a cite list is read only this far: every token that does not resolve costs a store scan
MAX_CITE_TOKENS = 5
MAX_CITE_CHARS = 2048
_GOAL_ID = re.compile(r"g-(\d+)-\d+\Z")


def cite_tokens(cites) -> list:
    """The tokens of a cite list, bounded before the split."""
    return str(cites or "")[:MAX_CITE_CHARS].replace(",", " ").split()[:MAX_CITE_TOKENS]


def asp_of(goal_id):
    """The aspiration a goal id was minted under ( -> ), or None."""
    m = _GOAL_ID.match(str(goal_id or ""))
    return f"asp-{m.group(1)}" if m else None


def verified(goal, *, project_root, store_dir=None, asp_id=None, now=None,
             session_dir=None) -> bool:
    """True when goal's owner_cites names a record that proves the owner asked for it."""
    return check(goal, project_root=project_root, store_dir=store_dir, asp_id=asp_id,
                 now=now, session_dir=session_dir)[0]


def check(goal, *, project_root, store_dir=None, asp_id=None, now=None, session_dir=None):
    """(True, why) when goal's owner_cites names a record that proves the owner asked for
    it, else (False, why each token failed).

    `store_dir` is the store the goal is filed into (the world directory or an agent's)
    and `asp_id` its aspiration (default: the one its id names). A goal or booking cite
    binds to both, so without them neither proves anything. `session_dir` is the filing
    session's directory when that session is bound to the filing agent: a prompt cite is
    looked up there and nowhere else."""
    when = now or datetime.now(timezone.utc)
    asp = asp_id or asp_of(goal.get("id"))
    store = Path(store_dir) if store_dir is not None else None
    tokens = cite_tokens(goal.get("owner_cites"))
    if not tokens:
        return False, "owner_cites names no record"
    misses = []
    for token in tokens:
        try:
            why = _miss(token, goal, Path(project_root), store, asp, when, session_dir)
        except Exception as exc:  # noqa: BLE001 - a cite it cannot read proves nothing
            why = f"unreadable ({type(exc).__name__})"
        if why is None:
            return True, f"{_shown(token)} proves the ask"
        misses.append(f"{_shown(token)}: {why}")
    return False, "; ".join(misses)


def _shown(token) -> str:
    """A token as a reason quotes it: bounded, since a cite is the filer's own text."""
    t = str(token)
    return t if len(t) <= 80 else t[:77] + "..."


def _miss(token, goal, project_root, store, asp_id, now, session_dir):
    """Why `token` does not prove the owner asked for `goal`, or None when it does."""
    if token.startswith("inbound:"):
        return _directive_miss(unquote(token[len("inbound:"):]), goal)
    if token.startswith("prompt:"):
        return _owner_prompt.miss(session_dir, token[len("prompt:"):], goal, now)
    if not (token.startswith("booking:") or _GOAL_ID.match(token)):
        return "not a cite (g-NNN-NN, booking:<key>, inbound:<name>, prompt:<id>)"
    if store is None or asp_id is None:
        return "no store and aspiration to bind it to"
    if token.startswith("booking:"):
        import booked_run  # noqa: PLC0415 - stdlib-only at import; its daemon client loads lazily
        key = token[len("booking:"):]
        if not _booking_live(project_root, key, now):
            return "no live booking with that key"
        if f"{booked_run.TAG}:{key}" not in ((_aspiration(store, asp_id) or {}).get("tags") or []):
            return f"{asp_id} is not that booking's aspiration"
        return None
    if token == goal.get("id"):
        return "a goal cannot cite itself"
    seen = False
    for g in (_aspiration(store, asp_id) or {}).get("goals") or []:
        if isinstance(g, dict) and g.get("id") == token:
            if owner_filed(g):
                return None
            seen = True
    return "not a goal the owner filed" if seen else f"no such goal on {asp_id} in this store"


def owner_filed(g) -> bool:
    """g is a goal the owner filed: an owner head carrying a stamp only the add path writes."""
    prov = g.get("owner_ask_provenance")
    return (infer(g.get("origin_signal")) == "user" and isinstance(prov, dict)
            and prov.get("kind") in _OWNER_KINDS and not owner_label_unproven(prov))


def names_goal(goal_id, cites, *, world_dir, agents_root) -> bool:
    """True when a cite names a goal the owner filed whose title or description names
    goal_id: what proves an agent's promoted_by owner (candidate_transition.promote_check).
    Every store is read, live and archived, because the owner may file the ask anywhere;
    the mention ties the ask to this goal, so a cite cannot borrow an unrelated owner goal."""
    gid = str(goal_id or "")
    if not _GOAL_ID.match(gid):
        return False
    mention = re.compile(rf"(?<![\w-]){re.escape(gid)}(?![\w-])")
    bases = [Path(world_dir), *_agent_dirs(agents_root)]
    for token in cite_tokens(cites):
        if token == gid or not _GOAL_ID.match(token):
            continue
        for base in bases:
            for name in ("aspirations.jsonl", "aspirations-archive.jsonl"):
                for asp in _records(base / name, f'"{token}"'):
                    for g in (asp.get("goals") or []) if isinstance(asp, dict) else []:
                        if (isinstance(g, dict) and g.get("id") == token and owner_filed(g)
                                and mention.search(f"{g.get('title') or ''}\n"
                                                   f"{g.get('description') or ''}")):
                            return True
    return False


def _agent_dirs(agents_root) -> list:
    try:
        root = Path(agents_root)
        return sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []
    except (OSError, TypeError):
        return []


def _booking_live(project_root: Path, key: str, now: datetime) -> bool:
    import booked_run  # noqa: PLC0415 - stdlib-only at import; its daemon client loads lazily
    # The tick's own resolution (booked_run.booking_path): its env seam, else the project's file.
    path = Path(os.environ.get(booked_run.BOOKING_ENV)
                or project_root / booked_run.BOOKING_RELPATH)
    booking, _ = booked_run.load_booking(path)
    return (bool(key) and booking is not None and booking.key == key
            and booked_run.active_until(path, now) is not None)


def _directive_miss(ref: str, goal):
    """Why inbound:<ref> does not prove the ask, or None. `ref` is a record's file name,
    looked up in both lanes of this box's spool, or an absolute path to the record."""
    root = os.environ.get(SPOOL_ROOT_ENV, "").strip()
    key = os.environ.get(ENVIRONMENT_KEY_ENV, "").strip()
    if not (root and key):
        return f"no inbound spool on this box ({SPOOL_ROOT_ENV} or {ENVIRONMENT_KEY_ENV} unset)"
    env_dir = (Path(root) / key).resolve()
    path = Path(ref)
    if path.is_absolute():
        candidates = [path]
    elif ref not in ("", ".", "..") and path.name == ref:
        candidates = [env_dir / lane / ref for lane in INBOUND_LANES]
    else:
        return "neither a record name nor an absolute path"
    real = next((c.resolve(strict=True) for c in candidates if c.is_file()), None)
    if real is None:
        return "no such record in this box's spool lanes"
    if real.parent.name not in INBOUND_LANES or real.parent.parent != env_dir:
        return "not in a processing/ or processed/ lane of this box's spool"
    record = json.loads(real.read_text(encoding="utf-8-sig"))
    if not isinstance(record, dict) or record.get("kind") != "directive":
        return "not a directive record"
    text = record.get("text")
    if not (isinstance(text, str) and text.strip()):
        return "the record holds no directive text"
    if not str(goal.get("description") or "").startswith(text.strip() + DRAIN_FOOTER):
        return "the description does not open with the directive's text and the drain's footer"
    return None


def _aspiration(store: Path, asp_id: str):
    """The aspiration asp_id in this store's live file, or None."""
    for asp in _records(store / "aspirations.jsonl", f'"{asp_id}"'):
        if isinstance(asp, dict) and asp.get("id") == asp_id:
            return asp
    return None


def _records(path: Path, needle: str):
    """The JSON records on the lines of `path` that contain `needle`."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if needle in line:
                    try:
                        yield json.loads(line)
                    except ValueError:
                        continue
    except OSError:
        return
