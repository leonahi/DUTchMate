# DUTchMate RP2350 Debug Helper Firmware

Phase 1B firmware target for the non-wireless Raspberry Pi Pico 2 with the
RP2350A MCU.

## Firmware behavior

The application owns the Revision A GPIO mapping, establishes startup safe
states, and exposes its initial USB CDC identity:

- `CTRL0` through `CTRL3` enables are inactive, so every DUT control is high
  impedance;
- UART and EVENT translator enables are inactive;
- `EVENT0` through `EVENT3` are inputs without internal pulls;
- EVENT interrupt capture is absent and `gpio_events` is not advertised;
- GP28/ADC2 has digital input/output and pulls disabled before releasing its
  pad-isolation latch; negotiated ADC2 observations report DUT_VIO;
- the development USB identity is VID/PID `2E8A:000A`, manufacturer
  `DUTchMate`, and product `Debug Helper`;
- the USB serial descriptor uses the stable board identifier supplied by
  Zephyr hardware information when available;
- DTR must remain asserted for 100 ms before one connection epoch starts; the
  firmware publishes USB carrier-ready state and emits the exact v1 `hello`
  first and once, while DTR loss forces the GPIO safe state;
- the portable UART RX core defines exactly 32,768 raw bytes and 2,048 timestamp
  descriptors, preserves FIFO ordering across wrap, and drops oldest data on
  byte or descriptor exhaustion;
- acquisition-interval high-water and loss counters plus bounded overflow-episode
  state feed the telemetry adapter;
- UART0 uses GP0/GP1 at 8N1 with no flow control. Every epoch starts at 460800
  for legacy v1 hosts. The first command may select a supported rate through
  `configure_uart`. The USB owner applies the rate and clears old observations
  before sending the acknowledgement, then drains new-rate observations;
- one RP2350 64-bit microsecond timer value is sampled for every UART RX
  interrupt callback, and all bytes drained by that callback retain it;
- at 921600 baud the host may opt into compact UART batches after the baud
  acknowledgement. The USB owner completes the opt-in acknowledgement first.
  Subsequent reads within one RX callback can share an observation because
  they already share that callback's timestamp. The owner groups adjacent
  observations without waiting for more data or crossing telemetry or loss
  markers. DTR loss resets the opt-in;
- UART RX and its bidirectional translator start only after the connection
  epoch's `hello`; DTR loss or a UART driver API fault stops RX, disables the
  translator, and discards retained bytes;
  positive line-error flags such as break or framing are cleared without
  ending the epoch so DUT reset cannot prevent later boot bytes from arriving;
- the sole CDC writer drains at most 1,024 raw bytes per v1 `uart` event,
  capped at 128 per event when batching. It preserves each callback timestamp
  and emits exact compact JSON with base64 payloads;
- the writer drains up to 32 immediately ready outputs per bounded batch and
  skips its 10 ms idle backoff while a full batch shows that output remains;
  at 230400 baud and above it batches complete NDJSON frames into bounded USB
  writes while preserving timestamps and order. DTR is checked during writes
  and again between batches;
- internal 64-bit observation sequences keep retained UART chunks and overflow
  episodes ordered without changing the v1 wire format.
- each closed overflow episode emits one exact v1 `buffer_overflow` record
  before any later UART data;
- a `buffer_status` snapshot is scheduled immediately after a negotiated cutover
  and every second thereafter, with at
  most one pending snapshot coalesced to the newest sample;
- UART, overflow, and status evidence share one sequence-ordered CDC writer;
  encoding and USB output remain outside the RX ring spinlock.
- the hardware-independent host-command framer retains at most 2,047 bytes,
  accepts exact 2,048-byte LF or CRLF frames, removes only one final CR, returns
  one frame at a time, and discards oversized input through LF before resuming.
- the portable v1 decoder validates command shapes, rejects extra or
  duplicate fields, enforces UART baud, CTRL, pulse, and base64 bounds, and produces typed
  command values without hardware side effects;
- exact compact success, timestamp, UART-acceptance, and bounded error response
  encoders validate wire limits, UTF-8 details, and JSON escaping.
- the hardware-independent control owner stores accepted electrical modes for
  `CTRL0` through `CTRL3`, applies active/idle behavior, runs wrap-safe bounded
  pulses, and cancels to high impedance on channel faults or epoch end;
- every driven transition disables output before changing data, then enables
  only the requested low/high drive; the Revision A adapter maps those ordered
  operations onto the fixed CTRL enable/data GPIO arrays;
- the portable UART TX owner copies exactly 1..1024 bytes, advances through
  partial FIFO fills, waits for physical completion, and terminalizes timeout,
  cancellation, or driver faults without retrying an ambiguous transmission;
