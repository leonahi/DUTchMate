"""Shared validation for public Device Core input contracts."""

from __future__ import annotations

import math
import unicodedata
from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from dataclasses import dataclass
from typing import Final, Literal, TypeAlias, cast

GpioControlChannel: TypeAlias = Literal["CTRL0", "CTRL1", "CTRL2", "CTRL3"]
GpioRoleName: TypeAlias = str
GpioControlMode: TypeAlias = Literal["open_drain", "push_pull"]
GpioLevel: TypeAlias = Literal["low", "high"]
GpioModeRequestSource: TypeAlias = Literal["config", "runtime"]
BootMode: TypeAlias = Literal["normal", "bootloader"]

ALL_CONTROL_CHANNELS: Final[tuple[GpioControlChannel, ...]] = (
    "CTRL0",
    "CTRL1",
    "CTRL2",
    "CTRL3",
)
VALID_GPIO_CONTROL_CHANNELS: Final = frozenset(ALL_CONTROL_CHANNELS)
VALID_GPIO_MODES: Final = frozenset({"open_drain", "push_pull"})
VALID_GPIO_LEVELS: Final = frozenset({"low", "high"})

MAX_GPIO_IDENTIFIER_BYTES: Final = 64
MAX_SERIAL_PORT_BYTES: Final = 4096
MAX_CAPTURE_DURATION_S: Final = 300.0
MAX_WAIT_PATTERN_BYTES: Final = 256
MAX_UART_SEND_BYTES: Final = 1024
ENHANCED_UART_BAUDRATES: Final = (
    300, 600, 1200, 2400, 4800, 9600, 19200, 38400, 57600,
    115200, 230400, 460800, 921600,
)
LEGACY_ENHANCED_UART_BAUDRATE: Final = 460800
UART_ACTION_ADMISSION_TIMEOUT_S: Final = 1.0
UART_ACTION_RESULT_GRACE_S: Final = 2.0
_MIB_BYTES: Final = 1024 * 1024
DEFAULT_SESSION_MAX_SIZE_MB: Final = 50
VALID_BOOT_MODES: Final = frozenset({"normal", "bootloader"})


