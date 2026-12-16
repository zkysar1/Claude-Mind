"""The dispatcher does not start a child whose registry needles the payload lacks ( U9).

A Bash gate's wrapper leaves at once, silent and with no effect, when its payload matches none of the needles it hands to
`hook_bash_cannot_fire` (_hook_bash_cheap.sh). The registry now carries those needles, and the dispatcher reads them once so the
process the wrapper would have been is never created. Pinned here, against the REAL helper and the REAL wrappers:

  * THE PORT. hook_registry.ere_to_python / can_fire answer exactly what bash's own `[[ $payload =~ $needle ]]` answers in the C locale
    (a matrix of the constructs that differ between the two languages, and a corpus for the helper itself), and refuse what they
    cannot read, which leaves the child in.
  * THE REGISTRY. Every hook that declares needles declares exactly the arguments its wrapper passes (read by RUNNING the wrapper against
    a stub helper, never by copying), and every Bash gate that calls the helper declares them.
  * THE DISPATCHER. A child with needles the payload lacks is not started, under both harness semantics; the sequential chain judges each
    child on what it would read after the earlier rewrites; anything the port cannot decide runs the child.
  * EQUIVALENCE. Over the per-gate deny / approve corpus of test_hook_bash_cheap_exit.py, the dispatcher answers the same with the needles
    as without them, and the deny rows still deny, so a gate that was skipped wrongly turns a row red.
"""
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))

import hook_dispatch as hd  # noqa: E402
import hook_registry as hr  # noqa: E402
from _gate_log import _under_temp_root  # noqa: E402
from _runtime_bash import BASH  # noqa: E402
from test_hook_dispatcher import Rig, payload_for  # noqa: E402

HELPER = SCRIPTS / "_hook_bash_cheap.sh"
REGISTRY = json.loads((ROOT / "core" / "config" / "hook-registry.json").read_text(encoding="utf-8"))


def _hooks(event="PreToolUse", matcher="Bash"):
    return [h for b in REGISTRY["hooks"][event] if b["matcher"] == matcher for h in b["hooks"]]


def _script(hook):
    return hook["command"].split("/")[-1].split()[0]


def _declared():
    """(script, needles) of every registry hook that declares needles, in registry order."""
    return [(_script(h), h["needles"]) for event in REGISTRY["hooks"] for b in REGISTRY["hooks"][event] for h in b["hooks"] if "needles" in h]


# --------------------------------------------------------------------------- oracles: bash's own reading


def _oracle(needles, payloads, helper=False):
    """One bash process. helper=False: for each payload a 0/1 string, one character per needle, 1 = `[[ $payload =~ $needle ]]` matched in the
    C locale. helper=True: for each payload `L` when the REAL hook_bash_cannot_fire(needles) leaves (cannot fire), `S` when it stays."""
    for n in needles:
        assert "\n" not in n
    with tempfile.TemporaryDirectory(prefix="needles-oracle-") as d:
        d = Path(d)
        (d / "needles").write_bytes(("\n".join(needles) + "\n").encode("utf-8"))  # bytes: text mode on Windows would end every needle in CR
        (d / "payloads").write_bytes(b"".join(p + b"\0" for p in payloads))
        if helper:
            body = ('source "$3"; tmp="$4"; while IFS= read -r -d "" -u 3 p; do printf "%s" "$p" > "$tmp"; '
                    'if hook_bash_cannot_fire "${N[@]}" < "$tmp"; then printf "L\\n"; else printf "S\\n"; fi; done 3< "$2"')
        else:
            body = ('while IFS= read -r -d "" -u 3 p; do s=""; for n in "${N[@]}"; do if [[ $p =~ $n ]]; then s+=1; else s+=0; fi; done; '
                    'printf "%s\\n" "$s"; done 3< "$2"')
        # a file, not -c: Git Bash on Windows rewrites backslashes in a command-line argument
        (d / "oracle.sh").write_bytes(('export LC_ALL=C; mapfile -t N < "$1"; ' + body).encode("utf-8"))
        r = subprocess.run([BASH, (d / "oracle.sh").as_posix(), (d / "needles").as_posix(), (d / "payloads").as_posix(), HELPER.as_posix(),
                            (d / "tmp").as_posix()], capture_output=True, timeout=300)
        assert r.returncode == 0, r.stderr.decode(errors="replace")
        lines = r.stdout.decode().split("\n")[:-1]
        assert len(lines) == len(payloads)
        return lines


