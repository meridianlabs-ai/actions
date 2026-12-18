"""Tests for the publish job of release-please-vscode.yml: what binds the .vsix to the release.

The build job runs the consuming repo's code (install hooks, scripts, tests,
vsce:package), so everything it produces, the .vsix, its file name and its
version output, is repo-controlled. vsce and ovsx publish to whatever
publisher, name and version the package's own manifests declare, and the
Marketplace credential reaches every extension of the publisher. The publish
job's Verify VSIX step is therefore the control: before either CLI is
installed it must open the downloaded package without executing anything in it and fail unless
extension/package.json and extension.vsixmanifest agree and name exactly the
caller's `extension-id` at the version in the release-please tag. Python's
zipfile and yauzl (the reader vsce publishes with) do not find a zip's central
directory the same way, so the validator checks the zip structure itself
before zipfile reads it, and a later step, still before either publish
command, reads the package with vsce's own readVSIXPackage and fails unless it says the same.

The validator is inline in the workflow (a Python heredoc), so the tests lift
it from the YAML and exercise the real code: in-process against fixture
packages built here (intended releases in each tag shape the callers'
release-please configs produce, swapped identities, tag mismatches,
disagreeing manifests, ambiguous or unsafe archives, archives with two
central directories, malformed inputs), and end to end by running the publish
job's `run:` steps in order under bash with stand-ins for npm, vsce (and its
reader module), ovsx and gh on PATH that record what they were asked to do. No
package is published and no real token exists here. Where the real vsce that
vscode-publish/package-lock.json locks is on PATH (`.github/workflows/tests.yml`
installs it), the vsce-reader tests also package an extension with it and run
the cross-check step against its real reader; elsewhere they skip, and on a
GitHub runner they fail instead.

Run with `python3 -m pytest` from the repo root (needs pytest and PyYAML;
`.github/workflows/tests.yml` does the same in CI). jq and node must be on
PATH, as they are on the hosted runners.
"""

from __future__ import annotations

import json
import os
import io
import re
import shutil
import struct
import subprocess
import sys
import types
import warnings
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "release-please-vscode.yml"
ACTION = ROOT / "vscode-publish" / "action.yml"
CLIS_PACKAGE = ROOT / "vscode-publish" / "package.json"
CLIS_LOCK = ROOT / "vscode-publish" / "package-lock.json"

PUBLISHER, NAME, VERSION = "ukaisi", "inspect-ai", "0.9.19"
EXTENSION_ID = f"{PUBLISHER}.{NAME}"
TAG = f"v{VERSION}"
FILENAME = f"{NAME}-{VERSION}.vsix"
VSX_NS = "http://schemas.microsoft.com/developer/vsx-schema/2011"

VERIFY = "Verify VSIX"
INSTALL = "Install marketplace CLIs"
CROSSCHECK = "Cross-check VSIX with vsce's reader"
MARKETPLACE = "Publish to VS Code Marketplace"
OPENVSX = "Publish to Open VSX"


def workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def action() -> dict:
    return yaml.safe_load(ACTION.read_text())


def publish_steps() -> list[dict]:
    """The publish steps: the vscode-publish composite action, which runs in the caller's own job."""
    return action()["runs"]["steps"]


def step(name: str) -> dict:
    for s in publish_steps():
        if s.get("id") == name or s.get("name") == name:
            return s
    raise KeyError(name)


def validator_source() -> str:
    """The Python program the Verify VSIX step feeds to `python3 -`."""
    m = re.fullmatch(r"python3 - <<'PY'\n(.*)\nPY\n", step(VERIFY)["run"], re.S)
    assert m, "Verify VSIX must be a single `python3 - <<'PY' ... PY` heredoc"
    return m.group(1)


def load_validator() -> types.ModuleType:
    module = types.ModuleType("verify_vsix")
    exec(compile(validator_source(), f"{WORKFLOW}#{VERIFY}", "exec"), module.__dict__)
    return module


validator = load_validator()
Rejected = validator.Rejected


# --- Fixture packages ------------------------------------------------------------------


def package_json(publisher: str = PUBLISHER, name: str = NAME, version: str = VERSION, **extra) -> bytes:
    manifest = {"name": name, "displayName": "Inspect AI", "publisher": publisher, "version": version, "engines": {"vscode": "^1.90.0"}, **extra}
    return json.dumps(manifest, indent=2).encode()


def vsixmanifest(publisher: str = PUBLISHER, id: str = NAME, version: str = VERSION, *, identity_attrs: str | None = None, before_metadata: str = "", before_identity: str = "", installation_extra: str = "") -> bytes:
    attrs = identity_attrs if identity_attrs is not None else f'Language="en-US" Id="{id}" Version="{version}" Publisher="{publisher}"'
    return f"""<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="{VSX_NS}" xmlns:d="http://schemas.microsoft.com/developer/vsx-schema-design/2011">
  {before_metadata}<Metadata>
    {before_identity}<Identity {attrs}/>
    <DisplayName>Inspect AI</DisplayName>
  </Metadata>
  <Installation><InstallationTarget Id="Microsoft.VisualStudio.Code"/>{installation_extra}</Installation>
  <Assets><Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true"/></Assets>
</PackageManifest>
""".encode()


CONTENT_TYPES = b'<?xml version="1.0" encoding="utf-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension=".json" ContentType="application/json"/></Types>'


def entries(pkg: bytes | None = None, manifest: bytes | None = None) -> list[tuple[str, bytes]]:
    """The layout vsce writes: the XML manifest and content types at the root, the extension under extension/."""
    return [
        ("extension.vsixmanifest", vsixmanifest() if manifest is None else manifest),
        ("[Content_Types].xml", CONTENT_TYPES),
        ("extension/package.json", package_json() if pkg is None else pkg),
        ("extension/README.md", b"# Inspect AI\n"),
        ("extension/dist/extension.js", b"module.exports = {};\n"),
    ]


def write_vsix(directory: Path, items: list[tuple[str | zipfile.ZipInfo, bytes]] | bytes | None = None, filename: str = FILENAME) -> Path:
    """Write a package from (name, data) items, or the given archive bytes as they are."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / filename
    path.write_bytes(items if isinstance(items, bytes) else zip_bytes(items))
    return path


def zip_bytes(items: list[tuple[str | zipfile.ZipInfo, bytes]] | None = None, stream=None, comment: bytes = b"") -> bytes:
    buf = io.BytesIO() if stream is None else stream
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # zipfile warns about duplicate names; some tests write them on purpose
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in entries() if items is None else items:
                zf.writestr(name, data)
            zf.comment = comment
    return buf.getvalue()


class Unseekable(io.BytesIO):
    def seek(self, *args):
        raise OSError("not seekable")


def streamed_zip(items=None) -> bytes:
    """The archive zipfile writes to a stream it cannot seek back in: bit 3 set, zeros in each local header and a data descriptor after the data, as vsce writes the files it streams from disk."""
    return zip_bytes(items, stream=Unseekable())


def consistent(publisher: str = PUBLISHER, name: str = NAME, version: str = VERSION) -> list[tuple[str, bytes]]:
    """A well-formed package whose two manifests agree on the given identity."""
    return entries(package_json(publisher, name, version), vsixmanifest(publisher, name, version))


def with_extra(name: str, extra: bytes) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name)
    info.extra = extra
    return info


def unicode_path_alias(name: str, alias: str) -> zipfile.ZipInfo:
    """An entry named `name` in its headers that yauzl (vsce's reader) renames to `alias` via an Info-ZIP Unicode Path field."""
    payload = b"\x01" + struct.pack("<I", zlib.crc32(name.encode())) + alias.encode()
    return with_extra(name, struct.pack("<HH", 0x7075, len(payload)) + payload)


# The intended package plus a second copy of each manifest, named differently in
# the zip headers but carrying Unicode Path fields that alias the manifest names.
ALIASED_ENTRIES = entries() + [
    (unicode_path_alias("extension/alternate.json", "extension/package.json"), package_json(name="other-extension")),
    (unicode_path_alias("alternate.vsixmanifest", "extension.vsixmanifest"), vsixmanifest(id="other-extension")),
]
# --- Archives with a second central directory (Claude Security finding 4773470) -------------------


def split_zip(data: bytes) -> tuple[bytes, bytes, int]:
    """(everything before the central directory, the central directory, its entry count) of an archive without a comment."""
    count, size, offset = struct.unpack("<10xHII", data[-22:-2])
    return data[:offset], data[offset : offset + size], count


def end_record(count: int, size: int, offset: int) -> bytes:
    return struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, count, count, size, offset, 0)


def zip64_end_record(count: int, size: int, offset: int) -> bytes:
    return struct.pack("<4sQHHIIQQQQ", b"PK\x06\x06", 44, 45, 45, 0, 0, count, count, size, offset)


def shift_offsets(cd: bytes, delta: int, at: int = 0) -> bytes:
    """The central directory with every local header offset from `at` on moved by delta."""
    out, pos = bytearray(cd), 0
    while pos < len(out):
        n, m, k = struct.unpack_from("<HHH", out, pos + 28)
        offset = struct.unpack_from("<I", out, pos + 42)[0]
        struct.pack_into("<I", out, pos + 42, offset + delta if offset >= at else offset)
        pos += 46 + n + m + k
    return bytes(out)


def dual_directory(sentinel: bool) -> bytes:
    """One archive with two central directories: the intended package's for Python's zipfile, another extension's for yauzl.

    CPython's zipfile follows the Zip64 locator to the Zip64 end record just
    before it, which names the intended directory (3.9.6, 3.12.11 and 3.13.9
    do; 3.12.13 and 3.14.7 refuse the layout instead). yauzl 3 (vsce
    3.9.2's reader) follows the locator's offset field to the other Zip64 end
    record; yauzl 2 follows a locator only when the end record holds the Zip64
    sentinels and otherwise uses the end record's own fields. Both lead to the
    other directory. `sentinel` writes 0xFFFF/0xFFFFFFFF into the end record.
    """
    local_a, cd_a, count_a = split_zip(zip_bytes())
    local_b, cd_b, count_b = split_zip(zip_bytes(consistent(name="other-extension")))
    cd_b = shift_offsets(cd_b, len(local_a))
    cd_b_at = len(local_a) + len(local_b)
    zip64_b_at = cd_b_at + len(cd_b)
    cd_a_at = zip64_b_at + 56
    body = local_a + local_b + cd_b + zip64_end_record(count_b, len(cd_b), cd_b_at) + cd_a + zip64_end_record(count_a, len(cd_a), cd_a_at)
    body += struct.pack("<4sIQI", b"PK\x06\x07", 0, zip64_b_at, 1)
    if sentinel:
        return body + struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0)
    return body + end_record(count_b, len(cd_b), cd_b_at)


DUAL_LOCATOR = dual_directory(sentinel=False)
DUAL_SENTINEL = dual_directory(sentinel=True)

FOREIGN_METADATA = vsixmanifest(before_metadata='<Metadata xmlns="urn:other"><Identity Id="other-extension" Version="0.9.20" Publisher="ukaisi"/></Metadata>')
FOREIGN_IDENTITY = vsixmanifest(before_identity='<Identity xmlns="urn:other" Id="other-extension" Version="0.9.20" Publisher="ukaisi"/>')


def rejected(tmp_path: Path, items=None, *, extension_id: str = EXTENSION_ID, tag: str = TAG, filename: str = FILENAME) -> str:
    write_vsix(tmp_path / "vsix", items, filename)
    with pytest.raises(Rejected) as info:
        validator.verify(str(tmp_path / "vsix"), extension_id, tag)
    return str(info.value)


# --- Intended releases pass --------------------------------------------------------------


@pytest.mark.parametrize(
    "tag",
    [
        "v0.9.19",  # release-please default
        "0.9.19",  # include-v-in-tag: false (gen-release-please-config.sh `bare`)
        "inspect-ai-v0.9.19",  # include-component-in-tag (release-please's node default in manifest mode)
        "inspect-ai-0.9.19",  # both
    ],
)
def test_intended_release_passes_in_each_tag_shape(tmp_path, tag):
    write_vsix(tmp_path / "vsix")
    path, version = validator.verify(str(tmp_path / "vsix"), EXTENSION_ID, tag)
    assert (path, version) == (str(tmp_path / "vsix" / FILENAME), VERSION)


