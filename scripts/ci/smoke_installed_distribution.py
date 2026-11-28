"""Validate the built DUTchMate wheels in isolated uv tool environments."""

from __future__ import annotations

import argparse
import configparser
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from email.message import Message
from email.parser import Parser
from pathlib import Path

import anyio
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client

EXPECTED_WHEEL_SCRIPTS = {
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
PUBLIC_RELEASE_DISTRIBUTIONS = {
    "dutchmate",
    "dutchmate-core",
    "dutchmate-cli",
    "dutchmate-service",
    "dutchmate-mcp-server",
}
EXPECTED_TOOLS = [
    "get_status",
    "monitor",
    "interact",
    "send_uart",
    "reset_dut",
    "set_dut_boot_mode",
    "get_evidence",
    "get_recent_logs",
    "list_sessions",
    "get_session",
    "release_connection",
    "reacquire_connection",
]
EXPECTED_AUTHOR = "Nahit Pawar"
EXPECTED_PROJECT_URLS = {
    "Documentation, https://github.com/leonahi/DUTchMate/tree/main/docs",
    "Repository, https://github.com/leonahi/DUTchMate",
    "Issues, https://github.com/leonahi/DUTchMate/issues",
    "Changelog, https://github.com/leonahi/DUTchMate/releases",
}


def main() -> None:
    arguments = _parser().parse_args()
    dist = arguments.dist.resolve()
    expected_distributions = (
        PUBLIC_RELEASE_DISTRIBUTIONS
        if arguments.public_release
        else set(EXPECTED_WHEEL_SCRIPTS)
    )
    wheels = _wheels_by_distribution(dist, expected_distributions)
    _validate_artifact_metadata(dist, wheels)
    _validate_wheel_scripts(wheels)

    uv = shutil.which("uv")
    if uv is None:
        raise SystemExit("uv is required for installed-distribution acceptance")

    with tempfile.TemporaryDirectory(prefix="dutchmate-installed-") as temporary:
        root = Path(temporary)
        base_bin, base_env = _install_tool(
            uv=uv,
            wheel=wheels["dutchmate"],
            dist=dist,
            root=root / "base",
            extra=None,
        )
        _validate_base_commands(base_bin, base_env, root)
        anyio.run(_validate_mcp, base_bin, base_env, root)

        if not arguments.public_release:
            debug_bin, debug_env = _install_tool(
                uv=uv,
                wheel=wheels["dutchmate-debug-agent"],
                dist=dist,
                root=root / "debug",
                extra=None,
            )
            _validate_debug_command(debug_bin, debug_env, root)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument(
        "--public-release",
        action="store_true",
        help="Validate the five approved public host distributions.",
    )
    return parser


def _wheels_by_distribution(
    dist: Path, expected_distributions: set[str]
) -> dict[str, Path]:
    wheels: dict[str, Path] = {}
    for wheel in sorted(dist.glob("*.whl")):
        with zipfile.ZipFile(wheel) as archive:
            metadata_path = next(
                name for name in archive.namelist() if name.endswith(".dist-info/METADATA")
            )
            metadata = Parser().parsestr(archive.read(metadata_path).decode("utf-8"))
            if metadata["Name"] == "dutchmate-mcp-server":
                requirements = metadata.get_all("Requires-Dist")
                assert "mcp>=2.0,<3" in requirements
                assert "httpx>=0.27" in requirements
                assert f"dutchmate-core=={metadata['Version']}" in requirements
        distribution = metadata["Name"]
        if distribution in wheels:
            raise AssertionError(f"multiple wheels built for {distribution}")
        wheels[distribution] = wheel

    assert set(wheels) == expected_distributions, (
        f"unexpected built distributions: {sorted(wheels)}"
    )
    return wheels


def _validate_wheel_scripts(wheels: dict[str, Path]) -> None:
    owners: dict[str, str] = {}
    for distribution, wheel in wheels.items():
        scripts = _wheel_scripts(wheel)
        assert scripts == EXPECTED_WHEEL_SCRIPTS[distribution]
        for executable in scripts:
            if executable in owners:
                raise AssertionError(
                    f"{executable} is owned by {owners[executable]} and {distribution}"
                )
            owners[executable] = distribution


def _validate_artifact_metadata(dist: Path, wheels: dict[str, Path]) -> None:
    source_distributions = sorted(dist.glob("*.tar.gz"))
    assert len(source_distributions) == len(wheels), (
        f"expected {len(wheels)} source distributions, found {len(source_distributions)}"
    )

    identities: set[tuple[str, str]] = set()
    for wheel in wheels.values():
        with zipfile.ZipFile(wheel) as archive:
            names = archive.namelist()
            metadata_path = next(
                name for name in names if name.endswith(".dist-info/METADATA")
            )
            metadata = Parser().parsestr(archive.read(metadata_path).decode("utf-8"))
            license_path = next(
                name for name in names if name.endswith(".dist-info/licenses/LICENSE")
            )
            _assert_release_metadata(metadata, wheel.name)
            _assert_mit_license(archive.read(license_path).decode("utf-8"), wheel.name)
            assert not any("hardware/" in name for name in names)
            identities.add((metadata["Name"], metadata["Version"]))

    source_identities: set[tuple[str, str]] = set()
    for source_distribution in source_distributions:
        with tarfile.open(source_distribution, mode="r:gz") as archive:
            members = archive.getmembers()
            metadata_member = next(
                member
                for member in members
                if member.name.count("/") == 1 and member.name.endswith("/PKG-INFO")
            )
            license_member = next(
                member
                for member in members
                if member.name.count("/") == 1 and member.name.endswith("/LICENSE")
            )
            metadata_file = archive.extractfile(metadata_member)
            license_file = archive.extractfile(license_member)
            assert metadata_file is not None and license_file is not None
            metadata = Parser().parsestr(metadata_file.read().decode("utf-8"))
            _assert_release_metadata(metadata, source_distribution.name)
            _assert_mit_license(
                license_file.read().decode("utf-8"), source_distribution.name
            )
            assert not any("hardware/" in member.name for member in members)
            source_identities.add((metadata["Name"], metadata["Version"]))

    assert source_identities == identities


def _assert_release_metadata(metadata: Message, artifact: str) -> None:
    assert metadata["License-Expression"] == "MIT", artifact
    assert metadata.get_all("License-File") == ["LICENSE"], artifact
    assert metadata.get_all("Author") == [EXPECTED_AUTHOR], artifact
    assert metadata["Requires-Python"] == ">=3.10", artifact
    assert set(metadata.get_all("Project-URL", [])) == EXPECTED_PROJECT_URLS, artifact

    distribution = metadata["Name"]
    if distribution in PUBLIC_RELEASE_DISTRIBUTIONS:
        content_type = metadata.get("Description-Content-Type", "").partition(";")[0]
        description = metadata.get_payload()
        assert content_type == "text/markdown" and isinstance(description, str) and (
            description.strip()
        ), f"{artifact} is missing a Markdown PyPI description"
        assert metadata.get("Keywords", "").strip(), f"{artifact} is missing PyPI keywords"
        assert metadata.get_all("Classifier"), f"{artifact} is missing PyPI classifiers"
        if distribution == "dutchmate":
            assert "<!-- mcp-name: io.github.leonahi/dutchmate -->" in description.splitlines(), (
                f"{artifact} is missing the MCP Registry ownership marker"
            )
        else:
            assert "https://pypi.org/project/dutchmate/" in description, (
                f"{artifact} is missing the DUTchMate installation link"
            )


def _assert_mit_license(text: str, artifact: str) -> None:
    canonical_license = Path(__file__).resolve().parents[2] / "LICENSE"
    assert text == canonical_license.read_text(encoding="utf-8"), artifact


def _wheel_scripts(wheel: Path) -> dict[str, str]:
    with zipfile.ZipFile(wheel) as archive:
        candidates = [
            name for name in archive.namelist() if name.endswith(".dist-info/entry_points.txt")
        ]
        if not candidates:
            return {}
        parser = configparser.ConfigParser()
        parser.read_string(archive.read(candidates[0]).decode("utf-8"))
    return dict(parser["console_scripts"]) if parser.has_section("console_scripts") else {}


def _install_tool(
    *,
    uv: str,
    wheel: Path,
    dist: Path,
    root: Path,
    extra: str | None,
) -> tuple[Path, dict[str, str]]:
    tool_dir = root / "tools"
    bin_dir = root / "bin"
    cache_dir = root / "cache"
    clean_cwd = root / "cwd"
    clean_cwd.mkdir(parents=True)
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    environment.update(
        {
            "UV_TOOL_DIR": str(tool_dir),
            "UV_TOOL_BIN_DIR": str(bin_dir),
            "UV_CACHE_DIR": str(cache_dir),
            "UV_NO_PROGRESS": "1",
        }
    )
    requirement = f"{wheel}[{extra}]" if extra is not None else str(wheel)
    _run(
        [
            uv,
            "tool",
            "install",
            "--python",
            sys.executable,
            "--find-links",
            str(dist),
            "--no-sources",
            requirement,
        ],
        environment=environment,
        cwd=clean_cwd,
    )
    return bin_dir, environment


def _validate_base_commands(bin_dir: Path, environment: dict[str, str], root: Path) -> None:
    for executable in ("dutchmate", "dm", "dutchmate-service", "dutchmate-mcp"):
        _run([str(bin_dir / executable), "--help"], environment=environment, cwd=root)

    assert not (bin_dir / "dutchmate-debug").exists()
    missing = _run(
        [str(bin_dir / "dutchmate"), "debug", "--help"],
        environment=environment,
        cwd=root,
        expected_exit=2,
    )
    assert "No such command 'debug'" in missing.stderr


def _validate_debug_command(bin_dir: Path, environment: dict[str, str], root: Path) -> None:
    executable = bin_dir / "dutchmate-debug"
    assert executable.exists()
    result = _run(
        [str(executable), "--help"],
        environment=environment,
        cwd=root,
    )
    assert "preview" in result.stdout
    assert "analyze" in result.stdout


async def _validate_mcp(bin_dir: Path, environment: dict[str, str], root: Path) -> None:
    child_environment = environment.copy()
    for name in ("PYTHONPATH", "VIRTUAL_ENV", "DUTCHMATE_SERVICE_URL"):
        child_environment.pop(name, None)
    child_environment["PATH"] = os.pathsep.join(["/usr/bin", "/bin"])

    for name, prefix in (("dutchmate", ["mcp"]), ("dutchmate-mcp", [])):
        executable = bin_dir / name
        parameters = StdioServerParameters(
            command=str(executable),
            args=[*prefix, "--service-url", "http://127.0.0.1:0"],
            env=child_environment,
            cwd=str(root),
        )
        with anyio.fail_after(20):
            async with Client(stdio_client(parameters), mode="auto", cache=None) as client:
                discover = client.session.discover_result
                assert discover is not None
                assert discover.ttl_ms == 300000 and discover.cache_scope == "private"
                listing = await client.list_tools()
                assert [tool.name for tool in listing.tools] == EXPECTED_TOOLS
                assert await client.list_tools() == listing
                assert listing.ttl_ms == 300000 and listing.cache_scope == "private"
                result = await client.call_tool("get_status", {})
                assert result.result_type == "complete" and result.is_error is True
                error = result.structured_content
                assert error is not None and error["error"] == "service_unavailable"
                assert error["detail_truncated"] is False
                assert len(str(error["detail"]).encode()) <= 1024
        completed = subprocess.run(
            [str(executable), *prefix], input="", text=True, capture_output=True,
            env=child_environment, cwd=root, timeout=10, check=False,
        )
        assert completed.returncode == 0 and completed.stdout == ""


def _run(
    command: list[str],
    *,
    environment: dict[str, str],
    cwd: Path,
    expected_exit: int = 0,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        command,
        cwd=cwd,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != expected_exit:
        raise AssertionError(
            f"command returned {result.returncode}, expected {expected_exit}: {command}\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return result


if __name__ == "__main__":
    main()
