"""test_confidentiality_scan.py — : the planted-tree confidentiality gate.

The promotion copies `core/`, `.claude/rules/` and `CLAUDE.md` whole, and the only
pre-existing check (the project-term blocklist) runs on the SOURCE before the
transforms. Nothing looked at the PLANTED output, so private data reached the
staging repo and every merge republished it. `confidentiality-scan.py` is that
missing look: it scans every file of the staged destination tree, fail-closed.

WHAT THESE TESTS PIN
  * BOTH directions for every class: a leak in the tree => BLOCKED naming the class,
    the leak removed => CLEAN. A scan that only ever says "clean" proves nothing
    (guard-5792, rb-8349).
  * The derivation: client/deployment/host names come from the registry and fleet
    config at run time; a deployment the registry declares `public_name: true` is
    framework lore and does not block; cloud identifiers stay protected on a public
    entry; an unreadable registry is COULD-NOT-RUN, never an empty (clean) term set.
  * A derived term must MATCH ITSELF. The first calibration run of this very scan
    printed a confident "0 hits" for every hyphenated deployment id because its
    pattern builder produced a nested set that matched nothing.
  * NO bypass: the in-file exempt marker does not exempt these classes.
  * The verdict never carries the matched text (it is pasted into pull-request
    bodies and board posts).
  * Exit codes: 0 CLEAN, 3 BLOCKED, 4 COULD-NOT-RUN, 2 usage; the wrapper's --gate
    mode maps them to the plant pipeline's 12 / 13 and treats ANY other code
    (a Python crash exits 1) as 13, never as a pass (guard-5430, rb-11699).

FIXTURE HYGIENE: this file ships in the seed, so it is scanned by the very gate it
tests. Every secret-, address-, or vocabulary-shaped literal below is assembled at
run time from fragments with _j(); a literal would make the gate block its own tests
(test_scanner_files_pass_their_own_scan pins that this stays true).
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
REPO_ROOT = CORE_SCRIPTS.parent.parent
sys.path.insert(0, str(CORE_SCRIPTS))

from _runtime_bash import bash_cmd  # noqa: E402  (guard-580: never a bare "bash")

SCAN_PY = CORE_SCRIPTS / "confidentiality-scan.py"
SCAN_SH = CORE_SCRIPTS / "confidentiality-scan.sh"


def _j(*parts: str) -> str:
    return "".join(parts)


def _load():
    spec = importlib.util.spec_from_file_location("confidentiality_scan", SCAN_PY)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["confidentiality_scan"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def cs():
    return _load()


@pytest.fixture(autouse=True)
def _pinned_world(tmp_path, monkeypatch):
    """derive() also reads <world>/config/fleet-manifest.yaml (), and with no pin it would read the
    REAL world: a count here would then depend on the box. Every test sees an empty world, so the fleet
    manifest comes only from the fixture source's own location. test_confidentiality_fleet_manifest.py covers
    the world location with worlds it builds; the one test that wants the real deployment data takes it back."""
    w = tmp_path / "pinned-world"
    w.mkdir()
    monkeypatch.setenv("MIND_WORLD", str(w))


# ---------------------------------------------------------------- fixtures
CLIENT = "client-acme"            # a registry entry with NO public_name marker
CHAIN = "chain-dev"               # a registry entry declared public_name: true
CLIENT_BUCKET = "acme-prod-bucket-01"
CLIENT_TABLE = "acme-sessions-tbl"
TAIL_IP = _j("100", ".101.102.103")
FQDN_HOST = _j("node-b.", "fleet-internal.example.org")
BARE_HOST = "node-a"
PERSON = _j("alice.wonder", "@", "private-mail", ".net")


def _write(root: Path, rel: str, text: str | bytes = "ok\n") -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        p.write_bytes(text)
    else:
        p.write_text(text, encoding="utf-8")
    return p


def _entry(root: Path, stem: str, **fields) -> Path:
    return _write(root, f"core/config/environments/{stem}.yaml",
                  "# synthetic fixture entry\n" + yaml.safe_dump(fields, sort_keys=True))


def make_source(tmp: Path, *, fleet: bool = True) -> Path:
    src = tmp / "source"
    _entry(src, "local", environment_id="local", backend="local")
    _entry(src, CHAIN, environment_id=CHAIN, backend="local", public_name=True,
           bucket="chain-dev-store-bucket", region="xx-test-1")
    _entry(src, CLIENT, environment_id=CLIENT, backend="own-cloud",
           bucket=CLIENT_BUCKET, sessions_table=CLIENT_TABLE, framework_origin=CHAIN)
    if fleet:   # the SOURCE tree's own manifest location; the world location is test_confidentiality_fleet_manifest.py
        _write(src, "core/config/fleet-manifest.yaml", yaml.safe_dump({
            "schema_version": 1,
            "nodes": [
                {"host": BARE_HOST, "addr": TAIL_IP, "user": "root", "root": "/opt/app"},
                {"host": FQDN_HOST, "addr": _j("100", ".101.102.104"), "user": "root", "root": "/opt/app"},
            ],
        }))
    return src


def make_tree(tmp: Path, files: dict | None = None) -> Path:
    tree = tmp / "planted"
    _write(tree, "core/config/environments/local.yaml", "environment_id: local\nbackend: local\n")
    _write(tree, "README.md", "A framework seed. Nothing private here.\n")
    _write(tree, "core/scripts/tool.py", "print('hello')\n")
    for rel, text in (files or {}).items():
        _write(tree, rel, text)
    return tree


def scan(cs, tmp_path, files=None, *, source=None, **kw):
    src = source or make_source(tmp_path)
    tree = make_tree(tmp_path, files)
    deriv = cs.derive(src)
    return cs.scan_tree(tree, deriv, **kw), tree, deriv


def classes(verdict):
    return {f["class"] for f in verdict["findings"]}


def rules(verdict):
    return {f["rule"] for f in verdict["findings"]}


# ---------------------------------------------------------------- derivation
class TestDerivation:
    def test_client_name_protected_and_declared_public_name_is_not(self, cs, tmp_path):
        d = cs.derive(make_source(tmp_path))
        names = set(d.protected_terms())
        assert CLIENT in names
        assert CHAIN not in names, "a registry-declared public_name must not block"
        assert "local" not in names

    def test_cloud_identifiers_stay_protected_on_a_public_entry(self, cs, tmp_path):
        d = cs.derive(make_source(tmp_path))
        t = set(d.protected_terms())
        assert "chain-dev-store-bucket" in t, "public_name covers the NAME only, never a resource id"
        assert CLIENT_BUCKET in t and CLIENT_TABLE in t

    def test_region_and_backend_are_not_identifiers(self, cs, tmp_path):
        t = set(cs.derive(make_source(tmp_path)).protected_terms())
        assert "xx-test-1" not in t and "own-cloud" not in t

    def test_fleet_addresses_always_hosts_only_when_qualified(self, cs, tmp_path):
        t = set(cs.derive(make_source(tmp_path)).protected_terms())
        assert TAIL_IP in t
        assert FQDN_HOST in t
        assert BARE_HOST not in t, "a bare host label is prose provenance in hundreds of files, not an address"
        assert "/opt/app" not in t and "root" not in t

    def test_every_derived_term_matches_itself(self, cs, tmp_path):
        """The positive control the first calibration run lacked: hyphen and
        underscore variants must both match, or a zero below means nothing."""
        d = cs.derive(make_source(tmp_path))
        terms = d.protected_terms()
        assert terms
        for t in terms:
            assert d.matches(t), f"term does not match itself: {t!r}"
            assert d.matches(t.replace("-", "_")), f"underscore variant missed: {t!r}"
            assert d.matches(t.upper()), f"case variant missed: {t!r}"

    def test_unparseable_registry_entry_is_could_not_run_not_fewer_terms(self, cs, tmp_path):
        src = make_source(tmp_path)
        _write(src, "core/config/environments/broken.yaml", "environment_id: [unclosed\n")
        with pytest.raises(cs.DerivationError):
            cs.derive(src)

    def test_missing_registry_dir_is_could_not_run(self, cs, tmp_path):
        with pytest.raises(cs.DerivationError):
            cs.derive(tmp_path / "no-such-source")

    def test_unparseable_fleet_manifest_is_could_not_run(self, cs, tmp_path):
        src = make_source(tmp_path)
        _write(src, "core/config/fleet-manifest.yaml", "nodes: [unclosed\n")
        with pytest.raises(cs.DerivationError):
            cs.derive(src)

    def test_absent_fleet_manifest_is_fine(self, cs, tmp_path):
        d = cs.derive(make_source(tmp_path, fleet=False))
        assert TAIL_IP not in d.protected_terms()


# ---------------------------------------------------------------- both directions, per class
class TestBothDirections:
    def test_client_registry_entry_in_planted_tree_is_blocked(self, cs, tmp_path):
        leak = f"core/config/environments/{CLIENT}.yaml"
        v, tree, deriv = scan(cs, tmp_path, {leak: f"environment_id: {CLIENT}\nbackend: local\n"})
        assert v["verdict"] == "BLOCKED"
        assert "registry-entry" in rules(v)
        assert any(f["path"] == leak for f in v["findings"])
        (tree / leak).unlink()
        assert cs.scan_tree(tree, deriv)["verdict"] == "CLEAN"

    def test_public_declared_entry_may_sit_at_the_destination(self, cs, tmp_path):
        v, *_ = scan(cs, tmp_path, {f"core/config/environments/{CHAIN}.yaml":
                                    f"environment_id: {CHAIN}\nbackend: local\n"})
        assert v["verdict"] == "CLEAN", v["findings"]

    def test_public_declared_entry_still_blocked_when_it_carries_a_resource_id(self, cs, tmp_path):
        v, *_ = scan(cs, tmp_path, {f"core/config/environments/{CHAIN}.yaml":
                                    f"environment_id: {CHAIN}\nbucket: chain-dev-store-bucket\n"})
        assert v["verdict"] == "BLOCKED"
        assert "derived-identifier" in rules(v)

    def test_unknown_stem_not_in_source_registry_is_blocked(self, cs, tmp_path):
        v, *_ = scan(cs, tmp_path, {"core/config/environments/only-at-destination.yaml": "backend: local\n"})
        assert v["verdict"] == "BLOCKED" and "registry-entry" in rules(v)

    def test_client_name_in_prose_is_blocked_chain_name_is_not(self, cs, tmp_path):
        v, tree, deriv = scan(cs, tmp_path, {"docs/lore.md": f"We promote through {CHAIN} first.\n",
                                              "docs/engagement.md": f"Notes on the {CLIENT.upper()} engagement.\n"})
        assert v["verdict"] == "BLOCKED"
        assert [f["path"] for f in v["findings"]] == ["docs/engagement.md"]
        assert rules(v) == {"derived-name"}
        (tree / "docs/engagement.md").unlink()
        assert cs.scan_tree(tree, deriv)["verdict"] == "CLEAN"

    def test_client_name_in_a_file_NAME_is_blocked(self, cs, tmp_path):
        v, *_ = scan(cs, tmp_path, {f"docs/{CLIENT}-notes.md": "nothing to see\n"})
        assert v["verdict"] == "BLOCKED" and "path-name" in rules(v)

    def test_cloud_resource_id_from_registry_is_blocked_anywhere(self, cs, tmp_path):
        v, *_ = scan(cs, tmp_path, {"core/scripts/provision.sh": f"aws s3 mb s3-compat://{CLIENT_BUCKET}\n"})
        assert v["verdict"] == "BLOCKED" and "derived-identifier" in rules(v)

    def test_fleet_address_and_qualified_host_blocked_bare_host_clean(self, cs, tmp_path):
        v, tree, deriv = scan(cs, tmp_path, {"cfg/nodes.yaml": f"- addr: {TAIL_IP}\n- host: {FQDN_HOST}\n",
                                              "docs/prov.md": f"measured on {BARE_HOST} today\n"})
        assert v["verdict"] == "BLOCKED"
        paths = {f["path"] for f in v["findings"]}
        assert paths == {"cfg/nodes.yaml"}, "the bare label in prose must not fire"
        assert "derived-address" in rules(v)
        (tree / "cfg/nodes.yaml").unlink()
        assert cs.scan_tree(tree, deriv)["verdict"] == "CLEAN"

    def test_redaction_placeholder_addresses_pass_the_shape_rule_but_the_rest_of_the_range_does_not(self, cs, tmp_path):
        """An owner redaction replaces fleet addresses with numbered placeholders in the first /24 of the
        shared range; a redacted tree must pass its own gate, or the redaction can never ship."""
        ok = f"hosts {_j('100', '.64.0.1')} and {_j('100', '.64.0.13')}\n"
        v, tree, deriv = scan(cs, tmp_path, {"docs/redacted.md": ok})
        assert v["verdict"] == "CLEAN", v["findings"]
        for leak in (_j("100", ".64.1.5"), _j("100", ".101.102.9")):
            _write(tree, "docs/other.md", f"host {leak}\n")
            w = cs.scan_tree(tree, deriv)
            assert w["verdict"] == "BLOCKED" and "tailnet-ipv4" in rules(w), leak

    def test_a_real_fleet_address_inside_the_placeholder_net_is_still_blocked(self, cs, tmp_path):
        """The placeholder allowance relaxes the shape rule only: an address the manifest actually holds is
        derived and caught exactly, whichever net it sits in."""
        src = make_source(tmp_path, fleet=False)
        real = _j("100", ".64.0.7")
        _write(src, "core/config/fleet-manifest.yaml", yaml.safe_dump(
            {"schema_version": 1, "nodes": [{"host": BARE_HOST, "addr": real, "user": "root", "root": "/opt/app"}]}))
        v, *_ = scan(cs, tmp_path, {"cfg/nodes.yaml": f"- addr: {real}\n"}, source=src)
        assert v["verdict"] == "BLOCKED" and "derived-address" in rules(v)

    def test_every_file_type_is_scanned(self, cs, tmp_path):
        leak = PERSON.encode()
        files = {
            "a/data.jsonl": b'{"to": "' + leak + b'"}\n',
            "a/blob.bin": b"\x00\x01\x02" + leak + b"\xff\xfe",
            "a/no-extension": leak,
            "a/.hidden": leak,
            "a/deep/er/est/file.weird": leak,
            "a/page.html": b"<a href='mailto:" + leak + b"'>x</a>",
        }
        v, *_ = scan(cs, tmp_path, files)
        assert v["verdict"] == "BLOCKED"
        assert {f["path"] for f in v["findings"]} == set(files), "a file type was skipped"

    def test_exempt_marker_does_not_exempt_these_classes(self, cs, tmp_path):
        marker = _j("domain-leak", "-exempt: test fixture")
        v, *_ = scan(cs, tmp_path, {"core/scripts/x.py": f"# {marker}\nowner = '{PERSON}'\n"})
        assert v["verdict"] == "BLOCKED" and "email" in rules(v)

    def test_git_dir_is_not_scanned_and_ignored_files_do_not_ship(self, cs, tmp_path):
        tree = make_tree(tmp_path, {".gitignore": "local-only/\n",
                                    "local-only/secret.txt": PERSON + "\n"})
        subprocess.run(["git", "-C", tree.as_posix(), "init", "-q"], check=True, capture_output=True)
        _write(tree, ".git/info/leak.txt", PERSON + "\n")   # inside .git: never part of what ships
        deriv = cs.derive(make_source(tmp_path))
        assert cs.scan_tree(tree, deriv)["verdict"] == "CLEAN"
        _write(tree, "shipped.txt", PERSON + "\n")
        v = cs.scan_tree(tree, deriv)
        assert v["verdict"] == "BLOCKED" and {f["path"] for f in v["findings"]} == {"shipped.txt"}

    def test_oversize_file_is_a_finding_not_a_skip(self, cs, tmp_path):
        src = make_source(tmp_path)
        tree = make_tree(tmp_path, {"big.dat": b"x" * 2048})
        v = cs.scan_tree(tree, cs.derive(src), max_file_bytes=1024)
        assert v["verdict"] == "BLOCKED" and "unscannable" in rules(v)

    def test_symlinks_are_not_followed_but_their_name_and_target_text_are_read(self, cs, tmp_path):
        """git commits a link's name and its target path. The target FILE is never followed (the
        address inside it is not read), but the link's own text ships, so it is scanned."""
        outside = tmp_path / "outside.txt"
        outside.write_text(PERSON + "\n", encoding="utf-8")
        tree = make_tree(tmp_path)
        try:
            (tree / "link.txt").symlink_to(outside)
        except OSError:
            pytest.skip("symlinks unavailable")
        deriv = cs.derive(make_source(tmp_path))
        v = cs.scan_tree(tree, deriv)
        assert v["verdict"] == "CLEAN" and v["symlinks"] == 1
        (tree / "named-target.txt").symlink_to(f"/srv/{CLIENT}/notes.txt")
        v = cs.scan_tree(tree, deriv)
        assert v["verdict"] == "BLOCKED" and "derived-name" in rules(v)
        (tree / f"{CLIENT}-notes.md").symlink_to("README.md")
        assert "path-name" in rules(cs.scan_tree(tree, deriv))

    def test_a_tree_with_nothing_to_read_is_could_not_run_never_clean(self, cs, tmp_path):
        """A scan that read zero files proves nothing (guard-5913, rb-8477): an empty directory, a
        mis-pointed path or an index that lists nothing must not come back CLEAN."""
        empty = tmp_path / "empty"
        empty.mkdir()
        with pytest.raises(cs.ScanError):
            cs.scan_tree(empty, cs.derive(make_source(tmp_path)))

    def test_a_compressed_container_is_a_finding_because_its_contents_cannot_be_read(self, cs, tmp_path):
        import gzip
        import io
        import zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("notes.txt", PERSON * 20)
        v, *_ = scan(cs, tmp_path, {"a/export.gz": gzip.compress(PERSON.encode()), "a/export.zip": buf.getvalue()})
        assert v["verdict"] == "BLOCKED" and v["counts"]["scan-integrity"] == 2
        assert {f["path"] for f in v["findings"] if f["rule"] == "opaque"} == {"a/export.gz", "a/export.zip"}

    @pytest.mark.parametrize("head", [
        b"\x1f\x8b\x08", b"PK\x03\x04", b"BZh9" + b"1AY&SY", b"\xfd7zXZ\x00", b"7z\xbc\xaf\x27\x1c",
        b"\x28\xb5\x2f\xfd", b"Rar!\x1a\x07\x00",
    ], ids=["gzip", "zip", "bzip2", "xz", "7z", "zstd", "rar"])
    def test_every_container_signature_the_convention_lists_is_opaque(self, cs, tmp_path, head):
        v, *_ = scan(cs, tmp_path, {"a/export.bin": head + b"\x00" * 64})
        assert v["verdict"] == "BLOCKED" and [f["rule"] for f in v["findings"]] == ["opaque"]

    @pytest.mark.parametrize("enc", ["utf-16", "utf-16-le", "utf-16-be"])
    def test_utf16_text_is_decoded_before_it_is_scanned(self, cs, tmp_path, enc):
        v, *_ = scan(cs, tmp_path, {"a/notes.txt": f"owner: {PERSON}\n".encode(enc)})
        assert v["verdict"] == "BLOCKED" and "email" in rules(v)

    def test_a_binary_without_a_container_signature_is_not_a_finding_by_itself(self, cs, tmp_path):
        v, *_ = scan(cs, tmp_path, {"a/blob.bin": bytes(range(256)) * 8})
        assert v["verdict"] == "CLEAN"

    @pytest.mark.parametrize("text", [
        f"see https://app.invalid/invite?email={PERSON} now",
        f"see https://host.invalid/u/{PERSON}/profile",
        f'<a href="https://x.invalid/?to={PERSON}">x</a>',
    ])
    def test_an_address_in_a_url_query_path_or_href_is_still_a_person(self, cs, tmp_path, text):
        v, *_ = scan(cs, tmp_path, {"doc.txt": text + "\n"})
        assert v["verdict"] == "BLOCKED" and "email" in rules(v)

    @pytest.mark.parametrize("text", [
        f"clone https://{_j('deploy', '@', 'git.corp-internal.net')}/repo.git",
        f"url https://{_j('user', ':', 'pass', '@', 'host.corp-internal.net')}/x",
    ])
    def test_real_url_userinfo_stays_allowed(self, cs, tmp_path, text):
        v, *_ = scan(cs, tmp_path, {"doc.txt": text + "\n"})
        assert v["verdict"] == "CLEAN", v["findings"]

    @pytest.mark.parametrize("text", [
        _j('x', '@', 'y', '.timer') + " " + _j('tick', '@', 'a', '.timer'),
        _j('deploy', '@', 'app', '.service') + " " + _j('worker', '@', '0', '.socket'),
        _j('x', '@', 'y', '.path') + " " + _j('x', '@', 'y', '.target'),
    ])
    def test_a_systemd_unit_name_is_not_an_address(self, cs, tmp_path, text):
        """: a template unit name (tick@a.timer) read a TLD for the suffix and was flagged
        as an email; a systemd unit suffix is never an email TLD."""
        v, *_ = scan(cs, tmp_path, {"a/timed_jobs.py": text + "\n"})
        assert v["verdict"] == "CLEAN", v["findings"]

    @pytest.mark.parametrize("name,placeholder", [
        ("my-bucket", True), ("your-bucket-name", True), ("example-bucket-1", True), ("mybucket", True),
        ("<bucket>", True), ("acme-uploads-bucket", False), ("username-exports", False),
        ("barista-orders", False), ("acme-prod-testing-archive", False),
    ])
    def test_a_placeholder_bucket_is_decided_per_label_not_by_substring(self, cs, tmp_path, name, placeholder):
        """A real name that merely CONTAINS a placeholder word (`...-bucket`, `username`, `barista`,
        `...-testing-...`) is still a bucket nobody declared, so the registry cannot catch it."""
        texts = (f"copy {_j('s3', ':', '//')}{name}/key", f"role on {_j('arn:aws:s3', ':::')}{name}/key")
        for i, text in enumerate(texts):
            v, *_ = scan(cs, tmp_path / f"t{i}", {"doc.txt": text + "\n"})
            assert (v["verdict"] == "CLEAN") == placeholder, text


