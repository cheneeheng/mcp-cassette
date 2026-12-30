"""A matcher file: loading it, asking it, and what replay makes of its answer."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from textwrap import dedent
from typing import Any

import anyio
import pytest

from mcp_cassette import MatchConfig, MatcherError, exact
from mcp_cassette.cassette import Cassette, Fault, FaultOverlay, Message, PaceConfig
from mcp_cassette.cli import main
from mcp_cassette.matchers import answers_text, load_matcher
from mcp_cassette.matching import Exchange, Matcher
from mcp_cassette.record.recorder import SessionRecorder
from mcp_cassette.redaction import build_redactor, replay_transform
from mcp_cassette.replay.server import ReplayServer

MATCHERS = Path(__file__).parents[1] / "matchers"


def cassette(*calls: tuple[str, dict[str, Any], Any]) -> Cassette:
    """A recording of tool calls, each with its ``result`` (``None``: no answer)."""
    messages: list[Message] = []

    def add(sender: str, kind: str, number: int, payload: dict[str, Any]) -> None:
        messages.append(
            Message(
                seq=len(messages),
                t_offset_ms=0,
                sender=sender,  # type: ignore[arg-type]
                kind=kind,  # type: ignore[arg-type]
                method=payload.get("method"),
                msg_id=number,
                payload={"jsonrpc": "2.0", "id": number, **payload},
            )
        )

    add("client", "request", 0, {"method": "initialize", "params": {}})
    add("server", "response", 0, {"result": {}})
    for number, (tool, arguments, result) in enumerate(calls, 1):
        params = {"name": tool, "arguments": arguments}
        add("client", "request", number, {"method": "tools/call", "params": params})
        if result is not None:
            add("server", "response", number, {"result": result})
    return Cassette(recorded_at=datetime(2026, 12, 27, tzinfo=UTC), messages=messages)


def ask(matcher: Matcher, tool: str, arguments: Any = None, **more: Any) -> Any:
    params = {"name": tool, "arguments": arguments or {}, **more}
    return matcher.find({"id": 99, "method": "tools/call", "params": params})


def result_of(exchange: Exchange | None) -> Any:
    assert exchange is not None and exchange.response is not None
    return exchange.response.payload["result"]  # type: ignore[index]


@pytest.fixture
def write(tmp_path: Path) -> Any:
    def write(code: str, name: str = "mine.py") -> Path:
        path = tmp_path / name
        path.write_text(dedent(code), encoding="utf-8")
        return path

    return write


# --- the default, and the three matchers that stand for the old settings ------------


def test_the_same_request_twice_gets_its_answers_in_recorded_order() -> None:
    matcher = Matcher(cassette(("now", {}, {"n": 1}), ("now", {}, {"n": 2})))
    assert result_of(ask(matcher, "now")) == {"n": 1}
    assert result_of(ask(matcher, "now")) == {"n": 2}
    assert ask(matcher, "now") is None


def test_different_requests_may_come_in_any_order() -> None:
    matcher = Matcher(cassette(("a", {}, {"n": 1}), ("b", {}, {"n": 2})))
    assert result_of(ask(matcher, "b")) == {"n": 2}
    assert result_of(ask(matcher, "a")) == {"n": 1}


@pytest.mark.parametrize("values", [(1, True), (1, 1.0), (0, False)])
def test_values_that_python_holds_for_equal_are_kept_apart(values: Any) -> None:
    recorded, asked = values
    matcher = Matcher(cassette(("a", {"x": recorded}, {})))
    assert ask(matcher, "a", {"x": asked}) is None


def test_one_argument_is_left_out_for_the_one_tool_that_has_it() -> None:
    recording = cassette(
        ("create_ticket", {"title": "a", "id": 1}, {"n": 1}),
        ("other", {"id": 1}, {"n": 2}),
    )
    matcher = Matcher(recording, MatchConfig(matcher=MATCHERS / "ignore_id.py"))
    assert ask(matcher, "other", {"id": 7}) is None
    assert ask(matcher, "create_ticket", {"title": "b", "id": 7}) is None
    assert result_of(ask(matcher, "create_ticket", {"title": "a", "id": 7})) == {"n": 1}
    assert ask(matcher, "create_ticket", {"title": "a", "id": 8}) is None  # used up


# --- a file that cannot be used ------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        ("def match(:", "SyntaxError"),
        ("raise RuntimeError('no data')", "RuntimeError: no data"),
        ("import sys; sys.exit('bye')", "SystemExit: bye"),
        ("UNDERSTANDS = {}", "no function match"),
        ("match = 3", "no function match"),
        ("UNDERSTANDS = ['a']\ndef match(a, b): ...", "UNDERSTANDS"),
        ("UNDERSTANDS = {1: {'x'}}\ndef match(a, b): ...", "UNDERSTANDS"),
        ("UNDERSTANDS = {'a': 'paths'}\ndef match(a, b): ...", "UNDERSTANDS"),
        ("UNDERSTANDS = {'a': {1}}\ndef match(a, b): ...", "UNDERSTANDS"),
    ],
)
def test_a_file_that_cannot_be_used_is_refused_with_the_reason(
    code: str, reason: str, write: Any
) -> None:
    path = write(code)
    with pytest.raises(MatcherError, match="mine.py") as caught:
        load_matcher(path)
    assert reason in str(caught.value)


def test_a_missing_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(MatcherError, match="nowhere.py"):
        load_matcher(tmp_path / "nowhere.py")


def test_serve_refuses_a_broken_file_before_it_answers(
    write: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    recording = tmp_path / "c.mcp.json"
    cassette().save(recording)
    path = write("raise RuntimeError('no data')")
    assert main(["serve", str(recording), "--matcher", str(path)]) == 2
    assert "RuntimeError: no data" in capsys.readouterr().err


def test_loading_supports_dataclasses_and_leaves_no_cache_folder(write: Any) -> None:
    path = write(
        """
        from __future__ import annotations
        from dataclasses import dataclass

        @dataclass
        class Ticket:
            number: int

        def match(request, recorded):
            return str(Ticket(4))
        """
    )
    matcher = Matcher(cassette(), MatchConfig(matcher=path))
    assert ask(matcher, "a") is None
    assert "Ticket(number=4)" in matcher.misses[0]
    assert [p.name for p in path.parent.iterdir()] == ["mine.py"]


# --- UNDERSTANDS ---------------------------------------------------------------------

FIRST = "\ndef match(request, recorded):\n    return recorded[0]\n"


def test_an_argument_that_is_not_listed_is_a_miss_that_names_it(write: Any) -> None:
    path = write("UNDERSTANDS = {'find': {'text'}}" + FIRST)
    matcher = Matcher(cassette(("find", {"text": "a"}, {})), MatchConfig(matcher=path))
    assert ask(matcher, "find", {"text": "b", "limit": 3}) is None
    assert (
        "mine.py answered find, but UNDERSTANDS does not list its argument limit"
        in matcher.misses[0]
    )
    assert ask(matcher, "find", {"text": "b"}) is not None


def test_a_tool_that_is_not_listed_is_a_miss(write: Any) -> None:
    matcher = Matcher(
        cassette(("find", {"text": "a"}, {})), MatchConfig(matcher=write(FIRST))
    )
    assert ask(matcher, "find", {"text": "b"}) is None
    assert (
        "mine.py answered find, but UNDERSTANDS does not list it" in (matcher.misses[0])
    )
    assert ask(matcher, "find", {"text": "a"}) is not None  # exact needs no entry


@pytest.mark.parametrize("more", [{"task": {}}, {"arguments": ["b"]}])
def test_a_field_beside_name_and_arguments_counts_as_not_listed(
    write: Any, more: dict[str, Any]
) -> None:
    path = write("UNDERSTANDS = {'find': {'text'}}" + FIRST)
    matcher = Matcher(cassette(("find", {"text": "a"}, {})), MatchConfig(matcher=path))
    request = {"name": "find", "arguments": {"text": "b"}, **more}
    assert matcher.find({"method": "tools/call", "params": request}) is None
    assert f"does not list its argument {next(iter(more))}" in matcher.misses[0]


def test_a_recorded_call_with_an_argument_not_listed_has_no_result(write: Any) -> None:
    path = write(
        """
        UNDERSTANDS = {"read": {"path"}}

        def match(request, recorded):
            if request.tool == "show":
                return repr([call.result for call in recorded])
            return recorded[0]
        """
    )
    recording = cassette(
        ("read", {"path": "a", "head": 1}, {"text": "cut"}),
        ("read", {"path": "a"}, {"text": "whole"}),
        ("read", {"path": "b"}, {"isError": True}),
        ("read", {"path": "c"}, None),
    )
    matcher = Matcher(recording, MatchConfig(matcher=path))
    ask(matcher, "show")
    assert "[None, {'text': 'whole'}, None, None]" in matcher.misses[0]
    # and it cannot be the answer to another request either
    assert ask(matcher, "read", {"path": "a"}) is None
    assert "recorded message 2" in matcher.misses[1]
    assert "does not list its argument head" in matcher.misses[1]


def test_a_request_that_is_no_tool_call_is_listed_by_its_method(write: Any) -> None:
    path = write("UNDERSTANDS = {'resources/read': {'uri'}}" + FIRST)
    recorder = SessionRecorder()
    for uri, number in (("a://1", 1), ("a://2", 2)):
        request = {"id": number, "method": "resources/read", "params": {"uri": uri}}
        recorder.on_message("client", json.dumps(request))
        recorder.on_message("server", json.dumps({"id": number, "result": {"n": 1}}))
    matcher = Matcher(recorder.build(), MatchConfig(matcher=path))
    asked = {"method": "resources/read", "params": {"uri": "a://3"}}
    assert result_of(matcher.find(asked)) == {"n": 1}
    asked["params"] = {"uri": "a://3", "part": 2}
    assert matcher.find(asked) is None
    assert matcher.find({"method": "resources/read", "params": ["a://3"]}) is None


# --- a matcher that misbehaves -------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("raise KeyError('ticket')", "mine.py raised KeyError: 'ticket'"),
        ("import sys; sys.exit(4)", "mine.py raised SystemExit: 4"),
        ("return 7", "mine.py returned an int"),
        ("return request", "mine.py returned a MatchRequest"),
        (
            "import dataclasses; return dataclasses.replace(recorded[0])",
            "mine.py returned a RecordedCall that is not one of the recorded calls",
        ),
    ],
)
def test_an_error_in_the_matcher_is_a_miss_with_the_reason(
    body: str, reason: str, write: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write(f"def match(request, recorded):\n    {body}\n")
    matcher = Matcher(cassette(("a", {}, {})), MatchConfig(matcher=path))
    assert ask(matcher, "a") is None
    assert reason in matcher.misses[0]
    assert ("Traceback" in capsys.readouterr().err) == ("raised" in reason)


def test_a_text_is_the_reason_of_the_miss(write: Any) -> None:
    path = write("def match(request, recorded):\n    return 'ticket-90 is new'\n")
    matcher = Matcher(cassette(), MatchConfig(matcher=path))
    assert ask(matcher, "a") is None
    assert matcher.misses == ['tools/call params={"arguments":{},"name":"a"}: '
                              "ticket-90 is new"]  # fmt: skip


def test_a_matcher_cannot_change_the_recording(write: Any) -> None:
    path = write(
        """
        UNDERSTANDS = {"a": {"x"}}

        def match(request, recorded):
            request.params["arguments"].clear()
            for call in recorded:
                call.result.clear()
                call.params["arguments"]["x"] = 5
            return recorded[0]
        """
    )
    matcher = Matcher(cassette(("a", {"x": 1}, {"n": 1})), MatchConfig(matcher=path))
    for _ in range(2):
        assert result_of(ask(matcher, "a", {"x": 1})) == {"n": 1}


# --- built answers -------------------------------------------------------------------

BUILD = """
UNDERSTANDS = {"a": {"x", "api_token"}}