def test_first_release_of_a_new_version_passes_when_manifests_and_tag_agree(tmp_path):
    write_vsix(tmp_path / "vsix", consistent(version="1.0.0"), "inspect-ai-1.0.0.vsix")
    assert validator.verify(str(tmp_path / "vsix"), EXTENSION_ID, "v1.0.0")[1] == "1.0.0"


def test_file_name_is_not_evidence_but_must_be_plain(tmp_path):
    # A name that does not match the contents is fine: the manifests decide.
    write_vsix(tmp_path / "vsix", filename="other-0.0.1.vsix")
    assert validator.verify(str(tmp_path / "vsix"), EXTENSION_ID, TAG)[1] == VERSION


# --- The package names something this release may not publish ------------------------------


@pytest.mark.parametrize(
    "publisher, name, version",
    [
        (PUBLISHER, "other-extension", VERSION),  # another extension of the same publisher
        ("other-publisher", NAME, VERSION),  # another publisher a publish credential may reach
        ("other-publisher", "other-extension", VERSION),
        (PUBLISHER, NAME, "0.9.20"),  # a version the tag does not authorize
        (PUBLISHER, NAME, "0.9.1"),  # a prefix of the released version
        (PUBLISHER.upper(), NAME, VERSION),  # identity is compared exactly
    ],
)
def test_rejects_consistent_package_for_the_wrong_identity(tmp_path, publisher, name, version):
    message = rejected(tmp_path, consistent(publisher, name, version))
    assert "may only publish ukaisi.inspect-ai 0.9.19" in message
    assert f"{publisher}.{name} {version}" in message


@pytest.mark.parametrize("tag", ["v0.9.20", "0.9.18", "inspect-ai-v1.0.0"])
def test_rejects_package_whose_version_is_not_the_tags(tmp_path, tag):
    assert "may only publish" in rejected(tmp_path, tag=tag)


@pytest.mark.parametrize("extension_id", ["ukaisi.other-extension", "other.inspect-ai"])
def test_rejects_package_that_is_not_the_extension_id(tmp_path, extension_id):
    assert "may only publish" in rejected(tmp_path, extension_id=extension_id)


@pytest.mark.parametrize(
    "pkg, manifest",
    [
        (package_json(publisher="other-publisher"), vsixmanifest()),
        (package_json(), vsixmanifest(publisher="other-publisher")),
        (package_json(name="other-extension"), vsixmanifest()),
        (package_json(), vsixmanifest(id="other-extension")),
        (package_json(version="0.9.20"), vsixmanifest()),
        (package_json(), vsixmanifest(version="0.9.20")),
    ],
)
def test_rejects_manifests_that_disagree_with_each_other(tmp_path, pkg, manifest):
    # vsce and ovsx read package.json; the registries also read the XML. Both must say the same thing.
    assert "says" in rejected(tmp_path, entries(pkg, manifest))


# --- Archives that could make two consumers read different manifests -------------------------


def test_rejects_case_variant_manifest_entry(tmp_path):
    # vsce matches entry names case-insensitively; ovsx and the registries do not.
    items = [(n.replace("extension/package.json", "Extension/Package.json"), d) for n, d in entries()]
    assert "would be read as extension/package.json by vsce" in rejected(tmp_path, items)


def test_rejects_archive_with_manifest_and_case_variant_of_it(tmp_path):
    items = entries() + [("EXTENSION/PACKAGE.JSON", package_json(name="other-extension"))]
    assert "differ only in case" in rejected(tmp_path, items)


@pytest.mark.parametrize("name", ["extension/package.json", "extension.vsixmanifest"])
def test_rejects_repeated_manifest_entry(tmp_path, name):
    # Consumers disagree on whether the first or the last repeated entry wins.
    items = entries() + [(name, package_json(name="other-extension") if name.endswith(".json") else vsixmanifest(id="other-extension"))]
    assert "repeat or differ only in case" in rejected(tmp_path, items)


def test_rejects_repeated_entry_anywhere(tmp_path):
    items = entries() + [("extension/README.md", b"again")]
    assert "repeat" in rejected(tmp_path, items)


@pytest.mark.parametrize("name", ["../package.json", "/extension/package.json", "extension\\package.json", "C:extension/package.json", "extension//package.json", "./extension/package.json", "extension/../package.json"])
def test_rejects_unsafe_entry_names(tmp_path, name):
    assert "unsafe archive entry name" in rejected(tmp_path, entries() + [(name, b"{}")])


def test_accepts_directory_entries(tmp_path):
    write_vsix(tmp_path / "vsix", [("extension/", b""), ("extension/dist/", b"")] + entries())
    assert validator.verify(str(tmp_path / "vsix"), EXTENSION_ID, TAG)[1] == VERSION


def test_rejects_symlink_entry(tmp_path):
    link = zipfile.ZipInfo("extension/link")
    link.external_attr = (0o120777 << 16) | 0x20
    assert "is a symlink" in rejected(tmp_path, entries() + [(link, b"../../outside")])


@pytest.mark.parametrize(
    "name, alias",
    [("extension/alternate.json", "extension/package.json"), ("alternate.vsixmanifest", "extension.vsixmanifest"), ("extension/dist/x.js", "extension/dist/y.js")],
)
def test_rejects_unicode_path_extra_field_that_renames_an_entry_for_yauzl(tmp_path, name, alias):
    # yauzl applies the field (as does Python's zipfile from 3.12); Java's ZipFile and older
    # Python keep the header name, so the entry is one file to one consumer and the manifest
    # to another. The message names both, whichever Python runs the validator.
    message = rejected(tmp_path, entries() + [(unicode_path_alias(name, alias), package_json(name="other-extension"))])
    assert f"archive entry {name!r} carries a Unicode Path extra field naming it {alias!r}" in message


def test_rejects_both_manifests_aliased_at_once(tmp_path):
    assert "Unicode Path extra field" in rejected(tmp_path, ALIASED_ENTRIES)


@pytest.mark.parametrize("extra", [b"\x75\x70", struct.pack("<HH", 0x5455, 9) + b"\x01\x00\x00\x00\x00"])
def test_rejects_extra_field_data_that_does_not_parse(tmp_path, extra):
    # Python's zipfile refuses some corrupt extra fields itself while listing the archive; the validator refuses the rest.
    message = rejected(tmp_path, entries() + [(with_extra("extension/dist/x.js", extra), b"")])
    assert "malformed extra-field data" in message or "not a readable zip archive" in message


def test_accepts_ordinary_extra_fields(tmp_path):
    timestamp = struct.pack("<HHBI", 0x5455, 5, 1, 1_700_000_000)  # Info-ZIP extended timestamp
    write_vsix(tmp_path / "vsix", entries() + [(with_extra("extension/dist/x.js", timestamp), b"")])
    assert validator.verify(str(tmp_path / "vsix"), EXTENSION_ID, TAG)[1] == VERSION


@pytest.mark.parametrize("missing", ["extension/package.json", "extension.vsixmanifest"])
def test_rejects_missing_manifest(tmp_path, missing):
    assert f"{missing} is missing" in rejected(tmp_path, [(n, d) for n, d in entries() if n != missing])


def test_rejects_non_zip(tmp_path):
    (tmp_path / "vsix").mkdir()
    (tmp_path / "vsix" / FILENAME).write_bytes(b"#!/bin/sh\necho not a zip\n")
    with pytest.raises(Rejected, match="not an end-of-central-directory record"):
        validator.verify(str(tmp_path / "vsix"), EXTENSION_ID, TAG)


def test_rejects_oversized_manifest(tmp_path):
    big = package_json(padding="x" * (1 << 20))
    assert "larger than" in rejected(tmp_path, entries(pkg=big))


# --- Zip structure: one central directory, the same for every reader ---------------------------

HONEST = zip_bytes()
END = len(HONEST) - 22
LOCAL, CENTRAL, COUNT = split_zip(HONEST)


def patched(data: bytes, offset: int, fmt: str, *values) -> bytes:
    out = bytearray(data)
    struct.pack_into(fmt, out, offset, *values)
    return bytes(out)


def local_header(data: bytes, name: str) -> int:
    return zipfile.ZipFile(io.BytesIO(data)).getinfo(name).header_offset


def central_record(data: bytes, name: str) -> int:
    return data.index(name.encode(), len(split_zip(data)[0])) - 46


def with_comment(name: str, comment: bytes) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name)
    info.comment = comment  # a file comment lives in the central directory only
    return info


@pytest.mark.parametrize(
    "data, reason",
    [(DUAL_LOCATOR, "does not end at the end-of-central-directory record"), (DUAL_SENTINEL, "the end-of-central-directory record defers to Zip64 records")],
    ids=["zip64-locator-without-sentinels", "zip64-sentinels"],
)
def test_rejects_the_findings_two_central_directory_layouts(tmp_path, data, reason):
    # Refused by the structural checks, before zipfile reads anything, whichever Python runs the validator.
    assert reason in rejected(tmp_path, data)


def test_honest_archive_passes_the_structural_checks():
    names = [r[0] for r in validator.check_structure(HONEST)]
    assert names == [n.encode() for n, _ in entries()]


@pytest.mark.parametrize(
    "data, reason",
    [
        (zip_bytes(comment=b"note"), "last 22 bytes are not an end-of-central-directory record"),
        (HONEST + b"\0" * 22, "last 22 bytes are not an end-of-central-directory record"),
        (patched(HONEST, END + 20, "<H", 1), "has a comment or names more than one disk"),  # a comment length with no comment
        (patched(HONEST, END + 4, "<H", 1), "names more than one disk"),
        (patched(HONEST, END + 6, "<H", 1), "names more than one disk"),
        (patched(HONEST, END + 8, "<H", COUNT + 1), "names more than one disk"),  # this disk's count is not the total
        (patched(HONEST, END + 8, "<HH", COUNT - 1, COUNT - 1), f"counts {COUNT - 1} entries but the central directory holds {COUNT}"),
        (patched(HONEST, END + 8, "<HH", COUNT + 1, COUNT + 1), f"counts {COUNT + 1} entries but the central directory holds {COUNT}"),
        (patched(HONEST, END + 12, "<I", 0xFFFFFFFF), "defers to Zip64 records"),
        (patched(HONEST, END + 16, "<I", 0xFFFFFFFF), "defers to Zip64 records"),
        # zipfile reads a directory that does not end at the end record from where it would end (it
        # assumes prepended data); yauzl reads it at the offset the end record names
        (b"\0" * 16 + HONEST, "does not end at the end-of-central-directory record"),
        (LOCAL + CENTRAL + b"\0" * 16 + end_record(COUNT, len(CENTRAL), len(LOCAL)), "does not end at the end-of-central-directory record"),
        (patched(HONEST, len(LOCAL), "<4s", b"PK\x01\x03"), f"malformed central-directory record at offset {len(LOCAL)}"),
        (patched(HONEST, central_record(HONEST, "extension/README.md") + 20, "<I", 0xFFFFFFFF), "central-directory record for b'extension/README.md' defers to Zip64 fields"),
        (patched(HONEST, central_record(HONEST, "extension/README.md") + 42, "<I", 0xFFFFFFFF), "defers to Zip64 fields"),
        (patched(HONEST, central_record(HONEST, "extension/README.md") + 34, "<H", 1), "defers to Zip64 fields"),
    ],
    ids=["zip-comment", "trailing-data", "comment-length", "disk-number", "directory-disk", "disk-count", "fewer-entries-counted", "more-entries-counted", "size-sentinel", "offset-sentinel", "prepended-data", "gap-before-end-record", "bad-record-signature", "entry-size-sentinel", "entry-offset-sentinel", "entry-disk"],
)
def test_rejects_end_record_and_central_directory_that_readers_could_resolve_differently(tmp_path, data, reason):
    assert reason in rejected(tmp_path, data)


def with_gap(at: int, gap: bytes) -> bytes:
    """The honest archive with `gap` inserted at offset `at` of its entry area, the directory and end record adjusted to match."""
    central = shift_offsets(CENTRAL, len(gap), at)
    return LOCAL[:at] + gap + LOCAL[at:] + central + end_record(COUNT, len(central), len(LOCAL) + len(gap))


