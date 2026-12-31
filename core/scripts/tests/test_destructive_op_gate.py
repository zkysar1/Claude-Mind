"""destructive_op_gate -- guard-939 (archive-before-delete) as a PreToolUse[Bash] check.

guard-939 was honor-system until this gate: a recursive delete of governed data needs an
independent, verified archive first. Every command below is the literal shape the hook
sees. Placeholders: @A@ agents root, @W@ WORLD_PATH, @M@ META_PATH, @P@ project root,
@T@ the parent of all three.

Two things are pinned on purpose. (1) The refusals AND the non-refusals: a gate that
refuses legitimate work is as broken as one that misses (guard-2680). (2) The parser
shapes that made the first build fail open on real commands -- a `$( ... awk '{...}')`
inside double quotes, a `bash script.sh <<EOF` body read as code, a malformed tail.
"""

import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "core" / "scripts"
GUARD = SCRIPTS / "bash-store-write-guard.py"

sys.path.insert(0, str(SCRIPTS))
import destructive_op_gate as dog  # noqa: E402

_spec = importlib.util.spec_from_file_location("bash_store_write_guard_dog", GUARD)
guard_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(guard_mod)


# ------------------------------------------------------------------ fixtures ----

@pytest.fixture
def tree(tmp_path):
    proj, world, meta = tmp_path / "proj", tmp_path / "world", tmp_path / "meta"
    agents = proj / "agents"
    files = {
        agents / "zeta" / "data" / "a.txt": "zeta record one " * 4,
        agents / "zeta" / "data" / "b.txt": "zeta record two " * 4,
        agents / "alpha" / "temp" / "t.txt": "scratch",
        agents / "alpha" / "sessions" / "SID1" / "scratch" / "x.txt": "x",
        agents / "alpha" / "sessions" / "SID1" / "working-memory.yaml": "wm: 1\n",
        agents / "alpha" / "sessions" / "SID1" / "notes" / "n.txt": "per-session scratch notes",
        world / "knowledge" / "n.md": "node text " * 5,
        world / "knowledge" / "__pycache__" / "n.pyc": "c",
        meta / "strategies" / "s.yaml": "s: 1\n" * 8,
    }
    for p, text in files.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    (agents / "alpha" / "local-paths.conf").write_text("WORLD_PATH=" + str(world) + "\nMETA_PATH=" + str(meta) + "\n")
    (world / "config").mkdir(exist_ok=True)
    (tmp_path / "home").mkdir()
    return types.SimpleNamespace(tmp=tmp_path, proj=proj, agents=agents, world=world, meta=meta)


def sub(tree, s):
    for token, value in (("@A@", tree.agents), ("@W@", tree.world), ("@M@", tree.meta),
                         ("@P@", tree.proj), ("@T@", tree.tmp)):
        s = s.replace(token, value.as_posix())  # str(WindowsPath) has backslashes, which the lexer unescapes
    return s


def mkctx(tree, registry=None, cwd=None, env=None):
    e = {"HOME": str(tree.tmp / "home")}
    e.update(env or {})
    return dog.Ctx(str(tree.proj), str(tree.agents), str(tree.world), str(tree.meta),
                   str(cwd or tree.proj), e, registry or {})


def ev(tree, command, **kw):
    return dog.evaluate(sub(tree, command), mkctx(tree, **kw))


def fail_opens(v):
    return [n for n in v.notes if n.startswith("fail_open")]


def archive_of(tree, target, name="arch", receipt=True, text=None):
    arch = tree.tmp / name
    shutil.copytree(target, arch, symlinks=True)
    if receipt:
        (arch / "RECEIPT.md").write_text(
            text if text is not None else "Archive of " + str(target) + " taken before deletion. Restore: cp -a back.\n")
    return arch


def tar_of(tree, target, name="tarbox", compress=False, receipt=True, arcname=None, skip=None):
    box = tree.tmp / name
    box.mkdir()
    path = box / ("t.tgz" if compress else "t.tar")
    with tarfile.open(path, "w:gz" if compress else "w") as tf:
        tf.add(target, arcname=arcname or target.name,
               filter=(lambda ti: None if skip and skip in ti.name else ti))
    if receipt:
        (box / "RECEIPT.md").write_text("Tar archive of " + str(target) + " taken before deletion. Restore: tar -xf.\n")
    return path


# ------------------------------------------------- the refusals and the passes ----

REFUSED = [
    "rm -rf @A@/zeta",
    "rm -rf @A@/zeta/",
    "rm -r @A@/zeta",
    "rm -R @A@/zeta",
    "rm -fr @A@/zeta",
    "rm --recursive --force @A@/zeta",
    "rm -rf -- @A@/zeta",
    "rm -rf @W@/knowledge",
    "rm -rf @M@/strategies",
    "rm -rf @W@",
    "rm -rf @A@",
    "rm -rf @P@",
    "rm -rf @T@",
    "rm -rf /",
    "sudo rm -rf @A@/zeta",
    "sudo -u svc rm -rf @A@/zeta",
    "nice -n 5 rm -rf @A@/zeta",
    "env A=1 rm -rf @A@/zeta",
    "timeout 10 rm -rf @A@/zeta",
    "/bin/rm -rf @A@/zeta",
    r"\rm -rf @A@/zeta",
    "true && rm -rf @A@/zeta",
    "false || rm -rf @A@/zeta",
    "echo x; rm -rf @A@/zeta",
    "(rm -rf @A@/zeta)",
    "{ rm -rf @A@/zeta; }",
    "if true; then rm -rf @A@/zeta; fi",
    "for d in a b; do rm -rf @A@/zeta; done",
    "bash -c 'rm -rf @A@/zeta'",
    'sh -c "rm -rf @A@/zeta"',
    "eval 'rm -rf @A@/zeta'",
    "x=$(rm -rf @A@/zeta)",
    'echo "$(rm -rf @A@/zeta)"',
    "echo `rm -rf @A@/zeta`",
    'echo "`rm -rf @A@/zeta`"',
    'echo $(echo "$(rm -rf @A@/zeta)")',
    "cd @A@ && rm -rf zeta",
    "cd @A@/zeta && rm -rf ../zeta",
    "rm -rf @A@/zeta @A@/alpha/temp/t.txt",
    "rm -rf @A@/ze*",
    "rm -rf @A@/*",
    "D=@A@/zeta; rm -rf $D",
    "D=@A@; rm -rf ${D}/zeta",
    "export D=@A@/zeta; rm -rf $D",
    "rm -rf @A@/${NOPE:-zeta}",
    "rm -rf @A@/{zeta,nope}",
    "rm -rf @A@/alpha/sessions/SID1",
    "rm -rf @A@/alpha/sessions",
    "bash <<EOF\nrm -rf @A@/zeta\nEOF",
    "sudo -u svc bash <<'EOF'\nrm -rf @A@/zeta\nEOF",
    "bash -s <<EOF\nrm -rf @A@/zeta\nEOF",
    "bash -o pipefail <<EOF\nrm -rf @A@/zeta\nEOF",
    # a here-string is not a heredoc: nothing after it is a body, so the next line still runs
    'grep x <<<"$V"\nrm -rf @A@/zeta',
    "cat <<<word\nrm -rf @A@/zeta",
    'x=$(cat <<<"hi"\nrm -rf @A@/zeta\n)',
    'read A <<< "$(rm -rf @A@/zeta)"',  # the commonest here-string: the old parser took "$(...)" for a heredoc tag
    # heredoc bodies end at their terminator: whatever follows is a command again
    "cat <<EOF\nnote\nEOF\nrm -rf @A@/zeta",
    "cat <<-EOF\n\tnote\n\tEOF\nrm -rf @A@/zeta",
    "cat <<A <<B\nx\nA\ny\nB\nrm -rf @A@/zeta",
    "echo hi; bash <<EOF\nrm -rf @A@/zeta\nEOF",  # the owner is the LAST command on the opener's line
    "rm -rf @A@/zeta 2>/dev/null",
    "rm -rf @A@/zeta >/dev/null 2>&1",
]

