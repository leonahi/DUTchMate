# Validate MCP and agent plugin compatibility

Use these checks to test a client version or registration path without a DUT.
The checks distinguish a saved registration, a live MCP tool listing, a tool
call that reaches Device Core, and a plugin that installs and runs in the client.

## Start a disconnected Device Core Service

Use the installed DUTchMate launchers or the absolute launchers from a synced
repository checkout. In a terminal, start Device Core with an empty configuration
directory and no serial port. The service stays in the foreground.

```bash
dutchmate_validation_dir="$(mktemp -d)"
dutchmate-service --host 127.0.0.1 --port 2041 --backend enhanced \
  --profile-name mcp-validation --no-tx-enabled \
  --config "$dutchmate_validation_dir/empty.toml" \
  --session-root "$dutchmate_validation_dir/sessions"
```

In a second terminal, run `curl -fsS http://127.0.0.1:2041/status`. The JSON
response should report `disconnected` for `connection_state`, `enhanced` for
`backend_mode`, and `mcp-validation` for `profile_name`. If port 2041 is in use,
choose a free port and use it throughout the checks. Stop this foreground service
with Ctrl+C when finished.

## Check a coding agent

1. Register the absolute `dutchmate-mcp` executable as local stdio, with
   `--service-url http://127.0.0.1:2041` as two arguments. Use a clean client
   profile or a temporary project so the entry is easy to identify.
   [Client configuration examples](mcp_setup.md#register-with-your-agent)
2. Start the client connection. Check all twelve tool names against the adapter
   catalog, accounting for any client-added name prefix. Record which tools the
   client exposes if a filter or approval policy narrows the list.
   [DUTchMate tool catalog](specs/mcp_adapter_contract.md#target-tool-catalog)
3. In a coding session, ask the client to call `get_status` with `{}`. Inspect
   the tool result and compare it with `curl` from the previous section. An
   actual call should return the disconnected fixture's profile and state.
4. Stop the fixture and repeat `get_status`. Expect `service_unavailable` if
   the client still reaches MCP. Tool discovery can succeed with Device Core
   offline. This check exercises a read-only path through the service.

For plugin acceptance, install the bundle in the client and start a fresh
session with the bundled server enabled. Verify that both workflow skills are
available and repeat the catalog and status checks through the bundled server.
Use one active DUTchMate registration so the result identifies the plugin path.
[Plugin installation](agent_plugin.md#discover-and-install-the-plugin)

Record the host version, OS, DUTchMate version or source revision, registration
scope, result of each attempted step, and any blocker. Evidence for a direct
client API call is distinct from evidence from a model-driven or interactive
session. The fixture covers the software path with the device disconnected.

## Repeat the local checks

Use the client versions in the compatibility record when reproducing a result.
The Claude Code and OpenCode versions are available as temporary npm installs.

```bash
client_validation_dir="$(mktemp -d)"
npm install --prefix "$client_validation_dir" --no-audit --no-fund \
  @anthropic-ai/claude-code@2.1.332 @opencode/cli@2.4.2
```

Use the executables from `$client_validation_dir/node_modules/.bin` in the
following checks if you installed them this way.

From a checkout with the validation service running, use the Codex app-server
probe. It opens an ephemeral thread, lists tools, and compares the structured
`get_status` result with HTTP `/status`. `--plugin` also reads the repository
marketplace and repeats the check using the command and arguments declared in
the bundle. These calls require no model turn.
[Codex app-server API](https://learn.chatgpt.com/docs/app-server)

```bash
python scripts/validation/check_codex_mcp.py \
  --codex "/absolute/path/to/codex" \
  --launcher "/absolute/path/to/dutchmate-mcp" \
  --service-url http://127.0.0.1:2041 --plugin
```

Use a Codex executable that supports `mcp list --json` and the app-server tool
call API. The repository marketplace read uses Codex's experimental plugin API.
The marketplace read uses the executable's available Codex configuration, and
the MCP calls use ephemeral threads. The probe leaves installation to the
client flow above. Local sandboxes may need to allow child processes and
loopback networking.

Claude Code can check stdio startup and discovery without a model turn. The
commands below use a temporary profile and explicitly choose the MCP v2 runtime.
`mcp get` prints the connection result. [Claude Code MCP runtime and status](https://code.claude.com/docs/en/mcp)

```bash
(
  claude_validation_dir="$(mktemp -d)"
  cd "$claude_validation_dir" || exit 1
  export CLAUDE_CONFIG_DIR="$claude_validation_dir/profile"
  export MCP_SDK_GENERATION=v2 MCP_PROTOCOL_NEGOTIATION=auto
  claude mcp add --transport stdio dutchmate -- \
    "/absolute/path/to/dutchmate-mcp" --service-url http://127.0.0.1:0
  claude mcp get dutchmate
)
```

With the fixture running, the Claude Code probe points the client at a scripted
loopback provider. It forces exactly the read-only `get_status` tool and compares
the payload returned to the provider with HTTP `/status`. No real API key or
hosted model is used.

```bash
python scripts/validation/check_claude_mcp.py \
  --claude "/absolute/path/to/claude" \
  --launcher "/absolute/path/to/dutchmate-mcp" --port 2041
```

For OpenCode, register the local server with `protocol` set to `2026-07-28`.
Run `opencode mcp list` again if the background service is still starting and
the first list is empty or pending. A connected entry is the startup check.
[OpenCode v2 registration](mcp_setup.md#opencode)

To repeat the VS Code editor-managed registration check, pass a single server
object with `name`, `type`, `command`, and `args` to `code --add-mcp` with a fresh
`--user-data-dir`. Inspect `User/mcp.json` under that profile and verify that
`servers.dutchmate` contains the launch settings. Use the coding-session check
above for startup, catalog discovery, and invocation.

For a Copilot CLI prompt-mode check, use the running fixture and a clean
profile with a configured model that supports tool calls. Run the following
from the checkout with `dutchmate` on the client's `PATH`.

```sh
DUTCHMATE_SERVICE_URL=http://127.0.0.1:2041 copilot \
  --plugin-dir "$PWD/plugins/dutchmate" --disable-builtin-mcps \
  --allow-tool='dutchmate(get_status)' \
  --prompt 'Call DUTchMate get_status with no arguments and report the profile and connection state.'
```

Check the actual tool event against HTTP `/status`. For a marketplace-installed
copy, start the same check without `--plugin-dir` and keep the installed copy
enabled. The recorded probe used a scripted Anthropic-compatible loopback
provider and `COPILOT_OFFLINE=true`. [Copilot CLI model providers](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-llm-models)

## Recorded compatibility

Observations on 2026-11-28 used macOS 26.2 arm64, the workspace-installed
DUTchMate 0.2.0 launchers, and portable plugin 0.1.2 for the recorded bundle checks.

| Client and path | Observed result | Remaining checks |
|---|---|---|
| Codex app server `0.171.0-alpha.13.2`, bundled with VS Code Codex extension `26.1120.50957` | Local stdio listed all twelve tools. Direct `get_status` calls matched HTTP `/status` through both the standalone executable and the plugin's declared command. The repository marketplace returned `dutchmate@dutchmate-local`, both skills, and the bundled server name. | Interactive tool invocation, plugin installation and activation, and a call through the installed plugin. The app-server probe does not record the negotiated MCP revision. |
| Claude Code `2.1.332`, temporary CLI profile | `mcp add` saved the local registration. `mcp get` reported **Connected** and a stdio trace recorded MCP `2026-07-28` discovery and the exact catalog with Device Core offline. The headless loopback-provider probe made a service-backed `get_status` call, and Claude forwarded the matching result. | Tool invocation in an authenticated or interactive Claude Code session. |
| VS Code `1.148.0`, editor-managed registration | `code --add-mcp` persisted the expected stdio launcher and args in `User/mcp.json` in a fresh profile. | Live discovery and tool invocation in VS Code. The native Copilot harness has a separate configuration path and remains unverified. |
| OpenCode `2.4.2`, temporary project | `mcp add` saved a local entry in a separate probe. The configured project reached **connected** after startup. A stdio trace showed MCP `2026-07-28` discovery and the exact twelve-tool catalog with Device Core offline. The running OpenCode server's skill inventory found both skills via the configured checkout directory. | Service-backed tool invocation and interactive use. |
| GitHub Copilot CLI `1.0.117`, portable plugin | Both `--plugin-dir` and an installation from a temporary marketplace exposed all twelve DUTchMate tools to a scripted loopback model in a headless session. The client invoked `get_status` and forwarded the result matching Device Core's HTTP `/status`. Device Core remained available after exit. The marketplace install reported two skills. Direct local installation also worked and emitted a deprecation warning. | Interactive use with a live model, skill invocation, and [public catalog acceptance](#awesome-copilot-public-catalog). |
| Cursor | Vendor-documented registration paths are available in the setup guide. | Desktop registration, plugin installation, and tool calls remain unverified. |

The SDK tests cover the modern MCP `2026-07-28` baseline and legacy handshake
catalog discovery. Strict MCP Inspector discovery provides a second stdio check.
The automated plugin checks cover schemas, resolved checkout paths, and the
launcher from a relocated bundle. A previous Codex CLI `0.142.5` check parsed
temporary stdio settings. The earlier VS Code `1.141.0` registration and Inspector
evidence remain in the historical record.
[Adapter acceptance](specs/mcp_adapter_contract.md#test-and-acceptance-matrix)
[Historical evidence](development_history.md#mcp-v2-slice-5--scoped-external-acceptance-and-registration--2026-10-30)

The workspace Python SDK 2.0.0 also completed a live stdio status check in
legacy mode. It negotiated MCP `2025-11-25`, listed the twelve tools, and
returned the same `get_status` payload as the disconnected fixture's HTTP
`/status`. With Device Core stopped it still listed the tools and returned
`service_unavailable`. This observation covers the SDK client and protocol
version used in the check. [Python SDK protocol versions](https://py.sdk.modelcontextprotocol.io/protocol-versions/)

The pending VS Code and Claude Code interactive checks remain open.
[Issue #13](https://github.com/leonahi/DUTchMate/issues/13)

## Integration decisions

Keep the installed local stdio adapter and the Agent Plugins 1.0 bundle as the
shared paths. Use each client's registration and approval interface. A plugin
install, MCP Registry entry, or install link helps users discover the same
adapter. Device Core remains a separately started process in each case.

| Gap or option | Decision and condition for revisiting |
|---|---|
| **Client acceptance** | Prioritize native VS Code/Copilot and Cursor tool discovery and a read-only status call in the client. Codex installed-plugin activation, OpenCode service-backed invocation, and authenticated Claude Code remain distinct checks. Use the existing fixture before changing any tool or transport. |
| **Persistent plugin distribution** | Use Copilot's verified session-local route or persistent standalone MCP now. Copilot CLI 1.0.117 did not recognize the repository's Codex marketplace layout. Defer a second catalog while the existing [public marketplace route](specs/ci_packaging_distribution_contract.md#public-agent-plugin-distribution) can provide persistent plugin installs. |
| **Clients with skills but a different plugin format** | Reuse the [existing Agent Skills with standalone MCP](agent_plugin.md#reuse-the-workflow-skills-with-standalone-mcp). Add a generated manifest only when a named client or listing has a tested need for combined installation. Keep the MCP declaration and skill content in the canonical bundle. |
| **Older MCP clients and schema upgrades** | Let the Python SDK handle the existing handshake era and keep Agent Plugins 1.0 for the tools and skills already in use. Revisit a schema or protocol change when a named client and version show a failure in discovery, argument handling, or result delivery. [SDK protocol eras](https://py.sdk.modelcontextprotocol.io/protocol-versions/) · [Agent Plugins 1.0](https://agent-plugins.org/specification) |
| **Desktop MCP Bundle or editor extension** | A bundle could reduce installation steps for a named desktop audience that needs a bundled runtime. Defer an additional artifact and update path while the installed launcher, pinned runner, and client install flows cover the documented coding agents. [MCP Bundle format](https://github.com/modelcontextprotocol/mcpb) |
| **ACP and MCP Apps** | ACP connects editors to the coding agent, which can already consume DUTchMate over MCP. Reuse that registration when using an ACP client. Defer a tool UI until a defined workflow needs an interactive evidence view and the target client's rendering and approval behavior can be tested. [ACP and MCP](https://agentclientprotocol.com/get-started/related-protocols#model-context-protocol) · [MCP Apps](https://apps.extensions.modelcontextprotocol.io/api/documents/overview.html) |
| **Hosted or remote-only clients** | Keep local or self-hosted sessions where the adapter can reach Device Core. Revisit Streamable HTTP only for a named deployment that needs remote-only access and has an approved access-control and device-ownership design. [Transport contract](specs/mcp_adapter_contract.md#preserve-the-existing-transport-foundation) |

### Cross-agent registration automation

Defer a DUTchMate-managed registrar. The setup is one stdio entry per client
or workspace. VS Code's editor-managed and Cursor install links cover the
default release and service URL. For a custom launcher, service URL, or
version, the native CLI commands and configuration examples let users specify
the executable and arguments in the target environment. The portable plugin
carries the declaration for clients that support it. The MCP Registry provides
discovery metadata after publication. Client trust and tool approvals still
apply, and users start Device Core separately.
[Native install prompts](mcp_setup.md#open-a-native-install-prompt)
[Client setup](mcp_setup.md#register-with-your-agent)
[Agent Plugins MCP configuration](https://agent-plugins.org/plugin-authors/mcp-servers)

On 2026-11-28, fresh Claude Code `2.1.332` and Copilot CLI `1.0.117` profiles saved
an absolute launcher path containing spaces and a custom service URL. Each
preserved an unrelated entry and rejected a second add with the same name,
leaving the original entry in place. This check covered Claude Code's
project-scoped file and Copilot CLI's user configuration. OpenCode 2.4.2 uses
its JSONC configuration for the explicit protocol pin. The open acceptance
issue tracks host UI and tool calls. [OpenCode configuration](mcp_setup.md#opencode)
[Issue #13](https://github.com/leonahi/DUTchMate/issues/13)

A registrar could save repeated entry of the same command across several
clients. It would still need to select the correct profile, workspace, and
harness, resolve paths where each agent runs, and handle duplicate names,
updates, and partial failures while preserving unrelated settings. The
current evidence supports improving client acceptance before taking on that
maintenance. Revisit if a documented multi-agent or managed provisioning
workflow repeatedly hits a gap in the native paths. Start with a reviewable
snippet or explicit delegation to a supported client command.

## Plugin release checks

Agent Plugins 1.0 schema validation passed for both manifests. The two skills
passed Vally 0.20.0 spec and file-reference checks, using the same lint entry
point that Awesome Copilot's intake workflow uses. From the checkout root,
repeat that lint in a temporary installation.

```sh
plugin_source="$PWD/plugins/dutchmate"
plugin_probe_dir="$(mktemp -d)"
npm install --prefix "$plugin_probe_dir" --no-audit --no-fund @microsoft/vally@0.20.0
(
  cd "$plugin_probe_dir" || exit 1
  node --input-type=module - "$plugin_source" <<'JS'
import { runLint, LintConsoleReporter } from "@microsoft/vally";
const result = await runLint({ rootPath: process.argv[2] });
await new LintConsoleReporter({ verbose: true, stream: process.stdout }).report(result);
process.exitCode = result.passed ? 0 : 1;
JS
)
```

For a marketplace-install check, use a disposable Copilot profile with
`COPILOT_HOME` and `COPILOT_CACHE_HOME` under temporary paths. Put the extracted
directory in a temporary local marketplace and point its `marketplace.json`
entry to the directory using a relative `source`. Add that marketplace, install
`dutchmate@<marketplace>`, and check version and enablement with
`copilot plugin list --json`. Then run the [Copilot session check](#repeat-the-local-checks).
[Copilot CLI marketplace manifest](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-plugin-reference#marketplacejson)

Claude Code 2.1.332's local validator accepted the bare folder as components
without reporting the portable MCP entry. A temporary native manifest that
referenced `mcp.json` reported both skills and the stdio server. It was a format
probe. Claude Code installation and Anthropic's directory checks remain
unverified. [Public plugin distribution requirements](specs/ci_packaging_distribution_contract.md#public-agent-plugin-distribution)

### Awesome Copilot public catalog

**Externally blocked.** Public-catalog acceptance depends on maintainer
approval of Awesome Copilot issue #6660 and merge of the resulting listing PR.
On 2026-11-29, the issue was open with `ready-for-review`.
Hosted intake passed the manifest, skill lint, Copilot CLI install smoke test,
version, and ref/SHA checks for plugin v0.1.2 at
`b512740f682934ddbc5f4fb8213990fb015b2fa1`. The install smoke test used a
temporary catalog.
[Submission](https://github.com/github/awesome-copilot/issues/6660) ·
[Plugin release](https://github.com/leonahi/DUTchMate/releases/tag/dutchmate-plugin-v0.1.2) ·
[Hosted results](https://github.com/github/awesome-copilot/actions/runs/46302003467)

Copilot CLI `1.0.117` on macOS 26.2 arm64 recognized its built-in
`awesome-copilot` marketplace from a clean profile and refreshed it
successfully. Browse returned 234 entries with no `dutchmate` match, consistent
with the published manifest at the revision linked below. Installation exited
with code 1 and reported `Plugin "dutchmate" not found in marketplace "awesome-copilot"`.
The installed inventory had no DUTchMate entry. Public-catalog activation,
skill discovery, and tool calls could not proceed.
[Catalog snapshot](https://github.com/github/awesome-copilot/blob/14da220c79459f303e81750f2a3058b1396f2e70/.github/plugin/marketplace.json)

Repeat from a fresh directory with separate Copilot config and caches. Keep
this terminal for the runtime check if installation succeeds.
[Copilot CLI marketplace reference](https://docs.github.com/en/copilot/reference/copilot-cli-reference/cli-plugin-reference#copilot-plugin-marketplace-alias-marketplaces-subcommands)

```sh
copilot_catalog_probe="$(mktemp -d)"
cd "$copilot_catalog_probe" || exit 1
export COPILOT_HOME="$copilot_catalog_probe/profile"
export COPILOT_CACHE_HOME="$copilot_catalog_probe/cache"
export XDG_CACHE_HOME="$copilot_catalog_probe/runtime-cache"
copilot --version
copilot plugin marketplace list --json
copilot plugin marketplace update awesome-copilot
copilot plugin marketplace browse awesome-copilot --json |
  jq '[.[] | select(.name == "dutchmate")]'
copilot plugin install dutchmate@awesome-copilot
copilot plugin list --json |
  jq '[.[] | select(.name == "dutchmate")]'
```

Complete these checks after the public catalog contains the listing.

- [ ] Verify that the public entry pins the approved version, tag, and commit
  SHA. Confirm discovery through the built-in catalog and check that
  `dutchmate@awesome-copilot` installs with the expected version and is enabled.
- [ ] Run the [Copilot session check](#repeat-the-local-checks) without
  `--plugin-dir`, with the [published host v0.2.1](https://pypi.org/project/dutchmate/0.2.1/)
  on `PATH` and the [disconnected fixture](#start-a-disconnected-device-core-service)
  running separately. Verify both skills and all twelve tools.
- [ ] Compare the read-only `get_status` result with HTTP `/status`. Check that
  Device Core still answers after the Copilot session exits.

Interactive skill invocation and installation through the VS Code UI are
separate acceptance checks.

## Native registration evidence

The [install links](mcp_setup.md#open-a-native-install-prompt) use each vendor's
HTTPS handoff. On 2026-11-28, both links decoded to the documented local stdio
command with the exact DUTchMate `0.2.0` pin and default loopback service URL.

| Desktop client | Observed result | Remaining checks |
|---|---|---|
| VS Code Stable `1.148.0` | The HTTPS wrapper redirected to the expected desktop URI. Opening that URI in a fresh profile showed the DUTchMate command, arguments, and **Install** button. The profile had no saved MCP configuration before approval. A separate `code --add-mcp` check saved the decoded definition in a disposable profile. | Approval through the install view, live MCP startup, and a service-backed call from the editor. Native Copilot uses its own setup path. |
| Cursor | The HTTPS link served Cursor's handoff page. Its published generator and handoff use the documented native install route with a base64-encoded server definition. | Cursor desktop was unavailable. The install prompt, saved entry, and runtime remain unverified. |

The reviewed documentation for Codex, Claude Code, GitHub Copilot CLI, and
OpenCode directs users to settings, a configuration file, or a CLI for local
stdio registration. Use the [manual client instructions](mcp_setup.md#register-with-your-agent)
for those paths. [VS Code install URLs](https://code.visualstudio.com/api/extension-guides/ai/mcp#create-an-mcp-installation-or-lookup-url)
[Cursor install links](https://cursor.com/docs/mcp/install-links)

To repeat the preview check, open the link in a browser with a clean desktop
client profile. Compare the proposed name, command, and arguments with the setup
guide. Dismiss the prompt and check that the server list or configuration file
still has no `dutchmate` entry. To validate runtime too, reopen the prompt, choose
**Install**, then follow the [coding-agent check](#check-a-coding-agent). For the
published links, run the disconnected fixture on port `2040` and use that port
in the status comparisons.

When updating the install links, change the runner examples and both encoded
definitions together. The packaging tests compare the decoded payloads with
the documented command. Repeat the preview check in both editors.

## Package-runner evidence

On 2026-11-28, `uvx` from uv `0.10.2` and `pipx 1.7.1` with its pip backend
launched the published `dutchmate==0.2.0` from fresh caches on macOS 26.2 arm64.
Both used Python `3.14.3` outside the checkout with no DUTchMate install in the
runner environment. The independent Device Core fixture used DUTchMate `0.2.0`
from the workspace. [Published package](https://pypi.org/project/dutchmate/0.2.0/)

| Runner | Cold discovery | Warm discovery |
|---|---:|---:|
| `uvx --isolated --from dutchmate==0.2.0 dutchmate-mcp` | 3.07 s | 0.41 s |
| `pipx run --spec dutchmate==0.2.0 dutchmate-mcp` | 10.01 s | 0.46 s |

These are single-run observations. A warm `uvx --offline` run also passed in
0.37 s. Resolution selected all five DUTchMate distributions at `0.2.0` and
MCP SDK `2.3.0`, while the workspace lock used SDK `2.0.0`. Runtime caches
held the downloaded environments and the runners exposed no persistent
DUTchMate commands.

- Raw stdio checks received only JSON-RPC on stdout. Runner diagnostics went
  to stderr. Both runners exposed all twelve tools on MCP `2026-07-28` and
  returned a `get_status` payload equal to Device Core's HTTP `/status`.
- Closing stdin exited both launcher processes with code 0 and left Device
  Core responding. A separate PID-only `SIGTERM` check closed stdout with
  stdin held open on this host. Other client shutdown policies and platforms
  remain unverified. [MCP stdio shutdown](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/stdio#shutdown)
- Stopping Device Core while each adapter was still connected produced
  `service_unavailable` on `get_status`. Tool discovery remained available.
- The tested Codex app server also started both runners from cold caches,
  discovered all twelve tools, and made the matching service-backed call. The
  probe allowed 45 seconds for startup. Device Core still responded after the
  app server exited. Other coding clients have separate runner acceptance.
- MCP Inspector `2.13.0` passed strict tool discovery and the matching status
  call for both runners and for `uv tool run --offline` with the warmed uv cache.

### Repeat the runner checks

Start the [disconnected Device Core fixture](#start-a-disconnected-device-core-service).
Put one of the [runner registrations](mcp_setup.md#launch-with-a-package-runner)
under `mcpServers.dutchmate` in a temporary `mcp-runner.json` file, with
`"type": "stdio"`. Point its `--service-url` at the fixture. For an empty-cache
test, use a fresh `UV_CACHE_DIR` and `UV_TOOL_DIR` for uvx or a fresh `PIPX_HOME`
for pipx in that entry's `env` object. The published-index probes supplied
`--no-config --default-index https://pypi.org/simple` to uvx or
`--index-url https://pypi.org/simple` to pipx before the app name.

Run these Inspector checks with Node.js 22.19.0 or later.

```bash
npx @modelcontextprotocol/inspector@2.13.0 --cli \
  --config ./mcp-runner.json --server dutchmate --protocol-era modern \
  --method tools/list --strict
npx @modelcontextprotocol/inspector@2.13.0 --cli \
  --config ./mcp-runner.json --server dutchmate --protocol-era modern \
  --method tools/call --tool-name get_status
```

Compare the status with HTTP `/status` and check that Device Core still
responds after Inspector exits. Repeat with the same caches for a warm launch.
After stopping the fixture, repeat the tool call and check for
`service_unavailable`. The same local stdio entry can be used for the
[coding-agent check](#check-a-coding-agent).

## Registry launcher check

The [Registry manifest](../server.json) selects the package's same-named
`dutchmate` executable and passes `mcp` as its first argument. To verify the
launch for an exact public release, start the disconnected Device Core fixture
from the matching release and use the
[runner checks above](#repeat-the-runner-checks) with this `mcpServers.dutchmate`
entry. Replace `X.Y.Z` with the manifest's package version.

```json
{
  "type": "stdio",
  "command": "uvx",
  "args": ["dutchmate==X.Y.Z", "mcp"],
  "env": {"DUTCHMATE_SERVICE_URL": "http://127.0.0.1:2041"}
}
```

On 2026-11-28, the manifest-derived command `uvx dutchmate==0.2.0 mcp` ran
from a fresh PyPI cache with uvx `0.10.2` on macOS 26.2 arm64. It listed
all twelve tools and `get_status` matched the disconnected Device Core
fixture's HTTP `/status`. Closing the MCP client left the service responding.
With the fixture stopped, the same launcher listed the catalog and returned
`service_unavailable` for `get_status`. Registry ingestion and discovery were
pending publication at the time.
[Registry release requirements](specs/ci_packaging_distribution_contract.md#official-mcp-registry-preparation-and-release)

### Published Registry entry

On 2026-11-29, the official MCP Registry accepted
`io.github.leonahi/dutchmate` v0.2.1 from the tagged manifest. The public
exact-version, latest, and search endpoints returned the active listing and
matching metadata. Its package is `dutchmate==0.2.1` from PyPI, with `uvx` as the
runtime hint, `mcp` as the positional argument, and local `stdio` transport.
[Tagged manifest](https://github.com/leonahi/DUTchMate/blob/v0.2.1/server.json)
· [Published version](https://registry.modelcontextprotocol.io/v0.1/servers/io.github.leonahi%2Fdutchmate/versions/0.2.1)
· [Public search](https://registry.modelcontextprotocol.io/v0.1/servers?search=io.github.leonahi%2Fdutchmate&version=latest)

On macOS 26.2 arm64 with Python 3.14.3 and uvx 0.10.2, a fresh PyPI install
resolved all five public distributions to 0.2.1 and exposed all four commands.
The PyPI description contained the Registry ownership marker. All ten PyPI
file digests matched the retained release artifacts.
The launcher derived from the public Registry response discovered all twelve
tools and returned a `get_status` payload equal to the disconnected Device
Core fixture's HTTP `/status`. Device Core stayed running after the MCP client
exited. Named-client acceptance is recorded separately.
[PyPI release](https://pypi.org/project/dutchmate/0.2.1/)
· [Release checksums](https://github.com/leonahi/DUTchMate/releases/download/v0.2.1/SHA256SUMS)
· [Recorded client checks](#recorded-compatibility)
