"""Parser for v1 device-to-host protocol messages."""

from __future__ import annotations

import base64
import binascii
import json
import unicodedata
from typing import Any

from dutchmate_core.device_connection.errors import (
    InvalidUtf8Error,
    MalformedMessageError,
    ProtocolValidationError,
    ProtocolVersionError,
    UnsupportedMessageTypeError,
)
from dutchmate_core.device_connection.messages import (
    KNOWN_CAPABILITIES,
    KNOWN_ERROR_CODES,
    PROTOCOL_VERSION,
    BufferOverflowMessage,
    BufferStatusMessage,
    CommandErrorMessage,
    CommandSuccessMessage,
    DutVioMessage,
    HelloMessage,
    UartBatchMessage,
    UartMessage,
)
from dutchmate_core.validation import ENHANCED_UART_BAUDRATES

DeviceMessage = (
    HelloMessage
    | UartMessage
    | UartBatchMessage
    | BufferOverflowMessage
    | BufferStatusMessage
    | CommandSuccessMessage
    | CommandErrorMessage
    | DutVioMessage
)

_HELLO_KEYS = {"type", "v", "firmware", "device", "capabilities"}
_UART_KEYS = {"type", "channel", "timestamp_us", "data_b64"}
_UART_BATCH_KEYS = _UART_KEYS | {"chunks"}
_BUFFER_OVERFLOW_KEYS = {"type", "channel", "timestamp_us", "dropped_bytes"}
_BUFFER_STATUS_KEYS = {
    "type",
    "timestamp_us",
    "uart_rx_size_bytes",
    "uart_rx_used_bytes",
    "uart_rx_high_water_bytes",
    "dropped_bytes_total",
    "overflow_events",
}
_COMMAND_SUCCESS_KEYS = {"ok", "timestamp_us", "bytes_accepted", "baudrate", "uart_batch"}
_COMMAND_ERROR_KEYS = {"ok", "error", "detail"}
_MAX_HELLO_IDENTITY_BYTES = 64
_MAX_COMMAND_ERROR_DETAIL_BYTES = 256
_MAX_UART_PAYLOAD_BYTES = 32768
_MAX_UART_BATCH_FRAME_BYTES = 256
_MAX_UART_BATCH_PAYLOAD_BYTES = 128
_MAX_TIMESTAMP_US = (1 << 64) - 1


def parse_device_message(line: str | bytes) -> DeviceMessage:
    """Parse one NDJSON device-to-host protocol line.

    This parser currently supports the `hello` handshake, event messages, and
    command responses.
    """

    payload = _load_json_object(line)

    if "ok" in payload:
        return _parse_command_response(payload)

    message_type = payload.get("type")

    if message_type == "hello":
        return _parse_hello(payload)
    if message_type == "uart":
        return _parse_uart(payload)
    if message_type == "uart_batch":
        return _parse_uart_batch(payload, line)
    if message_type == "buffer_overflow":
        return _parse_buffer_overflow(payload)
    if message_type == "buffer_status":
        return _parse_buffer_status(payload)
    if message_type == "dut_vio":
        return _parse_dut_vio(payload)

    if isinstance(message_type, str):
        raise UnsupportedMessageTypeError(f"Unsupported device message type: {message_type}")

    raise ProtocolValidationError("Device message must include a string 'type' field")


def _parse_dut_vio(payload: dict[str, Any]) -> DutVioMessage:
    from dutchmate_core.dut_vio import DutVioSample

    keys = {
        "type",
        "timestamp_us",
        "status",
        "adc_raw",
        "voltage_mv",
        "adc_reference_mv",
        "reference_source",
    }
    if set(payload) != keys:
        raise ProtocolValidationError("DUT VIO fields must match the voltage observation schema")
    timestamp = _required_non_negative_int(payload, "timestamp_us", "DUT VIO")
    try:
        sample = DutVioSample.from_fields(payload)
    except (TypeError, ValueError) as exc:
        raise ProtocolValidationError(str(exc)) from exc
    return DutVioMessage(timestamp, sample)


def _load_json_object(line: str | bytes) -> dict[str, Any]:
    if isinstance(line, bytes):
        try:
            line = line.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise InvalidUtf8Error("Protocol line is not valid UTF-8") from exc

    try:
        payload = json.loads(line)
    except json.JSONDecodeError as exc:
        raise MalformedMessageError("Protocol line is not valid JSON") from exc

    if not isinstance(payload, dict):
        raise ProtocolValidationError("Protocol line must decode to a JSON object")

    return payload


