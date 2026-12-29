"""The request numbers of a session collected into an existing recording."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from mcp_cassette.cassette import Cassette
from mcp_cassette.cli import main
from mcp_cassette.matching import Matcher
from mcp_cassette.record.recorder import SessionRecorder
from mcp_cassette.replay.new_episodes import NewEpisodesProxy
from mcp_cassette.replay.server_requests import ServerRequestTracker


def _call(number: Any, name: str) -> dict[str, Any]:
    return {"id": number, "method": "tools/call", "params": {"name": name}}


def _answer(number: Any, text: str) -> dict[str, Any]:
    return {"id": number, "result": {"text": text}}


def _collect(
    path: Path,
    first: list[tuple[str, dict[str, Any]]],
    second: list[tuple[str, dict[str, Any]]],
) -> Cassette:
    recorder = SessionRecorder()
    for sender, message in first:
        recorder.on_message(sender, json.dumps(message))  # type: ignore[arg-type]
    proxy = NewEpisodesProxy(recorder.build(), str(path), ["unused"])
    for sender, message in second:
        proxy._recorder.on_message(sender, json.dumps(message))  # type: ignore[arg-type]
    proxy._finalize()
    return Cassette.load(path)


def _replayed(cassette: Cassette, name: str) -> Any:
    exchange = Matcher(cassette).find(_call(99, name))
    assert exchange is not None
    return exchange.response and exchange.response.payload["result"]["text"]  # type: ignore[index]


def test_collected_call_without_an_answer_has_none(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "c.mcp.json"
    cassette = _collect(
        path,
        [("client", _call(2, "a")), ("server", _answer(2, "answer to a"))],
        [("client", _call(2, "b"))],
    )
    assert _replayed(cassette, "a") == "answer to a"
    assert _replayed(cassette, "b") is None
    assert main(["inspect", str(path)]) == 0
    assert "unanswered requests: 1" in capsys.readouterr().out


def test_text_numbers_are_kept_apart(tmp_path: Path) -> None:
    cassette = _collect(
        tmp_path / "c.mcp.json",
        [("client", _call("req-1", "a")), ("server", _answer("req-1", "answer to a"))],
        [("client", _call("req-1", "b")), ("server", _answer("req-1", "answer to b"))],
    )
    assert _replayed(cassette, "a") == "answer to a"
    assert _replayed(cassette, "b") == "answer to b"


def test_server_requests_of_both_sessions_are_kept_apart(tmp_path: Path) -> None:
    def session(name: str) -> list[tuple[str, dict[str, Any]]]:
        return [
            ("client", _call(0, name)),
            ("server", {"id": 0, "method": "sampling/createMessage"}),
            ("client", {"id": 0, "result": {}}),
            (
                "server",
                {"method": "notifications/cancelled", "params": {"requestId": 0}},
            ),
            ("server", _answer(0, f"answer to {name}")),
        ]

    cassette = _collect(tmp_path / "c.mcp.json", session("a"), session("b"))
    assert _replayed(cassette, "a") == "answer to a"
    assert _replayed(cassette, "b") == "answer to b"
    states = [ServerRequestTracker(cassette).state_for_seq(seq) for seq in (1, 6)]
    assert [(s.trigger, s.response_seq) for s in states if s] == [
        ("during", 2),
        ("during", 7),
    ]
    asked, cancelled = cassette.messages[6], cassette.messages[8]
    assert asked.msg_id != cassette.messages[1].msg_id
    # what replay sends is the payload, so it has to carry the same number
    assert asked.payload["id"] == asked.msg_id  # type: ignore[index]
    assert cancelled.payload["params"]["requestId"] == asked.msg_id  # type: ignore[index]
