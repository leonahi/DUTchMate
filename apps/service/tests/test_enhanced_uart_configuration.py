"""Exercise the serial owner, HTTP service, and durable evidence with a scripted helper."""

import base64
import json
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from enhanced_serial_fixture import PipeSerial
from fastapi.testclient import TestClient

from dutchmate_cli.client import send_uart_command
from dutchmate_core.backends.contracts import BackendInputError
from dutchmate_core.backends.enhanced_serial_io import open_async_enhanced_serial_adapter
from dutchmate_core.profile import parse_dut_profile_config, resolve_dut_profile
from dutchmate_core.workflows.uart_send import UartSendError
from dutchmate_service import startup
from dutchmate_service.app import create_app
from dutchmate_service.enhanced_async import open_enhanced_async_host


def _profile(baudrate=None, *, reconnect_timeout_s=5.0):
    config = parse_dut_profile_config({
        "backend": {
            "mode": "enhanced", "serial_port": "/test/pipe",
            "reconnect_timeout_s": reconnect_timeout_s,
        },
        "hardware": {"uart": {"tx_enabled": True}},
    })
    return resolve_dut_profile(config, baudrate=baudrate)


def _install_helper(monkeypatch, *response_modes, uart_send_delay=0.0, batch_modes=None):
    resources = []

    async def open_adapter(**kwargs):
        index = len(resources)
        resource = PipeSerial(
            origin_us=(index + 1) * 1000, uart_configuration=response_modes[index],
            uart_send_delay=uart_send_delay,
            uart_batch=batch_modes[index] if batch_modes else "unsupported",
        )
        resources.append(resource)
        return await open_async_enhanced_serial_adapter(
            **kwargs, open_connection=resource.open_connection,
        )

    def open_host(**kwargs):
        return open_enhanced_async_host(**kwargs, open_adapter=open_adapter)

    monkeypatch.setattr(startup, "open_enhanced_async_host", open_host)
    return resources


def test_negotiates_every_epoch_before_publishing_verified_evidence(tmp_path, monkeypatch):
    resources = _install_helper(
        monkeypatch, "ok", "ok", "ok", batch_modes=("ok", "unsupported", "ok"),
    )
    profile = _profile(921600)
    runtime = startup.build_startup_runtime(session_root=tmp_path, profile=profile)
    client = TestClient(create_app(runtime=runtime, profile=profile))
    try:
        status = client.get("/status").json()
        session_id = status["active_session_id"]
        applied = {
            "baudrate": 921600, "data_bits": 8, "parity": "none", "stop_bits": 1,
            "rtscts": False, "xonxoff": False, "configuration_source": "firmware_ack",
        }
        assert status["applied_uart"] == applied
        assert status["uart_capture_format"] == "uart_batch"
        resources[0].disconnect()
        expiry = time.monotonic() + 2.0
        while time.monotonic() < expiry:
            status = client.get("/status").json()
            if status["connected"] and status["timestamp_provenance"]["segment_id"] == 1:
                break
            time.sleep(0.005)
        else:
            pytest.fail(f"Replacement did not publish segment 1: {status}")
        assert status["applied_uart"] == applied
        assert status["uart_capture_format"] == "uart"
        assert client.post("/connection/release").status_code == 200
        assert client.get("/status").json()["applied_uart"] is None
        assert client.post("/connection/reacquire").status_code == 200
        reacquired = client.get("/status").json()
        assert reacquired["applied_uart"] == applied
        assert reacquired["uart_capture_format"] == "uart_batch"
        assert [resource.commands for resource in resources] == [
            [{"cmd": "configure_uart", "baudrate": 921600}, {"cmd": "enable_uart_batch"}],
        ] * 3
    finally:
        runtime.close()
    metadata = json.loads((tmp_path / session_id / "metadata.json").read_text())
    assert metadata["profile_digest_sha256"] == profile.digest_sha256
    assert [segment["serial"] for segment in metadata["segments"]] == [applied] * 3
    assert (tmp_path / session_id / "uart_raw.log").read_bytes() == (
        b"NEW\n\x00\x01\xffNEW\nNEW\n\x00\x01\xff"
    )


