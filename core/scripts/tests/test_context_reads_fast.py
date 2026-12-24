"""The two Read hooks answered in the dispatcher's own process (_context_reads_fast.py; ).

Every claim that module makes about a launcher is held against the launcher itself:
  - served() against the bash payload reader it restates (_hook_payload.sh), payload by payload;
  - the gate's hint against the launcher's own case line, and the gate's answer against a run of the real launcher;
  - the recorder's answer against the engine call the child makes, and against a real start of context-reads.py, which also
    leaves the scope memo the recorder trusts;
  - the memo against every way the scope it holds can stop being true.
"""
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(TESTS))

import _context_reads_fast as fast  # noqa: E402
import context_reads as engine  # noqa: E402
import hook_dispatch as hd  # noqa: E402
import hook_inprocess as hi  # noqa: E402
from _runtime_bash import BASH  # noqa: E402

SID = "0f0e0d0c-1111-4222-8333-444455556666"
OTHER = "0f0e0d0c-1111-4222-8333-44445555ffff"
FLAG = {fast.PATHS_FROM_FILES: "1"}
BEFORE = '"transcript_path":"/t/x.jsonl","cwd":"/repo","hook_event_name":"PreToolUse","tool_name":"Read",'
PLAIN = (False, SID, "/repo/notes/a.txt")
RANGED = (True, SID, "/repo/notes/a.txt")


def _payload(path="/repo/notes/a.txt", sid=SID, before=BEFORE, inside="", after=""):
    return ('{"session_id":"%s",%s"tool_input":{"file_path":"%s"%s}%s}' % (sid, before, path, inside, after)).encode("utf-8")


def _for(path, **keys):
    """The payload of a Read of this real path, its backslashes written the way JSON writes them."""
    return _payload(json.dumps(str(path))[1:-1], **keys)


SERVED = {
    "plain": (_payload(), PLAIN),
    "offset": (_payload(inside=',"offset":10'), RANGED),
    "limit": (_payload(inside=',"limit":5'), RANGED),
    "pages": (_payload(inside=',"pages":"1-3"'), RANGED),
    "offset and limit": (_payload(inside=',"offset":1,"limit":2'), RANGED),
    "offset null": (_payload(inside=',"offset":null'), PLAIN),
    "empty path": (_payload(""), (False, SID, "")),
    "drive path": (_payload("C:\\\\repo\\\\a b.txt"), (False, SID, "C:\\repo\\a b.txt")),
    "hint path": (_payload("/repo/core/config/x.md"), (False, SID, "/repo/core/config/x.md")),
    "ranged hint path": (_payload("/repo/core/config/x.md", inside=',"limit":1'), (True, SID, "/repo/core/config/x.md")),
    "ends in a newline": (_payload() + b"\n", PLAIN),
    "nothing before": (_payload(before=""), PLAIN),
    "an object before": (_payload(before='"meta":{"a":1,"b":"x"},'), PLAIN),
    "scalars before": (_payload(before='"n":-1.5e3,"t":true,"z":null,'), PLAIN),
    "a response after": (_payload(after=',"tool_response":{"type":"text","file":{"content":"x","numLines":2}}'), PLAIN),
    "spaced": (b'{ "session_id" : "' + SID.encode() + b'" , "tool_name" : "Read" , "tool_input" : { "file_path" : "/r/a" , "limit" : 3 } }',
               (True, SID, "/r/a")),
    "whitespace of every kind inside the input": (
        b'{"session_id":"' + SID.encode() + b'","tool_name":"Read","tool_input"\r\n:\t{\r\n\t"file_path"\t:\r"/r/a"\n,\t"limit"\r:\n3\r\n}}',
        (True, SID, "/r/a")),
    "offset null after a space": (_payload(inside=',"offset": null'), PLAIN),
    "a key with a digit": (_payload(before='"a1":1,'), PLAIN),
    "the token again in the response": (_payload(after=',"tool_response":{"tool_input":"x"}'), PLAIN),
}
UNSERVED = {
    "nothing": b"",
    "not a document": b"not json",
    "cut short": _payload()[:-2],
    "two newlines": _payload() + b"\n\n",
    "a carriage return": _payload() + b"\r\n",
    "a byte past ASCII": _payload("/repo/cafX.txt").replace(b"X", b"\xc3\xa9"),
    "an escaped quote": _payload('a\\"b'),
    "an escaped newline": _payload("a\\nb"),
    "a NUL": _payload("/repo/aXb").replace(b"X", b"\x00"),
    "a bar in the session id": _payload(sid="a|b"),
    "a tab in the session id": _payload(sid="a\tb"),
    "a byte past ASCII in the session id": _payload(sid="a\xe9b"),
    "session id not first": b'{"tool_name":"Read","session_id":"' + SID.encode() + b'","tool_input":{"file_path":"/r/a"}}',
    "path not first": ('{"session_id":"%s","tool_input":{"offset":1,"file_path":"/r/a"}}' % SID).encode(),
    "an object after the path": _payload(inside=',"x":{"a":1}'),
    "a list before": _payload(before='"list":[1,2],'),
    "the input past the head": _payload(before='"pad":"' + "x" * 5000 + '",'),
    "no input": ('{"session_id":"%s","tool_name":"Read"}' % SID).encode(),
    "a key that starts with a digit": _payload(before='"1a":1,'),
    "a plus sign on a number": _payload(before='"n":+1,'),
    "a byte past ASCII before the input": _payload(before='"note":"cafX",').replace(b"X", b"\xc3\xa9"),
    "a tab before the input": _payload(before='"a":1,\t'),
    "a NUL after the input": _payload(after=',"tool_response":{"x":"aXb"}').replace(b"X", b"\x00"),
}
# served by the bash reader, declined here: bash drops the byte, and declining only starts the child
BASH_ALONE = ("a NUL", "a NUL after the input")


def _ending_at(index):
    """A payload whose input object closes at this byte of the document."""
    pad = index - _payload(before='"pad":"",').index(b"}")
    made = _payload(before='"pad":"%s",' % ("x" * pad))
    assert made.index(b"}") == index
    return made


SERVED["the input closes on the last byte of the head"] = (_ending_at(4095), PLAIN)
UNSERVED["a backslash in the session id"] = _payload(sid="a\\\\b")
UNSERVED["the input closes one byte past the head"] = _ending_at(4096)
# What a Windows host writes before the input: its transcript path and working folder, each backslash doubled on the wire.
SERVED["the prefix a windows host writes"] = (
    _payload(before='"transcript_path":"C:\\\\Zak\\\\p\\\\s.jsonl","cwd":"C:\\\\Zak\\\\repo","hook_event_name":"PreToolUse",'), PLAIN)
SERVED["a string before the input that ends in a backslash"] = (_payload(before='"cwd":"C:\\\\Zak\\\\",'), PLAIN)
UNSERVED["an escaped quote before the input"] = _payload(before='"note":"a\\"b",')
UNSERVED["an escaped newline before the input"] = _payload(before='"note":"a\\nb",')
UNSERVED["a backslash and a quote before the input"] = _payload(before='"note":"a\\\\\\"b",')


# --- the payload reader ---------------------------------------------------------------------------------------------------------

def test_the_payloads_a_harness_sends_are_served():
    assert {name: fast.served(raw) for name, (raw, _) in SERVED.items()} == {name: want for name, (_, want) in SERVED.items()}


