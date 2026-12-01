"""Synchronous service facade for one owner-loop Enhanced async adapter."""

from __future__ import annotations

import asyncio
import threading
import time
from collections import deque
from collections.abc import Callable, Coroutine
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar

from dutchmate_core.backends.contracts import (
    BackendDisconnectedError,
    BackendEvent,
    BackendInfo,
    BackendUartSendResult,
    ControlState,
    SegmentContext,
    mark_open_cleanup,
)
from dutchmate_core.backends.enhanced import (
    DEFAULT_ENHANCED_COMMAND_TIMEOUT_S,
    AsyncEnhancedDeviceControl,
    AsyncEnhancedUartSender,
)
from dutchmate_core.backends.enhanced_serial_io import (
    open_async_enhanced_serial_adapter,
)
from dutchmate_core.device_connection.parser import DeviceMessage
from dutchmate_core.device_connection.transport import TransportTimeoutError, TransportWriteError

DEFAULT_ENHANCED_EVENT_POLL_TIMEOUT_S = 0.1
T = TypeVar("T")


class _AsyncEnhancedAdapter(Protocol):
    """The one async resource the service host owns on its loop."""

    @property
    def info(self) -> BackendInfo: ...

    @property
    def segment_id(self) -> int: ...

    @property
    def segment(self) -> SegmentContext | None: ...

    async def request(self, command: bytes, timeout_s: float) -> DeviceMessage: ...

    async def configure_power_sense(self, *, enabled: bool, timeout_s: float) -> bool: ...

    async def receive_event(
        self,
        timeout_s: float | None = None,
    ) -> BackendEvent | None: ...

    async def wait_for_segment(self, timeout_s: float) -> SegmentContext | None: ...


    async def close_and_drain_events(self) -> tuple[BackendEvent, ...]: ...

    async def close(self) -> None: ...


class OpenAsyncEnhancedAdapter(Protocol):
    """Open the one adapter that the service host will own."""

    def __call__(
        self,
        *,
        port: str,
        segment_id: int,
        baudrate: int,
        monotonic_clock: Callable[[], float],
    ) -> Coroutine[Any, Any, _AsyncEnhancedAdapter]: ...


@dataclass(frozen=True, slots=True)
class _OpenedHost:
    adapter: _AsyncEnhancedAdapter
    control: AsyncEnhancedDeviceControl
    uart_sender: AsyncEnhancedUartSender
    info: BackendInfo
    segment_id: int
    segment: SegmentContext | None