def _port_bits(needles, payload):
    """One character per needle, 1 = the payload holds it, as the production can_fire answers for that needle alone (decoding, flags and
    translation included: a copy of them here would leave a change to the real ones unseen)."""
    return "".join("1" if hr.can_fire({"needles": [n]}, payload) else "0" for n in needles)


# --------------------------------------------------------------------------- the port


# needle -> why it is in the matrix: each is a place where the two regular-expression languages part ways
MATRIX_NEEDLES = [
    "c$",                                   # `$` is the end of the string only; Python's also matches before a final newline
    "^a",                                   # `^` is the start of the string only
    "a.c",                                  # `.` crosses a newline and a high byte
    "[[:space:]]>",                         # POSIX class
    "[^[:print:][:space:]]",                # negated classes: control characters, DEL and high bytes are members of the complement
    "\\\\[nrt]>",                           # an escaped backslash, then a bracket
    "\\$.*&|&.*\\$",                        # escaped metacharacters, alternation, `.*`
    "\\|([[:space:]]|\\\\[tnr])*(grep|wc)",  # an escaped pipe is a literal pipe; a nested group under `*`
    "[]x]y",                                # a leading `]` is a member
    "[^]x]y",                               # ... also under negation
    "[a-]z",                                # a trailing `-` is a member
    "[a\\]z",                               # a backslash inside brackets is an ordinary member in POSIX
    "(^|[^[:alnum:]_-])(rm|rb)([^[:alnum:]_-]|$)",  # anchors inside groups
    "a+b?c*",                               # quantifiers
]
MATRIX_PAYLOADS = [
    b"abc", b"abc\n", b"abc\n\n", b"\nabc", b"a\nc", b"a c", "aéc".encode(), b"a\xffc", b"x \x7f y", b"x \x01 y", b"x\x80", b"tab\t>",
    b"nl\n>", b"echo \\\\n> f", b"echo \\t> f", b"$X & echo", b"& $Y", b"a | grep x", b"a |\\t wc", b"a |\\nwc", b"a || wc", b"]y", b"xy", b"-z", b"\\z",
    b"az", b"rm", b"x rm y", b"x\\nrm", b"rm-rf", b"my_rm x", b"rb", b"aabcc", b"b", b"", b"c", b"ac", b"\\u0041", b"no needle here",
    # the edges of [:space:] (0x09-0x0d and 0x20) and of [:print:] (0x20-0x7e), each with the byte just outside it
    b"cr\r>", b"vt\x0b>", b"ff\x0c>", b"bs\x08>", b"so\x0e>", b"us\x1f>", b"del\x7f>", b"tilde~>", b"hi\x80>",
]


# can_fire declines to judge these (an empty payload, a \u escape): the child stays in whatever the needles say, so bash's per-needle answer
# is not what it returns for them
UNJUDGED = (b"", b"\\u0041")
JUDGED = [p for p in MATRIX_PAYLOADS if p not in UNJUDGED]


def test_the_port_answers_what_bash_answers_over_the_matrix():
    want = _oracle(MATRIX_NEEDLES, JUDGED)
    got = [_port_bits(MATRIX_NEEDLES, p) for p in JUDGED]
    if sys.platform == "win32":
        # MSYS bash classes a byte from 0x80 up by Latin-1 even in the C locale (0xA0 a space, 0xC2 printable; ), so a named
        # class cannot agree over a high byte there. Registry needles reach one through an ASCII range, which
        # test_can_fire_equals_the_real_helper checks against the real helper.
        named = MATRIX_NEEDLES.index("[^[:print:][:space:]]")
        want = [w if max(p, default=0) < 0x80 else w[:named] + g[named] + w[named + 1:] for p, g, w in zip(JUDGED, got, want)]
    assert got == want, [(p, g, w) for p, g, w in zip(JUDGED, got, want) if g != w][:3]
    assert [_port_bits(MATRIX_NEEDLES, p) for p in UNJUDGED] == ["1" * len(MATRIX_NEEDLES)] * len(UNJUDGED)
    columns = list(zip(*want))
    assert all("1" in c and "0" in c for c in columns), "a needle the matrix never splits proves nothing"


