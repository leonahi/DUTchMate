# Enhanced UART batching bench record

The Rev-A helper used a non-wireless Raspberry Pi Pico 2 (RP2350A). A Pico 1
supplied DUT_VIO, and an FT231X 3.3 V UART adapter supplied the stimulus. The
Mac ran Device Core with the helper connected over USB CDC. These are
observations of the local candidate on that fixture. Release-image electrical
and USB endpoint qualification remains open in [issue #27](https://github.com/leonahi/DUTchMate/issues/27).

The candidate was built from the changes based on `81a3fe8`, using Zephyr
4.4.2 (`dccb09599635bdff17633fa7e9dab014b91dce90`), SDK 1.0.1 and the 512-byte
CDC bulk-IN patch. Candidate UF2 SHA-256:

```text
90fecd9a5bff63b1c807ec345182a6d0a74e8a6b35d0748ff7b64b6df4df24fd
```

The same 1,474,560-byte stimulus was used for every dense run. Its SHA-256
was `dff67a54653b87f67ef2734db1b86d17063276712632ccce2076a6a45c8e12ee`.
Device Core verified the applied 8-N-1 rate, capture format and DUT_VIO
telemetry before the sender started. The bench archive retains the raw bytes,
UART and hardware event journals, status snapshots, stimulus timing and UF2
provenance for each run.

## 921600 baud

| Workload | Result |
| --- | --- |
| Uninterrupted | 1,474,560 exact bytes across 15.979 s of device timestamps. Zero helper drops and overflows. |
| 100 ms host-process pause | 1,474,560 exact bytes. Observed process pause bounded by 106.732–113.066 ms. Zero helper drops and overflows. |
| 250 ms host-process pause | 1,474,560 exact bytes. Observed process pause bounded by 258.283–263.960 ms. Zero helper drops and overflows. |
| 500 ms full drain pause on a separate diagnostic UF2 | The helper measured 500.252 ms. It retained 1,460,961 bytes and reported one overflow accounting for the exact 13,599-byte missing range. Capture recovered in the same segment. |

The full-drain diagnostic suspended UART ring consumption while UART reception
continued. The diagnostic UF2 hash was
`4bcbfaa2ea0624e6a14f84766bd5d249938ab096b3c8298e9dd03d3b866dee2f`.
The two shorter pauses stopped the Device Core process. Independent USB bus
measurements are required to establish endpoint backpressure.

The DTR-only release and reacquire left the same USB device enumerated. The
host driver had 1,020 unread bytes before release. After reacquire, the
received stream began with `hello` and acknowledged the rate and compact
framing. Device Core recorded one observation gap and all 32,797 new bytes
exactly.

In a separate unplug and replug, the same serialized helper appeared as a
new USB device instance. Device Core automatically published a new segment
11.540 s after the runner observed reconnecting, within the 30 s bench
profile. The original session recorded one gap, verified both
acknowledgements again and retained all 32,797 new bytes.

## 460800 baud legacy framing

All four runs used the same candidate and explicit 460800 baud. Device Core
reported the v1 baseline and standard `uart` framing.

| FTDI hold after flush | Bytes retained | Helper-reported drops |
| --- | ---: | ---: |
| 300 ms, run 1 | 1,473,599 | 0 |
| 300 ms, run 2 | 1,473,562 | 0 |
| 1.5 s, run 1 | 1,474,560 exact | 0 |
| 1.5 s, run 2 | 1,474,560 exact | 0 |

The short holds left two near-tail gaps in each capture. Both longer holds
captured the full vector, and ring high-water was 504 bytes in each run.
Use the 1.5 s post-flush hold when repeating this FTDI workload. Independent
UART timing and byte-count measurements remain necessary to identify the
physical cause of the short-hold gaps.

The [Enhanced UART settings specification](../../docs/specs/phase1_implementation_spec.md#72-enhanced-uart-settings)
defines the remaining qualification requirements.
