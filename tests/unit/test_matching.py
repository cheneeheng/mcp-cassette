"""Matcher unit tests: recorded order, exchange building, divergence."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp_cassette.cassette import Cassette, MatchConfig, Message
from mcp_cassette.matching import Matcher

MATCHERS = Path(__file__).parents[1] / "matchers"
STRICT = MatchConfig(matcher=MATCHERS / "strict.py")
ANY_TIME = MatchConfig(matcher=MATCHERS / "any_time.py")


def _msg(
    seq: int,
    sender: str,
    kind: str,
    *,
    method: str | None = None,
    msg_id: int | None = None,
    payload: dict[str, Any] | str | None = None,
) -> Message:
    if payload is None:
        payload = {"jsonrpc": "2.0"}
        if method is not None:
            payload["method"] = method
        if msg_id is not None:
            payload["id"] = msg_id
    return Message(
        seq=seq,
        t_offset_ms=seq,
        sender=sender,  # type: ignore[arg-type] — test helper takes plain str
        kind=kind,  # type: ignore[arg-type] — test helper takes plain str
        method=method,
        msg_id=msg_id,
        payload=payload,
    )


def _request(seq: int, msg_id: int, method: str, params: dict[str, Any]) -> Message:
    return _msg(
        seq,
        "client",
        "request",
        method=method,
        msg_id=msg_id,
        payload={"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params},
    )


def _response(seq: int, msg_id: int, result: Any) -> Message:
    return _msg(
        seq,
        "server",
        "response",
        msg_id=msg_id,
        payload={"jsonrpc": "2.0", "id": msg_id, "result": result},
    )


def _notification(seq: int, method: str) -> Message:
    return _msg(seq, "server", "notification", method=method)


def _cassette(messages: list[Message]) -> Cassette:
    return Cassette(recorded_at=datetime(2026, 7, 5, tzinfo=UTC), messages=messages)


def _req_obj(method: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": 999, "method": method, "params": params}


TWO_CALLS = [
    _request(0, 1, "tools/call", {"name": "counter"}),
    _response(1, 1, {"n": 1}),
    _request(2, 2, "tools/call", {"name": "counter"}),
    _response(3, 2, {"n": 2}),
]


def test_any_time_always_returns_first_match_without_using_it_up() -> None:
    matcher = Matcher(_cassette(TWO_CALLS), ANY_TIME)
    first = matcher.find(_req_obj("tools/call", {"name": "counter"}))
    again = matcher.find(_req_obj("tools/call", {"name": "counter"}))
    assert first is not None and again is not None
    assert first is again  # the same exchange every time
    assert first.response is not None
    assert first.response.payload["result"] == {"n": 1}  # type: ignore[index]


def test_any_time_miss_returns_none() -> None:
    matcher = Matcher(_cassette(TWO_CALLS), ANY_TIME)
    assert matcher.find(_req_obj("tools/other", {})) is None
    assert matcher.misses == ["tools/other params={}"]


def test_strict_uses_calls_up_in_recorded_order() -> None:
    matcher = Matcher(_cassette(TWO_CALLS), STRICT)
    first = matcher.find(_req_obj("tools/call", {"name": "counter"}))
    second = matcher.find(_req_obj("tools/call", {"name": "counter"}))
    assert first is not None and second is not None
    assert first is not second
    assert second.response is not None
    assert second.response.payload["result"] == {"n": 2}  # type: ignore[index]


def test_strict_next_in_line_mismatch_is_unmatched() -> None:
    matcher = Matcher(_cassette(TWO_CALLS), STRICT)
    # next-in-line is the counter call; asking for anything else is a miss
    assert matcher.find(_req_obj("tools/call", {"name": "echo"})) is None
    # the queue head is NOT used up by the miss
    assert matcher.find(_req_obj("tools/call", {"name": "counter"})) is not None


def test_strict_exhausted_queue_is_unmatched() -> None:
    matcher = Matcher(_cassette(TWO_CALLS), STRICT)
    matcher.find(_req_obj("tools/call", {"name": "counter"}))
    matcher.find(_req_obj("tools/call", {"name": "counter"}))
    assert matcher.find(_req_obj("tools/call", {"name": "counter"})) is None


# Every real recording opens with initialize, which the replay servers answer
# themselves and never pass to the matcher.
WITH_HANDSHAKE = [
    _request(0, 1, "initialize", {"protocolVersion": "2024-11-05"}),
    _response(1, 1, {}),
    *[
        m.model_copy(update={"seq": m.seq + 2, "t_offset_ms": m.seq + 2})
        for m in TWO_CALLS
    ],
]


def test_strict_matches_the_first_call_after_a_recorded_handshake() -> None:
    matcher = Matcher(_cassette(WITH_HANDSHAKE), STRICT)
    exchange = matcher.find(_req_obj("tools/call", {"name": "counter"}))
    assert exchange is not None
    assert exchange.response is not None
    assert exchange.response.payload["result"] == {"n": 1}  # type: ignore[index]


def test_strict_still_enforces_order_after_a_recorded_handshake() -> None:
    matcher = Matcher(_cassette(WITH_HANDSHAKE), STRICT)
    assert matcher.find(_req_obj("tools/call", {"name": "echo"})) is None


def test_record_miss_appends_summary() -> None:
    matcher = Matcher(_cassette([]))
    matcher.record_miss("external miss")
    assert matcher.misses == ["external miss"]


def test_params_digest_truncated_in_miss_summary() -> None:
    matcher = Matcher(_cassette([]))
    matcher.find(_req_obj("tools/call", {"blob": "x" * 500}))
    (summary,) = matcher.misses
    assert summary.endswith("...")
    assert len(summary) < 200


def test_leading_notifications_collected_before_first_request() -> None:
    matcher = Matcher(
        _cassette(
            [
                _notification(0, "notifications/ready"),
                _request(1, 1, "tools/call", {"name": "echo"}),
                _response(2, 1, {}),
            ]
        )
    )
    assert [n.method for n in matcher.leading_notifications] == ["notifications/ready"]


def test_mid_stream_notifications_anchor_to_previous_exchange() -> None:
    matcher = Matcher(
        _cassette(
            [
                _request(0, 1, "tools/call", {"name": "a"}),
                _response(1, 1, {}),
                _notification(2, "notifications/progress"),
                _request(3, 2, "tools/call", {"name": "b"}),
                _response(4, 2, {}),
            ]
        )
    )
    first = matcher.find(_req_obj("tools/call", {"name": "a"}))
    second = matcher.find(_req_obj("tools/call", {"name": "b"}))
    assert first is not None and second is not None
    assert [n.method for n in first.notifications] == ["notifications/progress"]
    assert second.notifications == []


def test_request_with_raw_string_payload_gets_empty_key() -> None:
    raw_request = _msg(0, "client", "request", msg_id=1, payload="not json")
    matcher = Matcher(_cassette([raw_request]))
    # a request whose key is that of an empty object matches it
    assert matcher.find({}) is not None


class TestTraceMetadata:
    """``params._meta`` never decides a match: tracers put a fresh id there per call."""

    RECORDED = {
        "name": "echo",
        "arguments": {"text": "hi"},
        "_meta": {"traceparent": "00-aaaa-01"},
    }

    def _matcher(self) -> Matcher:
        return Matcher(
            _cassette(
                [_request(0, 1, "tools/call", self.RECORDED), _response(1, 1, {})]
            )
        )

    def test_calls_differing_only_in_meta_match(self) -> None:
        incoming = {**self.RECORDED, "_meta": {"traceparent": "00-bbbb-01"}}
        assert self._matcher().find(_req_obj("tools/call", incoming)) is not None

    def test_a_matcher_file_never_sees_meta(self) -> None:
        (call,) = self._matcher().recorded_calls()
        assert call.params == {"name": "echo", "arguments": {"text": "hi"}}

    def test_other_params_still_decide(self) -> None:
        incoming = {**self.RECORDED, "arguments": {"text": "bye"}}
        assert self._matcher().find(_req_obj("tools/call", incoming)) is None


def _call(text: str, trace: str) -> dict[str, Any]:
    return {
        "name": "echo",
        "arguments": {"text": text},
        "_meta": {"traceparent": trace},
    }


class TestDivergence:
    """The recorded call a reader lines up against the one that missed."""

    def _matcher(self) -> Matcher:
        init = {"protocolVersion": "2024-11-05"}
        cassette = _cassette(
            [
                _request(0, 1, "initialize", init),
                _response(1, 1, {}),
                _request(2, 2, "tools/list", {}),
                _response(3, 2, {"tools": []}),
                _request(4, 3, "tools/call", _call("hi", "00-aaaa-01")),
                _response(5, 3, {}),
            ]
        )
        return Matcher(cassette)

    def test_points_at_the_next_recorded_call_of_the_same_method(self) -> None:
        matcher = self._matcher()
        incoming = _req_obj("tools/call", _call("bye", "00-bbbb-01"))
        assert matcher.find(incoming) is None

        divergence = matcher.divergence(incoming, step=3)

        assert divergence.reason == "no-match"
        assert divergence.recorded_call == {"name": "echo", "arguments": {"text": "hi"}}
        assert divergence.new_call == {"name": "echo", "arguments": {"text": "bye"}}
        block = divergence.render()
        assert block.startswith("step 3: tools/call")
        assert '-    "text": "hi"' in block
        assert '+    "text": "bye"' in block
        assert "traceparent" not in block  # ignored by matching, so not shown

    def test_falls_back_to_the_next_recorded_call_of_any_method(self) -> None:
        matcher = self._matcher()
        incoming = _req_obj("resources/read", {"uri": "ref://x"})

        divergence = matcher.divergence(incoming, step=2)

        # initialize bypasses the matcher, so it is never the expected call
        assert divergence.method == "resources/read"
        assert divergence.recorded_call == {}

    def test_recording_used_up(self) -> None:
        matcher = self._matcher()
        assert matcher.find(_req_obj("tools/list", {})) is not None
        assert matcher.find(_req_obj("tools/call", _call("hi", "x"))) is not None
        incoming = _req_obj("tools/call", _call("again", "y"))
        assert matcher.find(incoming) is None

        divergence = matcher.divergence(incoming, step=4)

        assert divergence.recorded_call is None
        assert "the recording has no calls left" in divergence.render()

    def test_no_response_names_the_matched_call(self) -> None:
        matcher = self._matcher()
        incoming = _req_obj("tools/call", _call("hi", "z"))
        exchange = matcher.find(incoming)
        assert exchange is not None

        divergence = matcher.divergence(incoming, step=3, matched=exchange)

        assert divergence.reason == "no-response"
        assert "has no recorded response" in divergence.render()
