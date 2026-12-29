"""Session recording: classify wire lines into cassette messages.

The recorder is the tap behind the proxy pumps. It classifies each newline-delimited
line from JSON-RPC shape alone, numbers it, timestamps it against a monotonic clock,
watches the ``initialize`` exchange for session metadata, and applies redaction at write
time to a deep copy (traffic in flight is never touched).
"""

from __future__ import annotations

import itertools
import json
import time
import warnings
from datetime import UTC, datetime
from typing import Any

from ..cassette import (
    Cassette,
    Channel,
    Message,
    RedactionRule,
    Sender,
    ServerInfo,
    Transport,
)
from ..redaction.backends import STRUCTURAL
from ..redaction.redactor import Redactor


class SessionRecorder:
    """Accumulates classified messages for one MCP stdio session.

    The tap callbacks are synchronous and run to completion between event-loop yields,
    so under anyio's cooperative scheduler ``seq`` stays strictly ordered without an
    explicit lock (a sync callback cannot be preempted mid-classification).
    """

    def __init__(
        self,
        redaction_rules: list[RedactionRule] | None = None,
        *,
        redactor: Redactor | None = None,
    ) -> None:
        """Initialize the recorder.

        Args:
            redaction_rules: Structural rules applied to each payload at capture time.
                Defaults to an empty list (caller usually passes defaults + user rules).
                Ignored when ``redactor`` is given.
            redactor: A full redactor (structural rules plus PII packs). When given,
                its manifest is stamped on the built cassette; without one the
                recording carries no manifest, exactly as before v4.
        """
        self._redactor = redactor or Redactor(
            redaction_rules or [], backends=(STRUCTURAL,)
        )
        self._stamp_manifest = redactor is not None
        self._messages: list[Message] = []
        self._seq = 0
        self._start = time.monotonic()
        self._initialize_request_id: str | int | None = None
        self._protocol_version: str | None = None
        self._server_info: ServerInfo | None = None
        self._raw_count = 0
        self._unclassified_count = 0

    def on_line(self, sender: Sender, line: bytes) -> None:
        """Classify and buffer one wire line.

        Args:
            sender: Which side emitted the line.
            line: The raw line bytes (newline included).
        """
        text = line.decode("utf-8", errors="replace").rstrip("\n").rstrip("\r")
        self.on_message(sender, text)

    def on_message(
        self,
        sender: Sender,
        text: str,
        *,
        exchange: int | None = None,
        channel: Channel | None = None,
    ) -> None:
        """Classify and buffer one wire message given as decoded text.

        Classification is identical for every transport and reads JSON-RPC shape only.
        Two booleans decide the ``kind`` — whether ``method`` is present, and whether
        the key ``id`` is present:

        - ``method`` and ``id`` -> ``request``
        - ``method``, no ``id`` -> ``notification``
        - ``id``, no ``method`` -> ``response``
        - a JSON object with neither -> ``unclassified``, the decoded object kept as
          the payload so structural redaction still sees its keys
        - not a JSON object at all -> ``raw``, original text kept as the payload

        The ``method`` string is copied verbatim and never interpreted, so no MCP
        semantics (and no MCP SDK) enter here. That is also why a server-initiated
        request needs no special case: it is a ``request`` whose ``sender`` is
        ``"server"``. Downstream, :mod:`mcp_cassette.matching` rebuilds exchanges from
        ``kind`` and ``sender`` alone, so a misclassification here is unrecoverable at
        replay time.

        Args:
            sender: Which side emitted the message.
            text: The message text (one JSON-RPC object, or junk recorded as raw).
            exchange: HTTP exchange number (``None`` for stdio).
            channel: HTTP stream that carried a server message (``None`` otherwise).
        """
        offset_ms = int((time.monotonic() - self._start) * 1000)
        if not text.strip():
            return
        obj = self._try_decode(text)
        if obj is None:
            self._raw_count += 1
            self._append(sender, "raw", None, None, text, offset_ms, exchange, channel)
            return

        method = obj.get("method")
        has_id = "id" in obj
        msg_id = obj.get("id")
        if method is not None and has_id:
            kind = "request"
        elif method is not None:
            kind = "notification"
        elif has_id:
            kind = "response"
        else:
            # Well-formed JSON the classifier cannot label. Keeping the decoded object
            # (rather than the text, as `raw` does) is what lets a key like
            # `authorization` be redacted: structural rules need keys.
            self._unclassified_count += 1
            self._append(
                sender, "unclassified", None, None, obj, offset_ms, exchange, channel
            )
            return

        self._watch_initialize(sender, kind, method, msg_id, obj)
        self._append(sender, kind, method, msg_id, obj, offset_ms, exchange, channel)

    def build(
        self,
        *,
        transport: Transport = "stdio",
        server_url: str | None = None,
        session_id: str | None = None,
    ) -> Cassette:
        """Materialize the buffered session into a :class:`Cassette`.

        Args:
            transport: The transport the session traveled over.
            server_url: The remote server URL (http only; provenance).
            session_id: The server's ``Mcp-Session-Id`` (http only; evidence).
        """
        return Cassette(
            recorded_at=datetime.now(UTC),
            transport=transport,
            server_url=server_url,
            session_id=session_id,
            protocol_version=self._protocol_version,
            server_info=self._server_info,
            redaction=self._redactor.manifest() if self._stamp_manifest else None,
            messages=list(self._messages),
        )

    def append_to(self, cassette: Cassette) -> Cassette:
        """Return ``cassette`` with the buffered session added at its end.

        Every client numbers its requests from the start, so two sessions share
        numbers, while every reader of a cassette finds an answer by its number. The
        added messages therefore get numbers the cassette does not use yet, on the
        message and in its payload (replay sends a server request as recorded).

        Args:
            cassette: The recording this session is collected into; not changed.
        """
        merged = list(cassette.messages)
        used = [m.msg_id for m in merged if isinstance(m.msg_id, int)]
        fresh = itertools.count(max(used, default=0) + 1)
        numbers: dict[tuple[Sender, int | None, str | int], int] = {}

        def renumbered(asker: Sender, exchange: int | None, old: str | int) -> int:
            # Client and server number their requests independently. The HTTP exchange
            # keeps two agents of one collecting server apart.
            key = (asker, exchange, old)
            if key not in numbers:
                numbers[key] = next(fresh)
            return numbers[key]

        for msg in self._messages:
            update: dict[str, Any] = {"seq": len(merged)}
            payload = msg.payload
            if msg.msg_id is not None and isinstance(payload, dict):
                asker: Sender = msg.sender
                if msg.kind == "response":
                    asker = "server" if msg.sender == "client" else "client"
                new_id = renumbered(asker, msg.exchange, msg.msg_id)
                update |= {"msg_id": new_id, "payload": {**payload, "id": new_id}}
            elif msg.method == "notifications/cancelled" and isinstance(payload, dict):
                params = payload.get("params")
                if isinstance(params, dict) and isinstance(
                    params.get("requestId"), str | int
                ):
                    new_id = renumbered(msg.sender, msg.exchange, params["requestId"])
                    update["payload"] = {
                        **payload,
                        "params": {**params, "requestId": new_id},
                    }
            merged.append(msg.model_copy(update=update))
        return cassette.model_copy(update={"messages": merged})

    @property
    def message_count(self) -> int:
        """Number of messages captured so far."""
        return len(self._messages)

    def warn_unrecognized(self) -> None:
        """Warn once, with counts, about messages that are not JSON-RPC.

        Called at finalize. A count covers the whole session, where a warning latched on
        the first such line said nothing about how many followed.
        """
        total = self._raw_count + self._unclassified_count
        if total:
            warnings.warn(
                f"mcp-cassette: {total} wire message(s) were not JSON-RPC and are "
                f"never replayed: {self._raw_count} recorded as kind='raw', "
                f"{self._unclassified_count} as kind='unclassified'",
                stacklevel=2,
            )

    def _append(
        self,
        sender: Sender,
        kind: str,
        method: str | None,
        msg_id: str | int | None,
        payload: dict[str, Any] | str,
        offset_ms: int,
        exchange: int | None = None,
        channel: Channel | None = None,
    ) -> None:
        redacted_payload, changed = self._redactor.apply_to_payload(payload, sender)
        self._messages.append(
            Message(
                seq=self._seq,
                t_offset_ms=offset_ms,
                sender=sender,
                kind=kind,  # type: ignore[arg-type]  # validated by pydantic Literal
                method=method,
                msg_id=msg_id,
                payload=redacted_payload,
                redacted=changed,
                exchange=exchange,
                channel=channel,
            )
        )
        self._seq += 1

    def _try_decode(self, text: str) -> dict[str, Any] | None:
        try:
            decoded = json.loads(text)
        except json.JSONDecodeError:
            return None
        if not isinstance(decoded, dict):
            return None
        return decoded

    def _watch_initialize(
        self,
        sender: Sender,
        kind: str,
        method: str | None,
        msg_id: str | int | None,
        obj: dict[str, Any],
    ) -> None:
        if sender == "client" and kind == "request" and method == "initialize":
            self._initialize_request_id = msg_id
            return
        if (
            sender == "server"
            and kind == "response"
            and self._initialize_request_id is not None
            and msg_id == self._initialize_request_id
        ):
            result = obj.get("result")
            if isinstance(result, dict):
                pv = result.get("protocolVersion")
                if isinstance(pv, str):
                    self._protocol_version = pv
                info = result.get("serverInfo")
                if isinstance(info, dict) and "name" in info and "version" in info:
                    self._server_info = ServerInfo(
                        name=str(info["name"]), version=str(info["version"])
                    )
