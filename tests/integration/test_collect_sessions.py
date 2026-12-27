"""Collecting a second session into a recording (``new_episodes``), then replaying.

Every MCP client numbers its requests from the start, so the two sessions here share
the number 2. Each has to get its own answers back.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from scripted_client import (
    SessionResult,
    initialize_sequence,
    reference_server_cmd,
    run_session,
    tool_call,
)
from scripted_http_client import (
    free_port,
    in_process_server,
    run_http_session,
    start_reference_http_server,
)

from mcp_cassette.cassette import Cassette
from mcp_cassette.lint.engine import extract_surfaces
from mcp_cassette.transports.http.proxy import RecordingProxy
from mcp_cassette.transports.http.server import HttpReplayServer

_CLI = [sys.executable, "-m", "mcp_cassette"]
_LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
_FIRST = [*initialize_sequence(), _LIST, tool_call(3, "echo", {"text": "first"})]
_SECOND = [*initialize_sequence(), tool_call(2, "echo", {"text": "second"})]


def _collect_stdio(path: Path) -> None:
    server = ["--", *reference_server_cmd()]
    run_session([*_CLI, "record", "--cassette", str(path), *server], _FIRST)
    run_session([*_CLI, "serve", str(path), "--new-episodes", *server], _SECOND)


def _collect_http(path: Path, *, json_response: bool) -> None:
    port = free_port()
    real_url = f"http://127.0.0.1:{port}/mcp"
    process = start_reference_http_server(port, json_response=json_response)
    try:
        proxy = RecordingProxy(server_url=real_url, cassette_path=str(path))
        with in_process_server(proxy.serve) as url:
            run_http_session(url, _FIRST)
        collecting = HttpReplayServer(
            Cassette.load(path), fallthrough_url=real_url, cassette_path=str(path)
        )
        with in_process_server(collecting.serve) as url:
            run_http_session(url, _SECOND)
    finally:
        process.terminate()
        process.wait(timeout=10)


def _replay(path: Path, messages: list[dict]) -> SessionResult:
    if Cassette.load(path).transport == "stdio":
        return run_session([*_CLI, "serve", str(path)], messages)
    with in_process_server(HttpReplayServer(Cassette.load(path)).serve) as url:
        return run_http_session(url, messages)


@pytest.mark.parametrize(
    "collect",
    [
        pytest.param(_collect_stdio, id="stdio"),
        pytest.param(lambda p: _collect_http(p, json_response=False), id="http-sse"),
        pytest.param(lambda p: _collect_http(p, json_response=True), id="http-json"),
    ],
)
def test_each_collected_session_gets_its_own_answers(
    collect: Callable[[Path], None], tmp_path: Path
) -> None:
    path = tmp_path / "two.mcp.json"
    collect(path)

    first = _replay(path, _FIRST)
    assert "tools" in first.response_for(2)["result"]
    assert first.response_for(3)["result"]["content"][0]["text"] == "first"
    second = _replay(path, _SECOND)
    assert second.response_for(2)["result"]["content"][0]["text"] == "second"


def test_tool_list_survives_collecting_for_every_reader(tmp_path: Path) -> None:
    path = tmp_path / "two.mcp.json"
    server = ["--", *reference_server_cmd()]
    run_session([*_CLI, "record", "--cassette", str(path), *server], _FIRST)
    single = tmp_path / "one.mcp.json"
    single.write_bytes(path.read_bytes())
    run_session([*_CLI, "serve", str(path), "--new-episodes", *server], _SECOND)

    # lint reads the tool descriptions through this function
    assert len(extract_surfaces(Cassette.load(path))[0]) == 1

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([*_CLI, *args], capture_output=True, text=True)

    assert run("diff", "--tools-only", str(single), str(path)).returncode == 0
    assert run("check", str(path), *server).returncode == 0
    assert "echo" in run("inspect", "--tools", str(path)).stdout
