"""Request matching for replay.

Turns a cassette's recorded messages into ordered exchanges (client request, its server
response, and the server notifications anchored to it) and asks a matcher which of them
answers an incoming request: the tester's own file, or :func:`~.matchers.exact` when
:class:`MatchConfig` names none. The JSON-RPC ``id`` never reaches a matcher and is
re-stamped by the server.
"""

from __future__ import annotations

import difflib
import json
import sys
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from pydantic import BaseModel

from .cassette import (
    Cassette,
    MatchConfig,
    Message,
    apply_redactions,
    default_redaction_rules,
)
from .matchers import (
    MatchReply,
    MatchRequest,
    RecordedCall,
    answers_text,
    exact,
    load_matcher,
)


class Divergence(BaseModel):
    """Where a replayed run first departed from the recording.

    Both calls are request ``params`` as a matcher sees them, without ``_meta``. The
    diff shows every other field that differs, also one a matcher leaves out on
    purpose. Travels to the fixture through the report sidecar.

    Attributes:
        step: 1-based count of client requests in this replay, ``initialize``
            included.
        method: The method of the call that missed.
        new_call: The incoming call's params.
        recorded_call: The params of the call replay expected here, or ``None``
            when the recording has no calls left.
        reason: ``no-match``, or ``no-response`` when the call matched a recorded
            one that has no recorded response.
        note: The matcher's own reason for the miss, when it gave one.
    """

    step: int
    method: str
    new_call: Any
    recorded_call: Any = None
    reason: Literal["no-match", "no-response"] = "no-match"
    note: str | None = None

    def render(self) -> str:
        """The human-readable block, a unified diff of recorded against new."""
        head = f"step {self.step}: {self.method}"
        if self.reason == "no-response":
            return (
                f"{head}: matched a recorded call that has no recorded response "
                "(the recording was cut short)"
            )
        new_lines = _pretty(self.new_call)
        note = f"\n{self.note}" if self.note else ""
        if self.recorded_call is None:
            body = "\n".join(f"  {line}" for line in new_lines)
            return (
                f"{head}: the recording has no calls left; the new call:\n{body}{note}"
            )
        # A line diff stands in for two columns: terminals and CI logs wrap columns.
        diff = difflib.unified_diff(
            _pretty(self.recorded_call), new_lines, "recorded", "new", lineterm=""
        )
        return f"{head}: no recorded call matches\n" + "\n".join(diff) + note


def _pretty(params: Any) -> list[str]:
    return json.dumps(params, indent=2, sort_keys=True).splitlines()


@dataclass
class Exchange:
    """A recorded client request together with its response and anchored notifications.

    Attributes:
        request: The recorded client request message.
        response: The matching server response message, if one was recorded.
        notifications: Server notifications recorded between the request and its
            response, replayed immediately after the response.
    """

    request: Message
    response: Message | None
    notifications: list[Message] = field(default_factory=list)


