"""Fresh-eyes signal scores as training data (item 556).

/fresh-eyes-review and /fresh-eyes-program Phase 5.5 read the briefing staged in Phase 4 and give
self-assess-and-decide.sh five or six signal scores; the helper turns them into act_now, act_later or
no_change. The scores are the model's judgment, and no store kept them beside the briefing they were read
from: the journal and the board keep the decision word, and the briefing is drained at Phase 8 and purged
with temp/ after 30 days. log() appends one row per targeted helper call to
agents/<agent>/fresh-eyes-signal-features.jsonl. Nothing reads it yet.

The row: the documented scores as given (other keys by name only), what the helper derived from them, the
decision and program.verdict, and the briefing: the newest file in <agent>/temp/ matching the review's
`report_glob` (core/config/aspirations.yaml) written within BRIEFING_HOURS. Its prose is kept, with:
  - the target's body (self.md or program.md, which stage --compose copies whole inside a code fence)
    replaced by `[<target>.md body, sha <16 hex>]`: the file is in git, so the sha recovers it;
  - each paragraph naming a peer deployment's agent (`<name>@<env-id>`, env not this deployment's)
    replaced by `[peer text withheld, sha <16 hex>, <n> chars]`, as board_triage.py keeps a peer's post;
  - each mail address replaced by `[mail address]`, counted in `mail_shaped` (guard-4061: the owner's
    address must not reach git);
  - the whole prose checked for a key-shaped token or a 41-character hex run, plus EXTRA_KEY_SHAPES
    (withheld by name), then cut to PROSE_CHARS with `prose_clipped`.
The kept scores get the same two checks on every string in them, a nested object's key included: a key shape
withholds `signals` by name, and an address is replaced (uncounted). Each string is searched as itself, never as
JSON text, where a line break before a token reads as a letter n; and a key is ASCII, so a non-ASCII character
next to one is a word boundary. The names in `unknown_keys` get them too: a key shape withholds the list by name.
No briefing, or an unreadable one, is `briefing: null` with `briefing_why`, never an empty prose.

The key is (review type, target, briefing sha, envelope sha, inputs sha): a rerun on unchanged inputs writes
nothing, and a verdict after the envelope, the briefing, the target's age or the risk list changed is a new
row. `seq` counts the rows already logged for the same briefing, so 0 is the review's own call and a sweep's
probes (guard-3295) read 1, 2, ...

Fail-open, as _judgment_log's rules are: log() never raises and never changes what the helper printed or its
exit code. A member's home writes no row, and nothing is written under pytest unless GATE_LOG_ALLOW_PYTEST is
set.
"""
import fnmatch
import hashlib
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

FEATURES_NAME = "fresh-eyes-signal-features.jsonl"
VERSION = "v1-2026-12-26"
PROSE_CHARS = 8000
BRIEFING_HOURS = 6
# The keys the two skills' Phase 5.5 envelopes document (self-assess-and-decide.sh STDIN).
SIGNAL_KEYS = ("portfolio_drift_score", "self_evolution_signals_count", "confirming_signal_fraction",
               "confirming_signal_count", "self_last_updated_days", "partner_alignment_score",
               "explicit_user_directive", "signal_actionable_score")
# review type -> the aspirations.yaml block whose report_glob names its staged briefing.
BLOCKS = {"fresh-eyes-review": "fresh_eyes_review", "fresh-eyes-program": "fresh_eyes_program"}
# stage --compose's header and fence (fresh-eyes-finish.py COMPOSE and compose()): the fence is one backtick
# longer than any run in the copied text, so its first repeat at a line start closes it.
COMPOSED = re.compile(r"^(?:Current Self|Current Program, world/program\.md) \([^\n]*\):\r?\n\r?\n"
                      r"(?P<fence>`{3,})markdown\r?\n(?P<body>.*?\n)(?P=fence)(?!`)", re.M | re.S)
# Shapes groom_kit.KEY_SHAPES does not hold, checked on the prose and the kept scores: an AWS session key id, a
# Stripe secret or restricted key, and a JWT.
EXTRA_KEY_SHAPES = (re.compile(r"\bASIA[0-9A-Z]{16}\b"), re.compile(r"\b[rs]k_(?:live|test)_[A-Za-z0-9]{10,}"),
                    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"))
# A mail address: a dotted domain, so a `<name>@<env-id>` agent name or a record id never matches.
MAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
# `<name>@<env-id>`: a registry env id holds a hyphen. A name whose part after a hyphen starts with a digit is
# a record id (guard-2082@..., rb-774@..., @...), not an agent.
PEER_TOKEN = re.compile(r"(?<![\w@.-])[a-z][a-z0-9_]*(?:-[a-z][a-z0-9_]*)*"
                        r"@(?P<env>[a-z0-9][a-z0-9-]*-[a-z0-9-]*[a-z0-9])(?![\w-]|\.\w)")
PARAGRAPH = re.compile(r"(\r?\n[ \t]*\r?\n)")


def sha16(text):
    data = text if isinstance(text, bytes) else str(text).encode("utf-8", "surrogatepass")
    return hashlib.sha256(data).hexdigest()[:16]


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, default=str)