@pytest.mark.parametrize("ere", ["a{2}", "a\\1", "\\w", "\\<a", "a**", "a+*", "(a", "a)", "()", "a|", "|a", "(|a)", "[a", "[[.a.]]", "[[=a=]]",
                                 "[[:nope:]]", "[z-a]", "é", "*a", "a\\"])
def test_the_port_refuses_what_it_cannot_read(ere):
    with pytest.raises(ValueError):
        hr.ere_to_python(ere)
    assert hr.compile_needles([ere]) is None
    assert hr.can_fire({"needles": [ere]}, b"anything at all") is True


def test_can_fire_rules():
    spec = {"needles": ["git", "-c"]}
    assert hr.can_fire({}, b"x") is True and hr.can_fire({"needles": None}, b"x") is True
    for unusable in ([], (), "git", 7, ["git", 7], [None]):
        assert hr.can_fire({"needles": unusable}, b"ls") is True, unusable
    assert hr.can_fire(spec, b'{"command":"ls"}') is False
    assert hr.can_fire(spec, b'{"command":"git status"}') is True
    assert hr.can_fire(spec, b'{"command":"ls -c"}') is True
    assert hr.can_fire(spec, b"") is True
    assert hr.can_fire(spec, b'{"command":"ls \\u0067it"}') is True  # a \u escape can spell any character
    assert hr.can_fire(spec, b'{"command":"ls ' + b"x" * hr.NEEDLE_PAYLOAD_LIMIT + b'"}') is True
    assert hr.can_fire(spec, b'{"command":"' + b"x" * (hr.NEEDLE_PAYLOAD_LIMIT - 20) + b'"}') is False  # the limit is a ceiling, not a switch
    assert hr.can_fire(spec, '{"command":"ls"}') is True  # a str is no payload: undecided, so the child runs
    assert hr.can_fire(None, b"ls") is True


def _corpus():
    rng = random.Random(20261110)
    tokens = ["git status", "git commit --no-verify -m x", "sed -n 1p f", "awk '{print}'", "head -3 f", "bash -c 'echo 1'", "cat <<EOF", "pytest -q",
              "bash core/scripts/run-full-suite.sh", "./gradlew test", "--tests Foo", "git checkout -- f", "git restore f", "git merge x",
              "git push origin main", "cp a b", "git stash", "pgrep -f x", "pkill -f x", "while true; do sleep 1; done", "bash -x s.sh",
              "BASH_XTRACEFD=2", "set -o xtrace", "ls | grep a", "x |\\twc -l", "echo a | py -3 -c 'print(1)'", "cat f.jsonl", "rm -rf d",
              "echo x > aspirations.jsonl", "mkdir d", "touch f", "tee f", "echo a >> f", "X=1 & echo $X", "ls -la", "echo é", "printf 'a\\nb'", "tar -xf a.tgz",
              "date", "true", "echo \\\\n> f"]
    envelope = {"session_id": "s", "transcript_path": "/root/.claude/projects/p/abc.jsonl", "cwd": "/srv/acme-mind", "permission_mode": "default",
                "hook_event_name": "PreToolUse", "tool_name": "Bash"}
    out = []
    for _ in range(70):
        command = " ; ".join(rng.choice(tokens) for _ in range(rng.randint(0, 3))) or "true"
        tool_input = {"command": command}
        if rng.random() < 0.15:
            tool_input["run_in_background"] = True
        out.append(json.dumps({**envelope, "tool_input": tool_input, "tool_use_id": "t"}, ensure_ascii=False).encode())
    out += [b"", b"not json", b'{"a":"\\u002dx"}', b'{"command":"x"}\n\n', b'{"command":"\xff\x80 git"}', b'{"x":"-x"}\n']
    return out


@pytest.mark.parametrize("script,needles", _declared(), ids=[s for s, _ in _declared()])
def test_can_fire_equals_the_real_helper(script, needles):
    corpus = _corpus()
    left = _oracle(needles, corpus, helper=True)
    for payload, verdict in zip(corpus, left):
        assert hr.can_fire({"needles": needles}, payload) is (verdict == "S"), (script, payload[:120], verdict)
    assert "L" in left and "S" in left, "a corpus that never splits the gate proves nothing"


# --------------------------------------------------------------------------- the registry against the wrappers


