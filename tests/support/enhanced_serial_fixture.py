"""Real asyncio/pyserial-asyncio streams backed only by a test-owned pipe."""

import asyncio
import base64
import json
import os

import serial
import serial_asyncio


class PipeSerial:
    """Substitute the OS serial resource, retaining the installed transport logic."""

    def __init__(
        self, *, origin_us=1000, close_mode="closed", power_sense=False, sense_response="ok",
        uart_configuration="ok", uart_send_delay=0.0, uart_batch="unsupported",
    ):
        self.before_sense_ack = 0
        self.power_sense = power_sense
        self.sense_response = sense_response
        self.uart_configuration = uart_configuration
        self.uart_batch = uart_batch
        self.uart_send_delay = uart_send_delay
        self.origin_us = origin_us
        self.close_mode = close_mode
        self.fd, self.write_fd = os.pipe()
        self.is_open = True
        self.close_calls = 0
        self.read_error = serial.SerialException("read failed: [Errno 6] Device not configured")
        self.close_error = OSError("physical serial close failed")
        self.callback_errors = []
        self.commands = []
        self.configured = set()

    def fileno(self):
        return self.fd

    def read(self, size):
        raise self.read_error

    def flush(self):
        pass

    def write(self, data):
        command = json.loads(data)
        self.commands.append(command)
        if command["cmd"] == "configure_uart":
            if self.uart_configuration == "timeout":
                return len(data)
            if self.uart_configuration == "legacy":
                frames = [{"ok": False, "error": "invalid_argument", "detail": "Unknown field"}]
            else:
                baudrate = command["baudrate"] if self.uart_configuration == "ok" else 600
                frames = [
                    self._uart_frame(1, b"OLD"),
                    {"ok": True, "timestamp_us": self.origin_us + 2, "baudrate": baudrate},
                    self._uart_frame(3, b"NEW\n"),
                ]
            self.loop.call_soon_threadsafe(
                self.protocol.data_received,
                b"".join(json.dumps(frame).encode() + b"\n" for frame in frames),
            )
            return len(data)
        if command["cmd"] == "enable_uart_batch":
            if self.uart_batch == "timeout":
                return len(data)
            if self.uart_batch == "ok":
                frames = [
                    {"ok": True, "uart_batch": True, "timestamp_us": self.origin_us + 7},
                    {
                        "type": "uart_batch", "channel": 0, "timestamp_us": self.origin_us + 4,
                        "chunks": [[0, 1], [1, 2]], "data_b64": "AAH/",
                    },
                ]
            elif self.uart_batch == "ambiguous":
                frames = [{"ok": True, "timestamp_us": self.origin_us + 7}]
            else:
                frames = [{"ok": False, "error": "invalid_command", "detail": "Unknown command"}]
            self.loop.call_soon_threadsafe(
                self.protocol.data_received,
                b"".join(json.dumps(frame).encode() + b"\n" for frame in frames),
            )
            return len(data)
        if command["cmd"] == "uart_send":
            response = {
                "ok": True, "timestamp_us": self.origin_us + 5,
                "bytes_accepted": len(base64.b64decode(command["data_b64"])),
            }
            self.loop.call_soon_threadsafe(
                self.loop.call_later, self.uart_send_delay,
                self.protocol.data_received, json.dumps(response).encode() + b"\n",
            )
            return len(data)
        if command["cmd"] == "configure_power_sense":
            if self.sense_response == "timeout":
                return len(data)
            if self.sense_response == "reject":
                response = {"ok": False, "error": "hardware_fault", "detail": "ADC unavailable"}
            else:
                response = {"ok": True, "timestamp_us": self.origin_us + len(self.commands)}
            payload = json.dumps(response).encode() + b"\n"
            if self.sense_response == "ok":
                payload += (
                    json.dumps(
                        {
                            "type": "dut_vio",
                            "timestamp_us": self.origin_us + 100,
                            "status": "ok",
                            "adc_raw": 2048,
                            "voltage_mv": 3300,
                            "adc_reference_mv": 3300,
                            "reference_source": "nominal",
                        }
                    ).encode()
                    + b"\n"
                )
                payload += (
                    json.dumps(
                        {
                            "type": "uart",
                            "channel": 0,
                            "timestamp_us": self.origin_us + 101,
                            "data_b64": "/wAK",
                        }
                    ).encode()
                    + b"\n"
                )
            preceding = b"".join(
                json.dumps(
                    {
                        "type": "uart",
                        "channel": 0,
                        "timestamp_us": self.origin_us + i + 1,
                        "data_b64": "WA==",
                    }
                ).encode()
                + b"\n"
                for i in range(self.before_sense_ack)
            )
            self.loop.call_soon_threadsafe(self.protocol.data_received, preceding + payload)
            return len(data)
        if command["cmd"] == "configure_gpio_mode":
            self.configured.add(command["channel"])
        elif command["channel"] not in self.configured:
            response = {"ok": False, "error": "not_configured", "detail": "new epoch"}
            self.loop.call_soon_threadsafe(
                self.protocol.data_received, json.dumps(response).encode() + b"\n"
            )
            return len(data)
        response = {"ok": True, "timestamp_us": self.origin_us + len(self.commands)}
        self.loop.call_soon_threadsafe(
            self.protocol.data_received, json.dumps(response).encode() + b"\n"
        )
        return len(data)

    def _uart_frame(self, offset, data):
        return {
            "type": "uart", "channel": 0, "timestamp_us": self.origin_us + offset,
            "data_b64": base64.b64encode(data).decode(),
        }

    def close(self):
        self.close_calls += 1
        if self.close_mode == "failed":
            raise self.close_error
        if self.close_mode == "incomplete":
            return
        self.dispose()
        if self.close_mode == "unknown":
            self.is_open = None

    def dispose(self):
        """Release test-owned descriptors even when simulating broken cleanup."""
        for name in ("fd", "write_fd"):
            descriptor = getattr(self, name)
            if descriptor is not None:
                os.close(descriptor)
                setattr(self, name, None)
        self.is_open = False

    def disconnect(self):
        self.loop.call_soon_threadsafe(self.transport._read_ready)

    async def open_connection(self, **kwargs):
        self.loop = asyncio.get_running_loop()
        self.loop.set_exception_handler(lambda loop, context: self.callback_errors.append(context))
        reader = asyncio.StreamReader(limit=kwargs["limit"])
        self.protocol = asyncio.StreamReaderProtocol(reader)
        self.transport = serial_asyncio.SerialTransport(self.loop, self.protocol, self)
        writer = asyncio.StreamWriter(self.transport, self.protocol, reader, self.loop)
        await asyncio.sleep(0)  # Attach protocol and the pipe reader before hello.
        self.protocol.data_received(
            json.dumps(
                {
                    "type": "hello",
                    "v": 1,
                    "firmware": "development",
                    "device": "dutchmate-rp2350",
                    "capabilities": [
                        "uart_receive",
                        "uart_send",
                        "gpio_control",
                        "device_timestamp",
                        "overflow_telemetry",
                        *(["power_sense"] if self.power_sense else []),
                    ],
                }
            ).encode()
            + b"\n"
            + json.dumps(
                {
                    "type": "buffer_status",
                    "timestamp_us": self.origin_us,
                    "uart_rx_size_bytes": 32768,
                    "uart_rx_used_bytes": 0,
                    "uart_rx_high_water_bytes": 0,
                    "dropped_bytes_total": 0,
                    "overflow_events": 0,
                }
            ).encode()
            + b"\n"
        )
        return reader, writer
