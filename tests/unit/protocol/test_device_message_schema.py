import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from referencing import Registry, Resource

SCHEMA_PATH = (
    Path(__file__).parents[3] / "hardware" / "protocol" / "v1" / "device_to_host.schema.json"
)
ERRORS_SCHEMA_PATH = SCHEMA_PATH.with_name("errors.schema.json")
EXAMPLES_PATH = SCHEMA_PATH.parent / "examples"


def _validator() -> Draft202012Validator:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    errors_schema = json.loads(ERRORS_SCHEMA_PATH.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    registry = Registry().with_resource(
        errors_schema["$id"],
        Resource.from_contents(errors_schema),
    )
    return Draft202012Validator(schema, registry=registry)


@pytest.mark.parametrize(
    "example_path",
    [
        path
        for path in sorted(EXAMPLES_PATH.glob("*.json"))
        if "cmd" not in json.loads(path.read_text(encoding="utf-8"))
    ],
    ids=lambda path: path.name,
)
def test_every_checked_in_device_message_example_matches_the_schema(
    example_path: Path,
) -> None:
    _validator().validate(json.loads(example_path.read_text(encoding="utf-8")))


def _hello(capability: str) -> dict[str, object]:
    return {
        "type": "hello",
        "v": 1,
        "firmware": "0.1.0",
        "device": "dutchmate-rp2350",
        "capabilities": [capability],
    }


@pytest.mark.parametrize(
    "capability",
    ["uart_receive", "device_timestamp", "overflow_telemetry"],
)
def test_schema_accepts_phase1_enhanced_capability(capability: str) -> None:
    _validator().validate(_hello(capability))


def test_schema_rejects_legacy_uart_capture_capability() -> None:
    with pytest.raises(ValidationError):
        _validator().validate(_hello("uart_capture"))


def _batch() -> dict[str, object]:
    return json.loads((EXAMPLES_PATH / "uart_batch_event.json").read_bytes())


@pytest.mark.parametrize("changes", [
    {"chunks": [[False, 1], [4, 2]]},
    {"chunks": [[1, 1], [4, 2]]},
    {"chunks": [[0, 1], [501, 2]]},
    {"chunks": [[0, 1], [4, 1], [3, 1]]},
    {"chunks": [[0, 1], [4, 0]]},
    {"chunks": [[0, 1], [4, 1]]},
    {"chunks": [[0, 1]]},
    {"chunks": [[0, 1]] * 17},
    {"timestamp_us": (1 << 64) - 1},
    {"channel": 256},
    {"data_b64": "!!!"},
    {"extra": True},
])
def test_parser_rejects_invalid_uart_batches(changes: dict[str, object]) -> None:
    from dutchmate_core.device_connection.errors import ProtocolValidationError
    from dutchmate_core.device_connection.parser import parse_device_message

    with pytest.raises(ProtocolValidationError):
        parse_device_message(json.dumps(_batch() | changes))


def test_uart_batch_frame_bound_counts_actual_wire_bytes() -> None:
    from dutchmate_core.device_connection.errors import ProtocolValidationError
    from dutchmate_core.device_connection.messages import UartBatchMessage
    from dutchmate_core.device_connection.stream import NdjsonStreamParser

    data = json.dumps(_batch()).encode()
    full = b"{" + b" " * (256 - len(data) - 2) + data[1:] + b"\r\n"
    assert len(full) == 256
    assert isinstance(NdjsonStreamParser().feed(full)[0], UartBatchMessage)
    with pytest.raises(ProtocolValidationError):
        NdjsonStreamParser().feed(b"{ " + full[1:])