def test_payloads_outside_the_readers_shape_are_declined():
    assert {name: fast.served(raw) for name, raw in UNSERVED.items()} == dict.fromkeys(UNSERVED)
    assert fast.served(_payload().decode()) is None        # text, not the bytes a harness writes


def _bash_serves(raw):
    """What hook_payload_try partial_sid_fp makes of this stdin: (ranged, session id, path), or None where it does not serve."""
    script = 'source "$1" && hook_payload_try partial_sid_fp && printf "%s" "$HP_INFO"'
    done = subprocess.run([BASH, "-c", script, "bash", (SCRIPTS / "_hook_payload.sh").as_posix()], input=raw, capture_output=True,
                          timeout=120, env=dict(os.environ, HOOK_DISPATCHER_STDIN_EOF="1"))
    if done.returncode != 0:
        return None
    ranged, sid, path = done.stdout.decode("latin-1").split("|", 2)
    return ranged == "1", sid, path


def test_whatever_is_served_here_the_bash_reader_serves_the_same():
    """The reader is restated, not shared, so every named payload goes through both (a generated set follows)."""
    both = dict(UNSERVED, **{name: raw for name, (raw, _) in SERVED.items()})
    mine = {name: fast.served(raw) for name, raw in both.items()}
    theirs = {name: _bash_serves(raw) for name, raw in both.items()}
    assert {name: theirs[name] for name in both if mine[name] is not None} == {name: said for name, said in mine.items() if said is not None}
    assert sum(said is not None for said in mine.values()) == len(SERVED)
    assert sorted(name for name in UNSERVED if theirs[name] is not None) == sorted(BASH_ALONE)


def _generated(count=200):
    """Payloads one or two byte edits away from ones a harness sends: the shapes a list written by hand does not think of. No NUL
    among them: bash drops it from what it reads, so there the two readers differ by design (BASH_ALONE)."""
    rng = random.Random(378)
    bases = [SERVED[name][0] for name in ("plain", "offset", "empty path", "drive path", "a response after",
                                          "the prefix a windows host writes")]
    alphabet = b'{}[]":,\\ \t\r\n|/ax0-.e\x01\x7f\xc3'
    made = []
    for _ in range(count):
        raw = bytearray(rng.choice(bases))
        for _ in range(rng.randint(1, 2)):
            at, how = rng.randrange(len(raw)), rng.randrange(4)
            if how == 0:
                del raw[at]
            elif how == 1:
                raw.insert(at, rng.choice(alphabet))
            elif how == 2:
                raw[at] = rng.choice(alphabet)
            else:
                raw[at:at] = raw[at:at + rng.randint(1, 6)]
        made.append(bytes(raw))
    return made


def _bash_serves_each(folder, payloads):
    """_bash_serves for many payloads in one start of bash: {index: (ranged, session id, path)} for those the reader serves."""
    for index, raw in enumerate(payloads):
        (folder / ("p%04d" % index)).write_bytes(raw)
    script = ('source "$1"; n=0; for f in "$2"/p*; do ( hook_payload_try partial_sid_fp < "$f" && printf "%s|%s\\n" "$n" "$HP_INFO" ); '
              'n=$((n+1)); done; true')
    done = subprocess.run([BASH, "-c", script, "bash", (SCRIPTS / "_hook_payload.sh").as_posix(), folder.as_posix()],
                          capture_output=True, timeout=900, env=dict(os.environ, HOOK_DISPATCHER_STDIN_EOF="1"))
    assert done.returncode == 0, done.stderr
    served = {}
    for line in done.stdout.decode("latin-1").split("\n"):
        if line:
            index, ranged, sid, path = line.split("|", 3)
            served[int(index)] = (ranged == "1", sid, path)
    return served


def test_generated_payloads_are_served_the_same_by_both_readers(tmp_path):
    payloads = _generated()
    mine = {index: fast.served(raw) for index, raw in enumerate(payloads) if fast.served(raw) is not None}
    assert mine == _bash_serves_each(tmp_path, payloads)
    assert 20 <= len(mine) <= len(payloads) - 20            # the control: the set holds payloads of both kinds


# --- the gate -------------------------------------------------------------------------------------------------------------------

def test_the_gate_hint_is_the_launchers_own_list():
    text = (SCRIPTS / "context-reads-gate.sh").read_text(encoding="utf-8")
    line = next(row for row in text.splitlines() if "*core/config*" in row)
    assert tuple(part.replace("\\ ", " ") for part in re.findall(r"\*((?:\\ |[^*|)\s])+)\*", line)) == fast._HINT
    assert "//\\\\//}" in text        # and it reads a backslash as a slash first, as gate() does


def test_the_gate_hint_here_answers_as_the_launchers_own_function_does(tmp_path):
    """fast._hinted against _in_scope_hint as context-reads-gate.sh writes it, both ways, for every way a path is written. The
    function is run from a file: a script handed to bash as an argument is re-parsed by the msys runtime on a Windows box."""
    text = (SCRIPTS / "context-reads-gate.sh").read_text(encoding="utf-8")
    function = re.search(r"^_in_scope_hint\(\) \{\n.*?^\}\n", text, re.M | re.S).group(0)
    paths = {"C:", "C:x", "/", "a.md", "./a.md", "../a.md", "/repo/a/..", "/repo/a/.", "/repo/readme.md", "C:/repo/readme.md", ":/x", "/:/x", "x:",
             "/repo/a b/read me.v2.md", "/repo/.hidden/a.b/c", "C:/repo/a:b/readme.md", "/repo/a~1/readme.md"}
    for word in fast._HINT[:5] + ("product/src",):
        head, _, tail = word.rpartition("/")
        for form in (word, word.upper(), word.title(), head + "//" + tail, head + "/./" + tail, head + "/x/../" + tail, head + "./" + tail,
                     head + " /" + tail, word[:6] + "~1", head + "::$DATA/" + tail):
            for root in ("/repo/", "C:/repo/", "c:/Repo/", "repo/", "//?/C:/repo/", ""):
                paths |= {root + form + "/a.md", (root + form + "/a.md").replace("/", "\\")}
    paths = sorted(paths)
    script = tmp_path / "hint.sh"
    script.write_bytes((function + 'while IFS= read -r p; do if _in_scope_hint "$p"; then echo 1; else echo 0; fi; done\n').encode("utf-8"))
    done = subprocess.run([BASH, script.as_posix()], input=("\n".join(paths) + "\n").encode("utf-8"), capture_output=True, timeout=120)
    assert done.returncode == 0, done.stderr
    launcher = [row == "1" for row in done.stdout.decode("utf-8").split("\n")[:-1]]
    assert len(launcher) == len(paths)
    here = [fast._hinted(path) for path in paths]
    assert here == launcher, [path for path, a, b in zip(paths, here, launcher) if a != b][:8]
    assert 20 <= sum(launcher) <= len(paths) - 5              # the control: the list holds paths of both kinds


@pytest.fixture
def project(tmp_path):
    """A scratch project holding the real gate launcher and the reader it sources."""
    scripts = tmp_path / "core" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("context-reads-gate.sh", "_hook_payload.sh"):
        shutil.copyfile(SCRIPTS / name, scripts / name)
    return tmp_path