- the RP2350 UART0 adapter preloads the TX FIFO and uses hardware threshold
  interrupts for refills. The command owner polls for the final stop bit after
  the last refill and applies a baud- and payload-dependent deadline;
- the hardware-independent command executor routes typed configure, state,
  pulse, and UART-send commands through the existing owners, permits exactly
  one command or response at a time, and emits the exact v1 response only after
  the requested operation reaches its defined completion point;
- epoch cancellation discards pending work and staged responses, cancels UART
  TX without retry, returns every CTRL channel to high impedance, and forgets
  accepted CTRL configuration;
- a dedicated CDC RX thread feeds bounded chunks into the framer and decoder,
  then applies backpressure through one statically allocated command slot;
- a higher-priority command/control thread owns the executor, CTRL state, pulse
  expiry, and UART TX completion while the main USB TX owner serializes complete
  responses with ordered evidence;
- command responses take priority before the next CDC evidence transfer;
  evidence observation ordering remains unchanged, and every epoch starts with
  `hello` before command ingress becomes active;
- one portable CDC TX owner copies each complete frame into a bounded
  1,536-byte staging buffer, advances only by exact driver FIFO acceptance,
  and acknowledges responses or evidence only after the full frame is
  accepted;
- the CDC driver's 2,048-byte TX FIFO holds the largest 1,536-byte encoded
  evidence frame and lets adjacent frames pack into continuous 64-byte
  full-speed USB transfers instead of forcing a completion at every frame's
  first packet boundary;
- the Zephyr CDC callback performs FIFO writes while the main USB TX owner
  starts, polls, and cancels frames. Zero, negative, or over-reported progress
  ends the epoch. The no-progress bound is 250 ms for hello and command responses
  at every rate, and for evidence except at 921600, where evidence has 750 ms.
  DTR loss discards staged suffix bytes without application-level replay;
- malformed, schema-invalid, and oversized frames produce one bounded existing
  v1 error; epoch end discards partial input, queued commands, and unsent
  responses.

### Historical build and USB startup checkpoint

The paragraph below retains the early build/USB observations and the remaining
work identified at that checkpoint. It is not a current progress summary;
later runs are recorded in [Enhanced HIL evidence](../../validation/phase1_enhanced_hil.md)
and current acceptance belongs only in [development status](../../../docs/development_status.md).

The command path now consumes live CDC input and shares the sole output owner
with evidence. Complete CDC-driver acceptance, mid-frame failure semantics, and
bounded output-drain pacing are target-build verified. On the Pico 2, macOS
accepted two consecutive DTR
epochs and received the complete 175-byte `hello` in 98 ms and 104 ms; the real
CLI then started and reported the Enhanced backend connected. Remaining UART,
electrical, load, and active-workflow reconnect behavior still requires HIL, so
the application is not yet accepted as a complete Enhanced Debug Helper.

## Revision A mapping

