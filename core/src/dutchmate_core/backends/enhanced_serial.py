"""Single-owner asynchronous adapter for one Enhanced serial connection."""

from __future__ import annotations

import asyncio
import math
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from typing import Protocol

from dutchmate_core.backends.contracts import (
    BackendDisconnectedError,
    BackendEvent,
    BackendInfo,
    BackendInputError,
    SegmentContext,
)
from dutchmate_core.backends.enhanced import (
    backend_input_error_from_protocol,
    enhanced_message_timestamp_us,
    enhanced_segment_context,
    normalize_enhanced_hello,
    normalize_enhanced_message,
)
from dutchmate_core.device_connection.commands import (
    ENABLE_UART_BATCH_FRAME,
    ConfigurePowerSenseCommand,
    ConfigureUartCommand,
)
from dutchmate_core.device_connection.errors import ProtocolError
from dutchmate_core.device_connection.messages import (
    CommandErrorMessage,
    CommandSuccessMessage,
    DutVioMessage,
    HelloMessage,
    UartBatchMessage,
)
from dutchmate_core.device_connection.parser import DeviceMessage
from dutchmate_core.device_connection.stream import NdjsonStreamParser
from dutchmate_core.device_connection.transport import (
    TransportTimeoutError,
    TransportWriteError,
    validate_host_command_frame,
)
from dutchmate_core.validation import LEGACY_ENHANCED_UART_BAUDRATE

DEFAULT_ASYNC_READ_SIZE = 4096
DEFAULT_ENHANCED_EVENT_QUEUE_CAPACITY = 256


class AsyncSerialReader(Protocol):
    """Async byte reader owned by one Enhanced adapter."""

    async def read(self, size: int) -> bytes:
        """Return the next serial byte chunk, or empty bytes for EOF."""

    async def close(self) -> None:
        """Close the owned serial resource."""


class AsyncFrameWriter(Protocol):
    """Async Enhanced command-frame writer."""

    async def write_frame(self, frame: bytes) -> None:
        """Write and flush one complete host command frame."""