def find_briefing(agent_root, review_type, config_path, now=None):
    """(path, why): the newest staged briefing for this review type written within BRIEFING_HOURS."""
    block = BLOCKS.get(review_type)
    if block is None:
        return None, "no report_glob for review type %r" % review_type
    try:
        import yaml
        cfg = yaml.safe_load(Path(config_path).read_text(encoding="utf-8")) or {}
        glob = (cfg.get(block) or {}).get("report_glob")
    except Exception as exc:  # noqa: BLE001 - said in briefing_why, never a briefing claim
        return None, "aspirations.yaml unreadable (%s)" % type(exc).__name__
    if not glob:
        return None, "aspirations.yaml block %s has no report_glob" % block
    temp = Path(agent_root) / "temp"
    since = (now if now is not None else time.time()) - BRIEFING_HOURS * 3600
    try:
        found = [(p.stat().st_mtime, p) for p in temp.iterdir()
                 if fnmatch.fnmatchcase(p.name, glob) and p.is_file()]
    except OSError as exc:
        return None, "temp/ unreadable (%s)" % (exc.strerror or type(exc).__name__)
    found = [(m, p) for m, p in found if m >= since]
    if not found:
        return None, "no temp/%s written in the last %d hours" % (glob, BRIEFING_HOURS)
    return max(found)[1], None