class EnhancedAsyncHost:
    """Own one asyncio loop and expose its Enhanced adapter synchronously."""

    def __init__(self) -> None:
        self._observation_lock = threading.Lock()
        self._observation_result: bool | None = None
        self._state_lock = threading.Lock()
        self._loop_ready = threading.Event()
        self._close_complete = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._owner_thread_id: int | None = None
        self._closing = False
        self._closed = False
        self._close_error: BaseException | None = None
        self._adapter: _AsyncEnhancedAdapter | None = None
        self._control: AsyncEnhancedDeviceControl | None = None
        self._uart_sender: AsyncEnhancedUartSender | None = None
        self._info: BackendInfo | None = None
        self._segment_id: int | None = None
        self._segment: SegmentContext | None = None
        self._drained_events: deque[BackendEvent] = deque()
        self._inflight: set[Future[Any]] = set()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="dutchmate-enhanced-async-host",
        )
        self._thread.start()
        self._loop_ready.wait()

    @property
    def owner_thread_id(self) -> int:
        """Return the owner-loop thread identity for lifecycle diagnostics."""

        with self._state_lock:
            if self._owner_thread_id is None:
                raise RuntimeError("Enhanced async host owner loop is unavailable")
            return self._owner_thread_id

    @property
    def info(self) -> BackendInfo:
        with self._state_lock:
            if self._info is None:
                raise RuntimeError("Enhanced async host is not ready")
            return self._info

    @property
    def segment_id(self) -> int:
        with self._state_lock:
            if self._segment_id is None:
                raise RuntimeError("Enhanced async host is not ready")
            return self._segment_id

    @property
    def segment(self) -> SegmentContext | None:
        with self._state_lock:
            return self._segment

    def initialize_observation(self) -> bool:
        """Enable optional telemetry once for this physical connection."""
        with self._observation_lock:
            if self._observation_result is None:
                adapter = self._adapter_for_operation()
                if "power_sense" not in self.info.capabilities:
                    self._observation_result = True
                else:
                    try:
                        self._observation_result = self._submit(
                            lambda: adapter.configure_power_sense(
                                enabled=True, timeout_s=DEFAULT_ENHANCED_COMMAND_TIMEOUT_S
                            )
                        )
                    except (TransportTimeoutError, TransportWriteError) as exc:
                        raise BackendDisconnectedError(
                            "Enhanced observation configuration timed out"
                            if isinstance(exc, TransportTimeoutError)
                            else "Enhanced observation configuration write failed"
                        ) from exc
            return self._observation_result

    def configure_gpio_mode(
        self,
        *,
        channel: str,
        mode: str,
        active_level: str,
        idle_level: str | None,
    ) -> int | None:
        control = self._control_for_operation()
        return self._submit(
            lambda: control.configure_gpio_mode(
                channel=channel,
                mode=mode,
                active_level=active_level,
                idle_level=idle_level,
            )
        )

    def pulse_control(self, *, channel: str, pulse_ms: int) -> int | None:
        control = self._control_for_operation()
        return self._submit(
            lambda: control.pulse_control(channel=channel, pulse_ms=pulse_ms)
        )

    def set_control_state(
        self,
        *,
        channel: str,
        state: ControlState,
    ) -> int | None:
        control = self._control_for_operation()
        return self._submit(
            lambda: control.set_control_state(channel=channel, state=state)
        )

    def send_uart(
        self, data: bytes, *, timeout_s: float | None = None,
        cancellation: threading.Event | None = None,
    ) -> BackendUartSendResult:
        sender = self._uart_sender_for_operation()
        return self._submit(
            lambda: sender.send_uart(data, timeout_s=timeout_s, cancellation=cancellation),
        )

    def read_event(self) -> BackendEvent | None:
        return self._read_event(DEFAULT_ENHANCED_EVENT_POLL_TIMEOUT_S)

    def read_event_nowait(self) -> BackendEvent | None:
        """Poll queued evidence on its owner loop without waiting for input."""

        return self._read_event(0)

    def _read_event(self, timeout_s: float) -> BackendEvent | None:
        with self._state_lock:
            if self._drained_events:
                return self._drained_events.popleft()
            if self._closed:
                raise BackendDisconnectedError("Enhanced async host is closed")
        adapter = self._adapter_for_operation()
        event, segment = self._submit(lambda: self._receive_event(adapter, timeout_s))
        with self._state_lock:
            self._segment = segment
        return event

    def wait_for_segment(self, timeout_s: float) -> SegmentContext | None:
        adapter = self._adapter_for_operation()
        segment = self._submit(lambda: adapter.wait_for_segment(timeout_s))
        with self._state_lock:
            self._segment = segment
        return segment


    def close(self) -> None:
        """Terminalize the adapter once, then stop and join its owner loop."""

        if threading.get_ident() == self.owner_thread_id:
            raise RuntimeError("Enhanced async host cannot close on its owner thread")

        with self._state_lock:
            if self._closed:
                retained_error = self._close_error
                if retained_error is not None:
                    raise retained_error
                return
            if self._closing:
                first_closer = False
            else:
                self._closing = True
                first_closer = True
            loop = self._loop
            adapter = self._adapter
            inflight = tuple(self._inflight)

        if not first_closer:
            self._close_complete.wait()
            retained_error = self._close_error
            if retained_error is not None:
                raise retained_error
            return

        close_error: BaseException | None = None
        try:
            if loop is not None and adapter is not None:
                future = asyncio.run_coroutine_threadsafe(
                    adapter.close_and_drain_events(), loop
                )
                drained_events = future.result()
                with self._state_lock:
                    self._drained_events.extend(drained_events)
        except BaseException as exc:
            close_error = exc
        finally:
            for pending in inflight:
                with suppress(BaseException):
                    pending.result()
            try:
                if loop is not None:
                    loop.call_soon_threadsafe(loop.stop)
                self._thread.join()
            except BaseException as exc:
                if close_error is None:
                    close_error = exc
            finally:
                with self._state_lock:
                    self._close_error = close_error
                    self._closed = True
                self._close_complete.set()
        if close_error is not None:
            raise close_error

    @property
    def has_pending_events(self) -> bool:
        """Report normalized events retained for recorder shutdown draining."""

        with self._state_lock:
            return bool(self._drained_events)

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        with self._state_lock:
            self._loop = loop
            self._owner_thread_id = threading.get_ident()
        self._loop_ready.set()
        try:
            loop.run_forever()
        finally:
            loop.close()

    def _submit(self, operation: Callable[[], Coroutine[Any, Any, T]]) -> T:
        with self._state_lock:
            if self._closing or self._closed:
                raise RuntimeError("Enhanced async host is closed")
            loop = self._loop
            if loop is None:
                raise RuntimeError("Enhanced async host owner loop is unavailable")
            future = asyncio.run_coroutine_threadsafe(operation(), loop)
            self._inflight.add(future)
        future.add_done_callback(self._forget_submission)
        return future.result()

    def _forget_submission(self, future: Future[Any]) -> None:
        with self._state_lock:
            self._inflight.discard(future)

    def _control_for_operation(self) -> AsyncEnhancedDeviceControl:
        with self._state_lock:
            if self._control is None:
                raise RuntimeError("Enhanced async host is not ready")
            return self._control

    def _uart_sender_for_operation(self) -> AsyncEnhancedUartSender:
        with self._state_lock:
            if self._uart_sender is None:
                raise RuntimeError("Enhanced async host is not ready")
            return self._uart_sender

    def _adapter_for_operation(self) -> _AsyncEnhancedAdapter:
        with self._state_lock:
            if self._adapter is None:
                raise RuntimeError("Enhanced async host is not ready")
            return self._adapter

    async def _receive_event(
        self,
        adapter: _AsyncEnhancedAdapter,
        timeout_s: float,
    ) -> tuple[BackendEvent | None, SegmentContext | None]:
        event = await adapter.receive_event(timeout_s)
        return event, adapter.segment

    def _install(self, opened: _OpenedHost) -> None:
        with self._state_lock:
            self._adapter = opened.adapter
            self._control = opened.control
            self._uart_sender = opened.uart_sender
            self._info = opened.info
            self._segment_id = opened.segment_id
            self._segment = opened.segment

    def _stop_failed_open(self) -> None:
        with self._state_lock:
            self._closing = True
            loop = self._loop
        try:
            if loop is not None:
                loop.call_soon_threadsafe(loop.stop)
            self._thread.join()
        finally:
            with self._state_lock:
                self._closed = True
            self._close_complete.set()


