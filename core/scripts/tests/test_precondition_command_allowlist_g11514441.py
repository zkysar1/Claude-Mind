""": write-time validation of stored command_succeeds preconditions.

The defect: a verification.preconditions entry of type command_succeeds whose
command is outside predicate.py's ALLOWED_COMMAND_PREFIXES is accepted at every
write seam with rc 0 / 200, and predicate.py then refuses it at EVERY
evaluation ("command not in allowlist"), so the goal waits behind a condition no
sweep can clear — permanent, and invisible until someone reads
`goal-selector blocked` or runs `predicate.py --goal`.

The fix: one shared helper, `_goal_fields.command_succeeds_allowlist_error`,
wired into four write seams (CLI add, CLI update, daemon add, daemon update).
The decision is `predicate._command_allowed` over
`predicate.ALLOWED_COMMAND_PREFIXES` — imported lazily, so the write path and
the evaluator can NEVER drift. These tests pin that single source of truth:
whatever predicate.py allows or refuses is exactly what the write path allows
or refuses, computed from predicate's own live constants.
"""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT / "core" / "scripts"))

import predicate  # noqa: E402
from _goal_fields import command_succeeds_allowlist_error  # noqa: E402


def _pc(cmd, typ="command_succeeds", pc_id="pc-1"):
    """A structured precondition entry; alias spellings pass through the type."""
    return {"id": pc_id, "type": typ, "command": cmd}


def _verification(*pcs):
    return {"preconditions": list(pcs)}


# ── The pin: the write path uses predicate.py's OWN allowlist ──────────────
# No hand-typed prefix list anywhere in this file. Every "should pass" command
# is built from predicate.ALLOWED_COMMAND_PREFIXES itself, and every "should
# refuse" command is a string that starts with none of them. If the two ever
# drift, the drift shows up here as a failure, not in a goal that silently
# never becomes evaluable.


def test_allowed_prefixes_all_accepted():
    """Every prefix in predicate's own list yields an accepted entry."""
    for prefix in predicate.ALLOWED_COMMAND_PREFIXES:
        v = _verification(_pc(prefix + " some-thing"))
        err = command_succeeds_allowlist_error(v, "g-TEST-ALLOW")
        assert err is None, f"prefix {prefix!r} was refused: {err}"


def test_command_outside_allowlist_refused():
    """A command starting with none of the allowed prefixes is refused, and
    the refusal names the allowed prefixes so the writer can rewrite."""
    v = _verification(_pc("gh pr view 1095 --json merged"))
    err = command_succeeds_allowlist_error(v, "g-TEST-REFUSE")
    assert err is not None, "bad command was accepted at write time"
    assert "command_succeeds_outside_allowlist" in err
    # The refusal must teach the allowed forms, not just refuse.
    for prefix in predicate.ALLOWED_COMMAND_PREFIXES:
        assert prefix in err, f"refusal does not name allowed prefix {prefix!r}"


def test_env_prefixed_allowed_command_accepted():
    """_strip_env_prefix: one leading env assignment does not change the
    verdict — the evaluator strips it, so the write path must accept it too."""
    v = _verification(_pc("STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests -k foo"))
    err = command_succeeds_allowlist_error(v, "g-TEST-ENV")
    assert err is None, f"env-prefixed allowed command was refused: {err}"


def test_alias_type_judged_as_command_succeeds():
    """A command_check / test / grep alias is normalized to command_succeeds
    and judged by the same allowlist (predicate.normalize_check)."""
    for alias in ("command_check", "test", "grep"):
        v = _verification({"id": "pc-a", "type": alias, "target": "ls -la /nowhere"})
        err = command_succeeds_allowlist_error(v, "g-TEST-ALIAS")
        assert err is not None, f"alias {alias!r} with a bad command was accepted"


def test_introduced_only_stored_entry_passes():
    """A goal that ALREADY carries the bad entry can still have its outcomes
    edited: the write introduces nothing new, so it is not refused (the
    introduced-only rule of the daemon's Layers 0e/0f/0g and the CLI twin)."""
    bad = _pc("gh pr view 1095 --json merged")
    v = _verification(bad)
    err = command_succeeds_allowlist_error(v, "g-TEST-STORED",
                                           stored_preconditions=[bad])
    assert err is None, f"stored (introduced-only) entry was refused: {err}"


