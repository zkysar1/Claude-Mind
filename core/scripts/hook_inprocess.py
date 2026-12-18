#!/usr/bin/env python3
# IRREDUCIBLY LOCAL -- per-tool-call hook hot path: the dispatcher imports this under python -S. Standard library only;
# never import _paths here (it needs yaml and writes a warning when no agent is bound), never add a remote hop.
"""Hook dispatcher: a child's answer worked out in the dispatcher's own process.

A registry entry may carry ``"in_process": "<name>"``: the answerer below that can say what that child would print without
starting it. Where starting a process is slow, that start is most of what the child costs.

An answerer is a function ``(payload, project_dir, env) -> None | (stdout bytes, commit, unlike)``:
  - It only reads. ``commit`` (or None) leaves on disk what the child would have left, and is called only when the answer is used.
  - ``unlike`` (or None) is called only where the answer is compared, once the child has ended: it names what the child left on disk
    that ``commit`` would not have left so, or says "".
  - None declines the call and the child is started. An answerer declines whatever it cannot show to be the child's own answer.
  - It speaks for a child that exits 0 and writes nothing to stderr, and for one exact command string: the one beside it in
    ANSWERERS. The same script with an argument is another command.
  - It runs on a thread of its own for at most DEADLINE_S. One that raises or overruns has said nothing: the child is started.

Whether the answer is USED is the registry's word, per kind of box (BOX_KINDS, box_kind): ``"answers_on": ["windows"]``. On a kind the
list does not name, the child runs and answers as ever and what the answerer said is compared with it.

Every asked call adds one byte to core/logs/hook-soak/<name>.v<version>.<kind>.<verdict>, so ``ls -l`` reads the tally:
  answered        the child was not started
  commit-failed   beside answered: something the child would have left on disk may be missing
  match           compared: the same answer, and the same left on disk
  mismatch        compared: not the same. The anomaly log says how long both were, where they part and which file is unlike, never the text
  declined        the answerer left the call to the child
  failed          the answerer raised, overran or gave no answer; under the name "unknown", nothing answers for the entry
  unpaired        compared with a child that failed to start, timed out or exited with neither 0 nor 2
The anomaly log describes the first ROWS of every commit-failed, mismatch and failed tally. Where no tally can be kept it describes none of
them: nothing would end the rows. On Windows two calls that end in one moment can add one byte between them.
A call made by a test run (PYTEST_CURRENT_TEST in its environment) is answered and compared like any other and counted nowhere: the tally
is read as evidence about real calls, and a suite that drives the real dispatcher would fill it with its own.
The version is the answerer's: raise it when what the answerer decides or leaves on disk changes, or when what its launcher leaves changes,
and the tally starts again.

test_hook_inprocess.py holds each answerer against its real launcher, and the registry against ANSWERERS.
"""
import os
import threading

_SCRIPTS = "bash $CLAUDE_PROJECT_DIR/core/scripts/"
BOX_KINDS = ("windows", "posix", "sequential-windows", "sequential-posix")
DEADLINE_S = 2.0
ROWS = 200  # the anomaly log describes this many calls of one tally; the tally counts them all


def _bash_agent_inject(payload, project_dir, env):
    import _bash_inject_fast as fast

    if fast._esc is None:  # a python built without the C modules it stands on
        return None
    try:
        return fast.decide(payload, os.path.join(project_dir, "core", "scripts", "bash-agent-inject.py"), env)
    except fast._Fall:
        return None


# name -> (the one command it answers for, the answerer, its version)
ANSWERERS = {
    "bash-agent-inject": (_SCRIPTS + "bash-agent-inject.sh", _bash_agent_inject, 2),
}


def box_kind(semantics):
    """The kind of box an answer is trusted on: its system, and for the harness that runs its hooks in turn a kind of its own on each."""
    system = "windows" if os.name == "nt" else "posix"
    return "sequential-" + system if semantics == "sequential" else system