@pytest.mark.parametrize(
    "signature, reason",
    [
        (b"PK\x06\x07", "a Zip64 end-of-central-directory locator signature"),
        (b"PK\x06\x06", "a Zip64 end-of-central-directory signature"),
        (b"PK\x05\x06", "a second end-of-central-directory signature"),
    ],
)
@pytest.mark.parametrize("where", ["first-entry-comment", "last-entry-comment-at-locator-position", "before-first-entry", "between-entries", "before-directory"])
def test_rejects_zip64_and_second_end_signatures_outside_entry_data(tmp_path, signature, reason, where):
    if where == "first-entry-comment":
        data = zip_bytes([(with_comment("extension.vsixmanifest", signature + b" in a comment"), vsixmanifest())] + entries()[1:])
    elif where == "last-entry-comment-at-locator-position":
        # the last record's comment ends 20 bytes before the end record, where zipfile looks for a Zip64 locator
        data = zip_bytes(entries() + [(with_comment("extension/z.txt", signature + b"\0" * 16), b"")])
    elif where == "before-first-entry":
        data = with_gap(0, b"gap " + signature)
    elif where == "between-entries":
        data = with_gap(local_header(HONEST, "extension/package.json"), b"gap " + signature)
    else:
        data = with_gap(len(LOCAL), b"gap " + signature)
    assert f"the archive contains {reason} at offset" in rejected(tmp_path, data)


def test_gaps_without_signatures_pass():
    # The gap alone is not what the scan refuses.
    for at in (0, local_header(HONEST, "extension/package.json"), len(LOCAL)):
        assert len(validator.check_structure(with_gap(at, b"gap bytes"))) == COUNT


@pytest.mark.parametrize("signature", [b"PK\x06\x06", b"PK\x06\x07", b"PK\x05\x06"])
def test_rejects_those_signatures_in_trailing_data(tmp_path, signature):
    assert "last 22 bytes are not an end-of-central-directory record" in rejected(tmp_path, HONEST + signature)


@pytest.mark.parametrize("signature", [b"PK\x06\x06", b"PK\x06\x07", b"PK\x05\x06"])
def test_accepts_those_signatures_inside_entry_data(tmp_path, signature):
    # Compressed or stored bytes can match by chance, or a bundled zip holds them; no reader looks
    # for these records there (decision: Ransom, 2026-09-30).
    stored = zipfile.ZipInfo("extension/dist/payload.bin")
    stored.compress_type = zipfile.ZIP_STORED
    write_vsix(tmp_path / "vsix", entries() + [(stored, b"data " + signature + b" data")])
    assert validator.verify(str(tmp_path / "vsix"), EXTENSION_ID, TAG)[1] == VERSION


def test_accepts_a_bundled_zip_stored_as_entry_data(tmp_path):
    nested = zipfile.ZipInfo("extension/dist/nested.zip")
    nested.compress_type = zipfile.ZIP_STORED
    write_vsix(tmp_path / "vsix", entries() + [(nested, DUAL_LOCATOR)])
    assert validator.verify(str(tmp_path / "vsix"), EXTENSION_ID, TAG)[1] == VERSION


@pytest.mark.parametrize("name", ["extension/package.json", "extension.vsixmanifest", "extension/README.md"])
def test_rejects_local_header_that_names_the_entry_differently(tmp_path, name):
    at = local_header(HONEST, name) + 30
    data = patched(HONEST, at + len(name) - 1, "<c", b"X")
    assert f"archive entry {name.encode()!r} is named {(name[:-1] + 'X').encode()!r} in its local header" in rejected(tmp_path, data)


@pytest.mark.parametrize("name", ["extension/package.json", "extension.vsixmanifest"])
@pytest.mark.parametrize("field, offset", [("crc", 14), ("compressed size", 18), ("size", 22)])
def test_rejects_manifest_local_header_whose_crc_or_sizes_differ(tmp_path, name, field, offset):
    at = local_header(HONEST, name) + offset
    data = patched(HONEST, at, "<I", struct.unpack_from("<I", HONEST, at)[0] + 1)
    assert f"{name}'s local header does not match its central-directory record" in rejected(tmp_path, data)


def test_accepts_data_descriptors_as_vsce_writes_them(tmp_path):
    data = streamed_zip()
    assert all(i.flag_bits & 8 for i in zipfile.ZipFile(io.BytesIO(data)).infolist())
    write_vsix(tmp_path / "vsix", data)
    assert validator.verify(str(tmp_path / "vsix"), EXTENSION_ID, TAG)[1] == VERSION


def descriptor(data: bytes, name: str) -> int:
    """Offset of the data descriptor that follows the named entry's data."""
    at = local_header(data, name)
    n, m = struct.unpack_from("<HH", data, at + 26)
    return at + 30 + n + m + zipfile.ZipFile(io.BytesIO(data)).getinfo(name).compress_size


@pytest.mark.parametrize("name", ["extension/package.json", "extension.vsixmanifest"])
@pytest.mark.parametrize("change", ["descriptor-size", "descriptor-signature", "local-header-bit-3", "local-header-size"])
def test_rejects_manifest_data_descriptor_that_differs(tmp_path, name, change):
    data = streamed_zip()
    if change == "descriptor-size":
        at = descriptor(data, name) + 12
        data = patched(data, at, "<I", struct.unpack_from("<I", data, at)[0] + 1)
    elif change == "descriptor-signature":
        data = patched(data, descriptor(data, name), "<4s", b"PK\x07\x09")
    elif change == "local-header-bit-3":
        data = patched(data, local_header(data, name) + 6, "<H", struct.unpack_from("<H", data, local_header(data, name) + 6)[0] & ~8)
    else:
        data = patched(data, local_header(data, name) + 22, "<I", 7)
    assert f"{name}'s local header does not match its central-directory record" in rejected(tmp_path, data)


def test_rejects_entry_without_local_header(tmp_path):
    data = patched(HONEST, central_record(HONEST, "extension/README.md") + 42, "<I", 1)
    assert "archive entry b'extension/README.md' has no local header at offset 1" in rejected(tmp_path, data)


def test_rejects_entry_that_runs_into_the_central_directory(tmp_path):
    data = patched(HONEST, central_record(HONEST, "extension/dist/extension.js") + 20, "<I", len(HONEST))
    assert "archive entry b'extension/dist/extension.js' runs into the central directory" in rejected(tmp_path, data)


def test_rejects_entries_that_overlap(tmp_path):
    # Two directory records for one local header: an entry hidden inside another's bytes.
    at = central_record(HONEST, "extension/README.md")
    n, m, k = struct.unpack_from("<HHH", HONEST, at + 28)
    central = CENTRAL + HONEST[at : at + 46 + n + m + k]
    data = LOCAL + central + end_record(COUNT + 1, len(central), len(LOCAL))
    assert "archive entries overlap at offset" in rejected(tmp_path, data)


def test_rejects_zipfile_listing_that_differs_from_the_checked_directory(tmp_path, monkeypatch):
    # Defence in depth: whatever zipfile reads must be the directory the structural checks passed.
    real = validator.check_structure
    monkeypatch.setattr(validator, "check_structure", lambda data: [(name, crc, csize, size, offset + 1) for name, crc, csize, size, offset in real(data)])
    assert "Python's zipfile lists different entries" in rejected(tmp_path)


# --- Malformed manifests ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "pkg, reason",
    [
        (b"not json", "not strict JSON"),
        (b"\xef\xbb\xbf" + package_json(), "not strict JSON"),  # a BOM: JSON.parse rejects it too
        (b'["ukaisi", "inspect-ai", "0.9.19"]', "not a JSON object"),
        (b'{"name": "inspect-ai", "publisher": "ukaisi", "version": "0.9.19", "publisher": "other"}', "duplicate keys"),
        (b'{"name": "inspect-ai", "publisher": "ukaisi"}', "version None is missing"),
        (b'{"name": "inspect-ai", "publisher": "ukaisi", "version": 1}', "version 1 is missing or malformed"),
        (package_json(version="0.9.19-rc.1"), "version '0.9.19-rc.1' is missing or malformed"),
        (package_json(version="v0.9.19"), "malformed"),
        (package_json(version="0.09.19"), "malformed"),
        (package_json(publisher="uk.aisi"), "publisher 'uk.aisi' is missing or malformed"),
        (package_json(name="inspect ai"), "name 'inspect ai' is missing or malformed"),
        (package_json(name=""), "malformed"),
        # Python's json accepts these; JSON.parse (vsce, ovsx) does not, so they must not reach a publisher
        (package_json().replace(b'"displayName": "Inspect AI"', b'"extra": NaN'), "NaN is not JSON"),
        (package_json().replace(b'"displayName": "Inspect AI"', b'"extra": Infinity'), "Infinity is not JSON"),
        (package_json().replace(b'"displayName": "Inspect AI"', b'"extra": -Infinity'), "-Infinity is not JSON"),
    ],
)
def test_rejects_malformed_package_json(tmp_path, pkg, reason):
    assert reason in rejected(tmp_path, entries(pkg=pkg))


ENTITY_MANIFEST = vsixmanifest().replace(b"<PackageManifest", b'<!DOCTYPE x [<!ENTITY p "ukaisi">]><PackageManifest', 1).replace(b'Publisher="ukaisi"', b'Publisher="&p;"')


@pytest.mark.parametrize(
    "manifest, reason",
    [
        (b"<not xml", "not well-formed XML"),
        (ENTITY_MANIFEST, "declares a DTD or entities"),
        (vsixmanifest().replace(b"<PackageManifest", b"<!DOCTYPE PackageManifest><PackageManifest", 1), "declares a DTD or entities"),
        (vsixmanifest().replace(VSX_NS.encode(), b"http://example.com/other", 1), "not PackageManifest"),
        (vsixmanifest().replace(b"<Metadata>", b"<Metadata><Identity Id=\"other-extension\" Version=\"0.9.19\" Publisher=\"ukaisi\"/>", 1), "expected one Identity element under Metadata"),
        (vsixmanifest().replace(b"</Metadata>", b"</Metadata><Metadata/>", 1), "expected one Metadata element under the root"),
        # vsce's xml2js reader ignores namespaces and takes the first Metadata / Identity it meets
        (FOREIGN_METADATA, "expected one Metadata element under the root, found ['{urn:other}Metadata'"),
        (FOREIGN_IDENTITY, "expected one Identity element under Metadata, found ['{urn:other}Identity'"),
        (vsixmanifest(installation_extra='<Identity Id="other-extension" Version="0.9.20" Publisher="ukaisi"/>'), "expected one Identity element under Metadata"),
        (vsixmanifest(installation_extra="<Metadata/>"), "expected one Metadata element under the root"),
        (vsixmanifest(before_metadata='<Installation xmlns="urn:other"><Metadata/></Installation>'), "expected one Metadata element under the root"),
        (vsixmanifest(identity_attrs='Id="inspect-ai" Version="0.9.19" Publisher="ukaisi" d:Id="other-extension"'), "Identity has namespaced attributes"),
        (vsixmanifest(identity_attrs='Id="inspect-ai" Version="0.9.19"'), "publisher None is missing"),
        (vsixmanifest(identity_attrs='Id="inspect-ai" Publisher="ukaisi"'), "version None is missing"),
        (vsixmanifest(version="0.9.19-rc.1"), "malformed"),
        (b"\xff\xfe" + vsixmanifest(), "not UTF-8"),
    ],
)
def test_rejects_malformed_vsixmanifest(tmp_path, manifest, reason):
    assert reason in rejected(tmp_path, entries(manifest=manifest))


# --- The artifact directory ----------------------------------------------------------------


def test_rejects_empty_directory(tmp_path):
    (tmp_path / "vsix").mkdir()
    with pytest.raises(Rejected, match="exactly one file"):
        validator.verify(str(tmp_path / "vsix"), EXTENSION_ID, TAG)


def test_rejects_second_file_however_named(tmp_path):
    write_vsix(tmp_path / "vsix")
    (tmp_path / "vsix" / ".hidden").write_text("")
    with pytest.raises(Rejected, match="exactly one file"):
        validator.verify(str(tmp_path / "vsix"), EXTENSION_ID, TAG)


def test_rejects_symlink_artifact(tmp_path):
    real = write_vsix(tmp_path / "elsewhere")
    (tmp_path / "vsix").mkdir()
    os.symlink(real, tmp_path / "vsix" / FILENAME)
    with pytest.raises(Rejected, match="not a regular file"):
        validator.verify(str(tmp_path / "vsix"), EXTENSION_ID, TAG)


def test_rejects_directory_artifact(tmp_path):
    write_vsix(tmp_path / "vsix" / FILENAME)
    with pytest.raises(Rejected, match="not a regular file"):
        validator.verify(str(tmp_path / "vsix"), EXTENSION_ID, TAG)


