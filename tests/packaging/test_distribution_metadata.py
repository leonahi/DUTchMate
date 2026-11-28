"""Distribution metadata contracts for one synchronized DUTchMate release."""

from __future__ import annotations

import json
import runpy
import zipfile
from email.message import Message
from importlib import metadata
from pathlib import Path

import pytest

from dutchmate_core import __version__
from dutchmate_mcp_server.server import SERVER_VERSION, create_server

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 compatibility.
    import tomli as tomllib

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
HOST_VERSION_AUTHORITY = REPOSITORY_ROOT / "pyproject.toml"
MIT_LICENSE = REPOSITORY_ROOT / "LICENSE"
EXPECTED_AUTHOR = [{"name": "Nahit Pawar"}]
EXPECTED_URLS = {
    "Documentation": "https://github.com/leonahi/DUTchMate/tree/main/docs",
    "Repository": "https://github.com/leonahi/DUTchMate",
    "Issues": "https://github.com/leonahi/DUTchMate/issues",
    "Changelog": "https://github.com/leonahi/DUTchMate/releases",
}
DISTRIBUTIONS = {
    "dutchmate": REPOSITORY_ROOT / "packages/dutchmate/pyproject.toml",
    "dutchmate-core": REPOSITORY_ROOT / "core/pyproject.toml",
    "dutchmate-cli": REPOSITORY_ROOT / "apps/cli/pyproject.toml",
    "dutchmate-service": REPOSITORY_ROOT / "apps/service/pyproject.toml",
    "dutchmate-mcp-server": REPOSITORY_ROOT / "apps/mcp_server/pyproject.toml",
    "dutchmate-debug-agent": REPOSITORY_ROOT / "apps/debug_agent/pyproject.toml",
}
EXPECTED_SCRIPTS = {
    "dutchmate": {
        "dutchmate": "dutchmate.entrypoints:app",
        "dm": "dutchmate.entrypoints:app",
        "dutchmate-service": "dutchmate_service.main:main",
        "dutchmate-mcp": "dutchmate_mcp_server.main:main",
    },
    "dutchmate-core": {},
    "dutchmate-cli": {},
    "dutchmate-service": {},
    "dutchmate-mcp-server": {},
    "dutchmate-debug-agent": {
        "dutchmate-debug": "dutchmate_debug_agent.cli:main",
    },
}
EXPECTED_FIRST_PARTY_DEPENDENCIES = {
    "dutchmate": {
        "dutchmate-cli",
        "dutchmate-service",
        "dutchmate-mcp-server",
    },
    "dutchmate-core": set(),
    "dutchmate-cli": {"dutchmate-core"},
    "dutchmate-service": {"dutchmate-core"},
    "dutchmate-mcp-server": {"dutchmate-core"},
    "dutchmate-debug-agent": {"dutchmate-core"},
}


def test_all_host_distributions_use_the_workspace_version() -> None:
    host_version = _project(HOST_VERSION_AUTHORITY)["version"]

    versions = {name: _project(path)["version"] for name, path in DISTRIBUTIONS.items()}

    assert versions == dict.fromkeys(DISTRIBUTIONS, host_version)


def test_runtime_version_identifiers_match_the_workspace_version() -> None:
    host_version = _project(HOST_VERSION_AUTHORITY)["version"]

    assert __version__ == host_version
    assert host_version == SERVER_VERSION


def test_first_party_dependencies_use_exact_host_version_constraints() -> None:
    host_version = _project(HOST_VERSION_AUTHORITY)["version"]

    for distribution, expected_names in EXPECTED_FIRST_PARTY_DEPENDENCIES.items():
        project = _project(DISTRIBUTIONS[distribution])
        dependencies = {
            dependency.split("==", maxsplit=1)[0]: dependency
            for dependency in project.get("dependencies", [])
            if dependency.startswith("dutchmate-")
        }
        assert dependencies == {
            name: f"{name}=={host_version}" for name in expected_names
        }

    aggregator = _project(DISTRIBUTIONS["dutchmate"])
    assert "optional-dependencies" not in aggregator


