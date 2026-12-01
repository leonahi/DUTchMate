"""Concrete stream and exact-write I/O for one Enhanced serial connection."""

from __future__ import annotations

import asyncio
import importlib
import time
from collections.abc import Awaitable, Callable
from typing import Any, Protocol, cast

from dutchmate_core.backends.contracts import mark_open_cleanup
from dutchmate_core.backends.enhanced_serial import (
    DEFAULT_ENHANCED_EVENT_QUEUE_CAPACITY,
    AsyncEnhancedSerialAdapter,
)
from dutchmate_core.device_connection.serial_transport import (
    SerialFrameSink,
    write_serial_frame,
)
from dutchmate_core.device_connection.stream import MAX_DEVICE_FRAME_BYTES
from dutchmate_core.validation import ENHANCED_UART_BAUDRATES, LEGACY_ENHANCED_UART_BAUDRATE

DEFAULT_ASYNC_HELLO_TIMEOUT_SECONDS = 1.0
DEFAULT_ENHANCED_CLOSE_TIMEOUT_SECONDS = 1.0
DEFAULT_USB_CDC_LINE_BAUDRATE = 115200
USB_CDC_DTR_RESET_SECONDS = 0.1


class _StreamReader(Protocol):
    async def read(self, size: int) -> bytes:
        """Return the next bytes or empty bytes for EOF."""


class _StreamTransport(Protocol):
    def get_extra_info(self, name: str, default: object | None = None) -> object | None:
        """Return transport-owned connection information."""


class _StreamWriter(Protocol):
    transport: _StreamTransport

    def close(self) -> None:
        """Begin closing the stream transport."""

    async def wait_closed(self) -> None:
        """Wait until the stream transport is closed."""


class _DtrControl(Protocol):
    @property
    def dtr(self) -> bool:
        """Return the current DTR state."""

    @dtr.setter
    def dtr(self, value: bool) -> None:
        """Set the DTR state."""


class OpenSerialConnection(Protocol):
    def __call__(
        self,
        *,
        url: str,
        baudrate: int,
        limit: int,
    ) -> Awaitable[tuple[_StreamReader, _StreamWriter]]:
        """Open one pyserial-asyncio stream pair."""