def strings(value):
    """Every string in value, through lists and dicts, each dict key included."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from strings(k)
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)


def key_shaped(value):
    """True when a string in value holds a key shape (groom_kit's, or EXTRA_KEY_SHAPES) or a 41-character hex run,
    with ASCII word boundaries (see the module docstring)."""
    from groom_kit import HEX_RUN, KEY_SHAPES
    # Each pattern keeps its own flags (an ignore-case shape stays one); UNICODE comes off, as re refuses it with ASCII.
    shapes = [re.compile(p.pattern, (p.flags & ~re.UNICODE) | re.ASCII)
              for p in (HEX_RUN, *KEY_SHAPES, *EXTRA_KEY_SHAPES)]
    return any(p.search(t) for t in strings(value) for p in shapes)


def shape_mail(value):
    """value with each mail address in its text replaced by `[mail address]`, through lists and dicts, keys too."""
    if isinstance(value, str):
        return MAIL.sub("[mail address]", value)
    if isinstance(value, dict):
        return {shape_mail(k): shape_mail(v) for k, v in value.items()}
    if isinstance(value, list):
        return [shape_mail(v) for v in value]
    return value


def peer_env(env, local_env):
    """board_triage.is_peer_author's rule for a qualified name: another env id, or an unknown local one."""
    return not local_env or env != local_env


def withhold_peer_text(prose, local_env):
    """(prose, [{sha, chars}]): each paragraph naming a peer deployment's agent replaced by its sha and length."""
    parts = PARAGRAPH.split(prose)
    held = []
    for i in range(0, len(parts), 2):  # odd indexes are the blank-line separators
        block = parts[i]
        if any(peer_env(m.group("env"), local_env) for m in PEER_TOKEN.finditer(block)):
            held.append({"sha": sha16(block), "chars": len(block)})
            parts[i] = "[peer text withheld, sha %s, %d chars]" % (held[-1]["sha"], len(block))
    return "".join(parts), held


def briefing_card(path, target, target_text, local_env):
    """The briefing as the row keeps it, with the target's body and peer paragraphs replaced (see the module
    docstring). Raises on an unreadable file: the caller turns that into briefing_why."""
    raw = Path(path).read_bytes()
    prose = raw.decode("utf-8")
    label = "%s.md" % ("self" if target == "self" else "program")
    how = None

    def fenced(m):
        whole, at = m.group(0), m.start()
        return (whole[:m.start("body") - at] + "[%s body, sha %s]\n" % (label, sha16(m.group("body")))
                + whole[m.end("body") - at:])

    prose, n = COMPOSED.subn(fenced, prose)
    if n:
        how = "fenced"
    if target_text and target_text.strip() and target_text in prose:
        prose = prose.replace(target_text, "[%s body, sha %s]" % (label, sha16(target_text)))
        how = how or "verbatim"
    prose, peers = withhold_peer_text(prose, local_env)
    prose, mails = MAIL.subn("[mail address]", prose)
    return {"name": Path(path).name, "sha": sha16(raw), "bytes": len(raw), "target_body": how,
            "peer_withheld": peers, "mail_shaped": mails, "prose": prose}


def feature_row(signals, out, review_type, target, target_file, derived, agent_root, config_path,
                local_env, logged, now=None):
    """The row for one targeted helper call. `logged` is the rows already in the file (for seq)."""
    import _judgment_log as jl
    signals = signals if isinstance(signals, dict) else {}
    try:
        target_text = Path(target_file).read_bytes().decode("utf-8") if target_file else None
    except (OSError, UnicodeDecodeError):
        target_text = None
    card = None
    path, why = find_briefing(agent_root, review_type, config_path)
    if path is not None:
        try:
            card = briefing_card(path, target, target_text, local_env)
        except (OSError, UnicodeDecodeError) as exc:
            card, why = None, "%s unreadable (%s)" % (Path(path).name, type(exc).__name__)
    kept = jl.withhold({"signals": {k: signals[k] for k in SIGNAL_KEYS if k in signals},
                        "prose": None if card is None else card["prose"]}, ("signals", "prose"))
    for field in ("signals", "prose"):  # checked whole, before the cut
        v = kept[field]
        if v is not None and (key_shaped(v) if field == "signals" else any(p.search(v) for p in EXTRA_KEY_SHAPES)):
            kept[field] = None
            kept["withheld"] = sorted(set(kept.get("withheld", [])) | {field})
    if kept["signals"] is not None:  # a documented key holding text: its addresses go as in the prose
        kept["signals"] = shape_mail(kept["signals"])
    unknown = [str(k) for k in signals if k not in SIGNAL_KEYS]  # names only, with the scores' two checks
    if key_shaped(unknown):
        unknown = None
        kept["withheld"] = sorted(set(kept.get("withheld", [])) | {"unknown_keys"})
    program = out.get("program") if isinstance(out.get("program"), dict) else {}
    inputs = {"derived": derived, "decision": out.get("decision"), "program_verdict": program.get("verdict"),
              "target_sha": None if target_text is None else sha16(target_text)}
    row = {
        "ts": (now or datetime.now()).strftime("%Y-%m-%dT%H:%M:%S"),
        "agent": Path(agent_root).name if agent_root else None,
        "review_type": review_type, "target": target,
        "signals": kept["signals"],
        "unknown_keys": None if unknown is None else sorted(shape_mail(unknown)),
        "derived": derived, "decision": out.get("decision"), "program_verdict": program.get("verdict"),
        "target_sha": inputs["target_sha"],
        "briefing": None, "briefing_why": why,
        "envelope_sha": sha16(canonical(signals)), "inputs_sha": sha16(canonical(inputs)),
        "seq": None, "version": VERSION,
    }
    if card is not None:
        prose = kept["prose"]
        card["prose_clipped"] = prose is not None and len(prose) > PROSE_CHARS
        card["prose"] = jl.clip(prose, PROSE_CHARS)
        row["briefing"] = card
        row["seq"] = sum(1 for r in logged if isinstance(r.get("briefing"), dict)
                         and r.get("review_type") == review_type and r["briefing"].get("name") == card["name"])
    if kept.get("withheld"):
        row["withheld"] = kept["withheld"]
    return row


def row_key(r):
    b = r.get("briefing") if isinstance(r.get("briefing"), dict) else {}
    return (r.get("review_type"), r.get("target"), b.get("sha") or "none", r.get("envelope_sha"),
            r.get("inputs_sha"))


def log(signals, out, review_type, target, target_file, derived):
    """Append the call's row. Never raises: why nothing was logged, or None."""
    try:
        import _judgment_log as jl
        import body_manners
        if body_manners.body_present():
            return None  # a member's home: the rows never leave it, and the 30-day erase misses them
        import _paths
        path, why = jl.store(_paths.AGENT_DIR, FEATURES_NAME)
        if path is None:
            return why
        from groom_kit import read_jsonl
        logged, _malformed, _ = read_jsonl(path)  # a malformed file is refused by append, with its reason
        row = feature_row(signals, out, review_type, target, target_file, derived, _paths.AGENT_DIR,
                          _paths.CONFIG_DIR / "aspirations.yaml", getattr(_paths, "ENVIRONMENT_ID", None), logged)
        return jl.append(path, [row], row_key)
    except Exception as exc:  # noqa: BLE001 - fail-open: the decision the helper printed stands
        return "%s: %s" % (type(exc).__name__, str(exc)[:200])