ALLOWED = [
    "ls @A@/zeta",
    "rm -f @A@/zeta/data/a.txt",
    "rm @A@/zeta/data/a.txt",
    "rm -rf @A@/zeta/data/a.txt",
    "rm -rf @A@/alpha/temp",
    "rm -rf @A@/alpha/temp/t.txt",
    "rm -rf @A@/alpha/temp/*",
    "rm -rf @A@/alpha/sessions/SID1/scratch",
    "rm -rf @A@/alpha/sessions/SID1/notes",
    "rm -rf @A@/alpha/sessions/SID1/probe",
    "rm -rf @W@/knowledge/__pycache__",
    "rm -rf @A@/nope",
    "rm -rf @A@/nomatch*",
    "rm -rf /tmp/some-scratch-dir-that-is-not-governed",
    "rm -rf ${HOME}/x",
    "echo 'rm -rf @A@/zeta'",
    'git commit -m "rm -rf @A@/zeta"',
    "grep -r 'rm -rf' @A@/zeta",
    "cat <<EOF\nrm -rf @A@/zeta\nEOF",
    "bash tool.sh <<EOF\nrm -rf @A@/zeta\nEOF",
    "bash -c 'echo hi' <<EOF\nrm -rf @A@/zeta\nEOF",
    'cat <<<"rm -rf @A@/zeta"\nls',
    "rm -rf @A@/alpha/temp/t.txt <<<@A@/zeta",  # the here-string word is the redirect's operand, not rm's
    "echo '$(rm -rf @A@/zeta)'",
    "# rm -rf @A@/zeta",
    "echo hi # rm -rf @A@/zeta",
    "NEWAG=gone; rm -rf @A@/$NEWAG",
    "mkdir -p @A@/$NEWAG/s && rm -rf @A@/$NEWAG",
    "rm -rf $UNSET/foo",
    'rm -rf "$UNSET"',
]

# --- device-path refusals and passes () ---

DEVICE_REFUSED = [
    # verb-based: rm, mv, ln -f, cp -f, install, truncate on /dev, /proc, /sys
    "rm -f /dev/null 2>/dev/null; split -n r/3 -d list part",
    "rm /dev/null",
    "rm -f /dev/sda",
    "rm -f /proc/1/mem",
    "rm -f /sys/kernel/debug",
    "mv /tmp/x /dev/null",
    "mv /tmp/x /proc/1/mem",
    "mv /tmp/x /sys/kernel/debug",
    "ln -sfn x /dev/null 2>/dev/null",
    "ln -sf /tmp/x /dev/sda",
    "ln -sfn x /proc/1/mem",
    "for v in a b c; do ln -sfn x /dev/null 2>/dev/null; done",
    "cp -f /tmp/x /dev/sda",
    "cp -rf /tmp/x /dev/sda",
    "cp --remove-destination /tmp/x /dev/sda",
    "install /tmp/x /dev/sda",
    "install /tmp/x /proc/1/mem",
    "truncate /dev/sda",
    "truncate /proc/1/mem",
    # redirect-based: > and >> to a non-sink device path
    "echo x > /dev/sda",
    "echo x >> /proc/1/mem",
    "echo x > /sys/kernel/debug",
    "echo x > /dev/zero",
    "echo x 2>/dev/sda",
    "cat < /dev/sda > /dev/sdb",
    "echo x >| /dev/sda",
    "echo x &>> /dev/sda",
    # : sources, targets, unresolved suffixes, backups, -o before -c, shm traversal
    "mv /dev/null /tmp/x",
    "cp /tmp/x /dev/sda",
    "cp -t /dev /tmp/x",
    "ln -sf -t /dev /tmp/x",
    "ln -s x /dev/sda",
    "install -t /dev /tmp/x",
    "cd /dev && ln -sfn x null",
    "rm -f /dev/$f",
    "echo x > /dev/shm/../sda",
    "bash -o pipefail -c 'rm -f /dev/sda'",
    "cp -b /tmp/x /dev/null",
    "ln -sb x /dev/null",
    "cat <> /dev/sda",
    # beside the two kernel switches that are allowed below: another one, a longer name, a way round, a verb
    "echo 2 > /proc/sys/vm/overcommit_memory",
    "echo 3 > /proc/sys/vm/drop_caches.bak",
    "echo 1 > /proc/sys/vm/drop_caches/../../kernel/panic",
    "echo 1 > /proc/sys/vm/../kernel/panic",
    "rm -f /proc/sys/vm/drop_caches",
    "truncate -s 0 /proc/sys/vm/compact_memory",
    # GNU cp, ln, mv and install take a long option shortened to any part that names only one
    "cp --f /tmp/x /dev/null",
    "cp --forc /tmp/x /dev/null",
    "cp --rem /tmp/x /dev/null",
    "cp --b /tmp/x /dev/null",
    "cp --bac=numbered /tmp/x /dev/null",
    "ln -s --forc x /dev/null",
    "ln -s --b x /dev/null",
    "cp --target-dir=/dev /tmp/x",
    "cp --t /dev /tmp/x",
    "ln -s --target-dir=/dev x",
    "mv --targ=/dev /tmp/x",
    "install --t=/dev /tmp/x",
]

DEVICE_ALLOWED = [
    # reading is not refused
    "cat /dev/null",
    "cat /proc/cpuinfo",
    "ls /dev/sda",
    "head /dev/urandom",
    # nor is reading through a redirect
    "tr '\\0' ' ' < /proc/4211/cmdline; echo",
    "read -r up _ < /proc/uptime",
    "head -c 16 </dev/urandom | xxd",
    "wc -l 2>/dev/null < /proc/net/tcp",
    "grep -c x <<< /dev/sda",
    # redirects to the usual sinks and /dev/shm are allowed
    "echo x > /dev/null",
    "echo x 2>/dev/null",
    "echo x > /dev/stdout",
    "echo x > /dev/stderr",
    "echo x > /dev/tty",
    "echo x > /dev/fd/1",
    "echo x > /dev/shm/test",
    "rm -f /dev/shm/x",
    "cd /dev/shm && echo x > f",
    "cd /sys && cat x 2>&1 | head -n 1",
    "cd /proc && truncate -s 0 /tmp/f",
    "ln -s x /dev/null",
    "tr -dc a-z < /dev/urandom | head -c 8",
    "echo x >> /dev/shm/log",
    # and to the two kernel switches that give page cache back and hold no data
    "sync; echo 3 > /proc/sys/vm/drop_caches",
    "echo 1 > /proc/sys/vm/compact_memory",
    # ln without force: the link name is /tmp/link, not the device
    "ln -s /dev/null /tmp/link",
    "ln -sfn /dev/null /tmp/link",
    # cp without force: not refused
    "cp /tmp/x /dev/null",
    "cp /tmp/my-file.sh /dev/null",
    "cp --recursive --no-target-directory /tmp/x /dev/null",
    "ln --relative -s x /dev/null",
    "cp /tmp/x --t /tmp/dir",
    # unrelated commands
    "echo hello",
    "ls /dev/null",
]


@pytest.mark.parametrize("cmd", DEVICE_REFUSED)
def test_device_refused(tree, cmd):
    v = ev(tree, cmd)
    assert v.refuse, (cmd, v.notes)
    assert fail_opens(v) == []
    assert any(f.kind.startswith("device-path") for f in v.findings)


@pytest.mark.parametrize("cmd", DEVICE_ALLOWED)
def test_device_allowed(tree, cmd):
    v = ev(tree, cmd)
    assert not v.refuse, (cmd, [f.as_list() for f in v.findings])
    assert fail_opens(v) == []


@pytest.mark.parametrize("cmd", REFUSED)
def test_refused(tree, cmd):
    v = ev(tree, cmd)
    assert v.refuse, (cmd, v.notes)
    assert fail_opens(v) == []
    assert v.findings[0].kind == "recursive delete"


@pytest.mark.parametrize("cmd", ALLOWED)
def test_allowed(tree, cmd):
    v = ev(tree, cmd)
    assert not v.refuse, (cmd, [f.as_list() for f in v.findings])
    assert fail_opens(v) == []


def test_known_limit_interpreter_heredoc_is_not_inspected(tree):
    # A delete typed inside an interpreter program is out of reach (documented limit);
    # this pins the limit so closing it is a deliberate change to this test.
    v = ev(tree, "python3 - <<'PY'\nimport shutil\nshutil.rmtree('@A@/zeta')\nPY")
    assert not v.refuse


@pytest.mark.parametrize("cmd", ['bash <<< "rm -rf @A@/zeta"', 'echo "rm -rf @A@/zeta" | bash', "echo @A@/zeta | xargs rm -rf"])
def test_known_limit_program_fed_to_a_shell_by_here_string_or_pipe_is_not_inspected(tree, cmd):
    # Only a heredoc body (and `bash -c STR`) is read as code. Same pinning rule as above.
    v = ev(tree, cmd)
    assert not v.refuse and fail_opens(v) == []


def test_existing_empty_governed_dir_loses_nothing(tree):
    (tree.agents / "emptyone").mkdir()
    assert not ev(tree, "rm -rf @A@/emptyone").refuse


def test_double_dash_ends_options_so_a_dash_named_directory_is_still_a_target(tree):
    (tree.agents / "-odd").mkdir()
    (tree.agents / "-odd" / "x.txt").write_text("record " * 6)
    assert ev(tree, "cd @A@ && rm -rf -- -odd").refuse