def _launch(project, raw):
    """The launcher as a real call starts it: under pytest its first line leaves the sentinel alone ()."""
    env = {k: v for k, v in os.environ.items() if k != "PYTEST_CURRENT_TEST"}
    done = subprocess.run([BASH, (project / "core" / "scripts" / "context-reads-gate.sh").as_posix()], input=raw, capture_output=True,
                          timeout=120, env=dict(env, CLAUDE_PROJECT_DIR=str(project), HOOK_DISPATCHER_STDIN_EOF="1"))
    return done.returncode, done.stdout, done.stderr


def _tree(root):
    """Every folder and file under root, a file with its bytes."""
    return {p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None for p in root.rglob("*")}


@pytest.mark.parametrize("name", ["plain", "offset", "ranged hint path", "empty path", "drive path", "a response after"])
def test_where_the_gate_answers_the_launcher_says_and_leaves_the_same(project, name):
    raw = SERVED[name][0]
    sentinel = project / "core" / "logs" / "hook-fires" / "context-reads-gate"
    stdout, commit, unlike = fast.gate(raw, str(project), {})
    assert unlike() == "sentinel(missing)"
    before = _tree(project)
    assert _launch(project, raw) == (0, stdout, b"") and stdout == b""
    # the launcher leaves nothing but its fire file: on a box that answers, the child does not start and anything more would stop
    assert _tree(project) == {**before, "core/logs": None, "core/logs/hook-fires": None, "core/logs/hook-fires/context-reads-gate": b""}
    assert sentinel.stat().st_size == 0 and unlike() == ""
    sentinel.write_bytes(b"x")
    assert unlike() == "sentinel(size:1)"
    sentinel.write_bytes(b"")
    os.utime(sentinel, (time.time() - 600, time.time() - 600))
    assert unlike().startswith("sentinel(old:")
    commit()                                               # an empty file made empty again must still read as just fired
    assert sentinel.stat().st_size == 0 and unlike() == ""
    sentinel.unlink()
    commit()
    assert sentinel.stat().st_size == 0 and unlike() == ""


def test_the_gate_leaves_to_the_child_every_read_it_may_refuse():
    assert fast.gate(SERVED["hint path"][0], "/nowhere", {}) is None
    assert fast.gate(_payload("C:\\\\r\\\\.claude\\\\skills\\\\x\\\\SKILL.md"), "/nowhere", {}) is None
    for path in ("/repo/CORE/CONFIG/x.md", "/repo/core//config/x.md", "/repo/core/x/../config/x.md", "x.md", "/repo/core./config/x.md",
                 "/repo/core /config/x.md", "/repo/CONVEN~1/x.md", "/repo/core::$INDEX_ALLOCATION/config/x.md"):
        raw = _payload(path)                                                # written another way, still the child's to answer
        assert fast.served(raw) is not None and fast.gate(raw, "/nowhere", {}) is None, path
    assert {name: fast.gate(raw, "/nowhere", {}) for name, raw in UNSERVED.items()} == dict.fromkeys(UNSERVED)


def test_the_gate_commit_makes_the_folder_the_launchers_first_line_makes(project):
    commit, unlike = fast.gate(SERVED["plain"][0], str(project), {})[1:]
    assert not (project / "core" / "logs").exists()
    commit()
    assert unlike() == ""


def test_the_gate_takes_only_a_fire_after_its_own_call_for_the_childs(project):
    sentinel = project / "core" / "logs" / "hook-fires" / "context-reads-gate"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_bytes(b"")
    os.utime(sentinel, (time.time() - 10, time.time() - 10))             # another call's fire, ten seconds before this call
    commit, unlike = fast.gate(SERVED["plain"][0], str(project), {})[1:]
    assert unlike().startswith("sentinel(old:")
    commit()
    assert unlike() == ""


def test_the_gate_commit_goes_on_where_the_file_cannot_be_left_as_the_launcher_does(project):
    (project / "core" / "logs").write_bytes(b"")                           # a file where the folder would be
    commit, unlike = fast.gate(SERVED["plain"][0], str(project), {})[1:]
    commit()
    assert unlike() == "sentinel(missing)" and _launch(project, SERVED["plain"][0]) == (0, b"", b"")


# --- the scope memo -------------------------------------------------------------------------------------------------------------

def _world(tmp_path):
    """A project with two agents, one session folder and a world: (its root, the scope a start of context-reads.py would build
    there, the session's folder, the places that scope was worked out from)."""
    if not str(tmp_path).isascii():
        pytest.skip("a scratch path the bash reader does not serve")
    root = tmp_path / "proj"
    agent = root / "agents" / "a1"
    session = agent / "sessions" / SID
    session.mkdir(parents=True)
    (root / "agents" / "b2").mkdir()
    (agent / "local-paths.conf").write_text("WORLD_PATH=one\n", encoding="utf-8")
    (root / "core" / "config" / "conventions").mkdir(parents=True)
    for name in ("world", "product"):
        (tmp_path / name).mkdir()
    scope = {"project_root": str(root), "world_dir": str(tmp_path / "world"), "agent_dir": str(agent), "agent_name": "a1",
             "agent_write_roots": [str(tmp_path / "product")]}
    watch = [str(root / "agents"), str(agent / "local-paths.conf"), str(session / "binding.yaml"), str(root / ".mind-data")]
    return root, scope, session, watch


def _kept(tmp_path):
    """A world with a memo the reader is served from: left by one start and confirmed by a second, a minute on (and a second
    more: the clock a start reads can stand a moment behind the time the file was given)."""
    root, scope, session, watch = _world(tmp_path)
    fast.keep(str(root), SID, scope, str(session), watch)
    fast.keep(str(root), SID, scope, str(session), watch, now=time.time() + fast.RENEW_S + 1)
    return root, scope, session


def test_a_memo_is_read_back_while_nothing_it_was_worked_out_from_has_changed(tmp_path):
    root, scope, session = _kept(tmp_path)
    memo = fast.load(str(root), SID, FLAG)
    assert (memo["scope"], memo["session_dir"], [row[1] for row in memo["watched"]]) == (scope, str(session), ["d", "f", "-", "-"])
    assert fast.load(str(root), SID, FLAG, now=time.time() + fast.TTL_S - 30) is not None
    assert fast.TTL_S == 15 * 60        # the figure core/config/conventions/hook-dispatcher.md gives


def _memo(root):
    return json.loads(Path(root, *fast.MEMO_DIR, SID).read_bytes())["memo"]


