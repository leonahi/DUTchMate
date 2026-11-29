# Connect a coding agent over MCP

## Prepare DUTchMate

Install DUTchMate and start the Device Core Service with your Basic or Enhanced
backend. Run `dutchmate status` to check the service and device connection.
The [quickstart](../README.md#1-install-dutchmate) covers installation and startup.

Find the absolute launcher path with `command -v dutchmate-mcp`. From a repository
checkout, run `uv sync --all-packages` and use `realpath .venv/bin/dutchmate-mcp`
from the repository root. You can confirm the launcher runs with
`"/absolute/path/to/dutchmate-mcp" --help` after substituting your path.

| Setting | Value |
|---|---|
| Server name | `dutchmate` |
| Transport | Local `stdio` |
| Command | Absolute path to `dutchmate-mcp` |
| Arguments | `--service-url`, `http://127.0.0.1:2040` as two separate arguments |

The agent launches the MCP adapter as a subprocess. The adapter uses the service
URL to reach Device Core over HTTP. Register it as a local command, since the
service URL is for Device Core's API and DUTchMate only serves MCP over stdio.
The adapter can list tools before Device Core starts. Service-backed calls require
Device Core to be running independently.

Use the service URL printed by `dutchmate start` if you changed the local port.
The `--service-url` argument takes precedence over `DUTCHMATE_SERVICE_URL` in
the adapter's environment, then the built-in default `http://127.0.0.1:2040`.
In an SSH session, container, or VM, the executable path and loopback address are
resolved where the agent starts the adapter. That environment needs the
registered executable and access to the running service.

## Launch with a package runner

Use the installed `dutchmate-mcp` command for regular use. If the agent's
environment already has `uvx` or `pipx`, it can also obtain the MCP launcher
from PyPI on demand. Keep Device Core running separately and match its DUTchMate
release in the runner arguments. [Device Core quickstart](../README.md#2-connect-your-device)

Replace `command` and `args` in your client's local stdio entry with one of the
following pairs. Use the absolute runner path on the machine where the client
executes MCP. The examples pin the published 0.2.1 package. For a different
published host release, replace the package pin with your Device Core version.
For a source checkout, use the installed launcher from that checkout.

| Runner command | `args` |
|---|---|
| `/absolute/path/to/uvx` | `["--isolated", "--from", "dutchmate==0.2.1", "dutchmate-mcp", "--service-url", "http://127.0.0.1:2040"]` |
| `/absolute/path/to/pipx` | `["run", "--spec", "dutchmate==0.2.1", "dutchmate-mcp", "--service-url", "http://127.0.0.1:2040"]` |

The PyPI distribution is `dutchmate`, and the command it exposes is
`dutchmate-mcp`. Keep the explicit `--from` or `--spec` argument so the runner
installs the distribution that owns the executable. If `uvx` is unavailable
and `uv` is installed, use the absolute `uv` path and prepend `tool`, `run` to
the `uvx` arguments. `--isolated` keeps uv from reusing a persistently installed
tool. [uv tools](https://docs.astral.sh/uv/concepts/tools/)
[pipx run](https://pipx.pypa.io/stable/tutorial/run-applications.html)

- **First launch.** A cold or expired cache can require index access, dependency
  resolution, and a writable cache. Run the same command with `--help` after
  `dutchmate-mcp` in your terminal to prewarm it for the same user, interpreter,
  and runner settings. A populated uvx cache can also launch with `--offline`
  before the app name. For a client with a short startup deadline, use the
  installed launcher or allow enough time for a cold launch.
- **Version and Python selection.** The exact `dutchmate` pin also selects its
  exact first-party dependencies. Third-party dependencies are resolved by the
  runner outside the workspace lock. Pass `--python` before `dutchmate-mcp`
  to select an interpreter. A fully pinned replay also needs the runner and
  Python versions and dependency constraints or a locked environment.
- **Lifecycle.** The client owns the runner and its stdio connection. Device
  Core owns the device connection and recording. Start and stop Device Core
  separately through the installed CLI. Closing or restarting the runner
  leaves the service running.

Use the [runner compatibility checks](mcp_compatibility.md#package-runner-evidence)
to verify the launch and see the observed shutdown behavior.

If your client reads the official MCP Registry, search for
`io.github.leonahi/dutchmate`. Review the local `stdio` launch configuration and
choose the package version that matches your separately running Device Core.
[Registry listing](https://registry.modelcontextprotocol.io/v0.1/servers/io.github.leonahi%2Fdutchmate/versions/latest)
· [Registry validation evidence](mcp_compatibility.md#published-registry-entry)

## Open a native install prompt

Open these links in a browser on the machine with the desktop editor installed.
They fill in a local stdio registration named `dutchmate` using the pinned
`uvx` example above. Use the same DUTchMate release and service URL for Device
Core. The editor needs `uvx` on its `PATH`.

- [Review in VS Code][vscode-dutchmate] opens the editor-managed MCP
  details in VS Code Stable. For a native Copilot session, use the
  [Copilot configuration](#vs-code-and-github-copilot-cli).
- [Review in Cursor][cursor-dutchmate] opens Cursor's MCP install prompt.

Compare the preview with the [runner arguments](#launch-with-a-package-runner)
before choosing **Install**, and follow your editor's trust and tool approval
prompts.

The editor launches only the MCP adapter. Start and stop Device Core separately
using the [quickstart](../README.md#2-connect-your-device). If you already
registered DUTchMate, update that entry. Use the
[manual configuration](#register-with-your-agent) for a different release or
service URL, an absolute launcher path, or a browser that cannot open the
desktop app. Then [verify the connection](#verify-the-connection).
[Native registration evidence](mcp_compatibility.md#native-registration-evidence)

[vscode-dutchmate]: https://vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522dutchmate%2522%252C%2522type%2522%253A%2522stdio%2522%252C%2522command%2522%253A%2522uvx%2522%252C%2522args%2522%253A%255B%2522--isolated%2522%252C%2522--from%2522%252C%2522dutchmate%253D%253D0.2.1%2522%252C%2522dutchmate-mcp%2522%252C%2522--service-url%2522%252C%2522http%253A%252F%252F127.0.0.1%253A2040%2522%255D%257D
[cursor-dutchmate]: https://cursor.com/install-mcp?name=dutchmate&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyItLWlzb2xhdGVkIiwiLS1mcm9tIiwiZHV0Y2htYXRlPT0wLjIuMSIsImR1dGNobWF0ZS1tY3AiLCItLXNlcnZpY2UtdXJsIiwiaHR0cDovLzEyNy4wLjAuMToyMDQwIl19

## Register with your agent

Use your agent's local MCP server settings and substitute your absolute path in
the examples. Merge the `dutchmate` entry into any existing configuration and keep
machine-specific paths local. An absolute path works when a graphical client
doesn't inherit your terminal's `PATH`. If you use the `dutchmate mcp` launcher,
set the command to the absolute path to `dutchmate` and make `mcp` the first
argument.

These examples use each client's documented configuration. See
[recorded compatibility](#recorded-compatibility) for the scope of DUTchMate's
checks.

### Claude Code and Cursor

Both clients document this `mcpServers` format:

```json
{
  "mcpServers": {
    "dutchmate": {
      "command": "/absolute/path/to/dutchmate-mcp",
      "args": ["--service-url", "http://127.0.0.1:2040"]
    }
  }
}
```

- **Claude Code.** Use `.mcp.json` at the project root, then approve the entry in
  an interactive session. For a private entry scoped to the current project, run
  the command below from that project and check `/mcp` in Claude Code.
  [Claude Code MCP guide](https://code.claude.com/docs/en/mcp)
- **Cursor.** Use `.cursor/mcp.json` in the project or `~/.cursor/mcp.json` for
  your local Cursor profile. Check the server and tools in Cursor's MCP settings.
  [Cursor MCP guide](https://cursor.com/docs/mcp)

```bash
claude mcp add --transport stdio dutchmate -- \
  "/absolute/path/to/dutchmate-mcp" --service-url http://127.0.0.1:2040
```

### VS Code and GitHub Copilot CLI

For the **VS Code Copilot harness**, use **Chat: Open Customizations → MCP
Servers → Add Server** to enter the local launcher. Select **Global → Copilot
Global** for personal use. For manual configuration, use Copilot Global
(`~/.copilot/mcp-config.json` by default) or the workspace-root `.mcp.json`.
[VS Code MCP configuration](https://code.visualstudio.com/docs/agents/reference/mcp-configuration)

```json
{
  "mcpServers": {
    "dutchmate": {
      "type": "stdio",
      "command": "/absolute/path/to/dutchmate-mcp",
      "args": ["--service-url", "http://127.0.0.1:2040"],
      "tools": ["*"]
    }
  }
}
```

The VS Code editor-managed format (`.vscode/mcp.json` or the profile's
`mcp.json`) uses `servers` as its top-level key. For that format, retain
`type`, `command`, and `args` from the example.

For **Copilot CLI**, add the server from your terminal and check `/mcp` in the
interactive session. [Copilot CLI MCP guide](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers)

```bash
copilot mcp add --transport stdio dutchmate -- \
  "/absolute/path/to/dutchmate-mcp" --service-url http://127.0.0.1:2040
```

### Codex

Add the server with `codex mcp add`, or use an `[mcp_servers.dutchmate]` table
with `command` and `args` in Codex's `config.toml`. Check `/mcp` in an interactive
session after registration. [Codex MCP guide](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)

```bash
codex mcp add dutchmate -- \
  "/absolute/path/to/dutchmate-mcp" --service-url http://127.0.0.1:2040
```

### OpenCode

In OpenCode v2, add the entry to `opencode.jsonc` at the project root. Check the
connection with `opencode mcp list`. If the list is empty or pending just after
startup, run it again once the background service is ready.
[OpenCode MCP guide](https://opencode.ai/docs/mcp-servers/)

```json
{
  "mcp": {
    "servers": {
      "dutchmate": {
        "type": "local",
        "command": [
          "/absolute/path/to/dutchmate-mcp",
          "--service-url",
          "http://127.0.0.1:2040"
        ],
        "protocol": "2026-07-28",
        "codemode": false
      }
    }
  }
}
```

## Verify the connection

1. Reload the agent session or restart the MCP server through the client.
   Review any workspace trust or server approval prompt for your entry.
2. Check for DUTchMate's [twelve tools](specs/mcp_adapter_contract.md#target-tool-catalog),
   including `get_status` and `get_recent_logs`. Clients can prefix tool names
   with the server name or filter the list by tool permissions.
3. Ask the agent to make a read-only call:

   > Call DUTchMate's `get_status` tool with no arguments and report the
   > connection state and effective capabilities.

   A status response confirms that the agent can call MCP and that the adapter
   can reach Device Core. A response with a disconnected device still confirms
   both links. Once the device is connected, try `get_recent_logs` for recorded
   UART evidence.

| Symptom | Where to check |
|---|---|
| Server is missing | Check the settings file, scope, and top-level key for the client and session you opened. Review trust, organization policy, or tool filters. |
| Server fails to start or discover tools | Run the absolute launcher with `--help`, then inspect the client's MCP logs. Pass arguments separately. The adapter expects protocol messages on stdin and stdout and writes logs to stderr. Check which MCP revision the client negotiates. |
| `get_status` returns `service_unavailable` | The tool call reached the adapter. Check Device Core with `dutchmate status --service-url http://127.0.0.1:2040`, using the adapter's configured URL. Start Device Core if needed and check reachability from the adapter's execution environment. |
| `get_status` reports a disconnected device | Check the selected backend and serial port with `dutchmate status` and `dutchmate devices --all`. Follow the [device setup instructions](../README.md#2-connect-your-device). |

To isolate the adapter from the coding agent, use MCP Inspector's CLI with Node.js
22.19.0 or later. This command lists tools without needing Device Core or hardware.
[Inspector CLI guide](https://github.com/modelcontextprotocol/inspector/blob/main/clients/cli/README.md)

```bash
npx @modelcontextprotocol/inspector@2.13.0 --cli \
  "/absolute/path/to/dutchmate-mcp" --protocol-era modern --method tools/list --strict
```

## Recorded compatibility

The compatibility record identifies which client versions saved registration,
discovered tools, or invoked Device Core. It includes a repeatable check without
hardware. [MCP compatibility checks and evidence](mcp_compatibility.md)

To install the optional bundle of MCP registration and workflow skills, see
the [agent plugin guide](agent_plugin.md).