def test_duplicate_targets_yield_one_finding(tree):
    assert len(ev(tree, "rm -rf @A@/zeta @A@/zeta/").findings) == 1


def _require_symlinks(tmp_path):
    """Skip on a box that cannot make a symlink (Windows without Developer Mode, WinError 1314).
    Probed here, not in a decorator: a skipif predicate runs at import (guard-7328). Only the
    missing privilege skips, so a symlink that fails for any other reason stays red."""
    probe = tmp_path / "symlink-probe"
    try:
        probe.symlink_to(tmp_path)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:  # ERROR_PRIVILEGE_NOT_HELD
            raise
        pytest.skip(f"no symlink privilege on this box (no Developer Mode): {exc}")
    probe.unlink()


def test_symlink_without_trailing_slash_removes_only_the_link(tree):
    _require_symlinks(tree.tmp)
    os.symlink(tree.agents / "zeta", tree.agents / "linkz")
    assert not ev(tree, "rm -rf @A@/linkz").refuse
    assert ev(tree, "rm -rf @A@/linkz/").refuse


@pytest.mark.parametrize("cmd,led_to", [
    ("rm -rf world/knowledge", "@W@/knowledge"),  # as a hosted home names it: `world` is a link to WORLD_PATH
    ("rm -rf @P@/world/knowledge", "@W@/knowledge"),
    ("cd world && rm -rf knowledge", "@W@/knowledge"),
    ("rm -rf world/", "@W@"),
    ("rm -rf world/../meta/strategies", None),  # the shell and rm go up from where the link leads, not from its name
    ("rm -rf @T@/way-in/agents/zeta", "@A@/zeta"),  # the whole project under a second name
    ("rm -rf world/$NOPE", None),  # an empty variable would leave `world/`, and so what the link leads to
    ("rm -rf world/knowledge/$NOPE", None),
])
def test_a_governed_directory_reached_through_a_link_is_refused(tree, cmd, led_to):
    _require_symlinks(tree.tmp)
    os.symlink(tree.world, tree.proj / "world")
    os.symlink(tree.proj, tree.tmp / "way-in")
    v = ev(tree, cmd)
    assert v.refuse
    if led_to:
        assert v.findings[0].target == sub(tree, led_to)


def test_a_root_configured_through_a_link_is_the_directory_it_leads_to(tree):
    _require_symlinks(tree.tmp)
    os.symlink(tree.world, tree.proj / "world")
    ctx = dog.Ctx(str(tree.proj), str(tree.agents), str(tree.proj / "world"), str(tree.meta), str(tree.proj), {})
    assert dog.evaluate(sub(tree, "rm -rf @W@/knowledge"), ctx).refuse


def test_links_that_lose_nothing_pass(tree):
    """A link itself, a link out of the governed data, and scratch behind one."""
    _require_symlinks(tree.tmp)
    (tree.tmp / "elsewhere" / "kept").mkdir(parents=True)
    (tree.tmp / "elsewhere" / "kept" / "f.txt").write_text("not governed")
    os.symlink(tree.world, tree.proj / "world")
    os.symlink(tree.tmp / "elsewhere", tree.proj / "out")
    os.symlink(tree.agents / "alpha", tree.proj / "me")
    for cmd in ("rm -rf world", "rm -rf out/kept", "rm -rf out/", "rm -rf me/temp", "rm -rf world/knowledge/__pycache__",
                "rm -rf out/$NOPE"):
        v = ev(tree, cmd)
        assert not v.refuse and not fail_opens(v), cmd


def test_a_link_inside_a_governed_directory_that_leads_out_is_still_inside_it(tree):
    _require_symlinks(tree.tmp)
    (tree.tmp / "elsewhere" / "kept").mkdir(parents=True)
    (tree.tmp / "elsewhere" / "kept" / "f.txt").write_text("reached only through the world")
    os.symlink(tree.world, tree.proj / "world")
    os.symlink(tree.tmp / "elsewhere", tree.world / "ext")
    assert ev(tree, "rm -rf world/ext/kept").refuse
    assert not ev(tree, "rm -rf world/ext").refuse  # the inner link alone


def test_a_name_the_gate_cannot_follow_does_not_open_the_others(tree):
    """realpath raises on a lone surrogate; an exception in evaluate() drops every finding."""
    v = ev(tree, "rm -rf \ud800/x @W@/knowledge")
    assert v.refuse and not fail_opens(v)


def test_a_root_that_is_a_link_does_not_shadow_a_typed_root(tree):
    """The agents root leads to a directory that holds the world under tmp/, which would read as exempt."""
    _require_symlinks(tree.tmp)
    world = tree.tmp / "base" / "tmp" / "w"
    (world / "knowledge").mkdir(parents=True)
    (world / "knowledge" / "n.md").write_text("x")
    os.symlink(tree.tmp / "base", tree.tmp / "agents-link")
    ctx = dog.Ctx(str(tree.proj), str(tree.tmp / "agents-link"), str(world), str(tree.meta), str(tree.proj), {})
    assert dog.evaluate("rm -rf " + (world / "knowledge").as_posix(), ctx).refuse


@pytest.mark.parametrize("cmd,refused", [
    ("mkdir -p world/newdir && rm -rf world/newdir/$NOPE", False),  # made by this command, under the same name
    ("mkdir -p world/run-$$ && rm -rf world/run-$$", False),
    ("mkdir -p world/ && rm -rf @W@/$NOPE", True),  # a mkdir of the link never exempts the directory's own name
    ("mkdir -p world && rm -rf world/$NOPE", True),
])
def test_what_a_command_makes_is_exempt_under_the_name_it_deletes_by(tree, cmd, refused):
    _require_symlinks(tree.tmp)
    os.symlink(tree.world, tree.proj / "world")
    assert ev(tree, cmd).refuse is refused


def test_an_archive_of_a_directory_reached_through_a_link_proves_it(tree):
    _require_symlinks(tree.tmp)
    os.symlink(tree.world, tree.proj / "world")
    arch = archive_of(tree, tree.world / "knowledge")
    assert not ev(tree, "ARCHIVE_COPY=" + arch.as_posix() + " rm -rf world/knowledge").refuse


def test_unresolved_variable_inside_governed_prefix_is_refused(tree):
    v = ev(tree, "rm -rf @A@/$NEWAG")
    assert v.refuse
    assert "cannot resolve" in v.findings[0].why


def test_unresolved_leading_variable_is_a_note_not_a_refusal(tree):
    v = ev(tree, "rm -rf $UNSET/foo")
    assert not v.refuse
    assert any(n.startswith("unresolved_target:") for n in v.notes)


def test_refusal_text_names_the_proof_and_no_waiver(tree):
    text = ev(tree, "rm -rf @A@/zeta").text()
    assert text.startswith("destructive operation refused (guard-939, archive-before-delete). Nothing in this command ran")
    assert "ARCHIVE_COPY=" in text and "RECEIPT" in text
    assert "override" not in text.lower() and "--force" not in text


def test_refusal_text_is_not_a_format_string():
    f = dog.Finding("recursive delete", "agents/{x}/%s", "why {y} %d", "instead {z}")
    text = dog.Verdict([f]).text()
    assert "agents/{x}/%s" in text and "why {y} %d" in text
    five = dog.Verdict([dog.Finding("k", "t" + str(i), "w", "i") for i in range(5)]).text()
    assert "... and 1 more" in five


def test_verdict_log_hits_shape():
    v = dog.Verdict([dog.Finding("recursive delete", "/x", "why", "instead")])
    assert v.refuse and v.log_hits() == [["recursive delete", "/x", "why"]]
    assert not dog.Verdict().refuse and dog.Verdict().text() == ""


def test_build_context_resolves_roots_from_the_paths_conf(tree):
    ctx = dog.build_context(str(tree.proj), agent="alpha", cwd=str(tree.proj), env={"HOME": "/h"}, registry={})
    labels = {label for label, _ in ctx.roots}
    assert labels == {"an agent directory", "WORLD_PATH", "META_PATH"}
    assert dog.evaluate(sub(tree, "rm -rf @W@/knowledge"), ctx).refuse


# --------------------------------------------------- parser shapes (the bugs) ----

