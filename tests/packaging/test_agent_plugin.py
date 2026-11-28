"""Portable coding-agent plugin packaging contracts."""

from __future__ import annotations

import json
import re
from pathlib import Path

from jsonschema import Draft202012Validator

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
PLUGIN_ROOT = REPOSITORY_ROOT / "plugins/dutchmate"
MARKETPLACE_PATH = REPOSITORY_ROOT / ".agents/plugins/marketplace.json"
SCHEMA_ROOT = Path(__file__).with_name("schemas")
REPOSITORY_URL = "https://github.com/leonahi/DUTchMate"


def test_portable_plugin_manifest_and_stdio_mcp_registration() -> None:
    plugin = _json(PLUGIN_ROOT / "plugin.json")
    mcp = _json(PLUGIN_ROOT / "mcp.json")

    Draft202012Validator(_json(SCHEMA_ROOT / "plugin.schema.json")).validate(plugin)
    Draft202012Validator(_json(SCHEMA_ROOT / "mcp.schema.json")).validate(mcp)

    assert plugin["name"] == PLUGIN_ROOT.name
    assert re.fullmatch(r"(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}", str(plugin["version"]))
    assert mcp["mcpServers"] == {
        "dutchmate": {"type": "stdio", "command": "dutchmate", "args": ["mcp"]}
    }


def test_plugin_metadata_links_to_onboarding_in_the_source_repository() -> None:
    plugin = _json(PLUGIN_ROOT / "plugin.json")
    assert plugin.get("repository") == REPOSITORY_URL
    assert plugin.get("author") == {"name": "Nahit Pawar", "url": "https://github.com/leonahi"}
    keywords = plugin.get("keywords")
    assert isinstance(keywords, list) and "dutchmate" in keywords
    homepage = plugin.get("homepage")
    source_prefix = f"{REPOSITORY_URL}/blob/main/"
    assert isinstance(homepage, str) and homepage.startswith(source_prefix)
    assert (REPOSITORY_ROOT / homepage.removeprefix(source_prefix)).is_file()


def test_exported_plugin_carries_its_license_and_links_to_host_setup() -> None:
    readme = (PLUGIN_ROOT / "README.md").read_text(encoding="utf-8")

    assert f"({REPOSITORY_URL}#1-install-dutchmate)" in readme
    homepage = _json(PLUGIN_ROOT / "plugin.json")["homepage"]
    assert f"({homepage})" in readme
    assert (PLUGIN_ROOT / "LICENSE").read_bytes() == (REPOSITORY_ROOT / "LICENSE").read_bytes()


def test_repo_marketplace_exposes_the_portable_plugin() -> None:
    marketplace = _json(MARKETPLACE_PATH)
    assert marketplace["name"] == "dutchmate-local"
    entries = marketplace["plugins"]
    assert isinstance(entries, list)
    entry, = [entry for entry in entries if entry["name"] == "dutchmate"]
    assert entry["policy"] == {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}
    assert entry["category"].strip()
    assert entry["source"]["source"] == "local"
    source_path = entry["source"]["path"]
    assert source_path.startswith("./")
    plugin_root = (REPOSITORY_ROOT / source_path).resolve(strict=True)
    assert plugin_root == PLUGIN_ROOT
    assert _json(plugin_root / "plugin.json")["name"] == entry["name"]


def test_plugin_skills_have_valid_frontmatter() -> None:
    skill_paths = sorted((PLUGIN_ROOT / "skills").glob("*/SKILL.md"))

    assert [path.parent.name for path in skill_paths] == [
        "investigate-debug-session",
        "operate-dutchmate",
    ]
    for path in skill_paths:
        frontmatter = _frontmatter(path)
        assert frontmatter["name"] == path.parent.name
        assert frontmatter["description"].strip()


def _json(path: Path) -> dict[str, object]:
    assert path.is_file(), f"missing plugin file: {path.relative_to(REPOSITORY_ROOT)}"
    parsed = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(parsed, dict)
    return parsed


def _frontmatter(path: Path) -> dict[str, str]:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    header, separator, _ = text[4:].partition("\n---\n")
    assert separator
    fields = dict(line.split(":", maxsplit=1) for line in header.splitlines())
    return {key.strip(): value.strip() for key, value in fields.items()}