def test_a_memo_is_served_only_once_a_second_start_a_minute_on_built_the_same(tmp_path):
    root, scope, session, watch = _world(tmp_path)
    path = Path(root, *fast.MEMO_DIR, SID)

    def later():                          # what a start a minute on, and a second more, calls now
        return time.time() + fast.RENEW_S + 1

    fast.keep(str(root), SID, scope, str(session), watch)
    first = path.read_bytes()
    assert _memo(root)["confirmed"] is False and fast.load(str(root), SID, FLAG) is None      # one start: left, not served
    fast.keep(str(root), SID, dict(scope, agent_name="b2"), str(session), watch, now=later() - 5)
    assert path.read_bytes() == first                                        # under a minute old: left as it is, whatever came
    fast.keep(str(root), SID, scope, str(session), watch, now=later())
    assert _memo(root)["confirmed"] is True and fast.load(str(root), SID, FLAG) is not None
    # Another scope beside places that read the same is what a place changed between a start's working out and its look leaves.
    # It is not served until one more start, a minute on, built that scope again.
    moved = dict(scope, world_dir=str(tmp_path / "product"))
    fast.keep(str(root), SID, moved, str(session), watch, now=later())
    assert (_memo(root)["scope"], _memo(root)["confirmed"]) == (moved, False) and fast.load(str(root), SID, FLAG) is None
    fast.keep(str(root), SID, moved, str(session), watch, now=later())
    assert _memo(root)["confirmed"] is True and fast.load(str(root), SID, FLAG)["scope"] == moved
    (root / "agents" / "c3").mkdir()                                         # the same scope beside a place that reads differently
    fast.keep(str(root), SID, moved, str(session), watch, now=later())
    assert _memo(root)["confirmed"] is False
    fast.keep(str(root), SID, moved, str(session), watch, now=later())
    assert _memo(root)["confirmed"] is True
    fast.keep(str(root), SID, moved, str(session.parent), watch, now=later())       # or another folder for the session
    assert _memo(root)["confirmed"] is False
    fast.keep(str(root), SID, moved, str(session), watch, now=later())
    assert _memo(root)["confirmed"] is False                                 # held against that one, this is new again
    fast.keep(str(root), SID, moved, str(session), watch, now=later())
    assert _memo(root)["confirmed"] is True
    ahead = time.time() + 600                                                # a memo that carries a time still to come
    os.utime(path, (ahead, ahead))
    fast.keep(str(root), SID, moved, str(session), watch)
    assert _memo(root)["confirmed"] is False
    for unread in (b"{", b"[]", fast._body([])):                             # and one that cannot be read, or is no memo
        path.write_bytes(unread)
        fast.keep(str(root), SID, moved, str(session), watch, now=later())
        assert _memo(root)["confirmed"] is False, unread
    assert fast.young(str(root), SID) and not fast.young(str(root), SID, now=later())        # just left: young now, not a minute on
    for ahead, young in ((1, True), (10, False)):                            # dated a second ahead it is young still, ten is not
        os.utime(path, (time.time() + ahead, time.time() + ahead))
        assert fast.young(str(root), SID) is young, ahead
    path.write_bytes(b"{")                                                   # a file that cannot be read is never left as it is
    assert not fast.young(str(root), SID)


def _conf_changed_in_place(root, session):
    conf = root / "agents" / "a1" / "local-paths.conf"
    was = conf.stat()
    conf.write_text("WORLD_PATH=two\n", encoding="utf-8")        # the same length
    os.utime(conf, ns=(was.st_atime_ns, was.st_mtime_ns))       # and the same time: only the bytes tell


CHANGES = {
    "a conf changed in place": _conf_changed_in_place,
    "a conf removed": lambda root, session: (root / "agents" / "a1" / "local-paths.conf").unlink(),
    "an agent folder added": lambda root, session: (root / "agents" / "c3").mkdir(),
    "an agent folder removed": lambda root, session: (root / "agents" / "b2").rmdir(),
    "a binding written": lambda root, session: (session / "binding.yaml").write_text("agent: a1\n", encoding="utf-8"),
    "a paths override folder made": lambda root, session: (root / ".mind-data").mkdir(),
    "the session folder removed": lambda root, session: session.rmdir(),
    "the world folder removed": lambda root, session: (root.parent / "world").rmdir(),
}


@pytest.mark.parametrize("name", sorted(CHANGES))
def test_a_memo_is_declined_once_a_place_it_was_worked_out_from_reads_differently(tmp_path, name):
    root, _, session = _kept(tmp_path)
    assert fast.load(str(root), SID, FLAG) is not None
    CHANGES[name](root, session)
    assert fast.load(str(root), SID, FLAG) is None


def test_a_memo_is_declined_when_it_is_not_this_calls_to_trust(tmp_path):
    root, _, _ = _kept(tmp_path)
    path = Path(root, *fast.MEMO_DIR, SID)
    good, now = path.read_bytes(), time.time()
    assert fast.load(str(root), SID, {}) is None and fast.load(str(root), SID, {fast.PATHS_FROM_FILES: "0"}) is None
    assert fast.load(str(root), SID, FLAG, now=now + fast.TTL_S + 30) is None       # too old
    assert fast.load(str(root), SID, FLAG, now=now - 30) is None                    # written after now
    assert fast.load(str(root), OTHER, FLAG) is None                                # none for that session
    path.with_name(OTHER).write_bytes(good)
    assert fast.load(str(root), OTHER, FLAG) is None                                # another session's memo under this name
    held = json.loads(good)["memo"]
    scope = held["scope"]
    odd = [dict(held, v=2), dict(held, confirmed=False), dict(held, confirmed=1), {k: v for k, v in held.items() if k != "confirmed"},
           dict(held, scope=dict(scope, agent_name="")), dict(held, scope=dict(scope, agent_write_roots="x")),
           dict(held, scope=dict(scope, world_dir=7))]
    mixed = good.replace(b'"agent_name":"a1"', b'"agent_name":"b2"')          # a line no start wrote: its checksum is another line's
    for bad in [b"", b"{", b"[]", fast._body([]), mixed] + [fast._body(memo) for memo in odd]:
        path.write_bytes(bad)
        assert bad != good and fast.load(str(root), SID, FLAG) is None, bad[:60]
    path.write_bytes(fast._body(dict(held, scope=dict(scope, agent_name="b2"))))
    assert fast.load(str(root), SID, FLAG) is not None                              # the same parts under their own checksum: a memo
    path.write_bytes(good + b"\n\n")
    assert fast._body(held) == good and fast.load(str(root), SID, FLAG) is not None  # the control: the good line, line ends after it


def test_a_folder_reads_the_same_whatever_order_its_names_come_in(tmp_path, monkeypatch):
    for name in ("b", "a", "c"):
        (tmp_path / name).mkdir()
    first, real = fast._seen(str(tmp_path)), os.listdir
    monkeypatch.setattr(os, "listdir", lambda path: list(reversed(real(path))))
    assert first[:2] == ["d", 5] and fast._seen(str(tmp_path)) == first


def test_only_a_session_id_names_a_memo(tmp_path):
    root, scope, session, watch = _world(tmp_path)
    for sid in ("", "x", "../" + SID, SID.replace("-", "_"), SID + "0", SID[:-1] + "g", SID[:-4] + "----"):
        fast.keep(str(root), sid, scope, str(session), watch)
    assert not Path(root, *fast.MEMO_DIR).exists()
    fast.keep(str(root), SID, scope, str(session), watch)
    assert [entry.name for entry in Path(root, *fast.MEMO_DIR).iterdir()] == [SID]


def test_a_memo_is_rewritten_without_being_empty_or_holding_a_piece_of_the_old_one_on_the_way(tmp_path, monkeypatch):
    path, cuts, real = tmp_path / "memo", [], os.ftruncate
    monkeypatch.setattr(os, "ftruncate", lambda fd, size: (cuts.append((size, path.read_bytes())), real(fd, size))[1])
    was = b""
    for body in (b'{"a":1}\n', b'{"a":1}\n', b"{}\n", b'{"a":[1,2,3]}\n'):
        fast._rewrite(str(path), body)
        assert (path.read_bytes(), cuts.pop()) == (body, (len(body), body + b"\n" * (len(was) - len(body)))) and not cuts
        was = body


# --- the recorder ---------------------------------------------------------------------------------------------------------------

def _scope(scope):
    return engine.Scope(Path(scope["project_root"]), Path(scope["world_dir"]), Path(scope["agent_dir"]), scope["agent_name"],
                        tuple(scope["agent_write_roots"]))