def _wrapper_arguments(script):
    """The arguments the real wrapper hands hook_bash_cannot_fire, read by running it against a stub helper, or None when it never calls it."""
    with tempfile.TemporaryDirectory(prefix="needles-wrapper-") as d:
        scripts = Path(d) / "core" / "scripts"  # the wrapper writes its fire sentinel two levels above itself
        scripts.mkdir(parents=True)
        shutil.copy(SCRIPTS / script, scripts / script)
        (scripts / "_hook_bash_cheap.sh").write_bytes(
            b'hook_bash_cannot_fire() { local a; for a in "$@"; do printf \'%s\\0\' "$a"; done > "$NEEDLE_CAPTURE"; return 0; }\n')
        capture = Path(d) / "args"
        subprocess.run([BASH, (scripts / script).as_posix()], input=b"", capture_output=True, timeout=60,
                       env={**os.environ, "NEEDLE_CAPTURE": capture.as_posix()})
        return [a.decode() for a in capture.read_bytes().split(b"\0")[:-1]] if capture.exists() else None


@pytest.mark.parametrize("script,needles", _declared(), ids=[s for s, _ in _declared()])
def test_registry_needles_are_the_arguments_the_wrapper_passes(script, needles):
    assert _wrapper_arguments(script) == needles


# A wrapper whose needles are WORLD data cannot list them in the registry, which is core's: sealed-surface-gate.sh rebuilds a needle cache from the
# world's own config and leaves early on that. The dispatcher starts it on every call (one bash start, what any gate without needles costs). Named
# here with the cache file it reads, so another such gate is a decision made in this file and never a gap nobody declared. A third entry is the
# signal to teach the dispatcher to read a needle file instead of growing this list.
DYNAMIC_NEEDLE_GATES = {"sealed-surface-gate.sh": "sealed-surface-needles"}


def _undeclared(hooks, text_of, dynamic=DYNAMIC_NEEDLE_GATES):
    """The gates whose wrapper calls the helper while the registry declares no needles for them and no dynamic entry names them."""
    return [_script(h) for h in hooks if "needles" not in h and _script(h) not in dynamic and "hook_bash_cannot_fire" in text_of(_script(h))]


def test_every_bash_gate_that_calls_the_helper_declares_its_needles():
    undeclared = _undeclared(_hooks(), lambda script: (SCRIPTS / script).read_text(encoding="utf-8"))
    assert not undeclared, "these wrappers leave early on their own but the dispatcher still starts them: %s" % undeclared
    assert len(_declared()) >= 17


def test_the_undeclared_check_flags_a_helper_caller_that_is_neither_declared_nor_named():
    hooks = [{"command": "bash $D/new.sh"}, {"command": "bash $D/dyn.sh"}, {"command": "bash $D/plain.sh"}, {"command": "bash $D/decl.sh", "needles": ["a"]}]
    text = {"new.sh": 'hook_bash_cannot_fire "$N"', "dyn.sh": 'hook_bash_cannot_fire "$N"', "plain.sh": "echo ok", "decl.sh": "hook_bash_cannot_fire a"}
    assert _undeclared(hooks, text.__getitem__, {"dyn.sh": "n"}) == ["new.sh"]


@pytest.mark.parametrize("script,cache", sorted(DYNAMIC_NEEDLE_GATES.items()))
def test_a_dynamic_needle_gate_is_registered_reads_its_cache_and_declares_no_needles(script, cache):
    text = (SCRIPTS / script).read_text(encoding="utf-8")
    assert "hook_bash_cannot_fire" in text and cache in text, script
    registered = [h for h in _hooks() if _script(h) == script]
    assert registered, "%s is exempt here but the Bash block does not start it" % script


def test_only_the_pre_tool_use_bash_block_declares_needles():
    assert {s for s, _ in _declared()} == {_script(h) for h in _hooks() if "needles" in h}


def test_every_declared_needle_list_is_readable_by_the_port():
    for script, needles in _declared():
        assert hr.compile_needles(needles) is not None, script


