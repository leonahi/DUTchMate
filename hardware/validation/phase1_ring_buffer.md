# Phase 1 Ring Buffer Validation Record

> Historical measurements and decision for the fixture/builds identified below.
> `accepted_32k` does not transfer physical acceptance to manufactured KiCad Rev-A.
> See [Phase 1 section 4.1](../../docs/specs/phase1_implementation_spec.md#41-software-sequencing-and-hardware-acceptance-boundaries)
> and [development status](../../docs/development_status.md) for the separate current-board gate.

> Status: accepted_32k
> Scope: Phase 1B RP2350-based Raspberry Pi Pico 2 Debug Helper 32 KiB UART RX
> ring-buffer acceptance evidence.

> Sizing-document consolidation, 2026-11-26: the current criteria now live in
> [Phase 1 section 12.1](../../docs/specs/phase1_implementation_spec.md#121-uart-rx-buffering-and-acceptance).
> The historical measurements and decision below are unchanged; the original
> `docs/ring_buffer_sizing_plan.md` remains available in Git history.

## Decision State

The selected implementation baseline is 32 KiB. The reproducible Zephyr static
RAM report and ten-boot profile are recorded below. Initial dense and sustained
profiles exposed USB writer pacing, CDC staging, and host persistence limits;
bounded firmware draining, a frame-sized FIFO, and host evidence batching
corrected them. The no-stall, 100/250/500 ms backpressure, and corrected dense
deliberate-overflow profiles now pass their functional and accounting gates.
First runtime stack measurement found only 224 bytes free on the 4,096-byte CDC
RX stack. The corrected 5,120-byte stack retained at least 1,248 bytes free in
repeat boot, 504.049 ms backpressure, and deliberate-overflow HIL. All eight
thread/ISR stacks retained measured headroom. The 32 KiB ring meets the Phase 1
acceptance criteria; the remaining Phase 1B electrical and workflow gates are
tracked in `docs/development_status.md`.

This record must finish in exactly one state:

- `accepted_32k`: every acceptance criterion in
  `docs/ring_buffer_sizing_plan.md` passed with the 32 KiB baseline.
- `revised_with_evidence`: measurements required another size or policy, and
  the implementation/specification were updated together with the evidence.

## Fixture Identity

| Field | Result |
|---|---|
| Date/time | 2026-09-11 through 2026-09-15, Europe/Paris |
| Operator | User-assisted DUTchMate HIL session |
| Debug Helper platform | Raspberry Pi Pico 2, non-wireless, RP2350A |
| Debug Helper board revision | User-confirmed fully assembled Revision A translator prototype |
| DUT/fixture | Raspberry Pi Pico 1 running the opt-in 460800-baud Zephyr fixture recorded below |
| Host OS | macOS 26.2, build 25C56 |
| Zephyr version | 4.4.2 with SDK 1.0.1 |
| Zephyr board target | `rpi_pico2/rp2350a/m33` |
| Application commit | `52b27ab8cbd12fddec767e5f4f0ec0916b6acf04` |
| Build ID/configuration | `development`; pristine `prj.conf` build with recoverable positive UART line errors |
| Related DUTchMate session IDs | Listed with each HIL profile below |

## Runtime Stack Measurement Candidate — 2026-09-15

An opt-in USB-only measurement image target-builds under Zephyr 4.4.2 and
SDK 1.0.1 with `stack_probe.conf`. It enables Zephyr Thread Analyzer, stack
initialization, and thread names; it does not add a second USB interface or
change UART/status evidence during a workload epoch. When DTR drops, it freezes
thread and ISR stack high-water results for retrieval through subsequent valid
`hello.firmware` identifiers. The collector and procedure are in the Debug
Helper README. The first 4,096-byte CDC RX-stack image was flashed on 2026-09-15
and measured in the profiles below. Its source was working-tree code based on
`5618c591ea91f2fa17b420bdb05e7a05cfeda79b` with uncommitted diagnostic
instrumentation; the UF2 and configuration hashes identify the exact image.

| Measurement candidate | Result |
|---|---|
| UF2 | `build/dutchmate-rp2350-stack-probe/zephyr/zephyr.uf2`; 111,104 bytes; SHA-256 `e82ed2471d22f5af7af792a56c08cab43b40bc0ca0d6920bf098e535103ec138` |
| Build configuration | `build/dutchmate-rp2350-stack-probe/zephyr/.config`; SHA-256 `309b3ea7b3764f98d98ef57d7705237e0d2eb9ba0a1686ac780d0d0e33a76779` |
| ELF | `build/dutchmate-rp2350-stack-probe/zephyr/zephyr.elf`; SHA-256 `089ad0b93a7e459a3a0d05fc3757d99bf35faa6ab51cbba1a8ccc17b8176af38` |
| Static footprint | 55,520 bytes flash and 81,112 of 532,480 bytes RAM; 451,368 bytes RAM remain |
| Compared with normal image | The normal image target-builds from the same source at 52,100 bytes flash and 80,016 bytes RAM. Its UF2 SHA-256 `a1a3459994b29686b772fbc01f2ee2ecfbd0eb943d1e7e8353fd70077b488ae5` matches the earlier ignored normal build exactly. |

The first measurement image added 1,096 static RAM bytes. The flashed image
reported `stackprobe-1` and all five required capabilities. A USB CDC smoke
collection retrieved all eight expected thread/ISR stacks. The real boot,
500 ms backpressure, deliberate-overflow, and additional bounded 1,024-byte
UART-send probes then produced the following frozen high-water readings:

| Stack | Configured bytes | Boot used/free | 500 ms used/free | Overflow used/free | Max send used/free |
|---|---:|---:|---:|---:|---:|
| CDC RX | 4,096 | 3,872 / 224 | 3,872 / 224 | 3,872 / 224 | 3,872 / 224 |
| Command | 3,072 | 1,312 / 1,760 | 1,312 / 1,760 | 1,312 / 1,760 | 1,312 / 1,760 |
| Main | 2,048 | 820 / 1,228 | 820 / 1,228 | 820 / 1,228 | 820 / 1,228 |
| ISR0 | 2,048 | 240 / 1,808 | 240 / 1,808 | 240 / 1,808 | 240 / 1,808 |
| `usbd` | 1,024 | 516 / 508 | 516 / 508 | 516 / 508 | 516 / 508 |
| `sysworkq` | 1,024 | 360 / 664 | 360 / 664 | 360 / 664 | 360 / 664 |
| Pico UDC `usbd_50110000` | 512 | 192 / 320 | 192 / 320 | 192 / 320 | 192 / 320 |
| Idle | 320 | 48 / 272 | 48 / 272 | 48 / 272 | 48 / 272 |

| First-image profile | Session/evidence | Measured result |
|---|---|---|
| Representative boot | `20260915T185218Z-e090a9ff`; `build/stack-probe-boot.json`, SHA-256 `bdf94d66544748cfe5da316977436b90b6fb8d359898c833c3adf06bd712c936` | 63 raw bytes: reset `0x00` plus exact 62-byte `phase1-enhanced-460800-001` marker; 62-byte ring high-water; zero loss/overflow; one uninterrupted segment |
| 500 ms host backpressure | `20260915T185456Z-2de186ad`; `build/stack-probe-500ms.json`, SHA-256 `44500f5785348662d5b5c055d3cea2af2b0686d2072a040af448884597d458ac` | Monotonic 505.093 ms pause; exact 94,299 raw bytes and checksum, SHA-256 `efd834a49a58d2658dd2e4ca509fbdd677894242740b4c3391b5c2559eb8f4f8`; 131-byte ring high-water; zero loss/overflow; one uninterrupted segment; post-run host load 2.83/3.00/3.14 |
| Deliberate overflow | `20260915T185607Z-d8206665`; `build/stack-probe-overflow.json`, SHA-256 `267f24e6b24ba76e89b7dba4a6fd39946336ea0840a474fa3eefec6fcbe32f5a` | 19,694 retained + 23,387 explicitly dropped = exact 43,081-byte fixture output; six ordered overflow records; 6,084-byte ring high-water; END marker survived; visible `loss_reported`; one uninterrupted segment; post-run host load 4.10/3.35/3.26 |
| Maximum host payload | `build/stack-probe-max-send.json`, SHA-256 `04e0b5887625a7ef44b57f1da26b9d30fc23439355df42060c0866f17b9dc27d` | One 1,024-byte UART send completed; no capture session; CDC RX high-water unchanged |

The workload profiles reported no allocation failure, stack-overflow symptom,
watchdog reset, USB CDC failure, or session interruption. Nevertheless, the
CDC RX stack retained only 224 of 4,096 bytes (5.47%) even after the
maximum-payload probe. That is too narrow a margin for the final acceptance
claim. The fixed CDC RX stack has therefore been raised to 5,120 bytes; the
other ownership and protocol behavior remain unchanged. Both revised target
builds pass:

| Revised candidate | Result |
|---|---|
| Diagnostic UF2 | `build/dutchmate-rp2350-stack-probe-v2/zephyr/zephyr.uf2`; SHA-256 `3dd67569e0fda9042c72a96632a72a19626fdf55cc2cf01b3c6920565a6b3d66`; 111,104 bytes |
| Diagnostic ELF and config | ELF SHA-256 `d3a70e0cc1213981476aa7b809243411a2a08df04cc175899fe5168a38a0c569`; `.config` SHA-256 `309b3ea7b3764f98d98ef57d7705237e0d2eb9ba0a1686ac780d0d0e33a76779` |
| Diagnostic static RAM | 82,136 of 532,480 bytes, leaving 450,344 bytes |
| Normal UF2 | `build/dutchmate-rp2350-normal-v2/zephyr/zephyr.uf2`; SHA-256 `5a706740df03b046cbbbee68c2b6668b33cbabee06e08003edb16f21060c8819` |
| Normal static RAM | 81,040 of 532,480 bytes, leaving 451,440 bytes |

The revised diagnostic image was flashed to the Pico 2 on 2026-09-15. It
reported `stackprobe-1` and all five Enhanced capabilities. The Pico 1 retained
the 460800-baud fixture, with UART, common ground, `CTRL0` to `RUN`, and
`DUT_VIO=3.3 V`. All three required repeat profiles completed on the revised
image without allocation, stack-overflow, watchdog, USB CDC, or session-lifecycle
failure:

| Revised-image profile | Session/evidence | Measured result |
|---|---|---|
| Representative boot | `20260915T191042Z-7b355b2a`; `build/stack-probe-v2-boot.json`, SHA-256 `ee3c54fb80755c9ebd1f7dc2ad3f4427bd3a27c790a50e48e68170ab7573def1` | Exact 63 raw bytes: reset `0x00` plus 62-byte fixture build marker; 62-byte ring high-water; zero loss/overflow; one uninterrupted segment |
| 500 ms host backpressure | `20260915T191158Z-a59e0ff6`; stack report `build/stack-probe-v2-500ms.json`, SHA-256 `9f7055934419063bef295d0ec3ff655ccf67a22d813b96a1d0d498e1856a3619`; pause report `build/stack-profile-v2-500ms.json`, SHA-256 `8591ba99afe56840aec87f2c43c7c517a1ea10f25c46748354ac74da94ab31cd` | Monotonic 504.049 ms pause; exact 94,299 raw bytes, 4,096 numbered records, and checksum 8,386,560; raw SHA-256 `efd834a49a58d2658dd2e4ca509fbdd677894242740b4c3391b5c2559eb8f4f8`; 160-byte ring high-water; zero loss/overflow; one uninterrupted segment; post-run host load 2.65/2.97/3.34 |
| Deliberate overflow | `20260915T191317Z-172eb838`; stack report `build/stack-probe-v2-overflow.json`, SHA-256 `aae0fe9cd472c410a9000de7d86a78ad93496eb752f0d4963c253b66e756b9d0`; profile report `build/stack-profile-v2-overflow.json`, SHA-256 `2f491e413e069e1e3802ad92488a7775c67d2d5d8a0d41888ba6b0a5ff01ae0a` | 19,418 retained + 23,663 explicitly dropped = exact 43,081-byte fixture output; six overflow records; 6,045-byte ring high-water; BEGIN/END checksum 2,096,128 survived; raw SHA-256 `eac8f5040cf0bb9b123e2e279e0bbf37e7a31719fb7886f583c0e1c14b13ef93`; visible `loss_reported`; one uninterrupted segment; post-run host load 2.51/2.89/3.27 |

The representative boot's host load was not separately recorded. The revised
stack reports froze all eight thread/ISR high-water readings after each run:

| Stack | Configured bytes | Boot used/free | 500 ms used/free | Overflow used/free |
|---|---:|---:|---:|---:|
| CDC RX | 5,120 | 3,868 / 1,252 | 3,872 / 1,248 | 3,872 / 1,248 |
| Command | 3,072 | 1,312 / 1,760 | 1,312 / 1,760 | 1,312 / 1,760 |
| Main | 2,048 | 820 / 1,228 | 820 / 1,228 | 820 / 1,228 |
| ISR0 | 2,048 | 240 / 1,808 | 240 / 1,808 | 240 / 1,808 |
| `usbd` | 1,024 | 516 / 508 | 516 / 508 | 516 / 508 |
| `sysworkq` | 1,024 | 360 / 664 | 360 / 664 | 360 / 664 |
| Pico UDC `usbd_50110000` | 512 | 192 / 320 | 192 / 320 | 192 / 320 |
| Idle | 320 | 48 / 272 | 48 / 272 | 48 / 272 |

## Firmware RAM Report

| Measurement | Result |
|---|---|
| Static image RAM | Final normal image: 81,040 of 532,480 bytes (15.22%); linker total including alignment/padding. The earlier second throughput candidate used 80,016 bytes. |
| UART RX ring buffer | 32,768 raw bytes; 45,136-byte complete ring object including 512 timestamp descriptors and accounting state |
| USB/protocol buffers | Major named static allocations: CDC TX state 1,584 bytes; command ingress 2,056; command queues 3,088; UART TX state 1,072; evidence frame 1,536; UART staging 1,024; CDC RX/TX rings 1,024/2,048; UDC endpoint heap 1,024 |
| Thread stacks/heaps | 15,168 statically allocated stack bytes; system heap `CONFIG_HEAP_MEM_POOL_SIZE=0` |
| Measured stack high-water margins | Revised diagnostic HIL measured all eight stacks; CDC RX retained at least 1,248/5,120 bytes free. The other seven retained 272–1,808 bytes free. |
| Remaining RAM margin | Final normal image: 451,440 bytes (440.9 KiB, 84.78%) after the linked static image |

The 15,168 stack bytes comprise the 5,120-byte CDC RX thread, 3,072-byte command
thread, 2,048-byte main stack, 2,048-byte interrupt stack, 1,024-byte system
workqueue, 1,024-byte USB-device thread, 512-byte RP2350 UDC thread, and
320-byte idle stack. These are configured/static allocations, not measured
runtime high-water margins.

The pristine build used Zephyr tag `v4.4.2`, SDK 1.0.1, west 1.3.0, and the
required CMSIS 6 and Raspberry Pi Pico HAL modules. It completed with 52,012
bytes of flash and 78,032 bytes of RAM. The generated UF2 is 104,448 bytes and
has SHA-256
`94a633420025ed1564b8066ca48adb1dc5b619df7c17d754ec84939a81f86bc8`,
matching the corrected file reported as flashed on 2026-09-12. The Pico image
was not read back, so this match does not independently prove its contents. The
ignored build tree retains the exact evidence at:

- `build/dutchmate-rp2350-debug-helper/build_info.yml`;
- `build/dutchmate-rp2350-debug-helper/zephyr/.config`, SHA-256
  `c59e0ce8c51304d00c4bb52cf6da76954cecdbc0ec8bdf72bad22305bc6c3ba0`;
- `build/dutchmate-rp2350-debug-helper/zephyr/zephyr.elf`, SHA-256
  `a20f8097f8b416a3dfd8f32937eed0b2e6d61d191e5bfcff0d28ec09ed4f033e`;
- `build/dutchmate-rp2350-debug-helper/zephyr/zephyr.map`; and
- `build/dutchmate-rp2350-debug-helper/ram.json`, SHA-256
  `1af223f9c4530bd589c83267dd6a2eecb1271b94539f592572740a7a78a52943`.

Zephyr's symbol-attributed `ram_report` accounts for 76,583 bytes. The linker
region total of 78,032 bytes is authoritative for that pristine baseline's
static footprint because it also includes allocation alignment and padding.
The final runtime measurements are recorded above.

## 460800-Baud HIL Fixture Candidate

The existing Pico 1 Zephyr DUT fixture remains unchanged at its 115200-baud
default for the accepted Basic path. An opt-in
`boards/rpi_pico_460800.overlay` now supplies the Enhanced ring-buffer rate
without changing that default.

| Field | Candidate result |
|---|---|
| Board/target | Raspberry Pi Pico 1, `rpi_pico/rp2040` |
| Zephyr/toolchain | Zephyr 4.4.0, SDK 1.0.1 |
| Fixture source baseline | `203649f18ff4c75c505043a921f3183bb35e41f5` |
| Fixture build ID | `phase1-enhanced-460800-001` |
| UART | 460800 baud, 8-N-1; generated UART0 `current-speed = < 0x70800 >` |
| Build footprint | 16,840 bytes flash; 4,952 bytes RAM |
| Generated `.config` SHA-256 | `4e472f3f0ea19c89611b2d9f05ef2f08b0fcfca198fc573a0b074b7de3441595` |
| UF2 | 34,304 bytes; SHA-256 `152cc8593e5c75be92c2595f6fc2dc664738dcb2716dec204aa6ffd0634ecbb6` |
| Flash/HIL state | Flashed on 2026-09-12. A direct 25 MS/s Saleae capture decoded the exact 62-byte build marker at 460800 8-N-1; subsequent corrected Debug Helper HIL completed ten boot captures below. |

The ignored candidate image is retained at
`build/dutchmate-zephyr-dut-460800/zephyr/zephyr.uf2`.

The first integrated boot attempts exposed a normal reset-line interaction
before a representative load result could be claimed. Pico 1 `RUN` assertion
made its GP0 UART TX line low until firmware initialized it after release. The
original Debug Helper treated the resulting PL011 break/framing flag as a fatal
driver fault, returned `DBG_UART_IF_EN` to 0 V, and stopped servicing later CDC
epochs. Sessions `20260912T201857Z-7d797e80` and
`20260912T204452Z-1f60f8f1` each retained a single `0x00` observation rather
than the boot marker; session `20260912T203812Z-41fa19be`, run before the UART
wires were corrected, retained no UART bytes and is not product evidence.

The direct Saleae transition export measured `RUN` low for 1.214627 s during a
manual diagnostic, GP0 TX returning idle-high 27.753 ms after release, and the
UART burst starting 28.647 ms after release. Decoding at 460800 8-N-1 produced
the exact candidate marker:

```text
DMF/1 BOOT OK board=rpi_pico build=phase1-enhanced-460800-001\n
```

The [379-line Saleae transition export](https://github.com/leonahi/DUTchMate/blob/235a09dc945c5f44ef7663c88477d2e364fb393b/hardware/validation/phase1_pico1_boot_460800_saleae.csv)
has SHA-256
`dfd247a19730935651791f09c40d7784b3699819a64dd9c78823513815e4de93`.

A focused adapter regression now requires positive UART line-error flags to be
cleared without faulting the epoch while negative driver API results remain
fatal. The corrected 104,448-byte RP2350 image target-builds successfully under
Zephyr 4.4.2/SDK 1.0.1 with SHA-256
`94a633420025ed1564b8066ca48adb1dc5b619df7c17d754ec84939a81f86bc8`,
and was flashed on 2026-09-12. Sessions
`20260912T212549Z-09d805d0` and `20260912T213056Z-dbb8e66c` each completed a
15 s Enhanced boot test in the same connection epoch. Each received the
reset-induced `0x00` byte followed by the exact 62-byte fixture marker, reached
a 62-byte ring high-water mark, and reported zero overflow events and zero
dropped bytes. The first run's Saleae capture showed a good 100 ms commanded
`RUN` pulse and clean TX edges; `DBG_UART_IF_EN` remained at 3.3 V afterward.
During the second run at `DUT_VIO = 3.3 V`, the PPK2 measured 54 uA idle,
177 uA during reset, 108 uA during the TX burst, and a return to 54 uA idle.

Eight further consecutive 15 s boot sessions on 2026-09-13 completed the
required ten-run profile: `20260913T172726Z-f5bd6a28`,
`20260913T172806Z-17f9e499`, `20260913T172841Z-77f0338e`,
`20260913T172915Z-a47bcb84`, `20260913T172950Z-61fe0955`,
`20260913T173025Z-678e82e0`, `20260913T173057Z-6095a8ba`, and
`20260913T173133Z-e9fd8542`. Every session retained the same reset byte and
exact marker, reached the same 62-byte high-water mark, reported zero dropped
bytes and zero overflow events, and completed in one uninterrupted segment.
Raw session evidence remains under `.dutchmate/sessions/<session-id>/` on the
validation host.

## Load Results

| Profile | Runs | UART baud | Duration/stall | Received bytes | Max occupancy | Overflow events | Dropped bytes | Result |
|---|---:|---:|---|---:|---:|---:|---:|---|
| Representative normal boot | 10 | 460800 | 15 s each; 100 ms reset | 63 each | 62 bytes | 0 | 0 | Pass; reset byte plus exact marker in all sessions, no interrupted segments |
| Dense synthetic burst, pre-fix baseline | 1 | 460800 | 15 s | 8,825 | 7,842 bytes | 5 | 34,256 | Exact accounting, but superseded by the pacing defect; rerun required |
| Sustained stream, pre-fix no-stall control | 1 | 460800 | 15 s | 13,188 | 5,405 bytes | 17 | 81,111 | Failed before artificial backpressure; blocked the stall profiles |
| Sustained stream, bounded-drain candidate | 1 | 460800 | 15 s | 52,541 | 4,019 bytes | 22 | 41,758 | Failed before artificial backpressure; improvement exposed the one-packet CDC TX FIFO bottleneck |
| Sustained stream, frame-sized FIFO before host batching | 1 | 460800 | 15 s | 67,336 | 160 bytes | 0 | 0 | Firmware path was lossless; finite host workflow persisted only 2,925 of 4,096 sequence lines before its deadline |
| Sustained stream, frame-sized FIFO with host batching | 1 | 460800 | 15 s | 94,299 | 131 bytes | 0 | 0 | Pass; exact BEGIN, all 4,096 sequence lines, END checksum 8,386,560, and one uninterrupted segment |
| Host backpressure | 1 | 460800 | 104.328 ms measured | 94,299 | 160 bytes | 0 | 0 | Pass; exact stream and checksum, one uninterrupted segment |
| Host backpressure | 1 | 460800 | 250.255 ms measured | 94,299 | 160 bytes | 0 | 0 | Pass; exact stream and checksum, one uninterrupted segment |
| Host backpressure | 1 | 460800 | 505.137 ms measured | 94,299 | 160 bytes | 0 | 0 | Pass; exact stream and checksum, one uninterrupted segment |
| Deliberate overflow, corrected dense `BURST` | 1 | 460800 | 15 s capture | 15,691 | 5,212 bytes | 8 | 27,390 | Pass; retained plus dropped equals exact 43,081-byte output, END marker survived |

### Dense Synthetic Burst

Session `20260913T174455Z-b94d2252` is the initial dense-profile baseline. The
validation host was under normal, unmodified load; immediately before the
series, macOS load averages were 2.81, 2.66, and 2.64. A synchronized local API
call started the 15 s capture and sent `BURST` 0.5 s later. The fixture's exact
output is 43,081 bytes. The session retained 8,825 bytes and reported 34,256
dropped bytes across five overflow episodes; those values sum exactly to the
fixture output. Final telemetry reported a 7,842-byte high-water mark and an
empty ring.

The retained output includes `BURST BEGIN count=2048`, 376 complete numbered
lines in ranges 0-6, 1583, and 1680-2047, and the final
`BURST END count=2048 checksum=2096128`. Missing and fragmented sequence lines
are therefore explicit and consistent with `loss_reported`, not silent loss.
The session completed in one segment without interruption, truncation, or a
CDC failure; `first_error` correctly remained null because the burst contains
no failure-pattern line. Raw evidence remains at
`.dutchmate/sessions/20260913T174455Z-b94d2252/` on the validation host.

The later no-stall sustained control below proved that this loss was not yet an
acceptable dense-only limitation. The dense profile must be repeated with the
corrected writer before its final result can be classified.

Three setup sessions are excluded from the profile result. In
`20260913T173438Z-37fb80c9`, process-launch delay placed the command near the
capture end and left pending ring data outside the session. Session
`20260913T173739Z-f90a9a7f` inherited cumulative lifetime counters because a
DTR-only epoch restart does not reset firmware telemetry. After the required
Pico 2 power cycle, `20260913T174342Z-ebdcfa44` received the fixture's exact
`E_COMMAND_001` response because Pico 1's parser had not been reset after the
asymmetric-power interval. A clean Pico 1 reset preceded the recorded dense
baseline.

### No-Stall Sustained Control And Throughput Candidate

Before injecting host backpressure, session `20260913T175222Z-b278daf8` sent
`SUSTAIN` 0.5 s into a 15 s capture with no intentional host stall. Its exact
94,299-byte output ran for approximately 8.2 s. Only 13,188 bytes were retained
while 17 explicit overflow episodes reported 81,111 dropped bytes; the sum
reconciles exactly. The end marker and checksum survived, the session remained
one uninterrupted segment, and the final high-water mark was only 5,405 bytes.
Because the control overflowed without injected backpressure, the 100 ms,
250 ms, and 500 ms profiles were not run.

The periodic approximately 0.5 s overflow episodes and low byte occupancy led
to the 512-descriptor boundary. Source tracing then found that the USB loop
drained one timestamp descriptor and unconditionally slept 10 ms, limiting it
to roughly 100 descriptors/s while `SUSTAIN` produces about 500 lines/s. A
focused host-compiled regression now requires bounded batches to drain until
idle, continue immediately after a full batch, and preserve fatal error
propagation. All 96 Debug Helper host tests pass. A pristine Zephyr 4.4.2/SDK
1.0.1 target build uses 52,100 bytes flash and the unchanged 78,032 bytes RAM.
The 104,448-byte candidate UF2 SHA-256 was
`7ac75259f7e11d4ae8b17da2fb49864994b4da6cca524d5e2881bdc3dd975814`;
its ELF SHA-256 is
`f955cca2a3cf026facc17c81b8fa9fd51353c009404630be90d89764af2b8716`.
Its HIL result is recorded below.

That candidate was flashed on 2026-09-13 and first passed a parser-reset boot
capture. Session `20260913T180846Z-6de3ee06` retained the expected reset-induced
`0x00` byte plus the exact 62-byte marker, with a 62-byte high-water mark, zero
loss/overflow, and one uninterrupted segment. No-stall session
`20260913T180919Z-df367ab0` then retained 52,541 bytes and explicitly reported
41,758 dropped bytes across 22 overflow episodes; the values again reconcile
the fixture's exact 94,299-byte output. The session remained one uninterrupted
segment with no first error, but only 422 complete sequence records survived.
Its byte-ring high-water was just 4,019 bytes.

The improvement confirms that removing the unconditional 10 ms descriptor
delay was necessary, but the low byte occupancy shows descriptor retirement is
still limiting throughput. The Zephyr CDC node used a 64-byte TX FIFO, exactly
one full-speed USB packet. Typical callback-timestamped evidence frames exceed
64 bytes, so each frame was serialized across multiple USB transfer
completions instead of adjacent frames being packet-packed. A focused
configuration regression now requires the CDC TX FIFO to hold the maximum
1,536-byte evidence frame. The second candidate uses a 2,048-byte FIFO. All 97
Debug Helper host tests pass, and a pristine Zephyr 4.4.2/SDK 1.0.1 target
build uses 52,100 bytes flash and 80,016 bytes RAM. Its 104,448-byte UF2 SHA-256
is `a1a3459994b29686b772fbc01f2ee2ecfbd0eb943d1e7e8353fd70077b488ae5`;
its ELF SHA-256 is
`784c2fac32b3f851fed0186928bddf3d4cefeef83b7cac1ce71b8da505ca1cff`.
This second candidate was flashed on 2026-09-13. Parser-reset boot session
`20260913T182730Z-5ecc6e50` retained the expected 63 bytes with zero loss,
zero overflow, a 62-byte high-water mark, and one uninterrupted segment.
No-stall session `20260913T182750Z-85ac6c6f` then reported zero firmware drops,
zero overflow episodes, one uninterrupted segment, no error, and only a
160-byte UART-ring high-water mark. However, the 15 s host workflow persisted
67,336 raw bytes, 2,926 line feeds, and 2,925 complete `seq=` lines; the tail
ended partially at sequence 2925 instead of reaching the required sequence
4095 and END checksum. Source timestamps show that retained UART evidence spans
only about 6.145 s of the fixture's approximately 8.6 s output, despite the
15 s wall-clock workflow.

The low firmware occupancy and zero loss isolate the remaining limit downstream
of the RP2350. Source tracing found that every normalized UART event performed a
separate crash-recoverable session transaction: raw and JSONL appends were each
`fsync`ed, metadata was rewritten and directory-synced, and transaction marker
state was durably advanced for every event. The resulting host ceiling was
approximately 450 events/s in both the old and corrected firmware sessions.
A focused host change now combines up to 64 consecutive UART events into one
existing evidence transaction while preserving individual event records,
timestamps, ordering, pattern evidence, metadata, and rollback. Wait-pattern
capture remains single-event. If a complete batch does not fit the evidence
quota, the recorder falls back to ordered single-event admission so the exact
accepted prefix and truncation record remain unchanged. Ruff, mypy, all 1,286
tests, and the whitespace gate pass.

The repeat no-stall session `20260914T205443Z-f931321d` passes the gate. It
retained exactly 94,299 bytes and 4,098 lines: the exact BEGIN record, all 4,096
ordered `seq=0000` through `seq=4095` records, and
`DMF/1 SUSTAIN END count=4096 checksum=8386560`. The raw SHA-256 is
`efd834a49a58d2658dd2e4ca509fbdd677894242740b4c3391b5c2559eb8f4f8`.
The session completed after 15 s with one uninterrupted segment, no truncation,
no first error, complete line processing, zero buffer-overflow records, and
`none_reported` integrity with zero dropped bytes. Fifteen buffer-status records
reported a maximum and final UART-ring high-water mark of 131 bytes and final
occupancy of zero. The session stored 11,987 individually timestamped UART
events, confirming that evidence batching changes filesystem transaction
granularity without coalescing the normalized event schema. The 100 ms
host-backpressure profile is now the next gate.

### Host Backpressure Profiles

For the 100 ms profile, the verified Device Core Service process was sent
`SIGSTOP` about 1.5 s after the `SUSTAIN` command completed, then `SIGCONT`
after a monotonic measured 104.328 ms. Pico1 and Pico2 remained powered and
running throughout, so the pause stalled host serial consumption and propagated
USB/protocol backpressure without creating a disconnect. Immediately after the
run, macOS load averages were 4.46, 3.73, and 3.57.

Session `20260914T205746Z-79a5348b` retained exactly 94,299 bytes and 4,098
lines, including the exact BEGIN record, all 4,096 ordered sequence records,
and the exact END checksum. Its raw SHA-256 matches the no-stall control:
`efd834a49a58d2658dd2e4ca509fbdd677894242740b4c3391b5c2559eb8f4f8`.
It completed with one uninterrupted segment, no truncation, no first error,
complete line processing, zero buffer-overflow records, and zero reported
drops. Fifteen status records reported a maximum/final 160-byte high-water mark
and zero final occupancy. This passes the 100 ms profile; 250 ms is next.

The 250 ms profile used the same procedure with a monotonic measured 250.255 ms
service pause. Session `20260914T205958Z-ccfb482c` again retained the exact
94,299-byte stream, all 4,096 sequence records, and checksum 8,386,560. Its raw
SHA-256 is identical to the no-stall and 100 ms sessions. It completed with one
uninterrupted segment, no truncation or first error, complete line processing,
zero overflow records, and zero reported drops. Fifteen status records reported
a maximum/final 160-byte high-water mark and zero final occupancy. Immediately
afterward, macOS load averages were 4.10, 3.80, and 3.61. This passes the formal
250 ms zero-overflow criterion; 500 ms is next.

The 500 ms profile measured 505.137 ms using the same procedure. Session
`20260914T210144Z-282b29e0` retained the same exact 94,299 bytes, 4,098 lines,
all sequence records, END checksum, and raw SHA-256. It completed with one
uninterrupted segment, no truncation or first error, complete line processing,
zero overflow records, and zero reported drops. Fifteen status records again
reported a maximum/final 160-byte high-water mark and zero final occupancy.
Immediately afterward, macOS load averages were 4.91, 4.09, and 3.74. This
passes the 500 ms profile without allocation failure, stack-overflow symptom,
watchdog reset, USB CDC failure, or session interruption.

### Corrected Dense Burst And Deliberate Overflow

After resetting the fixture parser, session `20260914T210453Z-104d1c17` sent
the existing maximum-speed `BURST` command 0.5 s into a 15 s capture. The
corrected stack retained 15,691 bytes while eight ordered overflow records
reported 27,390 dropped bytes. Their exact sum is the fixture's deterministic
43,081-byte output. Maximum ring occupancy was 5,212 bytes and final occupancy
was zero. Immediately afterward, macOS load averages were 2.22, 3.40, and 3.53.

The retained evidence includes the exact BEGIN record, sequences 0000 onward,
the final sequences 2045 through 2047, and
`DMF/1 BURST END count=2048 checksum=2096128`. This proves capture continued
after reported loss. Metadata records `loss_reported`, scope
`debug_helper_rx_buffer`, and 27,390 dropped bytes while independently retaining
`completed`, one uninterrupted segment, no truncation, and complete line
processing. The public session view also displays `Integrity: loss_reported`
alongside `First error: none`, rather than hiding the receive loss behind the
completed lifecycle state. Pico2 remained connected with all capabilities
afterward; there was no observed allocation failure, stack-overflow symptom,
watchdog reset, USB CDC failure, or session interruption. This corrected run
supersedes the pre-fix dense baseline and passes the deliberate-overflow gates.

## Acceptance Checklist

- [x] Ten consecutive representative normal boots produced zero overflow
  events.
- [x] The 460800-baud Pico 1 fixture emitted its exact build marker in a direct
  Saleae capture, with the raw transition export retained above.
- [x] The 250 ms backpressure test produced zero overflow events.
- [x] Deliberate stress produced explicit overflow telemetry with consistent
  dropped-byte and high-water accounting.
- [x] Sessions exposed `loss_reported` and
  `debug_helper_rx_buffer` when overflow occurred.
- [x] No test silently discarded overflow telemetry or represented the receive
  path as globally lossless.
- [x] Zephyr RAM and stack measurements retained adequate margin for the fixed
  buffers and worst-case protocol encoding.

## Final Decision

`accepted_32k`

The final normal image uses 81,040/532,480 bytes of static RAM and the revised
diagnostic image measured at least 1,248 bytes free on CDC RX under the required
profiles. Ten consecutive representative boots, 250/500 ms backpressure, and
deliberate overflow passed the functional, telemetry, and byte-accounting gates.