def _held(scope):
    header, full, part = engine.peek_tracker(_scope(scope), SID)
    return header, sorted(full), sorted(part)


def test_the_recorder_leaves_what_the_engine_call_of_the_child_leaves(tmp_path):
    root, scope, _ = _kept(tmp_path)
    norm, short = engine.normalize_path, SID[:8]
    inside, ranged = root / "core" / "config" / "conventions" / "x.md", root / "core" / "config" / "conventions" / "y.md"
    product, scratch = tmp_path / "product" / "src" / "a.py", root / "agents" / "a1" / "temp" / "clone" / "f.py"
    outside = tmp_path / "elsewhere" / "z.txt"

    def answer(path, **keys):
        said = fast.record(_for(path, **keys), str(root), FLAG)
        assert said is not None and said[0] == b""
        return said[1], said[2]

    commit, unlike = answer(inside)
    assert unlike() == "tracker(missing,%s)" % short
    commit()
    assert (_held(scope), unlike()) == ((SID, [norm(inside)], []), "")
    commit, unlike = answer(ranged, inside=',"limit":5')
    assert unlike() == "tracker(lacks-partial,%s)" % short
    commit()
    assert (_held(scope), unlike()) == ((SID, [norm(inside)], [norm(ranged)]), "")
    commit, unlike = answer(ranged)
    assert unlike() == "tracker(lacks-full,%s)" % short
    commit()
    assert (_held(scope), unlike()) == ((SID, sorted([norm(inside), norm(ranged)]), []), "")
    for path in (product, scratch, tmp_path / "world" / "conventions" / "c.md", inside.parent / ".." / "conventions" / "w.md"):
        commit, unlike = answer(path)
        commit()
        assert unlike() == "" and norm(path) in _held(scope)[1]
    before = _held(scope)
    commit, unlike = answer(outside)
    commit()
    assert (_held(scope), unlike()) == (before, "")
    tracker = engine.tracker_path(_scope(scope), SID)
    with open(tracker, "a", encoding="utf-8") as fh:
        fh.write(engine.PROVENANCE_PREFIX + "x\n")
    assert _held(scope) == before                            # a provenance line is not a path that was read
    with open(tracker, "a", encoding="utf-8") as fh:
        fh.write(norm(outside) + "\n")
    assert unlike() == "tracker(has-unexpected,%s)" % short
    tracker.write_text(tracker.read_text(encoding="utf-8").replace(SID, OTHER, 1), encoding="utf-8")
    assert answer(inside)[1]() == "tracker(header,%s)" % short
    assert tracker.exists() and engine.peek_tracker(_scope(scope), SID)[0] == OTHER            # a look leaves another session's file
    assert engine.read_tracker_split(_scope(scope), SID) == (set(), set()) and not tracker.exists()     # the engine's own read clears it


def test_the_recorder_looks_again_before_it_calls_a_tracker_unlike(tmp_path, monkeypatch):
    root, scope, _ = _kept(tmp_path)
    inside, other = (root / "core" / "config" / "conventions" / name for name in ("x.md", "y.md"))
    pauses, short, real = [], [], engine.peek_tracker
    monkeypatch.setattr(fast.time, "sleep", pauses.append)
    monkeypatch.setattr(engine, "peek_tracker", lambda *args, **keys: short.pop() if short else real(*args, **keys))
    commit, unlike = fast.record(_for(inside), str(root), FLAG)[1:]
    commit()
    assert (unlike(), pauses) == ("", [])                                    # as expected at the first look: no second one
    short.append((SID, set(), set()))                                       # a look that fell into another call's write
    assert (unlike(), pauses, short) == ("", [fast.RELOOK_S], [])
    unlike = fast.record(_for(other), str(root), FLAG)[2]                   # a record that never came
    assert (unlike(), pauses) == ("tracker(lacks-full,%s)" % SID[:8], [fast.RELOOK_S] * 2)
    with open(engine.tracker_path(_scope(scope), SID), "a", encoding="utf-8") as fh:
        fh.write(engine.PARTIAL_PREFIX + engine.normalize_path(inside) + "\n")
    unlike = fast.record(_for(inside), str(root), FLAG)[2]
    assert (unlike(), pauses) == ("", [fast.RELOOK_S] * 2)                  # a ranged read of the same file in one message leaves that


def test_the_recorder_declines_what_it_cannot_show(tmp_path):
    root, _, session = _kept(tmp_path)
    inside = root / "core" / "config" / "conventions" / "x.md"
    assert fast.record(_for(inside), str(root), FLAG) is not None                           # the control
    assert hi.ANSWERERS["context-reads-record"][1](_for(inside), str(root), dict(FLAG)) is not None     # and through its adapter
    odd, memo = "not-a-session-id", Path(root, *fast.MEMO_DIR, SID)
    memo.with_name(odd).write_bytes(fast._body(dict(json.loads(memo.read_bytes())["memo"], sid=odd)))
    assert fast.load(str(root), odd, FLAG) is not None                                      # only the shape of the name is in the way
    assert fast.record(_payload(""), str(root), FLAG) == (b"", None, None)                  # nothing to record: the launcher leaves
    assert fast.record(_for(inside), str(root), {}) is None                                 # paths may come from the environment
    assert fast.record(_for(inside, sid="not-a-session-id"), str(root), FLAG) is None
    assert fast.record(_payload("notes/a.txt"), str(root), FLAG) is None                    # relative: the child's folder decides
    assert fast.record(_for(inside), str(tmp_path / "other-project"), FLAG) is None         # no memo there
    assert {name: fast.record(raw, str(root), FLAG) for name, raw in UNSERVED.items()} == dict.fromkeys(UNSERVED)
    (session / "binding.yaml").write_text("agent: a1\n", encoding="utf-8")
    assert fast.record(_for(inside), str(root), FLAG) is None                               # the memo no longer holds


def test_the_recorder_runs_where_the_dispatcher_runs_with_no_site_packages(tmp_path):
    root, _, _ = _kept(tmp_path)
    raw = tmp_path / "payload.json"
    raw.write_bytes(_for(root / "core" / "config" / "conventions" / "x.md"))
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import _context_reads_fast as fast; "
            "said = fast.record(open(sys.argv[3], 'rb').read(), sys.argv[2], {'HOOK_PATHS_FROM_FILES': '1'}); said[1](); "
            "print(said[2]() == '', sorted(set(sys.modules) & {'yaml', '_paths', 'dataclasses', 'inspect', 'typing', 'site'}))")
    done = subprocess.run([sys.executable, "-S", "-c", code, str(SCRIPTS), str(root), str(raw)], capture_output=True, text=True, timeout=120)
    assert (done.returncode, done.stdout.split(), done.stderr) == (0, ["True", "[]"], "")