# (class, rule, positive text, negative text) — every shape rule, both directions
def _cases():
    acct = _j("8913", "7728", "5145")
    return [
        ("personal-id", "email", f"contact {PERSON} now", "contact someone@example.com now"),
        ("personal-id", "email", f"x {_j('bob', '@', 'corp-mail', '.org')}", f"clone {_j('git', '@', 'github.com')}:org/repo.git; probe: ssh -T {_j('git', '@', 'github.com')}"),
        ("personal-id", "email", f"y {_j('carol', '@', 'inbox', '.io')}", f"url https://{_j('x-access-token', '@', 'github.com')}/o/r"),
        ("personal-id", "email", f"z {_j('dave', '@', 'my-company', '.dev')}", f"By: {_j('noreply', '@', 'anthropic.com')}"),
        ("personal-id", "email", f"{_j('e.f', '@', 'proton-ish', '.me')}", f"<{'a1b2c3d4' * 6}{_j('@', 'mail-svc', '.example.net')}>"),
        ("personal-id", "email", f"{_j('gil', '@', 'real-company', '.co')}", f"{_j('t', '@', 'fixture.invalid')} {_j('t', '@', 'x.test')} {_j('t', '@', 'host.local')}"),
        ("personal-id", "email", "+" + _j("hal", "@", "patch-mail", ".org"), _j("+", "@", "pytest.mark.parametrize") + '("a", [1])\n' + _j("-", "@", "functools.lru_cache")),
        ("network-cloud-id", "tailnet-ipv4", f"ssh {_j('100', '.64.1.2')}", f"ping {_j('100', '.63.1.2')} {_j('10', '.0.0.5')}"),
        ("network-cloud-id", "tailnet-ipv4", f"{_j('100', '.127.255.254')}", f"version {_j('100', '.64.1')}"),
        ("network-cloud-id", "private-ipv4", f"db at {_j('10', '.63.163.9')}", f"fixture {_j('10', '.0.0.1')} {_j('192', '.168.1.20')} {_j('172', '.16.0.4')}"),
        ("network-cloud-id", "private-ipv4", f"{_j('192', '.168.77.3')}", "address 8.8.8.8 and 127.0.0.1"),
        ("network-cloud-id", "tailnet-ipv6", f"{_j('fd7a', ':115c:a1e0::1')}", "fd00::1"),
        ("network-cloud-id", "tailnet-name", f"{_j('box-1.tail', '1234.ts', '.net')}", "tailscale.com/kb"),
        ("network-cloud-id", "windows-default-hostname", f"measured on {_j('LAPTOP-', 'Q7XJ2K9L')}", "measured on laptop-host, desktop-1080p and laptop-sleeve"),
        ("network-cloud-id", "windows-default-hostname", f"host {_j('desktop-', 'ab12cd3')}", "the desktop-app and laptop-friendly UI"),
        ("network-cloud-id", "aws-arn", f"{_j('arn:aws:iam::', acct, ':role/Admin')}", f"{_j('arn:aws:iam::', '123456789012', ':role/Admin')}"),
        ("network-cloud-id", "aws-arn", f"{_j('arn:aws:ses:us-east-2:', acct, ':identity/x')}", f"{_j('arn:aws:iam::', '000000000000', ':root')}"),
        ("network-cloud-id", "aws-arn", f"{_j('arn:aws:s3', ':::prod-customer-data')}", f"{_j('arn:aws:s3', ':::example-bucket')}"),
        ("network-cloud-id", "aws-account-id", f"{_j('account', '_id: ', acct)}", f"{_j('account', '_id: ', '123456789012')}"),
        ("network-cloud-id", "aws-resource-id", f"{_j('i-', '0a1b2c3d4e5f60718')}", f"{_j('i-', 'deadbeef')} item-list"),
        ("network-cloud-id", "aws-resource-id", f"{_j('vpc-', '0a1b2c3d')}", "sg-backend"),
        ("network-cloud-id", "s3-uri", f"{_j('s3:', '//acme-prod-archive/key')}", f"{_j('s3:', '//my-bucket/key')} {_j('s3:', '//<bucket>/k')}"),
        ("secret", "aws-access-key-id", f"{_j('AK', 'IA', 'Z7Q2M4N6P8R0S2T4')}", f"{_j('AK', 'IA', 'IOSFODNN7EXAMPLE')}"),
        ("secret", "private-key-block", f"{_j('-----BEGIN ', 'PRIVATE KEY-----')}\\n{'MIIEvQIBADANBgkqhkiG9w0BAQEFAASC' * 2}", f"{_j('-----BEGIN ', 'PRIVATE KEY-----')}\\nMIIBVQIBADAN\\n-----END"),
        ("secret", "vcs-token", f"{_j('gh', 'p_', 'a' * 36)}", f"{_j('gh', 'p_', 'a' * 10)}"),
        ("secret", "chat-token", f"{_j('xo', 'xb-', '1234567890-abcdefghij')}", f"{_j('xo', 'xb-', '12')}"),
        ("secret", "api-token", f"{_j('sk', '-', 'aB3dE5gH7jK9mN1pQ3sT5vW7yZ9bC1dE3fG5')}", f"{_j('sk', '-', 'TEST-CANARY-NOT-A-REAL-KEY-VALUE-XYZ')}"),
        ("secret", "jwt", f"{_j('ey', 'JhbGciOiJIUzI1NiJ9')}.{_j('ey', 'JzdWIiOiIxMjM0NTY3ODkwIn0')}.{'a1B2' * 6}", "token=abc.def.ghi"),
        ("compliance-vocab", "acronym", f"{_j('HIP', 'AA')} applies", f"{_j('Hip', 'aa')} {_j('N', 'DA')[:1].lower()}"),
        ("compliance-vocab", "acronym", f"signed the {_j('N', 'DA')} last week", "NDAs? no: ENDANGER"),
        ("compliance-vocab", "acronym", f"a {_j('B', 'AA')} is required", "baa the sheep"),
        ("compliance-vocab", "contract-language", f"the {_j('indemnification ', 'clause')} survives", "see clause 3 of the guard"),
        ("compliance-vocab", "contract-language", f"{_j('termination ', 'clause')}", "the where clause of the query"),
        ("compliance-vocab", "contract-language", f"{_j('master services ', 'agreement')} signed", "services agreement-free zone; a statement of work item"),
    ]


