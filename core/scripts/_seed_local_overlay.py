"""Deployment-local seed scrub overlay ().

WHY. The seed manifest ships to every destination. A scrub rule whose PATTERN names the
deployment's owner, workspace directory or mail domain is itself the leak it exists to
prevent, so those rules cannot live in the manifest. They live in a world-local overlay,
<world>/config/seed-local-scrub.yaml, which no plant carries (the world dir is outside the
repo). The manifest holds one placeholder transformation in the overlay's place:

    - id: LOCAL
      type: local_overlay
      overlay: seed-local-scrub        # <world>/config/<overlay>.yaml

Every reader of the transformation list expands it in place through expand_local_overlays(),
so rule ORDER, which some rules depend on, is the overlay's order. An unexpanded placeholder
is inert: _seed_transforms.select_rules_for_file ignores a type it does not know.

OVERLAY FILE (read through _world_config.load_world_config, the framework's overlay helper,
per core/config/conventions/domain-overlay-pattern.md):

    rules:        # global_regex rules, same schema as the manifest's transformations
      - {id: ..., type: global_regex, pattern: ..., replacement: ..., applies_to: [...]}
    sentinels:    # literal tokens a clean plant must not contain (seed-verify check 7)
      - ...

SAFE DEFAULT. An ABSENT overlay expands to nothing and says so on stderr. That is the right
state at a destination whose source is already scrubbed, and the wrong one on the origin
deployment, where the owner's literals would then pass through unscrubbed. A PRESENT overlay
that cannot be read or fails validation raises OverlayError: a half-applied scrub is worse
than a refused plant.

CLI (seed-path-self-reference-scan.sh reads the sentinels this way):
    py -3 core/scripts/_seed_local_overlay.py print-sentinels [--manifest <path>]
"""
from __future__ import annotations

import argparse
import copy
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

OVERLAY_TYPE = "local_overlay"
DEFAULT_MANIFEST = SCRIPT_DIR.parent / "config" / "seed-manifest.yaml"
_ABSENT = {"__absent__": True}
_warned: set = set()


class OverlayError(ValueError):
    """A present overlay that cannot be used. Never raised for an absent one."""


def _load(name: str):
    """(overlay dict, None) when present; (None, expected_path_or_None) when absent."""
    from _world_config import _resolve_world_dir, load_world_config  # noqa: PLC0415

    cfg = load_world_config(name, default=dict(_ABSENT))
    if not cfg.get("__absent__"):
        return cfg, None
    world = _resolve_world_dir()
    path = None if world is None else Path(world) / "config" / f"{name}.yaml"
    if path is not None and path.is_file():
        # load_world_config turns an unparseable or non-mapping file into its default.
        raise OverlayError(
            f"{path} exists but is not a readable YAML mapping (see the _world_config warning above)"
        )
    return None, path


def _warn_absent(name: str, path) -> None:
    if name in _warned:
        return
    _warned.add(name)
    where = path if path is not None else f"<world>/config/{name}.yaml (world directory unresolved)"
    print(
        f"[seed] local scrub overlay '{name}' not found at {where}: its rules are NOT applied. "
        "Expected at a destination whose source is already scrubbed; on the origin deployment it "
        "means the owner and workspace literals are not scrubbed (g-115-13016).",
        file=sys.stderr,
    )


def _validate_rules(name: str, rules, seen_ids: set) -> None:
    if not isinstance(rules, list):
        raise OverlayError(f"overlay '{name}': `rules` must be a list")
    for i, rule in enumerate(rules):
        if not isinstance(rule, dict):
            raise OverlayError(f"overlay '{name}': rules[{i}] is not a mapping")
        rid = rule.get("id")
        if not isinstance(rid, str) or not rid:
            raise OverlayError(f"overlay '{name}': rules[{i}] has no string `id`")
        if rule.get("type") != "global_regex":
            raise OverlayError(
                f"overlay '{name}': rule {rid} has type {rule.get('type')!r}; only global_regex may live in an overlay"
            )
        pattern = rule.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise OverlayError(f"overlay '{name}': rule {rid} has no `pattern`")
        try:
            re.compile(pattern)
        except re.error as e:
            raise OverlayError(f"overlay '{name}': rule {rid} pattern does not compile: {e}") from e
        if rid in seen_ids:
            raise OverlayError(f"overlay '{name}': rule id {rid} is already used by another transformation")
        seen_ids.add(rid)


def expand_local_overlays(transformations):
    """Return `transformations` with each local_overlay placeholder replaced, in place, by that overlay's rules."""
    items = list(transformations or [])
    seen = {r.get("id") for r in items if isinstance(r, dict) and r.get("type") != OVERLAY_TYPE and r.get("id")}
    out = []
    for rule in items:
        if not (isinstance(rule, dict) and rule.get("type") == OVERLAY_TYPE):
            out.append(rule)
            continue
        name = rule.get("overlay")
        if not isinstance(name, str) or not name:
            raise OverlayError("a local_overlay transformation needs an `overlay:` name")
        cfg, path = _load(name)
        if cfg is None:
            _warn_absent(name, path)
            continue
        rules = cfg.get("rules") or []
        _validate_rules(name, rules, seen)
        out.extend(copy.deepcopy(rules))
    return out


def sentinel_report(transformations):
    """One (overlay name, expected path or None, present, tokens) row per overlay the list names.

    Says nothing on stderr: a caller that must tell an ABSENT overlay from a present one that lists
    nothing (the confidentiality scan declares which in its summary) reads this instead of sentinels()."""
    rows = []
    for rule in transformations or []:
        if not (isinstance(rule, dict) and rule.get("type") == OVERLAY_TYPE):
            continue
        name = rule.get("overlay") or ""
        cfg, path = _load(name)
        if cfg is None:
            rows.append((name, path, False, []))
            continue
        tokens = []
        for tok in cfg.get("sentinels") or []:
            if not isinstance(tok, str) or not tok.strip():
                raise OverlayError(f"overlay '{name}': `sentinels` must hold non-empty strings, got {tok!r}")
            tokens.append(tok)
        rows.append((name, path, True, tokens))
    return rows


def sentinels(transformations):
    """Literal tokens declared by every overlay the list names; [] for an absent overlay."""
    tokens = []
    for name, path, present, toks in sentinel_report(transformations):
        if not present:
            _warn_absent(name, path)
        tokens.extend(toks)
    return tokens


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    ps = sub.add_parser("print-sentinels", help="one sentinel token per line")
    ps.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    args = ap.parse_args(argv)
    import yaml  # noqa: PLC0415

    manifest = yaml.safe_load(Path(args.manifest).read_text(encoding="utf-8")) or {}
    try:
        for tok in sentinels(manifest.get("transformations") or []):
            print(tok)
    except OverlayError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(newline="\n")  # CRLF would ride every inner line of a multi-line $(...) capture (, guard-5779)
    sys.exit(main())