def test_select_children_carries_the_needles_and_nothing_else_changes():
    rows = hr.select_children(REGISTRY, "PreToolUse", "Bash")
    assert [r["command"] for r in rows] == [h["command"] for h in _hooks()]
    assert {r["command"] for r in rows if "needles" in r} == {h["command"] for h in _hooks() if "needles" in h}
    bare = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "bash $CLAUDE_PROJECT_DIR/x.sh", "timeout": 5}]}]}}
    assert hr.select_children(bare, "PreToolUse", "Bash") == [{"command": "bash $CLAUDE_PROJECT_DIR/x.sh", "timeout": 5}]


# --------------------------------------------------------------------------- the dispatcher


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path / "rig")


def _dispatch(rig, hooks, semantics, command="ls", needles=None):
    """Run the dispatcher over scripted children. hooks: child behaviours in order; needles: {behaviour: value} written onto that hook.
    The envelope's cwd is a fixed neutral path: a temp dir's spelling can hold a needle."""
    reg = rig.registry([("Bash", hooks)])
    for h, name in zip(reg["hooks"]["PreToolUse"][0]["hooks"], hooks):
        if name in (needles or {}):
            h["needles"] = needles[name]
    rig.reset()
    env = {"CLAUDE_PROJECT_DIR": str(rig.root), "PATH": os.environ["PATH"]}
    payload = json.dumps(payload_for("Bash", {"command": command}, cwd="/srv/acme-mind")).encode()
    code, out, err, anomalies = hd.dispatch("pre", payload, reg, env, semantics)
    return code, (json.loads(out) if out else None), anomalies


@pytest.mark.parametrize("semantics", ["parallel", "sequential"])
def test_a_child_whose_needles_the_payload_lacks_is_not_started(rig, semantics):
    _dispatch(rig, ["ok", "ok2", "see"], semantics, command="ls -la", needles={"ok": ["git"], "see": ["ls"]})
    assert sorted(rig.names()) == ["ok2", "see"]  # ok declared "git" and the command has none; ok2 declares nothing; see matched "ls"


@pytest.mark.parametrize("semantics", ["parallel", "sequential"])
def test_a_child_whose_needle_the_payload_holds_is_started_and_still_denies(rig, semantics):
    code, doc, _ = _dispatch(rig, ["ok", "deny"], semantics, command="git push", needles={"deny": ["git"], "ok": ["zzz"]})
    assert rig.names() == ["deny"]
    assert doc["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.parametrize("semantics", ["parallel", "sequential"])
def test_every_child_skipped_answers_nothing(rig, semantics):
    code, doc, anomalies = _dispatch(rig, ["deny", "adv"], semantics, command="ls", needles={"deny": ["git"], "adv": ["git"]})
    assert (code, doc, anomalies) == (0, None, []) and rig.names() == []


@pytest.mark.parametrize("semantics", ["parallel", "sequential"])
@pytest.mark.parametrize("needles", [[], "git", ["git", 7], ["a{2}"], ["(unclosed"], None])
def test_needles_the_port_cannot_use_leave_the_child_in(rig, semantics, needles):
    _dispatch(rig, ["ok"], semantics, command="ls", needles={"ok": needles})
    assert rig.names() == ["ok"]


@pytest.mark.parametrize("semantics", ["parallel", "sequential"])
def test_a_payload_the_text_cannot_stand_for_leaves_every_child_in(rig, semantics):
    _dispatch(rig, ["ok"], semantics, command="echo \\u0067it", needles={"ok": ["zzz"]})
    assert rig.names() == ["ok"]  # a \u escape can spell the needle
    _dispatch(rig, ["ok"], semantics, command="x" * (hr.NEEDLE_PAYLOAD_LIMIT + 10), needles={"ok": ["zzz"]})
    assert rig.names() == ["ok"]


def test_the_sequential_chain_judges_a_child_on_the_rewrite_before_it_and_the_parallel_one_on_the_original(rig):
    """`inject` prefixes `export INJECTED=1; ` to the command. A later child that needs INJECTED sees it only in the chain."""
    _dispatch(rig, ["inject", "see"], "sequential", command="ls", needles={"see": ["INJECTED"]})
    assert rig.names() == ["inject", "see"]
    _dispatch(rig, ["inject", "see"], "parallel", command="ls", needles={"see": ["INJECTED"]})
    assert rig.names() == ["inject"]  # every parallel child reads the original payload, which has no INJECTED
    _dispatch(rig, ["inject", "see"], "sequential", command="ls", needles={"see": ["zzz"]})
    assert rig.names() == ["inject"]


def test_explain_prints_the_needles(tmp_path, capsys):
    path = tmp_path / "registry.json"
    path.write_text(json.dumps({"schema": 1, "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
        {"type": "command", "command": "bash $CLAUDE_PROJECT_DIR/x.sh", "timeout": 5, "needles": ["git"]},
        {"type": "command", "command": "bash $CLAUDE_PROJECT_DIR/y.sh"}]}]}}), encoding="utf-8")
    assert hd.main(["explain", "pre", "Bash"], {"HOOK_DISPATCHER_REGISTRY": str(path)}) == 0
    rows = json.loads(capsys.readouterr().out)["children"]
    assert rows[0]["needles"] == ["git"] and "needles" not in rows[1]


