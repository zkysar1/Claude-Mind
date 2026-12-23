#!/usr/bin/env python3
"""The fresh-eyes rituals' staging path and closing steps, as one command each.

/fresh-eyes-review, /fresh-eyes-program and /fresh-eyes-tree each stage a
briefing in Phase 4 and, hundreds of lines later, close with fixed calls in a
fixed order. The archive step needed the Phase 4 timestamp typed again, and
the three copies had drifted (only the review read back its encoded nodes).

    fresh-eyes-finish.sh stage  --config-block <block> [--compose <prose file>]
    fresh-eyes-finish.sh finish --config-block <block> [--briefing <path>] --summary "<one line>"
    fresh-eyes-finish.sh --selftest

<block> names a block of core/config/aspirations.yaml (fresh_eyes_review,
fresh_eyes_program, fresh_eyes_tree). Its `wm_slot`, `artifact_tag` and
`report_glob` are the only source of the slot, the tag and the file name.

stage: creates agents/<agent>/temp/ and prints the briefing path to write,
<report_glob stem><YYYY-MM-DDTHH-MM-SS>.md, so the cadence gate's staged-briefing
and auto-reconcile checks find it. It writes no file.

stage --compose: the model's Phase 3 prose, written to a scratch file, holds one
marker line ({{SELF_BODY}} for the review, {{PROGRAM_BODY}} for the program
review). The script replaces that line with a dated header and the source file
(agents/<agent>/self.md or world/program.md) copied whole, byte for byte, inside
a code fence, so the model no longer retypes 50-60 KB of it. It writes through a
temp file and a rename, reads the result back, then prints the path: the cadence
gate counts a staged briefing as proof the ritual ran, so a briefing is never
left half written. Exit 2: the prose is missing, unreadable, sits where the gate
would count it, or holds the marker other than once on a line of its own; or the
block has no compose source. Exit 3: the source is missing or unreadable, self.md
is empty, or the write or read-back failed. Either way nothing is left at the
path. An empty program.md (init-world.sh seeds one) is staged with a line saying
so, exit 0: a new world's Program is the one most worth reviewing.

finish runs four steps in this order, each on its own `<step>: ...` line, and a
failed step never stops a later one:
  1. stamp    fresh-eyes-record-tick.sh <wm_slot>. LOAD-BEARING (g-240-60).
  2. readback encode-readback.sh: did the tree nodes this session encoded reach
              the store (g-115-8029)? rc 3 = drift, 4 or 2 = unverified.
  3. archive  move --briefing into temp/drained/ (g-115-1838). Refused when the
              path is not directly in this agent's temp/ or its name does not
              match report_glob. No --briefing (a pre-pass) skips it.
  4. post     <summary> to the general board tagged <artifact_tag>, the
              completion proof the cadence gate reads (g-115-6065). Drifted
              nodes are named in it. Best-effort: its failure never changes
              the exit code.
Exit 0 every step landed (a failed archive or post is reported on its line,
not in the code) · 1 the stamp failed · 3 the stamp landed and the read-back
found drift · 4 the stamp landed and the read-back was unverified · 2 usage.
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

REQUIRED_KEYS = ("wm_slot", "artifact_tag", "report_glob")
TIMEOUT_S = 900  # encode-readback sleeps --settle (60 s) per drifted node
# stage --compose: block -> (marker line, header label, source under agent or world dir)
COMPOSE = {
    "fresh_eyes_review": ("{{SELF_BODY}}", "Current Self", "agent", "self.md"),
    "fresh_eyes_program": ("{{PROGRAM_BODY}}", "Current Program, world/program.md",
                           "world", "program.md"),
}
FRONT_MATTER = re.compile(r"\A---\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)


def load_block(name: str, cfg_path: Path) -> dict:
    """The named ritual block, or ValueError naming what is missing."""
    import yaml
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    block = cfg.get(name)
    if not isinstance(block, dict):
        raise ValueError(f"no block {name!r} in {cfg_path.name}")
    missing = [k for k in REQUIRED_KEYS if not block.get(k)]
    if missing:
        raise ValueError(f"block {name!r} lacks {', '.join(missing)}")
    return block


def briefing_name(block: dict, now: datetime) -> str:
    glob = block["report_glob"]
    stem = glob[:min((i for i, c in enumerate(glob) if c in "*?["), default=len(glob))]
    name = f"{stem}{now.strftime('%Y-%m-%dT%H-%M-%S')}.md"
    if not fnmatch.fnmatch(name, glob):
        raise ValueError(f"{name} would not match report_glob {glob!r}")
    return name


def default_run(argv: list, stdin: str | None = None) -> tuple:
    """(rc, stdout, stderr); rc None when the call could not run."""
    try:
        r = subprocess.run(argv, input=stdin, capture_output=True, text=True,
                           timeout=TIMEOUT_S)
        return r.returncode, r.stdout, r.stderr
    except (OSError, subprocess.SubprocessError) as exc:
        return None, "", str(exc)


def _source_text(source: Path | None) -> tuple:
    """(text, None, is_empty) or (None, reason, None). A source that is not
    there or not UTF-8 is never quoted; is_empty: no text after front matter."""
    if source is None:
        return None, "not configured", None
    try:
        text = source.read_bytes().decode("utf-8")
    except OSError as exc:
        return None, exc.strerror or exc.__class__.__name__, None
    except UnicodeDecodeError:
        return None, "not UTF-8", None
    bare = text.lstrip("\ufeff")
    m = FRONT_MATTER.match(bare)
    return text, None, not bare[m.end() if m else 0:].strip()


def _header(label: str, text: str, source: Path, now: datetime, run) -> str:
    """The line above the copy: its age from front matter `last_updated` (for
    program.md without one, its last git commit) and its line count."""
    import yaml
    m = FRONT_MATTER.match(text.lstrip("\ufeff"))
    when, how = None, "front matter"
    try:
        meta = yaml.safe_load(m.group(1)) if m else None
        when = meta.get("last_updated") if isinstance(meta, dict) else None
    except (yaml.YAMLError, ValueError):  # ValueError: a date no calendar has (2026-02-30)
        pass
    if not when and source.name == "program.md":
        rc, out, _ = run(["git", "-C", str(source.parent), "log", "-1", "--format=%ad",
                          "--date=short", "--", source.name])
        when, how = (out.strip() if rc == 0 else None), "front matter or git log"
    try:
        day = datetime.strptime(str(when)[:10], "%Y-%m-%d").date()
        days = (now.date() - day).days
        age = f"last updated {days} day{'' if days == 1 else 's'} ago, {day.isoformat()}"
    except ValueError:
        age = f"no last-updated date in its {how}"
    lines = text.count("\n") + (0 if text.endswith("\n") else 1)
    return f"{label} ({age}; {lines} line{'' if lines == 1 else 's'}, copied whole by stage --compose):"


def compose(block_name: str, block: dict, prose: Path, source: Path | None,
            dest: Path, now: datetime, run=default_run) -> tuple:
    """Write the composed briefing to `dest`; return (exit code, error message)."""
    if block_name not in COMPOSE:
        return 2, f"stage: {block_name} has no --compose source"
    marker, label = COMPOSE[block_name][:2]
    try:
        if (prose.resolve().parent == dest.parent.resolve()
                and fnmatch.fnmatch(prose.name, block["report_glob"])):
            return 2, (f"stage: {prose} would count as a staged briefing; "
                       "write it under temp/scratch/ - nothing written")
        body = prose.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return 2, f"stage: prose {prose} unreadable ({exc.__class__.__name__}) - nothing written"
    lines = body.splitlines(True)
    hits = [i for i, ln in enumerate(lines) if marker in ln]
    if body.count(marker) != 1 or lines[hits[0]].strip() != marker:
        return 2, f"stage: {marker} must stand once, on a line of its own, in {prose} - nothing written"
    text, why, empty = _source_text(source)
    if text is not None and empty and block_name != "fresh_eyes_program":
        text, why = None, "empty"  # a missing Self is a fault; an empty Program is a new world
    if text is None:
        return 3, f"stage: {source} unreadable ({why}) - nothing written"
    i = hits[0]
    tail = lines[i][len(lines[i].rstrip("\r\n")):]
    if empty:  # init-world.sh seeds program.md empty: the review still runs
        quoted, text = (f"{label} (empty, 0 lines):\n\n"
                        f"world/program.md is empty: there is no Program text yet.{tail}"), ""
    else:
        fence = "`" * max(3, 1 + max((len(r) for r in re.findall(r"`+", text)), default=0))
        quoted = (f"{_header(label, text, source, now, run)}\n\n{fence}markdown\n{text}"
                  f"{'' if text.endswith(chr(10)) else chr(10)}{fence}{tail}")
    data = "".join(lines[:i] + [quoted] + lines[i + 1:]).encode("utf-8")
    if dest.exists():
        return 3, f"stage: {dest} already exists - nothing written"
    tmp = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
    placed = False
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if tmp.read_bytes() != data:
            return 3, f"stage: read-back of {tmp} differs - nothing written"
        os.replace(tmp, dest)
        placed = True
        back = dest.read_bytes()
        if back != data or text.encode("utf-8") not in back:
            raise OSError(f"read-back of {dest} differs")
    except OSError as exc:
        if placed:
            try:
                dest.unlink()
            except OSError:
                pass
        return 3, f"stage: write failed ({exc}) - nothing written"
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    return 0, ""


def _last_line(*texts: str) -> str:
    for text in texts:
        lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
        if lines:
            return lines[-1]
    return "no output"


def archive(briefing: str | None, block: dict, agent_dir: Path | None) -> str:
    if not briefing:
        return "archive: skipped (no --briefing)"
    if agent_dir is None:
        return "archive: refused (no agent bound)"
    temp = (agent_dir / "temp").resolve()
    path = Path(briefing)
    try:
        path = path.resolve()
    except OSError as exc:
        return f"archive: failed ({exc})"
    if path.parent != temp:
        return f"archive: refused ({briefing} is not directly in {temp})"
    if not fnmatch.fnmatch(path.name, block["report_glob"]):
        return f"archive: refused ({path.name} does not match {block['report_glob']})"
    if not path.is_file():
        return f"archive: missing {briefing}"
    dest = temp / "drained" / path.name
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            return f"archive: failed ({dest} already exists)"
        path.rename(dest)
    except OSError as exc:
        return f"archive: failed ({exc})"
    return f"archive: ok ({dest})"


def finish(block: dict, briefing: str | None, summary: str,
           agent_dir: Path | None, run=default_run, bash_cmd=None) -> tuple:
    """Run the four steps; return (exit code, report lines)."""
    if bash_cmd is None:
        from _runtime_bash import bash_cmd  # guard-580
    lines = []

    rc, out, err = run(bash_cmd(SCRIPTS / "fresh-eyes-record-tick.sh", block["wm_slot"]))
    stamped = rc == 0
    lines.append("stamp: ok" if stamped
                 else f"stamp: failed (rc={rc}: {_last_line(err, out)})")

    rc, out, err = run(bash_cmd(SCRIPTS / "encode-readback.sh"))
    drifted = [ln.split(None, 1)[1].strip() for ln in (out or "").splitlines()
               if ln.startswith("DRIFT ") and len(ln.split(None, 1)) == 2]
    if rc == 0:
        lines.append(f"readback: ok ({_last_line(out)})")
        readback = 0
    elif rc == 3:
        lines.append(f"readback: drift ({' '.join(drifted) or _last_line(out)})")
        readback = 3
    else:
        lines.append(f"readback: unverified (rc={rc}: {_last_line(err, out)})")
        readback = 4

    lines.append(archive(briefing, block, agent_dir))

    body = summary.strip()
    if readback == 3:
        body += " Drifted, not encoded: " + (" ".join(drifted) or "see encode-readback") + "."
    rc, out, err = run(bash_cmd(SCRIPTS / "board-post.sh", "--channel", "general",
                                "--type", "status", "--tags", block["artifact_tag"]),
                       body + "\n")
    lines.append(f"post: ok ({_last_line(out)})" if rc == 0
                 else f"post: failed (rc={rc}: {_last_line(err, out)})")

    code = 1 if not stamped else (readback if readback in (3, 4) else 0)
    return code, lines


def selftest() -> int:
    block = {"wm_slot": "last_fresh_eyes_review", "artifact_tag": "fresh-eyes-review",
             "report_glob": "fresh-eyes-[0-9]*.md"}
    now = datetime(2026, 12, 20, 9, 5, 7)
    assert briefing_name(block, now) == "fresh-eyes-2026-12-20T09-05-07.md"
    tree = dict(block, report_glob="fresh-eyes-tree-*.md")
    assert briefing_name(tree, now) == "fresh-eyes-tree-2026-12-20T09-05-07.md"

    def fake(rcs, calls):
        def run(argv, stdin=None):
            name = Path(argv[0]).name
            calls.append((name, list(argv[1:]), stdin))
            rc, out = rcs.get(name, (0, ""))
            return rc, out, "boom" if rc else ""
        return run

    def plain(script, *args):
        return [str(script), *args]

    with tempfile.TemporaryDirectory() as tmp:
        agent = Path(tmp)
        (agent / "temp").mkdir()
        brief = agent / "temp" / briefing_name(block, now)
        brief.write_text("b", encoding="utf-8")
        calls = []
        code, lines = finish(block, str(brief), "S.", agent,
                             fake({"fresh-eyes-record-tick.sh": (1, ""),
                                   "board-post.sh": (1, "")}, calls), plain)
        assert code == 1, (code, lines)
        assert [c[0] for c in calls] == ["fresh-eyes-record-tick.sh", "encode-readback.sh",
                                         "board-post.sh"], calls
        assert calls[0][1] == ["last_fresh_eyes_review"], calls
        assert lines[2].startswith("archive: ok"), lines
        assert (agent / "temp" / "drained" / brief.name).is_file()
        assert calls[2][1][-1] == "fresh-eyes-review" and calls[2][2] == "S.\n", calls
        calls = []
        code, lines = finish(block, None, "S.", agent,
                             fake({"encode-readback.sh": (3, "DRIFT           a/b.md\n"),
                                   "board-post.sh": (1, "")}, calls), plain)
        assert code == 3 and lines[2] == "archive: skipped (no --briefing)", (code, lines)
        assert calls[2][2] == "S. Drifted, not encoded: a/b.md.\n", calls
        code, _ = finish(block, None, "S.", agent, fake({"encode-readback.sh": (2, "")}, []),
                         plain)
        assert code == 4
        outside = Path(tmp) / brief.name
        outside.write_text("b", encoding="utf-8")
        _, lines = finish(block, str(outside), "S.", agent, fake({}, []), plain)
        assert lines[2].startswith("archive: refused") and outside.is_file(), lines
        self_md = agent / "self.md"
        self_md.write_bytes(b"---\nlast_updated: 2026-12-18\n---\n\n# Self\r\nI am ```x```.\n")
        prose = agent / "prose.md"
        prose.write_text("# R\n\n{{SELF_BODY}}\n\nend\n", encoding="utf-8")
        dest = agent / "temp" / "fresh-eyes-2026-12-20T09-05-08.md"
        assert compose("fresh_eyes_review", block, prose, self_md, dest, now, fake({}, [])) \
            == (0, ""), "compose"
        out = dest.read_bytes()
        assert self_md.read_bytes() in out and b"last updated 2 days ago" in out, out
        assert b"\n````markdown\n" in out and out.endswith(b"````\n\nend\n"), out
        dest.unlink()
        assert compose("fresh_eyes_review", block, prose, agent / "gone.md", dest, now,
                       fake({}, []))[0] == 3 and not dest.exists()
    print("fresh-eyes-finish selftest: OK (7 cases)")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--selftest", action="store_true")
    sub = ap.add_subparsers(dest="cmd")
    for cmd, what in (("stage", "print the Phase 4 briefing path"),
                      ("finish", "stamp, read back, archive, post")):
        p = sub.add_parser(cmd, help=what)
        p.add_argument("--config-block", required=True)
        if cmd == "stage":
            p.add_argument("--compose", metavar="PROSE",
                           help="write the briefing: PROSE with its marker line "
                                "replaced by the whole self.md / program.md")
        if cmd == "finish":
            p.add_argument("--briefing")
            p.add_argument("--summary", required=True)
    args = ap.parse_args(argv)
    if args.selftest:
        return selftest()
    if not args.cmd:
        ap.print_usage(sys.stderr)
        return 2
    import _paths
    try:
        block = load_block(args.config_block, _paths.CONFIG_DIR / "aspirations.yaml")
    except (OSError, ValueError) as exc:
        print(f"fresh-eyes-finish: {exc}", file=sys.stderr)
        return 2
    agent_dir = _paths.AGENT_DIR
    if args.cmd == "stage":
        if agent_dir is None:
            print("fresh-eyes-finish: no agent bound (MIND_AGENT unset)", file=sys.stderr)
            return 2
        temp = agent_dir / "temp"
        temp.mkdir(parents=True, exist_ok=True)
        now = datetime.now()
        path = temp / briefing_name(block, now)
        if args.compose:
            kind, fname = COMPOSE.get(args.config_block, (None, None, None, None))[2:]
            root = {"agent": agent_dir, "world": _paths.WORLD_DIR}.get(kind)
            code, msg = compose(args.config_block, block, Path(args.compose),
                                root / fname if root else None, path, now)
            if code:
                print(msg, file=sys.stderr)
                return code
        try:
            path = path.relative_to(Path.cwd())
        except ValueError:
            pass
        print(path.as_posix())
        return 0
    if not args.summary.strip():
        print("fresh-eyes-finish: --summary is empty", file=sys.stderr)
        return 2
    code, lines = finish(block, args.briefing, args.summary, agent_dir)
    for line in lines:
        print(line)
    print(f"fresh-eyes-finish: exit {code}")
    return code


if __name__ == "__main__":
    sys.exit(main())
