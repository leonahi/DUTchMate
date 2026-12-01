"""Command-line entrypoint for DUTchMate."""

from __future__ import annotations

from typing import Annotated, NoReturn

import typer

from dutchmate_cli.baseline import format_baseline_mutation
from dutchmate_cli.capture import format_capture_result
from dutchmate_cli.client import (
    ServiceClientError,
    ServiceUnavailableError,
    capture_uart,
    change_connection,
    clear_session_baseline,
    configure_gpio_mode,
    fetch_recent_logs,
    fetch_status,
    get_debug_session,
    interact_uart,
    list_debug_sessions,
    mark_session_baseline,
    monitor_uart,
    reset_dut,
    send_uart_command,
    set_boot_mode,
    wait_for_pattern,
)
from dutchmate_cli.config import CliConfig, CliConfigError, load_cli_config
from dutchmate_cli.console import run_console
from dutchmate_cli.devices import DeviceSelectionError, format_devices, resolve_start_serial_port
from dutchmate_cli.dut import format_boot_mode_result, format_reset_result
from dutchmate_cli.follow import run_follow
from dutchmate_cli.gpio import format_gpio_mode_result
from dutchmate_cli.lifecycle import (
    LifecycleError,
    start_service,
    stop_service,
)
from dutchmate_cli.logs import format_recent_logs
from dutchmate_cli.mcp import McpLaunchError, McpLogLevel, launch_mcp
from dutchmate_cli.monitor import format_monitor_result
from dutchmate_cli.send import format_uart_send
from dutchmate_cli.sessions import format_session_detail, format_session_list
from dutchmate_cli.status import format_status
from dutchmate_cli.wait import format_wait_pattern
from dutchmate_core.device_connection.discovery import (
    list_dutchmate_candidates,
    list_serial_ports,
)
from dutchmate_core.operations import MonitorCondition
from dutchmate_core.operations.monitor import validate_monitor_request
from dutchmate_core.profile import (
    DutProfileError,
    resolve_dut_profile,
    resolve_profile_mode,
)
from dutchmate_core.validation import (
    prepare_uart_tx_payload,
    validate_capture_duration,
    validate_gpio_configuration,
)

app = typer.Typer(help="DUTchMate hardware debug helper.", no_args_is_help=True)
dut_app = typer.Typer(help="Run DUT-level workflows through configured control roles.")
gpio_app = typer.Typer(help="Configure and inspect DUT control GPIO channels.")
app.add_typer(dut_app, name="dut")
app.add_typer(gpio_app, name="gpio")


@app.callback()
def main() -> None:
    """DUTchMate command-line interface."""


def _validate_positive_seconds(value: float) -> float:
    try:
        return validate_capture_duration(value)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc


@app.command()
def start(
    host: Annotated[
        str | None,
        typer.Option("--host", help="Host interface for the local Device Core Service."),
    ] = None,
    port: Annotated[
        int | None,
        typer.Option("--port", min=1, max=65535, help="HTTP port for the local service."),
    ] = None,
    serial_port: Annotated[
        str | None,
        typer.Option("--serial-port", help="Selected backend serial device path."),
    ] = None,
    backend: Annotated[
        str | None,
        typer.Option("--backend", help="Required backend mode: basic or enhanced."),
    ] = None,
    baudrate: Annotated[
        int | None,
        typer.Option("--baudrate", help="DUT UART baud rate. Enhanced defaults to 115200."),
    ] = None,
) -> None:
    """Start the Device Core Service."""
    config = _load_config_or_fail()
    resolved_host = host or config.daemon.host
    resolved_port = port or config.daemon.port
    try:
        resolved_mode = resolve_profile_mode(config.profile, backend)
        initial_profile = resolve_dut_profile(
            config.profile,
            mode=resolved_mode,
            serial_port=serial_port,
            baudrate=baudrate,
        )
        configured_serial_port = initial_profile.current_serial_port
        resolved_serial_port = (
            resolve_start_serial_port(
                configured_serial_port,
                list_dutchmate_candidates(),
            )
            if resolved_mode == "enhanced"
            else configured_serial_port
        )
        profile = resolve_dut_profile(
            config.profile,
            mode=resolved_mode,
            serial_port=resolved_serial_port,
            baudrate=baudrate,
        )
    except (DutProfileError, DeviceSelectionError) as exc:
        _fail(str(exc))

    try:
        result = start_service(
            host=resolved_host,
            port=resolved_port,
            session_root=config.sessions.path,
            session_max_size_mb=config.sessions.max_size_mb,
            session_max_count=config.sessions.max_count,
            profile=profile,
        )
    except LifecycleError as exc:
        _fail(str(exc))

    typer.echo(f"Device Core Service started (pid {result.pid}, {result.url})")
    if not result.ready:
        typer.echo(f"Status endpoint is not ready yet. Logs: {result.log_file}")


