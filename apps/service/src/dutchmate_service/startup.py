"""Device Core Service startup configuration helpers."""

from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import Final, NoReturn, Protocol

from dutchmate_core.backends.basic import (
    BasicBackendConnection,
    BasicBackendEventSource,
    open_basic_backend_connection,
)
from dutchmate_core.backends.contracts import ControlState
from dutchmate_core.backends.selection import select_backend_settings
from dutchmate_core.evidence.recorder import ContinuousEvidenceRecorder
from dutchmate_core.gpio_config.config import (
    HardwareGpioConfig,
    load_hardware_gpio_config,
    parse_hardware_gpio_config,
)
from dutchmate_core.gpio_config.modes import GpioControlChannelState, GpioRoleName
from dutchmate_core.profile import DutProfile
from dutchmate_core.runtime import DeviceCoreRuntime, DeviceCoreRuntimeError, DeviceCoreStatus
from dutchmate_core.session_store.store import (
    DEFAULT_SESSION_EVIDENCE_BUDGET_BYTES,
    SessionStore,
)
from dutchmate_service.backend_reconnect import (
    ReplaceableDeviceControl,
    ReplaceableUartSender,
    backend_snapshot,
    build_basic_capture_reconnect,
    build_enhanced_capture_reconnect,
)
from dutchmate_service.enhanced_async import open_enhanced_async_host

DEFAULT_CONFIG_PATH: Final = Path(".dutchmate/config.toml")


class StartupConfigRuntime(Protocol):
    """Runtime surface needed to apply startup hardware configuration."""

    def status(self) -> DeviceCoreStatus:
        """Return current runtime status."""

    def apply_hardware_config(
        self,
        config: HardwareGpioConfig,
    ) -> dict[GpioRoleName, GpioControlChannelState]:
        """Apply configured hardware control mappings."""


def load_startup_hardware_config(path: Path = DEFAULT_CONFIG_PATH) -> HardwareGpioConfig:
    """Load startup hardware configuration, treating a missing file as empty config."""

    try:
        return load_hardware_gpio_config(path)
    except FileNotFoundError:
        return parse_hardware_gpio_config({})


def apply_startup_hardware_config(
    runtime: StartupConfigRuntime,
    config: HardwareGpioConfig,
) -> bool:
    """Apply startup GPIO mappings if a Debug Helper is already connected."""

    if not config.controls:
        return False
    status = runtime.status()
    if not status.connected or status.backend_mode == "basic":
        return False

    runtime.apply_hardware_config(config)
    return True