@pytest.mark.parametrize("cls,rule,positive,negative", _cases())
def test_shape_rule_fires_on_the_leak_and_not_on_the_lookalike(cs, tmp_path, cls, rule, positive, negative):
    src = make_source(tmp_path)
    deriv = cs.derive(src)
    bad = make_tree(tmp_path / "bad", {"doc.txt": positive + "\n"})
    good = make_tree(tmp_path / "good", {"doc.txt": negative + "\n"})
    vb = cs.scan_tree(bad, deriv)
    vg = cs.scan_tree(good, deriv)
    assert vb["verdict"] == "BLOCKED", f"{rule}: leak not caught"
    assert (cls, rule) in {(f["class"], f["rule"]) for f in vb["findings"]}, f"{rule}: wrong class/rule {vb['findings']}"
    assert vg["verdict"] == "CLEAN", f"{rule}: lookalike falsely blocked {vg['findings']}"


# ---------------------------------------------------------------- verdict hygiene
class TestVerdictNeverCarriesTheMatchedText:
    def test_json_summary_and_pr_section_are_free_of_the_leak(self, cs, tmp_path):
        leaks = [PERSON, TAIL_IP, CLIENT, CLIENT_BUCKET, _j("AK", "IA", "Z7Q2M4N6P8R0S2T4")]
        v, *_ = scan(cs, tmp_path, {"docs/a.md": "\n".join(leaks) + "\n"})
        assert v["verdict"] == "BLOCKED"
        blobs = [json.dumps(v), cs.render_summary(v), cs.render_pr_section(v)]
        for blob in blobs:
            for leak in leaks:
                assert leak not in blob and leak.lower() not in blob.lower()

    def test_findings_carry_a_correlatable_fingerprint(self, cs, tmp_path):
        v, *_ = scan(cs, tmp_path, {"docs/a.md": f"{PERSON}\n"})
        f = v["findings"][0]
        assert f["fp"] == hashlib.sha256(PERSON.lower().encode()).hexdigest()[:8]
        assert f["line"] == 1 and f["path"] == "docs/a.md"

    def test_counts_are_exact_while_the_listing_is_capped(self, cs, tmp_path):
        files = {f"d/f{i}.txt": PERSON + "\n" for i in range(30)}
        v, *_ = scan(cs, tmp_path, files, max_findings=5)
        assert v["verdict"] == "BLOCKED" and v["truncated"] is True
        assert len(v["findings"]) == 5 and v["counts"]["personal-id"] == 30

    def test_clean_pr_section_states_scope_and_binds_to_the_tree_digest(self, cs, tmp_path):
        v, *_ = scan(cs, tmp_path)
        sec = cs.render_pr_section(v)
        assert v["verdict"] == "CLEAN"
        assert "CLEAN" in sec and v["tree_digest"] in sec and str(v["files_scanned"]) in sec

    def test_tree_digest_changes_when_a_file_changes(self, cs, tmp_path):
        v1, tree, deriv = scan(cs, tmp_path)
        (tree / "README.md").write_text("changed\n", encoding="utf-8")
        assert cs.scan_tree(tree, deriv)["tree_digest"] != v1["tree_digest"]


