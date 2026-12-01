# Developer Guide

> Scope: workspace layout, local development, package boundaries, and contribution patterns.

This guide is for contributors working on the current Python repository. Target
Phase 1 behavior is defined in `docs/specs/phase1_implementation_spec.md` rather than
repeated here.

## Workspace

DUTchMate uses a `uv` workspace with one root lockfile. This keeps the core,
CLI, service, MCP, and Debug Agent packages independently testable while the
public aggregator owns the normal executable surface. Run package entrypoints
from the repository root.

```text
apps/
  cli/             Human CLI implementation and HTTP client.
  service/         Local FastAPI Device Core Service.
  mcp_server/      MCP stdio delivery adapter.
  debug_agent/     Optional bounded evidence assembly and analysis adapters.

core/
  src/             Reusable Python library.

packages/
  dutchmate/       Public executable composition.

plugins/
  dutchmate/       Portable local MCP registration and workflow skills.

hardware/
  firmware/        RP2350/Pico 2 Zephyr firmware location.
  protocol/        Versioned wire schemas and examples.
  pcb/             Current KiCad source and preserved legacy EAGLE design.
  validation/      Hardware acceptance records and unrun templates.

docs/              Architecture, guides, status/history and release notes.
  specs/           Product requirements, behavior and acceptance contracts.
  plans/           Implementation plans and historical migration references.

tests/
  unit/            Core and cross-package unit tests.
  architecture/    Dependency-boundary contracts.
  hardware/        Host-compiled firmware checks, without live hardware.
  packaging/       Distribution and release contracts.
  support/         Shared fake backends, evidence and integration fixtures.
```

Python packages:

| Path | Package | Purpose |
|---|---|---|
| `packages/dutchmate/` | `dutchmate` | Public executable ownership for the five-distribution host release. |
| `core/` | `dutchmate-core` | Protocol, capture, GPIO, sessions, runtime, and workflows. |
| `apps/cli/` | `dutchmate-cli` | Human-facing HTTP client and process commands. |
| `apps/service/` | `dutchmate-service` | FastAPI service and selected-serial ownership. |
| `apps/mcp_server/` | `dutchmate-mcp-server` | MCP `2026-07-28` stdio delivery adapter and Device Core HTTP client. |
| `apps/debug_agent/` | `dutchmate-debug-agent` | Optional bounded Debug Agent context, local Ollama adapter, and reviewed analysis CLI; no provider enabled by default. |

See `docs/software_architecture.md` for module ownership and data flow.

## Local Setup

Requirements are Python 3.10+ and `uv`.

```bash
uv sync --all-packages
uv run pytest
uv run ruff check .
```

Run package commands from the repository root:

```bash
uv run --package dutchmate dutchmate --help
uv run --package dutchmate dutchmate-service --help
uv run --package dutchmate dutchmate-mcp --help
uv run --package dutchmate-debug-agent dutchmate-debug --help
```

The final command is a workspace-development interface. The Debug Agent is
tested in normal CI but is not a dependency, extra, command, or artifact of the
public host release. Public Debug Agent distribution remains deferred; see
[milestone overview](development_status.md) for the approved next-release scope.

To analyze a completed schema-v1 session with a locally running Ollama model,
first review the manifest returned by `preview`. Then pass its
`manifest_digest` to `analyze` using the same arguments. Both commands read
selected sessions through `SessionStore`; `preview` does not call the model.
New Device Core recordings are schema v2. The Debug Agent explicitly rejects v2
with `unsupported_session_schema`; full v2 evidence packaging is separate Phase 4
work. Use the service/CLI evidence APIs for v2 sessions. Legacy fixture generation
lives only in `tests/support`, outside all packaged source roots.


```bash
uv run --package dutchmate-debug-agent dutchmate-debug preview \
  --session-id SESSION_ID --provider ollama --model MODEL_ID
uv run --package dutchmate-debug-agent dutchmate-debug analyze \
  --session-id SESSION_ID --provider ollama --model MODEL_ID \
  --approved-digest MANIFEST_DIGEST
```