class _OwnedStreamReader:
    def __init__(
        self,
        reader: _StreamReader,
        writer: _StreamWriter,
        *,
        serial_port: _DtrControl | None = None,
        serial_resource: object | None = None,
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._serial_port = serial_port
        self._serial_resource = serial_resource
        self._command_writer: _ThreadedSerialFrameWriter | None = None
        self._read_error: Exception | None = None
        self._close_task: asyncio.Task[None] | None = None

    async def read(self, size: int) -> bytes:
        try:
            return await self._reader.read(size)
        except Exception as exc:
            if self._read_error is None:
                self._read_error = exc
            raise

    async def close(self) -> None:
        task = self._close_task
        if task is None:
            task = asyncio.create_task(self._run_close())
            self._close_task = task
        await asyncio.shield(task)

    async def _run_close(self) -> None:
        if self._serial_port is not None:
            try:
                self._serial_port.dtr = False
            except Exception:
                pass
            else:
                await asyncio.sleep(USB_CDC_DTR_RESET_SECONDS)
        self._writer.close()
        deadline = asyncio.get_running_loop().time() + DEFAULT_ENHANCED_CLOSE_TIMEOUT_SECONDS
        try:
            await asyncio.wait_for(
                self._writer.wait_closed(), DEFAULT_ENHANCED_CLOSE_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            # StreamReaderProtocol puts connection_lost(exc) into both read()
            # and wait_closed(). It is not a new cleanup failure when that exact
            # read error was already observed AND physical closure is confirmed.
            if exc is not self._read_error or not self._physical_close_confirmed():
                raise
        else:
            # pyserial-asyncio notifies the protocol before closing the resource;
            # even a successful waiter alone cannot prove physical cleanup.
            if not self._physical_close_confirmed():
                raise RuntimeError("Enhanced serial transport closure is unconfirmed")
        if self._command_writer is not None:
            await self._command_writer.wait_for_idle(deadline)

    def _physical_close_confirmed(self) -> bool:
        try:
            return (
                self._serial_resource is not None
                and getattr(self._serial_resource, "is_open", None) is False
                and self._writer.transport.get_extra_info("serial") is None
            )
        except Exception:
            return False


class _ThreadedSerialFrameWriter:
    def __init__(self, serial_port: SerialFrameSink) -> None:
        self._serial_port = serial_port
        self._pending: asyncio.Future[None] | None = None

    async def write_frame(self, frame: bytes) -> None:
        pending = asyncio.get_running_loop().run_in_executor(
            None, write_serial_frame, self._serial_port, frame,
        )
        self._pending = pending
        pending.add_done_callback(self._finish_write)
        await asyncio.shield(pending)

    def _finish_write(self, pending: asyncio.Future[None]) -> None:
        if self._pending is pending:
            self._pending = None
        if not pending.cancelled():
            pending.exception()

    async def wait_for_idle(self, deadline: float) -> None:
        pending = self._pending
        if pending is None or pending.done():
            return
        ready, _ = await asyncio.wait(
            {pending}, timeout=deadline - asyncio.get_running_loop().time(),
        )
        if not ready:
            raise RuntimeError("Enhanced serial command write did not settle during cleanup")


class _ReceiveSerialPort:
    """Keep the read transport from draining command output on the event loop."""

    command_port: SerialFrameSink

    def __init__(self, serial_port: SerialFrameSink) -> None:
        object.__setattr__(self, "command_port", serial_port)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.command_port, name)

    def __setattr__(self, name: str, value: object) -> None:
        setattr(self.command_port, name, value)

    def flush(self) -> None:
        # pyserial-asyncio calls this synchronously during close. Only the
        # command worker writes to the port, and it flushes its own writes.
        pass


def _serial_asyncio_opener() -> OpenSerialConnection:
    async def open_connection(
        *,
        url: str,
        baudrate: int,
        limit: int,
    ) -> tuple[_StreamReader, _StreamWriter]:
        serial_module = importlib.import_module("serial")
        serial_asyncio_module = importlib.import_module("serial_asyncio")
        serial_port = serial_module.serial_for_url(
            url,
            baudrate=baudrate,
            do_not_open=True,
        )

        # The firmware treats DTR rising as the start of a connection epoch and
        # immediately emits its one-shot hello.  pyserial's normal open path
        # asserts DTR before its final input flush, which can discard that hello.
        # Hold DTR low until the serial port is configured, flushed, and attached
        # to the asyncio reader, then assert it exactly once.
        owned_reader: _OwnedStreamReader | None = None
        try:
            serial_port.dtr = False
            serial_port.open()
            await asyncio.sleep(USB_CDC_DTR_RESET_SECONDS)
            serial_port.reset_input_buffer()
            loop = asyncio.get_running_loop()
            stream_reader = asyncio.StreamReader(limit=limit)
            protocol = asyncio.StreamReaderProtocol(stream_reader)
            transport, _ = await serial_asyncio_module.connection_for_serial(
                loop,
                lambda: protocol,
                _ReceiveSerialPort(serial_port),
            )
            stream_writer = asyncio.StreamWriter(
                transport,
                protocol,
                stream_reader,
                loop,
            )
            owned_reader = _OwnedStreamReader(
                stream_reader, cast(_StreamWriter, stream_writer),
                serial_port=serial_port, serial_resource=serial_port,
            )
            serial_port.dtr = True
        except BaseException as primary_error:
            if owned_reader is not None:
                confirmed = await _close_without_masking_primary(owned_reader.close)
            else:
                try:
                    serial_port.close()
                    confirmed = serial_port.is_open is False
                except BaseException:
                    confirmed = False
            mark_open_cleanup(primary_error, confirmed)
            raise

        return stream_reader, cast(_StreamWriter, stream_writer)

    return open_connection


async def _run_cleanup(close: Callable[[], Awaitable[None]]) -> None:
    await close()


async def _close_without_masking_primary(
    close: Callable[[], Awaitable[None]],
) -> bool:
    close_task = asyncio.create_task(_run_cleanup(close))
    while True:
        try:
            await asyncio.shield(close_task)
            return True
        except asyncio.CancelledError:
            if close_task.done():
                return not close_task.cancelled() and close_task.exception() is None
        except BaseException:
            return False


async def open_async_enhanced_serial_adapter(
    *,
    port: str,
    segment_id: int,
    baudrate: int = LEGACY_ENHANCED_UART_BAUDRATE,
    hello_timeout_s: float = DEFAULT_ASYNC_HELLO_TIMEOUT_SECONDS,
    event_queue_capacity: int = DEFAULT_ENHANCED_EVENT_QUEUE_CAPACITY,
    open_connection: OpenSerialConnection | None = None,
    monotonic_clock: Callable[[], float] = time.monotonic,
) -> AsyncEnhancedSerialAdapter:
    """Open, hello-validate, and return one production Enhanced adapter."""
    if type(baudrate) is not int or baudrate not in ENHANCED_UART_BAUDRATES:
        raise ValueError("Unsupported Enhanced UART baud rate")

    opener = open_connection if open_connection is not None else _serial_asyncio_opener()
    stream_reader, stream_writer = await opener(
        url=port,
        # Enhanced baudrate config belongs to the firmware-owned DUT UART. USB
        # CDC line coding is independent and uses a portable host-side value.
        baudrate=DEFAULT_USB_CDC_LINE_BAUDRATE,
        limit=MAX_DEVICE_FRAME_BYTES,
    )
    owned_reader = _OwnedStreamReader(stream_reader, stream_writer)
    adapter: AsyncEnhancedSerialAdapter | None = None
    try:
        serial_resource = stream_writer.transport.get_extra_info("serial")
        if serial_resource is None:
            raise RuntimeError("pyserial-asyncio transport omitted serial resource")
        if isinstance(serial_resource, _ReceiveSerialPort):
            serial_resource = serial_resource.command_port
        owned_reader._serial_resource = serial_resource
        if open_connection is None:
            owned_reader._serial_port = cast(_DtrControl, serial_resource)
        writer = _ThreadedSerialFrameWriter(cast(SerialFrameSink, serial_resource))
        owned_reader._command_writer = writer
        adapter = AsyncEnhancedSerialAdapter(
            reader=owned_reader,
            writer=writer,
            port=port,
            segment_id=segment_id,
            baudrate=baudrate,
            event_queue_capacity=event_queue_capacity,
            monotonic_clock=monotonic_clock,
        )
        await adapter.start(hello_timeout_s)
        return adapter
    except BaseException as primary_error:
        close = adapter.close if adapter is not None else owned_reader.close
        mark_open_cleanup(primary_error, await _close_without_masking_primary(close))
        raise