def _parse_hello(payload: dict[str, Any]) -> HelloMessage:
    extra_keys = set(payload) - _HELLO_KEYS
    if extra_keys:
        names = ", ".join(sorted(extra_keys))
        raise ProtocolValidationError(f"Unexpected hello field(s): {names}")

    missing_keys = _HELLO_KEYS - set(payload)
    if missing_keys:
        names = ", ".join(sorted(missing_keys))
        raise ProtocolValidationError(f"Missing hello field(s): {names}")

    version = payload["v"]
    if not _is_int(version):
        raise ProtocolValidationError("Hello protocol version 'v' must be an integer")
    if version != PROTOCOL_VERSION:
        raise ProtocolVersionError(f"Unsupported protocol version: {version}")

    firmware = _validated_hello_identity(payload["firmware"], field="firmware")
    device = _validated_hello_identity(payload["device"], field="device")

    capabilities = payload["capabilities"]
    if not isinstance(capabilities, list):
        raise ProtocolValidationError("Hello 'capabilities' must be an array")

    parsed_capabilities: list[str] = []
    seen_capabilities: set[str] = set()
    for capability in capabilities:
        if not isinstance(capability, str):
            raise ProtocolValidationError("Hello capabilities must be strings")
        if capability not in KNOWN_CAPABILITIES:
            raise ProtocolValidationError(f"Unknown hello capability: {capability}")
        if capability in seen_capabilities:
            raise ProtocolValidationError(f"Duplicate hello capability: {capability}")
        seen_capabilities.add(capability)
        parsed_capabilities.append(capability)

    return HelloMessage(
        firmware=firmware,
        device=device,
        capabilities=tuple(parsed_capabilities),
        protocol_version=version,
    )


def _validated_hello_identity(value: Any, *, field: str) -> str:
    return _validated_protocol_text(
        value,
        label=f"Hello '{field}'",
        max_bytes=_MAX_HELLO_IDENTITY_BYTES,
        reject_edge_whitespace=True,
    )


def _validated_protocol_text(
    value: Any,
    *,
    label: str,
    max_bytes: int,
    reject_edge_whitespace: bool = False,
) -> str:
    if not isinstance(value, str):
        raise ProtocolValidationError(f"{label} must be a string")

    try:
        actual_bytes = len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ProtocolValidationError(f"{label} must be valid Unicode") from exc

    if not 1 <= actual_bytes <= max_bytes:
        raise ProtocolValidationError(
            f"{label} must encode to 1..{max_bytes} UTF-8 bytes"
        )
    if reject_edge_whitespace and (value[0].isspace() or value[-1].isspace()):
        raise ProtocolValidationError(
            f"{label} must not have leading or trailing Unicode whitespace"
        )
    if any(unicodedata.category(character) == "Cc" for character in value):
        raise ProtocolValidationError(f"{label} must not contain Unicode control characters")
    return value


