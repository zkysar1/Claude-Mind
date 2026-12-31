"""Generic meta/ YAML store — parity with core/scripts/meta-yaml.py.

Daemonises the 4 meta-yaml subcommands (Batch 6). META-scoped. The single
most byte-compat-sensitive subsystem because read and set use DIFFERENT YAML
dumpers and there are three side-effect write targets on `set`.

  GET  /v1/meta/yaml/read    ?file=..&field=..&json=1
  POST /v1/meta/yaml/set     {file,dotpath | key_path,value,string?,reason?}
  POST /v1/meta/yaml/append  {file,dotpath,item}
  POST /v1/meta/yaml/log     (raw JSON body == the record; appended verbatim)

CRITICAL byte-compat traps:
  - `read` YAML output uses the DEFAULT yaml.Dumper (NOT CSafeDumper):
    yaml.dump(value, default_flow_style=False, allow_unicode=True,
    sort_keys=False). Scalars print via str()+"\\n"; --json -> json.dumps(
    ensure_ascii=False, default=str)+"\\n".
  - `set` writes the target file via locked_write_yaml (CSafeDumper + history +
    changelog), then RAW-appends a record to meta/meta-log.jsonl
    (json.dumps(record, ensure_ascii=False, default=str)+"\\n" — NO lock/
    history/changelog), then for STRATEGY files (and non-rollback reasons) fires
    two further locked CSafeDumper writes: a backpressure monitor
    (meta/backpressure.yaml) and a generation transition
    (meta/strategy-generations.yaml, only if already version-initialised). These
    inline side-effect helpers are lifted verbatim from meta-yaml.py — they are
    intentionally slightly different from meta-generations.py / meta-backpressure.py
    (lightweight 2-level snapshot, 2-key metrics).
  - `log` appends the caller's raw JSON VERBATIM (the CLI writes stdin bytes
    untouched after a json.loads validation) — so the daemon appends the raw
    request body, never a re-serialised form.
  - resolve_path / navigate sys.exit in the CLI; here they raise _MetaYamlError
    (a SystemExit inside a daemon thread is not acceptable) -> mapped to HTTP 400.
    Field-not-found -> 404. NUL-corrupted file (OneDrive guard) -> 500.

`set` produces NO stdout in the CLI; the daemon returns {"status":"set",
"meta_change_id":mc_id} for the wrapper's benefit — byte-compat for `set` is on
the WRITTEN artefacts (target file + meta-log record + backpressure +
generations), not on stdout. Bounds clamping (load_bounds) reads the REAL
core/config/meta.yaml via project_root.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

import yaml

from .. import file_locks, history, changelog
from ..agent_paths import assert_not_cruft

from _fileops import _atomic_write_with_fallback, _validate_no_surrogates  # noqa: E402


class _MetaYamlError(Exception):
    def __init__(self, status, code, detail):
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail


# ---------------------------------------------------------------------------
# Path + IO helpers
# ---------------------------------------------------------------------------

def _agent_name(ctx) -> str:
    return (ctx.headers.get("x-mind-agent") or "").strip() or "system"


def _resolve_path(ctx, rel_path: str) -> Path:
    meta = ctx.paths.meta
    target = (meta / rel_path).resolve()
    if not target.is_relative_to(meta.resolve()):
        raise _MetaYamlError(400, "path_traversal",
                             "Path '{}' resolves outside meta/".format(rel_path))
    if target.suffix != ".yaml":
        raise _MetaYamlError(400, "bad_suffix",
                             "meta/ targets must end in .yaml — got '{}' "
                             "(resolved basename: {})".format(rel_path, target.name))
    return target


def _read_yaml(path: Path, force_fresh: bool = False) -> Dict[str, Any]:
    """force_fresh=True force-pulls the latest remote object AND records its
    ETag as the If-Match fence token, so a locked_rmw retry re-reads the peer's
    landed write and re-fences each attempt. Without it a stale local mirror
    fences every PUT against an etag the remote no longer has, and the 412
    repeats forever against a remote that never changes — the per-object
    stale-IfMatch DEADLOCK (rb-2639), not transient contention. Mirrors
    meta_impk._read_yaml. Default False keeps read-only callers on the
    cache-TTL ensure_local (no extra S3 GET per read)."""
    from storage_backend import get_backend
    if force_fresh:
        get_backend().refresh(path)  # force-pull latest + set If-Match fence (rb-2639)
    else:
        get_backend().ensure_local(path)  # own-cloud read-path fix 2026-07-02: materialize an S3-only file on a fresh box before the local read; no-op on LocalBackend and for out-of-root/git-shipped paths (keystone in owncloud_backend._refresh)
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as f:
        raw = f.read()
    if chr(0) in raw:
        raise _MetaYamlError(
            500, "nul_corruption",
            "{}: {} NUL byte(s) detected -- transient OneDrive sync corruption "
            "of a shared meta hot-file. NOT overwriting (read aborts, no clobber). "
            "(g-115-1271)".format(path.name, raw.count(chr(0))))
    data = yaml.safe_load(raw)
    return data if data is not None else {}


def _atomic_write_yaml(path: Path, data: Any) -> None:
    assert_not_cruft(path.parent, "mkdir (meta_yaml)")
    path.parent.mkdir(parents=True, exist_ok=True)

    def _write(handle):
        yaml.dump(data, handle, Dumper=yaml.CSafeDumper,
                  default_flow_style=False, allow_unicode=True, sort_keys=False)

    _atomic_write_with_fallback(path, _write, fallback_counter_key="daemon_meta_yaml_write")


def _persist_unlocked(ctx, path: Path, data: Any) -> None:
    """_persist's body WITHOUT the lock, for callers already inside a
    locked_rmw cycle. file_locks.locked is NOT reentrant (it takes a plain
    threading.Lock), so nesting it inside locked_rmw deadlocks the daemon
    thread."""
    base_dir = ctx.paths.meta
    agent = _agent_name(ctx)
    _validate_no_surrogates(data, path)
    history.snapshot(path, base_dir, agent)
    _atomic_write_yaml(path, data)
    changelog.append(base_dir, agent, path, "edit")


def _persist(ctx, path: Path, data: Any) -> None:
    assert_not_cruft(path.parent, "mkdir (meta_yaml)")
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_locks.locked(path):
        _persist_unlocked(ctx, path, data)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _navigate(data, dotpath):
    """Dot/bracket navigation; raises _MetaYamlError instead of sys.exit."""
    dotpath = re.sub(r"\[(\d+)\]", r".\1", dotpath).lstrip(".")
    if "[" in dotpath or "]" in dotpath:
        # A bracket the digit rewrite could not consume (empty `gaps[]`, an unsubstituted `gaps[<len>]`,
        # a negative `roi_history[-1]`) would survive into the split as a LITERAL key and be minted on the
        # root dict, silently, rc 0 (; three measured orphans). Refuse it by name.
        raise _MetaYamlError(400, "bad_dotpath_bracket",
                             "dotpath '{}' holds a bracket that is not a non-negative integer index "
                             "(empty, a placeholder, or negative); nothing was written".format(dotpath))
    parts = dotpath.split(".")
    current = data
    for i, part in enumerate(parts[:-1]):
        if isinstance(current, list):
            try:
                current = current[int(part)]
            except ValueError:
                raise _MetaYamlError(400, "navigate_error",
                                     "list index '{}' is not an integer at '{}'".format(
                                         part, ".".join(parts[:i + 1])))
            except IndexError:
                raise _MetaYamlError(400, "navigate_error",
                                     "list index {} out of range at '{}' (list len {})".format(
                                         part, ".".join(parts[:i + 1]), len(current)))
        elif isinstance(current, dict):
            if part not in current:
                current[part] = {}
            current = current[part]
        else:
            raise _MetaYamlError(400, "navigate_error",
                                 "Cannot navigate into {} at '{}'".format(
                                     type(current).__name__, ".".join(parts[:i + 1])))
    final_key = parts[-1]
    if isinstance(current, list):
        try:
            final_key = int(final_key)
        except ValueError:
            raise _MetaYamlError(400, "navigate_error",
                                 "list index '{}' is not an integer (target list at '{}')".format(
                                     final_key, ".".join(parts[:-1]) or "<root>"))
    return current, final_key


def _walk_key_path(data, key_path):
    """(parent, key) for a list of LITERAL keys, never split at a dot. Missing maps are made.

    config-overrides.yaml is keyed by flat dotted names (`tree.config.K_max`), and a
    dotpath cannot spell a key that holds a dot (config-set.sh is the caller).
    """
    current = data
    for part in key_path[:-1]:
        if isinstance(current, dict) and current.get(part) is None:
            current[part] = {}
        current = current[part] if isinstance(current, dict) else None
    if not isinstance(current, dict):
        raise _MetaYamlError(400, "navigate_error",
                             "key_path {} does not lead to a map; nothing was "
                             "written".format(key_path))
    return current, key_path[-1]


def _refuse_dotted_override(ctx, path, dotpath):
    """An override set by dotpath becomes nested maps that no reader looks at, and the
    caller was told "set". Setting the whole `overrides` map stays allowed."""
    if (path == (ctx.paths.meta / "config-overrides.yaml").resolve()
            and str(dotpath).lstrip(".").startswith(("overrides.", "overrides["))):
        raise _MetaYamlError(400, "dotted_override",
                             "'{}' would be split at its dots, and readers look for one flat "
                             "key, so the setting would not change. Nothing was written. Use "
                             "config-set.sh <config-file> <setting> <value>.".format(dotpath))


def _parse_value(raw):
    """Auto-detect type from string (verbatim from CLI)."""
    if raw == "null":
        return None
    if raw == "true":
        return True
    if raw == "false":
        return False
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        pass
    stripped = raw.strip()
    if stripped[:1] in ("[", "{"):
        try:
            return json.loads(stripped)
        except (json.JSONDecodeError, ValueError):
            pass
    return raw


def _is_json_string_literal(raw):
    """True for a whole JSON string literal, such as a double-quoted word ()."""
    stripped = raw.strip()
    if len(stripped) < 2 or stripped[0] != '"' or stripped[-1] != '"':
        return False
    try:
        return isinstance(json.loads(stripped), str)
    except (json.JSONDecodeError, ValueError):
        return False


def _coerce_set_value(raw, string_flag):
    if string_flag:
        return raw if isinstance(raw, str) else str(raw)
    if isinstance(raw, str):
        #  (guard-6911): a whole JSON string literal used to be stored WITH its quote
        # marks at rc 0, while the team-state writer stores the string it encodes. Refuse it, so
        # the two writers cannot disagree silently; --string keeps the marks when they are wanted.
        if _is_json_string_literal(raw):
            raise _MetaYamlError(
                400, "quoted_scalar",
                "refusing a value that is a whole JSON string literal ({} chars, starts with a quote "
                "mark): it would be stored WITH the quote marks. Pass the text without the quote "
                "marks, or pass the string flag (--string) when the quote marks are wanted. "
                "Nothing was written. (g-378-19450)".format(len(raw)))
        return _parse_value(raw)
    return raw  # already-typed JSON value


def _assert_type_preserved(prev, value, string_flag, dotpath):
    """Refuse a silent structured -> scalar-string whole-key replacement.

    THE DEFECT (g-115-3462, live-reproduced g-115-3433). `_parse_value` attempts
    json.loads ONLY when the stripped value starts with ``[`` or ``{``, and its
    invalid-JSON branch falls through to the raw string. meta-set.sh always sends
    ``value`` as a STRING, so a computed JSON payload that got a stray line of
    stdout prepended begins with ``p``, no parse is attempted, and the whole key
    is replaced by one scalar at HTTP 200 with nothing logged as wrong. Measured:
    33 gap dicts in meta/skill-gaps.yaml became a single 50,359-char string;
    `meta-read.sh` then returned `gaps` as type str and nothing errored anywhere.
    g-115-1263 closed only the WELL-FORMED-JSON half of this class (arrays now
    round-trip); the malformed half is what this closes.

    Scope is deliberately narrow: ONLY list/dict -> str, and ONLY without the
    explicit --string override. `null`/int/float/bool remain allowed, because
    those are unambiguous deliberate scalars (e.g. disabling a dict-valued knob
    with `null`) and no garbage-prefixed payload can parse into one — a corrupted
    payload always lands as `str`, which is precisely the vector.

    REFUSE rather than degrade-and-log, which is the opposite of this codebase's
    usual posture for operator-supplied config (rb-5242). That entry's reasoning
    is a boot-guard misfire family (rb-2917/4776/2857) where refusing converts
    "degraded but serving" into "dead, unrecoverable without a redeploy". Neither
    property holds here: this is a one-shot CLI/endpoint write, so a refusal costs
    the caller a retry, and degrade-and-log IS the current behavior — it is what
    destroys the data. rb-5242's own carve-out ("reserve refuse for values whose
    absence makes the subsystem actively unsafe") covers whole-key destruction.
    What IS taken from rb-5242: name the knob in the message.
    """
    if string_flag:
        return
    if isinstance(prev, (list, dict)) and isinstance(value, str):
        shape = "{} of {} item(s)".format(type(prev).__name__, len(prev))
        raise _MetaYamlError(
            400, "type_destruction",
            "refusing to replace '{}' ({}) with a {}-char plain string — this "
            "would destroy the whole key. The value did not parse as JSON "
            "(a JSON payload must start with '[' or '{{'; got {!r}). Common "
            "cause: a stray line of stdout prepended to a computed payload. "
            "Fix the payload, or pass --string if replacing the structure with "
            "a literal string is genuinely intended. (g-115-3462)".format(
                dotpath, shape, len(value), value[:40]))


def _same_list_element(current, expected) -> bool:
    """Is `current` the list element a caller says it appended?

    A dict record that carries an `id` is matched BY that id: the usage counters on a
    heuristic (times_applied, last_applied) move between an append and the rollback of
    that append, so full equality would refuse exactly the removals this exists to make.
    Everything else (scalars, lists, id-less dicts) must be equal.
    """
    if (isinstance(current, dict) and isinstance(expected, dict)
            and expected.get("id") is not None):
        return current.get("id") == expected.get("id")
    return current == expected


def _pop_list_tail(parent, key, dotpath, expect):
    """Remove and return the LAST element of a list, if it is still the one expected.

    The undo half of an append (g-115-11564). meta-set appends when the final index
    equals the list length, and the backpressure monitor for that change records
    old_value null, so the applier has no prior VALUE to restore; the only faithful
    revert is to take the element back out. It is deliberately narrow:
      - only the TAIL: removing an interior element shifts every later index, and
        other monitors and owner-mandated keys address elements by index;
      - only if it is still what the caller appended: compare-and-remove, decided
        here inside the locked read-modify-write and not by the caller's earlier
        read, so a peer's newer append or an edit is never deleted on a stale belief.
    A refusal writes nothing: 409 for a moved or changed element, 400 when the path
    is not a list element at all.
    """
    if not isinstance(parent, list) or not isinstance(key, int):
        raise _MetaYamlError(
            400, "remove_unsupported",
            "'{}' is not a list element; remove only undoes an append".format(dotpath))
    if key != len(parent) - 1:
        raise _MetaYamlError(
            409, "remove_not_tail",
            "'{}' is not the last element (list len {}); nothing was removed".format(
                dotpath, len(parent)))
    if not _same_list_element(parent[key], expect):
        raise _MetaYamlError(
            409, "remove_expect_mismatch",
            "the element at '{}' is no longer the one expected; nothing was "
            "removed".format(dotpath))
    return parent.pop(key)


def _refuse_duplicate_id(arr, item, dotpath):
    """Raise BEFORE any mutation when `item` carries an `id` that an element of `arr` holds.

    Same contract as refuse_duplicate_id in core/scripts/meta-yaml.py (guard-2159): an
    id-keyed list has no allocator, and a colliding append used to land silently.
    Items without an `id`, or with a null one, are not checked.
    """
    if not isinstance(item, dict) or item.get("id") is None:
        return
    for i, el in enumerate(arr):
        if isinstance(el, dict) and el.get("id") == item["id"]:
            raise _MetaYamlError(400, "duplicate_id",
                                 "'{}' already holds id {!r} at index {}; nothing written. "
                                 "Take max over every id in the list + 1 (guard-2159)."
                                 .format(dotpath, item["id"], i))


def _refuse_id_overwrite(prev, value, dotpath):
    """Raise BEFORE any mutation when a positional set would replace a list record that
    carries one id with a record that carries another.

    Same contract as refuse_id_overwrite in core/scripts/meta-yaml.py (guard-4739): a
    gaps[<len>] whose <len> is stale lands on another record. A declared repair, which
    must say what it repairs, may restore a record that a stale write replaced.
    """
    if not (isinstance(prev, dict) and isinstance(value, dict)):
        return
    old_id, new_id = prev.get("id"), value.get("id")
    if old_id is None or new_id is None or old_id == new_id:
        return
    raise _MetaYamlError(400, "id_mismatch",
                         "'{}' holds id {!r}; a value with id {!r} would replace it. "
                         "Nothing written. To add a record, write at the list's true "
                         "length (guard-4739); to restore a record a stale write "
                         "replaced, pass --repair with a --reason."
                         .format(dotpath, old_id, new_id))


def _load_bounds(ctx) -> Dict[str, Any]:
    meta_config = ctx.paths.project_root / "core" / "config" / "meta.yaml"
    if not meta_config.exists():
        return {}
    with open(meta_config, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)
    return (config or {}).get("strategy_schemas", {})


def _validate_weight_bounds(file_rel, dotpath, value, bounds):
    """Clamp goal_selection weights / evolution trigger_sensitivity (stderr-only
    notice in CLI -> daemon silently clamps; the clamped value is what's stored)."""
    if "goal-selection-strategy" in file_rel and dotpath.startswith("weights."):
        wb = bounds.get("goal_selection", {}).get("weight_bounds", {})
        lo, hi = wb.get("min", 0.0), wb.get("max", 3.0)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return max(lo, min(hi, float(value)))
    if "evolution-strategy" in file_rel and "trigger_sensitivity" in dotpath:
        tb = bounds.get("evolution", {}).get("trigger_sensitivity_bounds", {})
        lo, hi = tb.get("min", 0.1), tb.get("max", 5.0)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return max(lo, min(hi, float(value)))
    return value


def _next_meta_change_id(ctx) -> str:
    log_path = ctx.paths.meta / "meta-log.jsonl"
    # own-cloud read-path fix 2026-07-02: materialize an S3-only file on a fresh
    # box before the local read; no-op on LocalBackend and for out-of-root /
    # git-shipped paths (keystone in owncloud_backend._refresh).
    #
    # FAIL-OPEN since . This call used to be bare, and _refresh
    # bare-raises any non-404 ClientError — so an S3 throttle, outage, or expired
    # credential 500'd the entire meta-SET write path (this runs first inside
    # _append_log) and LOST the record. Present since 2026-07-02; the sibling
    # log_record endpoint was given this shape in .
    #
    # What degrading costs, stated honestly: the id below is computed from
    # whatever the local mirror holds, so a stale read can allocate an mc-NNN
    # that S3 already contains. A duplicate id in an append-only audit log is
    # recoverable; a dropped record is not.
    from storage_backend import ensure_local_before_append
    ensure_local_before_append(log_path, op="ensure_local(meta-log id-scan)")
    max_num = 0
    if log_path.exists():
        with open(log_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                    # A pretty-printed record appended to this JSONL (guard-2179) leaves
                    # physical lines that parse as bare JSON scalars (an array's last
                    # element): not log rows, so skip them. The unguarded .get() 500'd
                    # every set AFTER its write had landed (2026-11-06, rb-9779 class).
                    mc_id = rec.get("meta_change_id", "") if isinstance(rec, dict) else ""
                    if isinstance(mc_id, str) and mc_id.startswith("mc-"):
                        max_num = max(max_num, int(mc_id[3:]))
                except (json.JSONDecodeError, ValueError):
                    pass
    return "mc-{:03d}".format(max_num + 1)


def _append_log(ctx, file_rel, dotpath, old_value, new_value, reason="",
                extra=None) -> str:
    log_path = ctx.paths.meta / "meta-log.jsonl"
    mc_id = _next_meta_change_id(ctx)
    record = {
        "date": _now(), "meta_change_id": mc_id, "strategy_file": file_rel,
        "field": dotpath, "old_value": old_value, "new_value": new_value, "reason": reason,
    }
    if extra:
        record.update(extra)  # a typed marker on a non-default write ()
    assert_not_cruft(log_path.parent, "mkdir (meta_yaml append_log)")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    return mc_id


def _create_backpressure_monitor(ctx, mc_id, file_rel, dotpath, old_value, new_value):
    """Lifted from meta-yaml.py (lightweight inline version; non-fatal)."""
    try:
        bp_path = ctx.paths.meta / "backpressure.yaml"
        vel_path = ctx.paths.meta / "improvement-velocity.yaml"
        baseline = 0.0
        if vel_path.exists():
            vel = _read_yaml(vel_path)
            entries = vel.get("entries", [])
            if entries:
                recent = entries[-min(10, len(entries)):]
                baseline = sum(e.get("learning_value", 0) for e in recent) / len(recent)
        config = _load_bounds(ctx).get("backpressure", {})
        max_monitors = config.get("max_active_monitors", 5)

        # Fence-only writer: backpressure.yaml has NO backend merge handler, so
        # the fenced write IS the whole defense and a stale fence is a permanent
        # wedge with no recovery (; the meta-YAML class distinction
        # -b's aspirations-scoped conclusion does not extend to).
        # Same locked_rmw + force_fresh cycle as set_field/append_item. The read
        # MUST stay inside the cycle — hoisting it re-opens the unlocked-RMW
        # lost-update window (pinned by test_read_and_write_both_happen_inside_the_lock).
        # The velocity/baseline read above is read-only and correctly stays out.
        def _cycle():
            bp = _read_yaml(bp_path, force_fresh=True)
            if "version" not in bp:
                bp = {"version": 1, "active_monitors": [], "rollback_history": []}
            monitors = bp.get("active_monitors", [])
            if len(monitors) >= max_monitors:
                monitors.pop(0)
            monitors.append({
                "meta_change_id": mc_id, "strategy_file": file_rel, "field": dotpath,
                "old_value": old_value, "new_value": new_value,
                "baseline_imp_k": round(baseline, 4), "goals_since_change": 0,
                "imp_k_samples": [], "consecutive_below_baseline": 0,
                "consecutive_above_baseline": 0, "status": "monitoring", "created": _now(),
            })
            bp["active_monitors"] = monitors
            _persist_unlocked(ctx, bp_path, bp)

        file_locks.locked_rmw(bp_path, _cycle)
    except Exception:  # noqa: BLE001 — non-fatal, matches CLI broad catch (stderr-only)
        pass


def _trigger_generation_transition(ctx):
    """Lifted from meta-yaml.py (inline lightweight version; non-fatal)."""
    try:
        gen_path = ctx.paths.meta / "strategy-generations.yaml"
        snapshot = {}
        strategy_files = [
            "goal-selection-strategy.yaml", "reflection-strategy.yaml",
            "evolution-strategy.yaml", "aspiration-generation-strategy.yaml",
            "encoding-strategy.yaml", "skill-quality-strategy.yaml",
        ]
        for sf in strategy_files:
            sf_path = ctx.paths.meta / sf
            if sf_path.exists():
                sf_data = _read_yaml(sf_path)
                prefix = sf.replace(".yaml", "").replace("-", "_")
                if isinstance(sf_data, dict):
                    for k, v in sf_data.items():
                        if isinstance(v, (int, float, str, bool, type(None))):
                            snapshot["{}.{}".format(prefix, k)] = v
                        elif isinstance(v, dict):
                            for k2, v2 in v.items():
                                if isinstance(v2, (int, float, str, bool, type(None))):
                                    snapshot["{}.{}.{}".format(prefix, k, k2)] = v2
        # Fence-only writer, same class and same cure as _create_backpressure_monitor
        # above (). The snapshot build hoisted above is READ-ONLY over six
        # OTHER files and is independent of `gen`, so it correctly stays outside the
        # cycle — only the strategy-generations.yaml read-modify-write belongs inside.
        # The "not initialised" check moved in with the read it depends on: deciding
        # from a pre-cycle read would race the very peer write this fix guards against.
        def _cycle():
            gen = _read_yaml(gen_path, force_fresh=True)
            if "version" not in gen:
                return  # not initialised — no write, cycle is a no-op
            generations = gen.get("generations", [])
            if generations and generations[-1].get("ended") is None:
                generations[-1]["ended"] = _now()
            new_num = gen.get("current_generation", 0) + 1
            generations.append({
                "generation": new_num, "started": _now(), "ended": None,
                "goals_completed": 0, "parameter_snapshot": snapshot,
                "metrics": {"avg_learning_value": 0.0, "total_learning_value": 0.0},
                "best_score": 0.0, "worst_score": 1.0,
            })
            gen["generations"] = generations
            gen["current_generation"] = new_num
            _persist_unlocked(ctx, gen_path, gen)

        file_locks.locked_rmw(gen_path, _cycle)
    except Exception:  # noqa: BLE001 — non-fatal, matches CLI broad catch
        pass


def _truthy(v) -> bool:
    return v is not None and str(v).lower() not in ("", "0", "false", "no")


# ---------------------------------------------------------------------------
# GET /v1/meta/yaml/read
# ---------------------------------------------------------------------------

def read(ctx) -> "Response":  # type: ignore[name-defined]
    from ..server import Response
    file_rel = ctx.query.get("file")
    if not file_rel:
        return Response.error(400, "missing_param", "file is required")
    field = ctx.query.get("field")
    as_json = _truthy(ctx.query.get("json"))
    try:
        path = _resolve_path(ctx, file_rel)
        data = _read_yaml(path)
        if field:
            parent, key = _navigate(data, field)
            try:
                value = parent[key]
            except (KeyError, IndexError, TypeError):
                return Response.error(404, "field_not_found",
                                      "Field '{}' not found".format(field))
            if as_json:
                body = json.dumps(value, ensure_ascii=False, default=str) + "\n"
                ct = "application/json"
            elif isinstance(value, (dict, list)):
                body = yaml.dump(value, default_flow_style=False,
                                 allow_unicode=True, sort_keys=False)
                ct = "text/plain"
            else:
                body = str(value) + "\n"
                ct = "text/plain"
        else:
            if as_json:
                body = json.dumps(data, ensure_ascii=False, default=str) + "\n"
                ct = "application/json"
            else:
                body = yaml.dump(data, default_flow_style=False,
                                 allow_unicode=True, sort_keys=False)
                ct = "text/plain"
    except _MetaYamlError as e:
        return Response.error(e.status, e.code, e.detail)
    return Response.text(body, content_type=ct)


# ---------------------------------------------------------------------------
# POST /v1/meta/yaml/set
# ---------------------------------------------------------------------------

def set_field(ctx) -> "Response":  # type: ignore[name-defined]
    from ..server import Response
    try:
        body = json.loads(ctx.body.decode("utf-8")) if ctx.body else {}
    except (ValueError, AttributeError):
        return Response.error(400, "invalid_body", "request body must be JSON")
    if not isinstance(body, dict):
        return Response.error(400, "invalid_body", "request body must be a JSON object")
    file_rel = body.get("file")
    dotpath = body.get("dotpath")
    # key_path: the same place named by literal keys, for a key that itself holds a dot.
    key_path = body.get("key_path")
    if key_path is not None:
        if dotpath is not None or not (isinstance(key_path, list) and key_path and all(
                isinstance(k, str) and k for k in key_path)):
            return Response.error(400, "bad_key_path", "key_path is a non-empty list of "
                                  "non-empty strings, sent instead of dotpath")
        dotpath = ".".join(key_path)  # the name in the log
    if not file_rel or dotpath is None:
        return Response.error(400, "missing_param", "file and dotpath are required")
    # remove: undo an APPEND (). It carries no value, and it must name the
    # element it expects to take out (compare-and-remove, see _pop_list_tail).
    remove = bool(body.get("remove"))
    if remove:
        if "expect" not in body:
            return Response.error(400, "missing_param", "expect is required with remove")
    elif "value" not in body:
        return Response.error(400, "missing_param", "value is required")
    string_flag = bool(body.get("string"))
    reason = body.get("reason") or ""
    # repair: the caller declares this write a REPAIR of a corrupt value, so no backpressure
    # monitor is registered for it (). That monitor's rollback target is the prior
    # state, which here IS the corruption, and the next regression dip would re-apply it.
    # Declared, never inferred, so it has to say what it repairs.
    repair = bool(body.get("repair"))
    if repair and not str(reason).strip():
        return Response.error(400, "missing_param", "reason is required with repair")

    try:
        path = _resolve_path(ctx, file_rel)
        if key_path is None:
            _refuse_dotted_override(ctx, path, dotpath)
        if remove:
            value = None
        else:
            value = _coerce_set_value(body["value"], string_flag)
            value = _validate_weight_bounds(file_rel, dotpath, value, _load_bounds(ctx))
        assert_not_cruft(path.parent, "mkdir (meta_yaml)")
        path.parent.mkdir(parents=True, exist_ok=True)

        # Read-modify-write INSIDE one locked_rmw cycle. Previously the read sat
        # OUTSIDE the lock and the write used a bare `locked()` with no retry:
        # on own-cloud that fenced every PUT against a possibly-stale mirror etag
        # and had no way to recover, so a peer's write from another box wedged
        # this object permanently (5/5 failures on a demonstrably static remote,
        #  skill-gaps.yaml). force_fresh re-fences per attempt (rb-2639)
        # and locked_rmw retries, converting a permanent wedge into a self-heal.
        # It also closes the unlocked-RMW lost-update window (guard-480).
        def _cycle():
            data = _read_yaml(path, force_fresh=True)
            parent, key = (_walk_key_path(data, key_path) if key_path is not None
                           else _navigate(data, dotpath))
            if remove:
                prev = _pop_list_tail(parent, key, dotpath, body["expect"])
                _persist_unlocked(ctx, path, data)
                return prev
            try:
                prev = parent[key]
            except (KeyError, IndexError, TypeError):
                prev = None
            # Raise BEFORE any mutation: _persist_unlocked is below, so the file
            # is left untouched and the caller gets a 400 ().
            _assert_type_preserved(prev, value, string_flag, dotpath)
            if isinstance(parent, list) and isinstance(key, int) and key == len(parent):
                _refuse_duplicate_id(parent, value, dotpath)
                parent.append(value)
            else:
                if isinstance(parent, list) and not repair:
                    _refuse_id_overwrite(prev, value, dotpath)
                parent[key] = value
            _persist_unlocked(ctx, path, data)
            return prev

        old_value = file_locks.locked_rmw(path, _cycle)
    except _MetaYamlError as e:
        return Response.error(e.status, e.code, e.detail)

    log_extra = {}
    if remove:
        log_extra["op"] = "remove"
    if repair:
        log_extra["repair"] = True
    mc_id = _append_log(ctx, file_rel, dotpath, old_value, value, reason,
                        extra=log_extra or None)

    is_strategy_file = any(s in file_rel for s in [
        "goal-selection-strategy", "reflection-strategy", "evolution-strategy",
        "aspiration-generation-strategy", "encoding-strategy", "skill-quality-strategy",
    ])
    is_rollback = "BACKPRESSURE ROLLBACK" in reason
    # A removal is only ever an undo, so it registers no monitor and opens no generation.
    if is_strategy_file and not is_rollback and not remove:
        if not repair:
            _create_backpressure_monitor(ctx, mc_id, file_rel, dotpath, old_value, value)
        _trigger_generation_transition(ctx)

    return Response.text(
        json.dumps({"status": "removed" if remove else "set", "meta_change_id": mc_id}) + "\n",
        content_type="application/json")


# ---------------------------------------------------------------------------
# POST /v1/meta/yaml/append   {file,dotpath,item}
# ---------------------------------------------------------------------------

def append_item(ctx) -> "Response":  # type: ignore[name-defined]
    from ..server import Response
    try:
        body = json.loads(ctx.body.decode("utf-8")) if ctx.body else {}
    except (ValueError, AttributeError):
        return Response.error(400, "invalid_body", "request body must be JSON")
    if not isinstance(body, dict):
        return Response.error(400, "invalid_body", "request body must be a JSON object")
    file_rel = body.get("file")
    dotpath = body.get("dotpath")
    if not file_rel or dotpath is None:
        return Response.error(400, "missing_param", "file and dotpath are required")
    if "item" not in body:
        return Response.error(400, "missing_param", "item is required")
    item = body["item"]

    try:
        path = _resolve_path(ctx, file_rel)
        assert_not_cruft(path.parent, "mkdir (meta_yaml)")
        path.parent.mkdir(parents=True, exist_ok=True)

        # Same locked_rmw + force_fresh cycle as set_field above — an append is
        # the RMW shape most exposed to the stale-fence wedge, since every agent
        # appends to the same shared meta lists (skill-gaps encounter_log).
        def _cycle():
            data = _read_yaml(path, force_fresh=True)
            parent, key = _navigate(data, dotpath)
            arr = parent.get(key) if isinstance(parent, dict) else parent[key]
            if arr is None:
                parent[key] = []
                arr = parent[key]
            if not isinstance(arr, list):
                raise _MetaYamlError(400, "not_a_list",
                                     "Field '{}' is {}, not a list".format(
                                         dotpath, type(arr).__name__))
            _refuse_duplicate_id(arr, item, dotpath)
            arr.append(item)
            _persist_unlocked(ctx, path, data)

        file_locks.locked_rmw(path, _cycle)
    except _MetaYamlError as e:
        return Response.error(e.status, e.code, e.detail)
    return Response.text(
        json.dumps({"status": "appended", "field": dotpath}) + "\n",
        content_type="application/json")


# ---------------------------------------------------------------------------
# POST /v1/meta/yaml/log   (raw JSON body == the record, appended verbatim)
# ---------------------------------------------------------------------------

def log_record(ctx) -> "Response":  # type: ignore[name-defined]
    from ..server import Response
    try:
        raw = ctx.body.decode("utf-8").strip() if ctx.body else ""
    except AttributeError:
        return Response.error(400, "invalid_body", "request body must be text")
    if not raw:
        return Response.error(400, "missing_body", "expected a JSON record in the body")
    try:
        json.loads(raw)  # validate only — appended verbatim like the CLI's stdin
    except (ValueError, json.JSONDecodeError) as e:
        return Response.error(400, "invalid_json", "body is not valid JSON: {}".format(e))
    log_path = ctx.paths.meta / "meta-log.jsonl"
    assert_not_cruft(log_path.parent, "mkdir (meta_yaml log endpoint)")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    # Materialize an S3-only file locally before the append, so the record
    # extends the authoritative content instead of a stale/absent mirror.
    # The sibling _append_log path gets this for free via _next_meta_change_id;
    # this endpoint had no equivalent ().
    #
    # FAIL-OPEN, deliberately. _refresh() bare-`raise`s any non-404 ClientError,
    # so an S3 throttle, outage, or expired credential would turn this endpoint
    # into a 500 and LOSE the record — strictly worse than the pre-fix behavior,
    # which always landed the append locally and let the sync sweep carry it up.
    # An audit log must not become less durable than it was. Degrade to the local
    # append and SAY SO in the confirmation, so a caller can still tell that the
    # offset is measured against a possibly-stale mirror.
    stale_base = None
    try:
        from storage_backend import get_backend
        get_backend().ensure_local(log_path)
    except Exception as e:  # noqa: BLE001 — durability beats precision here
        stale_base = "{}: {}".format(type(e).__name__, e)[:200]
    payload = raw + "\n"
    nbytes = len(payload.encode("utf-8"))
    # newline="\n" pins the byte count. In text mode with newline=None, Python
    # translates "\n" to os.linesep on write, so on a box where os.linesep is
    # "\r\n" the file grows by one MORE byte than nbytes counts — making both
    # `bytes` and `offset` wrong by one per record (their SUM still matches the
    # file size, which is exactly why the error hides). Measured, not assumed.
    with open(log_path, "a", encoding="utf-8", newline="\n") as f:
        f.write(payload)
        f.flush()
        end = f.tell()
    # The confirmation the meta-strategies.md contract promises. `path` and
    # `offset` are what make a dropped or misrouted append self-detecting: a
    # daemon bound to a different meta root reports a path the caller does not
    # expect, and a non-advancing offset means the record did not extend the
    # store ().
    body = {"status": "logged", "path": str(log_path),
            "offset": end - nbytes, "bytes": nbytes}
    if stale_base is not None:
        body["stale_base"] = stale_base
    return Response.text(
        json.dumps(body) + "\n", content_type="application/json")


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------

def register(routes) -> None:
    routes[("GET", "/v1/meta/yaml/read")] = read
    routes[("POST", "/v1/meta/yaml/set")] = set_field
    routes[("POST", "/v1/meta/yaml/append")] = append_item
    routes[("POST", "/v1/meta/yaml/log")] = log_record