@pytest.mark.parametrize("name,missing", [("context-reads-gate", "sentinel(missing)"), ("context-reads-record", "tracker(missing,%s)" % SID[:8])])
def test_the_dispatchers_comparison_reads_the_files_by_what_each_answerer_says(tmp_path, name, missing):
    """Through Ask.compare, which hands over the child's result: the tests above call the same functions with nothing."""
    root, notes = _kept(tmp_path)[0], []
    (root / "core" / "logs").mkdir(parents=True, exist_ok=True)
    spec = {"command": hi.ANSWERERS[name][0], "in_process": name, "answers_on": []}
    for left in (False, True):
        ask = hi.Ask(spec, _for(root / "core" / "config" / "conventions" / "x.md") if name.endswith("record") else SERVED["plain"][0], str(root), dict(FLAG),
                     "parallel", notes)
        if left:                              # what the child would have left, by the answer's own commit
            ask.commit()
        res = hd.ChildResult(spec["command"], 5)
        res.code, res.stdout, res.stderr = 0, b"", b""
        ask.compare(res, notes)
    tally = {f.name.rsplit(".", 1)[1]: f.stat().st_size for f in (root / "core" / "logs" / "hook-soak").iterdir()}
    assert tally == {"mismatch": 1, "match": 1} and [n["detail"].rsplit("files unlike: ", 1)[1] for n in notes] == [missing]


CLI = ("context-reads.py", "context_reads.py", "_context_reads_fast.py", "_paths.py", "_path_roots.py")
LAUNCHER = ("context-reads-record.sh", "_hook_eval.sh", "_hook_payload.sh", "_paths.sh", "_platform.sh", "_python_launcher.sh",
            "session-binding-read.sh", "_session_binding.py")


def _scratch_cli(tmp_path):
    """(root, the session's folder, the scripts folder) of a scratch project that holds its own copy of context-reads.py."""
    root, _, session, _ = _world(tmp_path)
    scripts = root / "core" / "scripts"
    scripts.mkdir()
    for name in CLI:
        shutil.copyfile(SCRIPTS / name, scripts / name)
    return root, session, scripts


def _start(root, sid, target, command="record", **env):
    """A start of the scratch project's own context-reads.py record, the way its launcher starts it. A module the copy does not
    hold comes from this tree."""
    clean = {k: v for k, v in os.environ.items() if k not in hd.PATH_ENV_NAMES and not k.startswith(("MIND_", "HOOK_"))}
    clean.update(STORAGE_BACKEND="local", PYTHONPATH=str(SCRIPTS), **env)
    return subprocess.run([sys.executable, str(root / "core" / "scripts" / "context-reads.py"), command, "--session-id", sid, str(target)],
                          env=clean, capture_output=True, text=True, timeout=300)


def _a_minute_on(memo):
    """Give the memo the time of one left RENEW_S ago and more: what the next start has to find before it confirms it."""
    then = time.time() - fast.RENEW_S - 5
    os.utime(memo, (then, then))


def test_a_start_of_the_script_leaves_the_memo_and_an_answer_built_on_it_agrees_with_that_start(tmp_path):
    root, session, scripts = _scratch_cli(tmp_path)
    world, product = tmp_path / "world", tmp_path / "product"
    (root / "agents" / "a1" / "local-paths.conf").write_text("WORLD_PATH=%s\nMETA_PATH=%s\nAGENT_WRITE_PATH=%s\n" % (
        world.as_posix(), (tmp_path / "meta").as_posix(), product.as_posix()), encoding="utf-8")
    first, second, third = (root / "core" / "config" / "conventions" / name for name in ("x.md", "y.md", "z.md"))
    memo, told = Path(root, *fast.MEMO_DIR, SID), {"MIND_AGENT": "a1", "HOOK_PATHS_FROM_FILES": "1"}

    done = _start(root, SID, first, MIND_AGENT="a1")
    assert (done.returncode, done.stdout, memo.exists()) == (0, "", False), done.stderr    # no word from a dispatcher: no memo
    done = _start(root, SID, first, **told)
    assert (done.returncode, memo.exists()) == (0, False), done.stderr                     # the session is bound to nobody
    (session / "binding.yaml").write_text("agent: a1\n", encoding="utf-8")
    done = _start(root, SID, first, MIND_AGENT="", HOOK_PATHS_FROM_FILES="1")
    assert (done.returncode, memo.exists()) == (0, False), done.stderr                     # a start with no agent
    (root / "agents" / "b2" / "sessions" / SID).mkdir(parents=True)
    done = _start(root, SID, first, MIND_AGENT="b2", HOOK_PATHS_FROM_FILES="1")
    assert (done.returncode, memo.exists()) == (0, False), done.stderr                     # an agent the session is not bound to
    done = _start(root, OTHER, first, **told)
    assert (done.returncode, memo.with_name(OTHER).exists()) == (0, False), done.stderr    # a session with no binding of its own
    done = _start(root, SID, first, **told)
    assert (done.returncode, done.stdout, done.stderr, memo.exists()) == (0, "", "", True)
    assert fast.load(str(root), SID, FLAG) is None                                         # one start: left, not yet served
    _a_minute_on(memo)
    done = _start(root, SID, first, **told)
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")                      # a second start, a minute on, built the same

    kept = fast.load(str(root), SID, FLAG)
    assert kept is not None and kept["scope"]["agent_name"] == "a1" and Path(kept["session_dir"]).resolve() == session.resolve()
    assert {p.resolve() for p in (root / "agents", root / "agents" / "a1" / "local-paths.conf", root / "agents" / "b2" / "local-paths.conf",
                                  session / "binding.yaml", root / "agents" / "b2" / "sessions" / SID / "binding.yaml", root / ".mind-data",
                                  root / ".mind-data" / ".env.local", scripts / "_paths.py", scripts / "context_reads.py",
                                  scripts / "context-reads.py", scripts / "_context_reads_fast.py", scripts / "_paths.sh",
                                  scripts / "_platform.sh", scripts / "_session_binding.py",
                                  scripts / "session-binding-read.sh")} <= {Path(row[0]).resolve() for row in kept["watched"]}
    commit, unlike = fast.record(_for(second), str(root), FLAG)[1:]
    commit()
    assert unlike() == ""
    done = _start(root, SID, third, **told)
    assert (done.returncode, done.stderr) == (0, "")
    header, full, part = engine.peek_tracker(fast._scope(engine, kept), SID)
    assert (header, sorted(full), sorted(part)) == (SID, sorted(engine.normalize_path(p) for p in (first, second, third)), [])
    for folder, recorded in ((product / "src", True), (tmp_path / "elsewhere", False)):
        commit, unlike = fast.record(_for(folder / "here.py"), str(root), FLAG)[1:]
        commit()
        assert unlike() == "" and _start(root, SID, folder / "child.py", **told).returncode == 0
        full = engine.peek_tracker(fast._scope(engine, kept), SID)[1]
        assert [engine.normalize_path(folder / name) in full for name in ("here.py", "child.py")] == [recorded, recorded]


def test_a_start_with_no_world_keeps_none_for_it_and_the_answer_still_agrees(tmp_path):
    root, session, _ = _scratch_cli(tmp_path)
    (root / "agents" / "a1" / "local-paths.conf").write_text("AGENT_WRITE_PATH=%s\n" % (tmp_path / "product").as_posix(), encoding="utf-8")
    (session / "binding.yaml").write_text("agent: a1\n", encoding="utf-8")
    first, second = (root / "core" / "config" / "conventions" / name for name in ("x.md", "y.md"))
    memo = Path(root, *fast.MEMO_DIR, SID)
    assert _start(root, SID, first, MIND_AGENT="a1", HOOK_PATHS_FROM_FILES="1").returncode == 0 and memo.exists()
    _a_minute_on(memo)
    done = _start(root, SID, first, MIND_AGENT="a1", HOOK_PATHS_FROM_FILES="1")
    kept = fast.load(str(root), SID, FLAG)
    assert done.returncode == 0 and kept is not None and kept["scope"]["world_dir"] is None, done.stderr
    assert fast._scope(engine, kept).world_dir is None
    commit, unlike = fast.record(_for(second), str(root), FLAG)[1:]
    commit()
    assert unlike() == "" and _start(root, SID, first, MIND_AGENT="a1", HOOK_PATHS_FROM_FILES="1").returncode == 0
    assert sorted(engine.peek_tracker(fast._scope(engine, kept), SID)[1]) == sorted(engine.normalize_path(p) for p in (first, second))