# --------------------------------------------------------------------------- equivalence on the real gates


def _equivalence_cases():
    import test_hook_bash_cheap_exit as cheap  # the labelled deny / approve corpus; importing it builds its throwaway world
    cases = []
    for gate, (wrapper, _body, rows, _needles) in sorted(cheap.GATES.items()):
        for command, must_deny, *rest in rows:
            cases.append(pytest.param(gate, wrapper.name, cheap._payload(command, *rest), must_deny, cheap._gate_env, cheap._norm,
                                      id="%s:%s" % (gate, command[:40].replace("\n", " "))))
    return cases


def _one_hook_registry(script, with_needles):
    hook = dict(next(h for h in _hooks() if _script(h) == script))
    if not with_needles:
        hook.pop("needles")
    return {"schema": 1, "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [hook]}]}}


def _assert_gate_children_cannot_reach_the_real_meta(env):
    """The real gates log each firing (_gate_log.py). A child stays out of the real meta store only when its env carries pytest's marker
    and its meta dir is under the temp root. pytest sets the marker while a test runs, never at collection, so an env copied at
    collection time sent every suite run's fixture firings into the real gate-firings file (g-378-18029)."""
    assert env.get("PYTEST_CURRENT_TEST"), "the gate env has no pytest marker: build it inside the test, not at collection"
    meta = env.get("MIND_META")
    assert meta and _under_temp_root(meta), "the gate env's meta dir is not under the temp root: %r" % meta


@pytest.mark.parametrize("gate,script,payload,must_deny,gate_env,norm", _equivalence_cases())
def test_the_dispatcher_answers_the_same_with_the_needles_as_without(gate, script, payload, must_deny, gate_env, norm, tmp_path):
    env = {**gate_env(gate), "CLAUDE_PROJECT_DIR": str(ROOT), "MIND_META": tmp_path.as_posix()}
    _assert_gate_children_cannot_reach_the_real_meta(env)
    with_n = hd.dispatch("pre", payload, _one_hook_registry(script, True), env, "parallel")
    without = hd.dispatch("pre", payload, _one_hook_registry(script, False), env, "parallel")
    assert with_n[0] == without[0] == 0
    assert norm(with_n[1]) == norm(without[1]), "%s: the needles changed the answer for %r" % (gate, payload[:160])
    assert norm(with_n[2]) == norm(without[2]), "%s: the needles changed the advisory for %r" % (gate, payload[:160])  # some gates speak on stderr
    assert [a["kind"] for a in with_n[3]] == [a["kind"] for a in without[3]]
    if must_deny:
        assert (with_n[1] + with_n[2]).strip(), "%s: a row that fires was skipped" % gate  # the control: the engine can say something, and the needles let it


def test_the_corpus_exercises_both_a_skip_and_a_run_for_every_gate():
    """On a neutral cwd (a checkout path can hold a needle: `git` in `github`), the rows of every gate include one the needles skip and one
    they let through, or the equivalence test above would be vacuous for that gate."""
    import test_hook_bash_cheap_exit as cheap
    seen = {}
    for gate, (wrapper, _body, rows, _needles) in sorted(cheap.GATES.items()):
        spec = next(h for h in _hooks() if _script(h) == wrapper.name)
        for command, _must_deny, *rest in rows:
            seen.setdefault(gate, set()).add(hr.can_fire(spec, cheap._payload(command, *rest, cwd=cheap.NEUTRAL_CWD)))
    assert seen, "no gate in the corpus"
    assert {g for g, v in seen.items() if v != {True, False}} == set(), {g: v for g, v in seen.items() if len(v) < 2}