def test_a_time_limit_does_not_make_a_stored_entry_a_new_one():
    """The daemon sets a stored wait's time limit itself (net_at, ), so an entry
    given back without it, or an old one that gets one, is still the stored entry."""
    bad = _pc("gh pr view 1095 --json merged")
    limited = dict(bad, net_at="2027-01-01T00:00:00")
    for stored, given in ((limited, bad), (bad, limited)):
        err = command_succeeds_allowlist_error(_verification(given), "g-TEST-LIMIT",
                                               stored_preconditions=[stored])
        assert err is None, f"a time limit made a stored entry new: {err}"
    err = command_succeeds_allowlist_error(
        _verification(dict(limited, command="gh pr view 1096 --json merged")), "g-TEST-LIMIT",
        stored_preconditions=[limited])
    assert err is not None, "a changed command passed as the stored entry"


def test_introduced_only_new_entry_still_refused():
    """Introduced-only must not become an escape hatch: a SECOND bad entry,
    not present in the stored list, is still refused even when the first one
    is stored."""
    stored = _pc("gh pr view 1095 --json merged", pc_id="pc-old")
    new = _pc("rm -rf /tmp/x", pc_id="pc-new")
    v = _verification(stored, new)
    err = command_succeeds_allowlist_error(v, "g-TEST-INTRODUCED",
                                           stored_preconditions=[stored])
    assert err is not None, "a newly introduced bad entry was not refused"
    assert "pc-new" in err


def test_non_command_types_untouched():
    """goal_completed_after and other types are the schema gate's business,
    not the allowlist's — the helper must not widen its scope."""
    v = {"preconditions": [
        {"id": "pc-g", "type": "goal_completed_after", "goal_id": "g-1",
         "after_ref": "iso:2026-01-01T00:00:00"},
    ]}
    err = command_succeeds_allowlist_error(v, "g-TEST-OTHER")
    assert err is None, f"non-command type was touched: {err}"


def test_missing_command_is_shape_not_allowlist():
    """A command_succeeds entry with no command field is a shape problem the
    schema gate owns; the allowlist helper stays out of it."""
    v = {"preconditions": [{"id": "pc-x", "type": "command_succeeds"}]}
    err = command_succeeds_allowlist_error(v, "g-TEST-SHAPE")
    assert err is None, f"missing-command entry was refused by the allowlist: {err}"


def test_verdict_matches_evaluator_on_random_shapes():
    """The strongest pin: for a spread of commands, the helper's verdict is
    EXACTLY the negation of predicate._command_allowed — the write path and
    the evaluator agree entry by entry, computed from the same live
    constants, so drift between them is structurally impossible."""
    samples = [
        "bash core/scripts/a.sh",
        "bash world/scripts/b.sh",
        "python3 -m pytest x -k y",
        "python -m pytest x",
        "py -3 -m pytest x",
        "source core/scripts/_paths.sh && bash core/scripts/c.sh",
        "source core/scripts/_paths.sh && bash \"$WORLD_PATH/scripts/d.sh\"",
        "ls -la",
        "gh pr view 1",
        "git status",
        "cat /etc/passwd",
        # NOTE: the empty string is deliberately NOT in this pin — the helper
        # treats a missing/empty command as a SHAPE problem the schema gate
        # owns (see test_missing_command_is_shape_not_allowlist), while
        # _command_allowed("") returns False. That is an ownership boundary,
        # not drift; the shape case is pinned where it belongs.
    ]
    for cmd in samples:
        v = _verification(_pc(cmd))
        err = command_succeeds_allowlist_error(v, "g-TEST-PIN")
        allowed = predicate._command_allowed(cmd)
        assert (err is None) == allowed, (
            f"drift: command {cmd!r} allowed={allowed} but write-path "
            f"refusal={'none' if err is None else 'yes'}")