def _bounded(work):
    """(value, problem) of ``work()`` on a thread of its own, waited for at most DEADLINE_S. Never raises. The thread of one that
    overran ends with the process."""
    box = {}

    def run():
        try:
            box["value"] = work()
        except BaseException as exc:  # noqa: BLE001 -- a SystemExit too: code written as a hook may end itself
            box["problem"] = type(exc).__name__

    thread = threading.Thread(target=run, daemon=True)
    try:
        thread.start()
    except RuntimeError:  # the system has no thread to give
        return None, "no thread"
    thread.join(DEADLINE_S)
    if thread.is_alive():
        return None, "still running after %ss" % DEADLINE_S
    return box.get("value"), box.get("problem")


def _is_answer(said):
    return isinstance(said, tuple) and len(said) == 3 and isinstance(said[0], bytes) and all(f is None or callable(f) for f in said[1:])


class Ask:
    """One child's answerer asked about one call. ``notes`` is the list of anomalies the dispatcher logs."""

    def __init__(self, spec, payload, project_dir, env, semantics, notes):
        self.command = spec["command"]
        self.stdout = self.commit = self.unlike = None
        self.answers = False
        name, kind = spec["in_process"], box_kind(semantics)
        entry = ANSWERERS.get(name) if isinstance(name, str) else None
        if entry is None or entry[0] != self.command:
            name, entry = "unknown", (None, None, 0)
        self.tally = os.path.join(project_dir, "core", "logs", "hook-soak", "%s.v%d.%s" % (name, entry[2], kind))
        self.counted = not env.get("PYTEST_CURRENT_TEST")
        if entry[1] is None:
            said, problem = None, "nothing answers for this name and command"
        else:
            said, problem = _bounded(lambda: entry[1](payload, project_dir, env))
            if said is not None and not _is_answer(said):
                problem = "no answer: %s" % type(said).__name__
        if problem:
            self._tell(notes, "failed", "in-process-failed", problem)
        elif said is None:
            self._count("declined")
        else:
            self.stdout, self.commit, self.unlike = said
            self.answers = kind in (spec.get("answers_on") or ())

    def _count(self, verdict):
        """Add one to this verdict's tally and say how many it holds now, or 0 when that cannot be done: the tally is evidence, not a
        part of the answer."""
        if not self.counted:
            return 0
        try:
            folder = os.path.dirname(self.tally)
            if not os.path.isdir(os.path.dirname(folder)):
                return 0
            try:
                fh = open("%s.%s" % (self.tally, verdict), "ab")
            except FileNotFoundError:
                os.makedirs(folder, exist_ok=True)
                fh = open("%s.%s" % (self.tally, verdict), "ab")
            with fh:
                fh.write(b".")
                fh.flush()
                return fh.tell()
        except Exception:  # noqa: BLE001
            return 0

    def _tell(self, notes, verdict, kind, detail):
        """Count a verdict somebody has to look at, and describe it in the anomaly log while its tally is short."""
        if 0 < self._count(verdict) <= ROWS:
            notes.append({"command": self.command, "kind": kind, "detail": detail})

    def take(self, notes):
        """The answer, once what the child would have left on disk is there. Never raises: from here on the child may not be started,
        or the call would leave its traces twice."""
        if self.commit is not None:
            problem = _bounded(self.commit)[1]
            if problem:
                self._tell(notes, "commit-failed", "in-process-commit", problem)
        self._count("answered")
        return self.stdout

    def compare(self, res, notes):
        """Count what the started child said, and what it left on disk, beside the answer that was not used."""
        if self.stdout is None:
            return
        if res.spawn_error is not None or res.timed_out or res.code not in (0, 2):
            self._count("unpaired")
            return
        mine, its, errors = self.stdout.strip(), res.stdout.strip(), res.stderr.strip()
        files, problem = _bounded(self.unlike) if self.unlike is not None else ("", None)
        if res.code == 0 and mine == its and not errors and not files and not problem:
            self._count("match")
        else:
            self._tell(notes, "mismatch", "in-process-mismatch", "child: exit %s, %d B, stderr %d B; here: %d B; they part at byte %d; files unlike: %s" % (
                res.code, len(its), len(errors), len(mine), len(os.path.commonprefix((mine, its))), problem or files or "none"))
