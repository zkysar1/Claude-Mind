#!/usr/bin/env python3
"""pending_question_link_probe.py - refuse a dead link before an owner question is filed.

Called by pending-questions-add.sh with the question text on stdin. A link
the owner opens and finds dead costs a human turn (g-115-12604: a question
named /admin/stats, a route that does not exist; the page was /account/admin).

Finds http(s) links and bare host[/path] tokens (known TLDs, not an email
domain), requests each once with a short timeout and WITHOUT following
redirects, and judges the status:
  404, 410, or a failed DNS lookup  -> dead   (refuse)
  any other answer (200, 3xx incl. a redirect to sign-in, 401, 403, 5xx)  -> fine
  a timeout or refused connection   -> unverified (warn on stderr, never refuse)

Exit 0: nothing dead. Exit 1: at least one dead link; stdout has one line per
dead link: "<link> <status>". A question with no link prints nothing, exit 0.
"""
import re
import socket
import sys
import urllib.error
import urllib.request

TIMEOUT = 6
MAX_LINKS = 10
_TLDS = "com|org|net|io|ai|dev|app|co|gov|edu"
_URL = re.compile(r"https?://[^\s<>\"'`)\]]+", re.I)
_BARE = re.compile(
    r"(?<![\w@./:-])((?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+(?:%s)(?::\d+)?(?:/[^\s<>\"'`)\]]*)?)(?![\w@-])" % _TLDS,
    re.I,
)


def find_links(text):
    seen, out = set(), []
    spans = []
    for m in _URL.finditer(text):
        spans.append(m.span())
        link = m.group(0).rstrip(".,;:!?")
        if link not in seen:
            seen.add(link)
            out.append(link)
    for m in _BARE.finditer(text):
        if any(s <= m.start() < e for s, e in spans):
            continue
        link = "https://" + m.group(1).rstrip(".,;:!?")
        if link not in seen:
            seen.add(link)
            out.append(link)
    return out[:MAX_LINKS]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def probe(link):
    """Return (verdict, detail): verdict is dead, fine or unverified."""
    opener = urllib.request.build_opener(_NoRedirect)
    for method in ("HEAD", "GET"):
        req = urllib.request.Request(link, method=method, headers={"User-Agent": "pending-question-link-probe"})
        try:
            with opener.open(req, timeout=TIMEOUT) as r:
                return "fine", str(r.status)
        except urllib.error.HTTPError as e:
            if e.code in (405, 501) and method == "HEAD":
                continue
            return ("dead" if e.code in (404, 410) else "fine"), str(e.code)
        except urllib.error.URLError as e:
            if isinstance(e.reason, socket.gaierror):
                return "dead", "dns-lookup-failed"
            return "unverified", type(e.reason).__name__
        except (TimeoutError, OSError) as e:
            return "unverified", type(e).__name__
    return "unverified", "no-answer"


def main():
    dead = 0
    for link in find_links(sys.stdin.read()):
        verdict, detail = probe(link)
        if verdict == "dead":
            print("%s %s" % (link, detail))
            dead += 1
        elif verdict == "unverified":
            print("link-probe: could not verify %s (%s)" % (link, detail), file=sys.stderr)
    return 1 if dead else 0


if __name__ == "__main__":
    sys.exit(main())
