"""Matcher files: a tester's own function that decides which recorded answer to give.

A matcher file defines ``match(request, recorded)`` and, for answers that are not exact,
``UNDERSTANDS``. It is the tester's own code: it runs only when a test or a command
names it, and nothing in a cassette can name one, because opening a stranger's recording
must never run their code. The contract is in
``docs/guide/how-to/HT-12-matcher-prompt.md``.

This module imports nothing from :mod:`.matching` or :mod:`.replay`, which build on it.
"""

from __future__ import annotations

import copy
import difflib
import json
import re
import sys
import traceback
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path
from types import ModuleType
from typing import Any, Literal


class MatcherError(ValueError):
    """A matcher file cannot be used; the message names the file and the reason."""


@dataclass(frozen=True)
class MatchRequest:
    """One request, as a matcher sees it.

    Attributes:
        method: The JSON-RPC method.
        params: Its params, without ``_meta`` (tracers put a fresh id there per call).
    """

    method: str
    params: Any

    @property
    def tool(self) -> str | None:
        """The tool's name for a tool call, else ``None``."""
        if self.method != "tools/call" or not isinstance(self.params, dict):
            return None
        name = self.params.get("name")
        return name if isinstance(name, str) else None

    @property
    def arguments(self) -> dict[str, Any]:
        """The arguments of a tool call, else ``{}``."""
        arguments = self.params.get("arguments") if self.tool is not None else None
        return arguments if isinstance(arguments, dict) else {}

    @cached_property
    def key(self) -> str:
        """Method and params as one text: equal keys mean equal requests.

        As text, because Python's ``==`` holds ``1``, ``1.0`` and ``True`` for equal.
        """
        both = {"method": self.method, "params": self.params}
        return json.dumps(both, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class RecordedCall(MatchRequest):
    """One recorded request with its answer, as a matcher sees it.

    Attributes:
        result: The ``result`` object of the recorded answer. ``None`` when there was no
            answer or an error, and when ``UNDERSTANDS`` does not cover this call.
        used: Whether this replay already gave out the answer.
        seq: The request's place in the recording.
    """

    result: dict[str, Any] | None
    used: bool
    seq: int


@dataclass(frozen=True)
class MatchReply:
    """What asking a matcher came to: an answer, or a miss with its reason.

    Attributes:
        call: The recorded call whose answer is given.
        built: The ``result`` object the matcher put together. Never beside ``call``.
        reason: Why there is no answer; empty when the matcher gave no reason.
        failed: Whether the matcher raised an error or returned something else.
    """

    call: RecordedCall | None = None
    built: dict[str, Any] | None = None
    reason: str = ""
    failed: bool = False


def exact(
    request: MatchRequest, recorded: Sequence[RecordedCall]
) -> RecordedCall | None:
    """The matcher used when none is named: the first unused call with an equal key."""
    return next((c for c in recorded if not c.used and c.key == request.key), None)


def digest(value: Any) -> str:
    """``value`` as JSON on one line, cut after 120 characters."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return text if len(text) <= 120 else text[:117] + "..."


def call_text(call: MatchRequest) -> str:
    """A call on one line: its tool and arguments, or its method and params."""
    asked = call.params if call.tool is None else call.arguments
    return f"{call.tool or call.method} {digest(asked)}"


def answers_text(matcher: str | Path | None, answers: Sequence[str]) -> str:
    """The text that names every answer which was not an exact match, for a run's end.

    Args:
        matcher: The matcher file that gave them.
        answers: One line each, at least one.
    """
    if len(answers) == 1:
        listed = f" {answers[0]}"
    else:
        listed = "".join(f"\n  - {answer}" for answer in answers)
    count = f"{len(answers)} answer{'s' * (len(answers) > 1)}"
    return f"{count} by {Path(matcher or '').name}:{listed}"


@dataclass(frozen=True)
class LoadedMatcher:
    """A matcher file that was run and checked.

    Attributes:
        name: The file's name, for messages.
        match: Its ``match`` function.
        understands: Its ``UNDERSTANDS``: tool name to the arguments it handles.
    """

    name: str
    match: Callable[[MatchRequest, list[RecordedCall]], Any]
    understands: dict[str, frozenset[str]]

    def ask(
        self, request: MatchRequest, recorded: Sequence[RecordedCall]
    ) -> MatchReply:
        """Ask the matcher which answer ``request`` gets.

        The matcher works on copies, so it cannot change the recording. Whatever it
        raises becomes a miss: only an interrupt ends the replay.

        Args:
            request: The incoming request.
            recorded: The recorded calls; a returned one is an item of this sequence.
        """
        shown = [
            copy.deepcopy(call if not self.gap(call) else replace(call, result=None))
            for call in recorded
        ]
        try:
            answer = self.match(copy.deepcopy(request), shown)
        except (Exception, SystemExit) as exc:
            traceback.print_exc()
            return self._failed(f"raised {type(exc).__name__}: {exc}")
        if answer is None:
            return MatchReply()
        if isinstance(answer, str):
            return MatchReply(reason=answer)
        if isinstance(answer, dict):
            return self._built(request, answer)
        for call, copied in zip(recorded, shown, strict=True):
            if copied is answer:
                return self._recorded(request, call)
        kind = type(answer).__name__
        article = "an" if kind[0] in "aeiou" else "a"
        extra = (
            " that is not one of the recorded calls"
            if isinstance(answer, RecordedCall)
            else ""
        )
        return self._failed(f"returned {article} {kind}{extra}")

    def gap(self, call: MatchRequest) -> str | None:
        """What ``UNDERSTANDS`` leaves out for ``call``; ``None`` when it is covered."""
        listed = self.understands.get(call.tool or call.method)
        if listed is None:
            return "it"
        params = call.params
        fields: list[str]
        if not isinstance(params, dict):
            fields = [] if params is None else ["params"]
        elif call.tool is None:
            fields = list(params)
        else:
            fields = [
                *call.arguments,
                *(name for name in params if name not in ("name", "arguments")),
            ]
            if not isinstance(params.get("arguments") or {}, dict):
                fields.append("arguments")
        missing = [name for name in fields if name not in listed]
        return f"its argument {', '.join(missing)}" if missing else None

    def _built(self, request: MatchRequest, answer: dict[str, Any]) -> MatchReply:
        if gap := self.gap(request):
            return self._not_listed(request, "", gap)
        try:
            text = json.dumps(answer, allow_nan=False)
        except (TypeError, ValueError, RecursionError) as exc:
            return self._failed(f"returned a dict that is not JSON: {exc}")
        return MatchReply(built=json.loads(text))

    def _recorded(self, request: MatchRequest, call: RecordedCall) -> MatchReply:
        if call.key != request.key:
            if gap := self.gap(request):
                return self._not_listed(request, "", gap)
            if gap := self.gap(call):
                source = f" with recorded message {call.seq}"
                return self._not_listed(request, source, gap)
        return MatchReply(call=call)

    def _not_listed(self, request: MatchRequest, source: str, gap: str) -> MatchReply:
        asked = request.tool or request.method
        return MatchReply(
            reason=f"{self.name} answered {asked}{source}, "
            f"but UNDERSTANDS does not list {gap}"
        )

    def _failed(self, what: str) -> MatchReply:
        return MatchReply(reason=f"{self.name} {what}", failed=True)


@dataclass(frozen=True)
class MatcherCheck:
    """What a matcher answered to one recorded call that was hidden from it.

    Attributes:
        call: The hidden call.
        verdict: ``same`` as the recorded answer, ``differs``, ``no answer``, or
            ``failed`` when the matcher raised or returned something else.
        reason: The matcher's reason for ``no answer`` and ``failed``.
        diff: The recorded answer against the given one, for ``differs``.
    """

    call: RecordedCall
    verdict: Literal["same", "differs", "no answer", "failed"]
    reason: str = ""
    diff: str = ""


def check_matcher(
    recorded: Sequence[RecordedCall], matcher: LoadedMatcher
) -> list[MatcherCheck]:
    """Compare what a matcher builds with what the server answered, without the server.

    Each tool call that ``UNDERSTANDS`` covers is hidden in turn, with its repeats, and
    asked again. It finds a wrong guess about how an answer is made. It cannot find a
    matcher that answers where it should give none.

    Args:
        recorded: The recorded calls, none of them used.
        matcher: The matcher to check.
    """
    checks = []
    for call in recorded:
        if call.tool is None or call.result is None or matcher.gap(call):
            continue
        others = [other for other in recorded if other.key != call.key]
        reply = matcher.ask(MatchRequest(call.method, call.params), others)
        if reply.call is None and reply.built is None:
            verdict: Literal["failed", "no answer"] = (
                "failed" if reply.failed else "no answer"
            )
            checks.append(MatcherCheck(call, verdict, reason=reply.reason))
            continue
        given = reply.built if reply.call is None else reply.call.result
        old, new = _result_lines(call.result), _result_lines(given)
        diff = difflib.unified_diff(old, new, "recorded", "matcher", lineterm="")
        text = "\n".join(diff)
        checks.append(MatcherCheck(call, "differs" if text else "same", diff=text))
    return checks


def _result_lines(result: dict[str, Any] | None) -> list[str]:
    if result is not None:
        result = {name: value for name, value in result.items() if name != "_meta"}
    text = json.dumps(result, indent=2, sort_keys=True, ensure_ascii=False)
    # A file's content is one long text, so its line breaks are shown as such.
    return re.sub(r"(?<!\\)((?:\\\\)*)\\n", "\\1\n", text).split("\n")


def load_matcher(path: str | Path) -> LoadedMatcher:
    """Run a matcher file and check the names it defines.

    Args:
        path: The matcher file.

    Raises:
        MatcherError: If the file is missing, does not run, has no function ``match``,
            or its ``UNDERSTANDS`` is not a dict of names to sets of texts.
    """
    file = Path(path).absolute()
    # Registered under a private name because dataclasses look their module up. Run
    # from its source, not imported, so no __pycache__ appears beside a test's files.
    module = ModuleType("_mcp_cassette_matcher_" + re.sub(r"\W", "_", str(file)))
    module.__file__ = str(file)
    sys.modules[module.__name__] = module
    try:
        code = compile(file.read_bytes(), str(file), "exec", dont_inherit=True)
        exec(code, module.__dict__)
    except OSError as exc:
        raise MatcherError(f"matcher {file} cannot be read: {exc}") from exc
    except (Exception, SystemExit) as exc:
        raise MatcherError(
            f"matcher {file} does not run: {type(exc).__name__}: {exc}"
        ) from exc
    match = getattr(module, "match", None)
    if not callable(match):
        raise MatcherError(f"matcher {file} has no function match(request, recorded)")
    understands = getattr(module, "UNDERSTANDS", {})
    if not isinstance(understands, dict) or not all(
        isinstance(tool, str)
        and isinstance(names, set | frozenset | list | tuple)
        and all(isinstance(name, str) for name in names)
        for tool, names in understands.items()
    ):
        raise MatcherError(
            f"matcher {file}: UNDERSTANDS must map each tool's name to the set of "
            'its arguments, such as {"read_file": {"path"}}'
        )
    return LoadedMatcher(
        name=file.name,
        match=match,
        understands={tool: frozenset(names) for tool, names in understands.items()},
    )
