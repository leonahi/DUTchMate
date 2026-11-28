# DUTchMate

DUTchMate connects coding agents to embedded devices through the Model Context
Protocol (MCP). It records UART evidence from a USB-to-UART adapter or an RP2350
Debug Helper. With the appropriate hardware and profile, the agent can send
firmware commands and use configured reset and boot controls.

## Install

Use Python 3.10 or newer on Linux or macOS. Choose one tool installer.

```sh
uv tool install dutchmate
```

```sh
pipx install dutchmate
```

This package installs the matching components and provides `dutchmate` (also
`dm`), `dutchmate-service`, and `dutchmate-mcp`. Run `dutchmate --help` to check
the installation.

Connect your adapter and start Device Core before making device calls.
[Device setup and quickstart](https://github.com/leonahi/DUTchMate#2-connect-your-device)

Register DUTchMate as a local stdio MCP server in your coding agent.
[MCP setup and compatibility](https://github.com/leonahi/DUTchMate/blob/main/docs/mcp_setup.md)

<!-- mcp-name: io.github.leonahi/dutchmate -->