# ---------------------------------------------------------------- the scanner checks itself
class TestSelfTest:
    def test_self_test_passes_on_the_shipped_rules(self, cs):
        assert cs.self_test() == []

    def test_self_test_goes_red_when_a_rule_is_broken(self, cs, monkeypatch):
        """The control must be able to fail: a rule that can never match is the
        exact silent-zero this gate exists to refuse."""
        import re
        victim = next(r for r in cs.SHAPE_RULES if r.name == "email")
        monkeypatch.setattr(victim, "rx", re.compile(r"(?!x)x"))
        failures = cs.self_test()
        assert failures and any("email" in x for x in failures)

    def test_self_test_goes_red_when_the_derived_term_path_is_broken(self, cs, monkeypatch):
        """The shape canaries cannot see this path: with every derived term unmatchable they stay
        green while every client name ships. Mutation proof 2026-10-22 (fresh-eyes review of
        g-115-13015): disabling the derived-term block left --self-test green and a tree full of
        derived names CLEAN."""
        real_finalize = cs.Derivation.finalize

        def blind(self):
            real_finalize(self)
            self._rx = None
            return self

        monkeypatch.setattr(cs.Derivation, "finalize", blind)
        failures = cs.self_test()
        for kind in ("derived-name", "derived-identifier", "derived-address"):
            assert any(kind in x for x in failures), (kind, failures)
        assert any(x.startswith("tree scan") for x in failures), failures

    def test_self_test_goes_red_when_the_path_rules_are_broken(self, cs, monkeypatch):
        monkeypatch.setattr(cs, "_path_findings", lambda rel, deriv, sink: None)
        failures = cs.self_test()
        assert any("registry-entry" in x for x in failures) and any("path-name" in x for x in failures), failures

    def test_self_test_cannot_pass_over_a_tree_walk_that_lists_nothing(self, cs, monkeypatch):
        monkeypatch.setattr(cs, "_list_files", lambda tree: [])
        with pytest.raises(cs.ScanError):
            cs.self_test()

    def test_summary_warns_when_no_protected_term_was_derived(self, cs, tmp_path):
        bare = tmp_path / "bare"
        _entry(bare, "local", environment_id="local", backend="local")
        v = cs.scan_tree(make_tree(tmp_path / "t1"), cs.derive(bare))
        assert "WARNING: no protected terms were derived" in cs.render_summary(v)
        v, *_ = scan(cs, tmp_path / "t2")
        assert "WARNING" not in cs.render_summary(v)

    def test_a_blocked_listing_warns_that_path_findings_carry_the_name(self, cs, tmp_path):
        v, *_ = scan(cs, tmp_path, {f"docs/{CLIENT}-notes.md": "x\n"})
        listing = cs.render_summary(v)
        assert "path-name" in listing and "Do not paste this listing" in listing
        assert CLIENT not in cs.render_pr_section(v), "the PR-body section must name no path"


