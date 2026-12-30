"""``check-matcher``: hide each recorded call and let the matcher answer it."""

from __future__ import annotations

from pathlib import Path
from textwrap import dedent
from typing import Any

import pytest
from test_matchers import cassette

from mcp_cassette.cli import main

ADD = [
    ("add", {"a": 2, "b": 3}, {"sum": 5}),
    ("add", {"a": 3, "b": 2}, {"sum": 5, "_meta": {"took": 7}}),
]
SWAP = """
UNDERSTANDS = {"add": {"a", "b"}}

def match(request, recorded):
    asked = request.arguments
    for call in recorded:
        if call.tool == "add" and call.arguments == {"a": asked["b"], "b": asked["a"]}:
            return SUM
    return f"{asked['a']} and {asked['b']} were never recorded"
"""
RIGHT = SWAP.replace("SUM", "call")
WRONG = SWAP.replace("SUM", "{'sum': call.result['sum'] + 1}")


@pytest.fixture
def run(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Any:
    def run(code: str, *calls: Any) -> tuple[int, str, str]:
        matcher = tmp_path / "mine.py"
        matcher.write_text(dedent(code), encoding="utf-8")
        recording = tmp_path / "c.mcp.json"
        cassette(*calls).save(recording)
        code_ = main(["check-matcher", str(recording), "--matcher", str(matcher)])
        printed = capsys.readouterr()
        return code_, printed.out, printed.err

    return run


def test_a_right_matcher_gives_the_recorded_answers(run: Any) -> None:
    code, out, _ = run(RIGHT, *ADD)
    assert code == 0
    assert out.splitlines() == [
        'same       message 2  add {"a":2,"b":3}',
        'same       message 4  add {"a":3,"b":2}',
        "2 tool calls, 2 covered: 2 same, 0 differ, 0 no answer, 0 failed",
    ]


def test_a_wrong_matcher_exits_5_and_shows_the_difference(run: Any) -> None:
    code, out, _ = run(WRONG, *ADD)
    assert code == 5
    assert 'differs    message 2  add {"a":2,"b":3}' in out
    assert '    -  "sum": 5' in out and '    +  "sum": 6' in out
    assert "0 same, 2 differ" in out


def test_a_text_is_compared_line_by_line(run: Any) -> None:
    code, out, _ = run(
        """
        UNDERSTANDS = {"read": {"path"}}

        def match(request, recorded):
            return {"text": "one\\ntwo\\nTHREE"}
        """,
        ("read", {"path": "a"}, {"text": "one\ntwo\nthree"}),
    )
    assert code == 5
    assert '    -three"' in out and '    +THREE"' in out


def test_another_order_differs(run: Any) -> None:
    code, _, _ = run(
        """
        UNDERSTANDS = {"list": set()}

        def match(request, recorded):
            return {"names": ["b", "a"]}
        """,
        ("list", {}, {"names": ["a", "b"]}),
    )
    assert code == 5


def test_no_answer_shows_the_reason_and_asks_for_more_runs(run: Any) -> None:
    code, out, _ = run(RIGHT, ADD[0])
    assert code == 0
    assert "no answer  message 2" in out
    assert "    2 and 3 were never recorded" in out
    assert "Nothing could be compared" in out and "new_episodes" in out


def test_the_same_call_recorded_twice_is_hidden_twice(run: Any) -> None:
    code, out, _ = run(
        """
        from mcp_cassette import exact

        UNDERSTANDS = {"add": {"a", "b"}}

        def match(request, recorded):
            assert not any(call.used for call in recorded)
            return exact(request, recorded) or "hidden"
        """,
        ADD[0],
        ADD[0],
    )
    assert code == 0
    assert "2 covered: 0 same, 0 differ, 2 no answer, 0 failed" in out


@pytest.mark.parametrize(
    "body", ["return 7", "raise KeyError('x')", "return {'x': {1}}"]
)
def test_a_failed_matcher_exits_2(body: str, run: Any) -> None:
    code, out, _ = run(
        "UNDERSTANDS = {'add': {'a', 'b'}}\n"
        f"def match(request, recorded):\n    {body}\n",
        ADD[0],
    )
    assert code == 2
    assert "failed     message 2" in out
    assert "    mine.py r" in out
    assert "0 no answer, 1 failed" in out


def test_calls_that_cannot_be_checked_are_named(run: Any) -> None:
    code, out, _ = run(
        RIGHT,
        *ADD,
        ("tree", {"path": "/"}, {}),
        ("tree", {"path": "/x"}, {}),
        ("add", {"a": 1, "b": 1, "round": True}, {"sum": 2}),
        ("add", {"a": 1, "b": 9}, None),
    )
    assert code == 0
    assert out.splitlines()[-3:] == [
        "6 tool calls, 2 covered: 2 same, 0 differ, 0 no answer, 0 failed",
        "3 not covered: add (its argument round), tree",
        "1 without a recorded result: add",
    ]


def test_a_method_that_is_no_tool_call_is_not_checked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    matcher = tmp_path / "mine.py"
    matcher.write_text(
        "UNDERSTANDS = {'resources/read': {'uri'}}\n"
        "def match(request, recorded):\n    raise AssertionError\n",
        encoding="utf-8",
    )
    recording = cassette(("add", {}, {}))
    request = recording.messages[2]
    assert isinstance(request.payload, dict)
    request.method = request.payload["method"] = "resources/read"
    request.payload["params"] = {"uri": "file:///a"}
    path = tmp_path / "c.mcp.json"
    recording.save(path)
    assert main(["check-matcher", str(path), "--matcher", str(matcher)]) == 0
    assert "0 tool calls, 0 covered" in capsys.readouterr().out


def test_an_answer_that_was_recorded_as_an_error_differs(run: Any) -> None:
    code, out, _ = run(
        RIGHT, ("add", {"a": 2, "b": 3}, {"sum": 5}), ("add", {"a": 3, "b": 2}, None)
    )
    assert code == 5
    assert "    +null" in out


def test_what_the_matcher_prints_goes_to_stderr(run: Any) -> None:
    code, out, err = run("print('loading')\n" + RIGHT, *ADD)
    assert code == 0
    assert "loading" in err and "loading" not in out


@pytest.mark.parametrize("missing", ["cassette", "matcher"])
def test_a_file_that_cannot_be_used_exits_2(
    missing: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    recording, matcher = tmp_path / "c.mcp.json", tmp_path / "mine.py"
    if missing == "matcher":
        cassette().save(recording)
    else:
        matcher.write_text(RIGHT, encoding="utf-8")
    assert main(["check-matcher", str(recording), "--matcher", str(matcher)]) == 2
    assert "mcp-cassette check-matcher: " in capsys.readouterr().err
