"""YAML reads at libyaml's speed that never refuse what the pure-Python loader read.

CSafeLoader drives the same SafeConstructor as SafeLoader, so on any document both
accept they build identical objects. Measured 2026-10-28 on the largest files the
hot readers open it is 6.8-13.5x faster (g-115-13511).

The two SCANNERS accept slightly different documents, though:

  * libyaml parses a tab after ``key:`` and a tab inside a plain scalar, which the
    pure scanner rejects. Harmless: a reader gains documents.
  * libyaml REJECTS a lone-surrogate escape such as ``"\\uD800"``, which the pure
    scanner accepts. The default Dumper writes exactly that escape whenever a value
    holds a lone surrogate, and a JSON request body can carry one (server.py has
    met a persisted U+DC9D, g-115-777). A C-only reader would refuse a document
    its own writer produced.
  * libyaml encodes text to UTF-8 before it scans, so a raw lone-surrogate
    CHARACTER raises UnicodeEncodeError, outside the YAMLError tree callers catch;
    the pure scanner raises ReaderError for it.

So ``safe_load`` retries with SafeLoader whenever the C loader refuses: a reader
moved onto it keeps every document it used to read, and a document neither
scanner accepts raises SafeLoader's own error, exactly as ``yaml.safe_load`` did.
A retried document costs libyaml's partial scan on top of the pure parse it
always paid, so no read is slower than about the old one.
"""
from __future__ import annotations

import yaml


def safe_load(stream, loader=None):
    """``yaml.safe_load`` through libyaml when present, the pure scanner on refusal.

    ``stream`` is text, bytes or a readable file object. ``loader`` defaults to
    CSafeLoader (SafeLoader when this PyYAML has no libyaml); a caller that keeps
    its loader in a patchable module global passes it here.
    """
    if loader is None:
        loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    name = getattr(stream, "name", None)
    if hasattr(stream, "read"):
        stream = stream.read()  # a retry must parse the same text again
    try:
        try:
            return yaml.load(stream, Loader=loader)
        except (yaml.YAMLError, UnicodeEncodeError):
            if loader is yaml.SafeLoader:
                raise
            return yaml.load(stream, Loader=yaml.SafeLoader)
    except yaml.YAMLError as err:
        # The parser saw text, not the file, so put the file's name back where it stood.
        for part in (err, getattr(err, "context_mark", None), getattr(err, "problem_mark", None)):
            if name and hasattr(part, "name"):
                part.name = name
        raise
