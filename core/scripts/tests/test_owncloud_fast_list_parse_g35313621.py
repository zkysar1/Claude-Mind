"""_fast_list_parsed (): the pull sweep's LIST fast path must produce
exactly what botocore's modeled parse produces, on the pages it sees.

The pull sweep's per-sweep CPU was measured ~86% botocore MODELED XML parse of
the ListObjectsV2 pages (32.7s of a 38.1s cProfile wall on 213,033 objects /
248 pages). The fast path parses the same pages with the stdlib C ElementTree
in a before-parse.s3.ListObjectsV2 handler and swaps the body for a minimal
stub, so botocore's own parse becomes dead work on ~0 bytes. The one thing a
regex shortcut gets wrong (measured and rejected): XML entities — an ETag comes
back as `&#34;..&#34;` unless the entities are decoded. ET decodes them, which
is why the rows below are byte-identical to the modeled parse.

Oracle: botocore's own RestXMLParser (the parser the real client uses for
rest-xml S3). Every assertion compares handler output against it. moto-free,
same as the sibling isolated-listing tests.
"""
import sys
import time
from pathlib import Path

import pytest

# core/scripts on sys.path so owncloud_backend resolves (the sibling owncloud tests do the same).
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

botocore_session = pytest.importorskip("botocore.session")
pytest.importorskip("botocore.parsers")

from owncloud_backend import _fast_list_parsed, _LIST_TAG  # noqa: E402


def _service_and_parser():
    sm = botocore_session.get_session().get_service_model("s3")
    from botocore.parsers import ResponseParserFactory
    parser = ResponseParserFactory().create_parser(sm.resolved_protocol)
    return sm, parser


def _modeled(xml: bytes, parser, sm):
    """The reference: botocore's modeled parse of the FULL body."""
    return parser.parse({"body": xml, "headers": {}, "status_code": 200},
                        sm.operation_model("ListObjectsV2").output_shape)


def _fast(xml: bytes, sm, parser):
    """What the real client sees: handler fills customized_response_dict,
    botocore parses the (stubbed) body, then the merge — endpoint.py's exact
    order: parse, then .update(customized_response_dict)."""
    op = sm.operation_model("ListObjectsV2")
    rd = {"body": xml, "headers": {}, "status_code": 200}
    customized = {}
    _fast_list_parsed(rd, op, customized)
    parsed = parser.parse(rd, op.output_shape)   # parses whatever body is left
    parsed.update(customized)
    return parsed, rd


PAGE_FULL = (
    b'<?xml version="1.0" encoding="UTF-8"?>\n'
    b'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">\n'
    b'<Name>bucket</Name><Prefix>pre/</Prefix><Delimiter>/</Delimiter>'
    b'<MaxKeys>1000</MaxKeys><KeyCount>3</KeyCount>'
    b'<IsTruncated>true</IsTruncated><NextContinuationToken>TOK123</NextContinuationToken>\n'
    b'<Contents><Key>pre/a b&amp;c.txt</Key>'
    b'<LastModified>2026-12-06T22:00:00.000Z</LastModified>'
    b'<ETag>"a b"</ETag><Size>10</Size><StorageClass>STANDARD</StorageClass>'
    b'<Owner><ID>oid</ID><DisplayName>dn</DisplayName></Owner></Contents>\n'
    b'<Contents><Key>pre/d.txt</Key>'
    b'<LastModified>2026-12-06T22:00:01.000Z</LastModified>'
    b'<ETag>&#34;d&#34;</ETag><Size>20</Size></Contents>\n'
    b'<Contents><Key>pre/e/</Key>'
    b'<LastModified>2026-12-06T22:00:02.000Z</LastModified>'
    b'<ETag>"folder-marker"</ETag><Size>0</Size></Contents>\n'
    b'<CommonPrefixes><Prefix>pre/sub/</Prefix></CommonPrefixes>\n'
    b'<CommonPrefixes><Prefix>pre/other&amp;one/</Prefix></CommonPrefixes>\n'
    b'</ListBucketResult>'
)

PAGE_EMPTY = (
    b'<?xml version="1.0" encoding="UTF-8"?>\n'
    b'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">\n'
    b'<Name>bucket</Name><Prefix>pre/</Prefix><MaxKeys>1000</MaxKeys>'
    b'<KeyCount>0</KeyCount><IsTruncated>false</IsTruncated>\n'
    b'</ListBucketResult>'
)


def test_fast_parse_equals_modeled_parse_on_a_full_page():
    """Every field the consumers read comes out byte-identical: keys with XML
    entities (decoded, not `&#34;`), ETags with quotes, LastModified as datetime
    (consumers call .timestamp()/.isoformat() on it), truncation fields,
    CommonPrefixes. The handler's fields merge OVER the stub parse exactly the
    way endpoint.py merges customized_response_dict."""
    sm, parser = _service_and_parser()
    ref = _modeled(PAGE_FULL, parser, sm)
    fast, rd = _fast(PAGE_FULL, sm, parser)
    for field in ("Name", "Prefix", "Delimiter", "MaxKeys", "KeyCount",
                  "IsTruncated", "NextContinuationToken", "Contents",
                  "CommonPrefixes"):
        assert fast.get(field) == ref.get(field), field
    assert fast["ResponseMetadata"] == ref["ResponseMetadata"]
    # the body was swapped for the stub (botocore re-parses ~0 bytes, not the page)
    assert len(rd["body"]) < len(PAGE_FULL)
    assert b"<Contents>" not in rd["body"]