The devicetree overlay preserves the Pico GPIO mapping shared with the
[legacy EAGLE prototype](../../pcb/debug-helper/legacy-eagle/revision_a.md#101-phase-1-revision-a-raspberry-pi-pico-2-pin-assignment).
The [current KiCad design](../../pcb/debug-helper/rev-a/README.md) owns its
connector and component references; legacy harness pin numbers do not transfer.

| Function | Pico 2 GPIOs |
|---|---|
| UART translator enable | GP2 |
| CTRL0..CTRL3 enable | GP8, GP7, GP26, GP22 |
| CTRL0..CTRL3 data | GP9, GP10, GP20, GP21 |
| EVENT translator enable | GP11 |
| EVENT0..EVENT3 input | GP15, GP14, GP13, GP12 |

## Build

Run the build from a west workspace pinned to Zephyr 4.4.2 with SDK 1.0.1.
`west build` is unavailable from the DUTchMate repository itself unless that
repository is also inside a west workspace.

The hosted helper build applies [the Zephyr CDC bulk-IN patch](patches/zephyr-4.4.2-cdc-bulk-in.patch)
to Zephyr 4.4.2. It increases the software TX request to 512 bytes for
sustained 921600-baud acquisition. USB full-speed packet size stays at 64
bytes. Apply the patch once in a dedicated west workspace to reproduce that
build. A stock Zephyr build is suitable for development, with separate
throughput qualification.

The [Enhanced UART batching bench record](../../validation/enhanced_uart_batching_bench.md)
describes the candidate runs and remaining physical checks.

`PRODUCT_VERSION` is the authoritative Debug Helper product version. Release-grade
builds pass that value as `CONFIG_DUTCHMATE_FIRMWARE_VERSION`; it is independent
of the DUTchMate host-software version and Enhanced protocol version.

Zephyr 4.4.2 is the enforced minimum. Earlier releases leave RP2350 PL011 UART
error interrupts latched and can trap the MCU in an interrupt storm
([GHSA-36rp-2hcp-f5hv](https://github.com/zephyrproject-rtos/zephyr/security/advisories/GHSA-36rp-2hcp-f5hv)).
The firmware therefore retains UART error interrupt reporting and rejects an
affected Zephyr version at configure time.

```bash
repo_root=/absolute/path/to/DUTchMate
cd /absolute/path/to/zephyrproject
git -C zephyr apply "$repo_root/hardware/firmware/rp2350_debug_helper/patches/zephyr-4.4.2-cdc-bulk-in.patch"
.venv/bin/west build \
  -b rpi_pico2/rp2350a/m33 \
  -s "$repo_root/hardware/firmware/rp2350_debug_helper" \
  -d "$repo_root/build/dutchmate-rp2350-debug-helper" \
  --pristine
```

The UF2 image is written to:

```text
/path/to/DUTchMate/build/dutchmate-rp2350-debug-helper/zephyr/zephyr.uf2
```

### GP28 sense-pin initialization

Every successful startup configures GP28/ADC2 (Pico physical pin 34) with digital
input, output and internal pulls disabled, then clears the RP2350 ISO bit.
The order matters: the pinned Zephyr `GPIO_DISCONNECTED` path programs the
controls while setting ISO, whose latches can retain the reset pull-down until
released. The [RP2350 datasheet §9.7](https://pip-assets.raspberrypi.com/categories/1214-rp2350/documents/RP-008373-DS-2-rp2350-datasheet.pdf?disposition=inline)
explains those latches. This initialization keeps the DUT_VIO divider unloaded.
ADC's default pinctrl state has zero pin groups: the pinned generic Pico pinctrl
would enable digital input and release ISO before applying its final flags.
Only the ordered safe GPIO path configures GP28; ADC selects analog channel 2
independently, leaving GP26 (CTRL2 enable) untouched.
A GPIO configuration error returns before ISO release.

#### Negotiated DUT_VIO observations

The report-only extension follows [the sensing contract](../../../docs/specs/dut_vio_sensing_contract.md).
Normal firmware advertises `power_sense`; `configure_power_sense` enables or
stops observations only after its complete ACK. An older host receives no new
frames. Epoch/DTR loss requires new negotiation. UART and control decisions
never depend on measured voltage.

The USB owner advances one asynchronous 12-bit ADC2 conversion per second with
a 20 ms deadline. A timed-out conversion keeps its static buffer until actual
driver completion, including across disable/reconnect. Late results are discarded.
Completion timestamps and UART observation barriers preserve source ordering.
ADC errors and saturation produce explicit observations with no voltage value.

`CONFIG_DUTCHMATE_ADC_REFERENCE_MV` defaults to 3300 (range 2500–3600), and
`CONFIG_DUTCHMATE_ADC_REFERENCE_MEASURED` defaults off. The integer divider
conversion is `(raw * reference_mv * 2 + 2048) / 4096`. A measured-reference
build requires retained measurement of ADC_VREF, physical pin 35, plus image
provenance. A measurement at pin 36 alone is insufficient. Nominal values are
approximate; software tests establish no accuracy tolerance.

For the physical campaign, retain source commit, firmware identity/image hash,
helper identity and reference provenance. At zero and approximately 1.8, 2.5,
3.3 and 5.0 V, measure actual DUT_VIO with the Fluke, then remove GP28 probes
before capturing ADC/mV observations with UART active. Use actual measured VIO,
not a PPK2 setpoint. Confirm the existing wiring and operator access before
flashing. Physical sensing validation and remaining board acceptance are separate.

#### Optional live pad-control readback

Normal builds use `prj.conf` without extra diagnostic configuration. The optional
`sense_state_probe.conf` enables default-off `DUTCHMATE_SENSE_PAD_REPORT`, which
reads pad 28 before each USB epoch starts UART acquisition. It reports
`sensepad-2-pXXXXXXXX` in the existing firmware identifier, where `XXXXXXXX` is
the raw eight-digit hexadecimal register value. Stack and pad reporting remain
separate diagnostics. There are no new protocol fields or commands.

Build from the same pinned west workspace/toolchain as above, with `repo_root`
set to the repository:

```bash
ZEPHYR_BASE=/path/to/zephyrproject/zephyr-4.4.2 west build \
  -b rpi_pico2/rp2350a/m33 \
  -s "$repo_root/hardware/firmware/rp2350_debug_helper" \
  -d "$repo_root/build/dutchmate-rp2350-gp28-safe-readback" \
  --pristine -- \
  "-DEXTRA_CONF_FILE=$repo_root/hardware/firmware/rp2350_debug_helper/sense_state_probe.conf" \
  '-DZEPHYR_MODULES=/path/to/zephyrproject/modules/hal/cmsis_6;/path/to/zephyrproject/modules/hal/rpi_pico' \
  "-DUSER_CACHE_DIR=$repo_root/build/zephyr-cache"
```

The image is at that directory's `zephyr/zephyr.uf2`. Relevant masks are
ISO=`0x100`, output-disable=`0x80`, input-enable=`0x40`, pull-up=`0x08` and
pull-down=`0x04`. Successful initialization leaves ISO/input/pull bits clear
and output-disable set; with the other reset controls retained, the expected
word is `0x92`. A register read alone is not an electrical acceptance result.

For reproduction of the earlier baseline and experimental pin modes, use the
[archived diagnostic source patch](https://github.com/leonahi/DUTchMate/blob/235a09dc945c5f44ef7663c88477d2e364fb393b/hardware/validation/evidence/20261119-gp28-diagnostic-sources.patch)
on the base commit recorded in its
[archive manifest](https://github.com/leonahi/DUTchMate/blob/235a09dc945c5f44ef7663c88477d2e364fb393b/hardware/validation/evidence/20261119-gp28-diagnostic-source-archive.json).
The temporary mode switches and their obsolete configuration files have been
removed from current firmware. Earlier UF2 hashes and measurements remain in
[manufactured-board evidence](../../validation/phase1_kicad_rev_a.md); current
progress and next actions belong only in
[development status](../../../docs/development_status.md).

### USB-only stack measurement build

The production image has no console. For Phase 1 ring-buffer acceptance, use
the opt-in `stack_probe.conf` build with Zephyr 4.4.2, SDK 1.0.1, and only the
CMSIS 6 and Pico HAL modules. Keep it in a separate build directory:

```bash
ZEPHYR_BASE=/path/to/zephyrproject/zephyr-4.4.2 west build \
  -b rpi_pico2/rp2350a/m33 \
  -s "$repo_root/hardware/firmware/rp2350_debug_helper" \
  -d "$repo_root/build/dutchmate-rp2350-stack-probe" \
  --pristine -- \
  -DEXTRA_CONF_FILE="$repo_root/hardware/firmware/rp2350_debug_helper/stack_probe.conf" \
  '-DZEPHYR_MODULES=/path/to/zephyrproject/modules/hal/cmsis_6;/path/to/zephyrproject/modules/hal/rpi_pico' \
  -DUSER_CACHE_DIR="$repo_root/build/zephyr-cache"
```

Flash the diagnostic UF2 externally. Its first epoch reports firmware
`stackprobe-1` and runs the normal v1 workload. When DTR drops after that epoch,
Zephyr's Thread Analyzer freezes all thread and ISR high-water readings. Each
later CDC epoch reports one reading in the valid `hello.firmware` field as
`stack-<index>of<count>-<name>-<used>-<size>`; those retrieval epochs do not
resample or add DUT UART evidence. After the final retrieval epoch closes, the
next workload epoch again reports `stackprobe-1` and can collect another profile.

Stop Device Core after each boot, 500 ms backpressure, and deliberate-overflow
profile so DTR drops, then collect the frozen readings before restarting it:

```bash
"$repo_root/.venv/bin/python" \
  "$repo_root/hardware/firmware/rp2350_debug_helper/tools/collect_stack_probe.py" \
  /dev/cu.usbmodem11201 \
  --uf2 "$repo_root/build/dutchmate-rp2350-stack-probe/zephyr/zephyr.uf2" \
  --out "$repo_root/build/stack-probe-boot.json"
```

Use a different output file for each profile. Retain the diagnostic UF2 hash,
stack sizes and used/free bytes, session IDs, host load, and any reset, USB,
or session failure in `hardware/validation/phase1_ring_buffer.md`. This image
enables thread monitoring and adds diagnostic RAM, so record its separate static
footprint and compare the margins against the normal image before closing the
32 KiB decision. The collector holds DTR low through port opening and input
flushing so the one-shot `hello` is not discarded.

For current no-stall synthetic profiles, enable TX in the DUT Profile and use
bounded Interact with explicit LF against the already-running Enhanced service:

```bash
"$repo_root/.venv/bin/dutchmate" interact SUSTAIN --line-ending lf --seconds 15

"$repo_root/.venv/bin/dutchmate" interact BURST --line-ending lf --seconds 15
```

These commands do not perform a host-stall experiment. Backpressure acceptance
still requires controlled, measured pauses and the recorded provenance below.
For a controlled host pause, use `tools/run_load_profile.py` with the local
service already running and `hardware.uart.tx_enabled = true` in its DUT Profile:

```bash
"$repo_root/.venv/bin/python" \
  "$repo_root/hardware/firmware/rp2350_debug_helper/tools/run_load_profile.py" \
  SUSTAIN --stall-ms 250 --out "$repo_root/build/sustain-pause-250.json"
```

The runner starts a 15-second capture, sends `SUSTAIN` or `BURST` once with
explicit LF, and pauses/resumes the service PID recorded in `.dutchmate`.
It records measured pause duration and both CLI results; a rejected send or
failed capture exits nonzero. It does not override TX policy. A successful exit
alone does not establish byte/sequence/checksum or loss acceptance; inspect the
session evidence against the profile criteria. Historical load/stack measurements
remain unchanged; updating the runner does not establish fresh physical validation.

Keeping the build at this repository-relative path also supplies the
`compile_commands.json` used by the root `.clangd` configuration. After the
first build, restart the clangd language server in VS Code so Zephyr headers,
generated devicetree macros, and target compiler flags are recognized.

Release builds set `CONFIG_DUTCHMATE_FIRMWARE_VERSION` from `PRODUCT_VERSION`.
Development and diagnostic identifiers remain limited to 1..64 bytes made from
ASCII letters, digits, `.`, `_`, `+`, and `-`. Production builds must also set
`CONFIG_DUTCHMATE_PRODUCTION_BUILD=y` and override both
`CONFIG_CDC_ACM_SERIAL_VID` and `CONFIG_CDC_ACM_SERIAL_PID` with an assigned
pair. A production build that retains `2E8A:000A` fails at compile time.

### Historical build-evidence scope

The following scope statement records the early build/USB checkpoint, not the
latest HIL disposition or acceptance of manufactured KiCad Rev-A hardware:

This build proves compilation, identity configuration, bounded command ingress,
command/control and USB-writer ownership, explicit CDC FIFO-acceptance logic,
epoch/control/UART TX logic, and devicetree mapping. USB enumeration, complete
multi-packet `hello` delivery, consecutive idle connection epochs, and real CLI
startup are verified on the Pico 2. Complete-write timing during physical
disconnect, active-workflow reconnect, UART TX completion, CTRL electrical
sequencing, startup voltage, translator-disable, and EVENT input state remain
Revision A prototype HIL checks defined by the approved firmware architecture.

## Hardware-independent verification

From the DUTchMate repository root, run:

```bash
uv run pytest -q tests/hardware/rp2350_debug_helper
```

The suite compiles the portable C modules with strict host-compiler warnings
and exercises these boundaries without Zephyr or a connected board:

| Boundary | Test coverage |
|---|---|
| Device identity and exact protocol output | `test_hello.py`, `test_uart_event.py`, `test_telemetry.py`, `test_command_response.py` |
| NDJSON framing, command validation, and bounded ingress | `test_ndjson_framer.py`, `test_command_decode.py`, `test_command_ingress.py` |
| RX adapter line-error recovery, ring ordering, loss accounting, and telemetry scheduling | `test_uart_rx_adapter.py`, `test_uart_rx_ring.py`, `test_telemetry.py` |
| CTRL transitions, pulses, command execution, and UART TX state | `test_control_state.py`, `test_command_executor.py`, `test_uart_tx_state.py` |
| Connection epochs, bounded output draining, and complete CDC frame acceptance | `test_connection_epoch.py`, `test_output_drain.py`, `test_cdc_tx_state.py` |

The target build verifies Zephyr adapter integration, compile-time devicetree
mapping checks and static allocation. Host-compiled tests establish no physical
UART, voltage, sequencing or signal-integrity result. Existing physical results
remain scoped to their recorded fixture/build in the validation records;
current-board acceptance requires the manufactured KiCad campaign under
[Phase 1 sections 34–35](../../../docs/specs/phase1_implementation_spec.md#34-phase-1b-done--enhanced).
EVENT pins remain safely initialized and reserved, with no capture implementation
or advertised capability. GP28 observations establish no physical calibration
or acceptance of TMUX2819 isolation beyond the recorded electrical evidence.

## Licensing

DUTchMate-authored firmware and supporting tools use the
[MIT License](../../../LICENSE). Zephyr and other third-party components
retain their respective licenses; see the
[repository scope](../../../LICENSE.md) and
[third-party notices](../../../THIRD_PARTY_NOTICES.md).