def match(request, recorded):
    return {"built": request.arguments.get("x")}
"""


def test_a_dict_is_the_answer_and_uses_no_recorded_call_up(write: Any) -> None:
    matcher = Matcher(cassette(("a", {"x": 1}, {})), MatchConfig(matcher=write(BUILD)))
    exchange = ask(matcher, "a", {"x": 2})
    assert result_of(exchange) == {"built": 2}
    assert exchange.notifications == []
    assert [call.used for call in matcher.recorded_calls()] == [False]
    assert matcher.misses == []


def test_a_built_answer_needs_the_request_to_be_covered(write: Any) -> None:
    matcher = Matcher(cassette(), MatchConfig(matcher=write(BUILD)))
    assert ask(matcher, "a", {"x": 2, "limit": 3}) is None
    assert "does not list its argument limit" in matcher.misses[0]
    assert matcher.matcher_answers == []


@pytest.mark.parametrize("value", ["{1}", "float('nan')", "print"])
def test_a_dict_that_is_not_json_is_a_miss(value: str, write: Any) -> None:
    path = write(
        f"""
        UNDERSTANDS = {{"a": set()}}

        def match(request, recorded):
            return {{"x": {value}}}
        """
    )
    matcher = Matcher(cassette(), MatchConfig(matcher=path))
    assert ask(matcher, "a") is None
    assert "mine.py returned a dict that is not JSON: " in matcher.misses[0]


def test_while_collecting_a_built_answer_is_a_miss(write: Any) -> None:
    matcher = Matcher(cassette(), MatchConfig(matcher=write(BUILD)))
    request = {"method": "tools/call", "params": {"name": "a", "arguments": {"x": 2}}}
    assert matcher.find(request, build=False) is None
    assert matcher.matcher_answers == []


def served(server: ReplayServer, arguments: dict[str, Any]) -> list[dict[str, Any]]:
    """What the server writes for one call of tool ``a``."""
    lines: list[dict[str, Any]] = []

    class Out:
        async def send(self, data: bytes) -> None:
            lines.append(json.loads(data))

    params = {"name": "a", "arguments": arguments}
    request = {"id": 9, "method": "tools/call", "params": params}
    anyio.run(server._handle_line, json.dumps(request).encode(), Out())
    return lines


def test_a_built_answer_starts_no_server_request_and_waits_for_none(
    write: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    recording = cassette(("a", {"x": 1}, {"n": 1}))
    sampling = {"jsonrpc": "2.0", "id": "s", "method": "sampling/createMessage"}
    call, answer = recording.messages[2:]
    asked = Message(
        seq=3, t_offset_ms=9000, sender="server", kind="request",
        method="sampling/createMessage", msg_id="s", payload=sampling,
    )  # fmt: skip
    replied = Message(
        seq=4, t_offset_ms=18000, sender="client", kind="response",
        msg_id="s", payload={"jsonrpc": "2.0", "id": "s", "result": {}},
    )  # fmt: skip
    late = answer.model_copy(update={"seq": 5, "t_offset_ms": 27000})
    recording.messages[2:] = [call, asked, replied, late]
    server = ReplayServer(
        recording,
        MatchConfig(matcher=write(BUILD)),
        pace=PaceConfig(mode="recorded"),
    )

    async def no_sleep(seconds: float) -> None:
        raise AssertionError(f"slept {seconds} s for a built answer")

    monkeypatch.setattr("mcp_cassette.replay.pacing.anyio.sleep", no_sleep)
    assert served(server, {"x": 2}) == [
        {"jsonrpc": "2.0", "id": 9, "result": {"built": 2}}
    ]


def test_a_fault_hits_a_built_answer_too(write: Any) -> None:
    server = ReplayServer(
        cassette(),
        MatchConfig(matcher=write(BUILD)),
        FaultOverlay(faults=[Fault.error("tools/call", message="down")]),
    )
    [line] = served(server, {"x": 2})
    assert line["error"]["message"] == "down"


def test_the_line_of_a_built_answer_hides_a_secret(write: Any, tmp_path: Path) -> None:
    report = tmp_path / "report.json"
    server = ReplayServer(
        cassette(), MatchConfig(matcher=write(BUILD)), report_path=str(report)
    )
    served(server, {"x": 2, "api_token": "live-1"})
    server._write_report()
    assert "live-1" not in report.read_text("utf-8")
    assert json.loads(report.read_text("utf-8"))["matcher_answers"] == [
        'a {"api_token":"REDACTED","x":2} (built)'
    ]


def test_the_line_of_a_recorded_answer_shows_the_recorded_arguments(
    write: Any,
) -> None:
    path = write("UNDERSTANDS = {'a': {'pin'}}" + FIRST)
    recording = cassette(("a", {"pin": "REDACTED"}, {"n": 1}))  # by --redact "pin"
    matcher = Matcher(recording, MatchConfig(matcher=path))
    assert result_of(ask(matcher, "a", {"pin": "1234"})) == {"n": 1}
    assert matcher.matcher_answers == ['a {"pin":"REDACTED"} (recorded message 2)']


def test_the_first_miss_carries_the_reason_into_the_comparison(write: Any) -> None:
    path = write("def match(request, recorded):\n    return 'ticket-90 is new'\n")
    matcher = Matcher(cassette(("a", {}, {})), MatchConfig(matcher=path))
    request = {"method": "tools/call", "params": {"name": "a", "arguments": {}}}
    assert matcher.find(request) is None
    divergence = matcher.divergence(request, step=2)
    assert divergence.note == "ticket-90 is new"
    assert divergence.render().endswith("\nticket-90 is new")


def test_several_answers_are_listed_one_per_line() -> None:
    assert answers_text("tests/files.py", ["a {} (built)"]) == (
        "1 answer by files.py: a {} (built)"
    )
    assert answers_text("files.py", ["a {} (built)", "b {} (built)"]) == (
        "2 answers by files.py:\n  - a {} (built)\n  - b {} (built)"
    )


# --- redaction -----------------------------------------------------------------------


def test_redacted_arguments_compare_as_the_contract_says() -> None:
    """A pack rule is applied to the request again, a key rule is not."""
    recorder = SessionRecorder(redactor=build_redactor())
    for number, arguments in enumerate(
        [{"mail": "eva@example.com"}, {"api_token": "live-1"}], 1
    ):
        params = {"name": "a", "arguments": arguments}
        request = {"id": number, "method": "tools/call", "params": params}
        recorder.on_message("client", json.dumps(request))
        recorder.on_message("server", json.dumps({"id": number, "result": {}}))
    recording = recorder.build()
    assert "eva@example.com" not in recording.model_dump_json()
    transform = replay_transform(recording.redaction, [])
    assert transform is not None

    def found(arguments: dict[str, Any]) -> bool:
        params = {"name": "a", "arguments": arguments}
        asked = transform({"method": "tools/call", "params": params})
        return Matcher(recording).find(asked) is not None

    assert found({"mail": "eva@example.com"})
    assert not found({"api_token": "live-1"})


# --- printing over stdio, where stdout is the line to the agent ----------------------


def test_what_a_matcher_prints_does_not_reach_the_agent(
    write: Any, tmp_path: Path
) -> None:
    path = write(
        """
        from mcp_cassette import exact

        print("loading")

        def match(request, recorded):
            print("answering")
            return exact(request, recorded)
        """
    )
    recording = tmp_path / "c.mcp.json"
    cassette(("a", {}, {"n": 1})).save(recording)
    request = {
        "id": 5,
        "method": "tools/call",
        "params": {"name": "a", "arguments": {}},
    }
    done = subprocess.run(
        [sys.executable, "-m", "mcp_cassette", "serve", str(recording)]
        + ["--matcher", str(path)],
        input=json.dumps(request) + "\n",
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"jsonrpc": "2.0", "id": 5, "result": {"n": 1}}
    assert "loading" in done.stderr and "answering" in done.stderr


def test_exact_is_what_a_matcher_file_can_import() -> None:
    [call] = Matcher(cassette(("a", {}, {}))).recorded_calls()
    assert exact(call, [call]) is call
    assert exact(call, []) is None