def build_startup_runtime(
    *,
    session_root: Path | str,
    session_evidence_budget_bytes: int = DEFAULT_SESSION_EVIDENCE_BUDGET_BYTES,
    session_max_count: int | None = None,
    profile: DutProfile | None = None,
    monotonic_clock: Callable[[], float] | None = None,
) -> DeviceCoreRuntime:
    """Build the service runtime for one explicitly selected backend."""

    session_store = SessionStore(
        root=session_root,
        evidence_budget_bytes=session_evidence_budget_bytes,
        max_count=session_max_count,
    )
    session_store.recover_stale_sessions()
    reconnect_clock = monotonic_clock or time.monotonic

    if profile is None:
        return DeviceCoreRuntime(
            device_control=_UnavailableDeviceControl(),
            session_store=session_store,
            capture_clock=monotonic_clock,
        )

    backend_settings = select_backend_settings(profile.backend_settings)
    if profile.backend_mode == "basic":
        connection = open_basic_backend_connection(backend_settings)
        basic_source = BasicBackendEventSource(connection, segment_id=0)
        initial_snapshot = basic_source.snapshot
        recorder = ContinuousEvidenceRecorder(
            source=basic_source,
            session_store=session_store,
            profile=profile,
            backend_snapshot=initial_snapshot,
        )
        reconnect = None
        try:
            sender = ReplaceableUartSender(connection)
            control = ReplaceableDeviceControl(_UnavailableDeviceControl(connection))
            reconnect = build_basic_capture_reconnect(
                settings=backend_settings,
                source_owner=recorder,
                expected_snapshot=initial_snapshot,
                open_connection=open_basic_backend_connection,
                sender=sender,
                monotonic_clock=reconnect_clock,
            )
            runtime = DeviceCoreRuntime(
                device_control=control,
                uart_sender=sender,
                session_store=session_store,
                capture_clock=monotonic_clock,
                backend_reconnect=reconnect,
                connection_owner=reconnect,
                profile=profile,
                evidence_recorder=recorder,
            )
            runtime.record_backend_connection(initial_snapshot.info)
            reconnect.start()
        except BaseException:
            if reconnect is not None:
                with suppress(BaseException):
                    reconnect.close()
            with suppress(BaseException):
                recorder.close()
            raise
        return runtime

    serial_port = backend_settings.serial_port
    if serial_port is None:
        return DeviceCoreRuntime(
            device_control=_UnavailableDeviceControl(),
            session_store=session_store,
            capture_clock=monotonic_clock,
            profile=profile,
        )

    # Every physical connection must timestamp receipts in the status clock's domain.
    open_enhanced_host = partial(open_enhanced_async_host, monotonic_clock=reconnect_clock)
    deadline = reconnect_clock() + profile.reconnect_timeout_s
    enhanced_host = open_enhanced_host(
        port=serial_port,
        baudrate=backend_settings.baudrate,
        segment_id=0,
        deadline=deadline,
    )
    try:
        remaining = deadline - reconnect_clock()
        segment = enhanced_host.segment or (
            enhanced_host.wait_for_segment(remaining) if remaining > 0 else None
        )
        if segment is None or reconnect_clock() >= deadline:
            raise DeviceCoreRuntimeError(
                "Enhanced backend did not establish timestamp provenance before startup"
            )
    except BaseException:
        with suppress(BaseException):
            enhanced_host.close()
        raise
    initial_snapshot = backend_snapshot(
        info=enhanced_host.info,
        segment=segment,
        tx_enabled=backend_settings.tx_enabled,
        baudrate=backend_settings.baudrate,
    )
    recorder = ContinuousEvidenceRecorder(
        source=enhanced_host,
        session_store=session_store,
        profile=profile,
        backend_snapshot=initial_snapshot,
    )
    reconnect = None
    try:
        control = ReplaceableDeviceControl(enhanced_host)
        sender = ReplaceableUartSender(enhanced_host)
        reconnect = build_enhanced_capture_reconnect(
            settings=backend_settings,
            source_owner=recorder,
            expected_info=initial_snapshot.info,
            expected_snapshot=initial_snapshot,
            control=control,
            sender=sender,
            open_host=open_enhanced_host,
            monotonic_clock=reconnect_clock,
        )
        runtime = DeviceCoreRuntime(
            device_control=control,
            uart_sender=sender,
            session_store=session_store,
            capture_clock=monotonic_clock,
            backend_reconnect=reconnect,
            connection_owner=reconnect,
            profile=profile,
            evidence_recorder=recorder,
        )
        runtime.record_backend_connection(initial_snapshot.info)
        reconnect.start()
    except BaseException:
        if reconnect is not None:
            with suppress(BaseException):
                reconnect.close()
        with suppress(BaseException):
            recorder.close()
        raise
    return runtime


class _UnavailableDeviceControl:
    def __init__(self, resource: BasicBackendConnection | None = None) -> None:
        self._resource = resource

    def configure_gpio_mode(
        self,
        *,
        channel: str,
        mode: str,
        active_level: str,
        idle_level: str | None,
    ) -> int | None:
        self._raise_unavailable()

    def pulse_control(self, *, channel: str, pulse_ms: int) -> int | None:
        self._raise_unavailable()

    def set_control_state(self, *, channel: str, state: ControlState) -> int | None:
        self._raise_unavailable()

    def _raise_unavailable(self) -> NoReturn:
        if self._resource is not None:
            raise DeviceCoreRuntimeError("Basic backend does not support Debug Helper commands")
        raise DeviceCoreRuntimeError("Serial transport is not configured")