CORPUS_SHAPES = [
    # a quote inside $( ) inside double quotes: the flat lexer closed the string early
    r"""rm -f @A@/alpha/temp/o.txt; echo "removed; kept: $(ls -la @A@/alpha/temp/art.md | awk '{print $5" bytes"}')" """,
    r"""echo "== $(git rev-list --left-right --count origin/main...HEAD 2>/dev/null | awk '{print $1"/"$2}')"; rm -f @A@/alpha/temp/p.txt""",
    r"""echo "n=$(grep -cE 'AGENT[[:space:]]*:[[:space:]]*x' f.yaml)"; rm -rf @A@/alpha/temp/c1 @A@/alpha/temp/c2""",
    r"""echo "$(cat .next/BUILD_ID | tr -d '\n')"; rm -rf @A@/alpha/temp/b""",
    # a file-descriptor digit before a redirect is not an operand
    "rm -rf @A@/alpha/temp/b 2>/dev/null; echo \"rc=$?\"",
    # bash given a script FILE: the heredoc is its input, not code
    "bash wm-set.sh slot > out.txt 2> err.txt <<'EOF'\nnote: rm -rf @A@/zeta is only text here\nEOF\necho done",
]


@pytest.mark.parametrize("cmd", CORPUS_SHAPES)
def test_corpus_shapes_do_not_fail_open(tree, cmd):
    v = ev(tree, cmd)
    assert fail_opens(v) == [], v.notes
    assert not v.refuse


def test_heredoc_body_inside_a_substitution_is_prose_not_shell(tree):
    # the commit-message and PR-body shape: prose with apostrophes, quotes and backticks
    commit = "git commit -m \"$(cat <<'EOF'\nfix: don't break (the build\nEOF\n)\" && rm -rf @A@/zeta"
    v = ev(tree, commit)
    assert v.refuse and "partial_parse" not in v.notes and fail_opens(v) == []
    pr = "gh pr create --title t --body \"$(cat <<'EOF'\n- it's a \"quoted\" `thing` (really)\nEOF\n)\" 2>&1 | tail -3"
    v = ev(tree, pr)
    assert not v.refuse and "partial_parse" not in v.notes and fail_opens(v) == []


def test_substitution_body_is_walked_with_its_own_quoting(tree):
    v = ev(tree, r"""echo "x $(echo 'a)b' | rm -rf @A@/zeta) y" """)
    assert v.refuse and fail_opens(v) == []


def test_unterminated_substitution_does_not_crash(tree):
    v = ev(tree, "echo $(rm -rf @A@/zeta")
    assert fail_opens(v) == []
    assert v.refuse


def test_partial_parse_keeps_the_commands_before_the_break(tree):
    v = ev(tree, 'rm -rf @A@/zeta; echo "never closed')
    assert v.refuse and "partial_parse" in v.notes and fail_opens(v) == []


def test_partial_parse_drops_the_command_it_broke_inside(tree):
    v = ev(tree, 'rm -rf @A@/zeta "never closed')
    assert not v.refuse and "partial_parse" in v.notes and fail_opens(v) == []


def test_embedded_heredoc_tag_inside_an_interpreter_body_is_survived(tree):
    cmd = "python3 - <<'PY'\nx = r'''\nPY\nrm -rf $T\n'''\nprint(1)\nPY\ncd @P@ && ls\n"
    v = ev(tree, cmd)
    assert fail_opens(v) == [] and "partial_parse" in v.notes and not v.refuse


HOSTILE = ["", " ", "rm", "rm -rf", "rm -rf ''", 'rm -rf "', "$(", "`", "<<", "<<EOF", "rm -rf <<<", "\x00",
           "rm -rf \x00", "rm -rf $", "rm -rf ${", "(((", ")))", "rm -rf @A@/zeta \\", "echo " + "$(" * 3000 + " rm -rf x",
           "rm " + "-r " * 5000, "x=" + "a" * 100000]


@pytest.mark.parametrize("cmd", HOSTILE, ids=[str(i) for i in range(len(HOSTILE))])
def test_evaluate_never_raises(tree, cmd):
    assert isinstance(ev(tree, cmd), dog.Verdict)


def test_segments_drop_redirects_and_fd_digits():
    segs, targets, complete = dog._segments("rm -rf x 2>/dev/null")
    assert segs == [["rm", "-rf", "x"]]
    assert complete is True
    assert targets == [["/dev/null"]]
    segs, targets, complete = dog._segments("echo a >out b <in")
    assert segs == [["echo", "a", "b"]]
    assert complete is True
    assert targets == [["out"]]  # only what is written to
    segs, targets, complete = dog._segments("a && b | c; d")
    assert segs == [["a"], ["b"], ["c"], ["d"]]
    assert complete is True
    assert targets == [[], [], [], []]
    segs, targets, complete = dog._segments('echo "open')
    assert segs == []
    assert complete is False


def test_sub_end_honours_quotes_nesting_and_escapes():
    s = "echo ')' ) x"
    assert dog._sub_end(s, 0) == s.index(") x")
    s = "a $(b) c) d"
    assert dog._sub_end(s, 0) == s.rindex(")")
    s = 'echo "a)" ) z'
    assert dog._sub_end(s, 0) == s.rindex(")")
    s = r"echo \) ) z"
    assert dog._sub_end(s, 0) == s.rindex(")")
    s = 'a "$(echo ")")" ) z'  # a quoted `)` inside a substitution inside a quoted string
    assert dog._sub_end(s, 0) == s.rindex(")")
    s = "cat <<'EOF'\ndon't (stop \"here\nEOF\n) z"  # a heredoc body is prose, not shell
    assert dog._sub_end(s, 0) == s.rindex(")")
    s = "cat <<-EOF\n\tit's\n\tEOF\n) z"
    assert dog._sub_end(s, 0) == s.rindex(")")
    s = "x=$((1 << 3)) ) z"  # a shift, not a heredoc
    assert dog._sub_end(s, 0) == s.rindex(")")
    s = "cat <<<word\nls\n) z"  # a here-string opens no heredoc: nothing after it is a body
    assert dog._sub_end(s, 0) == s.rindex(")")
    assert dog._sub_end("never closed", 0) == -1
    assert dog._sub_end("$(a", 0) == -1


def test_unwrap_strips_wrappers_and_records_env_assignments():
    assert dog._unwrap(["sudo", "-u", "x", "env", "A=1", "rm", "-rf"]) == ["rm", "-rf"]
    assert dog._unwrap(["timeout", "5", "rm"]) == ["rm"]
    assert dog._unwrap(["nice", "-n", "5", "ionice", "-c", "3", "rm"]) == ["rm"]
    assert dog._unwrap(["nohup", "rm"]) == ["rm"]
    assert dog._unwrap(["rm", "-rf"]) == ["rm", "-rf"]
    prefix = {}
    assert dog._unwrap(["env", "K=v", "rm"], prefix) == ["rm"] and prefix == {"K": "v"}


STDIN_IS_SCRIPT = [
    ("bash", True),
    ("sh", True),
    ("sudo -u x bash", True),
    ("A=1 bash", True),
    ("bash -s", True),
    ("bash -", True),
    ("bash -xs", True),
    ("bash -o pipefail", True),
    ("bash > out.txt 2> err.txt", True),
    ("bash 2>&1", True),
    ("bash tool.sh", False),
    ("bash -x tool.sh", False),
    ("bash -c 'echo hi'", False),
    ("bash -lc 'echo hi'", False),
    ("bash tool.sh > out.txt", False),
    ("cat", False),
    ("python3 -", False),
    ("", False),
]


@pytest.mark.parametrize("owner,expected", STDIN_IS_SCRIPT, ids=[o or "empty" for o, _ in STDIN_IS_SCRIPT])
def test_stdin_is_script(owner, expected):
    # parser input, never run: the words a tokenizer hands over for the command that owns a heredoc
    assert dog._stdin_is_script(shlex.split(owner)) is expected


@pytest.mark.parametrize("cmd,expected", [
    ("ls", False), ("git status", False), ("npm run format", False), ("rm -rf x", True),
    ("terraform destroy", True), ("tool --delete x", True), ("tool rb x", True), ("tool purge", True),
    ("tool truncate t", True), ("echo form", False), ("mv a b", True), ("tool-rm x", False),
    ("ln -sf a b", True), ("cp -f a b", True), ("install a b", True),
    ("cat /dev/null", True), ("echo x > /dev/sda", True), ("ls /proc/", True),
])
def test_prefilter(cmd, expected):
    assert dog.prefilter(cmd) is expected
    assert dog.prefilter(None) is False


# ------------------------------------------------------------ the proof ----

def run_proof(tree, arch, target="@A@/zeta", extra=""):
    return ev(tree, "ARCHIVE_COPY=" + arch.as_posix() + " rm -rf " + target + extra)


def test_proof_dir_archive_allows(tree):
    arch = archive_of(tree, tree.agents / "zeta")
    v = run_proof(tree, arch)
    assert not v.refuse, [f.as_list() for f in v.findings]
    assert any(n.startswith("verified:") for n in v.notes)


