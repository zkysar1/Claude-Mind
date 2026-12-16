"""Tests for call_shape_census.py (gap-048).

The two failure modes gap-048 names are both MEASURED defects, so each gets a
test that fails if the defense is removed:

  (a) false POSITIVE — usage strings / declarations / docs counted as callers
  (b) false NEGATIVE — a git rc=128 pathspec-magic fatal rendered as a clean
      zero because stderr was swallowed (guard-1926)

Plus the defect this tool shipped with and was caught by its own acceptance
check: the primary input is a CLI FLAG, so a dash-leading identifier must
survive BOTH git's option parser and argparse's.

Plus, since g-115-14746: the identifier's own DEFINITION must not read as a call (a
symbol that is only defined is LATENT), no definition rule may be wide enough to
swallow a real call (the positive controls), and JS/TS test files are tests.

Plus, since g-378-17922: a type keyword (class, interface, enum, struct, trait) is a definition only with a tail that
opens its body or header, because 'struct stat st;' USES the type and must not read as its definition.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import call_shape_census as csc  # noqa: E402


# ── (a) classification: the false-POSITIVE direction ────────────────────────

@pytest.mark.parametrize(
    "path,line,expected",
    [
        ("README.md", "run with --since 24h", "doc"),
        ("core/scripts/tests/test_x.py", "cmd = ['--since', '1h']", "test"),
        ("core/scripts/x.py", "# --since is optional", "comment"),
        ("core/scripts/x.sh", "  # pass --since here", "comment"),
        ("core/scripts/x.py", 'ap.add_argument("--since", default=None)', "declaration"),
        ("core/scripts/x.sh", 'echo "Usage: x.sh --since <dur>"', "usage_string"),
        ("core/scripts/x.sh", "  --since <duration>", "usage_string"),
        ("core/scripts/x.sh", "  --since DURATION", "usage_string"),
        ("core/scripts/x.sh", "  --since {dur}", "usage_string"),
        # the live shape: an actual value passed at a call site
        ("core/scripts/x.sh", "bash board-read.sh --since 720h", "live"),
        ("core/scripts/x.py", 'subprocess.run([p, "--since", val])', "live"),
    ],
)
def test_classify_separates_live_calls_from_mentions(path, line, expected):
    assert csc.classify(path, line, "--since") == expected


def test_file_class_is_decided_before_line_shape():
    """A usage banner inside a doc is a doc hit — the ordering is load-bearing
    and documented, so pin it rather than leave it to the next reader."""
    assert csc.classify("docs/x.md", "Usage: x --since <dur>", "--since") == "doc"


def test_test_paths_are_recognised_by_all_three_conventions():
    for p in ("core/scripts/tests/x.py", "tests/x.py", "pkg/x_test.py", "pkg/test_x.py"):
        assert csc._is_test_path(p), p
    assert not csc._is_test_path("core/scripts/contest_helper.py")


# ── (b) the false-NEGATIVE direction: a fatal must never become a zero ──────

def test_pathspec_magic_fatal_raises_and_is_never_a_zero(tmp_path):
    """guard-1926: `git grep -- :!<path>` with unimplemented magic exits 128.
    Under `2>/dev/null` that reads exactly like 'nothing consumes this symbol'."""
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "a.py").write_text("x = 1  # --since\n")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)

    with pytest.raises(csc.GitGrepFatal) as exc:
        csc.census("--since", tmp_path, [":(weirdmagic)core"])
    assert "128" in str(exc.value)
    assert "pathspec magic" in str(exc.value).lower()


def test_cli_returns_rc_2_and_verdict_fatal_on_a_git_failure(tmp_path, capsys):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "a.py").write_text("x = 1  # --since\n")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)

    rc = csc.main(["-e", "--since", "--repo", str(tmp_path), "--exclude", ":(weirdmagic)core"])
    assert rc == 2
    err = capsys.readouterr().err
    assert json.loads(err)["verdict"] == "FATAL"


def test_stderr_is_captured_not_discarded():
    """The whole mechanism behind failure mode (b) is the /dev/null redirect.
    Assert the source never grows one back."""
    src = Path(csc.__file__).read_text()
    # Check the CODE, not the prose: the module docstring names the hazard
    # verbatim, so a bare substring test matches its own warning. In Python the
    # discard is `subprocess.DEVNULL`, and that is what must never appear.
    assert "DEVNULL" not in src
    assert "capture_output=True" in src
    assert "stderr" in src


# ── the positive control: LATENT vs ABSENT vs LIVE ──────────────────────────

def _repo(tmp_path, files):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    for name, body in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path


def test_latent_when_present_but_no_live_call(tmp_path):
    repo = _repo(tmp_path, {"README.md": "pass --since <dur>\n"})
    r = csc.census("--since", repo)
    assert r["verdict"] == "LATENT"
    assert r["live_calls"] == 0
    # the control MUST have run, and must be non-zero — that is what makes
    # LATENT distinguishable from ABSENT
    assert r["positive_control_total"] == 1


def test_absent_when_identifier_appears_nowhere(tmp_path):
    repo = _repo(tmp_path, {"README.md": "nothing here\n"})
    r = csc.census("--nope", repo)
    assert r["verdict"] == "ABSENT"
    assert r["positive_control_total"] == 0


def test_live_skips_the_control_entirely(tmp_path):
    repo = _repo(tmp_path, {"run.sh": "board-read.sh --since 720h\n"})
    r = csc.census("--since", repo)
    assert r["verdict"] == "LIVE"
    assert r["live_calls"] == 1
    # No zero is being reported, so no control is needed; null records that.
    assert r["positive_control_total"] is None


def test_a_naive_count_would_overstate_the_live_population(tmp_path):
    """The value of the whole tool in one assertion."""
    repo = _repo(
        tmp_path,
        {
            "README.md": "use --since <dur>\n",
            "cli.py": 'ap.add_argument("--since")\n',
            "help.sh": 'echo "Usage: x --since <dur>"\n',
            "run.sh": "x.sh --since 24h\n",
        },
    )
    r = csc.census("--since", repo)
    assert r["total_occurrences"] == 4
    assert r["live_calls"] == 1  # a naive `git grep -c` would say 4


# ── the shipped defect: a dash-leading identifier must survive both parsers ──

@pytest.mark.parametrize(
    "argv",
    [["-e", "--since"], ["-e--since"], ["--identifier=--since"]],
)
def test_all_three_dash_leading_arg_forms_work(tmp_path, capsys, argv):
    repo = _repo(tmp_path, {"run.sh": "x.sh --since 24h\n"})
    rc = csc.main(argv + ["--repo", str(repo), "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["identifier"] == "--since"
    assert out["verdict"] == "LIVE"


def test_git_receives_the_pattern_behind_dash_e(tmp_path):
    """Without `-e`, git parses `--since` as its own option and exits 129."""
    src = Path(csc.__file__).read_text()
    assert '"-e", identifier' in src


def test_plain_symbol_still_works_as_a_positional(tmp_path, capsys):
    repo = _repo(tmp_path, {"run.js": "listEnvironmentsVerified()\n"})
    rc = csc.main(["listEnvironmentsVerified", "--repo", str(repo), "--json"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "LIVE"


def test_exported_symbol_split_reproduces_encounter_two(tmp_path, capsys):
    """Encounter 2: listEnvironmentsVerified vs listEnvironments — the narrower
    symbol is a substring of nothing, the broader one matches both, so the
    census must report them at different live counts."""
    repo = _repo(
        tmp_path,
        {
            "a.ts": "import { listEnvironmentsVerified } from './x';\nlistEnvironmentsVerified();\n",
            "b.ts": "listEnvironments();\n",
            "docs.md": "listEnvironments is deprecated\n",
        },
    )
    verified = csc.census("listEnvironmentsVerified", repo)
    plain = csc.census("listEnvironments", repo)
    assert verified["live_calls"] == 2
    # the plain name matches the Verified occurrences too — that overlap is the
    # thing the encounter had to reason about, so pin it rather than hide it
    assert plain["live_calls"] > verified["live_calls"]
    assert plain["counts_by_shape"].get("doc") == 1


# ── : the identifier's own DEFINITION is not a call ──────────────
#
# classify() answered "live" for every hit no earlier rule claimed, so a symbol
# that was only DEFINED read LIVE and a JS/TS test file counted as a caller.
# Every fixture below goes through the production classify(), never a copy of
# its patterns (guard-4323).

DEFINITION_LINES = [
    # TypeScript / JavaScript
    ("src/api.ts", "export async function frobnicate(x: string): Promise<void> {", "frobnicate"),
    ("src/api.ts", "export function frobnicate(x: string) {", "frobnicate"),
    ("src/api.ts", "export default function frobnicate() {", "frobnicate"),
    ("src/api.ts", "function* frobnicate() {", "frobnicate"),
    ("src/api.ts", "export const frobnicate = async (x: string) => {", "frobnicate"),
    ("src/api.ts", "const frobnicate: Handler = (x) => x;", "frobnicate"),
    ("src/api.js", "let frobnicate;", "frobnicate"),
    ("src/store.ts", "export const $store = createStore();", "$store"),
    ("src/svc.ts", "  public async frobnicate(x: string): Promise<void> {", "frobnicate"),
    ("src/svc.ts", "  private readonly frobnicate = () => {};", "frobnicate"),
    # Python
    ("lib/util.py", "def frobnicate(x):", "frobnicate"),
    ("lib/util.py", "    def frobnicate(self, x):", "frobnicate"),
    ("lib/util.py", "async def frobnicate(x):", "frobnicate"),
    ("lib/util.py", "class Widget:", "Widget"),
    # a longer or prefixed name on the same line is a different word, not a second use
    ("lib/util.py", "def frobnicate(x): return my_frobnicate(x)", "frobnicate"),
    ("lib/util.py", "def frobnicate(x): return frobnicate_all(x)", "frobnicate"),
    # Java
    ("src/Svc.java", "    public boolean frobnicate(String s) {", "frobnicate"),
    ("src/Svc.java", "    @Override public boolean frobnicate(String s) {", "frobnicate"),
    ("src/Svc.java", "    private static <T> List<T> frobnicate(T x) {", "frobnicate"),
    ("src/Svc.java", "    public Widget(String name) {", "Widget"),
    ("src/Svc.java", "    public static final int frobnicate = 5;", "frobnicate"),
    # Ruby, Lua, Rust, Go, Kotlin
    ("lib/util.rb", "  def self.frobnicate(x)", "frobnicate"),
    ("lib/mod.lua", "local function frobnicate(x)", "frobnicate"),
    ("lib/mod.lua", "function M.frobnicate(x)", "frobnicate"),
    ("lib/mod.lua", "function M:frobnicate(x)", "frobnicate"),
    ("lib/mod.lua", "function Foo.bar(x)", "Foo.bar"),
    ("lib/mod.lua", "local frobnicate = function(x)", "frobnicate"),
    ("src/lib.rs", "pub fn frobnicate(x: u32) -> u32 {", "frobnicate"),
    ("src/lib.go", "func frobnicate(x int) int {", "frobnicate"),
    ("src/lib.kt", "fun frobnicate(x: Int): Int {", "frobnicate"),
    # a type keyword defines the name only with a tail that opens its body or header ()
    ("src/Svc.java", "public class Widget extends Base {", "Widget"),
    ("src/Svc.java", "class Widget implements Runnable", "Widget"),
    ("src/api.ts", "export interface Widget<T> {", "Widget"),
    ("src/api.ts", "interface Widget extends Base {", "Widget"),
    ("src/a.c", "struct frobnicate {", "frobnicate"),
    ("src/a.c", "enum frobnicate {", "frobnicate"),
    ("src/a.cpp", "struct frobnicate : Base {", "frobnicate"),
    ("src/a.cpp", "class frobnicate: public Base", "frobnicate"),
    ("src/lib.rs", "pub trait Widget: Send {", "Widget"),
    ("src/lib.rs", "pub struct Widget(u32);", "Widget"),
    ("lib/util.py", "class Widget(Base):", "Widget"),
    ("src/lib.kt", "enum class Widget {", "Widget"),
    ("src/lib.swift", "enum Widget: Int {", "Widget"),
]


@pytest.mark.parametrize("path,line,identifier", DEFINITION_LINES)
def test_the_identifiers_own_definition_is_a_declaration(path, line, identifier):
    assert csc.classify(path, line, identifier) == "declaration"


# The positive control for the rules above. A rule wide enough to swallow a real
# call turns a LIVE verdict into LATENT without a sound, and that is the
# direction that hides a caller (guard-1723). Each near-miss is a line a looser
# rule would have called a definition.
CALL_LINES = [
    ("src/api.ts", "const x = await frobnicate(arg);", "frobnicate"),
    ("src/api.ts", "  return frobnicate(x);", "frobnicate"),
    ("src/api.ts", "await frobnicate(x);", "frobnicate"),
    ("src/api.ts", "frobnicate(x);", "frobnicate"),
    ("src/api.ts", "if (frobnicate(x)) {", "frobnicate"),
    # 'export default' also opens a call, so it is not a definition modifier
    ("src/api.ts", "export default frobnicate(Component);", "frobnicate"),
    # an import or a re-export is wiring a rename would break: it stays live
    ("src/api.ts", "import { frobnicate } from './x';", "frobnicate"),
    ("src/api.ts", "export { frobnicate } from './x';", "frobnicate"),
    # a require or import binding consumes the symbol, it does not define it
    ("src/api.js", "const frobnicate = require('./impl');", "frobnicate"),
    ("src/api.js", "const frobnicate = await import('./impl.js');", "frobnicate"),
    ("lib/util.py", "x = frobnicate(arg)", "frobnicate"),
    ("lib/util.py", "    result = self.frobnicate(x)", "frobnicate"),
    # 'async' is not a definition modifier: it opens 'async with f(x):' too
    ("lib/util.py", "async with frobnicate(x) as y:", "frobnicate"),
    ("lib/util.py", "def other(x=frobnicate(1)):", "frobnicate"),
    ("lib/util.py", "class Other(frobnicate):", "frobnicate"),
    ("lib/util.rb", "puts frobnicate(x)", "frobnicate"),
    ("src/Svc.java", "    boolean ok = frobnicate(x);", "frobnicate"),
    ("src/Svc.java", "    final int v = frobnicate(x);", "frobnicate"),
    ("src/Svc.java", "    private final Widget w = frobnicate(x);", "frobnicate"),
    ("src/Svc.java", "    public static void main(String[] a) { frobnicate(a); }", "frobnicate"),
    ("src/api.ts", "function other() { return frobnicate(1); }", "frobnicate"),
    ("lib/mod.lua", "local y = frobnicate(x)", "frobnicate"),
    ("lib/mod.lua", "function M.other(x) return frobnicate(x) end", "frobnicate"),
    # the definition and a call on ONE line: the call must not be hidden
    ("src/api.ts", "function frobnicate() {} frobnicate();", "frobnicate"),
    # a longer or prefixed name is not the identifier's definition
    ("lib/util.py", "def frobnicate_all(x):", "frobnicate"),
    ("lib/util.py", "def my_frobnicate(x):", "frobnicate"),
    # a type keyword before the name is a USE of the type unless a body or header tail follows ()
    ("src/a.c", "    struct stat st;", "stat"),
    ("src/a.c", "    struct frobnicate st;", "frobnicate"),
    ("src/a.c", "    static struct frobnicate cache[8];", "frobnicate"),
    ("src/a.c", "    const struct frobnicate *p = get();", "frobnicate"),
    ("src/a.c", "    return sizeof(struct frobnicate);", "frobnicate"),
    ("src/a.c", "    enum frobnicate mode = MODE_A;", "frobnicate"),
    ("src/a.c", "typedef struct frobnicate frobnicate_t;", "frobnicate"),
    # a space before '(' is a function pointer's declarator, not a base list or a constructor
    ("src/a.c", "    struct frobnicate (*cb)(int);", "frobnicate"),
    # a wrapped return type: the body is on another line, and this line alone is as often a use as a definition
    ("src/a.c", "static struct frobnicate", "frobnicate"),
    ("src/a.cpp", "    class frobnicate *w = nullptr;", "frobnicate"),
    # the name is a scope here; what this line defines is Inner
    ("src/a.cpp", "struct frobnicate::Inner {", "frobnicate"),
]


@pytest.mark.parametrize("path,line,identifier", CALL_LINES)
def test_real_calls_and_near_misses_stay_live(path, line, identifier):
    assert csc.classify(path, line, identifier) == "live"


# Shapes no rule names stay live by design: an over-report that names itself, never
# a hidden caller. Pinned so the limit in the module docstring cannot drift.
UNRECOGNISED_DEFINITION_SHAPES = [
    ("src/svc.ts", "  frobnicate(x: string): void {", "frobnicate"),
    ("core/scripts/x.sh", "frobnicate() {", "frobnicate"),
    ("src/Svc.java", "    boolean frobnicate(String s) {", "frobnicate"),
    ("src/svc.ts", "  async frobnicate(x: string) {", "frobnicate"),
    # a type keyword with no tail on its line: the body may open on the next line, which a line-local rule cannot see
    ("src/Svc.cs", "public class Widget", "Widget"),
    ("src/lib.rs", "struct Widget;", "Widget"),
]


@pytest.mark.parametrize("path,line,identifier", UNRECOGNISED_DEFINITION_SHAPES)
def test_unrecognised_definition_shapes_stay_live_by_design(path, line, identifier):
    assert csc.classify(path, line, identifier) == "live"


def test_file_class_and_comments_still_outrank_the_definition_rule():
    # the file class is decided first, then comments, then the definition shapes
    assert csc.classify("README.md", "def frobnicate(x):", "frobnicate") == "doc"
    assert csc.classify("src/__tests__/api.test.ts", "export function frobnicate() {}", "frobnicate") == "test"
    assert csc.classify("src/api.ts", "// export function frobnicate(x) {", "frobnicate") == "comment"
    assert csc.classify("lib/util.py", "# def frobnicate(x):", "frobnicate") == "comment"


# Each of these is an INVALID regular expression if read as a pattern.
@pytest.mark.parametrize("identifier", ["a(b", "a)b", "[x", "x**", "x\\"])
def test_an_identifier_that_is_not_a_valid_regex_never_raises(identifier):
    # a census identifier is arbitrary text: it must never raise
    assert csc.classify("x.sh", "echo " + identifier, identifier) == "live"


@pytest.mark.parametrize(
    "identifier,decoy",
    [
        ("a.b", "def axb(x):"),
        ("a+b", "def aab(x):"),
        ("a|b", "def a(x):"),
        ("[x]", "def x(y):"),
    ],
)
def test_regex_metacharacters_in_the_identifier_match_literally(identifier, decoy):
    # the decoy is a definition ONLY if the identifier were read as a pattern
    assert csc.classify("x.py", decoy, identifier) == "live"


# ── JS/TS test paths ────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "path",
    [
        "a/__tests__/b.ts",
        "__tests__/b.ts",
        "src/lib/thing.test.ts",
        "thing.spec.tsx",
        "src/thing.test.js",
        "web/x.spec.mjs",
    ],
)
def test_js_ts_test_conventions_are_test_paths(path):
    assert csc._is_test_path(path), path


@pytest.mark.parametrize(
    "path",
    [
        "src/lib/thing.ts",
        "src/attestation.ts",
        "src/spectrum.ts",
        "src/__tests__helper.ts",
        "src/latest.test",
        "src/thing.spec",
        "src/testing/thing.ts",
    ],
)
def test_near_miss_names_are_not_test_paths(path):
    assert not csc._is_test_path(path), path


def test_js_ts_test_hits_are_tests_and_the_python_control_still_holds():
    assert csc.classify("a/__tests__/b.test.ts", "frobnicate(1);", "frobnicate") == "test"
    assert csc.classify("src/thing.spec.tsx", "frobnicate(1);", "frobnicate") == "test"
    # the existing positive control: the Python test convention still reads test
    assert csc.classify("tests/test_x.py", "frobnicate(1)", "frobnicate") == "test"
    # and the non-test sibling of a test file is still a caller
    assert csc.classify("src/thing.ts", "frobnicate(1);", "frobnicate") == "live"


# ── the CLI on a fixture repo: defined-only is LATENT, one call is LIVE ─────

DEFINED_ONLY = {
    "src/api.ts": "export async function frobnicate(x: string): Promise<void> {\n}\n",
    "src/__tests__/api.test.ts": "import { frobnicate } from '../api';\nfrobnicate('a');\n",
    "py/util.py": "def frobnicate(x):\n    return x\n",
    "java/Svc.java": (
        "public class Svc {\n"
        "    public boolean frobnicate(String s) {\n"
        "        return true;\n"
        "    }\n"
        "}\n"
    ),
}


def _named_repo(tmp_path, name, files):
    root = tmp_path / name
    root.mkdir()
    return _repo(root, files)


def test_a_symbol_that_is_only_defined_reads_latent_from_the_cli(tmp_path, capsys):
    repo = _named_repo(tmp_path, "defined-only", DEFINED_ONLY)

    rc = csc.main(["frobnicate", "--repo", str(repo)])
    assert rc == 0
    assert capsys.readouterr().out.splitlines()[0] == "frobnicate: LATENT"

    rc = csc.main(["frobnicate", "--repo", str(repo), "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == "LATENT"
    assert out["live_calls"] == 0
    assert out["counts_by_shape"] == {"declaration": 3, "test": 2}
    # the control ran and read every occurrence: LATENT, not ABSENT
    assert out["positive_control_total"] == out["total_occurrences"] == 5


def test_one_real_call_makes_the_same_repo_live_from_the_cli(tmp_path, capsys):
    files = dict(DEFINED_ONLY)
    files["src/use.ts"] = "const x = await frobnicate(arg);\n"
    repo = _named_repo(tmp_path, "one-call", files)

    rc = csc.main(["frobnicate", "--repo", str(repo), "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == "LIVE"
    assert out["live_calls"] == 1
    assert out["counts_by_shape"] == {"declaration": 3, "test": 2, "live": 1}
    assert [h["path"] for h in out["hits"] if h["shape"] == "live"] == ["src/use.ts"]


def test_a_struct_that_is_only_used_as_a_type_reads_live_from_the_cli(tmp_path, capsys):
    """The measured defect (): 'struct stat st;' read as the definition of 'stat', so a symbol used only
    that way read LATENT instead of LIVE."""
    repo = _named_repo(tmp_path, "type-use", {"src/a.c": "int f(void) {\n    struct stat st;\n    return 0;\n}\n"})

    rc = csc.main(["stat", "--repo", str(repo), "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["verdict"] == "LIVE"
    assert out["live_calls"] == 1 and out["counts_by_shape"] == {"live": 1}