# ---------------------------------------------------------------- CLI + wrapper exit codes
def _run_py(*args, cwd=None):
    return subprocess.run([sys.executable, SCAN_PY.as_posix(), *args], capture_output=True, text=True, cwd=cwd)


def _run_sh(*args):
    return subprocess.run(bash_cmd(SCAN_SH.as_posix(), *args), capture_output=True, text=True)


class TestExitCodes:
    def test_clean_blocked_cannot_run_usage(self, tmp_path):
        src = make_source(tmp_path)
        clean = make_tree(tmp_path / "c")
        dirty = make_tree(tmp_path / "d", {"x.txt": PERSON + "\n"})
        assert _run_py(clean.as_posix(), "--source", src.as_posix()).returncode == 0
        r = _run_py(dirty.as_posix(), "--source", src.as_posix())
        assert r.returncode == 3 and "BLOCKED" in r.stdout
        assert PERSON not in r.stdout + r.stderr
        broken = make_source(tmp_path / "b")
        _write(broken, "core/config/environments/bad.yaml", "environment_id: [unclosed\n")
        assert _run_py(clean.as_posix(), "--source", broken.as_posix()).returncode == 4
        assert _run_py().returncode == 2
        assert _run_py((tmp_path / "missing").as_posix(), "--source", src.as_posix()).returncode == 4

    def test_wrapper_gate_mode_maps_to_the_plant_pipeline_codes(self, tmp_path):
        src = make_source(tmp_path)
        clean = make_tree(tmp_path / "c")
        dirty = make_tree(tmp_path / "d", {"x.txt": PERSON + "\n"})
        assert _run_sh("--gate", clean.as_posix(), "--source", src.as_posix()).returncode == 0
        r = _run_sh("--gate", dirty.as_posix(), "--source", src.as_posix())
        assert r.returncode == 12, r.stdout + r.stderr
        broken = make_source(tmp_path / "b")
        _write(broken, "core/config/environments/bad.yaml", "environment_id: [unclosed\n")
        assert _run_sh("--gate", clean.as_posix(), "--source", broken.as_posix()).returncode == 13

    def test_wrapper_gate_mode_treats_a_crash_as_cannot_run_never_as_pass(self, tmp_path):
        """A Python crash exits 1. Mapping 'non-zero' to BLOCKED would be wrong,
        and mapping 'not 3' to pass would publish. Anything unrecognised is 13."""
        src = make_source(tmp_path)
        clean = make_tree(tmp_path / "c")
        r = _run_sh("--gate", clean.as_posix(), "--source", src.as_posix(), "--definitely-not-a-flag")
        assert r.returncode == 13, r.stdout + r.stderr

    def test_an_empty_tree_is_cannot_run_and_the_gate_maps_it_to_13(self, tmp_path):
        src = make_source(tmp_path)
        empty = tmp_path / "empty"
        empty.mkdir()
        assert _run_py(empty.as_posix(), "--source", src.as_posix()).returncode == 4
        assert _run_sh("--gate", empty.as_posix(), "--source", src.as_posix()).returncode == 13

    def test_pr_body_out_is_counts_only(self, tmp_path):
        src = make_source(tmp_path)
        clean = make_tree(tmp_path / "c")
        out = tmp_path / "verdict.md"
        r = _run_py(clean.as_posix(), "--source", src.as_posix(), "--pr-body-out", out.as_posix())
        assert r.returncode == 0
        body = out.read_text(encoding="utf-8")
        assert "CLEAN" in body and CLIENT not in body

    def test_verdict_out_is_machine_readable(self, tmp_path):
        src = make_source(tmp_path)
        dirty = make_tree(tmp_path / "d", {"x.txt": PERSON + "\n"})
        out = tmp_path / "verdict.json"
        assert _run_py(dirty.as_posix(), "--source", src.as_posix(), "--verdict-out", out.as_posix()).returncode == 3
        data = json.loads(out.read_text(encoding="utf-8"))
        assert data["verdict"] == "BLOCKED" and data["counts"]["personal-id"] == 1


