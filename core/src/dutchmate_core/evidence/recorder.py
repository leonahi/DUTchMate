"""Core-owned continuous backend-to-session evidence recorder."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from threading import Condition, Event, RLock, Thread
from typing import Literal, Protocol

from dutchmate_core.backends import (
    BackendDisconnectedError,
    BackendEvent,
    BackendInputError,
    BackendSnapshot,
    BufferOverflowEvent,
    BufferStatusEvent,
    DutVioEvent,
    SegmentContext,
    UartIntegrity,
    UartReceiveEvent,
)
from dutchmate_core.connection import ConnectionLifecycleError
from dutchmate_core.dut_vio import DutVioObservation
from dutchmate_core.operations.monitor import (
    EvidenceCursor,
    EvidenceRange,
    MonitorEvidence,
    MonitorEvidenceReader,
    MonitorTimestampProvenance,
)
from dutchmate_core.profile import DutProfile
from dutchmate_core.session_store.models import (
    MAX_V2_UART_BATCH_EVENTS,
    SessionHandle,
    SessionPersistenceError,
    V2EvidenceAdmission,
)
from dutchmate_core.uart_capture.processor import UartCaptureProcessor, UartCaptureResult
from dutchmate_core.workflows.capture import (
    BackendObservationInitializer,
    BufferedCaptureEventSource,
    CaptureEventSource,
    CaptureSourceHealth,
)


@dataclass(frozen=True, slots=True)
class DurableEvidenceTail:
    """Last durably published position in one active ownership session."""

    session_id: str
    next_evidence_seq: int


RecorderState = Literal[
    "connected",
    "reconnecting",
    "disconnected",
    "faulted",
    "closed",
    "released",
    "reacquiring",
]


class EvidenceRecorderStore(Protocol):
    """Schema-v2 persistence used by the authoritative recorder."""

    def retain_v2_evidence(self, session_id: str) -> Callable[[], None]: ...

    def create_v2_session(
        self,
        *,
        profile: DutProfile,
        backend_snapshot: BackendSnapshot,
    ) -> SessionHandle: ...

    def v2_action_will_rollover(
        self,
        handle: SessionHandle,
        *,
        record_type: Literal[
            "uart_tx_attempt", "uart_tx_result", "control_attempt", "control_result"
        ],
        fields: dict[str, object],
    ) -> bool: ...

    def append_v2_uart_tx_attempt(
        self,
        handle: SessionHandle,
        *,
        attempt_id: str,
        data: bytes,
        operation_id: str | None,
        transformation: dict[str, object],
    ) -> V2EvidenceAdmission: ...

    def append_v2_uart_tx_result(
        self,
        handle: SessionHandle,
        *,
        attempt_id: str,
        status: str,
        accepted_bytes: int | None,
    ) -> V2EvidenceAdmission: ...

    def append_v2_control_attempt(
        self,
        handle: SessionHandle,
        *,
        attempt_id: str,
        role: str,
        provider: str,
        parameters: dict[str, object],
        operation_id: str | None,
    ) -> V2EvidenceAdmission: ...

    def append_v2_control_result(
        self,
        handle: SessionHandle,
        *,
        attempt_id: str,
        status: str,
        device_timestamp_us: int | None = None,
    ) -> V2EvidenceAdmission: ...

    def append_v2_uart_receive(
        self,
        handle: SessionHandle,
        *,
        event: UartReceiveEvent,
        detected_patterns: Sequence[dict[str, object]] = (),
        capture_result: UartCaptureResult | None = None,
        rollover_capture_result: UartCaptureResult | None = None,
    ) -> V2EvidenceAdmission: ...

    def try_append_v2_uart_receive_batch(
        self,
        handle: SessionHandle,
        *,
        events: Sequence[UartReceiveEvent],
        capture_results: Sequence[UartCaptureResult],
    ) -> V2EvidenceAdmission | None: ...

    def v2_uart_receive_will_rollover(
        self,
        handle: SessionHandle,
        *,
        event: UartReceiveEvent,
        capture_result: UartCaptureResult,
    ) -> bool: ...

    def append_v2_line_boundary(
        self,
        handle: SessionHandle,
        *,
        results: Sequence[UartCaptureResult],
    ) -> tuple[V2EvidenceAdmission, ...]: ...

    def append_v2_buffer_overflow(
        self,
        handle: SessionHandle,
        *,
        event: BufferOverflowEvent,
        session_dropped_bytes: int | None = None,
        rollover_session_dropped_bytes: int | None = None,
    ) -> V2EvidenceAdmission: ...

    def append_v2_buffer_status(
        self,
        handle: SessionHandle,
        *,
        event: BufferStatusEvent,
        session_dropped_bytes: int | None = None,
        reported_loss: bool | None = None,
        rollover_session_dropped_bytes: int | None = None,
        rollover_reported_loss: bool | None = None,
    ) -> V2EvidenceAdmission: ...

    def append_v2_dut_vio(
        self, handle: SessionHandle, *, event: DutVioEvent
    ) -> V2EvidenceAdmission: ...

    def v2_telemetry_will_rollover(
        self,
        handle: SessionHandle,
        *,
        event: BufferOverflowEvent | BufferStatusEvent | DutVioEvent,
    ) -> bool: ...

    def v2_connection_will_rollover(
        self, handle: SessionHandle, *, event_type: str, detail: dict[str, object]
    ) -> bool: ...

    def append_v2_connection_event(
        self,
        handle: SessionHandle,
        *,
        event_type: str,
        segment_id: int | None,
        detail: dict[str, object],
    ) -> V2EvidenceAdmission: ...

    def append_v2_segment(
        self,
        handle: SessionHandle,
        *,
        backend_snapshot: BackendSnapshot,
    ) -> SessionHandle: ...

    def complete_session(
        self,
        handle: SessionHandle,
        *,
        end_reason: str = "duration_elapsed",
    ) -> None: ...

    def fail_session(
        self,
        handle: SessionHandle,
        *,
        end_reason: str,
        error_code: str,
        detail: str,
    ) -> None: ...

    def load_metadata(self, session_id: str) -> dict[str, object]: ...

    def start_v2_operation(
        self,
        handle: SessionHandle,
        *,
        operation_id: str,
        operation_type: Literal["monitor", "interact"],
        parameters: dict[str, object],
    ) -> V2EvidenceAdmission: ...

    def v2_operation_start_will_rollover(
        self,
        handle: SessionHandle,
        *,
        operation_id: str,
        operation_type: Literal["monitor", "interact"],
        parameters: dict[str, object],
    ) -> bool: ...

    def complete_v2_operation(
        self,
        handle: SessionHandle,
        *,
        operation_id: str,
        outcome: str,
        error: dict[str, object] | None = None,
        matched_condition: dict[str, object] | None = None,
        line_processing_limited: bool = False,
    ) -> V2EvidenceAdmission: ...

    def v2_operation_terminal_will_rollover(
        self,
        handle: SessionHandle,
        *,
        operation_id: str,
        outcome: str,
        error: dict[str, object] | None = None,
        matched_condition: dict[str, object] | None = None,
        line_processing_limited: bool = False,
    ) -> bool: ...

    def open_v2_monitor_evidence_reader(
        self,
        *,
        start: EvidenceCursor,
        operation_id: str,
    ) -> MonitorEvidenceReader: ...

    def summarize_v2_monitor_evidence(
        self,
        ranges: Sequence[EvidenceRange],
    ) -> tuple[UartIntegrity | None, tuple[MonitorTimestampProvenance, ...]]: ...

    def load_v2_operation_terminal(
        self,
        *,
        session_id: str,
        operation_id: str,
    ) -> dict[str, object]: ...


class ContinuousEvidenceRecorder:
    """Persist every normalized backend event through one serialized path."""

    def __init__(
        self,
        *,
        source: CaptureEventSource,
        session_store: EvidenceRecorderStore,
        profile: DutProfile,
        backend_snapshot: BackendSnapshot,
        thread_factory: Callable[..., Thread] = Thread,
    ) -> None:
        source_segment = _source_segment(source)
        if backend_snapshot.segment is None or source_segment != backend_snapshot.segment:
            raise ValueError("recorder source segment must match its backend snapshot")
        self._condition = Condition(RLock())
        self._admission_lock = RLock()
        self._session_store = session_store
        self._profile = profile
        self._source: CaptureEventSource | None = source
        self._source_segment_id = source_segment.segment_id
        self._segment = source_segment
        self._stored_segment_id = 0
        self._connection_generation = 0
        self._vio_retention_release: Callable[[], None] | None = None
        self._vio_retention_session: str | None = None
        self._health = CaptureSourceHealth(
            connected=True,
            integrity=backend_snapshot.integrity,
            backend_snapshot=backend_snapshot,
            connection_generation=0,
        )
        self._processor = UartCaptureProcessor()
        self._status_baseline: tuple[int, int] | None = None
        self._session_dropped_bytes = (
            backend_snapshot.integrity.dropped_bytes
            if backend_snapshot.integrity is not None
            and backend_snapshot.integrity.dropped_bytes is not None
            else 0
        )
        self._connection_start_dropped_bytes = self._session_dropped_bytes
        self._explicit_overflow_bytes = 0
        self._state: RecorderState = "connected"
        self._fault: BaseException | None = None
        self._replacement_allowed = False
        self._releasing = False
        self._release_close_complete = False
        self._release_drained = Event()
        self._closing = False
        self._closed = False
        self._close_complete = Event()
        self._close_error: BaseException | None = None
        self._source_close_complete = False
        self._connection_initializer: (
            Callable[[BackendSnapshot, Callable[[], None] | None], None] | None
        ) = None

        handle = session_store.create_v2_session(
            profile=profile,
            backend_snapshot=backend_snapshot,
        )
        try:
            connected = session_store.append_v2_connection_event(
                handle,
                event_type="connected",
                segment_id=0,
                detail={"connection_generation": 0},
            )
        except BaseException:
            with suppress(BaseException):
                _close_source(source)
            raise
        self._handle = connected.handle
        self._tail = DurableEvidenceTail(
            session_id=connected.handle.session_id,
            next_evidence_seq=connected.evidence_seq + 1,
        )
        self._thread = thread_factory(
            target=self._ingest,
            name="dutchmate-evidence-recorder",
            daemon=False,
        )
        try:
            self._thread.start()
        except BaseException as exc:
            with suppress(BaseException):
                _close_source(source)
            with suppress(BaseException):
                session_store.fail_session(
                    self._handle,
                    end_reason="local_ingestion_overflow",
                    error_code="recorder_start_failed",
                    detail=str(exc),
                )
            raise

    def _set_health(self, health: CaptureSourceHealth) -> None:
        """Withdraw published references before releasing their retention lease."""
        observation = health.dut_vio_observation
        session_id = observation.session_id if observation is not None else None
        previous_release = None
        if session_id != self._vio_retention_session:
            next_release = (
                self._session_store.retain_v2_evidence(session_id)
                if session_id is not None
                else None
            )
            previous_release = self._vio_retention_release
            self._vio_retention_session = session_id
            self._vio_retention_release = next_release
        self._health = health
        if previous_release is not None:
            previous_release()

    @property
    def active_session_id(self) -> str:
        with self._condition:
            return self._handle.session_id

    @staticmethod
    def _initialize_source_observation(source: CaptureEventSource) -> bool:
        if not isinstance(source, BackendObservationInitializer):
            return False
        try:
            return not source.initialize_observation()
        except (BackendInputError, BackendDisconnectedError) as exc:
            raise ConnectionLifecycleError(
                "backend_input_error", str(exc), reason="observation_initialization_failed"
            ) from exc

    def initialize_observation(self) -> None:
        """Set up the currently owned source without holding the admission lock."""
        with self._condition:
            source = self._source
        if source is None:
            return
        rejected = self._initialize_source_observation(source)
        with self._condition:
            if self._source is source and self._health.connected:
                self._set_health(replace(self._health, dut_vio_setup_rejected=rejected))

    def set_connection_initializer(
        self,
        initialize: Callable[[BackendSnapshot, Callable[[], None] | None], None],
    ) -> None:
        """Install required epoch initialization before reconnect supervision starts."""
        self._connection_initializer = initialize

    @property
    def state(self) -> RecorderState:
        with self._condition:
            return self._state

    @property
    def fault(self) -> BaseException | None:
        with self._condition:
            return self._fault

    @property
    def segment(self) -> SegmentContext:
        with self._condition:
            return self._segment

    def capture_source_health(self) -> CaptureSourceHealth:
        """Return immutable connection/integrity state for runtime status."""

        with self._condition:
            return self._health

    def durable_tail(self) -> DurableEvidenceTail:
        """Return the latest position published after durable persistence."""

        with self._condition:
            return self._tail

    def audit_uart_attempt(
        self,
        *,
        attempt_id: str,
        data: bytes,
        transformation: dict[str, object],
        operation_id: str | None,
    ) -> V2EvidenceAdmission:
        from base64 import b64encode

        return self._admit_action(
            "uart_tx_attempt",
            {
                "attempt_id": attempt_id,
                "operation_id": operation_id,
                "data_b64": b64encode(data).decode("ascii"),
                "byte_length": len(data),
                "transformation": transformation,
            },
            lambda handle: self._session_store.append_v2_uart_tx_attempt(
                handle,
                attempt_id=attempt_id,
                data=data,
                operation_id=operation_id,
                transformation=transformation,
            ),
        )

    def audit_uart_result(
        self,
        *,
        attempt_id: str,
        status: str,
        accepted_bytes: int | None,
    ) -> V2EvidenceAdmission:
        return self._admit_action(
            "uart_tx_result",
            {"attempt_id": attempt_id, "status": status, "accepted_bytes": accepted_bytes},
            lambda handle: self._session_store.append_v2_uart_tx_result(
                handle,
                attempt_id=attempt_id,
                status=status,
                accepted_bytes=accepted_bytes,
            ),
        )

    def audit_control_attempt(
        self,
        *,
        attempt_id: str,
        role: str,
        parameters: dict[str, object],
    ) -> V2EvidenceAdmission:
        return self._admit_action(
            "control_attempt",
            {
                "attempt_id": attempt_id,
                "operation_id": None,
                "role": role,
                "provider": "gpio_control",
                "parameters": parameters,
            },
            lambda handle: self._session_store.append_v2_control_attempt(
                handle,
                attempt_id=attempt_id,
                role=role,
                provider="gpio_control",
                parameters=parameters,
                operation_id=None,
            ),
        )

    def audit_control_result(
        self,
        *,
        attempt_id: str,
        status: str,
        device_timestamp_us: int | None = None,
    ) -> V2EvidenceAdmission:
        return self._admit_action(
            "control_result",
            {
                "attempt_id": attempt_id,
                "status": status,
                "device_timestamp_us": device_timestamp_us,
            },
            lambda handle: self._session_store.append_v2_control_result(
                handle,
                attempt_id=attempt_id,
                status=status,
                device_timestamp_us=device_timestamp_us,
            ),
        )

    def _admit_action(
        self,
        record_type: Literal[
            "uart_tx_attempt", "uart_tx_result", "control_attempt", "control_result"
        ],
        fields: dict[str, object],
        append: Callable[[SessionHandle], V2EvidenceAdmission],
    ) -> V2EvidenceAdmission:
        with self._admission_lock:
            with self._condition:
                if self._closing or self._closed or self._fault is not None:
                    raise RuntimeError("Authoritative evidence recording is unavailable")
                handle = self._handle
            try:
                if self._session_store.v2_action_will_rollover(
                    handle,
                    record_type=record_type,
                    fields=fields,
                ):
                    self._flush_line_state()
                    handle = self._handle
                admission = append(handle)
                self._publish_admission(admission)
                if admission.rolled_over:
                    with self._condition:
                        self._reset_integrity_after_rollover()
                return admission
            except SessionPersistenceError as exc:
                self._record_fatal(exc, end_reason="persistence_error")
                raise

    def backend_input_failed(self, error: BackendInputError) -> None:
        """Fail authoritative ownership on malformed action transport input."""

        self._record_fatal(error, end_reason="backend_input_error")

    def start_monitor_operation(
        self,
        *,
        operation_id: str,
        parameters: dict[str, object],
        operation_type: Literal["monitor", "interact"] = "monitor",
    ) -> tuple[
        EvidenceCursor,
        frozenset[tuple[str, int, int]],
        MonitorEvidenceReader,
    ]:
        """Durably start a bounded operation and snapshot pre-cursor line state."""

        with self._admission_lock:
            with self._condition:
                if self._closing or self._closed or self._fault is not None:
                    raise RuntimeError("evidence recorder cannot start Monitor")
                handle = self._handle
            if self._session_store.v2_operation_start_will_rollover(
                handle,
                operation_id=operation_id,
                operation_type=operation_type,
                parameters=parameters,
            ):
                self._flush_line_state()
                with self._condition:
                    handle = self._handle
            admission = self._session_store.start_v2_operation(
                handle,
                operation_id=operation_id,
                operation_type=operation_type,
                parameters=parameters,
            )
            self._publish_admission(admission)
            if admission.rolled_over:
                with self._condition:
                    self._reset_integrity_after_rollover()
            start = EvidenceCursor(
                admission.handle.session_id,
                _next_sequence(admission),
            )
            try:
                with self._condition:
                    session_id = admission.handle.session_id
                    stored_segment_id = self._stored_segment_id
                    incomplete_channels = frozenset(
                        (session_id, stored_segment_id, channel)
                        for segment_id, channel in self._processor.incomplete_line_keys()
                        if segment_id == stored_segment_id
                    )
                reader = self._session_store.open_v2_monitor_evidence_reader(
                    start=start,
                    operation_id=operation_id,
                )
            except SessionPersistenceError as exc:
                self._record_fatal(exc, end_reason="persistence_error")
                raise
            except BaseException as exc:
                self.complete_monitor_operation(
                    operation_id=operation_id,
                    outcome="error",
                    error={"code": "monitor_error", "detail": str(exc)},
                )
                raise
            return (
                start,
                incomplete_channels,
                reader,
            )

    def read_monitor_evidence(
        self,
        *,
        reader: MonitorEvidenceReader,
        end: EvidenceCursor,
    ) -> tuple[MonitorEvidence, ...]:
        """Read UART evidence admitted between two durable recorder positions."""

        return reader.read_to(end)

    def complete_monitor_operation(
        self,
        *,
        operation_id: str,
        outcome: str,
        error: dict[str, object] | None = None,
        matched_condition: dict[str, object] | None = None,
        line_processing_limited: bool = False,
    ) -> dict[str, object]:
        """Durably terminalize Monitor or return its lifecycle-owned terminal record."""

        with self._admission_lock:
            with self._condition:
                handle = self._handle
            metadata = self._session_store.load_metadata(handle.session_id)
            active = metadata.get("active_operations")
            if isinstance(active, dict) and operation_id in active:
                if self._session_store.v2_operation_terminal_will_rollover(
                    handle,
                    operation_id=operation_id,
                    outcome=outcome,
                    error=error,
                    matched_condition=matched_condition,
                    line_processing_limited=line_processing_limited,
                ):
                    self._flush_line_state()
                    with self._condition:
                        handle = self._handle
                try:
                    admission = self._session_store.complete_v2_operation(
                        handle,
                        operation_id=operation_id,
                        outcome=outcome,
                        error=error,
                        matched_condition=matched_condition,
                        line_processing_limited=line_processing_limited,
                    )
                except SessionPersistenceError as exc:
                    self._record_fatal(exc, end_reason="persistence_error")
                    raise
                self._publish_admission(admission)
                if admission.rolled_over:
                    with self._condition:
                        self._reset_integrity_after_rollover()
                handle = admission.handle
            return self._session_store.load_v2_operation_terminal(
                session_id=handle.session_id,
                operation_id=operation_id,
            )

    def summarize_monitor_evidence(
        self,
        ranges: Sequence[EvidenceRange],
    ) -> tuple[UartIntegrity | None, tuple[MonitorTimestampProvenance, ...]]:
        """Return range-wide integrity and timestamp provenance."""

        return self._session_store.summarize_v2_monitor_evidence(ranges)

    def wait_for_durable_tail(
        self,
        previous: DurableEvidenceTail,
        *,
        timeout_s: float,
    ) -> DurableEvidenceTail | None:
        """Wait for a different durable position without affecting ingestion."""

        with self._condition:
            changed = self._condition.wait_for(
                lambda: (
                    _tail_is_after(self._tail, previous) or self._fault is not None or self._closed
                ),
                timeout=timeout_s,
            )
            return self._tail if changed and _tail_is_after(self._tail, previous) else None

    def wait_for_disconnect(self, *, timeout_s: float) -> bool:
        """Wait until the current source has durably entered reconnecting state."""

        with self._condition:
            return (
                self._condition.wait_for(
                    lambda: self._state in {"reconnecting", "faulted", "closed"},
                    timeout=timeout_s,
                )
                and self._state == "reconnecting"
            )

    def wait_for_fault(self, *, timeout_s: float) -> bool:
        """Wait until authoritative recording has faulted."""

        with self._condition:
            return (
                self._condition.wait_for(
                    lambda: self._state in {"faulted", "closed"},
                    timeout=timeout_s,
                )
                and self._state == "faulted"
            )

    def wait_for_idle_disconnect(self, timeout_s: float) -> bool:
        """Reconnect-owner compatibility: wait for a detached-ready disconnect."""

        return self.wait_for_disconnect(timeout_s=timeout_s)

    def close_current_source_for_reconnect(self, *, idle: bool = False) -> None:
        """Detach and close the disconnected source before replacement."""

        del idle
        with self._condition:
            if (
                self._state != "reconnecting"
                or not self._replacement_allowed
                or self._source is None
                or self._closing
            ):
                raise RuntimeError("evidence recorder cannot detach source for reconnect")
            source = self._source
            self._source = None
            self._replacement_allowed = False
            self._condition.notify_all()
        try:
            _close_source(source)
        except BaseException as exc:
            self._record_fatal(exc, end_reason="backend_input_error")
            raise
        with self._condition:
            if not self._closing and self._state == "reconnecting":
                self._replacement_allowed = True
            self._condition.notify_all()

    def _connection_event(self, event_type: str) -> None:
        admission = self._session_store.append_v2_connection_event(
            self._handle,
            event_type=event_type,
            segment_id=self._stored_segment_id,
            detail={},
        )
        self._publish_admission(admission)

    def release(self) -> None:
        """Record intent, close/drain the source, and publish an intentional gap."""
        with self._admission_lock:
            with self._condition:
                if self._state != "connected" or self._closing or self._source is None:
                    raise ConnectionLifecycleError(
                        "invalid_connection_state", "Release requires connected ownership"
                    )
                source = self._source
                self._releasing = True
                self._release_close_complete = False
                self._release_drained.clear()
            try:
                self._connection_event("release_requested")
            except BaseException as exc:
                self._record_fatal(exc, end_reason="persistence_error")
                raise
        try:
            _close_source(source)
        except BaseException as exc:
            self._record_fatal(exc, end_reason="backend_input_error")
            raise
        finally:
            with self._condition:
                self._release_close_complete = True
                self._condition.notify_all()
        self._release_drained.wait()
        with self._admission_lock:
            try:
                if self._fault is not None:
                    raise RuntimeError("Recorder faulted while releasing")
                self._flush_line_state()
                self._connection_event("released")
            except BaseException as exc:
                self._record_fatal(exc, end_reason="persistence_error")
                raise
            with self._condition:
                self._state = "released"
                self._releasing = False
                self._set_health(
                    replace(
                        self._health,
                        connected=False,
                        dut_vio_observation=None,
                        dut_vio_setup_rejected=False,
                    )
                )
                self._condition.notify_all()

    def cleanup_unconfirmed(self) -> None:
        """An unclosed candidate blocks ownership, even when it was never published."""
        self._record_fatal(
            RuntimeError("Physical cleanup is unconfirmed"), end_reason="backend_input_error"
        )

    def begin_reacquire(self) -> None:
        with self._admission_lock:
            with self._condition:
                if (
                    self._closing
                    or self._fault is not None
                    or self._state not in {"released", "disconnected"}
                ):
                    raise ConnectionLifecycleError(
                        "invalid_connection_state", "Recorder cannot reacquire"
                    )
                self._state = "reacquiring"
            try:
                metadata = self._session_store.load_metadata(self._handle.session_id)
                if metadata.get("state") == "active":
                    self._connection_event("reacquire_started")
            except BaseException as exc:
                self._record_fatal(exc, end_reason="persistence_error")
                raise

    def reacquire_failed(self, *, cleanup_unknown: bool = False) -> None:
        with self._admission_lock:
            with self._condition:
                if self._fault is not None:
                    self._state = "faulted"
                    self._set_health(
                        replace(
                            self._health,
                            connected=False,
                            dut_vio_observation=None,
                            dut_vio_setup_rejected=False,
                        )
                    )
                    self._condition.notify_all()
                    return
            metadata = self._session_store.load_metadata(self._handle.session_id)
            if metadata.get("state") == "active":
                self._connection_event("reacquire_failed")
            with self._condition:
                self._state = (
                    "faulted"
                    if cleanup_unknown
                    else "released"
                    if metadata.get("state") == "active"
                    else "disconnected"
                )
                self._set_health(
                    replace(
                        self._health,
                        connected=False,
                        dut_vio_observation=None,
                        dut_vio_setup_rejected=False,
                    )
                )
                self._condition.notify_all()

    def accept_reacquired_source(
        self,
        replacement: CaptureEventSource,
        *,
        backend_snapshot: BackendSnapshot,
        before_connected: Callable[[], None] | None = None,
    ) -> None:
        self._replace_source_admitted(
            replacement,
            backend_snapshot=backend_snapshot,
            manual=True,
            before_connected=before_connected,
        )

    def _finish_release_drain(self, source: CaptureEventSource) -> bool:
        with self._condition:
            if not self._releasing:
                return False
            self._condition.wait_for(
                lambda: self._release_close_complete or self._fault is not None
            )
            if not bool(getattr(source, "has_pending_events", False)):
                if self._source is source:
                    self._source = None
                self._release_drained.set()
                self._condition.notify_all()
            return True

    def replace_source(
        self,
        replacement: CaptureEventSource,
        *,
        backend_snapshot: BackendSnapshot | None = None,
        before_connected: Callable[[], None] | None = None,
    ) -> None:
        """Durably publish a replacement segment before resuming receive."""

        self._replace_source_admitted(
            replacement,
            backend_snapshot=backend_snapshot,
            before_connected=before_connected,
        )

    def _initialize_replacement_observation(
        self,
        replacement: CaptureEventSource,
        snapshot: BackendSnapshot,
        before_connected: Callable[[], None] | None,
    ) -> bool:
        """Drain the staged source while its caller acknowledges desired setup.

        The permanent ingest worker is detached and asleep. This recorder-owned
        drainer is the sole candidate consumer until it joins before publication.
        Commands stay on the caller thread, preserving runtime mutation ownership.
        """
        physical_segment_id = _source_segment(replacement).segment_id
        done = Event()
        failures: list[BaseException] = []

        def drain() -> None:
            assert isinstance(replacement, BufferedCaptureEventSource)
            try:
                while not done.wait(0.001):
                    batch: list[BackendEvent] = []
                    for _ in range(MAX_V2_UART_BATCH_EVENTS):
                        event = replacement.read_event_nowait()
                        if event is None:
                            break
                        if event.segment_id != physical_segment_id:
                            raise BackendInputError("staged source changed its bound segment ID")
                        if not isinstance(event, UartReceiveEvent):
                            with self._admission_lock:
                                if batch:
                                    self._record_events(batch)
                                    batch = []
                                self._record_events((event,))
                        else:
                            batch.append(event)
                    if batch:
                        with self._admission_lock:
                            self._record_events(batch)
            except BaseException as exc:
                failures.append(exc)

        worker = None
        if isinstance(replacement, BufferedCaptureEventSource):
            worker = Thread(target=drain, name="dutchmate-staged-evidence-drain")
            worker.start()
        initialization_error: BaseException | None = None
        rejected = False
        try:
            if self._connection_initializer is not None:
                self._connection_initializer(snapshot, before_connected)
            rejected = self._initialize_source_observation(replacement)
        except BaseException as exc:
            initialization_error = exc
        finally:
            done.set()
            if worker is not None:
                worker.join()
        if failures and isinstance(failures[0], SessionPersistenceError):
            # Storage failure may itself backpressure the ACK; retain that cause.
            raise failures[0]
        if initialization_error is not None:
            raise initialization_error
        if failures:
            error = failures[0]
            if isinstance(error, (BackendInputError, BackendDisconnectedError)):
                raise ConnectionLifecycleError(
                    "backend_input_error", str(error), reason="observation_initialization_failed"
                ) from error
            raise error
        return rejected

    def _replace_source_admitted(
        self,
        replacement: CaptureEventSource,
        *,
        backend_snapshot: BackendSnapshot | None,
        manual: bool = False,
        before_connected: Callable[[], None] | None = None,
    ) -> None:
        if backend_snapshot is None or backend_snapshot.segment is None:
            raise ValueError("replacement backend snapshot requires segment provenance")
        physical_segment = _source_segment(replacement)
        if physical_segment != backend_snapshot.segment:
            raise ValueError("replacement source segment must match its backend snapshot")
        with self._condition:
            if (
                (self._state != "reacquiring" if manual else self._state != "reconnecting")
                or (not manual and not self._replacement_allowed)
                or self._source is not None
                or self._closing
            ):
                raise RuntimeError("evidence recorder cannot accept replacement")
            handle = self._handle
            previous_session_id = handle.session_id
            next_segment_id = self._stored_segment_id + 1
        normalized_segment = replace(physical_segment, segment_id=next_segment_id)
        normalized_snapshot = replace(backend_snapshot, segment=normalized_segment)
        try:
            with self._admission_lock:
                metadata = self._session_store.load_metadata(handle.session_id)
                new_ownership_session = manual and metadata.get("state") != "active"
                if new_ownership_session:
                    normalized_snapshot = replace(
                        normalized_snapshot, segment=replace(normalized_segment, segment_id=0)
                    )
                    handle = self._session_store.create_v2_session(
                        profile=self._profile, backend_snapshot=normalized_snapshot
                    )
                    self._handle = handle
                    self._stored_segment_id = 0
                    self._connection_event("reacquire_started")
                else:
                    handle = self._session_store.append_v2_segment(
                        handle, backend_snapshot=normalized_snapshot
                    )
                metadata = self._session_store.load_metadata(handle.session_id)
                segments = metadata.get("segments")
                if not isinstance(segments, list) or not segments:
                    raise ValueError("replacement session has no published segment")
                stored_segment_id = len(segments) - 1
                next_sequence = metadata.get("next_evidence_seq")
                if not isinstance(next_sequence, int):
                    raise ValueError("replacement session has no evidence sequence")
                # Configuration attempts must belong to the new persisted segment,
                # while clients still see reacquiring/reconnecting rather than success.
                with self._condition:
                    self._handle = handle
                    self._stored_segment_id = stored_segment_id
                    self._segment = replace(physical_segment, segment_id=stored_segment_id)
                    self._tail = DurableEvidenceTail(handle.session_id, next_sequence)
                    self._processor = UartCaptureProcessor()
                    self._status_baseline = None
                    self._set_health(
                        replace(
                            self._health,
                            backend_snapshot=replace(backend_snapshot, segment=self._segment),
                        )
                    )
                    if new_ownership_session or handle.session_id != previous_session_id:
                        self._reset_integrity_after_rollover(backend_snapshot.integrity)
                    self._connection_start_dropped_bytes = self._session_dropped_bytes
                    self._explicit_overflow_bytes = 0
            try:
                setup_rejected = self._initialize_replacement_observation(
                    replacement, normalized_snapshot, before_connected
                )
                with self._admission_lock:
                    if before_connected is not None:
                        before_connected()
                    with self._condition:
                        if self._closing or self._fault is not None:
                            raise ConnectionLifecycleError(
                                "invalid_connection_state", "Evidence ownership is unavailable"
                            )
                    ready_event = "reacquire_succeeded" if manual else "reconnect_succeeded"
                    ready_detail: dict[str, object] = {
                        "connection_generation": self._connection_generation + 1
                    }
                    if self._session_store.v2_connection_will_rollover(
                        self._handle, event_type=ready_event, detail=ready_detail
                    ):
                        self._flush_line_state()
                    connected = self._session_store.append_v2_connection_event(
                        self._handle,
                        event_type=ready_event,
                        segment_id=self._stored_segment_id,
                        detail=ready_detail,
                    )
                    metadata = self._session_store.load_metadata(connected.handle.session_id)
                    segments = metadata.get("segments")
                    if not isinstance(segments, list) or not segments:
                        raise ValueError("replacement session has no published segment")
                    stored_segment_id = len(segments) - 1
                    with self._condition:
                        if self._closing:
                            reject = True
                        else:
                            reject = False
                            rolled_over = connected.rolled_over
                            self._connection_generation += 1
                            self._handle = connected.handle
                            self._source = replacement
                            self._source_segment_id = physical_segment.segment_id
                            self._stored_segment_id = stored_segment_id
                            self._segment = replace(physical_segment, segment_id=stored_segment_id)
                            if rolled_over:
                                self._processor = UartCaptureProcessor()
                                self._reset_integrity_after_rollover(backend_snapshot.integrity)
                            prior_integrity = self._health.integrity
                            self._set_health(
                                CaptureSourceHealth(
                                    connected=True,
                                    integrity=prior_integrity or backend_snapshot.integrity,
                                    backend_snapshot=replace(
                                        backend_snapshot,
                                        segment=self._segment,
                                    ),
                                    connection_generation=self._connection_generation,
                                    dut_vio_setup_rejected=setup_rejected,
                                    dut_vio_observation=self._health.dut_vio_observation,
                                )
                            )
                            self._tail = DurableEvidenceTail(
                                connected.handle.session_id,
                                _next_sequence(connected),
                            )
                            self._state = "connected"
                            self._replacement_allowed = False
                            self._condition.notify_all()
            except ConnectionLifecycleError as exc:
                with self._admission_lock:
                    failed = self._session_store.append_v2_connection_event(
                        self._handle,
                        event_type="reacquire_failed" if manual else "reconnect_failed",
                        segment_id=self._stored_segment_id,
                        detail={"error": exc.error, "detail": str(exc), **exc.context},
                    )
                    self._publish_admission(failed)
                    self._record_fatal(exc, end_reason="backend_input_error")
                    raise
        except ConnectionLifecycleError:
            # The coordinator still owns this unpublished candidate and closes it.
            raise
        except BaseException as exc:
            # Ownership transfers only on success; candidate cleanup stays with
            # the coordinator for validation, initialization and persistence faults.
            self._record_fatal(exc, end_reason="persistence_error")
            raise
        if reject:
            raise RuntimeError("evidence recorder is closing")

    def reconnect_rejected(self, reason: str) -> None:
        """Record a definitive device selection or UART configuration failure."""
        self.reconnect_timed_out(reason=reason)

    def reconnect_timed_out(self, *, reason: str = "reconnect_timeout") -> None:
        """Record a bounded reconnect failure and terminalize ownership."""

        with self._condition:
            if self._closing or self._state != "reconnecting" or self._source is not None:
                return
            handle = self._handle
            segment_id = self._stored_segment_id
        try:
            with self._admission_lock:
                failed = self._session_store.append_v2_connection_event(
                    handle,
                    event_type="reconnect_failed",
                    segment_id=segment_id,
                    detail={"error": reason},
                )
                self._publish_admission(failed)
                metadata = self._session_store.load_metadata(failed.handle.session_id)
                active = metadata.get("active_operations")
                if not isinstance(active, dict):
                    raise ValueError("v2 active_operations must be an object")
                for operation_id, operation in tuple(active.items()):
                    if not isinstance(operation, dict):
                        raise ValueError("v2 active operation is malformed")
                    terminal = self._session_store.complete_v2_operation(
                        failed.handle,
                        operation_id=operation_id,
                        outcome="disconnected",
                    )
                    self._publish_admission(terminal)
                    failed = terminal
                self._session_store.fail_session(
                    failed.handle,
                    end_reason=(
                        "backend_input_error" if reason == "uart_configuration_failed"
                        else "reconnect_timeout"
                    ),
                    error_code=reason,
                    detail={
                        "reconnect_timeout": "backend reconnect deadline expired",
                        "ambiguous_device": "backend USB selection is ambiguous",
                        "uart_configuration_failed": "replacement helper UART configuration failed",
                    }[reason],
                )
        except BaseException as exc:
            self._record_fatal(exc, end_reason="persistence_error")
            return
        with self._condition:
            self._handle = failed.handle
            self._tail = DurableEvidenceTail(
                failed.handle.session_id,
                _next_sequence(failed),
            )
            self._state = "disconnected"
            self._replacement_allowed = False
            self._set_health(
                replace(
                    self._health,
                    connected=False,
                    dut_vio_observation=None,
                    dut_vio_setup_rejected=False,
                )
            )
            self._condition.notify_all()

    def read_event(self) -> BackendEvent | None:
        """Reject obsolete finite-workflow ownership of the physical reader."""

        raise RuntimeError("continuous evidence recorder owns the physical reader")

    def close(self) -> None:
        """Stop receive, close the source, and terminalize active ownership."""

        with self._condition:
            if self._closed:
                retained_error = self._close_error
                if retained_error is not None:
                    raise retained_error
                return
            if self._closing:
                first_closer = False
                source = None
            else:
                first_closer = True
                self._closing = True
                source = self._source
                self._source_close_complete = source is None
                self._condition.notify_all()
        if not first_closer:
            self._close_complete.wait()
            with self._condition:
                retained_error = self._close_error
            if retained_error is not None:
                raise retained_error
            return

        close_error: BaseException | None = None
        try:
            if source is not None:
                _close_source(source)
        except BaseException as exc:
            close_error = exc
        finally:
            with self._condition:
                self._source_close_complete = True
                self._condition.notify_all()
        try:
            self._thread.join()
        except BaseException as exc:
            if close_error is None:
                close_error = exc
        try:
            self._flush_line_state()
            metadata = self._session_store.load_metadata(self.active_session_id)
            if metadata.get("state") == "active":
                self._session_store.complete_session(
                    self._handle,
                    end_reason="service_shutdown",
                )
        except BaseException as exc:
            if close_error is None:
                close_error = exc
        finally:
            with self._condition:
                self._source = None
                self._state = "closed"
                self._closed = True
                self._set_health(
                    replace(
                        self._health,
                        connected=False,
                        dut_vio_observation=None,
                        dut_vio_setup_rejected=False,
                    )
                )
                self._close_error = close_error
                self._condition.notify_all()
            self._close_complete.set()
        if close_error is not None:
            raise close_error

    def _ingest(self) -> None:
        event: BackendEvent | None
        pending_event: BackendEvent | None = None
        pending_error: Exception | None = None
        while True:
            with self._condition:
                while self._source is None and not self._closing and self._fault is None:
                    self._condition.wait()
                if self._fault is not None or (self._closing and self._source is None):
                    return
                source = self._source
                physical_segment_id = self._source_segment_id
            if source is None:
                continue
            try:
                if pending_error is not None:
                    error, pending_error = pending_error, None
                    raise error
                if pending_event is not None:
                    event, pending_event = pending_event, None
                else:
                    event = source.read_event()
            except BackendDisconnectedError as exc:
                if self._finish_release_drain(source) or self._finish_shutdown_drain(source):
                    continue
                if self._closing:
                    return
                self._record_disconnect(source, exc)
                continue
            except BackendInputError as exc:
                if self._finish_release_drain(source) or self._finish_shutdown_drain(source):
                    continue
                if self._closing:
                    return
                self._record_fatal(exc, end_reason="backend_input_error", source=source)
                return
            except Exception as exc:
                if self._finish_release_drain(source) or self._finish_shutdown_drain(source):
                    continue
                if self._closing:
                    return
                self._record_fatal(exc, end_reason="backend_input_error", source=source)
                return
            if event is None:
                if self._releasing and self._release_close_complete:
                    self._finish_release_drain(source)
                    continue
                with self._condition:
                    if (
                        self._closing
                        and self._source_close_complete
                        and not bool(getattr(source, "has_pending_events", False))
                    ):
                        return
                continue
            if event.segment_id != physical_segment_id:
                self._record_fatal(
                    BackendInputError("backend event source changed its bound segment ID"),
                    end_reason="backend_input_error",
                    source=source,
                )
                return
            events = [event]
            if isinstance(event, UartReceiveEvent) and isinstance(
                source, BufferedCaptureEventSource
            ):
                while len(events) < MAX_V2_UART_BATCH_EVENTS:
                    try:
                        following = source.read_event_nowait()
                    except Exception as exc:
                        # Commit already-read UART before publishing terminal input.
                        pending_error = exc
                        break
                    if following is None:
                        break
                    if (
                        not isinstance(following, UartReceiveEvent)
                        or following.segment_id != physical_segment_id
                    ):
                        pending_event = following
                        break
                    events.append(following)
            try:
                with self._admission_lock:
                    self._record_events(events)
            except BaseException as exc:
                self._record_fatal(exc, end_reason="persistence_error", source=source)
                return

    def _record_events(self, events: Sequence[BackendEvent]) -> None:
        if len(events) > 1:
            # Collection only groups consecutive UART, never telemetry/segments.
            uart_events = [
                replace(event, segment_id=self._stored_segment_id)
                for event in events if isinstance(event, UartReceiveEvent)
            ]
            candidate = self._processor.clone()
            results = [candidate.process_event(event) for event in uart_events]
            admission = self._session_store.try_append_v2_uart_receive_batch(
                self._handle, events=uart_events, capture_results=results
            )
            if admission is not None:
                self._processor = candidate
                self._publish_admission(admission)
                return
        # Pattern/line-limit/quota units retain the existing whole-unit path.
        for event in events:
            # A previous unit or concurrent action can have rolled the journal.
            normalized = replace(event, segment_id=self._stored_segment_id)
            self._publish_admission(
                self._record_event(normalized),
                vio_event=normalized if isinstance(normalized, DutVioEvent) else None,
            )

    def _record_event(self, event: BackendEvent) -> V2EvidenceAdmission:
        if isinstance(event, DutVioEvent):
            if self._session_store.v2_telemetry_will_rollover(self._handle, event=event):
                self._flush_line_state()
                event = replace(event, segment_id=self._stored_segment_id)
            admission = self._session_store.append_v2_dut_vio(self._handle, event=event)
            if admission.rolled_over:
                self._processor = UartCaptureProcessor()
                with self._condition:
                    self._reset_integrity_after_rollover()
            return admission
        if isinstance(event, UartReceiveEvent):
            candidate = self._processor.clone()
            result = candidate.process_event(event)
            if self._session_store.v2_uart_receive_will_rollover(
                self._handle,
                event=event,
                capture_result=result,
            ):
                self._flush_line_state()
                event = replace(event, segment_id=self._stored_segment_id)
                candidate = self._processor.clone()
                result = candidate.process_event(event)
            rollover_processor = UartCaptureProcessor()
            rollover_result = rollover_processor.process_event(
                replace(event, segment_id=0)
            )
            admission = self._session_store.append_v2_uart_receive(
                self._handle,
                event=event,
                capture_result=result,
                rollover_capture_result=rollover_result,
            )
            self._processor = rollover_processor if admission.rolled_over else candidate
            if admission.rolled_over:
                with self._condition:
                    self._reset_integrity_after_rollover()
            return admission
        if isinstance(event, BufferOverflowEvent):
            if self._session_store.v2_telemetry_will_rollover(
                self._handle,
                event=event,
            ):
                self._flush_line_state()
                event = replace(event, segment_id=self._stored_segment_id)
            projected_dropped = max(
                self._session_dropped_bytes,
                self._connection_start_dropped_bytes
                + self._explicit_overflow_bytes
                + event.dropped_bytes,
            )
            admission = self._session_store.append_v2_buffer_overflow(
                self._handle,
                event=event,
                session_dropped_bytes=projected_dropped,
                rollover_session_dropped_bytes=event.dropped_bytes,
            )
            if admission.rolled_over:
                self._processor = UartCaptureProcessor()
            with self._condition:
                if admission.rolled_over:
                    self._status_baseline = None
                    self._connection_start_dropped_bytes = 0
                    self._explicit_overflow_bytes = event.dropped_bytes
                    projected_dropped = event.dropped_bytes
                else:
                    self._explicit_overflow_bytes += event.dropped_bytes
                self._session_dropped_bytes = projected_dropped
                self._set_health(
                    replace(
                        self._health,
                        integrity=UartIntegrity(
                            "loss_reported",
                            "debug_helper_rx_buffer",
                            projected_dropped,
                        ),
                    )
                )
            return admission
        if isinstance(event, BufferStatusEvent):
            if self._session_store.v2_telemetry_will_rollover(
                self._handle,
                event=event,
            ):
                self._flush_line_state()
                event = replace(event, segment_id=self._stored_segment_id)
            if self._status_baseline is None:
                self._status_baseline = (
                    event.dropped_bytes_total,
                    event.overflow_events,
                )
            baseline_dropped, baseline_overflows = self._status_baseline
            status_delta = max(0, event.dropped_bytes_total - baseline_dropped)
            connection_dropped = max(status_delta, self._explicit_overflow_bytes)
            projected_dropped = self._connection_start_dropped_bytes + connection_dropped
            prior_loss = (
                self._health.integrity is not None
                and self._health.integrity.loss_status == "loss_reported"
            )
            reported_loss = (
                prior_loss
                or connection_dropped > 0
                or event.overflow_events > baseline_overflows
            )
            admission = self._session_store.append_v2_buffer_status(
                self._handle,
                event=event,
                session_dropped_bytes=projected_dropped,
                reported_loss=reported_loss,
                rollover_session_dropped_bytes=0,
                rollover_reported_loss=False,
            )
            if admission.rolled_over:
                self._processor = UartCaptureProcessor()
            with self._condition:
                if admission.rolled_over:
                    self._status_baseline = (
                        event.dropped_bytes_total,
                        event.overflow_events,
                    )
                    self._connection_start_dropped_bytes = 0
                    self._explicit_overflow_bytes = 0
                    projected_dropped = 0
                    reported_loss = False
                self._session_dropped_bytes = projected_dropped
                self._set_health(
                    replace(
                        self._health,
                        integrity=UartIntegrity(
                            "loss_reported" if reported_loss else "none_reported",
                            "debug_helper_rx_buffer",
                            projected_dropped,
                        ),
                    )
                )
            return admission
        raise TypeError("unsupported backend event")

    def _publish_admission(
        self,
        admission: V2EvidenceAdmission,
        *,
        vio_event: DutVioEvent | None = None,
    ) -> None:
        with self._condition:
            self._handle = admission.handle
            if admission.rolled_over:
                self._stored_segment_id = 0
                self._segment = replace(self._segment, segment_id=0)
                self._set_health(replace(self._health, dut_vio_observation=None))
            if (
                vio_event is not None
                and not self._closing
                and (
                    self._state == "connected"
                    or (self._source is None and self._state in {"reconnecting", "reacquiring"})
                )
            ):
                self._set_health(
                    replace(
                        self._health,
                        dut_vio_observation=DutVioObservation(
                            sample=vio_event.sample,
                            timestamp_us=vio_event.timestamp_us,
                            received_at_monotonic=vio_event.received_at_monotonic,
                            session_id=admission.handle.session_id,
                            segment_id=self._stored_segment_id,
                            evidence_seq=admission.evidence_seq,
                        ),
                    )
                )
            self._tail = DurableEvidenceTail(
                admission.handle.session_id,
                _next_sequence(admission),
            )
            self._condition.notify_all()

    def _record_disconnect(
        self,
        source: CaptureEventSource,
        error: BackendDisconnectedError,
    ) -> None:
        with self._condition:
            if self._closing or source is not self._source:
                return
        try:
            with self._admission_lock:
                with self._condition:
                    if self._closing or source is not self._source:
                        return
                self._flush_line_state()
                with self._condition:
                    handle = self._handle
                    segment_id = self._stored_segment_id
                admission = self._session_store.append_v2_connection_event(
                    handle,
                    event_type="unexpected_disconnect",
                    segment_id=segment_id,
                    detail={"error": str(error)},
                )
                self._publish_admission(admission)
                if admission.rolled_over:
                    with self._condition:
                        self._reset_integrity_after_rollover()
                reconnect_started = self._session_store.append_v2_connection_event(
                    admission.handle,
                    event_type="reconnect_started",
                    segment_id=self._stored_segment_id,
                    detail={"timeout_s": self._profile.reconnect_timeout_s},
                )
        except BaseException as exc:
            self._record_fatal(exc, end_reason="persistence_error", source=source)
            return
        with self._condition:
            if self._closing or source is not self._source:
                return
            self._handle = reconnect_started.handle
            if reconnect_started.rolled_over:
                self._stored_segment_id = 0
                self._segment = replace(self._segment, segment_id=0)
                self._processor = UartCaptureProcessor()
                self._reset_integrity_after_rollover()
            self._tail = DurableEvidenceTail(
                reconnect_started.handle.session_id,
                _next_sequence(reconnect_started),
            )
            self._set_health(
                replace(
                    self._health,
                    connected=False,
                    dut_vio_observation=None,
                    dut_vio_setup_rejected=False,
                )
            )
            self._state = "reconnecting"
            self._replacement_allowed = True
            self._condition.notify_all()
            while source is self._source and not self._closing and self._fault is None:
                self._condition.wait()

    def _flush_line_state(self) -> None:
        results = self._processor.flush_all()
        self._processor = UartCaptureProcessor()
        if not results:
            return
        admissions = self._session_store.append_v2_line_boundary(
            self._handle,
            results=results,
        )
        for admission in admissions:
            self._publish_admission(admission)
            if admission.rolled_over:
                with self._condition:
                    self._reset_integrity_after_rollover()

    def _finish_shutdown_drain(self, source: CaptureEventSource) -> bool:
        with self._condition:
            if not self._closing:
                return False
            self._condition.wait_for(lambda: self._source_close_complete)
        return bool(getattr(source, "has_pending_events", False))

    def _record_fatal(
        self,
        error: BaseException,
        *,
        end_reason: str,
        source: CaptureEventSource | None = None,
    ) -> None:
        with self._condition:
            if self._fault is not None or self._closed:
                return
            current = self._source
            if source is not None and current is not source:
                return
            self._release_drained.set()
            self._fault = error
            self._state = "faulted"
            self._source = None
            self._set_health(
                replace(
                    self._health,
                    connected=False,
                    dut_vio_observation=None,
                    dut_vio_setup_rejected=False,
                )
            )
            self._condition.notify_all()
        if current is not None:
            with suppress(BaseException):
                _close_source(current)
        if isinstance(error, SessionPersistenceError):
            try:
                with self._admission_lock:
                    with self._condition:
                        handle = self._handle
                    metadata = self._session_store.load_metadata(handle.session_id)
                    if metadata.get("state") == "active":
                        self._session_store.fail_session(
                            handle,
                            end_reason=end_reason,
                            error_code="persistence_fault",
                            detail=str(error),
                        )
            except BaseException as terminal_error:
                with self._condition:
                    if self._close_error is None:
                        self._close_error = terminal_error
            return
        try:
            with self._admission_lock:
                with self._condition:
                    handle = self._handle
                error_code = (
                    "backend_input_error"
                    if end_reason == "backend_input_error"
                    else "persistence_fault"
                )
                metadata = self._session_store.load_metadata(handle.session_id)
                active = metadata.get("active_operations")
                if not isinstance(active, dict):
                    raise ValueError("v2 active_operations must be an object")
                for operation_id, operation in tuple(active.items()):
                    if not isinstance(operation, dict):
                        raise ValueError("v2 active operation is malformed")
                    terminal = self._session_store.complete_v2_operation(
                        handle,
                        operation_id=operation_id,
                        outcome="error",
                        error={"code": error_code, "detail": str(error)},
                    )
                    self._publish_admission(terminal)
                    handle = terminal.handle
                metadata = self._session_store.load_metadata(handle.session_id)
                if metadata.get("state") == "active":
                    self._session_store.fail_session(
                        handle,
                        end_reason=end_reason,
                        error_code=error_code,
                        detail=str(error),
                    )
        except BaseException as terminal_error:
            with self._condition:
                if self._close_error is None:
                    self._close_error = terminal_error

    def _reset_integrity_after_rollover(
        self,
        integrity: UartIntegrity | None = None,
    ) -> None:
        if integrity is None and self._health.backend_snapshot is not None:
            integrity = self._health.backend_snapshot.integrity
        self._session_dropped_bytes = (
            integrity.dropped_bytes
            if integrity is not None and integrity.dropped_bytes is not None
            else 0
        )
        self._connection_start_dropped_bytes = self._session_dropped_bytes
        self._explicit_overflow_bytes = 0
        self._status_baseline = None
        self._set_health(replace(self._health, integrity=integrity))


def _source_segment(source: CaptureEventSource) -> SegmentContext:
    segment = getattr(source, "segment", None)
    if not isinstance(segment, SegmentContext):
        raise ValueError("evidence recorder source requires timestamp provenance")
    return segment


def _tail_is_after(current: DurableEvidenceTail, previous: DurableEvidenceTail) -> bool:
    return (
        current.session_id != previous.session_id
        or current.next_evidence_seq > previous.next_evidence_seq
    )


def _next_sequence(admission: V2EvidenceAdmission) -> int:
    return admission.next_evidence_seq or admission.evidence_seq + 1


def _close_source(source: CaptureEventSource) -> None:
    close = getattr(source, "close", None)
    if callable(close):
        close()