def test_console_scripts_have_one_authoritative_owner() -> None:
    owners: dict[str, str] = {}

    for distribution, path in DISTRIBUTIONS.items():
        scripts = _project(path).get("scripts", {})
        assert scripts == EXPECTED_SCRIPTS[distribution]
        for executable in scripts:
            assert executable not in owners, (
                f"{executable!r} is owned by both {owners[executable]!r} "
                f"and {distribution!r}"
            )
            owners[executable] = distribution


def test_mcp_registry_manifest_uses_the_matching_public_stdio_package() -> None:
    manifest_path = REPOSITORY_ROOT / "server.json"
    assert manifest_path.is_file(), "missing MCP Registry manifest"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    public = _project(DISTRIBUTIONS["dutchmate"])

    assert manifest["$schema"] == (
        "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
    )
    assert manifest["name"] == "io.github.leonahi/dutchmate"
    assert manifest["version"] == public["version"] == _project(HOST_VERSION_AUTHORITY)["version"]
    assert manifest["repository"] == {"url": EXPECTED_URLS["Repository"], "source": "github"}
    assert manifest["websiteUrl"] == f"{EXPECTED_URLS['Repository']}/blob/main/docs/mcp_setup.md"
    assert not manifest.get("remotes")
    assert manifest["packages"] == [
        {
            "registryType": "pypi",
            "registryBaseUrl": "https://pypi.org",
            "identifier": public["name"],
            "version": public["version"],
            "runtimeHint": "uvx",
            "transport": {"type": "stdio"},
            "packageArguments": [{"type": "positional", "value": "mcp"}],
        }
    ]


async def test_installed_smoke_expects_the_current_public_catalog() -> None:
    smoke = runpy.run_path(str(REPOSITORY_ROOT / "scripts/ci/smoke_installed_distribution.py"))
    assert smoke["EXPECTED_TOOLS"] == [tool.name for tool in await create_server().list_tools()]


@pytest.mark.parametrize("version", ["0.1.0", "0.2.0"])
def test_installed_smoke_accepts_a_core_pin_matching_the_wheel_version(
    tmp_path: Path, version: str
) -> None:
    smoke = runpy.run_path(str(REPOSITORY_ROOT / "scripts/ci/smoke_installed_distribution.py"))
    wheel = _mcp_wheel(tmp_path, version=version, core_version=version)

    assert smoke["_wheels_by_distribution"](tmp_path, {"dutchmate-mcp-server"}) == {
        "dutchmate-mcp-server": wheel
    }


def test_installed_smoke_rejects_a_stale_core_pin(tmp_path: Path) -> None:
    smoke = runpy.run_path(str(REPOSITORY_ROOT / "scripts/ci/smoke_installed_distribution.py"))
    _mcp_wheel(tmp_path, version="0.2.0", core_version="0.1.0")

    with pytest.raises(AssertionError):
        smoke["_wheels_by_distribution"](tmp_path, {"dutchmate-mcp-server"})


@pytest.mark.parametrize(
    ("distribution", "content_type", "description", "error"),
    [
        ("dutchmate-mcp-server", None, "Missing format.", "Markdown PyPI description"),
        ("dutchmate-mcp-server", "text/markdown", "\n", "Markdown PyPI description"),
        ("dutchmate", "text/markdown", "Missing marker.", "MCP Registry ownership marker"),
        (
            "dutchmate",
            "text/markdown",
            "DUTchMate documentation.\n<!-- mcp-name: io.github.other/dutchmate -->",
            "MCP Registry ownership marker",
        ),
    ],
)
def test_release_smoke_rejects_invalid_public_metadata(
    distribution: str, content_type: str | None, description: str, error: str
) -> None:
    smoke = runpy.run_path(str(REPOSITORY_ROOT / "scripts/ci/smoke_installed_distribution.py"))
    metadata = Message()
    metadata["Name"] = distribution
    metadata["License-Expression"] = "MIT"
    metadata["License-File"] = "LICENSE"
    metadata["Author"] = "Nahit Pawar"
    metadata["Requires-Python"] = ">=3.10"
    if content_type is not None:
        metadata["Description-Content-Type"] = content_type
    metadata["Keywords"] = "mcp"
    metadata["Classifier"] = "Intended Audience :: Developers"
    for url in EXPECTED_URLS.items():
        metadata["Project-URL"] = ", ".join(url)
    metadata.set_payload(description)

    with pytest.raises(AssertionError, match=error):
        smoke["_assert_release_metadata"](metadata, "test artifact")