@pytest.mark.parametrize("filename", ["inspect-ai.vsix.sh", "inspect ai.vsix", ".vsix", "-o.vsix", "inspect-ai.VSIX", "inspect-ai.zip", "$(id).vsix"])
def test_rejects_artifact_names_that_are_not_plain(tmp_path, filename):
    assert "not a plain <name>.vsix" in rejected(tmp_path, filename=filename)


# --- The trusted inputs must have the expected shape too -------------------------------------


@pytest.mark.parametrize("extension_id", ["inspect-ai", "ukaisi/inspect-ai", "ukaisi.inspect-ai.extra", "uk aisi.inspect-ai", "", "ukaisi."])
def test_rejects_extension_id_that_is_not_publisher_dot_name(tmp_path, extension_id):
    assert "not <publisher>.<name>" in rejected(tmp_path, extension_id=extension_id)


@pytest.mark.parametrize("tag", ["v0.9", "v0.9.19-rc.1", "v0.9.19.1", "release", "", "v01.9.19", "0.9.19v", "v0.9.19 ", "inspect-ai_v0.9.19"])
def test_rejects_tag_without_a_trailing_semver(tmp_path, tag):
    assert "does not end in an X.Y.Z version" in rejected(tmp_path, tag=tag)


# --- The step as bash runs it ------------------------------------------------------------------


def run_bash(script: str, *, cwd: Path, env: dict) -> subprocess.CompletedProcess:
    # GitHub runs `run:` scripts with `bash --noprofile --norc -eo pipefail`.
    return subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script], cwd=cwd, env={**os.environ, **env}, text=True, capture_output=True, check=False)


def read_outputs(path: Path) -> dict[str, str]:
    """Parse a GITHUB_OUTPUT file written with heredoc delimiters."""
    outputs: dict[str, str] = {}
    lines = path.read_text().splitlines()
    i = 0
    while i < len(lines):
        m = re.fullmatch(r"([\w-]+)<<(\S+)", lines[i])
        assert m, f"output not written with a heredoc delimiter: {lines[i]!r}"
        end = lines.index(m.group(2), i + 1)
        outputs[m.group(1)] = "\n".join(lines[i + 1 : end])
        i = end + 1
    return outputs


def test_step_writes_its_outputs_with_heredocs_and_uses_the_step_env(tmp_path):
    write_vsix(tmp_path / "vsix")
    output = tmp_path / "output"
    output.touch()
    s = step(VERIFY)
    assert s["env"] == {"VSIX_DIR": "vsix", "EXTENSION_ID": "${{ inputs.extension-id }}", "TAG": "${{ inputs.tag }}"}
    env = {**s["env"], "EXTENSION_ID": EXTENSION_ID, "TAG": TAG, "GITHUB_OUTPUT": str(output)}
    result = run_bash(s["run"], cwd=tmp_path, env=env)
    assert result.returncode == 0, result.stderr
    assert read_outputs(output) == {"vsix": f"vsix/{FILENAME}", "version": VERSION, "publisher": PUBLISHER, "name": NAME}
    assert f"Verified vsix/{FILENAME}: {EXTENSION_ID} {VERSION} (tag {TAG})" in result.stdout


def test_step_fails_with_an_error_annotation_and_no_outputs(tmp_path):
    write_vsix(tmp_path / "vsix", consistent(name="other-extension"))
    output = tmp_path / "output"
    output.touch()
    env = {**step(VERIFY)["env"], "EXTENSION_ID": EXTENSION_ID, "TAG": TAG, "GITHUB_OUTPUT": str(output)}
    result = run_bash(step(VERIFY)["run"], cwd=tmp_path, env=env)
    assert result.returncode == 1
    assert "::error::VSIX rejected: package is ukaisi.other-extension 0.9.19" in result.stdout
    assert output.read_text() == ""


# --- The publish job, step by step ------------------------------------------------------------

FAKE_TOOL = f'''#!{sys.executable}
"""Stand-in for npm, vsce, ovsx and gh: records every call; serves canned listings from $FAKE_STORE."""
import json, os, pathlib, sys

tool = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
store = pathlib.Path(os.environ["FAKE_STORE"])
with (store / "calls.jsonl").open("a") as log:
    log.write(json.dumps({{"tool": tool, "argv": args}}) + "\\n")
canned = store / f"{{tool}}-{{args[0] if args else ''}}.txt"
if canned.exists():
    sys.stdout.write(canned.read_text())
    sys.exit(0)
if tool == "ovsx" and args[:1] == ["get"]:
    sys.exit("Error: Extension not found: " + args[1])
'''

# Stand-in for vsce's out/zip.js, which the cross-check step finds next to the `vsce` on PATH:
# records the call and returns the canned view from $FAKE_STORE/vsce-read.json, or throws.
FAKE_READER = """
const fs = require("fs"), path = require("path");
exports.readVSIXPackage = async (packagePath) => {
  const store = process.env.FAKE_STORE;
  fs.appendFileSync(path.join(store, "calls.jsonl"), JSON.stringify({ tool: "readVSIXPackage", argv: [packagePath] }) + "\\n");
  const canned = path.join(store, "vsce-read.json");
  if (!fs.existsSync(canned)) throw new Error("Manifest not found");
  return JSON.parse(fs.readFileSync(canned, "utf8"));
};
"""


def vsce_view(publisher=PUBLISHER, name=NAME, version=VERSION, *, xml: dict | None = None) -> dict:
    """What readVSIXPackage returns: the parsed package.json and the xml2js form of the vsixmanifest."""
    identity = {"Language": "en-US", "Id": name, "Version": version, "Publisher": publisher} if xml is None else xml
    return {"manifest": {"publisher": publisher, "name": name, "version": version}, "xmlManifest": {"PackageManifest": {"Metadata": [{"Identity": [{"$": identity}]}]}}}


# Both registries are published to with Trusted Publishing, so the action takes no secret.
EXPRESSIONS = {
    "${{ inputs.extension-id }}": EXTENSION_ID,
    "${{ inputs.tag }}": TAG,
    "${{ inputs.node-version }}": "22",
    "${{ needs.release-please.outputs.tag_name }}": TAG,
    "${{ github.repository }}": "meridianlabs-ai/inspect_vscode",
}


@dataclass
class JobRun:
    outcomes: dict = field(default_factory=dict)  # by step name: success, failure, skipped
    logs: dict = field(default_factory=dict)
    calls: list = field(default_factory=list)

    def argv(self, tool: str) -> list[list[str]]:
        return [c["argv"] for c in self.calls if c["tool"] == tool]


def resolve(value, outputs: dict[str, str]) -> str:
    value = str(value)
    if m := re.fullmatch(r"\$\{\{ steps\.verify\.outputs\.(\w+) \}\}", value):
        return outputs[m.group(1)]
    if value.startswith("${{"):
        assert value in EXPRESSIONS, f"expression not modelled: {value}"
        return EXPRESSIONS[value]
    assert "${{" not in value, f"expression inside a value is not modelled: {value}"
    return value


def should_run(condition, job_ok: bool) -> bool:
    if condition is None:
        return job_ok
    if condition == "${{ inputs.publish-openvsx == 'true' }}":
        return job_ok  # the default input is true
    raise AssertionError(f"step condition not modelled: {condition}")


def run_publish_job(tmp_path: Path, *, items=None, filename: str = FILENAME, vsce_show: str | None = None, ovsx_get: str | None = None, vsce_reads: dict | None = vsce_view()) -> JobRun:
    store = tmp_path / "store"
    store.mkdir()
    if vsce_reads is not None:
        (store / "vsce-read.json").write_text(json.dumps(vsce_reads))
    if vsce_show is not None:
        (store / "vsce-show.txt").write_text(vsce_show)
    if ovsx_get is not None:
        (store / "ovsx-get.txt").write_text(ovsx_get)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("npm", "vsce", "ovsx", "gh"):
        (bin_dir / tool).write_text(FAKE_TOOL)
        (bin_dir / tool).chmod(0o755)
    (bin_dir / "out").mkdir()
    (bin_dir / "out" / "zip.js").write_text(FAKE_READER)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runner_temp = tmp_path / "runner-temp"
    runner_temp.mkdir()
    job_env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_STORE": str(store),
        "RUNNER_TEMP": str(runner_temp),
        "GITHUB_ACTION_PATH": str(ACTION.parent),
        "GITHUB_PATH": str(tmp_path / "github-path"),
    }
    run = JobRun()
    outputs: dict[str, str] = {}
    job_ok = True
    for s in publish_steps():
        name = s.get("name") or s["uses"]
        if not should_run(s.get("if"), job_ok):
            run.outcomes[name] = "skipped"
            continue
        if "uses" in s:
            if s["uses"].startswith("actions/download-artifact@"):
                assert s["with"] == {"name": "vsix", "path": "vsix"}
                write_vsix(workspace / "vsix", items, filename)
            else:
                assert s["uses"].startswith("actions/setup-node@"), f"uses step not modelled: {s['uses']}"
            run.outcomes[name] = "success"
            continue
        output = tmp_path / f"output-{len(run.outcomes)}"
        output.touch()
        env = {**job_env, **{k: resolve(v, outputs) for k, v in s.get("env", {}).items()}, "GITHUB_OUTPUT": str(output)}
        result = run_bash(s["run"], cwd=workspace, env=env)
        run.logs[name] = result
        if s.get("id") == "verify":
            outputs = read_outputs(output)
        run.outcomes[name] = "success" if result.returncode == 0 else "failure"
        job_ok = job_ok and result.returncode == 0
    calls = store / "calls.jsonl"
    run.calls = [json.loads(line) for line in calls.read_text().splitlines()] if calls.exists() else []
    return run


def test_intended_release_is_verified_then_published(tmp_path):
    run = run_publish_job(tmp_path)
    assert run.outcomes == {"Setup Node.js": "success", "Download VSIX artifact": "success", VERIFY: "success", INSTALL: "success", CROSSCHECK: "success", MARKETPLACE: "success", OPENVSX: "success"}
    vsix = f"vsix/{FILENAME}"
    clis = tmp_path / "runner-temp" / "marketplace-clis"
    assert run.argv("npm") == [["ci", "--ignore-scripts", "--no-audit", "--no-fund", "--prefix", str(clis)]]
    assert (clis / "package.json").read_bytes() == CLIS_PACKAGE.read_bytes()
    assert (clis / "package-lock.json").read_bytes() == CLIS_LOCK.read_bytes()
    assert (tmp_path / "github-path").read_text() == f"{clis}/node_modules/.bin\n"
    assert run.argv("readVSIXPackage") == [[vsix]]
    assert f"vsce reads {vsix} as {EXTENSION_ID} {VERSION}" in run.logs[CROSSCHECK].stdout
    assert run.argv("vsce") == [["show", EXTENSION_ID, "--json"], ["publish", "--packagePath", vsix, "--oidc"]]
    assert run.argv("ovsx") == [["get", EXTENSION_ID, "--metadata"], ["publish", vsix, "--trusted-publishing"]]
    assert run.argv("gh") == []


@pytest.mark.parametrize(
    "items",
    [
        consistent(name="other-extension"),
        consistent(publisher="other-publisher"),
        consistent(version="0.9.20"),
        entries(pkg=package_json(name="other-extension")),  # manifests disagree
        entries() + [("EXTENSION/PACKAGE.JSON", package_json(name="other-extension"))],
        ALIASED_ENTRIES,
        entries(manifest=FOREIGN_METADATA),
        entries(manifest=FOREIGN_IDENTITY),
        entries(pkg=package_json().replace(b'"displayName": "Inspect AI"', b'"extra": NaN')),
        DUAL_LOCATOR,
        DUAL_SENTINEL,
    ],
    ids=["other-name", "other-publisher", "other-version", "disagreeing-manifests", "case-variant-manifest", "unicode-path-aliases", "foreign-namespace-metadata", "foreign-namespace-identity", "nan-in-package-json", "two-directories-zip64-locator", "two-directories-zip64-sentinels"],
)
def test_hostile_package_fails_verify_and_no_publisher_or_installer_runs(tmp_path, items):
    run = run_publish_job(tmp_path, items=items)
    assert run.outcomes[VERIFY] == "failure"
    assert "::error::VSIX rejected" in run.logs[VERIFY].stdout
    assert {n: o for n, o in run.outcomes.items() if n in (INSTALL, CROSSCHECK, MARKETPLACE, OPENVSX)} == {INSTALL: "skipped", CROSSCHECK: "skipped", MARKETPLACE: "skipped", OPENVSX: "skipped"}
    assert run.calls == []