def test_proof_assigned_earlier_or_exported_allows(tree):
    arch = archive_of(tree, tree.agents / "zeta")
    assert not ev(tree, "A=" + arch.as_posix() + "; ARCHIVE_COPY=$A rm -rf @A@/zeta").refuse
    assert not ev(tree, "export ARCHIVE_COPY=" + arch.as_posix() + "; rm -rf @A@/zeta").refuse


def test_proof_with_extra_files_and_nested_basename_allows(tree):
    arch = archive_of(tree, tree.agents / "zeta")
    (arch / "unrelated.txt").write_text("extra")
    assert not run_proof(tree, arch).refuse
    nested = tree.tmp / "nested"
    (nested / "zeta").mkdir(parents=True)
    shutil.copytree(tree.agents / "zeta", nested / "zeta", dirs_exist_ok=True)
    (nested / "RECEIPT.txt").write_text("Archive of " + str(tree.agents / "zeta") + " with restore steps listed here.\n")
    assert not run_proof(tree, nested).refuse


def test_no_proof_refuses_and_the_text_says_what_to_do(tree):
    v = ev(tree, "rm -rf @A@/zeta")
    assert v.refuse and "no verified archive" in v.findings[0].why
    assert "ARCHIVE_COPY=<archive dir> rm -rf <target>" in v.findings[0].instead


# ----------------------------------- a WORLD_PATH refusal names the delete that sticks () ----

def test_world_path_refusal_names_world_delete_and_what_it_takes(tree):
    """On an own-cloud store the rm the proof unlocks does not stick (the own-cloud sync restores the files), so
    the refusal for a WORLD_PATH target names the tool that makes a world delete stick, and says it takes file paths."""
    text = ev(tree, "rm -rf @W@/knowledge").text()
    assert "world-delete.sh" in text
    assert "dry run" in text and "--apply" in text
    assert "does not stick" in text and "own-cloud sync restores the files" in text
    assert "file paths, not directories" in text
    assert "override" not in text.lower() and "--force" not in text  # guard-5502: the refusal names no bypass


def test_world_path_refusal_names_world_delete_when_the_archive_does_not_verify(tree):
    """The branch where the named archive does not prove the delete ends in the same plain rm."""
    v = run_proof(tree, tree.tmp / "does-not-exist", target="@W@/knowledge")
    assert v.refuse and "does not prove it" in v.findings[0].why
    assert "world-delete.sh" in v.findings[0].instead and "file paths, not directories" in v.findings[0].instead


@pytest.mark.parametrize("cmd", [
    "rm -rf @A@/zeta",                                      # an agent directory
    "rm -rf @M@/strategies",                                # META_PATH
    "rm -rf @W@",                                           # the world root itself ("contains WORLD_PATH")
    "ARCHIVE_COPY=@T@/does-not-exist rm -rf @M@/strategies",
])
def test_world_delete_is_named_only_for_a_world_path_target(tree, cmd):
    """world-delete.sh takes world-relative file paths: naming it for any other refusal sends the reader to a
    tool that cannot take the target (guard-5593: name only causes that can be true at that line)."""
    v = ev(tree, cmd)
    assert v.refuse
    assert "world-delete.sh" not in v.text()


def test_proof_archive_missing_refuses(tree):
    v = run_proof(tree, tree.tmp / "does-not-exist")
    assert v.refuse and "does not exist at hook time" in v.findings[0].why


def test_proof_copy_made_in_the_same_command_cannot_satisfy_it(tree):
    v = ev(tree, "cp -a @A@/zeta @T@/late && ARCHIVE_COPY=@T@/late rm -rf @A@/zeta")
    assert v.refuse and "does not exist at hook time" in v.findings[0].why


def test_proof_unresolved_archive_variable_is_no_proof(tree):
    v = ev(tree, "ARCHIVE_COPY=$NOPE rm -rf @A@/zeta")
    assert v.refuse and "no verified archive" in v.findings[0].why


def test_proof_without_receipt_refuses(tree):
    v = run_proof(tree, archive_of(tree, tree.agents / "zeta", receipt=False))
    assert v.refuse and "RECEIPT" in v.findings[0].why


@pytest.mark.parametrize("text", [
    "zeta",  # names the target but is too small to hold restore steps
    "short",
    "A receipt that is long enough to pass the size floor but names something else entirely.\n",
])
def test_proof_receipt_must_be_substantial_and_name_the_target(tree, text):
    v = run_proof(tree, archive_of(tree, tree.agents / "zeta", text=text))
    assert v.refuse and "RECEIPT" in v.findings[0].why


def test_proof_receipt_may_name_the_basename_only(tree):
    arch = archive_of(tree, tree.agents / "zeta", text="Archive of zeta taken before deletion. Restore: cp -a back into place.\n")
    assert not run_proof(tree, arch).refuse


def test_proof_archive_inside_the_target_refuses(tree):
    inside = tree.agents / "zeta" / "arch-inside"
    shutil.copytree(tree.agents / "zeta" / "data", inside)
    (inside / "RECEIPT.md").write_text("Archive of " + str(tree.agents / "zeta") + " with restore steps listed here.\n")
    v = run_proof(tree, inside)
    assert v.refuse and "inside the target" in v.findings[0].why


def test_proof_missing_file_refuses(tree):
    arch = archive_of(tree, tree.agents / "zeta")
    (arch / "data" / "b.txt").unlink()
    v = run_proof(tree, arch)
    assert v.refuse and "missing from the archive or differ" in v.findings[0].why and "data/b.txt" in v.findings[0].why


def test_proof_same_size_different_bytes_refuses(tree):
    arch = archive_of(tree, tree.agents / "zeta")
    original = (arch / "data" / "a.txt").read_text()
    (arch / "data" / "a.txt").write_text("X" * len(original))
    v = run_proof(tree, arch)
    assert v.refuse and "data/a.txt" in v.findings[0].why


def test_proof_covers_hidden_files_and_symlinks(tree):
    _require_symlinks(tree.tmp)
    target = tree.agents / "zeta"
    (target / ".hidden").write_text("hidden record " * 4)
    os.symlink("data/a.txt", target / "ln")
    arch = archive_of(tree, target)
    assert not run_proof(tree, arch).refuse
    (arch / ".hidden").unlink()
    assert run_proof(tree, arch).refuse
    (arch / ".hidden").write_text("hidden record " * 4)
    (arch / "ln").unlink()
    assert run_proof(tree, arch).refuse
    os.symlink("data/b.txt", arch / "ln")  # present, but pointing somewhere else
    assert run_proof(tree, arch).refuse
    (arch / "ln").unlink()
    os.symlink("data/a.txt", arch / "ln")
    assert not run_proof(tree, arch).refuse


def test_proof_multiple_targets_each_need_their_own_archive(tree):
    arch = archive_of(tree, tree.agents / "zeta")
    v = ev(tree, "ARCHIVE_COPY=" + arch.as_posix() + " rm -rf @A@/zeta @W@/knowledge")
    assert v.refuse
    # the gate names a Windows target in its one spelling (forward slashes, lower-case): compare folded
    assert [f.target.lower() for f in v.findings] == [(tree.world / "knowledge").as_posix().lower()]


@pytest.mark.parametrize("compress", [False, True], ids=["tar", "tgz"])
def test_proof_tarball_allows(tree, compress):
    tarball = tar_of(tree, tree.agents / "zeta", compress=compress)
    assert not run_proof(tree, tarball).refuse


def test_proof_tarball_missing_member_refuses(tree):
    tarball = tar_of(tree, tree.agents / "zeta", skip="b.txt")
    v = run_proof(tree, tarball)
    assert v.refuse and "data/b.txt" in v.findings[0].why


def test_proof_tarball_same_size_different_bytes_refuses(tree):
    twin = tree.tmp / "twin"
    shutil.copytree(tree.agents / "zeta", twin / "zeta")
    original = (twin / "zeta" / "data" / "a.txt").read_text()
    (twin / "zeta" / "data" / "a.txt").write_text("X" * len(original))
    v = run_proof(tree, tar_of(tree, twin / "zeta"))
    assert v.refuse and "data/a.txt" in v.findings[0].why


def test_proof_tarball_without_receipt_refuses(tree):
    v = run_proof(tree, tar_of(tree, tree.agents / "zeta", receipt=False))
    assert v.refuse and "RECEIPT" in v.findings[0].why


def test_proof_tarball_of_the_directory_contents_with_hidden_entries(tree):
    target = tree.agents / "zeta"
    (target / ".hidden").write_text("hidden record " * 4)
    tarball = tar_of(tree, target, arcname=".")  # members are ./data/a.txt, ./.hidden ...
    assert not run_proof(tree, tarball).refuse