Use `--session-root` for a nondefault session directory, repeat `--session-id`
for additional sessions, and pass `--context-file` only for an explicit,
validated Coding Agent context JSON package. A changed session or model
requires a new preview. Ollama is reached at `http://127.0.0.1:11434`; remote
URLs are rejected by the adapter. Analysis failures return an error without a
partial report or provider fallback.
The adapter requests an 8,192-token context, disables model thinking, and caps
generation at 2,048 tokens; responses stopped by that cap are rejected as
incomplete. Choose a local model that supports Ollama structured output and
fits the selected evidence within that context.

`dutchmate-debug` is a host-facing workspace CLI, not an MCP server. A coding
agent in VS Code, Claude Code, or another terminal-capable development host may
invoke it directly from the checkout; there is no host-specific Debug Agent
registration. Ollama is optional for the rest of the coding workflow: `preview`
does not contact it, and the coding agent may skip `analyze` when no local model
is installed. MCP registration exposes Device Core tools independently of
Debug Agent analysis.

### Start the Device Core Service

Start and inspect the current local service:

```bash
uv run --package dutchmate dutchmate start --backend enhanced
uv run --package dutchmate dutchmate status
uv run --package dutchmate dutchmate stop
```

`dutchmate start` requires `--backend basic|enhanced` or `[backend].mode`.
Basic also requires an explicit/configured serial port and opens it directly as
validated 8-N-1 UART without waiting for a DUTchMate `hello`. Enhanced accepts
an explicit port or auto-selects one metadata-hinted DUTchMate candidate;
multiple candidates require an explicit port, while no candidate starts the
service disconnected in Enhanced mode.

