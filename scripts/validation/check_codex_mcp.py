"""Check DUTchMate through a local Codex app server without a model turn."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import urlsplit
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
EXPECTED_TOOLS = {
    "get_evidence",
    "get_recent_logs",
    "get_session",
    "get_status",
    "interact",
    "list_sessions",
    "monitor",
    "reacquire_connection",
    "release_connection",
    "reset_dut",
    "send_uart",
    "set_dut_boot_mode",
}


class AppServer:
    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self.process = process
        self.request_id = 0

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.request_id += 1
        await self.send({"id": self.request_id, "method": method, "params": params})
        return await asyncio.wait_for(self.read_response(method), timeout=30)

    async def send(self, message: dict[str, Any]) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps(message).encode() + b"\n")
        await self.process.stdin.drain()

    async def read_response(self, method: str) -> dict[str, Any]:
        assert self.process.stdout is not None
        while line := await self.process.stdout.readline():
            response = json.loads(line)
            if response.get("id") == self.request_id:
                if "error" in response:
                    raise RuntimeError(f"{method}: {response['error']}")
                result = response["result"]
                if not isinstance(result, dict):
                    raise RuntimeError(f"{method}: expected an object result")
                return result
        raise RuntimeError(f"Codex exited before replying to {method}")


async def check_plugin(server: AppServer) -> None:
    marketplace = ROOT / ".agents/plugins/marketplace.json"
    listing = await server.request(
        "plugin/list", {"cwds": [str(ROOT)], "marketplaceKinds": ["local"]}
    )
    matching = [entry for entry in listing["marketplaces"] if entry["path"] == str(marketplace)]
    assert len(matching) == 1 and matching[0]["name"] == "dutchmate-local", matching
    response = await server.request(
        "plugin/read", {"marketplacePath": str(marketplace), "pluginName": "dutchmate"}
    )
    plugin = response["plugin"]
    summary = plugin["summary"]
    bundle = ROOT / "plugins/dutchmate"
    version = json.loads((bundle / "plugin.json").read_text(encoding="utf-8"))["version"]
    assert summary["id"] == "dutchmate@dutchmate-local"
    assert summary["source"]["path"] == str(bundle)
    assert summary["localVersion"] == version
    assert plugin["mcpServers"] == ["dutchmate"]
    skills = {skill["name"].rsplit(":", maxsplit=1)[-1] for skill in plugin["skills"]}
    assert skills == {"investigate-debug-session", "operate-dutchmate"}, skills
    print(f"Marketplace and package read passed (plugin {version}).")


async def check_mcp(
    server: AppServer,
    work: Path,
    status: dict[str, Any],
    servers: dict[str, dict[str, Any]],
) -> None:
    started = await server.request(
        "thread/start",
        {
            "cwd": str(work),
            "ephemeral": True,
            "config": {"mcp_servers": servers, "features": {"plugins": False}},
        },
    )
    thread = {"threadId": started["thread"]["id"]}
    listing = await server.request(
        "mcpServerStatus/list", {**thread, "detail": "toolsAndAuthOnly", "serverName": "dutchmate"}
    )
    (entry,) = [entry for entry in listing["data"] if entry["name"] == "dutchmate"]
    assert set(entry["tools"]) == EXPECTED_TOOLS, sorted(entry["tools"])
    result = await server.request(
        "mcpServer/tool/call",
        {**thread, "server": "dutchmate", "tool": "get_status", "arguments": {}},
    )
    assert result.get("isError") is not True, result
    assert result["structuredContent"] == status, result["structuredContent"]
    print("All twelve tools discovered. get_status matches Device Core HTTP /status.")


async def probe(args: argparse.Namespace, work: Path, status: dict[str, Any]) -> None:
    configured = subprocess.check_output(
        [args.codex, "mcp", "list", "--json"], cwd=work, text=True, timeout=15
    )
    servers: dict[str, dict[str, Any]] = {
        entry["name"]: {"enabled": False} for entry in json.loads(configured)
    }
    servers["dutchmate"] = {
        "enabled": True,
        "command": args.launcher,
        "args": ["--service-url", args.service_url],
    }
    state = json.dumps(str(work))
    process = await asyncio.create_subprocess_exec(
        args.codex,
        "app-server",
        "--stdio",
        "-c",
        f"sqlite_home={state}",
        "-c",
        f"log_dir={state}",
        "-c",
        "analytics.enabled=false",
        "-c",
        "features.shell_snapshot=false",
        cwd=work,
        limit=2**21,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    server = AppServer(process)
    try:
        await server.request(
            "initialize",
            {
                "clientInfo": {"name": "dutchmate-validation", "version": "1.0.0"},
                "capabilities": {"experimentalApi": True},
            },
        )
        await server.send({"method": "initialized"})
        print("Checking the standalone MCP registration.", flush=True)
        await check_mcp(server, work, status, servers)
        if args.plugin:
            await check_plugin(server)
            bundle = ROOT / "plugins/dutchmate/mcp.json"
            entry = json.loads(bundle.read_text(encoding="utf-8"))["mcpServers"]["dutchmate"]
            servers["dutchmate"] = {
                "enabled": True,
                "command": entry["command"],
                "args": entry["args"],
                "env": {
                    "PATH": f"{Path(args.launcher).parent}{os.pathsep}{os.defpath}",
                    "DUTCHMATE_SERVICE_URL": args.service_url,
                },
            }
            print("Checking the command declared in the plugin manifest.", flush=True)
            await check_mcp(server, work, status, servers)
    finally:
        assert process.stdin is not None
        process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), timeout=5)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", default="codex", help="Codex executable or absolute path.")
    parser.add_argument("--launcher", required=True, help="Absolute path to dutchmate-mcp.")
    parser.add_argument("--service-url", default="http://127.0.0.1:2041")
    parser.add_argument("--plugin", action="store_true", help="Also read the local marketplace.")
    args = parser.parse_args()
    if not Path(args.launcher).is_absolute():
        parser.error("--launcher must be an absolute path")
    url = urlsplit(args.service_url)
    if url.scheme != "http" or url.hostname != "127.0.0.1" or url.path or url.query or url.fragment:
        parser.error("--service-url must be the HTTP origin of the loopback validation service")
    with urlopen(f"{args.service_url}/status", timeout=5) as response:
        status = json.load(response)
    if status["connection_state"] != "disconnected" or status["profile_name"] != "mcp-validation":
        parser.error("Expected a disconnected service with the mcp-validation profile")
    subprocess.run([args.codex, "--version"], timeout=15, check=True)
    with TemporaryDirectory(prefix="dutchmate-codex-validation-") as directory:
        asyncio.run(probe(args, Path(directory), status))


if __name__ == "__main__":
    main()