@app.command()
def stop() -> None:
    """Stop the Device Core Service."""
    try:
        result = stop_service()
    except LifecycleError as exc:
        _fail(str(exc))

    if result.stopped:
        typer.echo(f"Device Core Service stopped (pid {result.pid})")
    else:
        typer.echo(f"Device Core Service is still shutting down (pid {result.pid})")


@app.command()
def devices(
    all_ports: Annotated[
        bool,
        typer.Option("--all", help="Show all serial ports, not just DUTchMate candidates."),
    ] = False,
) -> None:
    """List serial ports that may be DUTchMate Debug Helpers."""
    candidates = list_serial_ports() if all_ports else list_dutchmate_candidates()
    typer.echo(format_devices(candidates))


@app.command()
def status(
    service_url: Annotated[
        str | None,
        typer.Option(
            "--service-url",
            help="Base URL for the local Device Core Service.",
        ),
    ] = None,
) -> None:
    """Show DUTchMate service and hardware status."""
    resolved_service_url = _resolve_service_url(service_url)
    try:
        payload = fetch_status(service_url=resolved_service_url)
    except ServiceUnavailableError as exc:
        _fail(str(exc))
    except ServiceClientError as exc:
        _fail(str(exc))

    typer.echo(format_status(payload))


@app.command("sessions")
def sessions_command(
    limit: Annotated[
        int,
        typer.Option("--limit", min=1, max=100, help="Maximum sessions to return."),
    ] = 50,
    cursor: Annotated[
        str | None,
        typer.Option("--cursor", help="Opaque continuation cursor from a previous page."),
    ] = None,
    service_url: Annotated[
        str | None,
        typer.Option("--service-url", help="Base URL for the local Device Core Service."),
    ] = None,
) -> None:
    """List bounded debug-session summaries."""

    resolved_service_url = _resolve_service_url(service_url)
    try:
        payload = list_debug_sessions(
            limit=limit,
            cursor=cursor,
            service_url=resolved_service_url,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    except ServiceUnavailableError as exc:
        _fail(str(exc))
    except ServiceClientError as exc:
        _fail(str(exc))
    typer.echo(format_session_list(payload))


@app.command("session")
def session_command(
    session_id: Annotated[str, typer.Argument(help="Exact debug-session ID.")],
    service_url: Annotated[
        str | None,
        typer.Option("--service-url", help="Base URL for the local Device Core Service."),
    ] = None,
) -> None:
    """Show bounded detail for one debug session."""

    resolved_service_url = _resolve_service_url(service_url)
    try:
        payload = get_debug_session(session_id, service_url=resolved_service_url)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    except ServiceUnavailableError as exc:
        _fail(str(exc))
    except ServiceClientError as exc:
        _fail(str(exc))
    typer.echo(format_session_detail(payload))


@app.command("mark-baseline")
def mark_baseline_command(
    session_id: Annotated[str, typer.Argument(help="Eligible native debug-session ID.")],
    service_url: Annotated[
        str | None,
        typer.Option("--service-url", help="Base URL for the local Device Core Service."),
    ] = None,
) -> None:
    """Designate an eligible stored session as the baseline."""

    resolved_service_url = _resolve_service_url(service_url)
    try:
        payload = mark_session_baseline(
            session_id,
            service_url=resolved_service_url,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    except ServiceUnavailableError as exc:
        _fail(str(exc))
    except ServiceClientError as exc:
        _fail(str(exc))
    typer.echo(format_baseline_mutation(payload, action="mark"))


@app.command("clear-baseline")
def clear_baseline_command(
    session_id: Annotated[str, typer.Argument(help="Exact debug-session ID to clear.")],
    service_url: Annotated[
        str | None,
        typer.Option("--service-url", help="Base URL for the local Device Core Service."),
    ] = None,
) -> None:
    """Clear the baseline only if it names the requested session."""

    resolved_service_url = _resolve_service_url(service_url)
    try:
        payload = clear_session_baseline(
            session_id,
            service_url=resolved_service_url,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    except ServiceUnavailableError as exc:
        _fail(str(exc))
    except ServiceClientError as exc:
        _fail(str(exc))
    typer.echo(format_baseline_mutation(payload, action="clear"))


@app.command("logs")
def logs_command(
    session_id: Annotated[
        str | None,
        typer.Option("--session", help="Exact native debug-session ID."),
    ] = None,
    last: Annotated[
        int,
        typer.Option("--last", min=1, max=1000, help="Newest complete lines to return."),
    ] = 300,
    service_url: Annotated[
        str | None,
        typer.Option("--service-url", help="Base URL for the local Device Core Service."),
    ] = None,
) -> None:
    """Show recent UART logs from an active or terminal native session."""

    resolved_service_url = _resolve_service_url(service_url)
    try:
        payload = fetch_recent_logs(
            session_id=session_id,
            lines=last,
            service_url=resolved_service_url,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    except ServiceUnavailableError as exc:
        _fail(str(exc))
    except ServiceClientError as exc:
        _fail(str(exc))
    typer.echo(format_recent_logs(payload))


@app.command("wait")
def wait_command(
    pattern: Annotated[str, typer.Argument(help="Case-sensitive literal pattern.")],
    timeout_s: Annotated[
        float,
        typer.Option(
            "--timeout",
            callback=_validate_positive_seconds,
            help="Maximum wait in seconds.",
        ),
    ],
    service_url: Annotated[
        str | None,
        typer.Option("--service-url", help="Base URL for the local Device Core Service."),
    ] = None,
) -> None:
    """Wait for a literal in new complete UART lines."""

    resolved_service_url = _resolve_service_url(service_url)
    try:
        payload = wait_for_pattern(
            pattern=pattern,
            timeout_s=timeout_s,
            service_url=resolved_service_url,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    except ServiceUnavailableError as exc:
        _fail(str(exc))
    except ServiceClientError as exc:
        _fail(str(exc))
    typer.echo(format_wait_pattern(payload))


@app.command("send")
def send_command(
    text: Annotated[str | None, typer.Argument(help="UTF-8 text payload.")] = None,
    data_b64: Annotated[str | None, typer.Option("--data-b64", help="Exact base64 bytes.")] = None,
    line_ending: Annotated[str | None, typer.Option("--line-ending")] = None,
    service_url: Annotated[str | None, typer.Option("--service-url")] = None,
) -> None:
    """Send exact audited bytes; text requires an explicit line ending."""

    try:
        prepare_uart_tx_payload(data_b64=data_b64, text=text, line_ending=line_ending)
        payload = send_uart_command(
            data_b64=data_b64,
            text=text,
            line_ending=line_ending,
            service_url=_resolve_service_url(service_url),
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    except (ServiceUnavailableError, ServiceClientError) as exc:
        _fail(str(exc))
    typer.echo(format_uart_send(payload))


def _connection_command(action: str, service_url: str | None) -> None:
    try:
        payload = change_connection(action, service_url=_resolve_service_url(service_url))
    except ServiceClientError as exc:
        _fail(str(exc))
    typer.echo(
        f"Connection: {payload.get('connection_state')}\n"
        f"Session: {payload.get('session_id')}\nSegment: {payload.get('segment_id')}"
    )


@app.command("release")
def release_command(
    service_url: Annotated[str | None, typer.Option("--service-url")] = None,
) -> None:
    """Release the transport for an external tool; keep the journal alive."""
    _connection_command("release", service_url)


@app.command("reacquire")
def reacquire_command(
    service_url: Annotated[str | None, typer.Option("--service-url")] = None,
) -> None:
    """Reacquire the configured backend with a fresh observation segment."""
    _connection_command("reacquire", service_url)


@app.command("follow")
def follow_command(
    cursor: Annotated[
        str | None, typer.Option("--cursor", help="Resume an opaque evidence cursor.")
    ] = None,
    service_url: Annotated[str | None, typer.Option("--service-url")] = None,
) -> None:
    """Display new durable UART and action evidence; Ctrl-C closes only this view."""

    try:
        run_follow(cursor=cursor, service_url=_resolve_service_url(service_url))
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    except ServiceClientError as exc:
        _fail(str(exc))


@app.command("console")
def console_command(
    line_ending: Annotated[str, typer.Option("--line-ending")] = "profile_default",
    service_url: Annotated[str | None, typer.Option("--service-url")] = None,
) -> None:
    """Send human input lines through audited service TX while following evidence."""

    try:
        run_console(line_ending=line_ending, service_url=_resolve_service_url(service_url))
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    except ServiceClientError as exc:
        _fail(str(exc))


@app.command("interact")
def interact_command(
    text: Annotated[str | None, typer.Argument(help="UTF-8 text payload.")] = None,
    data_b64: Annotated[str | None, typer.Option("--data-b64")] = None,
    line_ending: Annotated[str | None, typer.Option("--line-ending")] = None,
    seconds: Annotated[float | None, typer.Option("--seconds")] = None,
    until: Annotated[str | None, typer.Option("--until")] = None,
    timeout_s: Annotated[float | None, typer.Option("--timeout")] = None,
    service_url: Annotated[str | None, typer.Option("--service-url")] = None,
) -> None:
    """Send once, then observe until a finite duration or condition completes."""

    try:
        prepare_uart_tx_payload(data_b64=data_b64, text=text, line_ending=line_ending)
        validate_monitor_request(
            duration_s=seconds,
            conditions=(MonitorCondition(until),) if until is not None else None,
            timeout_s=timeout_s,
        )
        payload = interact_uart(
            data_b64=data_b64,
            text=text,
            line_ending=line_ending,
            duration_s=seconds,
            until=until,
            timeout_s=timeout_s,
            service_url=_resolve_service_url(service_url),
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    except (ServiceUnavailableError, ServiceClientError) as exc:
        _fail(str(exc))
    typer.echo(format_monitor_result(payload).replace("Monitor ", "Interact ", 1))


@app.command("monitor")
def monitor_command(
    seconds: Annotated[
        float | None,
        typer.Option("--seconds", help="Bounded observation duration in seconds."),
    ] = None,
    until: Annotated[
        str | None,
        typer.Option("--until", help="Case-sensitive literal completion condition."),
    ] = None,
    timeout_s: Annotated[
        float | None,
        typer.Option("--timeout", help="Condition deadline in seconds."),
    ] = None,
    service_url: Annotated[
        str | None,
        typer.Option("--service-url", help="Base URL for the local Device Core Service."),
    ] = None,
) -> None:
    """Observe the continuous UART evidence stream through a bounded window."""

    try:
        validate_monitor_request(
            duration_s=seconds,
            conditions=(MonitorCondition(pattern=until),) if until is not None else None,
            timeout_s=timeout_s,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    resolved_service_url = _resolve_service_url(service_url)
    try:
        payload = monitor_uart(
            duration_s=seconds,
            until=until,
            timeout_s=timeout_s,
            service_url=resolved_service_url,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    except ServiceUnavailableError as exc:
        _fail(str(exc))
    except ServiceClientError as exc:
        _fail(str(exc))
    typer.echo(format_monitor_result(payload))


@app.command()
def capture(
    seconds: Annotated[
        float,
        typer.Option(
            "--seconds",
            callback=_validate_positive_seconds,
            help="Capture duration in seconds.",
        ),
    ],
    service_url: Annotated[
        str | None,
        typer.Option(
            "--service-url",
            help="Base URL for the local Device Core Service.",
        ),
    ] = None,
) -> None:
    """Capture DUT UART evidence into a debug session."""
    resolved_service_url = _resolve_service_url(service_url)
    try:
        payload = capture_uart(
            duration_s=seconds,
            service_url=resolved_service_url,
        )
    except ServiceUnavailableError as exc:
        _fail(str(exc))
    except ServiceClientError as exc:
        _fail(str(exc))

    typer.echo(format_capture_result(payload))


@gpio_app.command("mode")
def gpio_mode(
    channel: Annotated[
        str,
        typer.Argument(help="Control channel to configure, for example CTRL0."),
    ],
    role: Annotated[
        str,
        typer.Argument(help="User-facing role name, for example reset or power_enable."),
    ],
    dut_signal: Annotated[
        str,
        typer.Argument(help="DUT signal connected to the channel, for example RESET_N."),
    ],
    mode: Annotated[
        str,
        typer.Option("--mode", help="GPIO drive mode: open_drain or push_pull."),
    ],
    active_level: Annotated[
        str,
        typer.Option("--active-level", help="Asserted signal level: low or high."),
    ],
    idle_level: Annotated[
        str | None,
        typer.Option("--idle-level", help="Optional idle signal level: low or high."),
    ] = None,
    service_url: Annotated[
        str | None,
        typer.Option(
            "--service-url",
            help="Base URL for the local Device Core Service.",
        ),
    ] = None,
) -> None:
    """Configure a DUT control GPIO channel."""
    try:
        request = validate_gpio_configuration(
            channel=channel,
            role=role,
            dut_signal=dut_signal,
            mode=mode,
            active_level=active_level,
            idle_level=idle_level,
        )
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc

    resolved_service_url = _resolve_service_url(service_url)
    try:
        payload = configure_gpio_mode(
            channel=request.channel,
            role=request.role,
            dut_signal=request.dut_signal,
            mode=request.mode,
            active_level=request.active_level,
            idle_level=request.idle_level,
            service_url=resolved_service_url,
        )
    except ServiceUnavailableError as exc:
        _fail(str(exc))
    except ServiceClientError as exc:
        _fail(str(exc))

    typer.echo(format_gpio_mode_result(payload))


@dut_app.command("reset")
def dut_reset(
    pulse_ms: Annotated[
        int,
        typer.Option("--pulse-ms", min=1, max=10000, help="Reset pulse width in milliseconds."),
    ] = 100,
    service_url: Annotated[
        str | None,
        typer.Option(
            "--service-url",
            help="Base URL for the local Device Core Service.",
        ),
    ] = None,
) -> None:
    """Pulse the DUT reset control role."""
    resolved_service_url = _resolve_service_url(service_url)
    try:
        payload = reset_dut(pulse_ms=pulse_ms, service_url=resolved_service_url)
    except ServiceUnavailableError as exc:
        _fail(str(exc))
    except ServiceClientError as exc:
        _fail(str(exc))

    typer.echo(format_reset_result(payload))


@dut_app.command("boot-mode")
def dut_boot_mode(
    mode: Annotated[
        str,
        typer.Argument(help="Boot mode to apply: normal or bootloader."),
    ],
    service_url: Annotated[
        str | None,
        typer.Option(
            "--service-url",
            help="Base URL for the local Device Core Service.",
        ),
    ] = None,
) -> None:
    """Set the DUT boot/control role."""
    resolved_service_url = _resolve_service_url(service_url)
    try:
        payload = set_boot_mode(mode=mode, service_url=resolved_service_url)
    except ServiceUnavailableError as exc:
        _fail(str(exc))
    except ServiceClientError as exc:
        _fail(str(exc))

    typer.echo(format_boot_mode_result(payload))


@app.command()
def mcp(
    service_url: Annotated[
        str | None,
        typer.Option(
            "--service-url",
            envvar="DUTCHMATE_SERVICE_URL",
            help="Base URL for the local Device Core Service.",
        ),
    ] = None,
    log_level: Annotated[
        McpLogLevel,
        typer.Option(
            "--log-level",
            case_sensitive=False,
            help="MCP process log level.",
        ),
    ] = McpLogLevel.INFO,
) -> None:
    """Run the MCP server over stdio."""

    try:
        launch_mcp(service_url=service_url, log_level=log_level)
    except McpLaunchError as exc:
        _fail(str(exc))


def _fail(message: str) -> NoReturn:
    typer.echo(f"Error: {message}", err=True)
    raise typer.Exit(code=1)


def _load_config_or_fail() -> CliConfig:
    try:
        return load_cli_config()
    except CliConfigError as exc:
        _fail(str(exc))


def _resolve_service_url(service_url: str | None) -> str:
    if service_url is not None:
        return service_url
    return _load_config_or_fail().service_url