@pytest.mark.parametrize("mode", ["legacy", "wrong-rate"])
def test_failed_default_negotiation_closes_without_falling_back(tmp_path, monkeypatch, mode):
    resources = _install_helper(monkeypatch, mode)
    with pytest.raises(BackendInputError, match="115200 baud|does not match"):
        startup.build_startup_runtime(session_root=tmp_path, profile=_profile())
    assert resources[0].commands == [{"cmd": "configure_uart", "baudrate": 115200}]
    assert resources[0].close_calls == 1
    assert not list(tmp_path.glob("*/metadata.json"))


def test_explicit_460800_uses_legacy_helper_without_negotiation(tmp_path, monkeypatch):
    resources = _install_helper(monkeypatch, "legacy")
    runtime = startup.build_startup_runtime(session_root=tmp_path, profile=_profile(460800))
    try:
        assert not resources[0].commands
        assert runtime.status().applied_uart["configuration_source"] == "v1_baseline"
    finally:
        runtime.close()


def test_reconnect_rejection_is_terminal_and_preserves_old_segment(tmp_path, monkeypatch):
    resources = _install_helper(monkeypatch, "ok", "wrong-rate")
    profile = _profile(921600)
    runtime = startup.build_startup_runtime(session_root=tmp_path, profile=profile)
    session_id = runtime.status().active_session_id
    try:
        resources[0].disconnect()
        expiry = time.monotonic() + 2.0
        while time.monotonic() < expiry and runtime.status().connection_state != "disconnected":
            time.sleep(0.005)
        status = runtime.status()
        assert status.connection_state == "disconnected"
        assert status.connection_error["context"]["reason"] == "uart_configuration_failed"
        assert status.applied_uart is None
        assert len(resources) == 2 and resources[1].close_calls == 1
    finally:
        runtime.close()
    metadata = json.loads((tmp_path / session_id / "metadata.json").read_text())
    assert len(metadata["segments"]) == 1
    assert (tmp_path / session_id / "uart_raw.log").read_bytes() == b"NEW\n"


def test_slow_send_survives_old_command_bound_and_interact_rejects_short_window(
    tmp_path, monkeypatch,
):
    resources = _install_helper(monkeypatch, "ok", uart_send_delay=1.1)
    profile = _profile(300)
    runtime = startup.build_startup_runtime(session_root=tmp_path, profile=profile)
    client = TestClient(create_app(runtime=runtime, profile=profile))
    data_b64 = base64.b64encode(bytes(1024)).decode()

    def request(http_request):
        assert http_request.extensions["timeout"]["read"] == pytest.approx(38.579)
        response = client.post(http_request.url.path, json=json.loads(http_request.content))
        return httpx.Response(response.status_code, json=response.json())

    try:
        short = client.post("/dut/interact", json={"data_b64": data_b64, "duration_s": 30})
        assert short.status_code == 400
        assert [cmd["cmd"] for cmd in resources[0].commands] == ["configure_uart"]
        result = send_uart_command(data_b64=data_b64, transport=httpx.MockTransport(request))
        assert result["accepted_bytes"] == 1024
        assert [cmd["cmd"] for cmd in resources[0].commands] == ["configure_uart", "uart_send"]
    finally:
        runtime.close()


def test_shutdown_cancels_slow_send_without_releasing_or_replaying_it(tmp_path, monkeypatch):
    resources = _install_helper(monkeypatch, "ok", uart_send_delay=20.0)
    profile = _profile(300)
    runtime = startup.build_startup_runtime(session_root=tmp_path, profile=profile)
    client = TestClient(create_app(runtime=runtime, profile=profile))
    session_id = runtime.status().active_session_id
    with ThreadPoolExecutor(max_workers=1) as executor:
        send = executor.submit(runtime.send_uart, data_b64=base64.b64encode(bytes(1024)).decode())
        try:
            expiry = time.monotonic() + 1.0
            while time.monotonic() < expiry and len(resources[0].commands) < 2:
                time.sleep(0.005)
            assert resources[0].commands[-1]["cmd"] == "uart_send"
            assert client.post("/connection/release").status_code == 409
        finally:
            runtime.close()
        with pytest.raises(UartSendError) as error:
            send.result(timeout=1.0)
        assert error.value.context["bytes_accepted"] is None
    assert len(resources) == 1 and len(resources[0].commands) == 2
    actions = [
        json.loads(line)
        for line in (tmp_path / session_id / "operation_events.jsonl").read_text().splitlines()
    ]
    assert [action["status"] for action in actions if action["type"] == "uart_tx_result"] == [
        "cancelled",
    ]