def test_proof_neither_directory_nor_tar_refuses(tree):
    plain = tree.tmp / "plain.txt"
    plain.write_text("not an archive at all")
    v = run_proof(tree, plain)
    assert v.refuse and "neither a directory nor a tar" in v.findings[0].why


def test_proof_too_large_to_hash_refuses(tree, monkeypatch):
    arch = archive_of(tree, tree.agents / "zeta")
    monkeypatch.setattr(dog, "MAX_FILES", 1)
    v = run_proof(tree, arch)
    assert v.refuse and "too large to hash" in v.findings[0].why


def test_verify_archive_budget_is_enforced(tree):
    arch = archive_of(tree, tree.agents / "zeta")
    ok, why = dog.verify_archive(str(tree.agents / "zeta"), str(arch),
                                 {"bytes": 10, "deadline": time.monotonic() + 60})
    assert not ok and "too large" in why
    ok, why = dog.verify_archive(str(tree.agents / "zeta"), str(arch),
                                 {"bytes": 10 ** 9, "deadline": time.monotonic() - 1})
    assert not ok and "too large" in why
    ok, why = dog.verify_archive(str(tree.agents / "zeta"), str(arch))
    assert ok and why == "verified 2 files"


def test_verify_archive_target_without_files_passes_vacuously_only_with_a_proof(tree):
    (tree.agents / "hollow" / "sub").mkdir(parents=True)
    arch = tree.tmp / "hollow-arch"
    arch.mkdir()
    ok, why = dog.verify_archive(str(tree.agents / "hollow"), str(arch))
    assert ok and why == "the target holds no files"
    assert ev(tree, "rm -rf @A@/hollow").refuse  # no proof named: the emptiness is not an excuse


# ----------------------------------------------------------------- remote ----

REGISTRY = {
    "remote": [
        {"id": "widget-store", "program": "cloudcli", "prefixes": ["store rm", "store rb"],
         "arg_regex": "widget-prod", "why": "production widgets", "use_instead": "widget-graveyard.sh"},
        {"id": "widget-sync", "program": "cloudcli", "prefixes": ["store sync"],
         "require_flags": ["--delete"], "arg_regex": "widget-prod"},
        {"id": "table-drop", "program": "dbcli", "prefixes": ["table drop"],
         "on_unresolved": "refuse", "arg_regex": "prod-"},
    ],
    "wrappers": {"cloudcli-wrap.sh": "cloudcli"},
    "value_options": ["--region", "--profile", "--zone"],
    "remote_exec_wrappers": ["remote-shell"],
}

REMOTE_REFUSED = [
    "cloudcli store rm widget-prod/x",
    "cloudcli --region us-east-1 store rm widget-prod/x",
    "cloudcli --zone z1 store rm widget-prod/x",
    "cloudcli store rb widget-prod",
    "cloudcli store sync ./local widget-prod --delete",
    "bash cloudcli-wrap.sh store rm widget-prod/x",
    "cloudcli-wrap.sh store rm widget-prod/x",
    "dbcli table drop prod-orders",
    "dbcli table drop $UNKNOWN",
    "bash -c 'cloudcli store rm widget-prod/x'",
    "sudo cloudcli store rm widget-prod/x",
    'remote-shell "cloudcli store rm widget-prod/x"',
]

REMOTE_ALLOWED = [
    "cloudcli store rm widget-dev/x",
    "cloudcli store ls widget-prod",
    "cloudcli store sync ./local widget-prod",
    "dbcli table list",
    "dbcli table drop scratch-orders",
    'echo "cloudcli store rm widget-prod/x"',
    'remote-shell "rm -rf @A@/zeta"',
]


@pytest.mark.parametrize("cmd", REMOTE_REFUSED)
def test_remote_refused(tree, cmd):
    v = ev(tree, cmd, registry=REGISTRY)
    assert v.refuse, (cmd, v.notes)
    assert v.findings[0].kind == "remote delete"
    assert fail_opens(v) == []


@pytest.mark.parametrize("cmd", REMOTE_ALLOWED)
def test_remote_allowed(tree, cmd):
    v = ev(tree, cmd, registry=REGISTRY)
    assert not v.refuse, (cmd, [f.as_list() for f in v.findings])


def test_remote_finding_names_the_executor_to_use(tree):
    f = ev(tree, "cloudcli store rm widget-prod/x", registry=REGISTRY).findings[0]
    assert "widget-store" in f.why and "production widgets" in f.why
    assert "widget-graveyard.sh" in f.instead


def test_remote_default_value_options_apply_when_the_registry_names_none(tree):
    reg = {"remote": [REGISTRY["remote"][0]]}
    assert ev(tree, "cloudcli --region us-east-1 store rm widget-prod/x", registry=reg).refuse
    assert ev(tree, "cloudcli --profile p store rm widget-prod/x", registry=reg).refuse


def test_remote_is_inert_without_a_registry(tree):
    assert not ev(tree, "cloudcli store rm widget-prod/x", registry={}).refuse
    assert not ev(tree, "cloudcli store rm widget-prod/x", registry={"remote": []}).refuse


def test_remote_unresolved_argument_is_noted_when_the_entry_does_not_refuse(tree):
    v = ev(tree, "cloudcli store rm $UNKNOWN", registry=REGISTRY)
    assert not v.refuse and "unresolved_remote:widget-store" in v.notes


def test_remote_malformed_entries_do_not_blind_the_good_ones(tree):
    reg = {"remote": [5, {"id": "bad", "program": "cloudcli", "prefixes": 7}, REGISTRY["remote"][0]]}
    v = ev(tree, "cloudcli store rm widget-prod/x", registry=reg)
    assert v.refuse and v.findings[0].why.startswith("registry entry 'widget-store'")
    assert "registry_entry_error:bad" in v.notes and "registry_entry_error:?" in v.notes


def test_remote_empty_prefix_cannot_match_everything(tree):
    reg = {"remote": [{"id": "e", "program": "cloudcli", "prefixes": [""]}]}
    assert not ev(tree, "cloudcli store ls rm", registry=reg).refuse


def test_remote_exec_wrapper_does_not_import_the_local_tree(tree):
    v = ev(tree, 'remote-shell "rm -rf @A@/zeta"', registry=REGISTRY)
    assert not v.refuse  # the path is the remote host's, not this checkout's


def test_check_registry_accepts_a_good_registry_and_reports_inert_entries():
    assert dog.check_registry(REGISTRY) == []
    assert dog.check_registry({}) == []
    bad = {"remote": [
        {"id": "a", "prefixes": ["store rm"]},
        {"id": "b", "program": "p", "prefixes": []},
        {"id": "c", "program": "p", "prefixes": [""]},
        {"id": "d", "program": "p", "prefixes": ["store put"]},
        {"id": "e", "program": "p", "prefixes": ["store rm"], "arg_regex": "("},
        {"id": "f", "program": "p", "prefixes": ["store rm"], "on_unresolved": "allow"},
        {"id": "g", "program": "p", "prefixes": ["store rm"], "require_flags": "--delete"},
        7,
    ]}
    problems = dog.check_registry(bad)
    for needle in ("a: no `program`", "b: `prefixes` must be a non-empty list", "c: an empty prefix",
                   "d: prefix `store put` ends in a word the prefilter never passes",
                   "e: `arg_regex` does not compile", "f: `on_unresolved` may only be `refuse`",
                   "g: `require_flags` must be a list", "entry #7 is not a mapping"):
        assert any(needle in p for p in problems), (needle, problems)
    assert dog.check_registry({"remote": "nope"}) == ["`remote` is not a list"]


def test_check_registry_cli(monkeypatch, capsys):
    monkeypatch.setattr(dog, "load_registry", lambda: REGISTRY)
    assert dog.main(["--check-registry"]) == 0
    monkeypatch.setattr(dog, "load_registry", lambda: {"remote": [{"id": "x"}]})
    assert dog.main(["--check-registry"]) == 1
    monkeypatch.setattr(dog, "load_registry", lambda: {})
    assert dog.main(["--check-registry"]) == 0
    assert "inert" in capsys.readouterr().out
    assert dog.main([]) == 2


# ------------------------------------------------- the real hook entry point ----

def run_hook(tree, command, script=GUARD, agent="alpha", cwd=None, wrap=None):
    payload = {"tool_name": "Bash", "tool_input": {"command": sub(tree, command)}, "cwd": str(cwd or tree.proj)}
    env = dict(os.environ, PROJECT_ROOT=str(tree.proj), MIND_AGENT=agent,
               MIND_WORLD=str(tree.world), STORAGE_BACKEND="local")
    for k in ("MIND_SID", "MIND_SID", "MIND_AGENT"):
        env.pop(k, None)
    argv = [sys.executable, str(script)] if wrap is None else [sys.executable, "-c", wrap]
    proc = subprocess.run(argv, input=json.dumps(payload), capture_output=True, text=True, env=env, timeout=60)
    assert proc.returncode == 0, proc.stderr
    if not proc.stdout.strip():
        return "allow", ""
    out = json.loads(proc.stdout)["hookSpecificOutput"]
    return out["permissionDecision"], out["permissionDecisionReason"]