def _parse_uart(payload: dict[str, Any]) -> UartMessage:
    extra_keys = set(payload) - _UART_KEYS
    if extra_keys:
        names = ", ".join(sorted(extra_keys))
        raise ProtocolValidationError(f"Unexpected uart field(s): {names}")

    missing_keys = _UART_KEYS - set(payload)
    if missing_keys:
        names = ", ".join(sorted(missing_keys))
        raise ProtocolValidationError(f"Missing uart field(s): {names}")

    channel = payload["channel"]
    if not _is_int(channel) or channel < 0:
        raise ProtocolValidationError("UART 'channel' must be a non-negative integer")

    timestamp_us = payload["timestamp_us"]
    if not _is_int(timestamp_us) or timestamp_us < 0:
        raise ProtocolValidationError("UART 'timestamp_us' must be a non-negative integer")

    data_b64 = payload["data_b64"]
    if not isinstance(data_b64, str):
        raise ProtocolValidationError("UART 'data_b64' must be a base64 string")

    try:
        data = base64.b64decode(data_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ProtocolValidationError("UART 'data_b64' is not valid base64") from exc
    if not 1 <= len(data) <= _MAX_UART_PAYLOAD_BYTES:
        raise ProtocolValidationError(
            f"UART 'data_b64' must decode to 1..{_MAX_UART_PAYLOAD_BYTES} bytes"
        )

    return UartMessage(
        channel=channel,
        timestamp_us=timestamp_us,
        data=data,
        text=data.decode("utf-8", errors="replace"),
    )


def _parse_uart_batch(payload: dict[str, Any], line: str | bytes) -> UartBatchMessage:
    if isinstance(line, str):
        try:
            line = line.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ProtocolValidationError("UART batch is not valid Unicode") from exc
    # The stream passes the original line, including its optional CR.
    frame_bytes = len(line) + (not line.endswith(b"\n"))
    if frame_bytes > _MAX_UART_BATCH_FRAME_BYTES or set(payload) != _UART_BATCH_KEYS:
        raise ProtocolValidationError("Invalid UART batch frame or frame size")

    channel = _required_non_negative_int(payload, "channel", "UART batch")
    timestamp = _required_non_negative_int(payload, "timestamp_us", "UART batch")
    entries = payload["chunks"]
    encoded = payload["data_b64"]
    if channel > 255 or timestamp > _MAX_TIMESTAMP_US:
        raise ProtocolValidationError("UART batch channel or timestamp is out of bounds")
    if not isinstance(entries, list) or not 2 <= len(entries) <= 16:
        raise ProtocolValidationError("UART batch must contain 2..16 chunks")
    if not isinstance(encoded, str):
        raise ProtocolValidationError("UART batch data must be base64")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ProtocolValidationError("UART batch data is not valid base64") from exc
    if not 1 <= len(data) <= _MAX_UART_BATCH_PAYLOAD_BYTES:
        raise ProtocolValidationError("UART batch payload must contain 1..128 bytes")

    chunks: list[UartMessage] = []
    position = 0
    previous_offset = 0
    for entry in entries:
        if not isinstance(entry, list) or len(entry) != 2 or not all(map(_is_int, entry)):
            raise ProtocolValidationError("Invalid UART batch chunk descriptor")
        offset, length = entry
        if (
            (not chunks and offset != 0)
            or not previous_offset <= offset <= 500
            or timestamp + offset > _MAX_TIMESTAMP_US
            or not 1 <= length <= len(data) - position
        ):
            raise ProtocolValidationError("Invalid UART batch chunk offset or length")
        chunk = data[position:position + length]
        chunks.append(UartMessage(channel, timestamp + offset, chunk, chunk.decode(
            "utf-8", errors="replace"
        )))
        position += length
        previous_offset = offset
    if position != len(data):
        raise ProtocolValidationError("UART batch descriptors must cover the entire payload")
    return UartBatchMessage(tuple(chunks))


def _parse_buffer_overflow(payload: dict[str, Any]) -> BufferOverflowMessage:
    extra_keys = set(payload) - _BUFFER_OVERFLOW_KEYS
    if extra_keys:
        names = ", ".join(sorted(extra_keys))
        raise ProtocolValidationError(f"Unexpected buffer_overflow field(s): {names}")

    missing_keys = _BUFFER_OVERFLOW_KEYS - set(payload)
    if missing_keys:
        names = ", ".join(sorted(missing_keys))
        raise ProtocolValidationError(f"Missing buffer_overflow field(s): {names}")

    channel = payload["channel"]
    if not _is_int(channel) or channel < 0:
        raise ProtocolValidationError("Buffer overflow 'channel' must be a non-negative integer")

    timestamp_us = payload["timestamp_us"]
    if not _is_int(timestamp_us) or timestamp_us < 0:
        raise ProtocolValidationError(
            "Buffer overflow 'timestamp_us' must be a non-negative integer"
        )

    dropped_bytes = payload["dropped_bytes"]
    if not _is_int(dropped_bytes) or dropped_bytes < 1:
        raise ProtocolValidationError("Buffer overflow 'dropped_bytes' must be a positive integer")

    return BufferOverflowMessage(
        channel=channel,
        timestamp_us=timestamp_us,
        dropped_bytes=dropped_bytes,
    )


def _parse_buffer_status(payload: dict[str, Any]) -> BufferStatusMessage:
    extra_keys = set(payload) - _BUFFER_STATUS_KEYS
    if extra_keys:
        names = ", ".join(sorted(extra_keys))
        raise ProtocolValidationError(f"Unexpected buffer_status field(s): {names}")

    missing_keys = _BUFFER_STATUS_KEYS - set(payload)
    if missing_keys:
        names = ", ".join(sorted(missing_keys))
        raise ProtocolValidationError(f"Missing buffer_status field(s): {names}")

    timestamp_us = _required_non_negative_int(payload, "timestamp_us", "Buffer status")
    uart_rx_size_bytes = _required_positive_int(
        payload, "uart_rx_size_bytes", "Buffer status"
    )
    uart_rx_used_bytes = _required_non_negative_int(
        payload, "uart_rx_used_bytes", "Buffer status"
    )
    uart_rx_high_water_bytes = _required_non_negative_int(
        payload, "uart_rx_high_water_bytes", "Buffer status"
    )
    dropped_bytes_total = _required_non_negative_int(
        payload, "dropped_bytes_total", "Buffer status"
    )
    overflow_events = _required_non_negative_int(payload, "overflow_events", "Buffer status")

    if uart_rx_used_bytes > uart_rx_size_bytes:
        raise ProtocolValidationError(
            "Buffer status 'uart_rx_used_bytes' cannot exceed 'uart_rx_size_bytes'"
        )
    if uart_rx_high_water_bytes > uart_rx_size_bytes:
        raise ProtocolValidationError(
            "Buffer status 'uart_rx_high_water_bytes' cannot exceed 'uart_rx_size_bytes'"
        )

    return BufferStatusMessage(
        timestamp_us=timestamp_us,
        uart_rx_size_bytes=uart_rx_size_bytes,
        uart_rx_used_bytes=uart_rx_used_bytes,
        uart_rx_high_water_bytes=uart_rx_high_water_bytes,
        dropped_bytes_total=dropped_bytes_total,
        overflow_events=overflow_events,
    )


def _parse_command_response(
    payload: dict[str, Any]
) -> CommandSuccessMessage | CommandErrorMessage:
    ok = payload["ok"]
    if ok is True:
        return _parse_command_success(payload)
    if ok is False:
        return _parse_command_error(payload)
    raise ProtocolValidationError("Command response 'ok' must be a boolean")


def _parse_command_success(payload: dict[str, Any]) -> CommandSuccessMessage:
    extra_keys = set(payload) - _COMMAND_SUCCESS_KEYS
    if extra_keys:
        names = ", ".join(sorted(extra_keys))
        raise ProtocolValidationError(f"Unexpected command success field(s): {names}")

    timestamp_us = _optional_non_negative_int(payload, "timestamp_us", "Command success")
    baudrate = None
    if "baudrate" in payload:
        baudrate = _required_positive_int(payload, "baudrate", "Command success")
        if baudrate not in ENHANCED_UART_BAUDRATES or timestamp_us is None:
            raise ProtocolValidationError("Invalid UART configuration acknowledgement")
        if "bytes_accepted" in payload:
            raise ProtocolValidationError("UART configuration acknowledgement includes TX fields")
    bytes_accepted = _optional_non_negative_int(
        payload,
        "bytes_accepted",
        "Command success",
    )
    if bytes_accepted is not None and bytes_accepted > 1024:
        raise ProtocolValidationError(
            "Command success 'bytes_accepted' must not exceed 1024"
        )
    uart_batch = "uart_batch" in payload
    if uart_batch and (
        payload["uart_batch"] is not True
        or timestamp_us is None
        or timestamp_us > _MAX_TIMESTAMP_US
        or baudrate is not None
        or bytes_accepted is not None
    ):
        raise ProtocolValidationError("Invalid UART batch acknowledgement")
    return CommandSuccessMessage(
        timestamp_us=timestamp_us,
        bytes_accepted=bytes_accepted,
        baudrate=baudrate,
        uart_batch=uart_batch,
    )


def _parse_command_error(payload: dict[str, Any]) -> CommandErrorMessage:
    extra_keys = set(payload) - _COMMAND_ERROR_KEYS
    if extra_keys:
        names = ", ".join(sorted(extra_keys))
        raise ProtocolValidationError(f"Unexpected command error field(s): {names}")

    missing_keys = _COMMAND_ERROR_KEYS - set(payload)
    if missing_keys:
        names = ", ".join(sorted(missing_keys))
        raise ProtocolValidationError(f"Missing command error field(s): {names}")

    error = payload["error"]
    if not isinstance(error, str) or error not in KNOWN_ERROR_CODES:
        raise ProtocolValidationError("Command error 'error' must be a known error code")

    detail = _validated_protocol_text(
        payload["detail"],
        label="Command error 'detail'",
        max_bytes=_MAX_COMMAND_ERROR_DETAIL_BYTES,
    )

    return CommandErrorMessage(error=error, detail=detail)


def _required_non_negative_int(
    payload: dict[str, Any], field_name: str, message_name: str
) -> int:
    value = payload[field_name]
    if not _is_int(value) or value < 0:
        raise ProtocolValidationError(
            f"{message_name} '{field_name}' must be a non-negative integer"
        )
    return int(value)


def _required_positive_int(payload: dict[str, Any], field_name: str, message_name: str) -> int:
    value = payload[field_name]
    if not _is_int(value) or value < 1:
        raise ProtocolValidationError(f"{message_name} '{field_name}' must be a positive integer")
    return int(value)


def _optional_non_negative_int(
    payload: dict[str, Any], field_name: str, message_name: str
) -> int | None:
    if field_name not in payload:
        return None
    return _required_non_negative_int(payload, field_name, message_name)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)
