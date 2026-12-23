"""The ONE canonical spelling of a filesystem path for scope tests ().

A Windows host opens the SAME file under spellings the file system folds but a literal test does not:
an upper-case component or ``.MD`` suffix, a name ending in a dot, an NTFS ``::$DATA`` stream suffix.
Those are the same file, so a fence that decides scope by the path's words as written skips them. This
module is the single source of truth for folding them, shared by the three layers that must agree
exactly (test_hook_dispatch_path_needles.py asserts they give the same verdict for every path):

  * tree_write_fence.in_scope / _key   (the python fence),
  * hook_registry._lacks_path_needle   (the dispatcher port over the registry path needle),
  * tree-write-fence.sh _in_scope_hint (the launcher's bash front-end).

Rules (literal ops only — rb-3499: NEVER os.path.abspath, which is platform-relative and would
prepend a drive letter on one OS and no-op on the other; and no os.path.resolve, which is likewise
host-dependent and would desynchronise the three layers on a path that does not exist):

  1. every backslash becomes a slash (the one separator form both tiers compare);
  2. a ``\\\\?\\`` / ``\\\\.\\`` extended-length prefix is dropped (guard-507: deep tree paths route
     through it for I/O; dropping it here only affects the scope decision, never how the file opens);
  3. an NTFS ``::...`` data-stream suffix is stripped;
  4. trailing dots and spaces are stripped from EVERY segment (Win32 folds them: ``tree.`` IS ``tree``,
     ``node.md.`` IS ``node.md``), which also folds a trailing ``.`` on the whole path;
  5. ASCII case is folded to lower, so a lowercase registry needle matches an upper-case spelling
     without an inline flag the ERE port refuses. ASCII-only: a Unicode fold would desynchronise the
     layers on any non-ASCII path (the needle subset rejects non-ASCII).

Every step is a pure simplification toward the canonical form the old loose-substring test already
accepted, so a path the OLD scope admitted stays admitted (removed set empty, g-378-19075 outcome 4):
the steps can only ADMIT spellings that denote a real node, never flip an admitted path out. The
marker stays a loose substring (NOT tightened to a segment-aligned run) so ``trees``/``xknowledge``
keep their existing verdicts; that looseness is a known-accepted false positive, not this change's.
"""


def canonical_path(path):
    """The canonical scope spelling of ``path`` (see the module docstring for the rules). Returns ""
    for an empty/None path. Filesystem-free and deterministic on every OS."""
    if not path:
        return ""
    p = str(path).replace("\\", "/")
    if p.startswith("//?/"):
        p = p[4:]
    elif p.startswith("//./"):
        p = p[3:]
    # strip an NTFS alternate data stream suffix (::...) — the stream tag is case-insensitive
    idx = p.find("::")
    if idx != -1:
        p = p[:idx]
    # fold trailing dots/spaces per segment (Win32), and drop any segment they empty
    segs = []
    for seg in p.split("/"):
        seg = seg.rstrip(". ")
        if seg:
            segs.append(seg)
    p = "/".join(segs)
    # ASCII case fold so the lowercase registry needle matches an upper-case spelling
    return "".join(c.lower() if "A" <= c <= "Z" else c for c in p)