# Use the DUTchMate agent plugin

The optional `dutchmate` plugin bundles local MCP registration and two workflow
skills, `operate-dutchmate` and `investigate-debug-session`. It lives in the
DUTchMate repository as an [Agent Plugins 1.0 bundle](../plugins/dutchmate).
Clients with local MCP support can also use the
[standalone MCP setup](mcp_setup.md).

## Prepare DUTchMate

The bundled workflows target the twelve-tool MCP interface introduced in
DUTchMate host v0.2.0. Install the host package and start Device Core with your
chosen backend using the [DUTchMate quickstart](../README.md#1-install-dutchmate).
The agent plugin installation handles the registration and skills. Device Core
starts separately.

The bundled MCP entry launches `dutchmate mcp` from the client's execution
environment. Check that the installed command is available there:

```bash
command -v dutchmate
dutchmate mcp --help
```

If the client runs in a container or on a remote machine, check the executable
and Device Core reachability from that environment. For a checkout-only
installation, put the checkout's `.venv/bin` on the client's `PATH` or use the
absolute launcher in the [standalone MCP setup](mcp_setup.md#prepare-dutchmate).
Enable one DUTchMate MCP entry in the agent to avoid duplicate tools.
Clients that offer a package runner can use the standalone
[runner registration](mcp_setup.md#launch-with-a-package-runner).

## Discover and install the plugin

Use your existing DUTchMate checkout or clone the repository:

```bash
git clone https://github.com/leonahi/DUTchMate.git
cd DUTchMate
```

The plugin root is `plugins/dutchmate`, containing `plugin.json`, `mcp.json`,
and `skills/`. The repository marketplace at `.agents/plugins/marketplace.json`
points to that directory relative to the checkout root. The repository supplies
the plugin. PyPI supplies the host executables.

### Codex

Open the checkout as a local project in the ChatGPT desktop app. In Codex, look
for **DUTchMate Local Plugins** in the plugin directory and install `dutchmate`.
[Codex local marketplace guide](https://developers.openai.com/plugins/build/plugins#install-a-local-plugin-manually)

With Codex CLI, run these commands from the root of the DUTchMate checkout:

```bash
codex plugin marketplace add "$PWD"
codex plugin list --marketplace dutchmate-local --available --json
codex plugin add dutchmate@dutchmate-local
```

The second command should list `dutchmate` as available or installed. Start a
new local session in your firmware project after installation. If your CLI
lacks `codex plugin`, update it or use standalone MCP. [Codex CLI reference](https://learn.chatgpt.com/docs/cli/reference#codex-plugin)

### GitHub Copilot CLI

DUTchMate plugin v0.1.2 is awaiting Awesome Copilot maintainer review. Use the
local bundle or standalone MCP while the public listing is pending.
[Public catalog acceptance](mcp_compatibility.md#awesome-copilot-public-catalog)

From your firmware project, start Copilot CLI with the portable bundle:

```bash
copilot --plugin-dir "/absolute/path/to/DUTchMate/plugins/dutchmate"
```

Pass `--plugin-dir` each time you start a session with this bundle. In that
session, check `/mcp` for `dutchmate`, then follow the status check below.
Copilot CLI 1.0.117 warns that direct plugin installation is deprecated. For
persistent tool registration, use [standalone MCP](mcp_setup.md#vs-code-and-github-copilot-cli).
[Copilot CLI plugin reference](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-plugin-reference)

### Other clients

If your client loads Agent Plugins 1.0 directories, use its local install flow
with the `plugins/dutchmate` directory. Cursor, for example, documents copying
the bundle to `~/.cursor/plugins/local/dutchmate`, reloading the window, and
checking its components in **Customize**. Client installation is separate from
the portable bundle format. [Cursor local plugin docs](https://cursor.com/docs/plugins#test-plugins-locally)

VS Code documents **Chat: Install Plugin from Source** with a local folder.
Choose `plugins/dutchmate` and verify the components in your chosen harness.
[VS Code agent plugins](https://code.visualstudio.com/docs/agent-customization/agent-plugins#install-a-plugin-from-source)

For Claude Code and other MCP clients, use the
[standalone MCP setup](mcp_setup.md#register-with-your-agent) when a compatible
plugin install is unavailable.

### Reuse the workflow skills with standalone MCP

If your client supports Agent Skills, copy the desired skill directories from
`plugins/dutchmate/skills/` into its documented skills location. For example,
Claude Code reads `.claude/skills/<skill-name>/SKILL.md` in a firmware project.
Keep each skill directory intact and update copies from the same plugin revision.
[Claude Code skill locations](https://code.claude.com/docs/en/skills#choose-where-skills-load)

OpenCode can read the current checkout directly. Add the absolute directory to
the `skills` array in your `opencode.jsonc`.

```json
{
  "skills": ["/absolute/path/to/DUTchMate/plugins/dutchmate/skills"]
}
```

Configure MCP separately and use the [connection check](mcp_setup.md#verify-the-connection).
[OpenCode skill sources](https://opencode.ai/docs/skills/#sources)

## Configure and verify

1. Check that the client shows the enabled `dutchmate` MCP server and both
   workflow skills. A client may show prefixed tool or skill names.
2. Ask the agent to call DUTchMate's `get_status` tool with no arguments.
   Compare the reported connection state with `dutchmate status`.
   [Read-only smoke test and troubleshooting](mcp_setup.md#verify-the-connection)

| Symptom | Check |
|---|---|
| Plugin missing from the browser | Check the marketplace source points to the DUTchMate checkout root and the checkout includes the portable bundle. Open a fresh local session after enabling it. |
| Plugin appears but cannot launch MCP | Check `dutchmate` is on the client's `PATH`. A GUI may use a different `PATH` from your terminal. Use the standalone registration with an absolute executable path if needed. |
| Tools appear but `get_status` returns `service_unavailable` | Check that Device Core is running and reachable. The default is `http://127.0.0.1:2040`. For a custom service URL, pass `DUTCHMATE_SERVICE_URL` to the MCP process if your client supports a per-server environment, or use standalone registration with `--service-url`. |

See the recorded client versions and which registration, installation, and
tool-call checks passed. [Plugin validation and evidence](mcp_compatibility.md#recorded-compatibility)

## Update or remove the plugin

Update the checkout and refresh or reinstall `dutchmate` from the same local
marketplace. If the client loads an older cached copy, remove the plugin and
install it again before restarting the session. For removal, use
`codex plugin remove dutchmate@dutchmate-local` in Codex CLI or
`copilot plugin uninstall dutchmate` for an earlier direct Copilot CLI install.
For a session-local Copilot load, omit `--plugin-dir` when starting the next
session. The installed host and its recorded sessions are managed separately.

The plugin's bundle version is declared in `plugin.json`. It tracks changes to
the bundle independently of the Python package version and the Agent Plugins
schema version. Record the source commit alongside the bundle version when
sharing a reproducible setup.

Maintainers can find the listing options, eligibility, and approval steps in
the [public plugin distribution contract](specs/ci_packaging_distribution_contract.md#public-agent-plugin-distribution).
