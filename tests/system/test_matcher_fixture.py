"""A matcher named in the marker: recorded, replayed, and refused when it is broken."""

from __future__ import annotations

from pathlib import Path

import pytest

TESTS = Path(__file__).parents[1]
SESSION = f"""
import sys

import pytest

sys.path.insert(0, {str(TESTS)!r})
from scripted_client import (
    initialize_sequence, reference_server_cmd, run_session, tool_call
)


def ask(mcp_cassette, *calls):
    messages = initialize_sequence()
    messages += [tool_call(n, *call) for n, call in enumerate(calls, 2)]
    result = run_session(mcp_cassette.server_command(reference_server_cmd()), messages)
    return [result.response_for(n) for n in range(2, 2 + len(calls))]
"""


@pytest.fixture(autouse=True)
def _own_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MCP_CASSETTE_MODE", raising=False)


def test_one_marker_records_then_replays(pytester: pytest.Pytester) -> None:
    any_time = (TESTS / "matchers" / "any_time.py").read_text("utf-8")
    pytester.makepyfile(
        **{"matchers/any_time": any_time},
        test_agent=SESSION
        + """
@pytest.mark.mcp_cassette(matcher="matchers/any_time.py")
def test_agent(mcp_cassette):
    replaying = mcp_cassette.cassette_path.exists()
    calls = [("counter", {})] * (3 if replaying else 1)
    answers = [a["result"]["structuredContent"]["result"]
               for a in ask(mcp_cassette, *calls)]
    assert answers == [1] * len(calls)
""",
    )
    pytester.runpytest_inprocess().assert_outcomes(passed=1)
    pytester.runpytest_inprocess().assert_outcomes(passed=1)


@pytest.mark.parametrize("fails", [False, True])
def test_the_output_names_the_matchers_answers(
    pytester: pytest.Pytester, fails: bool
) -> None:
    either_way = (TESTS / "matchers" / "add_either_way.py").read_text("utf-8")
    pytester.makepyfile(
        add_either_way=either_way,
        test_agent=SESSION
        + f"""
@pytest.mark.mcp_cassette(matcher="add_either_way.py", cassette="c.mcp.json")
def test_agent(mcp_cassette):
    replaying = mcp_cassette.cassette_path.exists()
    numbers = {{"a": 3, "b": 2}} if replaying else {{"a": 2, "b": 3}}
    [answer] = ask(mcp_cassette, ("add", numbers))
    assert answer["result"]["structuredContent"]["result"] == 5
    assert not (replaying and {fails})
""",
    )
    pytester.runpytest_inprocess().assert_outcomes(passed=1)
    result = pytester.runpytest_inprocess("-rP")
    result.assert_outcomes(passed=not fails, failed=fails)
    result.stdout.fnmatch_lines(
        ['*1 answer by add_either_way.py: add {"a":3,"b":2} (built)']
    )


@pytest.mark.parametrize("recorded", [False, True])
def test_a_broken_file_fails_the_setup_in_every_mode(
    pytester: pytest.Pytester, recorded: bool
) -> None:
    pytester.makepyfile(
        **{"broken": "raise RuntimeError('no data')"},
        test_agent="""
import pytest

@pytest.mark.mcp_cassette(matcher="broken.py", cassette="c.mcp.json")
def test_agent(mcp_cassette):
    raise AssertionError("the body must not run")
""",
    )
    if recorded:
        (pytester.path / "c.mcp.json").write_text("{}", encoding="utf-8")
    result = pytester.runpytest_inprocess()
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*CassetteError: matcher *broken.py*no data*"])


@pytest.mark.parametrize(
    ("argument", "message"),
    [
        ('ordering="strict"', "ordering was removed in 0.6.0, write a matcher: http*"),
        ('ignore_params=["/params/x"]', "ignore_params was removed in 0.6.0*"),
        ('casette="a.mcp.json"', "unknown mcp_cassette marker argument 'casette'*"),
    ],
)
def test_an_argument_nothing_reads_fails_the_setup(
    pytester: pytest.Pytester, argument: str, message: str
) -> None:
    pytester.makepyfile(
        f"""
        import pytest

        @pytest.mark.mcp_cassette({argument})
        def test_agent(mcp_cassette):
            pass
        """
    )
    result = pytester.runpytest_inprocess()
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines([f"*CassetteError: {message}"])


def test_a_relative_path_counts_from_the_root_folder(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytester.makeini("[pytest]")
    pytester.makepyfile(
        **{
            "tests/mine": "def match(request, recorded): ...",
            "tests/test_agent": """
import pytest

@pytest.mark.mcp_cassette(matcher="tests/mine.py")
def test_agent(mcp_cassette, request):
    assert mcp_cassette.match.matcher == request.config.rootpath / "tests/mine.py"
""",
        }
    )
    monkeypatch.chdir(pytester.path / "tests")
    pytester.runpytest_inprocess().assert_outcomes(passed=1)