Enhanced resolves the DUT-facing rate from `--baudrate`, then
`[hardware.uart].baudrate`, then 115200. Keep `baudrate = 460800` in the profile
or pass `--baudrate 460800` when using a legacy helper or a 460800 DUT.
This selection retains the original helper handshake. All other supported
rates require configurable helper firmware and fail acquisition if the helper
cannot apply the rate. `dutchmate status` reports the resolved profile and the
applied UART configuration separately. Stop and start the service to change
baud. When `stop` reports that the process is still shutting down, the PID
guard rejects overlapping starts until that process exits. See the
[complete rate list and acceptance criteria](specs/phase1_implementation_spec.md#72-enhanced-uart-settings).

Use `uv lock` after dependency declarations change. Commit the shared
`uv.lock` update with those declarations.

### Register MCP with a coding agent

Use the [MCP setup guide](mcp_setup.md) to register the installed or workspace
launcher, make a read-only test call, and check the recorded compatibility scope.

### Optional: Graphify hooks

Graphify integration is local developer tooling. To enable its optional hook,
copy `.codex/hooks.example.json` to `.codex/hooks.json` and ensure `graphify`
is available on `PATH`. The local file is intentionally ignored because hook
configuration may depend on each developer's machine.

Generated `graphify-out/` content is also local and untracked. Run
`graphify update .` to regenerate the lightweight structural/code graph. For a
full graph that semantically extracts documentation, papers, or images, use the
installed Graphify skill or run `graphify extract .` followed by
`graphify cluster-only .` with the required model backend configured.

## Continuous evidence through the CLI

The connected service starts recording before the first operation. Enable TX
explicitly in `[hardware.uart]` with `tx_enabled = true` before using send,
Interact, or console. Select one Basic or Enhanced backend; both share this flow:

```bash
uv run --package dutchmate dutchmate start --backend basic --serial-port /dev/cu.EXAMPLE
uv run --package dutchmate dutchmate status
uv run --package dutchmate dutchmate monitor --seconds 0.5
uv run --package dutchmate dutchmate monitor --until READY --timeout 5
uv run --package dutchmate dutchmate send PING --line-ending lf
uv run --package dutchmate dutchmate send --data-b64 AP8=
uv run --package dutchmate dutchmate interact INFO --line-ending lf --until 'DMF/1 INFO' --timeout 5
uv run --package dutchmate dutchmate follow
uv run --package dutchmate dutchmate console --line-ending lf
uv run --package dutchmate dutchmate sessions
uv run --package dutchmate dutchmate session SESSION_ID
uv run --package dutchmate dutchmate logs --session SESSION_ID --last 100
uv run --package dutchmate dutchmate release
# Run and close the external same-port tool, then:
uv run --package dutchmate dutchmate reacquire
```

Use `--backend enhanced` with the Debug Helper path for Enhanced. Configure
generic CTRL channels with host-side roles before Control:

```bash
uv run --package dutchmate dutchmate gpio mode CTRL0 reset RESET_N --mode open_drain --active-level low
uv run --package dutchmate dutchmate gpio mode CTRL1 boot BOOT0 --mode push_pull --active-level high --idle-level low
uv run --package dutchmate dutchmate dut boot-mode normal
uv run --package dutchmate dutchmate dut reset --pulse-ms 100
uv run --package dutchmate dutchmate logs --session SESSION_ID --last 100
```

A later Monitor starts at its own cursor; boot bytes already recorded by reset
are retrieved from the session/evidence cursor. Capture/wait commands and
`/dut/capture`/`/dut/wait-pattern` are intentionally thin Monitor aliases, without
separate session ownership, reconnect, or acquisition behavior. TX has no force
option or implicit LF. Follow/console detach without stopping acquisition.
Release closes ownership and records an observation gap; close the external tool
before reacquiring. Rollover links sessions while acquisition continues.

`GET /dut/evidence` without a cursor attaches at the current tail. Save its
`next_cursor` before Control/TX to retrieve subsequent exact bytes and audited
markers; page it again until caught up. Session list/detail and logs can retrieve
older retained evidence. An expired cursor is explicit and never jumps silently.

Historical hardware records describe their recorded firmware and schema-v1
commands. For current acceptance use specification sections 31–35, retaining
hardware/build identity, configuration, session IDs, raw bytes, and measured
loss/provenance.
Historical `accepted_32k` evidence remains scoped to its actual measurements.

## Package Boundaries

- `packages/dutchmate` is the public composition root. It may import delivery
  entry APIs to expose commands, but it does not own Device Core or hardware
  behavior.
- `core` contains reusable protocol, capture, GPIO, workflow, runtime, and
  session logic. It must not import CLI, service, MCP, or AI packages.
- `apps/service` composes `core`, owns the selected serial connection, and
  exposes HTTP. Endpoint handlers remain thin.
- `apps/cli` calls the service over HTTP and launches the separately packaged
  MCP executable without importing it. It must not own serial transport.
- `apps/mcp_server` calls the same service over HTTP. It must not own
  serial transport, session persistence, or AI logic.
- `apps/debug_agent` assembles bounded native session context through `core`
  query APIs. Provider adapters stay in this package and are disabled by
  default; Device Core does not depend on it.
- `hardware/protocol/v1` is the Enhanced firmware/host wire contract. Its
  schemas, examples, parser/encoder models, tests, and firmware change together.

## Adding A Service Endpoint

1. Add or extend core behavior under `core/src/dutchmate_core/`.
2. Cover deterministic behavior with core unit tests.
3. Add request/response models in
   `apps/service/src/dutchmate_service/schemas.py`.
4. Register the route in `apps/service/src/dutchmate_service/app.py`.
5. Map expected failures in `apps/service/src/dutchmate_service/errors.py`.
6. Add service tests under `apps/service/tests/`.
7. Update affected contracts and record implementation/validation in the PR
   linked to its issue.

Validation order and state transitions belong in core. Service handlers own
HTTP serialization, not a parallel behavior implementation.

## Adding A CLI Command

1. Add an HTTP helper in `apps/cli/src/dutchmate_cli/client.py`.
2. Add focused output formatting in the relevant CLI module.
3. Register the Typer command in `apps/cli/src/dutchmate_cli/main.py`.
4. Add CLI/client tests under `apps/cli/tests/`.
5. Update affected contracts and record implementation/validation in the PR
   linked to its issue.

Preserve service errors. When the service is unavailable, commands fail with:

```text
Error: Device Core Service is not running. Run 'dutchmate start' first.
```

## Protocol Changes

Update these as one coherent change:

- `hardware/protocol/v1/*.schema.json`
- `hardware/protocol/v1/examples/*.json`
- `core/src/dutchmate_core/device_connection/messages.py`
- `core/src/dutchmate_core/device_connection/parser.py`
- `core/src/dutchmate_core/device_connection/commands.py`, when commands change
- protocol parser, encoder, and canonical-example tests
- Debug Helper firmware handling and host-compiled firmware tests

Do not accept fields in code that are absent from schemas and examples. The
canonical Enhanced receive capability is `uart_receive`; do not reintroduce a
legacy wire alias. The canonical Enhanced control actions are `pulse_control`
and `set_control_state`; do not reintroduce role-specific wire actions.
`configure_gpio_mode` carries only channel and electrical behavior; keep host
role and DUT-signal metadata out of firmware commands.

## Testing

Use focused tests while developing, then run the full suite:

```bash
uv run pytest tests/unit/protocol
uv run pytest tests/unit/uart_capture tests/unit/log_processing
uv run pytest tests/unit/session_store tests/unit/workflows tests/unit/runtime
uv run pytest apps/service/tests
uv run pytest apps/cli/tests
uv run pytest apps/mcp_server/tests
uv run pytest
```

For CLI-visible behavior, expected coverage is core unit behavior, service
request/response and error mapping, and CLI request/formatting behavior.
Hardware smoke tests validate physical integration after deterministic behavior
passes through fake backends.

## Documentation

- `README.md` is the short repository entry point.
- [CONTRIBUTING.md](../CONTRIBUTING.md#issues-and-pull-requests) defines the shared
  issue/PR workflow. Issues own tasks and blockers; PRs record implementation and
  validation, with links to durable evidence.
- `docs/development_status.md` is a milestone/acceptance overview, updated when
  scope or milestone acceptance changes, not for every PR.
- `docs/development_history.md` is a frozen pre-tracker archive. Preserve its
  historical evidence and links; do not add routine development-slice entries.
- `docs/specs/` owns product requirements, subsystem contracts and acceptance
  criteria. Reference those documents rather than restating their content.
- `docs/software_architecture.md` owns code structure and dependency decisions.
- `docs/plans/` contains temporary implementation aids and explicitly historical
  references. Task ownership/progress belongs in issues, not a second queue here.
- Release notes own user-visible changes; `hardware/validation/` retains actual
  measurements and acceptance evidence.
- Keep links and protocol examples valid when moving or renaming content.


## Reading DUT_VIO status

`dutchmate status` displays the helper's optional, report-only voltage estimate,
reference provenance and age since host receipt. HTTP `/status` and MCP
`get_status` expose the same `dut_vio` object, including the original sample and
its durable session/segment/evidence reference. No additional serial port is opened.

A supported helper is enabled after startup control configuration and again for
each physical reconnect/reacquisition. An older helper reports `unsupported`.
No sample, explicit setup rejection, ADC error and saturation report `unavailable`.
A successful sample becomes `stale` after integer receipt age exceeds 3000 ms;
its public voltage is then null. Connection loss clears live sample references.
Receipt age does not guarantee physical measurement age when traffic is buffered.

Nominal reference readings are approximate. A measured reference label describes
ADC_VREF provenance rather than full calibration. The optional declaration
`hardware.dut_io_voltage` records the intended interface level. Enhanced startup
and GPIO control work when it is omitted; a supplied value is still validated
and is never populated or overwritten by sensing. See the
[sensing contract](specs/dut_vio_sensing_contract.md) for fields and physical validation.