class Matcher:
    """Matches incoming replay requests against a cassette's recorded exchanges."""

    def __init__(self, cassette: Cassette, config: MatchConfig | None = None) -> None:
        """Build lookup structures once from the cassette.

        Args:
            cassette: The loaded cassette to replay.
            config: Matching configuration; defaults to :class:`MatchConfig` defaults.

        Raises:
            MatcherError: If the config names a matcher file that cannot be used.
        """
        self.config = config or MatchConfig()
        path = self.config.matcher
        self._matcher = None if path is None else load_matcher(path)
        self._exchanges = self._build_exchanges(cassette)
        # The replay servers answer initialize themselves, so a matcher never sees it.
        self._answers = [ex for ex in self._exchanges if not _is_initialize(ex)]
        self._calls = [_recorded_call(ex) for ex in self._answers]
        self._misses: list[str] = []
        self._matcher_answers: list[str] = []
        self._reason: str | None = None

    @property
    def leading_notifications(self) -> list[Message]:
        """Server notifications recorded before any client request (post-initialize)."""
        return self._leading_notifications

    @property
    def misses(self) -> list[str]:
        """Human-readable summaries of unmatched requests seen so far."""
        return list(self._misses)

    def recorded_calls(self) -> list[RecordedCall]:
        """The recorded calls as a matcher gets them, in recorded order."""
        return list(self._calls)

    @property
    def matcher_answers(self) -> list[str]:
        """Every answer given so far that was not an exact match, one line each."""
        return list(self._matcher_answers)

    def print_matcher_answers(self) -> None:
        """Name them on stderr, once, when the run ends."""
        if self._matcher_answers:
            text = answers_text(self.config.matcher, self._matcher_answers)
            print(f"mcp-cassette: {text}", file=sys.stderr, flush=True)

    def find(
        self, request_obj: dict[str, Any], *, build: bool = True
    ) -> Exchange | None:
        """Find the exchange that answers an incoming client request.

        Args:
            request_obj: The decoded incoming JSON-RPC request object.
            build: Whether an answer the matcher built counts. While collecting it is
                a miss, because the real server is there to give the true answer.

        Returns:
            The :class:`Exchange`, or ``None`` if nothing answers (the miss is
            recorded). The messages of a built answer have ``seq=-1``, which no recorded
            message has, so nothing recorded is attached to it or held back by it.
        """
        request = _match_request(request_obj)
        if self._matcher is None:
            reply = MatchReply(call=exact(request, self._calls))
        else:
            reply = self._matcher.ask(request, self._calls)
        if reply.built is not None and build:
            # The request may hold a live secret, and this line is shown on every run.
            shown = apply_redactions(request_obj, default_redaction_rules())[0]
            assert isinstance(shown, dict)
            self._note_answer(_match_request(shown), "built")
            return _built_exchange(request_obj, reply.built)
        if reply.call is None:
            self._reason = reply.reason or None
            miss = f"{request.method} params={_digest(request_obj.get('params'))}"
            self._misses.append(f"{miss}: {reply.reason}" if reply.reason else miss)
            return None
        # By identity: a hand-edited cassette may hold one seq twice.
        place = next(i for i, call in enumerate(self._calls) if call is reply.call)
        self._calls[place] = replace(reply.call, used=True)
        answer = self._answers[place]
        if reply.call.key != request.key and answer.response is not None:
            self._note_answer(reply.call, f"recorded message {reply.call.seq}")
        return answer

    def _note_answer(self, call: MatchRequest, source: str) -> None:
        asked = call.params if call.tool is None else call.arguments
        text = f"{call.tool or call.method} {_digest(asked)} ({source})"
        self._matcher_answers.append(text)

    def record_miss(self, summary: str) -> None:
        """Record an externally-detected miss summary."""
        self._misses.append(summary)

    def divergence(
        self,
        request_obj: dict[str, Any],
        step: int,
        *,
        matched: Exchange | None = None,
    ) -> Divergence:
        """Describe a miss against the recorded call replay expected at this point.

        Call after :meth:`find` returned no exchange, or returned ``matched`` with no
        recorded response.

        Args:
            request_obj: The incoming request, as it was passed to :meth:`find`.
            step: The request's 1-based position in this replay session.
            matched: The exchange it matched, when that exchange has no response.

        Returns:
            The :class:`Divergence`.
        """
        request = _match_request(request_obj)
        if matched is not None:
            recorded = _match_request(_payload_obj(matched.request)).params
        else:
            expected = self._expected(request.method)
            recorded = None if expected is None else expected.params or {}
        return Divergence(
            step=step,
            method=request.method,
            new_call=request.params,
            recorded_call=recorded,
            reason="no-match" if matched is None else "no-response",
            note=self._reason if matched is None else None,
        )

    def _expected(self, method: str) -> RecordedCall | None:
        unused = [call for call in self._calls if not call.used]
        same = [call for call in unused if call.method == method]
        return next(iter(same or unused), None)

    def _build_exchanges(self, cassette: Cassette) -> list[Exchange]:
        messages = cassette.messages
        response_by_id: dict[Any, Message] = {
            m.msg_id: m
            for m in messages
            if m.sender == "server" and m.kind == "response" and m.msg_id is not None
        }
        exchanges: list[Exchange] = []
        self._leading_notifications: list[Message] = []
        seen_request = False
        pending_notifications: list[Message] = []
        for m in messages:
            if m.sender == "server" and m.kind == "notification":
                if seen_request:
                    pending_notifications.append(m)
                else:
                    self._leading_notifications.append(m)
                continue
            if m.sender == "client" and m.kind == "request":
                seen_request = True
                if exchanges and pending_notifications:
                    exchanges[-1].notifications.extend(pending_notifications)
                    pending_notifications = []
                response = response_by_id.get(m.msg_id)
                exchanges.append(Exchange(request=m, response=response))
        if exchanges and pending_notifications:
            exchanges[-1].notifications.extend(pending_notifications)
        return exchanges


def _digest(params: Any) -> str:
    text = json.dumps(params, sort_keys=True, separators=(",", ":"))
    return text if len(text) <= 120 else text[:117] + "..."


def _built_exchange(request_obj: dict[str, Any], result: dict[str, Any]) -> Exchange:
    request = Message(
        seq=-1,
        t_offset_ms=0,
        sender="client",
        kind="request",
        method=request_obj.get("method"),
        payload=request_obj,
    )
    response = Message(
        seq=-1,
        t_offset_ms=0,
        sender="server",
        kind="response",
        payload={"jsonrpc": "2.0", "result": result},
    )
    return Exchange(request=request, response=response)


def _payload_obj(message: Message) -> dict[str, Any]:
    if isinstance(message.payload, dict):
        return message.payload
    return {}


def _is_initialize(exchange: Exchange) -> bool:
    return _payload_obj(exchange.request).get("method") == "initialize"


def _match_request(obj: dict[str, Any]) -> MatchRequest:
    params = obj.get("params")
    if isinstance(params, dict):
        # Tracers (Langfuse, OpenTelemetry) put a fresh trace id in params._meta on
        # every call, so comparing it would make every traced agent miss.
        params = {name: value for name, value in params.items() if name != "_meta"}
    return MatchRequest(method=str(obj.get("method", "<none>")), params=params)


def _recorded_call(exchange: Exchange) -> RecordedCall:
    request = _match_request(_payload_obj(exchange.request))
    answer = _payload_obj(exchange.response) if exchange.response else {}
    result = answer.get("result")
    if not isinstance(result, dict) or result.get("isError"):
        result = None
    return RecordedCall(
        method=request.method,
        params=request.params,
        result=result,
        used=False,
        seq=exchange.request.seq,
    )
