<p align="center">
  <img
    src="assets/branding/dutchmate_banner_logo.svg"
    alt="DUTchMate"
    width="600"
  />
</p>

# DUTchMate

Your coding agent can read and change your firmware. Then you run it on the board. Did the device answer a diagnostic command? Did the intermittent fault come back? Did the fix work? Answering those questions often means switching to a serial terminal, operating the board yourself, and copying the results back into chat. Important output can arrive between checks.

**DUTchMate gives you and your coding agent a shared way to see what your embedded device is doing and interact with it.** It records serial output while connected and lets you send firmware commands and observe what happens next. With the Debug Helper, you can also use configured reset and boot controls. You can investigate faults, test firmware behavior, and verify changes using evidence from the board.

```mermaid
flowchart LR
    Agent["Coding agent"] <-->|MCP| DutchMate["DUTchMate service"]
    CLI["Developer CLI"] <--> DutchMate
    DutchMate <-->|USB| Adapter["UART adapter or Debug Helper"]
    Adapter <-->|UART| Board["Embedded device"]
```

DUTchMate runs locally. Your coding agent connects over Model Context Protocol
(MCP) and keeps using its usual model.

## 1. Install DUTchMate

On Linux or macOS with **Python 3.10+**, install DUTchMate with either `uv` or
`pipx`. The package includes the CLI, the local service that talks to your
board, and the MCP launcher for your agent.

### With uv

```bash
uv tool install dutchmate
```

### With pipx

```bash
pipx install dutchmate
```

If your shell cannot find `dutchmate`, run `uv tool update-shell` or
`pipx ensurepath` for the installer you used, then reopen your terminal.

[PyPI package](https://pypi.org/project/dutchmate/) ·
[Release notes and upgrades](https://github.com/leonahi/DUTchMate/releases/latest) ·
[Run from a checkout](docs/developer_guide.md#local-setup)

## 2. Connect your device

Run the following commands from your firmware project directory.

| If you want to… | Use |
|---|---|
| Read logs and optionally send firmware commands | **Basic** with a TTL USB-to-UART adapter |
| Do the same and add configured reset, boot, or GPIO control | **Enhanced** with the RP2350 Pico 2 Debug Helper |

### Basic

Connect the adapter to your board's UART and plug it into your computer. Run
`dutchmate devices --all` to find the adapter's serial port. Replace
`YOUR_UART_PORT` with that path and use your firmware's UART baud rate in
place of `115200` if it differs.

```bash
dutchmate start --backend basic --serial-port YOUR_UART_PORT --baudrate 115200
```

### Enhanced

Connect the Debug Helper to your computer over USB and wire it to your board
using the pinout for your hardware.
[KiCad Rev-A connector](hardware/pcb/debug-helper/rev-a/README.md#dut-connector-and-interface-requirements)

DUTchMate can detect a single Debug Helper automatically. If you have more
than one, select the helper's USB serial port with `--serial-port`. The default
board UART rate is 115200. If your board uses another rate or you're using
legacy helper firmware, check the baud-rate settings before starting.
[Enhanced UART settings](docs/developer_guide.md#start-the-device-core-service)

```bash
dutchmate start --backend enhanced
```

### See your first UART logs

After starting either setup, run `dutchmate status` and look for
`Connection: connected`. Then open the live log view.

```bash
dutchmate status
dutchmate follow
```

`dutchmate follow` displays new output as the board sends it. If the board is
idle, trigger an action that normally produces a log. Once you see output,
press **Ctrl+C** to close the view. DUTchMate keeps recording for your agent.

## 3. Connect your coding agent

Add the `dutchmate-mcp` launcher to your coding agent as a local MCP server.
Keep the service from step 2 running while you use the agent.
[Setup for Codex, Claude Code, VS Code, Cursor, and OpenCode](docs/mcp_setup.md#register-with-your-agent)

Once the DUTchMate tools appear, give your agent a first task.

> Call DUTchMate's `get_status` tool. If the device is connected, use
> `get_recent_logs` to show me the latest UART output.

### Optional agent skills

The DUTchMate plugin bundles MCP registration and two skills for coding agents
that support Agent Plugins. The skills guide the agent through common workflows
using DUTchMate's MCP tools.

- **`operate-dutchmate`** helps the agent check the device connection, collect
  UART output, and use configured controls.
- **`investigate-debug-session`** helps the agent review recorded evidence and
  explain its findings before proposing firmware changes.

[Set up the DUTchMate agent plugin](docs/agent_plugin.md)

## 4. Start debugging

DUTchMate records UART output while its service holds the device connection.
Your agent can watch new logs or read output that arrived before you asked.

```mermaid
flowchart LR
    Board["Board emits UART output"] --> Capture["DUTchMate records it"]
    Capture --> Live["Agent watches new logs"]
    Capture --> Recent["Agent reads recent logs"]
```

### Investigate an intermittent fault

> I reproduced the fault a minute ago. Find the relevant UART output, show me
> the lines that support your diagnosis, and point me to the firmware code worth
> checking.

### Check a firmware command

Enable UART transmit in your device profile. Use `interact` to send a command
your firmware supports and capture the UART output for a set time or until an
expected message appears.
[Enable UART transmit and try a command](docs/developer_guide.md#continuous-evidence-through-the-cli)

### Verify a fix on the board

Run the same check before and after flashing with your usual tool. Ask your
agent to compare the recorded output from both runs against the behavior you
expected. With the Debug Helper, you can configure the pins for reset or boot
mode and use those actions as part of the check.
[Review sessions and hand the port to a flash tool](docs/developer_guide.md#continuous-evidence-through-the-cli) ·
[Configure reset and boot](docs/specs/phase1_implementation_spec.md#63-phase-1-profile-shape)

When you're finished, stop the service.

```bash
dutchmate stop
```

## Further information

- [Configuration and CLI workflows](docs/developer_guide.md) — also run `dutchmate --help`.
- [MCP setup and troubleshooting](docs/mcp_setup.md) and [native install prompts](docs/mcp_setup.md#open-a-native-install-prompt).
- [Build the Debug Helper firmware](hardware/firmware/rp2350_debug_helper/README.md#build).
- [Milestone overview and validation boundaries](docs/development_status.md).
- [Contributing](CONTRIBUTING.md) and the [documentation index](docs/README.md).

## Licensing

Software, firmware and documentation use the [MIT License](LICENSE), unless
otherwise noted. DUTchMate-authored hardware design files under `hardware/pcb/`
use [CERN-OHL-P-2.0](LICENSES/CERN-OHL-P-2.0.txt), subject to the exceptions in
[LICENSE.md](LICENSE.md). Third-party assets retain their existing terms, as
documented in the [third-party notices](THIRD_PARTY_NOTICES.md).

The DUTchMate name, logo and branding are excluded from these grants; they do
not authorize presenting derivative products as official DUTchMate products.
Contributions require DCO 1.1 sign-off; see [CONTRIBUTING.md](CONTRIBUTING.md).