def enhanced_uart_wire_time_s(baudrate: int, length: int) -> float:
    """Worst qualified 8N1 wire time, rounded up to whole milliseconds."""
    denominator = 99 * baudrate
    return ((1_000_000 * length + denominator - 1) // denominator) / 1000


def enhanced_uart_command_timeout_s(baudrate: int, length: int) -> float:
    """Budget the wire transfer, firmware scheduling and USB command exchange."""
    if baudrate == LEGACY_ENHANCED_UART_BAUDRATE:
        return 1.0
    return enhanced_uart_wire_time_s(baudrate, length) + 1.1


MAX_ENHANCED_UART_COMMAND_TIMEOUT_S: Final = enhanced_uart_command_timeout_s(
    min(ENHANCED_UART_BAUDRATES), MAX_UART_SEND_BYTES
)

IdentifierValidationReason: TypeAlias = Literal[
    "invalid_type",
    "invalid_length",
    "edge_whitespace",
    "control_character",
]


class InputValidationError(ValueError):
    """Raised when an application input violates a Device Core contract."""


class UartSendValidationError(InputValidationError):
    """Raised when a public UART-send request has an invalid final payload."""

    def __init__(
        self,
        detail: str,
        *,
        actual_bytes: int | None = None,
    ) -> None:
        self.actual_bytes = actual_bytes
        self.max_bytes = MAX_UART_SEND_BYTES
        super().__init__(detail)


class GpioIdentifierValidationError(ValueError):
    """Raised when a GPIO role or DUT signal violates the exact identifier contract."""

    def __init__(
        self,
        *,
        field: str,
        reason: IdentifierValidationReason,
        actual_bytes: int | None = None,
    ) -> None:
        self.field = field
        self.reason = reason
        self.max_bytes = MAX_GPIO_IDENTIFIER_BYTES
        self.actual_bytes = actual_bytes
        super().__init__(self._detail())

    def _detail(self) -> str:
        field_name = f"GPIO {self.field}"
        if self.reason == "invalid_type":
            return f"{field_name} must be a string"
        if self.reason == "invalid_length":
            return f"{field_name} must encode to 1..{self.max_bytes} UTF-8 bytes"
        if self.reason == "edge_whitespace":
            return f"{field_name} must not have leading or trailing Unicode whitespace"
        return f"{field_name} must not contain Unicode control characters"


@dataclass(frozen=True, slots=True)
class ValidatedGpioConfiguration:
    """A GPIO request after lexical and electrical validation."""

    channel: GpioControlChannel
    role: GpioRoleName
    dut_signal: str
    mode: GpioControlMode
    active_level: GpioLevel
    idle_level: GpioLevel | None


def validate_capture_duration(duration_s: object) -> float:
    """Return a valid Phase 1 capture duration in seconds."""

    if (
        isinstance(duration_s, bool)
        or not isinstance(duration_s, int | float)
        or not math.isfinite(duration_s)
        or duration_s <= 0
        or duration_s > MAX_CAPTURE_DURATION_S
    ):
        raise ValueError(
            "duration must be a positive finite number no greater than "
            f"{MAX_CAPTURE_DURATION_S:g} seconds"
        )
    return float(duration_s)


def validate_wait_timeout(timeout_s: object) -> float:
    """Return a valid Phase 1 wait-pattern timeout in seconds."""

    if (
        isinstance(timeout_s, bool)
        or not isinstance(timeout_s, int | float)
        or not math.isfinite(timeout_s)
        or timeout_s <= 0
        or timeout_s > MAX_CAPTURE_DURATION_S
    ):
        raise InputValidationError(
            "wait timeout must be a positive finite number no greater than "
            f"{MAX_CAPTURE_DURATION_S:g} seconds"
        )
    return float(timeout_s)


def validate_wait_pattern(pattern: object) -> str:
    """Validate and preserve one case-sensitive literal wait pattern."""

    if not isinstance(pattern, str):
        raise InputValidationError("wait pattern must be a string")
    try:
        actual_bytes = len(pattern.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise InputValidationError("wait pattern must be valid Unicode") from exc
    if not 1 <= actual_bytes <= MAX_WAIT_PATTERN_BYTES:
        raise InputValidationError(
            f"wait pattern must encode to 1..{MAX_WAIT_PATTERN_BYTES} UTF-8 bytes"
        )
    if "\r" in pattern or "\n" in pattern:
        raise InputValidationError("wait pattern must not contain CR or LF")
    return pattern


@dataclass(frozen=True, slots=True)
class UartTxPayload:
    """Resolved exact bytes and the explicit transformation that produced them."""

    data: bytes
    input_form: Literal["data_b64", "text"]
    line_ending: str | None
    resolved_line_ending: str | None

    @property
    def data_b64(self) -> str:
        return b64encode(self.data).decode("ascii")

    def transformation(self) -> dict[str, object]:
        return {
            "input_form": self.input_form,
            "line_ending": self.line_ending,
            "resolved_line_ending": self.resolved_line_ending,
        }


def prepare_uart_tx_payload(
    *,
    data_b64: object = None,
    text: object = None,
    line_ending: object = None,
    profile_default: str = "none",
) -> UartTxPayload:
    """Resolve the public byte-first TX contract before any state checks."""

    if (data_b64 is None) == (text is None):
        raise UartSendValidationError("Supply exactly one of data_b64 or text")
    resolved: str | None = None
    if data_b64 is not None:
        if not isinstance(data_b64, str) or line_ending is not None:
            raise UartSendValidationError("data_b64 requires a base64 string and no line_ending")
        # Reject oversized input before allocating a decoded payload.
        if len(data_b64) > 1368:
            raise UartSendValidationError("UART send payload must contain 1..1024 bytes")
        try:
            data = b64decode(data_b64, validate=True)
        except (ValueError, Base64Error) as exc:
            raise UartSendValidationError("data_b64 must be valid base64") from exc
        form: Literal["data_b64", "text"] = "data_b64"
    else:
        endings = {"none": b"", "lf": b"\n", "cr": b"\r", "crlf": b"\r\n"}
        if not isinstance(text, str) or not isinstance(line_ending, str):
            raise UartSendValidationError("text requires an explicit line_ending")
        resolved = profile_default if line_ending == "profile_default" else line_ending
        if resolved not in endings:
            raise UartSendValidationError("Invalid UART line_ending")
        try:
            data = text.encode("utf-8") + endings[resolved]
        except UnicodeEncodeError as exc:
            raise UartSendValidationError("text must be valid Unicode") from exc
        form = "text"
    if not 1 <= len(data) <= MAX_UART_SEND_BYTES:
        raise UartSendValidationError(
            "UART send payload must contain 1..1024 bytes", actual_bytes=len(data)
        )
    return UartTxPayload(data, form, line_ending, resolved)


def prepare_uart_send_payload(cmd: object, *, append_newline: object = True) -> bytes:
    """Enhanced wire-encoder text helper; public TX uses the byte-first contract."""

    if not isinstance(cmd, str):
        raise UartSendValidationError("UART send cmd must be a string")
    if not isinstance(append_newline, bool):
        raise UartSendValidationError("UART send append_newline must be a boolean")
    try:
        payload = cmd.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise UartSendValidationError("UART send cmd must be valid Unicode") from exc
    if append_newline and not payload.endswith(b"\n"):
        payload += b"\n"
    if not payload:
        raise UartSendValidationError(
            f"UART send payload must contain 1..{MAX_UART_SEND_BYTES} bytes",
            actual_bytes=0,
        )
    if len(payload) > MAX_UART_SEND_BYTES:
        raise UartSendValidationError(
            f"UART send payload must contain 1..{MAX_UART_SEND_BYTES} bytes",
            actual_bytes=len(payload),
        )
    return payload


def validate_session_max_size_mb(max_size_mb: object) -> int:
    """Return a positive per-session evidence budget in MiB units."""

    if (
        isinstance(max_size_mb, bool)
        or not isinstance(max_size_mb, int)
        or max_size_mb <= 0
    ):
        raise ValueError("session max_size_mb must be a positive integer")
    return max_size_mb


def session_evidence_budget_bytes(max_size_mb: object) -> int:
    """Convert a validated per-session MiB setting to exact evidence bytes."""

    return validate_session_max_size_mb(max_size_mb) * _MIB_BYTES


def validate_reset_pulse(pulse_ms: object) -> int:
    """Return a valid DUT reset pulse duration in milliseconds."""

    if isinstance(pulse_ms, bool) or not isinstance(pulse_ms, int) or not 1 <= pulse_ms <= 10000:
        raise ValueError("Reset pulse_ms must be an integer between 1 and 10000")
    return pulse_ms


def validate_boot_mode(mode: object) -> BootMode:
    """Return a supported DUT boot mode."""

    if not isinstance(mode, str) or mode not in VALID_BOOT_MODES:
        raise ValueError("Boot mode must be 'normal' or 'bootloader'")
    return cast(BootMode, mode)


def validate_serial_port(port: object) -> str:
    """Validate and preserve an exact serial-port identifier."""

    if not isinstance(port, str):
        raise ValueError("serial port must be a string")
    try:
        actual_bytes = len(port.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ValueError("serial port must be valid Unicode") from exc
    if not 1 <= actual_bytes <= MAX_SERIAL_PORT_BYTES:
        raise ValueError(
            f"serial port must encode to 1..{MAX_SERIAL_PORT_BYTES} UTF-8 bytes"
        )
    if _is_unicode_whitespace(port[0]) or _is_unicode_whitespace(port[-1]):
        raise ValueError("serial port must not have leading or trailing Unicode whitespace")
    if any(unicodedata.category(character) == "Cc" for character in port):
        raise ValueError("serial port must not contain Unicode control characters")
    return port


def validate_session_id(session_id: object) -> str:
    """Validate one exact path-safe session identifier."""

    if (
        not isinstance(session_id, str)
        or not session_id
        or session_id.strip() != session_id
        or session_id in {".", ".."}
        or "/" in session_id
        or "\\" in session_id
    ):
        raise InputValidationError("session ID must be a non-empty path-safe name")
    return session_id


def validate_gpio_identifier(value: object, *, field: str) -> str:
    """Validate and return an exact 1..64-byte GPIO role or signal identifier."""

    if not isinstance(value, str):
        raise GpioIdentifierValidationError(field=field, reason="invalid_type")

    try:
        actual_bytes = len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise GpioIdentifierValidationError(
            field=field,
            reason="control_character",
        ) from exc

    if not 1 <= actual_bytes <= MAX_GPIO_IDENTIFIER_BYTES:
        raise GpioIdentifierValidationError(
            field=field,
            reason="invalid_length",
            actual_bytes=actual_bytes,
        )
    if _is_unicode_whitespace(value[0]) or _is_unicode_whitespace(value[-1]):
        raise GpioIdentifierValidationError(
            field=field,
            reason="edge_whitespace",
            actual_bytes=actual_bytes,
        )
    if any(unicodedata.category(character) == "Cc" for character in value):
        raise GpioIdentifierValidationError(
            field=field,
            reason="control_character",
            actual_bytes=actual_bytes,
        )
    return value


def validate_gpio_role(role: object) -> GpioRoleName:
    """Validate and preserve an exact GPIO role identifier."""

    return validate_gpio_identifier(role, field="role")


def validate_gpio_dut_signal(dut_signal: object) -> str:
    """Validate and preserve an exact DUT schematic signal identifier."""

    return validate_gpio_identifier(dut_signal, field="dut_signal")


def validate_gpio_channel(channel: object) -> GpioControlChannel:
    """Return a known physical GPIO control channel."""

    if not isinstance(channel, str) or channel not in VALID_GPIO_CONTROL_CHANNELS:
        raise ValueError("GPIO control channel must be 'CTRL0', 'CTRL1', 'CTRL2', or 'CTRL3'")
    return channel


def validate_gpio_mode(mode: object) -> GpioControlMode:
    """Return a supported GPIO electrical mode."""

    if not isinstance(mode, str) or mode not in VALID_GPIO_MODES:
        raise ValueError("GPIO mode must be 'open_drain' or 'push_pull'")
    return cast(GpioControlMode, mode)


def validate_gpio_level(level: object, *, field: str) -> GpioLevel:
    """Return a supported GPIO logic level."""

    if not isinstance(level, str) or level not in VALID_GPIO_LEVELS:
        raise ValueError(f"GPIO {field} must be 'low' or 'high'")
    return cast(GpioLevel, level)


def validate_gpio_mode_configuration(
    *,
    mode: object,
    active_level: object,
    idle_level: object,
) -> tuple[GpioControlMode, GpioLevel, GpioLevel | None]:
    """Validate the complete Phase 1 GPIO electrical-mode matrix."""

    mode_name = validate_gpio_mode(mode)
    active_level_name = validate_gpio_level(active_level, field="active_level")
    idle_level_name = (
        None
        if idle_level is None
        else validate_gpio_level(idle_level, field="idle_level")
    )

    if mode_name == "open_drain":
        if active_level_name != "low":
            raise ValueError("GPIO open_drain active_level must be 'low'")
        if idle_level_name is not None:
            raise ValueError("GPIO open_drain idle_level must be omitted")
    else:
        if idle_level_name is None:
            raise ValueError("GPIO push_pull idle_level is required")
        if idle_level_name == active_level_name:
            raise ValueError("GPIO push_pull idle_level must be opposite active_level")

    return mode_name, active_level_name, idle_level_name


def validate_gpio_configuration(
    *,
    channel: object,
    role: object,
    dut_signal: object,
    mode: object,
    active_level: object,
    idle_level: object = None,
) -> ValidatedGpioConfiguration:
    """Validate a complete GPIO mapping in the canonical field order."""

    channel_name = validate_gpio_channel(channel)
    role_name = validate_gpio_role(role)
    dut_signal_name = validate_gpio_dut_signal(dut_signal)
    mode_name, active_level_name, idle_level_name = validate_gpio_mode_configuration(
        mode=mode,
        active_level=active_level,
        idle_level=idle_level,
    )
    return ValidatedGpioConfiguration(
        channel=channel_name,
        role=role_name,
        dut_signal=dut_signal_name,
        mode=mode_name,
        active_level=active_level_name,
        idle_level=idle_level_name,
    )


def validate_gpio_source(source: object) -> GpioModeRequestSource:
    """Return a known GPIO request source."""

    if not isinstance(source, str) or source not in {"config", "runtime"}:
        raise ValueError("GPIO mode source must be 'config' or 'runtime'")
    return cast(GpioModeRequestSource, source)


def _is_unicode_whitespace(character: str) -> bool:
    codepoint = ord(character)
    return (
        0x0009 <= codepoint <= 0x000D
        or codepoint in {0x0020, 0x0085, 0x00A0, 0x1680, 0x2028, 0x2029, 0x202F, 0x205F, 0x3000}
        or 0x2000 <= codepoint <= 0x200A
    )