async def _open_host_on_owner_loop(
    *,
    port: str,
    baudrate: int,
    segment_id: int,
    open_adapter: OpenAsyncEnhancedAdapter,
    monotonic_clock: Callable[[], float],
    deadline: float | None,
) -> _OpenedHost:
    remaining = None if deadline is None else deadline - monotonic_clock()
    if remaining is not None and remaining <= 0:
        error = TimeoutError("Enhanced ownership deadline expired before opening the helper")
        mark_open_cleanup(error, True)
        raise error
    opening = open_adapter(
        port=port,
        baudrate=baudrate,
        segment_id=segment_id,
        monotonic_clock=monotonic_clock,
    )
    try:
        adapter = await asyncio.wait_for(opening, remaining)
    except asyncio.TimeoutError as exc:
        confirmed = getattr(exc.__cause__, "cleanup_confirmed", None)
        if confirmed is not None:
            mark_open_cleanup(exc, confirmed)
        raise
    try:
        return _OpenedHost(
            adapter=adapter,
            control=AsyncEnhancedDeviceControl(adapter),
            uart_sender=AsyncEnhancedUartSender(adapter, baudrate=baudrate),
            info=adapter.info,
            segment_id=adapter.segment_id,
            segment=adapter.segment,
        )
    except BaseException as primary_error:
        try:
            await adapter.close()
        except BaseException:
            mark_open_cleanup(primary_error, False)
        else:
            mark_open_cleanup(primary_error, True)
        raise


def open_enhanced_async_host(
    *,
    port: str,
    baudrate: int,
    segment_id: int,
    open_adapter: OpenAsyncEnhancedAdapter = open_async_enhanced_serial_adapter,
    monotonic_clock: Callable[[], float] = time.monotonic,
    deadline: float | None = None,
) -> EnhancedAsyncHost:
    """Open one ready Enhanced adapter on its permanent owner loop."""

    host = EnhancedAsyncHost()
    try:
        opened = host._submit(
            lambda: _open_host_on_owner_loop(
                port=port,
                baudrate=baudrate,
                segment_id=segment_id,
                open_adapter=open_adapter,
                monotonic_clock=monotonic_clock,
                deadline=deadline,
            )
        )
        host._install(opened)
    except BaseException as primary_error:
        try:
            host._stop_failed_open()
        except BaseException:
            mark_open_cleanup(primary_error, False)
        raise
    return host