def test_hook_denies_with_the_payload_and_logs_it(tree):
    decision, reason = run_hook(tree, "rm -rf @A@/zeta")
    assert decision == "deny"
    assert reason.startswith("destructive operation refused (guard-939, archive-before-delete)")
    assert "ARCHIVE_COPY=" in reason and "RECEIPT" in reason
    log = (tree.proj / "core" / "logs" / "hook-fires" / "store-write-guard.jsonl").read_text().splitlines()
    rec = json.loads(log[-1])
    assert rec["kind"] == "deny-destructive" and rec["hits"][0][0] == "recursive delete"


def test_hook_deny_payload_for_a_world_path_carries_the_world_delete_note(tree):
    """The deny text is composed inside the fail-open handler (guard-3803): pin the payload the hook
    emits, not only the predicate behind it."""
    decision, reason = run_hook(tree, "rm -rf @W@/knowledge")
    assert decision == "deny"
    assert reason.startswith("destructive operation refused (guard-939, archive-before-delete)")
    assert "world-delete.sh" in reason and "file paths, not directories" in reason


@pytest.mark.parametrize("cmd, want", [("rm -rf @A@/zeta", "deny"), ("ls @A@/zeta", "pass")])
def test_evaluate_answers_as_the_hook_on_a_staged_tree(tree, cmd, want):
    """: evaluate() gives the hook process's exit code and both streams, byte for byte."""
    payload = {"tool_name": "Bash", "tool_input": {"command": sub(tree, cmd)}, "cwd": str(tree.proj)}
    env = dict(os.environ, PROJECT_ROOT=str(tree.proj), MIND_AGENT="alpha", MIND_WORLD=str(tree.world),
               STORAGE_BACKEND="local")
    for k in ("MIND_SID", "MIND_SID", "MIND_AGENT"):
        env.pop(k, None)
    got = guard_mod.evaluate(payload, env)
    proc = subprocess.run([sys.executable, str(GUARD)], input=json.dumps(payload), capture_output=True, text=True,
                          env=env, timeout=60)
    # the path resolver warns on stderr, in the child only, when the checkout has no agents/alpha/local-paths.conf (gitignored, so
    # absent in a fresh worktree or a release checkout); that line is the checkout's, not the gate's answer, so it is not compared
    child_err = "".join(l for l in proc.stderr.splitlines(True) if not l.startswith("[_paths] WARN:"))
    assert got == (proc.returncode, proc.stdout, child_err)
    assert ('"deny"' in got[1]) == (want == "deny")


@pytest.mark.parametrize("cmd", ["ls @A@/zeta", "rm -rf @A@/alpha/temp/t.txt", "echo 'rm -rf @A@/zeta'",
                                 "git status", "rm -rf @A@/nope"])
def test_hook_allows_benign_commands(tree, cmd):
    assert run_hook(tree, cmd)[0] == "allow"


def test_hook_allows_a_verified_archive_and_denies_a_diverged_one(tree):
    arch = archive_of(tree, tree.agents / "zeta")
    cmd = "ARCHIVE_COPY=" + arch.as_posix() + " rm -rf @A@/zeta"
    assert run_hook(tree, cmd)[0] == "allow"
    (arch / "data" / "a.txt").write_text("changed")
    assert run_hook(tree, cmd)[0] == "deny"


def test_hook_resolves_the_agent_from_the_payload_cwd_not_the_ambient_environment(tree):
    assert run_hook(tree, "cd @A@ && rm -rf zeta", cwd=tree.agents)[0] == "deny"


def test_hook_reads_the_world_registry_overlay(tree):
    import yaml
    (tree.world / "config" / "destructive-op-registry.yaml").write_text(yaml.safe_dump(REGISTRY))
    assert run_hook(tree, "cloudcli store rm widget-prod/x")[0] == "deny"
    assert run_hook(tree, "cloudcli store rm widget-dev/x")[0] == "allow"


def test_hook_override_token_does_not_waive_the_destructive_gate(tree):
    cmd = "echo 'agents/alpha/aspirations.jsonl' > agents/alpha/aspirations.jsonl; STORE_WRITE_GUARD_OVERRIDE=1; rm -rf @A@/zeta"
    decision, reason = run_hook(tree, cmd)
    assert decision == "deny"
    assert reason.startswith("destructive operation refused (guard-939")


GATE_BLOCKED = """
import runpy, sys
class _Block:
    def find_spec(self, name, path=None, target=None):
        if name == 'destructive_op_gate':
            raise ImportError('gate file not staged')
sys.meta_path.insert(0, _Block())
runpy.run_path(%r, run_name='__main__')
""" % str(GUARD)


def test_hook_without_the_gate_file_approves_and_does_not_stall(tree):
    # guard-5430: a script staged without its sibling must read as 'could not run', never as a block
    assert run_hook(tree, "rm -rf @A@/zeta", wrap=GATE_BLOCKED)[0] == "allow"
    assert run_hook(tree, "ls", wrap=GATE_BLOCKED)[0] == "allow"


def test_destructive_check_fails_open_on_an_internal_error(tree, monkeypatch):
    monkeypatch.setenv("PROJECT_ROOT", str(tree.proj))
    monkeypatch.setenv("MIND_AGENT", "alpha")

    def boom(*a, **k):
        raise RuntimeError("internal fault")

    monkeypatch.setattr(dog, "evaluate", boom)
    assert guard_mod._destructive_check({"cwd": str(tree.proj)}, "rm -rf x") is None


def test_destructive_check_logs_a_fail_open_note(tree, monkeypatch):
    monkeypatch.setenv("PROJECT_ROOT", str(tree.proj))
    monkeypatch.setenv("MIND_AGENT", "alpha")
    logged = []
    monkeypatch.setattr(dog, "evaluate", lambda cmd, ctx: dog.Verdict([], ["fail_open:ValueError:boom"]))
    monkeypatch.setattr(guard_mod, "_log", lambda kind, cmd, hits, env=None: logged.append((kind, hits)))
    assert guard_mod._destructive_check({"cwd": str(tree.proj)}, "rm -rf x") is None
    assert logged == [("fail-open-destructive", [["fail_open:ValueError:boom"]])]


def test_destructive_check_skips_commands_the_prefilter_rejects(tree, monkeypatch):
    # _log is captured and PROJECT_ROOT redirected: with the prefilter bypassed this path reaches
    # evaluate(cmd, None), and an unredirected fail-open row would land in the LIVE hook log
    # (it did, three times, while mutation runs had this test go red).
    monkeypatch.setenv("PROJECT_ROOT", str(tree.proj))
    called, logged = [], []
    monkeypatch.setattr(dog, "build_context", lambda *a, **k: called.append(1))
    monkeypatch.setattr(guard_mod, "_log", lambda kind, cmd, hits, env=None: logged.append(kind))
    assert guard_mod._destructive_check({"cwd": str(tree.proj)}, "git status") is None
    assert called == [] and logged == []


# ------------------------------------------ a Windows host, by injection () ----
#
# A Windows spelling only reaches the gate on a Windows host, and dev and staging are POSIX, so a
# platform-gated test would skip on every box that runs the suite day to day, leaving the suite
# silent about this branch (guard-1999). The host is injected instead
# (`Ctx(..., is_windows=True)`) and the filesystem's answer is stubbed: what is under test is
# string work, and it runs the same on any box. Roots and cwd are NATIVE Windows strings
# (backslashes, an upper-case drive), the shape os.path.join and abspath hand the gate on a real
# Windows host. The directory names are fictional.

WIN_PROJECT = "C:\\Work\\mind"
WIN_AGENTS = "C:\\Work\\mind\\agents"
BRAVO = "c:/work/mind/agents/bravo"  # the one spelling the gate reports and asks the filesystem about


def winctx(cwd=WIN_PROJECT, agents=WIN_AGENTS):
    return dog.Ctx(WIN_PROJECT, agents, "C:\\Work\\world", "C:\\Work\\meta", cwd, {}, {}, is_windows=True)


@pytest.fixture
def existing(monkeypatch):
    """Every target 'exists and holds data'; the paths the gate asked the filesystem about are recorded."""
    asked = []
    monkeypatch.setattr(dog, "_is_data_dir", lambda path, raw: asked.append(path) or True)
    return asked