@pytest.mark.parametrize(
    "vsce_reads, reason",
    [
        (vsce_view(name="other-extension"), 'vsce reads extension/package.json as ["ukaisi","other-extension","0.9.19"], but Verify VSIX read ["ukaisi","inspect-ai","0.9.19"]'),
        (vsce_view(publisher="other-publisher"), "vsce reads extension/package.json as"),
        (vsce_view(version="0.9.20"), "vsce reads extension/package.json as"),
        (vsce_view(version="0.9.19 "), "vsce reads extension/package.json as"),
        (vsce_view(xml={"Id": "other-extension", "Version": VERSION, "Publisher": PUBLISHER}), 'vsce reads extension.vsixmanifest as ["ukaisi","other-extension","0.9.19"]'),
        (vsce_view(xml={"Id": NAME, "Version": VERSION}), "vsce reads extension.vsixmanifest as"),
        ({"manifest": {"publisher": PUBLISHER, "name": NAME, "version": VERSION}, "xmlManifest": {"PackageManifest": {}}}, "vsce's reader failed on vsix/"),
        (None, "vsce's reader failed on vsix/inspect-ai-0.9.19.vsix: Manifest not found"),
    ],
    ids=["other-name", "other-publisher", "other-version", "version-not-exact", "xml-other-id", "xml-no-publisher", "xml-no-identity", "reader-throws"],
)
def test_vsce_reader_disagreeing_with_verify_fails_the_job_before_any_pat(tmp_path, vsce_reads, reason):
    run = run_publish_job(tmp_path, vsce_reads=vsce_reads)
    assert run.outcomes[VERIFY] == "success" and run.outcomes[CROSSCHECK] == "failure"
    assert f"::error::VSIX rejected: {reason}" in run.logs[CROSSCHECK].stdout
    assert {n: run.outcomes[n] for n in (MARKETPLACE, OPENVSX)} == {MARKETPLACE: "skipped", OPENVSX: "skipped"}
    assert [c["tool"] for c in run.calls] == ["npm", "readVSIXPackage"]  # installed and read; nothing published


def test_vsce_reader_that_never_settles_fails_the_job(tmp_path):
    run_publish_job(tmp_path)  # lay out the stand-ins, then make the reader hang
    (tmp_path / "bin" / "out" / "zip.js").write_text("exports.readVSIXPackage = () => new Promise(() => {});\n")
    s = step(CROSSCHECK)
    env = {"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", **{k: resolve(v, {"vsix": f"vsix/{FILENAME}", "version": VERSION, "publisher": PUBLISHER, "name": NAME}) for k, v in s["env"].items()}}
    result = run_bash(s["run"], cwd=tmp_path / "workspace", env=env)
    assert result.returncode == 1
    assert f"::error::VSIX rejected: vsce's reader did not finish reading vsix/{FILENAME}" in result.stdout


def test_second_artifact_file_fails_verify(tmp_path):
    run = run_publish_job(tmp_path, items=[("extension.vsixmanifest", vsixmanifest())], filename="extra.vsix")
    assert run.outcomes[VERIFY] == "failure" and run.calls == []


def test_verify_runs_after_download_and_before_any_step_that_holds_a_secret_or_installs():
    names = [s.get("name") or s["uses"] for s in publish_steps()]
    verify = names.index(VERIFY)
    assert names.index("Download VSIX artifact") < verify < names.index(INSTALL) < names.index(CROSSCHECK) < names.index(MARKETPLACE)
    for s in publish_steps():
        assert "secrets." not in yaml.safe_dump(s), f"{s.get('name')} holds a secret"


def test_publish_job_uses_nothing_the_build_job_produced_except_the_artifact():
    steps = publish_steps()
    assert "needs." not in yaml.safe_dump(action())
    assert "version" not in workflow()["jobs"]["build"]["outputs"]
    for name in (CROSSCHECK, MARKETPLACE, OPENVSX):
        assert step(name)["env"]["VSIX"] == "${{ steps.verify.outputs.vsix }}"
    for name in (CROSSCHECK, MARKETPLACE, OPENVSX):
        assert step(name)["env"]["VERSION"] == "${{ steps.verify.outputs.version }}"
        assert step(name)["env"]["PUBLISHER"] == "${{ steps.verify.outputs.publisher }}"
        assert step(name)["env"]["NAME"] == "${{ steps.verify.outputs.name }}"
    for name in (VERIFY, MARKETPLACE, OPENVSX):
        assert step(name)["env"]["EXTENSION_ID"] == "${{ inputs.extension-id }}"
    assert step(VERIFY)["env"]["TAG"] == "${{ inputs.tag }}"
    assert not any(s.get("uses", "").startswith("actions/checkout") for s in steps)
    assert all(s.get("shell") == "bash" for s in steps if "run" in s)


# --- The marketplace CLIs: installed from the lock file --------------------------------------------


def cli_versions() -> dict[str, str]:
    return json.loads(CLIS_PACKAGE.read_text())["dependencies"]


