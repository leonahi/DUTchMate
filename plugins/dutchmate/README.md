# DUTchMate agent plugin

Inspect UART logs and session evidence from an embedded device and use
configured device controls. The bundle provides the `operate-dutchmate` and
`investigate-debug-session` skills and a local stdio MCP registration.

## Set up the host

Use a local agent session on Linux or macOS. Install the DUTchMate host package
and start Device Core from your terminal. The skills target the twelve tools
available in DUTchMate host 0.2.0. [Install and start DUTchMate](https://github.com/leonahi/DUTchMate#1-install-dutchmate)

The agent launches `dutchmate mcp` from its own `PATH`. Device Core runs
independently and listens on `http://127.0.0.1:2040` by default. For a different
address, set `DUTCHMATE_SERVICE_URL` in the MCP process environment if your client
supports it, or use the standalone configuration in the setup guide.

## Verify and use

Enable the plugin in your client and use one DUTchMate registration. Ask the
agent to call `get_status` and compare its response with `dutchmate status`.
Check that both skills are available before using them in a debugging session.
[Plugin installation and troubleshooting](https://github.com/leonahi/DUTchMate/blob/main/docs/agent_plugin.md)

The bundle is distributed under the [MIT license](LICENSE).