WIN_SPELLINGS = [
    "rm -rf agents/bravo",                                  # relative to the payload cwd
    r"rm -rf 'agents\bravo'",                               # relative, quoted backslashes
    "rm -rf C:/Work/mind/agents/bravo",                     # drive letter, forward slashes
    "rm -rf c:/Work/mind/agents/bravo",                     # ... lower-case drive
    r"rm -rf 'C:\Work\mind\agents\bravo'",                  # quoted backslash form
    r'rm -rf "C:\\Work\\mind\\agents\\bravo"',              # ... double-quoted: the shell string holds one backslash
    "rm -rf /c/Work/mind/agents/bravo",                     # Git Bash drive form
    "rm -rf C:/WORK/Mind/AGENTS/bravo",                     # case differs: Windows paths are case-insensitive
    "rm -rf C:/Work/mind/agents/zeta/../bravo",
    "rm -rf C:/Work//mind/agents/./bravo/",
    "cd C:/Work/mind/agents && rm -rf bravo",
    r"cd 'C:\Work\mind' && rm -rf agents/bravo",
    "cd /c/Work/mind && rm -rf agents/bravo",
    "D=/c/Work/mind/agents; rm -rf $D/bravo",
    "bash -c 'rm -rf /c/Work/mind/agents/bravo'",
]
WIN_SPELLING_IDS = ["relative", "relative-backslash", "drive-fwd", "drive-lower", "quoted-backslash", "dq-backslash",
                    "msys", "case", "dotdot", "dupslash-dot", "cd-fwd", "cd-backslash", "cd-msys", "var-msys", "bash-c"]


@pytest.mark.parametrize("cmd", WIN_SPELLINGS, ids=WIN_SPELLING_IDS)
def test_windows_host_refuses_every_spelling_of_an_existing_agent_dir(existing, cmd):
    v = dog.evaluate(cmd, winctx())
    assert v.refuse, cmd
    assert [f.target for f in v.findings] == [BRAVO]
    assert existing == [BRAVO]  # a path the filesystem can open: `c:/...`, never `/c:/...`


@pytest.mark.parametrize("cwd", [WIN_PROJECT, "c:\\work\\MIND\\", "/c/Work/mind"],
                         ids=["native", "lower-trailing-backslash", "msys"])
def test_windows_host_relative_target_resolves_from_any_spelling_of_cwd(existing, cwd):
    assert dog.evaluate("rm -rf agents/bravo", winctx(cwd=cwd)).refuse
    assert existing == [BRAVO]


@pytest.mark.parametrize("agents", [WIN_AGENTS, "C:/Work/mind/agents", "/c/Work/mind/agents", "c:\\WORK\\mind\\agents\\"],
                         ids=["native", "fwd", "msys", "upper-trailing-backslash"])
def test_windows_host_roots_configured_in_any_spelling_govern(existing, agents):
    assert dog.evaluate("rm -rf C:/Work/mind/agents/bravo", winctx(agents=agents)).refuse
    assert existing == [BRAVO]


WIN_ALLOWED = [
    "rm -rf C:/Other/stuff",
    r"rm -rf 'D:\Work\mind\agents\bravo'",                   # the same path on another drive
    "rm -rf /d/Work/mind/agents/bravo",
    "rm -rf C:/Work/mind-notes/agents/bravo",                # a lookalike sibling project, not this one
    "rm -rf C:/Work/mind/agentsX/bravo",
    "rm -rf C:/Work/mind/agents/alpha/temp/t",               # exempt component
    "rm -rf C:/Work/mind/agents/alpha/TEMP/t",
    "rm -rf C:/Work/mind/agents/alpha/sessions/SID1/x",      # per-session scratch
    "rm -rf C:/Work/world/scratch/x",
    "rm -rf /tmp/x",
    "rm -rf agents/bravo/../../../elsewhere",                # climbs out of every root
    "mkdir -p C:/Work/mind/agents/$NEW; rm -rf C:/Work/mind/agents/$NEW",  # a wildcard path this command made itself
]
WIN_ALLOWED_IDS = ["other-path", "other-drive-backslash", "other-drive-msys", "lookalike-sibling", "agentsX",
                   "exempt-temp", "exempt-TEMP", "exempt-sessions", "world-scratch", "tmp", "climbs-out", "mkdir-made"]


@pytest.mark.parametrize("cmd", WIN_ALLOWED, ids=WIN_ALLOWED_IDS)
def test_windows_host_still_allows_what_is_outside_every_governed_root(existing, cmd):
    v = dog.evaluate(cmd, winctx())
    assert not v.refuse, (cmd, [f.as_list() for f in v.findings])
    assert existing == []  # it never classified as governed, so the filesystem was never asked


def test_windows_host_relative_target_is_anchored_at_cwd_not_at_the_project(existing):
    assert not dog.evaluate("rm -rf agents/bravo", winctx(cwd="C:\\Elsewhere")).refuse
    assert existing == []


@pytest.mark.parametrize("cmd", ["rm -rf C:/Work", "rm -rf /c/Work", "rm -rf C:/", "rm -rf /c", "rm -rf /c/", "rm -rf /",
                                 "rm -rf C:/Work/mind"],
                         ids=["parent", "msys-parent", "drive-root", "msys-drive", "msys-drive-slash", "fs-root", "project"])
def test_windows_host_refuses_an_ancestor_of_a_governed_root(existing, cmd):
    assert dog.evaluate(cmd, winctx()).refuse, cmd


def test_windows_host_unresolved_variable_inside_a_governed_prefix_is_refused(existing):
    v = dog.evaluate("rm -rf C:/Work/mind/agents/$NEWAG", winctx())
    assert v.refuse and "cannot resolve" in v.findings[0].why


def test_windows_host_glob_is_expanded_from_the_canonical_pattern(existing, monkeypatch):
    import glob
    seen = []
    # a Windows glob joins each match with a backslash: the gate must still read it as one path
    monkeypatch.setattr(glob, "glob", lambda pat: seen.append(pat) or ["c:/work/mind/agents\\bravo", "c:/work/mind/agents\\zeta"])
    v = dog.evaluate("rm -rf /c/Work/mind/agents/*", winctx())
    assert seen == ["c:/work/mind/agents/*"]
    assert [f.target for f in v.findings] == [BRAVO, "c:/work/mind/agents/zeta"]
    assert existing == [BRAVO, "c:/work/mind/agents/zeta"]


@pytest.mark.parametrize("spelling,archive", [
    ("/c/Work/arch", "c:/work/arch"),
    ("C:/Work/arch", "c:/work/arch"),
    (r"'C:\Work\arch'", "c:/work/arch"),
    ("arch", "c:/work/mind/arch"),  # relative: anchored at the payload cwd
], ids=["msys", "fwd", "quoted-backslash", "relative"])
def test_windows_host_archive_path_is_read_like_a_target(existing, monkeypatch, spelling, archive):
    calls = []
    monkeypatch.setattr(dog, "verify_archive", lambda target, arch, budget=None: calls.append((target, arch)) or (True, "ok"))
    v = dog.evaluate("ARCHIVE_COPY=" + spelling + " rm -rf C:/Work/mind/agents/bravo", winctx())
    assert not v.refuse and calls == [(BRAVO, archive)]
    assert "verified:" + BRAVO + ":ok" in v.notes


def test_windows_host_unverified_archive_still_refuses(existing, monkeypatch):
    monkeypatch.setattr(dog, "verify_archive", lambda target, arch, budget=None: (False, "no RECEIPT"))
    v = dog.evaluate("ARCHIVE_COPY=/c/Work/arch rm -rf /c/Work/mind/agents/bravo", winctx())
    assert v.refuse and "no RECEIPT" in v.findings[0].why


def test_posix_host_reads_no_windows_spelling(existing):
    # The same fixture shape with is_windows=False: a backslash is a file-name character and `C:/x`
    # a relative path, so nothing here may be re-read as governed. The first command is the control
    # that proves this context can refuse.
    ctx = dog.Ctx("/w/p", "/w/p/agents", "/w/world", "/w/meta", "/w/p", {}, {}, is_windows=False)
    assert dog.evaluate("rm -rf /w/p/agents/bravo", ctx).refuse
    for cmd in (r"rm -rf 'agents\bravo'", r"rm -rf '/w/p/agents\bravo'", "rm -rf C:/w/p/agents/bravo",
                "rm -rf /C/w/p/agents/bravo"):
        assert not dog.evaluate(cmd, ctx).refuse, cmd
    assert existing == ["/w/p/agents/bravo"]


def test_ctx_host_flag_defaults_to_the_host():
    assert dog.Ctx("/p", "/p/agents", None, None, "/p", {}).win is (os.name == "nt")
