"""Check that native install links request the registration shown to users."""

import json
import re
from base64 import b64decode
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

SETUP_GUIDE = Path(__file__).resolve().parents[2] / "docs/mcp_setup.md"


def test_native_install_links_match_pinned_local_runner_examples() -> None:
    guide = SETUP_GUIDE.read_text(encoding="utf-8")
    runners = dict(re.findall(r"^\| `/absolute/path/to/(uvx|pipx)` \| `([^\n]+)` \|$", guide, re.M))
    uv_args = json.loads(runners["uvx"])
    package = uv_args[2]
    assert re.fullmatch(r"dutchmate==\d+\.\d+\.\d+", package)
    adapter = ["dutchmate-mcp", "--service-url", "http://127.0.0.1:2040"]
    assert uv_args == ["--isolated", "--from", package, *adapter]
    assert json.loads(runners["pipx"]) == ["run", "--spec", package, *adapter]

    links = dict(re.findall(r"^\[(vscode|cursor)-dutchmate\]: (\S+)$", guide, re.M))
    assert "[Review in VS Code][vscode-dutchmate]" in guide
    assert "[Review in Cursor][cursor-dutchmate]" in guide

    wrapper = urlsplit(links["vscode"])
    assert (wrapper.scheme, wrapper.netloc, wrapper.path) == ("https", "vscode.dev", "/redirect")
    query = parse_qs(wrapper.query, strict_parsing=True)
    assert query.keys() == {"url"}
    (native_url,) = query["url"]
    native = urlsplit(native_url)
    assert (native.scheme, native.netloc, native.path) == ("vscode", "", "mcp/install")
    assert json.loads(unquote(native.query)) == {
        "name": "dutchmate",
        "type": "stdio",
        "command": "uvx",
        "args": uv_args,
    }

    cursor = urlsplit(links["cursor"])
    assert (cursor.scheme, cursor.netloc, cursor.path) == ("https", "cursor.com", "/install-mcp")
    query = parse_qs(cursor.query, strict_parsing=True)
    assert query.keys() == {"name", "config"} and query["name"] == ["dutchmate"]
    (encoded,) = query["config"]
    assert json.loads(b64decode(encoded, validate=True)) == {"command": "uvx", "args": uv_args}