# ---------------------------------------------------------------- self-hosting
def test_scanner_files_pass_their_own_scan(cs, tmp_path, monkeypatch):
    """The gate ships in the seed, so it scans its own source, wrapper, tests and
    convention. A literal in any of them would block every plant.

    The ONE test that deliberately takes the real deployment data (the owner list and the fleet addresses of
    the world this box runs in): the shipped files are checked against exactly what the plant steps will check
    them against, so the pin the other tests live under is lifted here."""
    monkeypatch.delenv("MIND_WORLD", raising=False)
    tree = tmp_path / "self"
    for rel in ("core/scripts/confidentiality-scan.py", "core/scripts/confidentiality-scan.sh",
                "core/scripts/tests/test_confidentiality_scan.py",
                "core/scripts/tests/test_seed_confidentiality_gate.py",
                "core/scripts/tests/test_promote_confidentiality_gate.py",
                "core/scripts/tests/test_confidentiality_owner_terms.py",
                "core/scripts/tests/test_confidentiality_fleet_manifest.py",
                "core/config/conventions/confidentiality-scan.md"):
        src = REPO_ROOT / rel
        if src.exists():
            _write(tree, rel, src.read_bytes())
    deriv = cs.derive(REPO_ROOT)
    v = cs.scan_tree(tree, deriv)
    assert v["files_scanned"] >= 3
    assert v["verdict"] == "CLEAN", v["findings"]
