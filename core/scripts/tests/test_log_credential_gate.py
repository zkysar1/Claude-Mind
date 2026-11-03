"""log_credential_gate.py -- the write-time gate for log statements that carry credentials (, guard-4525).

guard-4525 (a credential must never reach an application log; guard-7377 is its code-review twin) was
honor-system at the file write: nothing looked at the Write / Edit / MultiEdit calls that author a
log statement dumping a whole header block, argument list, environment dump, request or response body,
or a handler's whole inbound event. This file pins the gate -- every shape it refuses, every projection
it must still admit, the new-statement-only diff rule, the fail-open paths, the telemetry shape, the
census flag -- and the hook that calls it, through the production shape (the bash wrapper, no agent bound).

BOTH DIRECTIONS ARE PINNED (rb-8987): a fence that only proves it REFUSES has not been shown to still ADMIT
the work it must not block. The flagged table is the positive control, the clean table the negative one.

Fixtures are generic handlers and generic paths. The statement `Event headers: {event.get('headers', {})}`
is the shape a real service logged on nearly every invocation for months.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))    # _bash_helpers lives beside the tests

import log_credential_gate as lcg  # noqa: E402
from _bash_helpers import BASH  # noqa: E402

HOOK_SH = SCRIPTS / "path-resolution-hook.sh"
HOOK_PY = SCRIPTS / "path-resolution-hook.py"


def _src(text):
    return textwrap.dedent(text).strip("\n") + "\n"


def _categories(source):
    found = lcg.scan(_src(source))
    assert found is not None, "the fixture must parse"
    return sorted({f.category for f in found})


# --- the shapes the gate refuses (positive control) ---------------------------------------------------------------

FLAGGED = [
    # the process environment
    ("env-print", "env-dump", "import os\nprint(os.environ)"),
    ("env-dict", "env-dump", "import os\nprint(dict(os.environ))"),
    ("env-copy", "env-dump", "import os\nlogger.info('e %s', os.environ.copy())"),
    ("env-json", "env-dump", "import os, json\nlogging.debug(json.dumps(dict(os.environ), indent=2))"),
    ("env-fstring", "env-dump", "import os\nlog.info(f'env={os.environ!r}')"),
    ("env-items", "env-dump", "import os\nlogger.info('%s', sorted(os.environ.items()))"),
    ("env-values", "env-dump", "import os\nprint(list(os.environ.values()))"),
    ("env-bare-name", "env-dump", "from os import environ\nprint(environ)"),
    ("env-bytes", "env-dump", "import os\nprint(os.environb)"),
    ("env-stderr-write", "env-dump", "import os, sys\nsys.stderr.write(str(os.environ))"),
    ("env-stdout-write", "env-dump", "import os, sys\nsys.stdout.write(repr(os.environ))"),
    ("env-pprint-name", "env-dump", "import os\nfrom pprint import pprint\npprint(os.environ)"),
    ("env-pprint-attr", "env-dump", "import os, pprint\npprint.pprint(dict(os.environ))"),
    ("env-percent", "env-dump", "import os\nprint('%s' % os.environ)"),
    ("env-format", "env-dump", "import os\nprint('{}'.format(os.environ))"),
    ("env-concat", "env-dump", "import os\nprint('env: ' + str(os.environ))"),
    ("env-tuple", "env-dump", "import os\nlogger.info('x', (1, os.environ))"),
    ("env-extra-dict", "env-dump", "import os\nlogger.info('x', extra={'env': os.environ})"),
    ("env-ifexp", "env-dump", "import os\nprint(os.environ if DEBUG else None)"),
    ("env-getlogger", "env-dump", "import os, logging\nlogging.getLogger('svc').warning('%s', os.environ)"),
    ("env-self-logger", "env-dump", "import os\nclass A:\n    def f(self):\n        self.logger.error('%s', os.environ)"),
    ("env-bound", "env-dump", "import os\ndef f():\n    env = dict(os.environ)\n    logger.info(env)"),
    # the process argument list
    ("argv-print", "arg-list", "import sys\nprint(sys.argv)"),
    ("argv-slice", "arg-list", "import sys\nlogger.info('argv=%s', sys.argv[1:])"),
    ("argv-join", "arg-list", "import sys\nprint(' '.join(sys.argv))"),
    ("argv-bare-name", "arg-list", "def main(argv):\n    print(argv)"),
    ("argv-list", "arg-list", "import sys\nprint(list(sys.argv))"),
    ("args-vars", "arg-list", "def main(args):\n    print(vars(args))"),
    ("args-dict", "arg-list", "def main(args):\n    logger.info(args.__dict__)"),
    ("args-parse", "arg-list", "print(parser.parse_args())"),
    # a whole HTTP header block
    ("hdr-request-attr", "header-block", "def f(request):\n    logger.info(request.headers)"),
    ("hdr-response-dict", "header-block", "def f(response):\n    print(dict(response.headers))"),
    ("hdr-canonical-incident", "header-block", '''
        def handler(event, context):
            logger.info(f"Event headers: {event.get('headers', {})}")
    '''),
    ("hdr-key-lookup", "header-block", "def f(d):\n    logger.info(d['headers'])"),
    ("hdr-multivalue", "header-block", "def f(event):\n    logger.info(event.get('multiValueHeaders'))"),
    ("hdr-bound-subscript", "header-block", "def f(event):\n    h = event['headers']\n    logger.info('h=%s', h)"),
    ("hdr-bound-get", "header-block", "def f(event):\n    h = event.get('headers') or {}\n    print(h)"),
    ("hdr-bound-attr", "header-block", "def f(r):\n    h = r.headers\n    print(h)"),
    ("hdr-bound-in-nested-function", "header-block",
     "def f(event):\n    h = event['headers']\n    def g():\n        print(h)\n    g()"),
    ("hdr-extra-dict", "header-block", "def f(r):\n    logger.info('x', extra={'headers': r.headers})"),
    ("hdr-self", "header-block", "class H:\n    def f(self):\n        print(self.headers)"),
    ("hdr-values-of-names", "header-block", "def f(request):\n    print(list(request.headers.items()))"),
    # the whole inbound event of a handler
    ("evt-print", "inbound-event", "def handler(event, context):\n    print(event)"),
    ("evt-logger", "inbound-event", "def handler(event, context):\n    logger.info(event)"),
    ("evt-fstring-json", "inbound-event",
     "def handler(event, context):\n    logger.info(f'triggered with event: {json.dumps(event)}')"),
    ("evt-concat-json", "inbound-event",
     "def handler(event, context):\n    print('Received event: ' + json.dumps(event, indent=2))"),
    ("evt-percent", "inbound-event", "def handler(event, context):\n    logger.debug('Event: %s', event)"),
    ("evt-name-suffix", "inbound-event", "def process_handler(event):\n    print(event)"),
    ("evt-method", "inbound-event", "class S:\n    def handler(self, event, context):\n        print(event)"),
    ("evt-async", "inbound-event", "async def handler(event, context):\n    print(event)"),
    ("evt-ctx-name", "inbound-event", "def main(event, ctx):\n    print(event)"),
    ("evt-items", "inbound-event", "def handler(event, context):\n    print(sorted(event.items()))"),
    # a request or response body
    ("body-event-subscript", "message-body", "def handler(event, context):\n    logger.info(event['body'])"),
    ("body-event-get", "message-body", "def handler(event, context):\n    logger.info(event.get('body'))"),
    ("body-event-bound-loads", "message-body",
     "def handler(event, context):\n    body = json.loads(event['body'])\n    logger.info(body)"),
    ("body-event-query", "message-body", "def handler(event, context):\n    logger.info(event['queryStringParameters'])"),
    ("body-event-request-context", "message-body", "def handler(event, context):\n    logger.info(event.get('requestContext'))"),
    ("body-request-data", "message-body", "def f(request):\n    logger.info('body=%s', request.data)"),
    ("body-request-get-json", "message-body", "def f(request):\n    logger.info(request.get_json())"),
    ("body-request-form", "message-body", "def f(request):\n    print(request.form)"),
    ("body-request-cookies", "message-body", "def f(request):\n    print(request.cookies)"),
    ("body-req-body", "message-body", "def f(req):\n    print(req.body)"),
    ("body-response-text", "message-body", "import requests\ndef f(u):\n    r = requests.post(u)\n    logger.debug(r.text)"),
    ("body-response-content", "message-body", "import requests\ndef f(u):\n    r = requests.get(u)\n    print(r.content)"),
    ("body-response-json", "message-body", "import requests\ndef f(u):\n    r = requests.get(u)\n    logger.info(r.json())"),
    ("body-response-bound", "message-body", "import requests\ndef f(u):\n    data = requests.get(u).json()\n    logger.info(data)"),
    ("body-response-direct", "message-body", "import requests\ndef f(u):\n    print(requests.get(u).text)"),
    ("body-response-with", "message-body", "def f(u):\n    with requests.get(u) as resp:\n        print(resp.text)"),
    ("body-response-async-with", "message-body",
     "async def f(session, u):\n    async with session.get(u) as resp:\n        print(await resp.text())"),
    ("body-response-named", "message-body", "def f(e):\n    logger.error(e.response.text)"),
    ("body-response-urlopen", "message-body", "def f(u):\n    r = urlopen(u)\n    print(r.read())"),
]


@pytest.mark.parametrize("category,source", [(c, s) for _, c, s in FLAGGED], ids=[i for i, _, _ in FLAGGED])
def test_each_leaking_shape_is_found_in_exactly_its_category(category, source):
    assert _categories(source) == [category]


def test_the_flagged_table_covers_every_category_the_gate_can_report():
    assert {c for _, c, _ in FLAGGED} == set(lcg.WHAT)


# --- the shapes the gate must still admit (negative control) ------------------------------------------------------

CLEAN = [
    ("env-one-variable", "import os\nprint(os.environ.get('HOME'))"),
    ("env-index", "import os\nprint(os.environ['HOME'])"),
    ("env-membership", "import os\nprint('HOME' in os.environ)"),
    ("env-length", "import os\nprint(len(os.environ))"),
    ("env-names-sorted", "import os\nprint(sorted(os.environ))"),
    ("env-names-list", "import os\nprint(list(os.environ))"),
    ("env-keys", "import os\nprint(list(os.environ.keys()))"),
    ("env-bound-not-logged", "import os\nenv = dict(os.environ)\nuse(env)"),
    ("env-receiver-is-not-a-logger", "import os\nstore.info(os.environ)"),
    ("env-math-log", "import math, os\nmath.log(len(os.environ))"),
    ("argv-index", "import sys\nprint(sys.argv[0])"),
    ("argv-length", "import sys\nprint(len(sys.argv))"),
    ("argv-bound-to-a-name", "import sys\nnames = sys.argv[1:]\nprint('compared:', names)"),
    ("hdr-one-value", "def f(request):\n    print(request.headers.get('X-Trace'))"),
    ("hdr-one-index", "def f(request):\n    print(request.headers['Content-Type'])"),
    ("hdr-length", "def f(request):\n    print(len(request.headers))"),
    ("hdr-names-sorted", "def f(request):\n    print(sorted(request.headers))"),
    ("hdr-names-keys", "def f(request):\n    print(list(request.headers.keys()))"),
    ("hdr-membership", "def f(request):\n    print('Authorization' in request.headers)"),
    ("hdr-names-of-event-headers", "def f(event):\n    print(sorted(event.get('headers') or {}))"),
    ("hdr-bare-name-is-not-a-block", "def f(headers):\n    print(headers)"),
    ("hdr-rebound-clean", "def f(event):\n    h = event['headers']\n    h = {}\n    print(h)"),
    ("hdr-parameter-shadows-the-outer-name", "def f(event):\n    h = event['headers']\n    def g(h):\n        print(h)\n    g(1)"),
    ("hdr-name-of-another-function", "def f(event):\n    h = event['headers']\n\ndef g():\n    print(h)"),
    ("evt-one-field", "def handler(event, context):\n    print(event['action'])"),
    ("evt-length", "def handler(event, context):\n    print(len(event))"),
    ("evt-names", "def handler(event, context):\n    print(list(event))"),
    ("evt-not-a-handler-method", "def on_modified(self, event):\n    print(event)"),
    ("evt-not-a-handler-function", "def f(event):\n    print(event)"),
    ("evt-event-is-not-first", "def handler(self, context, event):\n    print(event)"),
    ("evt-another-parameter-name", "def handler(evt, context):\n    print(evt)"),
    ("body-response-status", "import requests\ndef f(u):\n    r = requests.post(u)\n    print(r.status_code)"),
    ("body-response-object-repr", "import requests\ndef f(u):\n    r = requests.post(u)\n    print(r)"),
    ("body-request-object-repr", "def f(request):\n    print(request)"),
    ("body-unbound-r", "def f(r):\n    print(r.text)"),
    ("body-event-other-key", "def handler(event, context):\n    print(event.get('action'))"),
    ("redaction-helper-request", "def f(request):\n    logger.info(redact(request.headers))"),
    ("redaction-helper-event", "def handler(event, context):\n    logger.info(sanitize(event))"),
    ("length-of-a-body", "def handler(event, context):\n    logger.info(len(event['body']))"),
    ("text-in-a-comment", "# print(os.environ)\n# logger.info(sys.argv)\nx = 1"),
    ("plain-message", "logger.info('request headers parsed')"),
    ("plain-print", "print('hello', 1, [2, 3])"),
]


@pytest.mark.parametrize("source", [s for _, s in CLEAN], ids=[i for i, _ in CLEAN])
def test_each_projection_is_admitted(source):
    assert _categories(source) == []


FLAGGED_MORE = [
    ("env-in-list", "env-dump", "import os\nlogger.info([os.environ])"),
    ("env-dict-merge", "env-dump", "import os\nprint({} | dict(os.environ))"),
    ("env-boolop", "env-dump", "import os\nprint(os.environ or {})"),
    ("env-ifexp-else", "env-dump", "import os\nprint(None if DEBUG else os.environ)"),
    ("env-keyword-of-a-carrier", "env-dump", "import os, json\nprint(json.dumps(obj=os.environ))"),
    ("env-sink-in-an-assignment", "env-dump", "import os\nx = logger.info(os.environ)"),
    ("env-sink-nested-in-a-call", "env-dump", "import os\nfoo(print(os.environ))"),
    ("argv-starred", "arg-list", "import sys\nprint(*sys.argv)"),
    ("hdr-multi-target-assignment", "header-block", "def f(event):\n    a = b = event['headers']\n    print(b)"),
    ("hdr-annotated-assignment", "header-block", "def f(event):\n    h: dict = event['headers']\n    print(h)"),
    ("evt-classmethod", "inbound-event", "class S:\n    @classmethod\n    def handler(cls, event, context):\n        print(event)"),
    ("evt-handler-suffix-any-case", "inbound-event", "def Process_Handler(event):\n    print(event)"),
    ("body-response-awaited", "message-body", "async def f(session, u):\n    resp = await session.get(u)\n    print(resp.text)"),
    ("body-response-urlopen-attribute", "message-body", "def f(u):\n    r = urllib.request.urlopen(u)\n    print(r.read())"),
    ("body-response-client-name-any-case", "message-body", "def f(u):\n    r = HTTP.get(u)\n    print(r.text)"),
    ("env-in-set-display", "env-dump", "import os\nprint({os.environ})"),
    ("env-on-the-left-of-a-join", "env-dump", "import os\nprint(str(os.environ) + ' end')"),
    ("env-starred-items", "env-dump", "import os\nprint(*os.environ.items())"),
    ("evt-positional-only-handler", "inbound-event", "def handler(event, /, context):\n    print(event)"),
    ("body-response-awaited-under-an-unrecognised-name", "message-body",
     "async def f(client, u):\n    r = await client.get(u)\n    print(r.text)"),
    ("body-response-from-a-with-item", "message-body", "def f(u):\n    with requests.get(u) as r:\n        print(r.text)"),
    ("env-sink-in-an-annotated-assignment", "env-dump", "import os\nx: object = print(os.environ)"),
    ("env-sink-in-a-with-item", "env-dump", "import os\nwith print(os.environ):\n    pass"),
]

CLEAN_MORE = [
    ("env-starred-lists-names", "import os\nprint(*os.environ)"),
    ("env-attribute-of-another-object", "print(server.environ)"),
    ("argv-attribute-of-another-object", "print(self.argv)"),
    ("stream-of-another-module", "import os\nfoo.stderr.write(str(os.environ))"),
    ("data-of-another-object", "def f(df):\n    print(df.data)"),
    ("request-method", "def f(request):\n    print(request.method)"),
    ("text-of-another-object", "def f(node):\n    print(node.text)"),
    ("get-json-of-another-object", "def f(foo):\n    print(foo.get_json())"),
    ("read-of-a-file", "def f(fh):\n    print(fh.read())"),
    ("slice-of-a-list", "x = [1, 2, 3]\nprint(x[1:])"),
    ("vars-of-another-object", "def f(obj):\n    print(vars(obj))"),
    ("vars-without-arguments", "print(vars())"),
    ("names-of-event-get", "def handler(event, context):\n    print(list(event.get('headers')))"),
    ("tuple-rebind-clears", "def f(event):\n    h = event['headers']\n    h, x = 1, 2\n    print(h)"),
    ("starred-rebind-clears", "def f(event):\n    h = event['headers']\n    a, *h = 1, 2, 3\n    print(h)"),
    ("star-parameter-shadows", "def f(event):\n    h = event['headers']\n    def g(*h):\n        print(h)\n    g(1)"),
    ("kwargs-parameter-shadows", "def f(event):\n    h = event['headers']\n    def g(**h):\n        print(h)\n    g(a=1)"),
    ("keyword-only-parameter-shadows", "def f(event):\n    h = event['headers']\n    def g(*, h):\n        print(h)\n    g(h=1)"),
    ("positional-only-parameter-shadows", "def f(event):\n    h = event['headers']\n    def g(h, /):\n        print(h)\n    g(1)"),
    ("annotation-without-a-value", "def f(event):\n    h: dict\n    print(h)"),
    ("with-without-a-binding", "def f(lock):\n    with lock:\n        print(1)"),
    ("other-context-name", "def main(event, other):\n    print(event)"),
    ("client-factory-is-not-a-response", "def f():\n    s = requests.Session()\n    print(s.text)"),
    ("first-parameter-is-not-event", "def handler(evt, context):\n    print(event)"),
    ("dunder-dict-of-another-object", "def f(obj):\n    print(obj.__dict__)"),
    ("request-call-that-is-not-a-body", "def f(request):\n    print(request.is_secure())"),
    ("response-call-that-is-not-a-body", "def f(response):\n    print(response.raise_for_status())"),
    ("subtraction-does-not-carry", "import os\nprint(os.environ - 1)"),
    ("non-level-method-on-a-logger", "import os\nlogger.addFilter(dict(os.environ))"),
    ("method-named-like-a-key-lister", "import os\nprint(cache.set('k', dict(os.environ)))"),
    # a known limit, pinned so that widening it is a decision: only `pprint.pprint` / `pprint(...)` are sinks
    ("pprint-method-of-another-receiver", "import os, pprint\npp = pprint.PrettyPrinter()\npp.pprint(os.environ)"),
]


@pytest.mark.parametrize("category,source", [(c, s) for _, c, s in FLAGGED_MORE], ids=[i for i, _, _ in FLAGGED_MORE])
def test_more_leaking_shapes(category, source):
    assert _categories(source) == [category]


@pytest.mark.parametrize("source", [s for _, s in CLEAN_MORE], ids=[i for i, _ in CLEAN_MORE])
def test_more_projections_are_admitted(source):
    assert _categories(source) == []


# Every member of every set the gate keys on is pinned by a LITERAL below: a test that iterated the module's own
# set would lose a member in the same breath as a mutation that removes it.

@pytest.mark.parametrize("attr", ["body", "data", "json", "form", "values", "args", "cookies", "POST", "GET",
                                  "COOKIES", "META", "environ", "query_params"])
@pytest.mark.parametrize("recv", ["request", "req", "self.request"])
def test_each_request_attribute_on_each_request_name_is_a_body(recv, attr):
    assert _categories("def f(request):\n    print(%s.%s)" % (recv, attr)) == ["message-body"]


@pytest.mark.parametrize("call", ["get_json", "get_data"])
def test_each_request_call_is_a_body(call):
    assert _categories("def f(request):\n    print(request.%s())" % call) == ["message-body"]


@pytest.mark.parametrize("attr", ["text", "content", "body", "data", "raw"])
@pytest.mark.parametrize("recv", ["response", "resp", "rsp", "http_response"])
def test_each_response_attribute_on_each_response_name_is_a_body(recv, attr):
    assert _categories("def f(%s):\n    print(%s.%s)" % (recv, recv, attr)) == ["message-body"]


@pytest.mark.parametrize("call", ["json", "text", "read", "body"])
def test_each_response_call_is_a_body(call):
    assert _categories("def f(response):\n    print(response.%s())" % call) == ["message-body"]


@pytest.mark.parametrize("client", ["requests", "httpx", "session", "client", "http", "urllib3", "pool", "aiohttp",
                                    "self.session"])
@pytest.mark.parametrize("verb", ["get", "post", "put", "patch", "delete", "head", "options", "request", "send"])
def test_each_http_client_and_verb_binds_a_response(client, verb):
    assert _categories("def f(u):\n    r = %s.%s(u)\n    print(r.text)" % (client, verb)) == ["message-body"]


@pytest.mark.parametrize("key", ["headers", "multiValueHeaders", "requestHeaders"])
def test_each_header_key_is_a_header_block_on_any_receiver(key):
    assert _categories("def f(d):\n    print(d[%r])" % key) == ["header-block"]
    assert _categories("def f(d):\n    print(d.get(%r))" % key) == ["header-block"]


@pytest.mark.parametrize("key", ["body", "queryStringParameters", "multiValueQueryStringParameters", "requestContext"])
def test_each_event_key_is_a_body_but_only_on_a_handler_event(key):
    assert _categories("def handler(event, context):\n    print(event[%r])" % key) == ["message-body"]
    assert _categories("def handler(event, context):\n    print(event.get(%r))" % key) == ["message-body"]
    assert _categories("def f(d):\n    print(d[%r])" % key) == []
    assert _categories("def f(d):\n    print(d.get(%r))" % key) == []


@pytest.mark.parametrize("attr", ["headers", "request_headers", "requestHeaders", "multiValueHeaders", "requestheaders",
                                  "multivalueheaders", "HEADERS"])
def test_each_header_attribute_spelling_is_a_header_block(attr):
    assert _categories("def f(r):\n    print(r.%s)" % attr) == ["header-block"]


@pytest.mark.parametrize("second", ["context", "ctx", "_context", "_"])
def test_each_context_parameter_name_makes_a_handler(second):
    assert _categories("def main(event, %s):\n    print(event)" % second) == ["inbound-event"]


@pytest.mark.parametrize("name", ["str", "repr", "dict", "ascii", "bytes", "dumps", "dump", "pformat", "format",
                                  "deepcopy", "loads", "load", "asdict"])
def test_each_value_carrying_function_carries_the_object(name):
    assert _categories("import os\nprint(%s(os.environ))" % name) == ["env-dump"]


@pytest.mark.parametrize("name", ["copy", "items", "values", "decode", "encode", "model_dump", "to_dict", "as_dict"])
def test_each_value_carrying_method_carries_its_receiver(name):
    assert _categories("import os\nprint(os.environ.%s())" % name) == ["env-dump"]


@pytest.mark.parametrize("lister", ["list", "tuple", "set", "frozenset", "sorted"])
def test_each_key_lister_lists_names_over_a_mapping_and_values_over_a_list(lister):
    assert _categories("import os\nprint(%s(os.environ))" % lister) == []
    assert _categories("import os\nprint(%s(os.environ.items()))" % lister) == ["env-dump"]
    assert _categories("import sys\nprint(%s(sys.argv))" % lister) == ["arg-list"]
    assert _categories("def handler(event, context):\n    print(%s(event))" % lister) == []
    assert _categories("def f(r):\n    print(%s(r.headers))" % lister) == []


@pytest.mark.parametrize("name", ["log", "logger", "logging", "_log", "_logger", "lg", "_lg"])
def test_each_logger_name_is_a_receiver(name):
    assert _categories("import os\n%s.info(os.environ)" % name) == ["env-dump"]


@pytest.mark.parametrize("name", ["x", "store", "audit", "metrics"])
def test_a_receiver_whose_name_is_not_a_logger_is_not_a_sink(name):
    assert _categories("import os\n%s.info(os.environ)" % name) == []


def test_text_inside_a_string_or_docstring_is_not_a_statement():
    assert _categories("x = 'print(os.environ)'\ny = \"logger.info(request.headers)\"") == []
    assert _categories('def f():\n    """print(request.headers)"""\n    return 1') == []


def test_a_reassigned_name_stops_carrying_what_it_held():
    assert _categories("def f(event):\n    h = event['headers']\n    h = len(h)\n    print(h)") == []
    assert _categories("def f(event):\n    h = event['headers']\n    h = dict(h)\n    print(h)") == ["header-block"]


def test_one_finding_per_statement_and_the_line_is_the_statements():
    found = lcg.scan(_src('''
        import os, sys
        print(os.environ, sys.argv)
        x = 1
        logger.info(os.environ)
    '''))
    assert [(f.category, f.sink, f.line) for f in found] == [("env-dump", "print", 2), ("env-dump", "logger", 4)]


def test_sinks_are_labelled_by_how_they_write():
    found = lcg.scan(_src('''
        import os, sys
        print(os.environ)
        logger.info(os.environ)
        sys.stderr.write(str(os.environ))
    '''))
    assert [f.sink for f in found] == ["print", "logger", "stream"]


def test_every_logger_level_and_receiver_spelling_is_a_sink():
    for level in ("debug", "info", "warning", "warn", "error", "exception", "critical", "fatal"):
        assert _categories("import os\nlogger.%s(os.environ)" % level) == ["env-dump"], level
    assert _categories("import os\nlogger.log(10, os.environ)") == ["env-dump"]
    for recv in ("log", "logger", "logging", "_log", "_logger", "LOG", "LOGGER", "app_logger", "self.logger",
                 "current_app.logger", "cls.log", "module_log", "my.audit_logger"):
        assert _categories("import os\n%s.info(os.environ)" % recv) == ["env-dump"], recv
    for recv in ("store", "cache", "queue", "metrics", "self.catalog", "dialog"):
        assert _categories("import os\n%s.info(os.environ)" % recv) == [], recv
    assert _categories("import os\nx.debugging(os.environ)") == []         # not a level method


def test_a_name_assigned_from_an_http_client_call_is_a_response_and_its_repr_is_not_a_body():
    base = "import requests\ndef f(u):\n    r = requests.%s(u)\n    print(r.text)"
    for verb in ("get", "post", "put", "patch", "delete", "head", "options", "request"):
        assert _categories(base % verb) == ["message-body"], verb
    assert _categories("def f(u):\n    r = fetcher.get(u)\n    print(r.text)") == []     # not a known client
    assert _categories("def f(u):\n    r = await_free(u)\n    print(r.text)") == []


# --- only a NEW statement is judged -------------------------------------------------------------------------------

HANDLER = '''
    def handler(event, context):
        count = 1
        return count
'''
LEAKY = '''
    def handler(event, context):
        logger.info(event)
        count = 1
        return count
'''
SENTINEL = "sentinel-7f3a9c"


def _file(tmp_path, text, name="svc.py"):
    path = tmp_path / name
    path.write_text(_src(text), encoding="utf-8")
    return path


def _edit(path, old, new, **extra):
    tool_input = {"file_path": str(path), "old_string": old, "new_string": new}
    tool_input.update(extra)
    return lcg.check("Edit", tool_input, str(path), record=False)


def _write(path, content):
    return lcg.check("Write", {"file_path": str(path), "content": content}, str(path), record=False)


def _multi(path, *pairs):
    edits = [{"old_string": o, "new_string": n} for o, n in pairs]
    return lcg.check("MultiEdit", {"file_path": str(path), "edits": edits}, str(path), record=False)


def test_an_edit_that_adds_a_leaking_statement_is_refused_and_the_refusal_names_the_line(tmp_path):
    path = _file(tmp_path, HANDLER)
    v = _edit(path, "count = 1", "logger.info(event)\n    count = 1")
    assert v.decision == "refuse"
    assert "line 2" in v.message and "inbound event" in v.message and lcg.GATE_ID in v.message
    assert "guard-4525" in v.message and "Nothing was written" in v.message


def test_the_refusal_never_echoes_the_code_and_names_no_way_around_the_gate(tmp_path):
    path = _file(tmp_path, HANDLER)
    v = _edit(path, "count = 1", "logger.info('%s', event, '" + SENTINEL + "')\n    count = 1")
    assert v.decision == "refuse" and SENTINEL not in v.message
    for word in ("override", "bypass", "waive", "disable", "noqa", "nolint", "skip"):
        assert word not in v.message.lower(), word


def test_an_edit_that_leaves_an_existing_statement_alone_is_admitted(tmp_path):
    path = _file(tmp_path, LEAKY)
    assert _edit(path, "count = 1", "count = 2").decision == "allow"


def test_a_statement_that_is_only_reformatted_is_not_new(tmp_path):
    path = _file(tmp_path, "def handler(event, context):\n    logger.info( event )\n    return 1\n")
    assert _edit(path, "logger.info( event )", "logger.info(event)  # kept").decision == "allow"
    path = _file(tmp_path, "def handler(event, context):\n    logger.info(event)\n    return 1\n", "b.py")
    assert _edit(path, "logger.info(event)", "logger.info(\n        event,\n    )").decision == "allow"


def test_a_second_identical_statement_is_new(tmp_path):
    path = _file(tmp_path, LEAKY)
    v = _edit(path, "return count", "logger.info(event)\n    return count")
    assert v.decision == "refuse" and "1 log statement(s)" in v.message


def test_a_statement_that_changes_is_new(tmp_path):
    path = _file(tmp_path, LEAKY)
    assert _edit(path, "logger.info(event)", "logger.warning(event)").decision == "refuse"
    assert _edit(path, "logger.info(event)", "logger.info(event, 1)").decision == "refuse"


def test_removing_the_statement_or_fixing_it_is_always_admitted(tmp_path):
    path = _file(tmp_path, LEAKY)
    assert _edit(path, "logger.info(event)", "logger.info(sorted(event))").decision == "allow"
    assert _edit(path, "logger.info(event)\n    ", "").decision == "allow"


def test_a_moved_statement_is_not_new(tmp_path):
    two = "def handler(event, context):\n    logger.info(event)\n    return 1\n\ndef other():\n    pass\n"
    path = _file(tmp_path, two)
    v = _multi(path, ("    logger.info(event)\n", ""), ("def other():\n    pass", "def other():\n    pass\n\ndef handler2(event, context):\n    logger.info(event)"))
    assert v.decision == "allow"


def test_two_edits_that_only_leak_together_are_judged_together(tmp_path):
    path = _file(tmp_path, "def f(event):\n    x = 1\n    y = 2\n")
    v = _multi(path, ("x = 1", "h = event['headers']"), ("y = 2", "print(h)"))
    assert v.decision == "refuse" and "header block" in v.message


def test_a_multiedit_that_adds_and_then_removes_leaves_nothing_new(tmp_path):
    path = _file(tmp_path, HANDLER)
    v = _multi(path, ("count = 1", "logger.info(event)\n    count = 1"), ("logger.info(event)\n    ", ""))
    assert v.decision == "allow"


def test_replace_all_counts_every_new_statement(tmp_path):
    path = _file(tmp_path, "def a(event):\n    PLACEHOLDER\n\ndef b(event):\n    PLACEHOLDER\n")
    v = _edit(path, "PLACEHOLDER", "print(event.get('headers'))", replace_all=True)
    assert v.decision == "refuse" and "2 log statement(s)" in v.message


def test_without_replace_all_only_the_first_occurrence_is_replaced(tmp_path):
    path = _file(tmp_path, "def a(event):\n    PLACEHOLDER\n\ndef b(event):\n    PLACEHOLDER\n")
    v = _edit(path, "PLACEHOLDER", "print(event.get('headers'))")
    assert v.decision == "refuse" and "1 log statement(s)" in v.message


def test_a_file_that_does_not_parse_after_the_write_leaves_no_row(tmp_path, monkeypatch):
    seen = _capture(monkeypatch)
    target = tmp_path / "broken.py"
    assert lcg.check("Write", {"file_path": str(target), "content": "def (:\n"}, str(target)).decision == "allow"
    assert seen == []


def test_a_write_is_judged_against_the_file_on_disk(tmp_path):
    path = _file(tmp_path, LEAKY)
    assert _write(path, _src(LEAKY) + "VALUE = 1\n").decision == "allow"
    assert _write(path, _src(LEAKY) + "def g(event):\n    print(event.get('headers'))\n").decision == "refuse"
    assert _write(path, _src(HANDLER)).decision == "allow"


def test_a_new_file_has_no_baseline_so_every_statement_in_it_is_new(tmp_path):
    path = tmp_path / "fresh.py"
    assert _write(path, _src(LEAKY)).decision == "refuse"
    assert _write(path, _src(HANDLER)).decision == "allow"


def test_an_edit_the_tool_would_reject_is_not_judged(tmp_path):
    path = _file(tmp_path, HANDLER)
    assert _edit(path, "text that is not there", "print(os.environ)").decision == "allow"
    assert _edit(tmp_path / "missing.py", "a", "print(os.environ)").decision == "allow"
    assert _edit(path, "", "print(os.environ)").decision == "allow"
    assert lcg.check("MultiEdit", {"file_path": str(path), "edits": "no"}, str(path), record=False).decision == "allow"
    assert lcg.check("MultiEdit", {"file_path": str(path), "edits": []}, str(path), record=False).decision == "allow"
    assert lcg.check("MultiEdit", {"file_path": str(path), "edits": ["x"]}, str(path), record=False).decision == "allow"
    assert lcg.check("Edit", {"file_path": str(path), "old_string": "count", "new_string": None}, str(path),
                     record=False).decision == "allow"
    assert lcg.check("Write", {"file_path": str(path), "content": None}, str(path), record=False).decision == "allow"


def test_only_python_targets_and_write_tools_are_judged(tmp_path):
    flagged = _src(LEAKY)
    for name in ("notes.md", "data.json", "script.sh", "app.js", "types.pyi", "Makefile"):
        assert _write(tmp_path / name, flagged).decision == "allow", name
    assert _write(tmp_path / "UPPER.PY", flagged).decision == "refuse"
    assert lcg.check("Read", {"file_path": "a.py", "content": flagged}, "a.py", record=False).decision == "allow"
    assert lcg.check("Write", "not a mapping", "a.py", record=False).decision == "allow"
    assert lcg.check("Write", {"content": flagged}, None, record=False).decision == "allow"
    assert lcg.check("Write", {"content": flagged}, 7, record=False).decision == "allow"


def test_a_file_that_does_not_parse_is_admitted_before_and_after(tmp_path):
    assert _write(tmp_path / "broken.py", "def (:\n    print(os.environ)\n").decision == "allow"
    path = _file(tmp_path, "def broken(:\n    pass\n")
    assert _write(path, _src(LEAKY)).decision == "allow"          # the baseline is unknowable: nothing is called new
    assert _write(path, "def broken(:\n    print(os.environ)\n").decision == "allow"


def test_a_file_too_large_to_parse_on_the_write_path_is_admitted_and_says_so(tmp_path, monkeypatch):
    import _gate_log
    rows = []
    monkeypatch.setattr(_gate_log, "log", lambda gate_id, decision, **kw: rows.append((decision, kw["extra"]["decision_path"])))
    monkeypatch.setattr(lcg, "MAX_SOURCE_BYTES", 20)
    v = lcg.check("Write", {"file_path": str(tmp_path / "big.py"), "content": _src(LEAKY)}, str(tmp_path / "big.py"))
    assert v.decision == "allow" and rows == [("noop", "allow_too_large")]


def test_windows_line_endings_and_odd_bytes_on_disk_do_not_confuse_the_comparison(tmp_path):
    path = tmp_path / "crlf.py"
    path.write_bytes(b"def handler(event, context):\r\n    # \xff odd byte\r\n    logger.info(event)\r\n    return 1\r\n")
    assert _edit(path, "return 1", "return 2").decision == "allow"
    assert _edit(path, "return 1", "print(event.get('headers'))").decision == "refuse"


def test_a_long_list_of_findings_is_cut_with_a_count(tmp_path):
    body = "".join("    print(event.get('headers', %d))\n" % i for i in range(8))
    v = _write(tmp_path / "many.py", "def handler(event, context):\n" + body)
    assert v.decision == "refuse" and "... and 3 more" in v.message and v.message.count("\n  line ") == 5


def test_the_refusal_counts_a_remainder_only_past_five_findings(tmp_path):
    def many(n):
        return "def handler(event, context):\n" + "".join("    print(event.get('headers', %d))\n" % i for i in range(n))
    five, six = _write(tmp_path / "five.py", many(5)), _write(tmp_path / "six.py", many(6))
    assert five.message.count("\n  line ") == 5 and "... and" not in five.message
    assert six.message.count("\n  line ") == 5 and "... and 1 more" in six.message


def test_a_write_the_tool_would_reject_is_allowed_without_a_row(tmp_path, monkeypatch):
    seen = _capture(monkeypatch)
    path = _file(tmp_path, LEAKY)
    for content in (None, 123, ["print(os.environ)"]):
        assert lcg.check("Write", {"file_path": str(path), "content": content}, str(path)).decision == "allow"
    assert seen == []


@pytest.mark.parametrize("edit", [
    {"old_string": 123, "new_string": "x"}, {"old_string": ["a"], "new_string": "x"},
    {"old_string": "logger", "new_string": 5}, {"old_string": "", "new_string": "x"},
    {"old_string": "absent from the file", "new_string": "x"}, "not a dict", None,
], ids=["old-int", "old-list", "new-int", "old-empty", "old-absent", "edit-not-a-dict", "edit-none"])
def test_an_edit_the_tool_would_reject_is_allowed_without_a_row(tmp_path, monkeypatch, edit):
    seen = _capture(monkeypatch)
    path = _file(tmp_path, LEAKY)
    assert lcg.check("MultiEdit", {"file_path": str(path), "edits": [edit]}, str(path)).decision == "allow"
    assert seen == []


def test_an_edit_list_that_is_empty_or_not_a_list_is_allowed_without_a_row(tmp_path, monkeypatch):
    seen = _capture(monkeypatch)
    path = _file(tmp_path, LEAKY)
    for edits in ([], None, "x", {"old_string": "a", "new_string": "b"}):
        assert lcg.check("MultiEdit", {"file_path": str(path), "edits": edits}, str(path)).decision == "allow"
    assert seen == []


def test_an_edit_with_an_empty_old_string_is_not_applied(tmp_path):
    path = _file(tmp_path, "print(1)\n")                 # inserting at the top would parse and add a statement
    edits = [{"old_string": "", "new_string": "import os\nprint(os.environ)\n"}]
    assert lcg.check("MultiEdit", {"file_path": str(path), "edits": edits}, str(path), record=False).decision == "allow"


def test_a_tool_the_hook_does_not_guard_is_not_judged_even_when_its_input_looks_like_an_edit(tmp_path):
    path = _file(tmp_path, "x = 1\n")
    edits = [{"old_string": "x = 1", "new_string": "import os\nprint(os.environ)"}]
    assert lcg.check("NotebookEdit", {"file_path": str(path), "edits": edits}, str(path), record=False).decision == "allow"
    assert lcg.check("MultiEdit", {"file_path": str(path), "edits": edits}, str(path), record=False).decision == "refuse"


def test_the_refusal_is_built_without_format_so_braces_in_the_path_cannot_break_it(tmp_path):
    odd = tmp_path / "{0}-%s-{x}.py"
    v = _write(odd, _src(LEAKY))
    assert v.decision == "refuse" and "{0}-%s-{x}.py" in v.message


# --- fail open, loudly, and what a row carries --------------------------------------------------------------------

def _capture(monkeypatch):
    import _gate_log
    seen = []
    monkeypatch.setattr(_gate_log, "log", lambda gate_id, decision, **kw: seen.append((gate_id, decision, kw)))
    return seen


def test_an_internal_error_fails_open_and_leaves_a_fail_open_row(tmp_path, monkeypatch):
    seen = _capture(monkeypatch)

    def boom(*a, **k):
        raise RuntimeError("unexpected")
    monkeypatch.setattr(lcg, "new_findings", boom)
    path = _file(tmp_path, HANDLER)
    v = lcg.check("Edit", {"file_path": str(path), "old_string": "count = 1", "new_string": "print(os.environ)"}, str(path))
    assert v.decision == "unavailable" and "RuntimeError" in v.notes[0]
    [(gate_id, decision, kw)] = seen
    assert (gate_id, decision, kw["gate_error"], kw["extra"]["decision_path"]) == (lcg.GATE_ID, "fail_open", "RuntimeError", "gate_exception")


def test_a_telemetry_failure_never_reaches_the_caller(tmp_path, monkeypatch):
    import _gate_log

    def broken(*a, **k):
        raise OSError("spool full")
    monkeypatch.setattr(_gate_log, "log", broken)
    v = lcg.check("Write", {"file_path": str(tmp_path / "t.py"), "content": _src(LEAKY)}, str(tmp_path / "t.py"))
    assert v.decision == "refuse"                                  # the verdict stands


def test_the_rows_have_the_documented_shape_and_never_the_text(tmp_path, monkeypatch):
    seen = _capture(monkeypatch)
    path = _file(tmp_path, LEAKY)
    code = "def handler(event, context):\n    logger.info(event)\n    print(event.get('headers'), '" + SENTINEL + "')\n"
    refused = lcg.check("Write", {"file_path": str(path), "content": code}, str(path))
    existing = lcg.check("Edit", {"file_path": str(path), "old_string": "count = 1", "new_string": "count = 2"}, str(path))
    clean = _file(tmp_path, HANDLER, "clean.py")
    quiet = lcg.check("Edit", {"file_path": str(clean), "old_string": "count = 1", "new_string": "count = 2"}, str(clean))
    assert (refused.decision, existing.decision, quiet.decision) == ("refuse", "allow", "allow")
    assert [(g, d) for g, d, _ in seen] == [(lcg.GATE_ID, "block"), (lcg.GATE_ID, "noop")]   # a clean parse leaves no row
    block, noop = (kw for _, _, kw in seen)
    assert block["caller"] == "path-resolution-hook" and block["trigger_matched"] == "header-block"
    assert block["extra"] == {"decision_path": "refuse_new_statement", "tool": "Write", "basename": "svc.py",
                              "categories": ["header-block"], "count": 1}
    assert noop["trigger_matched"] is None
    assert noop["extra"] == {"decision_path": "allow_existing_statement", "tool": "Edit", "basename": "svc.py",
                             "categories": [], "count": 1}
    assert SENTINEL not in json.dumps(seen)


def test_an_unparseable_baseline_is_a_labelled_noop_row(tmp_path, monkeypatch):
    seen = _capture(monkeypatch)
    path = _file(tmp_path, "def broken(:\n    pass\n")
    assert lcg.check("Write", {"file_path": str(path), "content": _src(LEAKY)}, str(path)).decision == "allow"
    assert [(d, kw["extra"]["decision_path"]) for _, d, kw in seen] == [("noop", "allow_baseline_unparseable")]


def test_a_row_names_every_category_it_refused(tmp_path, monkeypatch):
    seen = _capture(monkeypatch)
    code = "import os\ndef handler(event, context):\n    print(os.environ)\n    print(event)\n"
    lcg.check("Write", {"file_path": str(tmp_path / "m.py"), "content": code}, str(tmp_path / "m.py"))
    [(_, _, kw)] = seen
    assert kw["trigger_matched"] == "env-dump,inbound-event" and kw["extra"]["count"] == 2


# --- new_findings, scan and the census flag -------------------------------------------------------------------

def test_new_findings_answers_none_when_it_cannot_know():
    assert lcg.new_findings("x = 1", "def (:") is None
    assert lcg.new_findings("def (:", "print(os.environ)") is None
    assert lcg.new_findings("", "print(os.environ)")[0].category == "env-dump"
    assert lcg.new_findings("print(os.environ)", "print(os.environ)") == []
    assert lcg.new_findings("print(os.environ)", "x = 1") == []
    assert lcg.new_findings("def (:", "x = 1") == []              # a clean file needs no baseline to be called clean


def test_new_findings_tells_the_same_statement_in_two_categories_apart():
    held = "def a(event, context):\n    h = event['headers']\n    print(h)\n"
    added = "def b(event, context):\n    h = event['body']\n    print(h)\n"          # the same text, another object
    # the added statement comes FIRST: matched on its text alone it would take the held statement's place
    assert [f.category for f in lcg.new_findings(held, added + held)] == ["message-body"]


def test_scan_answers_none_for_text_that_does_not_parse():
    assert lcg.scan("def (:") is None
    assert lcg.scan("x = '\x00'") is None or lcg.scan("x = '\x00'") == []


def test_scan_flag_lists_what_a_tree_already_holds(tmp_path, capsys):
    (tmp_path / "sub").mkdir()
    (tmp_path / "node_modules").mkdir()
    (tmp_path / ".git").mkdir()
    for skipped in ("__pycache__", ".venv", "venv"):
        (tmp_path / skipped).mkdir()
        (tmp_path / skipped / "z.py").write_text("import os\nprint(os.environ)\n", encoding="utf-8")
    (tmp_path / "a.py").write_text("import os\nprint(os.environ)\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("print(1)\n", encoding="utf-8")
    (tmp_path / "c.py").write_text("def (:\n", encoding="utf-8")
    (tmp_path / "sub" / "d.py").write_text("import sys\nprint(sys.argv)\n", encoding="utf-8")
    (tmp_path / "node_modules" / "x.py").write_text("import os\nprint(os.environ)\n", encoding="utf-8")
    (tmp_path / ".git" / "y.py").write_text("import os\nprint(os.environ)\n", encoding="utf-8")
    (tmp_path / "notes.md").write_text("print(os.environ)\n", encoding="utf-8")
    assert lcg.main(["--scan", str(tmp_path)]) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    *hits, summary = rows
    assert summary == {"files": 4, "unparseable": 1, "findings": 2}
    assert sorted((Path(h["path"]).name, h["line"], h["category"], h["sink"]) for h in hits) == [
        ("a.py", 2, "env-dump", "print"), ("d.py", 2, "arg-list", "print")]
    assert lcg.main(["--scan", str(tmp_path / "a.py")]) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {"files": 1, "unparseable": 0, "findings": 1}


def test_the_census_flag_skips_an_explicit_file_that_is_not_python_or_is_missing(tmp_path, capsys):
    (tmp_path / "notes.md").write_text("import os\nprint(os.environ)\n", encoding="utf-8")
    assert lcg.main(["--scan", str(tmp_path / "notes.md"), str(tmp_path / "missing.py")]) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {"files": 0, "unparseable": 0, "findings": 0}


def test_a_tree_too_deep_for_the_walk_fails_open_and_does_not_crash():
    deep = "x = " + " + ".join(["1"] * 3000) + "\n"      # parses, then exceeds the recursion limit in the walk
    verdict = lcg.check("Write", {"content": deep}, "/nowhere/deep.py", record=False)
    assert verdict.decision in ("unavailable", "allow")   # which one depends on where this interpreter gives up


def test_the_census_goes_on_past_a_file_too_deep_to_walk(tmp_path, capsys):
    (tmp_path / "deep.py").write_text("x = " + " + ".join(["1"] * 3000) + "\n", encoding="utf-8")
    (tmp_path / "a.py").write_text("import os\nprint(os.environ)\n", encoding="utf-8")
    assert lcg.main(["--scan", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {"files": 2, "unparseable": 1, "findings": 1}


def test_the_census_flag_rejects_a_bad_command_line(capsys):
    assert lcg.main([]) == 2 and lcg.main(["--scan"]) == 2 and lcg.main(["--bogus", "x"]) == 2
    assert "usage" in capsys.readouterr().err


def test_the_gate_and_its_hook_log_no_credential_shape_themselves():
    for path in (Path(lcg.__file__), HOOK_PY, Path(__file__)):
        assert lcg.scan(path.read_text(encoding="utf-8")) == [], path.name


# --- the registry names the gate and the hook really calls it ---------------------------------------------------------

def test_the_gate_is_registered_and_the_hook_calls_it_before_agent_resolution_and_only_for_python():
    import yaml
    reg = yaml.safe_load((REPO / "core" / "config" / "gates.yaml").read_text(encoding="utf-8"))
    gate = {g["id"]: g for g in reg["gates"]}[lcg.GATE_ID]
    assert gate["script"] == "core/scripts/log_credential_gate.py" and (REPO / gate["script"]).is_file()
    assert gate["instrumented"] is True and gate["retirement_eligible"] is False and gate["override_flag"] is None
    assert {Path(s["file"]).name for s in gate["sites"]} == {"path-resolution-hook.py"}
    src = HOOK_PY.read_text(encoding="utf-8")
    suffix, imported, resolve = (src.index('endswith(".py")'), src.index("from log_credential_gate import"),
                                 src.index("# --- Resolve agent binding ---"))
    assert suffix < imported < resolve and lcg.GATE_ID in src
    assert src.index("from log_credential_gate import") < src.index("# --- Harness-scratchpad deny")


# --- the hook, through the production shape ---------------------------------------------------------------------------
# The harness runs `bash core/scripts/path-resolution-hook.sh` with the tool call as JSON on stdin and no
# MIND_AGENT in its environment (guard-1742: a hand-run with the agent set is a different shape).

pytestmark_hook = pytest.mark.skipif(shutil.which(BASH) is None, reason="needs bash")


def _hook_site(tmp_path, text=HANDLER, name="svc/handler.py"):
    (tmp_path / "meta").mkdir(exist_ok=True)
    (tmp_path / "world").mkdir(exist_ok=True)
    site = tmp_path / "repo" / name
    site.parent.mkdir(parents=True, exist_ok=True)
    site.write_text(_src(text), encoding="utf-8")
    return site


def _env(tmp_path, log):
    env = {k: v for k, v in os.environ.items() if k not in ("MIND_AGENT", "MIND_SID", "GATE_LOG_ALLOW_PYTEST")}
    env.update({"STORAGE_BACKEND": "local", "PROJECT_ROOT": str(REPO).replace("\\", "/"),
                "MIND_META": str(tmp_path / "meta"), "MIND_WORLD": str(tmp_path / "world")})
    if log:
        env["GATE_LOG_ALLOW_PYTEST"] = "1"
    return env


def _payload(path, tool, old, new):
    path = str(path)
    tin = {"Write": {"file_path": path, "content": new},
           "Edit": {"file_path": path, "old_string": old, "new_string": new},
           "MultiEdit": {"file_path": path, "edits": [{"old_string": old, "new_string": new}]}}[tool]
    return {"tool_name": tool, "tool_input": tin, "session_id": "unbound-test"}


def _run_hook(tmp_path, payload, *, log=False):
    return subprocess.run([BASH, HOOK_SH.as_posix()], input=json.dumps(payload), env=_env(tmp_path, log),
                          cwd=str(REPO), capture_output=True, text=True, timeout=120)


def _decision(p):
    if not p.stdout.strip():
        return "approve", ""
    hs = json.loads(p.stdout)["hookSpecificOutput"]
    return hs["permissionDecision"], hs["permissionDecisionReason"]


def _gate_rows(tmp_path):
    rows = []
    for f in sorted((tmp_path / "meta").glob("gate-firings*.jsonl")):
        rows += [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [r for r in rows if r["gate_id"] == lcg.GATE_ID]


@pytestmark_hook
@pytest.mark.parametrize("tool", ["Write", "Edit", "MultiEdit"])
def test_the_hook_denies_each_write_tool_with_no_agent_bound(tmp_path, tool):
    site = _hook_site(tmp_path)
    old = "count = 1"
    new = "logger.info(event)\n    count = 1"
    full = _src(HANDLER).replace(old, new)
    p = _run_hook(tmp_path, _payload(site, tool, old, full if tool == "Write" else new))
    decision, reason = _decision(p)
    assert (p.returncode, decision) == (0, "deny"), p.stderr
    assert lcg.GATE_ID in reason and "guard-4525" in reason and "inbound event" in reason and "line 2" in reason


@pytestmark_hook
@pytest.mark.parametrize("old,new", [
    ("count = 1", "count = 2"),                                                  # another line
    ("count = 1", "logger.info(sorted(event))\n    count = 1"),                   # a projection
    ("count = 1", "logger.info(len(event['body']))\n    count = 1"),
    ("count = 1", "logger.info(redact(event))\n    count = 1"),
])
def test_the_hook_still_admits_work_that_logs_no_whole_object(tmp_path, old, new):
    site = _hook_site(tmp_path)
    p = _run_hook(tmp_path, _payload(site, "Edit", old, new))
    assert (p.returncode, p.stdout.strip()) == (0, "")


@pytestmark_hook
def test_the_hook_admits_a_file_that_is_not_python_even_when_the_text_would_be_refused(tmp_path):
    site = _hook_site(tmp_path, "notes\n", "docs/notes.md")
    p = _run_hook(tmp_path, _payload(site, "Write", "", "logger.info(event)\n"))
    assert (p.returncode, p.stdout.strip()) == (0, "")


@pytestmark_hook
def test_the_hook_reads_a_relative_spelling_of_the_path_the_same_way(tmp_path):
    site = _hook_site(tmp_path)
    relative = os.path.relpath(site, REPO)                                       # the spelling skills actually use
    assert not os.path.isabs(relative)
    p = _run_hook(tmp_path, _payload(relative, "Edit", "count = 1", "logger.info(event)\n    count = 1"))
    assert _decision(p)[0] == "deny"


@pytestmark_hook
def test_the_hook_leaves_labelled_rows_and_never_the_text(tmp_path):
    site = _hook_site(tmp_path)
    deny = _run_hook(tmp_path, _payload(site, "Edit", "count = 1", "logger.info(event, '" + SENTINEL + "')\n    count = 1"), log=True)
    assert _decision(deny)[0] == "deny" and SENTINEL not in deny.stdout + deny.stderr
    assert _decision(_run_hook(tmp_path, _payload(site, "Edit", "count = 1", "count = 2  # " + SENTINEL), log=True))[0] == "approve"
    rows = _gate_rows(tmp_path)
    assert [(r["decision"], r["extra"]["decision_path"]) for r in rows] == [("block", "refuse_new_statement")]
    assert rows[0]["trigger_matched"] == "inbound-event" and rows[0]["caller"] == "path-resolution-hook"
    blob = "\n".join(f.read_text(errors="replace") for f in tmp_path.rglob("*") if f.is_file() and f != site)
    assert SENTINEL not in blob, "no store may receive the text that was written"


@pytestmark_hook
def test_a_broken_gate_module_fails_open_and_the_hook_leaves_a_fail_open_row(tmp_path):
    site = _hook_site(tmp_path)
    # the hook's own except branch: the module is present in sys.modules but has no `check`
    code = ("import sys, types, runpy; sys.modules['log_credential_gate'] = "
            "types.ModuleType('log_credential_gate'); runpy.run_path(%r, run_name='__main__')" % str(HOOK_PY))
    payload = _payload(site, "Edit", "count = 1", "logger.info(event)\n    count = 1")
    p = subprocess.run([sys.executable, "-c", code], input=json.dumps(payload), env=_env(tmp_path, True),
                       cwd=str(REPO), capture_output=True, text=True, timeout=120)
    assert (p.returncode, p.stdout.strip()) == (0, "")
    [row] = _gate_rows(tmp_path)
    assert (row["decision"], row["gate_error"], row["caller"]) == ("fail_open", "ImportError", "path-resolution-hook")
    assert row["extra"]["decision_path"] == "hook_import_failed"