def _bound(tmp_path):
    """A scratch project whose session is bound to a1: (root, the session's memo, a file to record, what a dispatcher tells)."""
    root, session, _ = _scratch_cli(tmp_path)
    (root / "agents" / "a1" / "local-paths.conf").write_text("AGENT_WRITE_PATH=%s\n" % (tmp_path / "product").as_posix(), encoding="utf-8")
    (session / "binding.yaml").write_text("agent: a1\n", encoding="utf-8")
    return (root, Path(root, *fast.MEMO_DIR, SID), root / "core" / "config" / "conventions" / "x.md",
            {"MIND_AGENT": "a1", "HOOK_PATHS_FROM_FILES": "1"})


def test_a_start_leaves_a_memo_under_a_minute_old_as_it_is_and_renews_and_confirms_an_older_one(tmp_path):
    root, memo, target, told = _bound(tmp_path)
    assert not fast.young(str(root), SID)
    assert _start(root, SID, target, **told).returncode == 0 and memo.exists() and fast.young(str(root), SID)
    assert json.loads(memo.read_bytes())["memo"]["confirmed"] is False
    for age, renewed in ((fast.RENEW_S - 30, False), (fast.RENEW_S + 30, True)):
        then = time.time() - age
        os.utime(memo, (then, then))
        assert fast.young(str(root), SID) is not renewed
        assert _start(root, SID, target, **told).returncode == 0
        assert (memo.stat().st_mtime > then + 20) is renewed, age
        assert json.loads(memo.read_bytes())["memo"]["confirmed"] is renewed, age     # what a real start wrote, read back, says the same
    assert not fast.young(str(root), OTHER)                                 # no memo of that name


def test_only_a_gate_or_a_record_start_leaves_a_memo_and_each_confirms_the_others(tmp_path):
    root, memo, target, told = _bound(tmp_path)
    assert (_start(root, SID, target, command="invalidate", **told).returncode, memo.exists()) == (0, False)
    assert (_start(root, SID, target, command="gate", **told).returncode, memo.exists()) == (0, True)
    _a_minute_on(memo)
    assert _start(root, SID, target, **told).returncode == 0 and json.loads(memo.read_bytes())["memo"]["confirmed"] is True


def test_a_start_that_is_told_no_session_leaves_no_memo_and_still_records(tmp_path):
    root, memo, target, told = _bound(tmp_path)
    (root / "agents" / "a1" / "session").mkdir(exist_ok=True)
    assert _start(root, "", target, **told).returncode == 0
    assert not memo.parent.exists() or list(memo.parent.iterdir()) == []
    assert "conventions/x.md" in (root / "agents" / "a1" / "session" / "context-reads.txt").read_text(encoding="utf-8")


# --- the word from the dispatcher -----------------------------------------------------------------------------------------------

def test_children_are_told_when_nothing_in_the_dispatchers_environment_names_an_agent_or_a_path(tmp_path, monkeypatch):
    told = []

    def child(command, project_dir, payload, timeout, env):
        told.append(env.get(fast.PATHS_FROM_FILES))
        res = hd.ChildResult(command, timeout)
        res.code, res.stdout = 0, b""
        return res

    monkeypatch.setattr(hd, "run_child", child)
    registry = {"schema": 1, "hooks": {"PreToolUse": [{"matcher": "Read", "hooks": [{"type": "command", "command": "true", "timeout": 5}]}]}}
    payload = json.dumps({"session_id": SID, "tool_name": "Read", "tool_input": {"file_path": "/x"}}).encode()
    plain = {"CLAUDE_PROJECT_DIR": str(tmp_path), "PATH": os.environ["PATH"]}

    def call(**more):
        del told[:]
        hd.dispatch("pre", payload, registry, dict(plain, **more))
        return list(told)

    assert (call(), call(MIND_AGENT=""), call(UNRELATED="x")) == (["1"], ["1"], ["1"])
    assert {name: call(**{name: "x"}) for name in hd.PATH_ENV_NAMES} == dict.fromkeys(hd.PATH_ENV_NAMES, [None])
    assert call(MIND_SID="s", HOOK_PATHS_FROM_FILES="1") == [None]          # a word inherited from outside is not passed on


def test_one_name_carries_the_word_from_the_dispatcher_to_the_script():
    assert 'env["%s"] = "1"' % fast.PATHS_FROM_FILES in (SCRIPTS / "hook_dispatch.py").read_text(encoding="utf-8")
    assert 'os.environ.get("%s") == "1"' % fast.PATHS_FROM_FILES in (SCRIPTS / "context-reads.py").read_text(encoding="utf-8")


def test_every_name_the_resolvers_read_from_the_environment_is_on_the_dispatchers_list_or_is_not_a_path():
    """A new MIND_ name in _paths.py or _paths.sh has to be put on one side: PATH_ENV_NAMES (it can move a scope, so a call whose
    environment sets it is never answered from a memo), or not_a_path below (it cannot)."""
    not_a_path = {"MIND_GIT_AVAILABLE", "MIND_LOG_CAP_BYTES", "MIND_LOG_CAP_KEEP_LINES", "MIND_SHELL", "MIND_SKIP_PLATFORM_MEMO",
                  "MIND_SKIP_PY_SHIM"}
    names = set()
    for name in ("_paths.py", "_paths.sh"):
        names |= set(re.findall(r"\bMIND_[A-Z0-9_]+\b", (SCRIPTS / name).read_text(encoding="utf-8")))
    assert {"MIND_AGENT", "MIND_WORLD"} <= names                             # the control: the scan reads names at all
    assert names - set(hd.PATH_ENV_NAMES) == not_a_path
    # WORLD_DIR, META_DIR, AGENT_DIR and PROJECT_ROOT are no inputs: _paths.sh sets each of them before it reads it.
    shell = {"AGENT_WRITE_PATH", "META_PATH", "WORLD_PATH"}
    text = (SCRIPTS / "_paths.sh").read_text(encoding="utf-8")
    assert {name for name in shell if not re.search(r"\$\{%s[:}]" % name, text)} == set()      # each is a name the shell resolver reads
    assert names & set(hd.PATH_ENV_NAMES) | shell == set(hd.PATH_ENV_NAMES)                   # and the list is those names, no other


def _launcher_project(tmp_path):
    """(root, the session's folder) of a scratch project that runs the real record launcher: a1 bound to the session, its world,
    meta and write root under tmp_path."""
    root, session, scripts = _scratch_cli(tmp_path)
    for name in LAUNCHER:
        shutil.copyfile(SCRIPTS / name, scripts / name)
    (root / "agents" / "a1" / "local-paths.conf").write_text("WORLD_PATH=%s\nMETA_PATH=%s\nAGENT_WRITE_PATH=%s\n" % (
        (tmp_path / "world").as_posix(), (tmp_path / "meta").as_posix(), (tmp_path / "product").as_posix()), encoding="utf-8")
    (session / "binding.yaml").write_text("session_id: %s\nagent: a1\nmode: assistant\nstarted_at: 2026-12-16T00:00:00\nstarted_by: start\n"
                                          % SID, encoding="utf-8")
    return root, session


