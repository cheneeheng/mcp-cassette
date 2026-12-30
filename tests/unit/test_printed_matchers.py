"""The matchers printed in the guide are the files in tests/matchers/ that tests run."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from mcp_cassette import MatchRequest, RecordedCall
from mcp_cassette.matchers import load_matcher

ROOT = Path(__file__).parents[2]
MATCHERS = ROOT / "tests" / "matchers"
GUIDE = ROOT / "docs" / "guide" / "how-to"


@pytest.mark.parametrize(
    ("page", "files"),
    [
        ("HT-12-write-a-matcher.md", {"strict.py", "any_time.py", "ignore_id.py"}),
        ("HT-12-matcher-prompt.md", {"get_tickets.py", "ignore_id.py"}),
    ],
)
def test_the_guide_prints_the_tested_files(page: str, files: set[str]) -> None:
    text = (GUIDE / page).read_text("utf-8")
    blocks = re.findall(r"^```python\n(.*?)^```$", text, re.MULTILINE | re.DOTALL)
    printed = {block for block in blocks if re.search(r"^def match\(.*:$", block, re.M)}
    assert printed == {(MATCHERS / name).read_text("utf-8") for name in files}


def ticket(number: int) -> dict[str, Any]:
    return {"id": number, "title": f"ticket {number}"}


def test_tickets_recorded_in_one_group_come_back_in_another() -> None:
    data = {"tickets": [ticket(1), ticket(2), ticket(3)]}
    params = {"name": "get_tickets", "arguments": {"ids": [1, 2, 3]}}
    result = {"structuredContent": data}
    call = RecordedCall("tools/call", params, result=result, used=False, seq=0)
    matcher = load_matcher(MATCHERS / "get_tickets.py")

    def ask(ids: list[int]) -> Any:
        params = {"name": "get_tickets", "arguments": {"ids": ids}}
        return matcher.ask(MatchRequest("tools/call", params), [call])

    built = ask([3, 1]).built
    assert built["structuredContent"] == {"tickets": [ticket(3), ticket(1)]}
    assert json.loads(built["content"][0]["text"]) == built["structuredContent"]
    assert ask([3, 4]).reason == "never recorded: [4]"