def test_marketplace_clis_are_pinned_exactly_and_the_lock_file_agrees():
    # Their code runs in a job that can mint both registries' OIDC tokens, so every package in the
    # tree, transitive and native ones included, comes from the reviewed lock file.
    versions = cli_versions()
    assert set(versions) == {"@vscode/vsce", "ovsx"}
    assert all(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", v) for v in versions.values()), versions
    lock = json.loads(CLIS_LOCK.read_text())
    assert lock["lockfileVersion"] == 3
    packages = lock["packages"]
    assert packages[""]["dependencies"] == versions
    for name, version in versions.items():
        assert packages[f"node_modules/{name}"]["version"] == version
    for path, entry in packages.items():
        if path:
            # The tarball is the entry's own package at its own version, not another package's.
            name = path.rsplit("node_modules/", 1)[1]
            assert entry["resolved"] == f"https://registry.npmjs.org/{name}/-/{name.split('/')[-1]}-{entry['version']}.tgz", path
            assert entry["integrity"].startswith("sha512-"), path
    # A lock file regenerated by hand resolves only releases past the cooldown.
    assert (CLIS_PACKAGE.parent / ".npmrc").read_text().splitlines()[-1] == "min-release-age=7"


def test_install_step_runs_npm_ci_and_the_action_takes_no_cli_version():
    # npm ci installs exactly the lock file and fails when it disagrees with package.json; npm install
    # would resolve the tree again. A version input would let a caller install around the lock.
    run = step(INSTALL)["run"]
    assert "npm ci --ignore-scripts" in run
    assert "npm install" not in ACTION.read_text() and "npx " not in ACTION.read_text()
    assert [s.get("name") for s in publish_steps() if "npm " in s.get("run", "")] == [INSTALL]
    assert not any("version" in name and name != "node-version" for name in action()["inputs"])


# --- Marketplace auth: Trusted Publishing only -----------------------------------------------------


def test_publishing_happens_in_the_callers_job_not_in_the_reusable_workflow():
    # The Marketplace matches the token's job_workflow_ref: a job inside the reusable workflow names this
    # repo's file, never the caller's release.yml, and the exchange 401s. So the reusable workflow has no
    # publish job, requests no id-token and takes no publish credential; it hands the caller its outputs.
    doc = workflow()
    assert set(doc["jobs"]) == {"release-please", "build"}
    for name, job in doc["jobs"].items():
        assert "id-token" not in job.get("permissions", {}), name
        assert "environment" not in job, name
    call = doc.get("on", doc.get(True))["workflow_call"]
    assert set(call["secrets"]) == {"RELEASE_PLEASE_APP_ID", "RELEASE_PLEASE_APP_PRIVATE_KEY", "SLACK_APPROVALS_WEBHOOK_URL"}
    assert call["outputs"] == {
        "release_created": {"description": call["outputs"]["release_created"]["description"], "value": "${{ jobs.release-please.outputs.release_created }}"},
        "tag_name": {"description": call["outputs"]["tag_name"]["description"], "value": "${{ jobs.release-please.outputs.tag_name }}"},
    }


def test_marketplace_is_published_with_oidc_only():
    assert "--pat" not in step(MARKETPLACE)["run"]
    assert "vsce publish --packagePath \"$VSIX\" --oidc" in step(MARKETPLACE)["run"]
    assert "VSCE_PAT" not in ACTION.read_text()
    assert "secrets." not in yaml.safe_dump(action())


def test_openvsx_is_published_with_trusted_publishing_only():
    # --trusted-publishing fails when no OIDC token is available, but a token from --pat or OVSX_PAT
    # takes precedence over it, so the step clears any OVSX_PAT the caller's job sets.
    assert "ovsx publish \"$VSIX\" --trusted-publishing" in step(OPENVSX)["run"]
    assert "--pat" not in step(OPENVSX)["run"]
    assert step(OPENVSX)["env"]["OVSX_PAT"] == ""
    assert not any("pat" in name for name in action()["inputs"])
    # ovsx added --trusted-publishing in 1.2.0.
    pinned = tuple(int(n) for n in cli_versions()["ovsx"].split("."))
    assert pinned >= (1, 2, 0)


def test_publish_action_never_writes_to_the_release():
    # Callers turn on immutable releases, so nothing may attach to the release after
    # it is published; the caller's publish job then needs only contents: read.
    assert "github-token" not in action()["inputs"]
    assert "gh release" not in ACTION.read_text()
    assert "GITHUB_TOKEN" not in ACTION.read_text()


def test_build_job_restores_and_saves_no_actions_cache_and_persists_no_credential():
    # The build runs repo and dependency code and its .vsix is what gets published:
    # a restored pnpm store would decide its contents, and a save after that code ran
    # would reach later runs. The token refuses both; no step asks for a cache.
    job = workflow()["jobs"]["build"]
    assert job["cache-mode"] == "none"
    checkouts = [s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@")]
    assert checkouts
    assert all(s["with"]["persist-credentials"] is False for s in checkouts)
    for s in job["steps"]:
        uses, with_ = s.get("uses", ""), s.get("with") or {}
        assert not uses.startswith("actions/cache"), uses
        assert not any(k == "cache" or k.startswith("cache-") or k.startswith("cache_") for k in with_), uses
    [node] = [s for s in job["steps"] if s.get("uses", "").startswith("actions/setup-node@")]
    assert node["with"]["package-manager-cache"] is False


def vsce_listing(*versions: str, publisher: str | None = PUBLISHER, name: str | None = NAME) -> str:
    listing = {"publisher": {"publisherName": publisher, "displayName": "UK AISI"}, "extensionName": name, "versions": [{"version": v, "flags": "validated"} for v in versions]}
    if publisher is None:
        del listing["publisher"]
    if name is None:
        del listing["extensionName"]
    return json.dumps(listing, indent="\t")


def ovsx_listing(latest: str, *others: str, namespace: str | None = PUBLISHER, name: str | None = NAME) -> str:
    listing = {"namespace": namespace, "name": name, "version": latest, "allVersions": {v: f"https://open-vsx.org/api/{PUBLISHER}/{NAME}/{v}" for v in (latest, *others)}}
    return json.dumps({k: v for k, v in listing.items() if v is not None}, indent=4)


@pytest.mark.parametrize(
    "vsce_show, published",
    [
        (vsce_listing("0.9.19", "0.9.18"), False),  # exact version present: skip
        (vsce_listing("0.9.190", "0.9.18"), True),  # a longer version sharing the prefix is not it
        (vsce_listing("0.9.1"), True),
        (vsce_listing(), True),
        ("undefined\n", True),  # what `vsce show --json` prints for an unknown extension
        ('{"versions": "0.9.19"}\n', True),  # not the documented shape
        ("", True),
        # a listing for anything but the verified identity never skips
        (vsce_listing("0.9.19", publisher="other-publisher"), True),
        (vsce_listing("0.9.19", name="other-extension"), True),
        (vsce_listing("0.9.19", publisher=None), True),
        (vsce_listing("0.9.19", name=None), True),
        (vsce_listing("0.9.19", publisher=PUBLISHER.upper()), True),
    ],
)
def test_marketplace_skip_check_compares_the_exact_identity_and_version_from_the_listing(tmp_path, vsce_show, published):
    run = run_publish_job(tmp_path, vsce_show=vsce_show)
    assert run.outcomes[MARKETPLACE] == "success"
    assert (["publish", "--packagePath", f"vsix/{FILENAME}", "--oidc"] in run.argv("vsce")) is published
    assert ("already on VS Code Marketplace" in run.logs[MARKETPLACE].stdout) is not published


@pytest.mark.parametrize(
    "ovsx_get, published",
    [
        (ovsx_listing("0.9.19", "0.9.18"), False),  # latest is the version: skip
        (ovsx_listing("0.9.20", "0.9.19"), False),  # an older published version: skip
        (ovsx_listing("0.9.190", "0.9.18"), True),
        (ovsx_listing("0.9.20", "0.9.190"), True),
        (None, True),  # `ovsx get` fails for an unknown extension
        ("not json\n", True),
        (ovsx_listing("0.9.19", namespace="other-publisher"), True),
        (ovsx_listing("0.9.19", name="other-extension"), True),
        (ovsx_listing("0.9.19", namespace=None), True),
        (ovsx_listing("0.9.19", name=None), True),
    ],
)
def test_openvsx_skip_check_compares_the_exact_identity_and_version_from_the_metadata(tmp_path, ovsx_get, published):
    run = run_publish_job(tmp_path, ovsx_get=ovsx_get)
    assert run.outcomes[OPENVSX] == "success"
    assert (["publish", f"vsix/{FILENAME}", "--trusted-publishing"] in run.argv("ovsx")) is published
    assert ("already on Open VSX" in run.logs[OPENVSX].stdout) is not published


# --- The cross-check against the real vsce --------------------------------------------------------

BOUND = {"vsix": f"vsix/{FILENAME}", "version": VERSION, "publisher": PUBLISHER, "name": NAME}


def pinned_vsce_version() -> str:
    return cli_versions()["@vscode/vsce"]


@pytest.fixture
def vsce_bin() -> Path:
    """The directory of the real `vsce` on PATH, when it is the version vscode-publish locks."""
    pinned = pinned_vsce_version()
    found = shutil.which("vsce")
    manifest = Path(os.path.realpath(found)).parent / "package.json" if found else None
    version = json.loads(manifest.read_text()).get("version") if manifest and manifest.exists() else None
    if version != pinned:
        reason = f"needs vsce {pinned} on PATH; found {found or 'none'} (version {version})"
        if os.environ.get("GITHUB_ACTIONS") == "true":
            pytest.fail(f"{reason}; tests.yml installs it")
        pytest.skip(reason)
    return Path(found).parent


def run_crosscheck(workspace: Path, vsce_bin: Path, outputs: dict[str, str]) -> subprocess.CompletedProcess:
    s = step(CROSSCHECK)
    env = {"PATH": f"{vsce_bin}:{os.environ['PATH']}", **{k: resolve(v, outputs) for k, v in s["env"].items()}}
    return run_bash(s["run"], cwd=workspace, env=env)


def test_tests_workflow_installs_the_clis_the_publish_job_locks():
    steps = yaml.safe_load((ROOT / ".github" / "workflows" / "tests.yml").read_text())["jobs"]["pytest"]["steps"]
    [install] = [s for s in steps if "npm" in s.get("run", "")]
    assert install["run"].splitlines()[0] == "npm ci --ignore-scripts --no-audit --no-fund --prefix vscode-publish"


@pytest.mark.parametrize("data", [DUAL_LOCATOR, DUAL_SENTINEL], ids=["zip64-locator-without-sentinels", "zip64-sentinels"])
def test_real_vsce_reads_the_other_extension_from_the_two_directory_layouts(tmp_path, vsce_bin, data):
    # The fixtures are the finding: vsce's reader takes the other directory. Were Verify VSIX to pass such
    # a package, the cross-check would still stop it.
    write_vsix(tmp_path / "vsix", data)
    result = run_crosscheck(tmp_path, vsce_bin, BOUND)
    assert result.returncode == 1
    assert '::error::VSIX rejected: vsce reads extension/package.json as ["ukaisi","other-extension","0.9.19"], but Verify VSIX read ["ukaisi","inspect-ai","0.9.19"]' in result.stdout


def test_extension_packaged_by_real_vsce_passes_verify_and_the_cross_check(tmp_path, vsce_bin):
    ext = tmp_path / "ext"
    (ext / "dist").mkdir(parents=True)
    manifest = json.loads(package_json())
    manifest.update(main="./dist/extension.js", activationEvents=["onStartupFinished"], license="MIT", repository={"type": "git", "url": "https://github.com/meridianlabs-ai/inspect_vscode"})
    (ext / "package.json").write_text(json.dumps(manifest, indent=2))
    (ext / "dist" / "extension.js").write_text("module.exports = {};\n")
    (ext / "README.md").write_text("# Inspect AI\n")
    (ext / "LICENSE").write_text("MIT\n")
    (tmp_path / "vsix").mkdir()
    env = {**os.environ, "PATH": f"{vsce_bin}:{os.environ['PATH']}"}
    packaged = subprocess.run(["vsce", "package", "--no-dependencies", "-o", str(tmp_path / "vsix" / FILENAME)], cwd=ext, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
    assert packaged.returncode == 0, packaged.stdout + packaged.stderr
    # vsce streams package.json from disk: bit 3 set, zeros in its local header, sizes in a data descriptor
    assert zipfile.ZipFile(tmp_path / "vsix" / FILENAME).getinfo("extension/package.json").flag_bits & 8
    output = tmp_path / "output"
    output.touch()
    verify = run_bash(step(VERIFY)["run"], cwd=tmp_path, env={**step(VERIFY)["env"], "EXTENSION_ID": EXTENSION_ID, "TAG": TAG, "GITHUB_OUTPUT": str(output)})
    assert verify.returncode == 0, verify.stdout
    assert read_outputs(output) == BOUND
    result = run_crosscheck(tmp_path, vsce_bin, BOUND)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"vsce reads vsix/{FILENAME} as {EXTENSION_ID} {VERSION}" in result.stdout


# --- publish-tag: rebuild and publish an existing release ------------------------------------------

EXISTING = "Existing release tag"
TAG_SHA = "a" * 40
HEAD_SHA = "b" * 40
BRANCH = "main"
APP = "meridian-release-bot[bot]"
REPO = "meridianlabs-ai/inspect_vscode"

FAKE_GH = f'''#!{sys.executable}
"""Stand-in for gh in the Existing release tag and Release commit steps. It serves the JSON of their API reads from
$FAKE_API (a JSON object keyed by path under repos/$GH_REPO/) and applies the step's --jq filter with
jq. A body {{"FAIL_AFTER": body}} prints body and then fails. On a path it doesn't hold it fails like gh: the error JSON on
stdout and a non-zero exit. Each call is logged to $FAKE_GH_LOG."""
import json, os, subprocess, sys

args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
repo = "repos/" + os.environ["GH_REPO"] + "/"
if args[:1] != ["api"] or not args[1].startswith(repo) or args[2:3] != ["--jq"] or len(args) != 4:
    sys.exit("unexpected gh call: " + " ".join(args))
body = json.loads(os.environ["FAKE_API"]).get(args[1][len(repo):])
if body is None:
    print(json.dumps({{"message": "Not Found", "status": "404"}}))
    sys.exit("gh: Not Found (HTTP 404)")
fail_after = isinstance(body, dict) and "FAIL_AFTER" in body
returncode = subprocess.run(["jq", "-r", args[3]], input=json.dumps(body["FAIL_AFTER"] if fail_after else body), text=True).returncode
sys.exit("gh: Bad Gateway (HTTP 502)" if fail_after else returncode)
'''


def release_please_step(name: str) -> dict:
    for s in workflow()["jobs"]["release-please"]["steps"]:
        if s.get("name") == name:
            return s
    raise KeyError(name)


@dataclass
class ExistingRun:
    result: subprocess.CompletedProcess
    outputs: dict[str, str]
    summary: str
    gh_calls: list[list[str]]


def release_pr(sha: str = TAG_SHA, branch: str = BRANCH, **fields) -> dict:
    """The merged Release Please PR whose merge commit a release tags, as commits/{sha}/pulls lists it."""
    return {
        "number": 250,
        "user": {"login": APP},
        "merged_at": "2026-11-18T20:00:00Z",
        "merge_commit_sha": sha,
        "base": {"ref": branch},
        "head": {"ref": f"release-please--branches--{branch}--components--inspect-ai", "repo": {"full_name": REPO}},
        **fields,
    }


def api(tag: str = TAG, *, release: dict | None = None, sha: str = TAG_SHA, protected: bool = True, head: str = HEAD_SHA, compare: str | None = "ahead", pulls: list | None = None, branch: str = BRANCH) -> dict:
    """The API answers for a publish-tag run; pass None (or override a field) to break one."""
    paths: dict = {
        f"releases/tags/{tag}": {"tag_name": tag, "draft": False, "immutable": True, "author": {"login": APP}, "target_commitish": sha, **(release or {})},
        f"commits/refs/tags/{tag}": {"sha": sha},
        f"branches/{branch}": {"name": branch, "protected": protected, "commit": {"sha": head}},
        f"commits/{sha}/pulls?per_page=100": [release_pr(sha, branch)] if pulls is None else pulls,
    }
    if compare is not None:
        paths[f"compare/{sha}...{head}"] = {"status": compare}
    return paths


RELEASE_CHECKS = ROOT / ".github" / "scripts" / "release-pr-provenance.sh"


def fetch_release_checks(cwd: Path) -> None:
    """Put the release PR checks where the Fetch release PR checks step checks them out."""
    dest = cwd / "_meridian_release_checks" / RELEASE_CHECKS.relative_to(ROOT)
    dest.parent.mkdir(parents=True)
    shutil.copy(RELEASE_CHECKS, dest)


def run_existing(tmp_path: Path, publish_tag: str, paths: dict | None = None, *, branch: str = BRANCH, release_created: str = "") -> ExistingRun:
    fetch_release_checks(tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(FAKE_GH)
    (bin_dir / "gh").chmod(0o755)
    output, summary, log = tmp_path / "output", tmp_path / "summary", tmp_path / "gh.log"
    for f in (output, summary, log):
        f.touch()
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "PUBLISH_TAG": publish_tag,
        "RELEASE_CREATED": release_created,
        "RELEASE_BRANCH": branch,
        "RELEASE_AUTHOR": APP,
        "GH_REPO": REPO,
        "GITHUB_OUTPUT": str(output),
        "GITHUB_STEP_SUMMARY": str(summary),
        "FAKE_GH_LOG": str(log),
        "FAKE_API": json.dumps(api(publish_tag) if paths is None else paths),
    }
    result = run_bash(release_please_step(EXISTING)["run"], cwd=tmp_path, env=env)
    return ExistingRun(result, read_outputs(output), summary.read_text(), [json.loads(line) for line in log.read_text().splitlines()])


def refused(run: ExistingRun, error: str) -> None:
    assert run.result.returncode == 1, run.result.stdout + run.result.stderr
    assert f"::error::{error}" in run.result.stdout
    assert run.outputs == {}
    assert run.summary == ""


def without(paths: dict, prefix: str) -> dict:
    return {k: v for k, v in paths.items() if not k.startswith(prefix)}


def test_existing_tag_step_runs_only_for_publish_tag_and_feeds_the_outputs():
    s = release_please_step(EXISTING)
    assert s["id"] == "existing"
    assert s["if"] == "${{ inputs.publish-tag != '' }}"
    assert s["env"]["PUBLISH_TAG"] == "${{ inputs.publish-tag }}"
    assert s["env"]["RELEASE_AUTHOR"] == "${{ steps.app-token.outputs.app-slug }}[bot]"
    outputs = workflow()["jobs"]["release-please"]["outputs"]
    assert outputs["release_created"] == "${{ steps.existing.outputs.release_created || (steps.created.outcome == 'success' && steps.created.outputs.release_created || '') }}"
    assert outputs["tag_name"] == "${{ steps.existing.outputs.tag_name || (steps.created.outcome == 'success' && steps.created.outputs.tag_name || '') }}"
    assert outputs["sha"] == "${{ steps.commit.outputs.sha }}"
    [checkout] = [s for s in workflow()["jobs"]["build"]["steps"] if s.get("uses", "").startswith("actions/checkout@")]
    assert checkout["with"]["ref"] == "${{ needs.release-please.outputs.sha }}"


def test_existing_tag_must_be_on_the_branch_release_please_manages():
    release = next(s for s in workflow()["jobs"]["release-please"]["steps"] if s.get("id") == "release")
    assert release["with"]["target-branch"] == "${{ steps.branch.outputs.name }}"
    assert release_please_step(EXISTING)["env"]["RELEASE_BRANCH"] == "${{ steps.branch.outputs.name }}"


# --- the release branch: the default branch only -----------------------------------------------------

GATE = "Release branch"


def gate_env(tmp_path: Path, ref: str, default_branch: str, paths: dict) -> dict:
    fetch_release_checks(tmp_path)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(FAKE_GH)
    (bin_dir / "gh").chmod(0o755)
    for name in ("output", "summary", "gh.log"):
        (tmp_path / name).touch()
    return {
        # A runner locale in which bash's [A-Za-z] ranges also match non-ASCII letters; the step's own LC_ALL wins.
        "LANG": "en_US.UTF-8",
        "LC_ALL": release_please_step(GATE)["env"].get("LC_ALL", "en_US.UTF-8"),
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        # github.ref: a branch name given here is a branch ref; a full ref (refs/tags/...) is used as it is.
        "RUN_REF": ref if ref.startswith("refs/") else f"refs/heads/{ref}",
        "DEFAULT_BRANCH": default_branch,
        "GH_REPO": REPO,
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        "FAKE_GH_LOG": str(tmp_path / "gh.log"),
        "FAKE_API": json.dumps(paths),
    }


def collect(tmp_path: Path, result: subprocess.CompletedProcess) -> ExistingRun:
    log = tmp_path / "gh.log"
    return ExistingRun(result, read_outputs(tmp_path / "output"), (tmp_path / "summary").read_text(), [json.loads(line) for line in log.read_text().splitlines()])


def run_gate(tmp_path: Path, ref: str, default_branch: str = BRANCH, protected: bool = True) -> ExistingRun:
    """Run the Release branch step. The gh stand-in reports `ref` as a branch (protected unless told otherwise) and logs any call."""
    env = gate_env(tmp_path, ref, default_branch, api(branch=ref, protected=protected))
    return collect(tmp_path, run_bash(release_please_step(GATE)["run"], cwd=tmp_path, env=env))


def run_publish_tag_job(tmp_path: Path, ref: str) -> ExistingRun:
    """Run the Release branch step, then, as the job would only if it passed, Existing release tag with its branch output."""
    env = gate_env(tmp_path, ref, BRANCH, api(branch=ref))
    result = run_bash(release_please_step(GATE)["run"], cwd=tmp_path, env=env)
    if result.returncode == 0:
        branch = read_outputs(tmp_path / "output")["name"]
        env = {**env, "PUBLISH_TAG": TAG, "RELEASE_CREATED": "", "RELEASE_BRANCH": branch, "RELEASE_AUTHOR": APP}
        result = run_bash(release_please_step(EXISTING)["run"], cwd=tmp_path, env=env)
    return collect(tmp_path, result)


def test_release_branch_is_checked_before_release_please_and_cannot_be_skipped():
    s = release_please_step(GATE)
    assert s["id"] == "branch"
    assert "if" not in s and "continue-on-error" not in s
    assert s["env"] == {
        "RUN_REF": "${{ github.ref }}",
        "DEFAULT_BRANCH": "${{ github.event.repository.default_branch }}",
        "LC_ALL": "C",
    }
    inputs = workflow()[True]["workflow_call"]["inputs"]
    assert "target-branch" not in inputs and "release-branches" not in inputs
    names = [s.get("id") or s.get("name") for s in workflow()["jobs"]["release-please"]["steps"]]
    assert names.index("app-token") == 0
    assert names.index("branch") == 1 < names.index("release") < names.index("existing")


def test_default_branch_is_accepted(tmp_path):
    # inspect_vscode releases from main, its default branch, and passes only publish-tag.
    run = run_gate(tmp_path, BRANCH)
    assert run.result.returncode == 0, run.result.stdout + run.result.stderr
    assert run.outputs == {"name": BRANCH}
    assert run.gh_calls == []


@pytest.mark.parametrize("protected", [True, False])
@pytest.mark.parametrize("ref", ["release-candidate", "hotfix/1.4.x", "mai", "main2"])
def test_another_branch_is_refused_protected_or_not(tmp_path, ref, protected):
    run = run_gate(tmp_path, ref, protected=protected)
    refused(run, "releases run only from the repository's default branch; this run's ref is another branch or a tag")
    assert run.gh_calls == []


def test_tag_named_like_the_default_branch_is_refused(tmp_path):
    # A manual run can start on a tag; its ref_name would equal the default branch's name.
    run = run_publish_tag_job(tmp_path, f"refs/tags/{BRANCH}")
    refused(run, "releases run only from the repository's default branch; this run's ref is another branch or a tag")
    assert run.gh_calls == []


def test_publish_tag_from_another_branch_is_refused_before_any_api_call_or_output(tmp_path):
    # The stand-in API would pass every publish-tag check for this branch: a protected branch and a release PR into it.
    run = run_publish_tag_job(tmp_path, "release-candidate")
    refused(run, "releases run only from the repository's default branch")
    assert run.gh_calls == []


def test_publish_tag_from_the_default_branch_reaches_the_existing_tag_checks(tmp_path):
    run = run_publish_tag_job(tmp_path, BRANCH)
    assert run.result.returncode == 0, run.result.stdout + run.result.stderr
    assert run.outputs == {"name": BRANCH, "release_created": "true", "tag_name": TAG, "sha": TAG_SHA}
    assert f"on `{BRANCH}`" in run.summary


def test_unknown_default_branch_is_refused(tmp_path):
    refused(run_gate(tmp_path, BRANCH, default_branch=""), "could not determine the repository's default branch")


@pytest.mark.parametrize("name", ["_main", "main½", "maín", "main#x"], ids=["leading-underscore", "non-ascii", "non-ascii-letter", "hash"])
def test_unsupported_default_branch_name_is_refused(tmp_path, name):
    # Run under en_US.UTF-8, where bash's ranges would match the non-ASCII letter but for the step's LC_ALL=C.
    refused(run_gate(tmp_path, name, default_branch=name), "the repository's default branch name is not supported: it must start with an ASCII letter or digit")


@pytest.mark.parametrize(
    "ref, default_branch",
    [("main\n::notice::injected", BRANCH), ("main\r::notice::injected", BRANCH), ("main\n::notice::injected",) * 2],
    ids=["ref-newline", "ref-carriage-return", "default-newline"],
)
def test_gate_errors_never_echo_an_invalid_name(tmp_path, ref, default_branch):
    # Runner stdout is parsed for workflow commands line by line, so an invalid value is never printed.
    run = run_gate(tmp_path, ref, default_branch=default_branch)
    assert run.result.returncode == 1
    assert run.outputs == {}
    assert "injected" not in run.result.stdout
    assert [line for line in re.split(r"[\r\n]", run.result.stdout) if "::" in line] == [run.result.stdout.strip()]


def test_branch_named_like_a_heredoc_delimiter_survives_the_output(tmp_path):
    run = run_gate(tmp_path, "EOF", default_branch="EOF")
    assert run.result.returncode == 0, run.result.stdout + run.result.stderr
    assert run.outputs == {"name": "EOF"}


@pytest.mark.parametrize("tag", [TAG, VERSION, f"inspect-ai-{TAG}"])
@pytest.mark.parametrize("compare", ["ahead", "identical"])
def test_existing_release_tag_on_the_branch_is_output_with_its_commit(tmp_path, tag, compare):
    run = run_existing(tmp_path, tag, api(tag, compare=compare))
    assert run.result.returncode == 0, run.result.stdout + run.result.stderr
    assert run.outputs == {"release_created": "true", "tag_name": tag, "sha": TAG_SHA}
    assert f"`{tag}` at `{TAG_SHA}`, on `{BRANCH}`" in run.summary


def test_hotfix_branch_with_a_slash_is_looked_up_by_its_full_name(tmp_path):
    run = run_existing(tmp_path, TAG, api(branch="hotfix/1.4.x"), branch="hotfix/1.4.x")
    assert run.result.returncode == 0, run.result.stdout + run.result.stderr


@pytest.mark.parametrize("tag", ["main", "v0.10", "v0.10.2;id", "v0.10.2\nsha=evil", "refs/tags/v0.10.2", "../v0.10.2", " v0.10.2", f"-R-{TAG}", f"--repo=x-{TAG}", f".hidden-{TAG}", f"_x-{TAG}", f"a/b-{TAG}"])
def test_publish_tag_that_is_not_a_release_tag_is_refused(tmp_path, tag):
    run = run_existing(tmp_path, tag)
    refused(run, "publish-tag must be a release tag")
    assert run.gh_calls == []


@pytest.mark.parametrize("branch", ["main#x", "main?x", "main%2Fx", "main`<!--", "-x", "../main", "x/../main", "x/../../../../cli/cli/branches/trunk", "a..b", "a b", ""])
def test_release_branch_that_is_not_a_plain_name_is_refused(tmp_path, branch):
    run = run_existing(tmp_path, TAG, branch=branch)
    refused(run, "the release branch must be a plain branch name")
    assert run.gh_calls == []


def test_tag_and_branch_reach_gh_only_inside_an_api_path(tmp_path):
    run = run_existing(tmp_path, TAG)
    assert run.result.returncode == 0, run.result.stdout + run.result.stderr
    assert [argv[1].split("/", 3)[3].split("/")[0] for argv in run.gh_calls] == ["commits", "releases", "branches", "compare", "commits"]
    for argv in run.gh_calls:
        assert argv[0] == "api" and argv[1].startswith(f"repos/{REPO}/") and argv[2] == "--jq"


def test_publish_tag_without_a_github_release_is_refused(tmp_path):
    refused(run_existing(tmp_path, TAG, without(api(), "releases/")), f"publish-tag '{TAG}' does not name a published GitHub release created by {APP} at {TAG_SHA}")


@pytest.mark.parametrize(
    "release",
    [{"draft": True}, {"tag_name": "v0.9.18"}, {"author": {"login": "someone"}}, {"author": {"login": "other-app[bot]"}}, {"target_commitish": "c" * 40}, {"target_commitish": "main"}],
    ids=["draft", "other-tag", "by-hand", "other-app", "tag-moved", "branch-target"],
)
def test_publish_tag_whose_release_is_not_the_apps_release_of_this_commit_is_refused(tmp_path, release):
    refused(run_existing(tmp_path, TAG, api(release=release)), f"publish-tag '{TAG}' does not name a published GitHub release created by {APP} at {TAG_SHA}")


@pytest.mark.parametrize("compare", ["behind", "diverged", None])
def test_publish_tag_on_a_commit_off_the_release_branch_is_refused(tmp_path, compare):
    refused(run_existing(tmp_path, TAG, api(compare=compare)), f"publish-tag '{TAG}' points at {TAG_SHA}, which is not on {BRANCH}")


def test_publish_tag_is_refused_when_this_run_created_a_release(tmp_path):
    refused(run_existing(tmp_path, TAG, release_created="true"), "this run created a release")


@pytest.mark.parametrize("sha", [None, "not-a-sha", "A" * 40, "a" * 39])
def test_publish_tag_that_does_not_resolve_to_a_commit_is_refused(tmp_path, sha):
    paths = without(api(), "commits/") if sha is None else api(sha=sha)
    refused(run_existing(tmp_path, TAG, paths), "could not resolve publish-tag")


@pytest.mark.parametrize("immutable", [False, None])
def test_publish_tag_whose_release_is_not_immutable_is_refused(tmp_path, immutable):
    # A mutable release's tag and target_commitish can be edited by anyone with
    # write access at any time; an immutable one is fixed once published.
    run = run_existing(tmp_path, TAG, api(release={"immutable": immutable}))
    refused(run, f"publish-tag '{TAG}' names a mutable release; turn on immutable releases for this repository, then publish the release again (set it to draft and publish it)")


@pytest.mark.parametrize("hotfix", [False, True], ids=["main", "hotfix"])
@pytest.mark.parametrize("suffix", ["", "--components--inspect-ai", "--groups--extension"], ids=["plain", "component", "group"])
def test_publish_tag_must_tag_the_merge_commit_of_a_release_please_pr(tmp_path, hotfix, suffix):
    branch = "hotfix/1.4.x" if hotfix else BRANCH
    pr = release_pr(branch=branch, head={"ref": f"release-please--branches--{branch}{suffix}", "repo": {"full_name": REPO}})
    run = run_existing(tmp_path, TAG, api(branch=branch, pulls=[pr]), branch=branch)
    assert run.result.returncode == 0, run.result.stdout + run.result.stderr
    assert "merged in #250" in run.summary


@pytest.mark.parametrize(
    "pulls",
    [
        [],
        [release_pr(merged_at=None)],
        [release_pr(merge_commit_sha="c" * 40)],
        [release_pr(base={"ref": "other"})],
        [release_pr(head={"ref": "feature/x", "repo": {"full_name": REPO}})],
        [release_pr(head={"ref": "release-please--branches--mainx", "repo": {"full_name": REPO}})],
        [release_pr(head={"ref": "release-please--branches--other", "repo": {"full_name": REPO}})],
        [release_pr(head={"ref": f"release-please--branches--{BRANCH}", "repo": {"full_name": "someone/fork"}})],
        [release_pr(head={"ref": f"release-please--branches--{BRANCH}", "repo": None})],
        [release_pr(user={"login": "someone"})],
        [release_pr(user={"login": "other-app[bot]"})],
        [release_pr(head={"ref": f"release-please--branches--{BRANCH}--other--x", "repo": {"full_name": REPO}})],
    ],
    ids=["no-pr", "unmerged", "other-merge-commit", "other-base", "feature-branch", "prefix-only", "other-branch", "fork", "deleted-fork", "opened-by-a-person", "opened-by-another-app", "other-suffix"],
)
def test_publish_tag_not_on_a_release_please_merge_commit_is_refused(tmp_path, pulls):
    # A commit inside a merged PR's history, or any reviewed commit that wasn't a
    # release, is on the branch but was never what Release Please released.
    refused(run_existing(tmp_path, TAG, api(pulls=pulls)), f"publish-tag '{TAG}' points at {TAG_SHA}, which is not the merge commit of a Release Please PR into {BRANCH}")


def test_publish_tag_accepts_the_release_pr_among_others_for_the_commit(tmp_path):
    other = release_pr(number=12, head={"ref": "feature/x", "repo": {"full_name": REPO}})
    run = run_existing(tmp_path, TAG, api(pulls=[other, release_pr()]))
    assert run.result.returncode == 0, run.result.stdout + run.result.stderr


@pytest.mark.parametrize("fails_after_printing", [False, True], ids=["nothing-printed", "release-pr-printed"])
def test_a_failed_pull_request_lookup_is_refused(tmp_path, fails_after_printing):
    paths = {k: v for k, v in api().items() if "/pulls" not in k}
    if fails_after_printing:
        paths[f"commits/{TAG_SHA}/pulls?per_page=100"] = {"FAIL_AFTER": [release_pr()]}
    refused(run_existing(tmp_path, TAG, paths), f"publish-tag '{TAG}' points at {TAG_SHA}, which is not the merge commit of a Release Please PR into {BRANCH}")


@pytest.mark.parametrize("paths", [api(protected=False), without(api(), "branches/"), api(head="not-a-sha")], ids=["unprotected", "missing", "bad-head"])
def test_release_branch_that_is_not_a_protected_branch_is_refused(tmp_path, paths):
    refused(run_existing(tmp_path, TAG, paths), f"the release branch '{BRANCH}' must be a protected branch")


# --- the commit the build checks out ---------------------------------------------------------------

COMMIT = "Release commit"
RELEASE_SHA = "c" * 40


def run_release_commit(tmp_path: Path, sha: str, tag: str = TAG, paths: dict | None = None) -> ExistingRun:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(FAKE_GH)
    (bin_dir / "gh").chmod(0o755)
    output, log = tmp_path / "output", tmp_path / "gh.log"
    for f in (output, log):
        f.touch()
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "SHA": sha,
        "TAG": tag,
        "GH_REPO": REPO,
        "GITHUB_OUTPUT": str(output),
        "FAKE_GH_LOG": str(log),
        "RUN_SHA": HEAD_SHA,
        "FAKE_API": json.dumps({f"commits/refs/tags/{tag}": {"sha": sha}, f"compare/{sha}...{HEAD_SHA}": {"status": "ahead"}} if paths is None else paths),
    }
    result = run_bash(release_please_step(COMMIT)["run"], cwd=tmp_path, env=env)
    return ExistingRun(result, read_outputs(output), "", [json.loads(line) for line in log.read_text().splitlines()])


def test_build_checks_out_the_commit_release_please_tagged_not_the_triggering_commit():
    # A push that carries the release PR's merge and later commits, or a dispatch from a branch that
    # moved on, runs at a later commit than the one Release Please tagged. Building github.sha would
    # publish code the tag doesn't contain under the tag's version.
    steps = workflow()["jobs"]["release-please"]["steps"]
    names = [s.get("name") for s in steps]
    s = release_please_step(COMMIT)
    assert s["id"] == "commit"
    assert s["if"] == "${{ steps.release.outputs.release_created == 'true' || steps.existing.outputs.release_created == 'true' }}"
    assert s["env"] == {
        "SHA": "${{ steps.existing.outputs.sha || steps.created.outputs.sha }}",
        "TAG": "${{ steps.existing.outputs.tag_name || steps.created.outputs.tag_name }}",
        "GH_TOKEN": "${{ github.token }}",
        "GH_REPO": "${{ github.repository }}",
        "RUN_SHA": "${{ github.sha }}",
    }
    # With an empty sha output the build's checkout would fall back to the triggering commit.
    assert "continue-on-error" not in s
    assert names.index(EXISTING) < names.index(COMMIT) < names.index(NOTIFY)
    job = workflow()["jobs"]["release-please"]
    assert job["outputs"]["sha"] == "${{ steps.commit.outputs.sha }}"
    assert release_please_step(NOTIFY)["env"]["SHA"] == "${{ steps.commit.outputs.sha }}"
    # github.sha is only the bound the commit must sit under, never the commit itself.
    assert [k for st in job["steps"] for k, v in st.get("env", {}).items() if "github.sha" in str(v)] == ["RUN_SHA"]


def test_build_refuses_to_check_out_without_a_release_commit():
    # An empty ref makes actions/checkout fetch the triggering commit.
    steps = workflow()["jobs"]["build"]["steps"]
    guard, checkout = steps[0], steps[1]
    assert guard["env"]["SHA"] == "${{ needs.release-please.outputs.sha }}"
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["ref"] == "${{ needs.release-please.outputs.sha }}"


@pytest.mark.parametrize("sha", ["", "main", "c" * 39])
def test_build_guard_fails_without_a_full_commit_sha(tmp_path, sha):
    result = run_bash(workflow()["jobs"]["build"]["steps"][0]["run"], cwd=tmp_path, env={"SHA": sha})
    assert result.returncode == 1
    assert "::error::no release commit to build" in result.stdout


def test_build_guard_passes_a_full_commit_sha(tmp_path):
    result = run_bash(workflow()["jobs"]["build"]["steps"][0]["run"], cwd=tmp_path, env={"SHA": RELEASE_SHA})
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("tag", [TAG, VERSION, f"inspect-ai-{TAG}"])
@pytest.mark.parametrize("sha", [TAG_SHA, RELEASE_SHA])
def test_release_commit_outputs_the_tags_commit(tmp_path, sha, tag):
    run = run_release_commit(tmp_path, sha, tag)
    assert run.result.returncode == 0, run.result.stdout + run.result.stderr
    assert run.outputs == {"sha": sha}
    assert run.gh_calls == [["api", f"repos/{REPO}/commits/refs/tags/{tag}", "--jq", ".sha"], ["api", f"repos/{REPO}/compare/{sha}...{HEAD_SHA}", "--jq", ".status"]]


@pytest.mark.parametrize("sha", ["", "main", "A" * 40, "c" * 39, f"{RELEASE_SHA}\nsha=evil"])
def test_release_commit_fails_without_a_full_commit_sha(tmp_path, sha):
    run = run_release_commit(tmp_path, sha, paths={})
    refused(run, "could not determine the commit this release tagged")
    assert run.gh_calls == []


@pytest.mark.parametrize("tag", ["", "main", "v0.10", f"-R-{TAG}", f"a/b-{TAG}", f"{TAG}\nsha=evil"])
def test_release_commit_fails_on_a_tag_that_is_not_a_release_tag(tmp_path, tag):
    run = run_release_commit(tmp_path, RELEASE_SHA, tag, paths={})
    refused(run, "the release tag must be a release tag")
    assert run.gh_calls == []


def test_release_commit_fails_when_the_tag_points_elsewhere(tmp_path):
    # GitHub keeps a tag that already exists when a release is created for it, while Release Please
    # still reports the release's target_commitish, so the two can differ.
    run = run_release_commit(tmp_path, RELEASE_SHA, paths={f"commits/refs/tags/{TAG}": {"sha": TAG_SHA}, f"compare/{RELEASE_SHA}...{HEAD_SHA}": {"status": "ahead"}})
    refused(run, f"release tag '{TAG}' points at {TAG_SHA}, not {RELEASE_SHA}")


@pytest.mark.parametrize("compare", ["identical", "ahead"])
def test_release_commit_in_the_runs_history_passes(tmp_path, compare):
    run = run_release_commit(tmp_path, RELEASE_SHA, paths={f"commits/refs/tags/{TAG}": {"sha": RELEASE_SHA}, f"compare/{RELEASE_SHA}...{HEAD_SHA}": {"status": compare}})
    assert run.result.returncode == 0, run.result.stdout + run.result.stderr
    assert run.outputs == {"sha": RELEASE_SHA}


@pytest.mark.parametrize("compare", ["behind", "diverged", None])
def test_release_commit_outside_the_runs_history_is_refused(tmp_path, compare):
    # A commit outside the run's history is not on the branch the publish environment's rule checks.
    paths: dict = {f"commits/refs/tags/{TAG}": {"sha": RELEASE_SHA}}
    if compare is not None:
        paths[f"compare/{RELEASE_SHA}...{HEAD_SHA}"] = {"status": compare}
    refused(run_release_commit(tmp_path, RELEASE_SHA, paths=paths), f"release commit {RELEASE_SHA} is not in this run's history ({HEAD_SHA})")


def test_release_commit_fails_when_the_tag_does_not_resolve(tmp_path):
    refused(run_release_commit(tmp_path, RELEASE_SHA, paths={}), f"could not resolve release tag '{TAG}' to a commit")


# --- the approval ping -----------------------------------------------------------------------------

FAKE_CURL = f'''#!{sys.executable}
"""Stand-in for curl: records the --data payload in $FAKE_CURL_LOG."""
import os, sys

args = sys.argv[1:]
with open(os.environ["FAKE_CURL_LOG"], "w") as log:
    log.write(args[args.index("--data") + 1])
'''

NOTIFY = "Notify Slack — release awaiting publish approval"


def test_approval_ping_runs_for_publish_tag_and_never_blocks_the_release():
    for name in ("Fetch Slack ID map", NOTIFY):
        s = release_please_step(name)
        assert s["if"] == "${{ steps.release.outputs.release_created == 'true' || steps.existing.outputs.release_created == 'true' }}"
        assert s["continue-on-error"] is True
    env = release_please_step(NOTIFY)["env"]
    assert env["TAG"] == "${{ steps.existing.outputs.tag_name || steps.created.outputs.tag_name }}"
    assert env["SHA"] == "${{ steps.commit.outputs.sha }}"
    assert env["BRANCH"] == "${{ steps.branch.outputs.name }}"
    assert "--max-time" in release_please_step(NOTIFY)["run"]


def test_approval_ping_names_the_tag_commit_and_branch(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "curl").write_text(FAKE_CURL)
    (bin_dir / "curl").chmod(0o755)
    log = tmp_path / "curl.log"
    env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_CURL_LOG": str(log), "SLACK_APPROVALS_WEBHOOK_URL": "https://hooks.example/x", "APPROVERS": "", "REPO": REPO, "TAG": TAG, "SHA": TAG_SHA, "BRANCH": "hotfix/1.4.x", "ACTIONS_URL": "https://github.com/run"}
    result = run_bash(release_please_step(NOTIFY)["run"], cwd=tmp_path, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    text = json.loads(log.read_text())["text"]
    assert f"*{REPO}* {TAG} release (commit {TAG_SHA[:12]} on `hotfix/1.4.x`)" in text
    assert "*awaiting approval*" in text