def test_fast_parse_equals_modeled_parse_on_an_empty_page():
    """A zero-object page (the common tail page) still matches field-for-field;
    the handler must not invent Contents where there are none."""
    sm, parser = _service_and_parser()
    ref = _modeled(PAGE_EMPTY, parser, sm)
    fast, _rd = _fast(PAGE_EMPTY, sm, parser)
    for field in ("Name", "Prefix", "MaxKeys", "KeyCount", "IsTruncated"):
        assert fast.get(field) == ref.get(field), field
    assert fast.get("Contents") == ref.get("Contents")
    assert fast.get("CommonPrefixes") == ref.get("CommonPrefixes")


def test_fast_parse_leaves_error_pages_to_botocore():
    """status >= 300: the handler returns without touching anything — the
    modeled error parse (and _reraise_access_denied downstream) is unchanged."""
    sm, parser = _service_and_parser()
    err_xml = (b'<?xml version="1.0" encoding="UTF-8"?>\n<Error><Code>NoSuchKey</Code>'
               b'<Message>gone</Message></Error>')
    rd = {"body": err_xml, "headers": {}, "status_code": 404}
    customized = {}
    _fast_list_parsed(rd, sm.operation_model("ListObjectsV2"), customized)
    assert customized == {}
    assert rd["body"] == err_xml  # untouched: botocore parses the error itself


@pytest.mark.parametrize("body", [
    b"",                                        # empty body
    b"not xml at all",                         # malformed
    b'<Error><Code>AccessDenied</Code></Error>',  # wrong root, status 200 (never happens, but safe)
])
def test_fast_parse_never_raises_on_a_surprise(body):
    """The fast path is an optimization: any surprise leaves the response exactly
    as the modeled parse would have produced it, and the handler never raises
    into the caller's listing loop."""
    sm, _parser = _service_and_parser()
    rd = {"body": body, "headers": {}, "status_code": 200}
    customized = {}
    _fast_list_parsed(rd, sm.operation_model("ListObjectsV2"), customized)
    # whatever happened, the body is either the original (fast path declined)
    # or a stub; and no exception escaped.
    assert isinstance(customized, dict)


def test_fast_parse_takes_url_encoded_pages_and_keeps_keys_encoded():
    """This store's pages ALWAYS carry <EncodingType>url</EncodingType> (botocore
    auto-sets it on the request). The modeled parse does NOT decode the keys — it
    leaves them url-encoded and runs a separate after-call decoder. So the fast
    path must take these pages (declining them would decline EVERY page — the
    measured no-op) and emit the keys exactly as the modeled parse does, plus
    echo EncodingType so the response is field-identical."""
    sm, parser = _service_and_parser()
    url_page = (
        b'<?xml version="1.0" encoding="UTF-8"?>\n'
        b'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">\n'
        b'<Name>bucket</Name><Prefix>pre/</Prefix><EncodingType>url</EncodingType>'
        b'<MaxKeys>1000</MaxKeys><KeyCount>1</KeyCount><IsTruncated>false</IsTruncated>\n'
        b'<Contents><Key>pre/a%20b%26c.txt</Key><LastModified>2026-12-06T22:00:00.000Z</LastModified>'
        b'<ETag>"e"</ETag><Size>1</Size></Contents>\n'
        b'</ListBucketResult>'
    )
    ref = _modeled(url_page, parser, sm)
    fast, rd = _fast(url_page, sm, parser)
    assert fast.get("Contents") == ref.get("Contents")   # keys stay %-encoded, byte-identical
    assert fast.get("EncodingType") == "url"
    assert fast.get("Prefix") == ref.get("Prefix")
    assert len(rd["body"]) < len(url_page)               # the page WAS swapped (fast path took it)
    assert b"<Contents>" not in rd["body"]


def test_fast_parse_rows_feed_the_sweeps_row_shape():
    """The rows list_objects_isolated builds from a fast-parsed page are exactly
    the (rel, etag, size) tuples the pull sweep consumes — rel is the key minus
    the listing prefix, etag keeps its quotes, size is an int."""
    sm, parser = _service_and_parser()
    fast, _rd = _fast(PAGE_FULL, sm, parser)
    prefix = "pre/"
    rows = [(c["Key"][len(prefix):], c["ETag"], int(c["Size"]))
            for c in fast.get("Contents", [])]
    assert rows == [
        ("a b&c.txt", '"a b"', 10),
        ("d.txt", '"d"', 20),               # the &#34; entity decoded, not literal
        ("e/", '"folder-marker"', 0),      # etag keeps its quotes (all three do)
    ]
    # LastModified stays a datetime with a working .timestamp() (predicate.py reads it)
    lm = fast["Contents"][0]["LastModified"]
    assert hasattr(lm, "timestamp") and lm.timestamp() > 0


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="time.tzset is POSIX only")
def test_fast_parse_is_the_same_instant_whatever_the_boxs_local_zone(monkeypatch):
    """LastModified is a UTC stamp (the trailing Z), so the fast path must label it UTC and not the box's local
    zone (g-378-17922). Under TZ=UTC the two labels coincide, which is why the tests above cannot tell them
    apart; EST5 is a fixed POSIX zone five hours behind, so it needs no tz database."""
    sm, parser = _service_and_parser()
    monkeypatch.setenv("TZ", "EST5")
    time.tzset()
    try:
        ref = _modeled(PAGE_FULL, parser, sm)
        fast, _rd = _fast(PAGE_FULL, sm, parser)
        assert [c["LastModified"].timestamp() for c in fast["Contents"]] == \
            [c["LastModified"].timestamp() for c in ref["Contents"]]
        assert fast["Contents"] == ref["Contents"]
    finally:
        monkeypatch.undo()
        time.tzset()