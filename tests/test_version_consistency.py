"""The tag, the package and the registry record must name one version.

`publish.yml` already compares the three, but it does so in the `mcp-registry`
job — which runs after PyPI has the wheel. A mismatch caught there leaves the
package published and the registry a version behind, which is the exact split
the registry job was added to close.

At 1.2.3 the repo had that mismatch: `pyproject.toml` said 1.2.3 and
`server.json` still said 1.2.2. Here it is a red test on the pull request
instead, and `publish.yml` runs the same suite before it builds anything, so a
tag with a stale `server.json` stops before it reaches PyPI.
"""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _pyproject_version() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    assert match, "pyproject.toml has no top-level version"
    return match.group(1)


def _server_json_version() -> str:
    return json.loads((ROOT / "server.json").read_text(encoding="utf-8"))["version"]


def test_the_package_and_the_registry_record_agree():
    assert _server_json_version() == _pyproject_version()


def test_the_version_is_a_release_number():
    """`mcp-publisher` and PyPI both reject what they cannot order."""
    assert re.fullmatch(r"\d+\.\d+\.\d+", _pyproject_version())


def test_the_changelog_has_an_entry_for_this_version():
    """A version that ships without a line saying what changed is one nobody
    can tell apart from the one before it."""
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"\n## {_pyproject_version()}\n" in changelog


def test_no_changelog_entry_says_it_is_not_tagged():
    """The entry ships inside the tag, so the sentence is false once anyone can
    read it. 1.3.3 was released on 2026-12-14 and kept saying "Not tagged yet"."""
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    claims = re.findall(r"[^\n]*\b(?:not|un)[ -]?tagged\b[^\n]*", changelog, re.I)
    assert claims == []


# The registry caps a few fields and says so only at publish time. v1.2.3
# reached PyPI and then failed `mcp-publisher validate` with
# "expected length <= 100" on a 214-character description, which left the wheel
# published and the registry five versions behind. The limits are cheap to
# assert here.
REGISTRY_MAX = {"description": 100, "title": 100, "name": 200}


def test_the_registry_field_limits_are_respected():
    record = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    too_long = {
        field: len(record[field])
        for field, cap in REGISTRY_MAX.items()
        if field in record and len(record[field]) > cap
    }
    assert not too_long, f"over the registry cap: {too_long} (caps {REGISTRY_MAX})"


# The 2025-12-11 server schema defines `icons` as an array of `Icon`, where only
# `src` is required: an HTTPS URI of at most 255 characters. `mimeType`, if set,
# must come from a fixed enum - `image/x-icon` is not in it, so a `.ico` favicon
# builds a record the schema does not cover. Checked here so the registry does
# not have to reject it after PyPI already has the wheel.
ICON_MIME_TYPES = {"image/png", "image/jpeg", "image/jpg", "image/svg+xml", "image/webp"}


def test_the_icons_follow_the_registry_schema():
    record = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    icons = record.get("icons")
    assert isinstance(icons, list) and icons, "server.json has no icons"
    for icon in icons:
        assert set(icon) <= {"src", "mimeType", "sizes", "theme"}, icon
        src = icon["src"]
        assert src.startswith("https://") and len(src) <= 255, src
        if "mimeType" in icon:
            assert icon["mimeType"] in ICON_MIME_TYPES, icon["mimeType"]
        for size in icon.get("sizes", []):
            assert re.fullmatch(r"\d+x\d+|any", size), size
        if "theme" in icon:
            assert icon["theme"] in {"light", "dark"}, icon["theme"]
