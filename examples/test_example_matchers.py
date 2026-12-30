"""The two example matchers, each on a recording of the server it is made for.

An agent may ask for the same data in another order or in other groups than it did
while recording. ``matcher=`` names a file of yours that answers such a call from the
recorded ones. These tests replay, so they need neither Node nor the servers.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from mcp_client import initialize, run, tool_call

import mcp_cassette as mcc
from mcp_cassette.cli import main

HERE = Path(__file__).parent
CASSETTES, MATCHERS = HERE / "cassettes", HERE / "matchers"
FILES, MEMORY = CASSETTES / "files.mcp.json", CASSETTES / "memory.mcp.json"
FILES_MATCHER = MATCHERS / "server_filesystem.py"
MEMORY_MATCHER = MATCHERS / "server_memory.py"


def ask(session: Any, *calls: tuple[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """The agent's part: the results of these calls, in order."""
    messages = [tool_call(n, *call) for n, call in enumerate(calls, 2)]
    replies = run(
        session.server_command(["not", "started"]), [*initialize(), *messages]
    )
    results = {reply["id"]: reply.get("result") for reply in replies if "id" in reply}
    return [results[message["id"]] for message in messages]


@pytest.mark.mcp_cassette(cassette=FILES, matcher=FILES_MATCHER, mode="none")
def test_files_come_back_in_other_groups(mcp_cassette: mcc.CassetteSession) -> None:
    pair = ["products/shelf-fjord.md", "/srv/shop/README.md"]
    one, two = ask(
        mcp_cassette,
        ("read_text_file", {"path": "products/shelf-fjord.md"}),  # only read in a group
        ("read_multiple_files", {"paths": pair}),
    )
    shelf = "# Shelf Fjord\n\nPrice: 129\nIn stock: 0\n"
    assert one["structuredContent"] == {"content": shelf}
    text = two["content"][0]["text"]
    assert text.startswith(f"{pair[0]}:\n{shelf}\n\n---\n{pair[1]}:\n# Lamp and Shelf")
    assert two["structuredContent"] == {"content": text}


@pytest.mark.mcp_cassette(cassette=MEMORY, matcher=MEMORY_MATCHER, mode="none")
def test_entries_come_back_in_other_groups(mcp_cassette: mcc.CassetteSession) -> None:
    names = ["back-office", "order-1003", "order-1001"]
    [result] = ask(mcp_cassette, ("open_nodes", {"names": names}))
    graph = result["structuredContent"]
    # The order of the server's file, and nothing for the entry it does not have
    assert [e["name"] for e in graph["entities"]] == ["order-1001", "back-office"]
    assert [(r["from"], r["to"]) for r in graph["relations"]] == [
        ("order-1001", "lamp-dune"),
        ("shelf-fjord", "back-office"),
    ]
    assert json.loads(result["content"][0]["text"]) == graph


@pytest.mark.parametrize(
    ("cassette", "matcher", "call", "reason"),
    [
        (
            FILES,
            FILES_MATCHER,
            ("read_multiple_files", {"paths": ["README.md", "team.md"]}),
            "team.md was never recorded",
        ),
        (
            MEMORY,
            MEMORY_MATCHER,
            ("open_nodes", {"names": ["order-1001", "order-7"]}),
            "never recorded: order-7",
        ),
        (MEMORY, MEMORY_MATCHER, ("search_nodes", {"query": "lamp"}), "search_nodes"),
    ],
)
def test_what_was_never_recorded_is_a_miss(
    cassette: Path, matcher: Path, call: Any, reason: str
) -> None:
    with pytest.raises(mcc.CassetteError, match=reason):
        with mcc.use_cassette(
            cassette, mode="none", match=mcc.MatchConfig(matcher=matcher)
        ) as session:
            assert ask(session, call) == [None]


@pytest.mark.parametrize(
    ("cassette", "matcher"), [(FILES, FILES_MATCHER), (MEMORY, MEMORY_MATCHER)]
)
def test_the_matcher_is_right_about_its_recording(
    cassette: Path, matcher: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["check-matcher", str(cassette), "--matcher", str(matcher)]) == 0
    same = capsys.readouterr().out.count("same       message")
    assert same >= 5


def recorded(tool: str, arguments: dict[str, Any], data: dict[str, Any]) -> Any:
    params = {"name": tool, "arguments": arguments}
    result = {"structuredContent": data}
    return mcc.RecordedCall("tools/call", params, result=result, used=True, seq=0)


def answer(matcher: Path, calls: list[Any], tool: str, **arguments: Any) -> Any:
    names: dict[str, Any] = {}
    exec(matcher.read_text("utf-8"), names)
    params = {"name": tool, "arguments": arguments}
    return names["match"](mcc.MatchRequest("tools/call", params), calls)


def test_a_file_the_server_could_not_read_is_not_cut_into_another() -> None:
    text = "a.md:\none\n\n---\nb.md: Error - ENOENT\n---\nc.md:\nthree\n"
    calls = [
        recorded("read_multiple_files", {"paths": ["a.md", "b.md", "c.md"]}, d)
        for d in [{"content": text}]
    ]
    for path, content in (("a.md", "one"), ("c.md", "three")):
        found = answer(FILES_MATCHER, calls, "read_file", path=path)
        assert found["structuredContent"] == {"content": content}
    missed = answer(FILES_MATCHER, calls, "read_file", path="b.md")
    assert missed == "b.md was never recorded"


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(["one", "two"], id="the file changed between two calls"),
        pytest.param([], id="never read"),
    ],
)
def test_no_answer_when_the_files_content_is_not_certain(data: list[str]) -> None:
    calls = [recorded("read_file", {"path": "a.md"}, {"content": d}) for d in data]
    found = answer(FILES_MATCHER, calls, "read_text_file", path="a.md")
    assert isinstance(found, str)


def test_no_answer_when_a_file_holds_the_border_between_two() -> None:
    text = "a.md:\none\n---\nb.md:\nstill a\n\n---\nb.md:\ntwo\n"
    calls = [
        recorded("read_multiple_files", {"paths": ["a.md", "b.md"]}, {"content": text})
    ]
    assert isinstance(answer(FILES_MATCHER, calls, "read_file", path="b.md"), str)


def test_paths_of_a_windows_server_are_compared_by_place() -> None:
    folders = {"content": "Allowed directories:\nC:\\shop"}
    calls = [
        recorded("list_allowed_directories", {}, folders),
        recorded("read_file", {"path": "C:\\shop\\orders\\1.md"}, {"content": "one"}),
    ]
    found = answer(FILES_MATCHER, calls, "read_text_file", path="orders/1.md")
    assert found["structuredContent"] == {"content": "one"}


def entry(name: str, *facts: str) -> dict[str, Any]:
    return {"name": name, "entityType": "thing", "observations": list(facts)}


@pytest.mark.parametrize(
    ("graphs", "reason"),
    [
        ([[entry("a", "old")], [entry("a", "new")]], "a was recorded in two states"),
        ([[entry("a"), entry("b")], [entry("b"), entry("a")]], "in another order"),
    ],
)
def test_no_answer_when_the_entries_changed(graphs: Any, reason: str) -> None:
    calls = [
        recorded("search_nodes", {"query": str(n)}, {"entities": g, "relations": []})
        for n, g in enumerate(graphs)
    ]
    assert reason in answer(MEMORY_MATCHER, calls, "open_nodes", names=["a"])