class AsyncEnhancedSerialAdapter:
    """Own one async reader and validate its initial Enhanced hello."""

    def __init__(
        self,
        *,
        reader: AsyncSerialReader,
        writer: AsyncFrameWriter,
        port: str,
        segment_id: int,
        baudrate: int = LEGACY_ENHANCED_UART_BAUDRATE,
        parser: NdjsonStreamParser | None = None,
        monotonic_clock: Callable[[], float] = time.monotonic,
        read_size: int = DEFAULT_ASYNC_READ_SIZE,
        event_queue_capacity: int = DEFAULT_ENHANCED_EVENT_QUEUE_CAPACITY,
    ) -> None:
        if isinstance(segment_id, bool) or not isinstance(segment_id, int) or segment_id < 0:
            raise ValueError("Enhanced segment ID must be a non-negative integer")
        if isinstance(read_size, bool) or not isinstance(read_size, int) or read_size <= 0:
            raise ValueError("Enhanced serial read size must be a positive integer")
        if (
            isinstance(event_queue_capacity, bool)
            or not isinstance(event_queue_capacity, int)
            or event_queue_capacity <= 0
        ):
            raise ValueError("Enhanced event queue capacity must be a positive integer")
        self._clock = monotonic_clock
        self._uart_configuration = (
            None if baudrate == LEGACY_ENHANCED_UART_BAUDRATE else ConfigureUartCommand(baudrate)
        )
        self._uart_ready = self._uart_configuration is None
        self._uart_cutover_us: int | None = None
        self._uart_batch_negotiated = baudrate != 921600
        self._uart_batch_enabled = False
        self._pending_uart_batch = False
        self._power_sense_enabled = False
        self._pending_sense_enabled: bool | None = None
        self._pending_uart_baudrate: int | None = None
        self._reader = reader
        self._writer = writer
        self._port = port
        self._segment_id = segment_id
        self._parser = parser or NdjsonStreamParser()
        self._read_size = read_size
        self._events: asyncio.Queue[BackendEvent] = asyncio.Queue(event_queue_capacity)
        self._events_awaiting_admission: deque[BackendEvent] = deque()
        self._start_lock = asyncio.Lock()
        self._command_lock = asyncio.Lock()
        self._close_lock = asyncio.Lock()
        self._reader_task: asyncio.Task[None] | None = None
        self._hello_waiter: asyncio.Future[BackendInfo] | None = None
        self._pending_response: asyncio.Future[DeviceMessage] | None = None
        self._active_write_task: asyncio.Task[None] | None = None
        self._info: BackendInfo | None = None
        self._segment: SegmentContext | None = None
        self._segment_ready = asyncio.Event()
        self._terminal_error: BackendDisconnectedError | BackendInputError | None = None
        self._terminal = asyncio.Event()
        self._closed = False
        self._resource_close_task: asyncio.Task[None] | None = None
        self._resource_close_error: BaseException | None = None

    @property
    def info(self) -> BackendInfo:
        """Return normalized identity after a valid hello."""

        if self._info is None:
            raise RuntimeError("Enhanced serial adapter has not completed hello")
        return self._info

    @property
    def segment_id(self) -> int:
        """Return the session-local segment ID assigned by the caller."""

        return self._segment_id

    @property
    def segment(self) -> SegmentContext | None:
        """Return timestamp provenance once later event support establishes it."""

        return self._segment

    async def start(self, timeout_s: float) -> BackendInfo:
        """Start the sole reader and verify the requested DUT UART rate."""
        async with self._start_lock:
            await self._start_hello(timeout_s)
            configuration = self._uart_configuration
            if configuration is not None and not self._uart_ready:
                response = await self._request(
                    configuration.to_ndjson(), timeout_s, uart_baudrate=configuration.baudrate,
                )
                if isinstance(response, CommandErrorMessage):
                    detail = (
                        "Update the helper firmware or explicitly select 460800 for a 460800 DUT."
                        if response.error in {"invalid_argument", "invalid_command"}
                        else response.detail
                    )
                    error = BackendInputError(
                        f"Debug Helper rejected {configuration.baudrate} baud: {detail}",
                        operation="configure_uart", backend_mode="enhanced",
                    )
                    await self._terminate(error)
                    raise error
                self._raise_if_terminal()
            if not self._uart_batch_negotiated:
                await self._request(ENABLE_UART_BATCH_FRAME, timeout_s, uart_batch=True)
                self._raise_if_terminal()
            self._info = replace(
                self.info, uart_capture_format="uart_batch" if self._uart_batch_enabled else "uart"
            )
            return self._info

    async def _start_hello(self, timeout_s: float) -> BackendInfo:
        _validate_timeout(timeout_s, field="Enhanced hello timeout")
        self._raise_if_terminal()
        if self._info is not None:
            return self._info
        if self._reader_task is None:
            self._hello_waiter = asyncio.get_running_loop().create_future()
            self._hello_waiter.add_done_callback(_consume_hello_waiter_exception)
            self._reader_task = asyncio.create_task(
                self._read_loop(),
                name="dutchmate-enhanced-serial-reader",
            )
        waiter = self._hello_waiter
        assert waiter is not None
        try:
            return await self._wait_for_hello(waiter, timeout_s)
        except asyncio.TimeoutError as exc:
            await self._terminate(
                BackendDisconnectedError("Timed out waiting for Enhanced hello")
            )
            raise TransportTimeoutError("Timed out waiting for Enhanced hello") from exc

    async def _wait_for_hello(
        self,
        waiter: asyncio.Future[BackendInfo],
        timeout_s: float,
    ) -> BackendInfo:
        """Wait without allowing one caller's cancellation to cancel shared hello state."""

        result = asyncio.get_running_loop().create_future()

        def complete(source: asyncio.Future[BackendInfo]) -> None:
            if result.done():
                return
            if source.cancelled():
                result.cancel()
                return
            error = source.exception()
            if error is not None:
                result.set_exception(error)
                return
            result.set_result(source.result())

        waiter.add_done_callback(complete)
        try:
            return await asyncio.wait_for(result, timeout_s)
        finally:
            waiter.remove_done_callback(complete)
            if not result.done():
                result.cancel()

    async def _read_loop(self) -> None:
        try:
            while True:
                chunk = await self._reader.read(self._read_size)
                if not chunk:
                    raise BackendDisconnectedError("Enhanced serial connection closed")
                try:
                    messages = self._parser.feed(chunk)
                except ProtocolError as exc:
                    self._set_terminal(backend_input_error_from_protocol(exc))
                    return
                await self._dispatch_batch(messages, received_at_monotonic=self._clock())
                if self._terminal_error is not None:
                    return
                if self._parser.terminal_error is not None:
                    self._set_terminal(
                        backend_input_error_from_protocol(self._parser.terminal_error)
                    )
                    return
                if not self._uart_ready or not self._uart_batch_negotiated:
                    # Acquisition traffic must leave time for the startup requests.
                    await asyncio.sleep(0)
        except asyncio.CancelledError:
            raise
        except (BackendDisconnectedError, BackendInputError) as exc:
            self._set_terminal(exc)
        except Exception as exc:
            error = BackendDisconnectedError("Enhanced serial read failed")
            error.__cause__ = exc
            self._set_terminal(error)
        finally:
            await self._close_resource()

    async def _dispatch_batch(
        self, messages: list[DeviceMessage], *, received_at_monotonic: float
    ) -> None:
        info = self._info
        received_hello = False
        if info is None:
            validated_info = self._validated_initial_info(messages)
            if validated_info is not None:
                self._info = validated_info
                self._complete_hello_waiter()
        for message in messages:
            if info is None:
                if not isinstance(message, HelloMessage):
                    self._set_terminal(
                        BackendInputError(
                            "Expected Enhanced hello as the first message",
                            backend_mode="enhanced",
                        )
                    )
                    return
                info = normalize_enhanced_hello(message, port=self._port)
                received_hello = True
                continue
            if isinstance(message, DutVioMessage) and (
                "power_sense" not in info.capabilities or not self._power_sense_enabled
            ):
                self._set_terminal(
                    BackendInputError(
                        "Enhanced voltage observation is not enabled", backend_mode="enhanced"
                    )
                )
                return
            if isinstance(message, UartBatchMessage):
                if not self._uart_batch_enabled:
                    raise BackendInputError(
                        "Enhanced UART batch arrived before opt-in", backend_mode="enhanced"
                    )
                await self._admit_observations(message.chunks, received_at_monotonic)
                continue
            if enhanced_message_timestamp_us(message) is not None:
                if self._uart_ready:
                    await self._admit_observations((message,), received_at_monotonic)
                continue
            if self._info is not None and isinstance(
                message,
                (CommandSuccessMessage, CommandErrorMessage),
            ):
                if self._parser.terminal_error is not None:
                    continue
                pending = self._pending_response
                if pending is None or pending.done():
                    self._set_terminal(
                        BackendInputError(
                            "Enhanced command response has no pending request",
                            backend_mode="enhanced",
                        )
                    )
                    break
                if self._pending_uart_batch:
                    if isinstance(message, CommandErrorMessage):
                        if message.error != "invalid_command":
                            raise BackendInputError(
                                f"Debug Helper rejected UART batch opt-in: {message.detail}",
                                operation="enable_uart_batch", backend_mode="enhanced",
                            )
                    elif not message.uart_batch:
                        raise BackendInputError(
                            "Enhanced UART batch acknowledgement does not match request",
                            operation="enable_uart_batch", backend_mode="enhanced",
                        )
                    else:
                        self._uart_batch_enabled = True
                    self._uart_batch_negotiated = True
                if isinstance(message, CommandSuccessMessage):
                    if message.uart_batch and not self._pending_uart_batch:
                        raise BackendInputError(
                            "Enhanced UART batch acknowledgement has no matching request",
                            operation="enable_uart_batch", backend_mode="enhanced",
                        )
                    requested = self._pending_uart_baudrate
                    if message.baudrate != requested or (
                        requested is not None and message.timestamp_us is None
                    ):
                        self._set_terminal(BackendInputError(
                            "Enhanced UART configuration acknowledgement does not match request",
                            operation="configure_uart", backend_mode="enhanced",
                        ))
                        break
                    if requested is not None:
                        self._uart_cutover_us = message.timestamp_us
                        self._uart_ready = True
                if self._pending_sense_enabled is not None and isinstance(
                    message, CommandSuccessMessage
                ):
                    if message.timestamp_us is None or message.bytes_accepted is not None:
                        self._set_terminal(
                            BackendInputError(
                                "Enhanced voltage configuration ACK is ambiguous",
                                backend_mode="enhanced",
                            )
                        )
                        break
                    self._power_sense_enabled = self._pending_sense_enabled
                pending.set_result(message)
                continue
            if self._parser.terminal_error is not None:
                break
            self._set_terminal(
                BackendInputError(
                    "Unexpected Enhanced message after hello",
                    backend_mode="enhanced",
                )
            )
            break
        if self._info is None:
            self._info = info
        parser_error = self._parser.terminal_error
        if parser_error is not None:
            self._set_terminal(backend_input_error_from_protocol(parser_error))
        elif received_hello and self._terminal_error is None:
            self._complete_hello_waiter()

    async def _admit_observations(
        self, messages: tuple[DeviceMessage, ...], received_at_monotonic: float,
    ) -> None:
        timestamp = enhanced_message_timestamp_us(messages[0])
        assert timestamp is not None
        if self._uart_cutover_us is not None and timestamp < self._uart_cutover_us:
            raise BackendInputError(
                "Enhanced event timestamp precedes the UART configuration cutover",
                operation="configure_uart", backend_mode="enhanced",
            )
        segment = self._segment or enhanced_segment_context(self._segment_id, timestamp)
        events = [
            normalize_enhanced_message(
                message,
                segment_id=self._segment_id,
                source_origin_us=segment.timestamp.source_origin_us,
                received_at_monotonic=received_at_monotonic,
            )
            for message in messages
        ]
        self._segment = segment
        self._segment_ready.set()
        for event in events:
            assert event is not None
            self._events_awaiting_admission.append(event)
        while self._events_awaiting_admission:
            event = self._events_awaiting_admission[0]
            if not self._uart_batch_negotiated:
                # The owner cannot consume evidence until the reply completes startup.
                try:
                    self._events.put_nowait(event)
                except asyncio.QueueFull as exc:
                    raise BackendInputError(
                        "Enhanced evidence queue filled during UART batch negotiation",
                        operation="enable_uart_batch", backend_mode="enhanced",
                    ) from exc
            else:
                await self._events.put(event)
            self._events_awaiting_admission.popleft()

    def _validated_initial_info(
        self,
        messages: list[DeviceMessage],
    ) -> BackendInfo | None:
        """Return hello info only when its complete parser batch is valid."""

        if self._parser.terminal_error is not None:
            return None
        info: BackendInfo | None = None
        segment: SegmentContext | None = None
        for message in messages:
            if info is None:
                if not isinstance(message, HelloMessage):
                    return None
                info = normalize_enhanced_hello(message, port=self._port)
                continue
            if isinstance(message, DutVioMessage):
                return None
            timestamp_us = enhanced_message_timestamp_us(message)
            if timestamp_us is None:
                return None
            if segment is None:
                segment = enhanced_segment_context(self._segment_id, timestamp_us)
            event = normalize_enhanced_message(
                message,
                segment_id=self._segment_id,
                source_origin_us=segment.timestamp.source_origin_us,
            )
            assert event is not None
        return info

    async def request(self, command: bytes, timeout_s: float) -> DeviceMessage:
        """Write one command and wait for the sole reader to route its response."""

        return await self._request(command, timeout_s)

    async def configure_power_sense(self, *, enabled: bool, timeout_s: float) -> bool:
        """Negotiate observations under the existing serialized command owner."""
        command = ConfigurePowerSenseCommand(enabled).to_ndjson()
        if "power_sense" not in self.info.capabilities:
            raise BackendInputError(
                "Enhanced helper does not advertise power_sense", backend_mode="enhanced"
            )
        response = await self._request(command, timeout_s, sense_enabled=enabled)
        return isinstance(response, CommandSuccessMessage)

    @asynccontextmanager
    async def _command_slot(self, deadline: float) -> AsyncIterator[None]:
        loop = asyncio.get_running_loop()
        acquire = asyncio.create_task(self._command_lock.acquire())
        try:
            ready, _ = await asyncio.wait({acquire}, timeout=deadline - loop.time())
            if not ready or loop.time() >= deadline:
                raise TransportTimeoutError("Timed out waiting for the Enhanced command slot")
            yield
        finally:
            if not acquire.done():
                acquire.cancel()
                with suppress(asyncio.CancelledError):
                    await acquire
            if not acquire.cancelled() and acquire.result():
                self._command_lock.release()

    async def _request(
        self, command: bytes, timeout_s: float, *, sense_enabled: bool | None = None,
        uart_baudrate: int | None = None, uart_batch: bool = False,
    ) -> DeviceMessage:
        validate_host_command_frame(command)
        _validate_timeout(timeout_s, field="Enhanced command timeout")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        async with self._command_slot(deadline):
            self._raise_if_terminal()
            response: asyncio.Future[DeviceMessage] = loop.create_future()
            response.add_done_callback(_consume_response_waiter_exception)
            self._pending_response = response
            self._pending_sense_enabled = sense_enabled
            self._pending_uart_baudrate = uart_baudrate
            self._pending_uart_batch = uart_batch
            try:
                write_task = asyncio.create_task(
                    self._writer.write_frame(command),
                    name="dutchmate-enhanced-serial-writer",
                )
                self._active_write_task = write_task
                written, _ = await asyncio.wait({write_task}, timeout=deadline - loop.time())
                if not written or loop.time() >= deadline:
                    raise asyncio.TimeoutError
                write_task.result()
                self._active_write_task = None
                replied, _ = await asyncio.wait({response}, timeout=deadline - loop.time())
                if not replied or loop.time() >= deadline:
                    raise asyncio.TimeoutError
                return response.result()
            except asyncio.TimeoutError as exc:
                disconnected = BackendDisconnectedError(
                    "Enhanced command response timed out; connection closed"
                )
                self._set_terminal(disconnected, cancel_pending_response=True)
                await self._terminate(disconnected)
                raise TransportTimeoutError(
                    "Timed out waiting for Enhanced command response",
                ) from exc
            except TransportWriteError:
                disconnected = BackendDisconnectedError(
                    "Enhanced command write failed; connection closed"
                )
                self._set_terminal(disconnected, cancel_pending_response=True)
                await self._terminate(disconnected)
                raise
            except asyncio.CancelledError:
                terminal_error = self._terminal_error
                if terminal_error is not None:
                    raise terminal_error from None
                disconnected = BackendDisconnectedError(
                    "Enhanced command cancelled after transmission began"
                )
                self._set_terminal(disconnected, cancel_pending_response=True)
                await asyncio.shield(self._terminate(disconnected))
                raise
            finally:
                self._active_write_task = None
                if self._pending_response is response:
                    self._pending_response = None
                    self._pending_sense_enabled = None
                    self._pending_uart_baudrate = None
                    self._pending_uart_batch = False

    def _complete_hello_waiter(self) -> None:
        info = self._info
        assert info is not None
        waiter = self._hello_waiter
        if waiter is not None and not waiter.done():
            waiter.set_result(info)

    async def receive_event(self, timeout_s: float | None = None) -> BackendEvent | None:
        """Return one queued evidence event, timeout, or the terminal read failure."""

        if timeout_s is not None:
            _validate_timeout(
                timeout_s,
                field="Enhanced receive timeout",
                allow_zero=True,
            )
        if not self._events.empty():
            return self._events.get_nowait()
        self._raise_if_terminal()

        event_task = asyncio.create_task(self._events.get())
        terminal_task = asyncio.create_task(self._terminal.wait())
        try:
            done, _ = await asyncio.wait(
                {event_task, terminal_task},
                timeout=timeout_s,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                return None
            if event_task in done:
                return event_task.result()
            if not self._events.empty():
                return self._events.get_nowait()
            self._raise_if_terminal()
            raise AssertionError("terminal event set without terminal error")
        finally:
            for task in (event_task, terminal_task):
                if not task.done():
                    task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    async def wait_for_segment(
        self,
        timeout_s: float | None = None,
    ) -> SegmentContext | None:
        """Wait for timestamp provenance without consuming queued evidence."""

        if timeout_s is not None:
            _validate_timeout(
                timeout_s,
                field="Enhanced segment timeout",
                allow_zero=True,
            )
        if self._segment is not None:
            return self._segment
        self._raise_if_terminal()
        segment_task = asyncio.create_task(self._segment_ready.wait())
        terminal_task = asyncio.create_task(self._terminal.wait())
        try:
            done, _ = await asyncio.wait(
                {segment_task, terminal_task},
                timeout=timeout_s,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not done:
                return None
            if self._segment_ready.is_set():
                assert self._segment is not None
                return self._segment
            self._raise_if_terminal()
            raise AssertionError("terminal event set without terminal error")
        finally:
            for task in (segment_task, terminal_task):
                if not task.done():
                    task.cancel()
                with suppress(asyncio.CancelledError):
                    await task


    async def close_and_drain_events(self) -> tuple[BackendEvent, ...]:
        """Stop physical receive and return every event already normalized."""

        await self.close()
        drained: list[BackendEvent] = []
        while not self._events.empty():
            drained.append(self._events.get_nowait())
        drained.extend(self._events_awaiting_admission)
        self._events_awaiting_admission.clear()
        return tuple(drained)

    def _set_terminal(
        self,
        error: BackendDisconnectedError | BackendInputError,
        *,
        cancel_pending_response: bool = False,
    ) -> None:
        if self._terminal_error is not None:
            return
        self._terminal_error = error
        self._terminal.set()
        waiter = self._hello_waiter
        if waiter is not None and not waiter.done():
            waiter.set_exception(error)
        response = self._pending_response
        if response is not None and not response.done():
            if cancel_pending_response:
                response.cancel()
            else:
                response.set_exception(error)
        write_task = self._active_write_task
        if (
            write_task is not None
            and write_task is not asyncio.current_task()
            and not write_task.done()
        ):
            write_task.cancel()

    def _raise_if_terminal(self) -> None:
        if self._terminal_error is not None:
            raise self._terminal_error

    async def _close_resource(self) -> None:
        task = self._resource_close_task
        if task is None:
            task = asyncio.create_task(
                self._run_resource_close(),
                name="dutchmate-enhanced-serial-resource-close",
            )
            self._resource_close_task = task
        await asyncio.shield(task)

    async def _run_resource_close(self) -> None:
        try:
            await self._reader.close()
        except BaseException as exc:
            self._resource_close_error = exc

    async def _terminate(
        self,
        error: BackendDisconnectedError | BackendInputError,
    ) -> None:
        self._set_terminal(error)
        write_task = self._active_write_task
        if (
            write_task is not None
            and write_task is not asyncio.current_task()
            and not write_task.done()
        ):
            write_task.cancel()
            with suppress(asyncio.CancelledError):
                await write_task
        task = self._reader_task
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        await self._close_resource()

    async def close(self) -> None:
        """Terminalize the adapter and close the owned reader exactly once."""

        async with self._close_lock:
            if self._closed:
                await self._close_resource()
            else:
                self._closed = True
                await self._terminate(
                    BackendDisconnectedError("Enhanced serial adapter is closed")
                )
            if self._resource_close_error is not None:
                raise self._resource_close_error


def _validate_timeout(
    value: float,
    *,
    field: str,
    allow_zero: bool = False,
) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a finite number")
    if not math.isfinite(value) or value < 0 or (value == 0 and not allow_zero):
        qualifier = "non-negative" if allow_zero else "positive"
        raise ValueError(f"{field} must be finite and {qualifier}")


def _consume_hello_waiter_exception(waiter: asyncio.Future[BackendInfo]) -> None:
    if not waiter.cancelled():
        waiter.exception()


def _consume_response_waiter_exception(waiter: asyncio.Future[DeviceMessage]) -> None:
    if not waiter.cancelled():
        waiter.exception()