def _launch_record(root, raw, **env):
    """One run of the scratch project's real record launcher as the dispatcher starts it. The daemon hop is off, as on Windows, and
    the run carries no PYTEST_CURRENT_TEST, as a real call does not: a file the launcher leaves only outside a test run is left."""
    own = ("WORLD_DIR", "META_DIR", "AGENT_DIR", "PROJECT_ROOT", "PYTEST_CURRENT_TEST")
    clean = {k: v for k, v in os.environ.items() if k not in hd.PATH_ENV_NAMES + own and not k.startswith(("MIND_", "HOOK_"))}
    clean.update(STORAGE_BACKEND="local", HOOK_PATHS_FROM_FILES="1", HOOKS_DAEMON_ENABLED="0", HOOK_DISPATCHER_STDIN_EOF="1",
                 PYTHONDONTWRITEBYTECODE="1", CLAUDE_PROJECT_DIR=str(root), PYTHONPATH=str(SCRIPTS), **env)      # a module the copy does not hold: from this tree
    return subprocess.run([BASH, (root / "core" / "scripts" / "context-reads-record.sh").as_posix()], capture_output=True, env=clean,
                          input=raw, timeout=300)


def _launcher_memo(root, **env):
    """(scope, session folder) in the memo one run of the scratch project's real record launcher leaves."""
    memo = Path(root, *fast.MEMO_DIR, SID)
    if memo.exists():
        memo.unlink()
    done = _launch_record(root, _for(root / "core" / "config" / "conventions" / "x.md"), **env)
    assert done.returncode == 0 and memo.exists(), (done.returncode, done.stderr[-300:])
    said = json.loads(memo.read_bytes())["memo"]
    return said["scope"], said["session_dir"]


def test_the_four_names_the_shell_resolver_sets_itself_move_no_scope_when_a_launcher_run_inherits_them(tmp_path):
    root, _ = _launcher_project(tmp_path)
    decoy = (tmp_path / "decoy").as_posix()
    plain = _launcher_memo(root)
    assert plain[0]["agent_name"] == "a1" and Path(plain[0]["world_dir"]).resolve() == (tmp_path / "world").resolve()
    assert _launcher_memo(root, WORLD_DIR=decoy, META_DIR=decoy, AGENT_DIR=decoy, PROJECT_ROOT=decoy) == plain
    assert _launcher_memo(root, MIND_WORLD=decoy) != plain                 # the control: a name on the dispatcher's list moves it


def _put_back(root, tree):
    """Make what is under root an earlier _tree of it again."""
    for path in sorted(root.rglob("*"), reverse=True):        # what is deepest first, so a folder is empty by its turn
        if path.relative_to(root).as_posix() not in tree:
            path.rmdir() if path.is_dir() else path.unlink()
    for name, body in sorted(tree.items()):                    # a folder before what it holds
        (root / name).mkdir(exist_ok=True) if body is None else (root / name).write_bytes(body)


def test_where_the_recorder_answers_the_launcher_leaves_what_the_commit_leaves(tmp_path):
    """On a kind of box that answers, no child starts for the calls the answerer serves: what the real launcher wrote and commit()
    does not would stop being written. Each call is recorded both ways from the same files, by commit() and then by the launcher,
    and the whole trees are compared."""
    root, session = _launcher_project(tmp_path)
    inside, ranged = root / "core" / "config" / "conventions" / "x.md", root / "core" / "config" / "conventions" / "y.md"
    product, outside = tmp_path / "product" / "a.py", tmp_path / "elsewhere" / "z.txt"
    held_files = [ranged, product, tmp_path / "world" / "conventions" / "c.md", tmp_path / "world" / "program.md",
                  root / "agents" / "a1" / "self.md", root / "agents" / "a1" / "temp" / "clone" / "f.py"]
    part_only = inside.with_name("z.md")                    # read in part and never whole, so its entry stays partial
    for path in [inside, outside, part_only] + held_files:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(path.name, encoding="utf-8")
    memo = Path(root, *fast.MEMO_DIR, SID)
    assert _launch_record(root, _for(inside)).returncode == 0
    _a_minute_on(memo)
    assert _launch_record(root, _for(inside)).returncode == 0 and fast.load(str(root), SID, FLAG) is not None
    # the launcher leaves nothing under core/logs but the memo: a file it touched would be there now, and the trees compare only bytes
    assert sorted(p.relative_to(root).as_posix() for p in (root / "core" / "logs").rglob("*")) == [
        "core/logs/context-reads-scope", "core/logs/context-reads-scope/" + SID]
    (session / "body-context-reads.txt").unlink()           # the first call records into no tracker, as after a compaction
    calls = [_for(ranged, inside=',"limit":5'), _for(ranged), _for(ranged), _for(ranged, inside=',"offset":1')]
    calls += [_for(part_only, inside=',"limit":5')] + [_for(path) for path in held_files[1:]] + [_for(outside), _payload("")]
    for raw in calls:
        before = _tree(tmp_path)
        commit = fast.record(raw, str(root), FLAG)[1]
        if commit is not None:
            commit()
        ours = _tree(tmp_path)
        _put_back(tmp_path, before)
        done = _launch_record(root, raw)
        assert (done.returncode, done.stdout, done.stderr) == (0, b"", b""), raw
        assert _tree(tmp_path) == ours, raw
    # the control: the calls wrote what they should have, so the trees above were not alike because nothing happened
    header, full, part = engine.peek_tracker(fast._scope(engine, fast.load(str(root), SID, FLAG)), SID)
    assert (header, sorted(full), sorted(part)) == (SID, sorted(engine.normalize_path(p) for p in held_files),
                                                   [engine.normalize_path(part_only)])


def test_the_dispatcher_asks_these_answerers_by_the_names_the_registry_gives(tmp_path):
    notes = []
    for name, raw in (("context-reads-gate", SERVED["plain"][0]), ("context-reads-record", SERVED["empty path"][0])):
        command = hi.ANSWERERS[name][0]
        assert command.endswith("/core/scripts/%s.sh" % name)
        ask = hi.Ask({"command": command, "in_process": name, "answers_on": []}, raw, str(tmp_path), dict(FLAG), "parallel", notes)
        assert (ask.stdout, notes) == (b"", []), name

    def asked(node):
        if isinstance(node, dict):
            return ([node] if "in_process" in node else []) + [hit for value in node.values() for hit in asked(value)]
        return [hit for value in node for hit in asked(value)] if isinstance(node, list) else []

    listed = json.loads((SCRIPTS.parent / "config" / "hook-registry.json").read_text(encoding="utf-8"))
    registry = {entry["in_process"]: entry for entry in asked(listed)}
    # A kind of box goes on the list once its tally allows it (core/config/conventions/hook-dispatcher.md): the gate's did on a Windows
    # desktop on 2026-12-23 (), 6,501 match and no mismatch at version 2. The recorder is still compared everywhere.
    for name, on in (("context-reads-gate", ["windows"]), ("context-reads-record", [])):
        assert (registry[name]["command"], registry[name]["answers_on"]) == (hi.ANSWERERS[name][0], on), name