def test_installed_metadata_exposes_mcp_entrypoints_and_runtime_dependencies() -> None:
    installed = metadata.distribution("dutchmate")
    scripts = {ep.name: ep.value for ep in installed.entry_points if ep.group == "console_scripts"}
    assert scripts == EXPECTED_SCRIPTS["dutchmate"]
    dependencies = metadata.distribution("dutchmate-mcp-server").requires
    assert "mcp>=2.0,<3" in dependencies
    assert "httpx>=0.27" in dependencies
    host_version = _project(HOST_VERSION_AUTHORITY)["version"]
    assert f"dutchmate-core=={host_version}" in dependencies
    assert metadata.version("mcp").split(".", 1)[0] == "2"


def test_all_host_distributions_publish_mit_license_and_owner_metadata() -> None:
    canonical_license = MIT_LICENSE.read_text(encoding="utf-8")

    for path in DISTRIBUTIONS.values():
        project = _project(path)
        assert project["license"] == "MIT"
        assert project["license-files"] == ["LICENSE"]
        assert project["authors"] == EXPECTED_AUTHOR
        assert project["urls"] == EXPECTED_URLS
        assert (path.parent / "LICENSE").read_text(encoding="utf-8") == canonical_license


def test_workspace_root_remains_unlicensed_as_one_distribution() -> None:
    project = _project(HOST_VERSION_AUTHORITY)

    assert "license" not in project
    assert "license-files" not in project


def test_repository_license_policy_preserves_hardware_and_third_party_exceptions() -> None:
    policy = (REPOSITORY_ROOT / "LICENSE.md").read_text(encoding="utf-8")

    assert "[MIT](LICENSE)" in policy
    assert "CERN-OHL-P-2.0" in policy
    assert "hardware/pcb/debug-helper/legacy-eagle/" in policy
    assert "hardware/pcb/debug-helper/rev-a/" in policy
    assert "not covered" in policy.lower()
    assert "KiCad" in policy
    assert "THIRD_PARTY_NOTICES.md" in policy


def test_repository_requires_future_dco_sign_off() -> None:
    dco = (REPOSITORY_ROOT / "DCO").read_text(encoding="utf-8")
    contributing = (REPOSITORY_ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    pull_request_template = (
        REPOSITORY_ROOT / ".github/pull_request_template.md"
    ).read_text(encoding="utf-8")

    assert "Developer's Certificate of Origin 1.1" in dco
    assert "git commit -s" in contributing
    assert "Signed-off-by:" in contributing
    assert "DCO" in pull_request_template


def _project(path: Path) -> dict[str, object]:
    assert path.is_file(), f"missing distribution metadata: {path.relative_to(REPOSITORY_ROOT)}"
    parsed = tomllib.loads(path.read_text(encoding="utf-8"))
    project = parsed["project"]
    assert isinstance(project, dict)
    return project


def _mcp_wheel(root: Path, *, version: str, core_version: str) -> Path:
    wheel = root / f"dutchmate_mcp_server-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(
            f"dutchmate_mcp_server-{version}.dist-info/METADATA",
            "Metadata-Version: 2.4\n"
            "Name: dutchmate-mcp-server\n"
            f"Version: {version}\n"
            "Requires-Dist: mcp>=2.0,<3\n"
            "Requires-Dist: httpx>=0.27\n"
            f"Requires-Dist: dutchmate-core=={core_version}\n",
        )
    return wheel
