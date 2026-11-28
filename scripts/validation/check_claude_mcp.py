"""Check Claude Code's get_status call with a scripted loopback provider."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from typing import Any
from urllib.request import urlopen

TOOL = "mcp__dutchmate__get_status"
TOOL_USE_ID = "toolu_DutchmateValidation"


def get_tool_result(messages: list[dict[str, Any]]) -> dict[str, Any] | None:
    for message in reversed(messages):
        content = message["content"]
        if not isinstance(content, list):
            continue
        for block in content:
            if block.get("type") != "tool_result" or block.get("tool_use_id") != TOOL_USE_ID:
                continue
            assert not block.get("is_error"), block
            parts = block["content"]
            if isinstance(parts, str):
                parts = [{"type": "text", "text": parts}]
            for part in parts:
                if part.get("type") == "text" and part["text"].lstrip().startswith("{"):
                    payload, _ = json.JSONDecoder().raw_decode(part["text"].lstrip())
                    if isinstance(payload, dict):
                        return payload
    return None


class LocalProvider(BaseHTTPRequestHandler):
    tool_result: dict[str, Any] | None = None

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.partition("?")[0] != "/v1/messages" or not request.get("stream"):
            self.send_error(400, "Expected a streamed Messages API request")
            return

        result = get_tool_result(request["messages"])
        if result is None:
            if TOOL not in {tool.get("name") for tool in request["tools"]}:
                self.send_error(400, "Claude Code did not expose the DUTchMate get_status tool")
                return
            content = {"type": "tool_use", "name": TOOL, "id": TOOL_USE_ID, "input": {}}
            reason = "tool_use"
        else:
            type(self).tool_result = result
            content = {"type": "text", "text": "Status check complete."}
            reason = "end_turn"

        message = {
            "id": f"msg_Dutchmate_{reason}",
            "type": "message",
            "role": "assistant",
            "content": [],
            "model": request["model"],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 0},
        }
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event, data in (
            ("message_start", {"message": message}),
            ("content_block_start", {"index": 0, "content_block": content}),
            ("content_block_stop", {"index": 0}),
            (
                "message_delta",
                {
                    "delta": {"stop_reason": reason, "stop_sequence": None},
                    "usage": {"output_tokens": 1},
                },
            ),
            ("message_stop", {}),
        ):
            payload = json.dumps({"type": event, **data})
            self.wfile.write(f"event: {event}\ndata: {payload}\n\n".encode())


def check(args: argparse.Namespace, work: Path, service_url: str) -> None:
    config = work / "mcp.json"
    config.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "dutchmate": {
                        "type": "stdio",
                        "alwaysLoad": True,
                        "command": args.launcher,
                        "args": ["--service-url", service_url],
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    with ThreadingHTTPServer(("127.0.0.1", 0), LocalProvider) as provider:
        thread = Thread(target=provider.serve_forever, daemon=True)
        thread.start()
        environment = {
            "PATH": os.environ.get("PATH", os.defpath),
            "CLAUDE_CONFIG_DIR": str(work / "claude"),
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "DISABLE_AUTOUPDATER": "1",
            "ENABLE_TOOL_SEARCH": "false",
            "MCP_SDK_GENERATION": "v2",
            "MCP_PROTOCOL_NEGOTIATION": "auto",
            "ANTHROPIC_API_KEY": "dutchmate-local-probe-only",
            "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{provider.server_port}",
        }
        try:
            process = subprocess.run(
                [
                    args.claude,
                    "--no-session-persistence",
                    "--setting-sources",
                    "",
                    "--strict-mcp-config",
                    "--mcp-config",
                    str(config),
                    "--allowedTools",
                    TOOL,
                    "--max-turns",
                    "2",
                    "--output-format",
                    "json",
                    "--model",
                    "claude-sonnet-4-6",
                    "--print",
                    "Call DUTchMate get_status with no arguments.",
                ],
                cwd=work,
                env=environment,
                capture_output=True,
                text=True,
                timeout=40,
                check=False,
            )
            if process.returncode:
                raise RuntimeError(f"Claude Code exited {process.returncode}: {process.stderr}")
        finally:
            provider.shutdown()
            thread.join()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--claude", default="claude", help="Claude Code executable or absolute path."
    )
    parser.add_argument("--launcher", required=True, help="Absolute path to dutchmate-mcp.")
    parser.add_argument("--port", type=int, default=2041, help="Loopback validation service port.")
    args = parser.parse_args()
    if not Path(args.launcher).is_absolute():
        parser.error("--launcher must be an absolute path")
    service_url = f"http://127.0.0.1:{args.port}"
    with urlopen(f"{service_url}/status", timeout=5) as response:
        status = json.load(response)
    if status["connection_state"] != "disconnected" or status["profile_name"] != "mcp-validation":
        parser.error("Expected a disconnected service with the mcp-validation profile")
    subprocess.run([args.claude, "--version"], timeout=15, check=True)
    with TemporaryDirectory(prefix="dutchmate-claude-validation-") as directory:
        check(args, Path(directory), service_url)
    assert LocalProvider.tool_result == status, "Claude's tool result did not match HTTP /status"
    print("Claude Code called get_status and sent the matching result to the loopback provider.")


if __name__ == "__main__":
    main()
