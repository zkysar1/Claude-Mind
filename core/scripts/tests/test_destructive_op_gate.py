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
        s = s.replace(token, str(value))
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


def test_symlink_without_trailing_slash_removes_only_the_link(tree):
    os.symlink(tree.agents / "zeta", tree.agents / "linkz")
    assert not ev(tree, "rm -rf @A@/linkz").refuse
    assert ev(tree, "rm -rf @A@/linkz/").refuse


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
    assert dog._segments("rm -rf x 2>/dev/null") == ([["rm", "-rf", "x"]], True)
    assert dog._segments("echo a >out b") == ([["echo", "a", "b"]], True)
    assert dog._segments("a && b | c; d") == ([["a"], ["b"], ["c"], ["d"]], True)
    assert dog._segments('echo "open') == ([], False)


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
    ("tool truncate t", True), ("echo form", False), ("mv a b", False), ("tool-rm x", False),
])
def test_prefilter(cmd, expected):
    assert dog.prefilter(cmd) is expected
    assert dog.prefilter(None) is False


# ------------------------------------------------------------ the proof ----

def run_proof(tree, arch, target="@A@/zeta", extra=""):
    return ev(tree, "ARCHIVE_COPY=" + str(arch) + " rm -rf " + target + extra)


def test_proof_dir_archive_allows(tree):
    arch = archive_of(tree, tree.agents / "zeta")
    v = run_proof(tree, arch)
    assert not v.refuse, [f.as_list() for f in v.findings]
    assert any(n.startswith("verified:") for n in v.notes)


def test_proof_assigned_earlier_or_exported_allows(tree):
    arch = archive_of(tree, tree.agents / "zeta")
    assert not ev(tree, "A=" + str(arch) + "; ARCHIVE_COPY=$A rm -rf @A@/zeta").refuse
    assert not ev(tree, "export ARCHIVE_COPY=" + str(arch) + "; rm -rf @A@/zeta").refuse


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
    v = ev(tree, "ARCHIVE_COPY=" + str(arch) + " rm -rf @A@/zeta @W@/knowledge")
    assert v.refuse
    assert [f.target for f in v.findings] == [str(tree.world / "knowledge")]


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


@pytest.mark.parametrize("cmd", ["ls @A@/zeta", "rm -rf @A@/alpha/temp/t.txt", "echo 'rm -rf @A@/zeta'",
                                 "git status", "rm -rf @A@/nope"])
def test_hook_allows_benign_commands(tree, cmd):
    assert run_hook(tree, cmd)[0] == "allow"


def test_hook_allows_a_verified_archive_and_denies_a_diverged_one(tree):
    arch = archive_of(tree, tree.agents / "zeta")
    cmd = "ARCHIVE_COPY=" + str(arch) + " rm -rf @A@/zeta"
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
    monkeypatch.setattr(guard_mod, "_log", lambda kind, cmd, hits: logged.append((kind, hits)))
    assert guard_mod._destructive_check({"cwd": str(tree.proj)}, "rm -rf x") is None
    assert logged == [("fail-open-destructive", [["fail_open:ValueError:boom"]])]


def test_destructive_check_skips_commands_the_prefilter_rejects(tree, monkeypatch):
    # _log is captured and PROJECT_ROOT redirected: with the prefilter bypassed this path reaches
    # evaluate(cmd, None), and an unredirected fail-open row would land in the LIVE hook log
    # (it did, three times, while mutation runs had this test go red).
    monkeypatch.setenv("PROJECT_ROOT", str(tree.proj))
    called, logged = [], []
    monkeypatch.setattr(dog, "build_context", lambda *a, **k: called.append(1))
    monkeypatch.setattr(guard_mod, "_log", lambda kind, cmd, hits: logged.append(kind))
    assert guard_mod._destructive_check({"cwd": str(tree.proj)}, "git status") is None
    assert called == [] and logged == []
