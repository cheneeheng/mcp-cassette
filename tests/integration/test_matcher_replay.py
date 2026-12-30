"""A matcher that builds an answer, against the reference server, on both transports."""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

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

from mcp_cassette.cassette import Cassette, MatchConfig
from mcp_cassette.report import read_report
from mcp_cassette.transports.http.proxy import RecordingProxy
from mcp_cassette.transports.http.server import HttpReplayServer

_CLI = [sys.executable, "-m", "mcp_cassette"]
MATCHER = Path(__file__).parents[1] / "matchers" / "add_either_way.py"
RECORDED = [*initialize_sequence(), tool_call(2, "add", {"a": 2, "b": 3})]
SWAPPED = [*initialize_sequence(), tool_call(2, "add", {"a": 3, "b": 2})]
BUILT = ['add {"a":3,"b":2} (built)']


class Stdio:
    """The four things a tester does, over stdio."""

    server = ["--", *reference_server_cmd()]

    def live(self, messages: list[dict]) -> SessionResult:
        return run_session(reference_server_cmd(), messages)

    def record(self, path: Path) -> None:
        run_session([*_CLI, "record", "--cassette", str(path), *self.server], RECORDED)

    def serve(
        self, path: Path, messages: list[dict], matcher: Path | None, collect: bool
    ) -> tuple[Any, dict, int | None]:
        report = path.with_name("report.json")
        cmd = [*_CLI, "serve", str(path), "--report", str(report)]
        cmd += ["--matcher", str(matcher)] if matcher else []
        cmd += ["--new-episodes", *self.server] if collect else []
        result = run_session(cmd, messages)
        if matcher and not collect:
            assert f"1 answer by {matcher.name}: {BUILT[0]}" in result.stderr
        return result, read_report(str(report)) or {}, result.returncode


class Http:
    """The same over Streamable HTTP, where a miss is read from the report."""

    def __init__(self, url: str) -> None:
        self.url = url

    def live(self, messages: list[dict]) -> Any:
        return run_http_session(self.url, messages)

    def record(self, path: Path) -> None:
        proxy = RecordingProxy(server_url=self.url, cassette_path=str(path))
        with in_process_server(proxy.serve) as url:
            run_http_session(url, RECORDED)

    def serve(
        self, path: Path, messages: list[dict], matcher: Path | None, collect: bool
    ) -> tuple[Any, dict, int | None]:
        report = path.with_name("report.json")
        server = HttpReplayServer(
            Cassette.load(path),
            match=MatchConfig(matcher=matcher),
            report_path=str(report),
            fallthrough_url=self.url if collect else None,
            cassette_path=str(path) if collect else None,
        )
        with in_process_server(server.serve) as url:
            result = run_http_session(url, messages)
        data = read_report(str(report)) or {}
        return result, data, 3 if data.get("misses") else 0


@pytest.fixture(params=["stdio", "http"])
def transport(request: pytest.FixtureRequest) -> Iterator[Stdio | Http]:
    if request.param == "stdio":
        yield Stdio()
        return
    port = free_port()
    process = start_reference_http_server(port, json_response=True)
    yield Http(f"http://127.0.0.1:{port}/mcp")
    process.terminate()
    process.wait(timeout=10)


def test_a_built_answer_is_the_live_answer(
    transport: Stdio | Http, tmp_path: Path
) -> None:
    path = tmp_path / "add.mcp.json"
    transport.record(path)

    _, report, code = transport.serve(path, SWAPPED, None, collect=False)
    assert code == 3
    assert report["matcher_answers"] == []

    result, report, code = transport.serve(path, SWAPPED, MATCHER, collect=False)
    assert code == 0
    assert report["matcher_answers"] == BUILT
    live = transport.live(SWAPPED).response_for(2)
    assert result.response_for(2) == live
    assert live["result"]["structuredContent"] == {"result": 5}


def test_collecting_asks_the_real_server_where_a_replay_would_build(
    transport: Stdio | Http, tmp_path: Path
) -> None:
    path = tmp_path / "add.mcp.json"
    transport.record(path)
    before = Cassette.load(path)

    result, report, _ = transport.serve(path, SWAPPED, MATCHER, collect=True)

    assert result.response_for(2)["result"]["structuredContent"] == {"result": 5}
    assert report["matcher_answers"] == []
    added = Cassette.load(path).messages[len(before.messages) :]
    asked = [m.payload["params"] for m in added if m.method == "tools/call"]  # type: ignore[index]
    assert asked == [{"name": "add", "arguments": {"a": 3, "b": 2}}]


def test_collecting_names_a_recorded_answer_that_is_not_exact(
    transport: Stdio | Http, tmp_path: Path
) -> None:
    path = tmp_path / "add.mcp.json"
    transport.record(path)
    matcher = tmp_path / "first.py"
    matcher.write_text(
        "UNDERSTANDS = {'add': {'a', 'b'}}\n"
        "def match(request, recorded):\n    return recorded[0]\n",
        encoding="utf-8",
    )
    before = Cassette.load(path)
    asked = next(m.seq for m in before.messages if m.method == "tools/call")

    _, report, _ = transport.serve(path, SWAPPED, matcher, collect=True)

    line = f"add {json.dumps({'a': 2, 'b': 3}, separators=(',', ':'))}"
    assert report["matcher_answers"] == [f"{line} (recorded message {asked})"]
