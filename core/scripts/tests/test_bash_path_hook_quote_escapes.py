#!/usr/bin/env python3
"""The Bash path hook reads quotes the way the shell does, escapes included.

quoted_spans() used to pair quotes with a regex that knew no escapes, so the \'
of the '\'' idiom (how shlex.quote and a shell helper quote an apostrophe)
flipped the parity of everything after it. Both directions were measured on
2026-12-21 through the production call shape (subprocess + stdin payload):

  * a harmless redirect inside quoted text was refused: a printf of a
    guardrail's text, whose apostrophe the helper wrote as '\'', was denied for
    the "> /tmp/x.sh" that text quotes (the same class as rb-102024);
  * a real redirect after a bare \' was approved: in "echo a\'b > F; echo 'c'"
    the escaped quote opened a span that swallowed the redirect.

A bash -c body is now read as one whole shell word, so a body joined by the
idiom, or holding \", is rescanned whole. Each deny pin is paired with an
approve pin of the same shape (guard-4166).
"""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
BASH_HOOK = PROJECT_ROOT / "core" / "scripts" / "bash-path-resolution-hook.py"
AGENT = os.environ.get("MIND_AGENT") or "zeta"
OUT_OF_ROOT = "/opt/definitely-not-a-configured-root/quote-escapes.txt"


def _conf_present():
    return (PROJECT_ROOT / "agents" / AGENT / "local-paths.conf").is_file()


def bash_verdict(cmd):
    """deny (stdout payload) | advisory (stderr banner) | approve."""
    env = dict(os.environ)
    env["PROJECT_ROOT"] = str(PROJECT_ROOT)
    env["MIND_AGENT"] = AGENT
    payload = {"tool_name": "Bash", "tool_input": {"command": cmd}}
    p = subprocess.run([sys.executable, str(BASH_HOOK)], input=json.dumps(payload),
                       capture_output=True, text=True, env=env)
    if p.stdout.strip():
        return "deny"
    if "[l1-bash-path] ADVISORY" in p.stderr:
        return "advisory"
    return "approve"


@unittest.skipUnless(_conf_present(), "no governed roots without the conf")
class TestEscapedQuotes(unittest.TestCase):

    def test_an_escaped_apostrophe_keeps_the_rest_of_a_payload_quoted(self):
        cmd = "printf '%s' 'it'\\''s a note: echo x > " + OUT_OF_ROOT + "' | cat"
        self.assertEqual(bash_verdict(cmd), "approve")

    def test_a_redirect_after_a_bare_escaped_apostrophe_is_real(self):
        cmd = "echo a\\'b > " + OUT_OF_ROOT + "; echo 'c'"
        self.assertEqual(bash_verdict(cmd), "deny")

    def test_an_escaped_double_quote_keeps_an_argument_quoted(self):
        cmd = 'grep -c "a \\" > ' + OUT_OF_ROOT + '" notes.txt'
        self.assertEqual(bash_verdict(cmd), "approve")

    def test_an_escaped_double_quote_keeps_an_echo_payload_quoted(self):
        cmd = 'echo "a \\" > ' + OUT_OF_ROOT + '" | cat'
        self.assertEqual(bash_verdict(cmd), "approve")

    def test_a_redirect_after_a_bare_escaped_double_quote_is_real(self):
        cmd = 'echo "a" \\" > ' + OUT_OF_ROOT
        self.assertEqual(bash_verdict(cmd), "deny")

    def test_a_bash_c_body_joined_by_the_apostrophe_idiom_is_rescanned_whole(self):
        cmd = "bash -c 'echo it'\\''s > " + OUT_OF_ROOT + "'"
        self.assertEqual(bash_verdict(cmd), "deny")

    def test_a_bash_c_body_holding_escaped_double_quotes_is_rescanned_whole(self):
        cmd = 'bash -c "echo \\"a\\" > ' + OUT_OF_ROOT + '"'
        self.assertEqual(bash_verdict(cmd), "deny")

    def test_a_bash_c_body_that_only_quotes_a_redirect_stays_approved(self):
        cmd = "bash -c 'echo \"it'\\''s > " + OUT_OF_ROOT + "\"'"
        self.assertEqual(bash_verdict(cmd), "approve")


if __name__ == "__main__":
    unittest.main()
