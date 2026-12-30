"""Cassette schema and file I/O.

Defines the pydantic v2 models that make up a cassette — the structured, diffable,
committable record of an MCP stdio session — plus atomic load/save and the redaction
rules applied at record time. The schema is message-generic: every JSON-RPC message is
captured verbatim whatever its method.
"""

from __future__ import annotations

import copy
import fnmatch
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

FORMAT_VERSION = 3
"""Current on-disk cassette format version. Bumped only on breaking schema changes.

Version 2 widens version 1 with optional-with-defaults fields only (HTTP transport
metadata). Version 3 adds the optional redaction manifest and the ``unclassified``
message kind, which a v2 reader does not know — a forward-compatibility break only:
v1 and v2 cassettes still load unchanged, and new recordings always write 3.
"""

Sender = Literal["client", "server"]
MessageKind = Literal["request", "response", "notification", "raw", "unclassified"]
SaltMode = Literal["stable", "env"]
Transport = Literal["stdio", "http"]
Channel = Literal["post", "get"]
FaultType = Literal["delay", "timeout", "error", "malformed", "disconnect"]
MalformedStrategy = Literal["truncate", "not_json", "wrong_id"]


class ServerInfo(BaseModel):
    """Server identity extracted from the ``initialize`` result."""

    name: str
    version: str


class Message(BaseModel):
    """A single JSON-RPC message captured on the wire.

    Attributes:
        seq: Zero-based session-ordering index, strictly increasing.
        t_offset_ms: Milliseconds from proxy start (monotonic clock).
        sender: Which side of the transport emitted the message.
        kind: JSON-RPC shape classification.
        method: The JSON-RPC ``method`` if present.
        msg_id: The JSON-RPC ``id`` if present.
        payload: Verbatim decoded JSON object, or the raw line (``str``) for
            ``kind == "raw"``. An ``unclassified`` message decoded to an object
            carrying neither ``method`` nor ``id`` and keeps that object, so
            structural redaction still has keys to work with.
        redacted: Whether any redaction rule altered this message's payload.
        exchange: Groups messages that traveled in one HTTP request/response pair
            (``None`` for stdio).
        channel: Which stream carried a server-to-client message over HTTP
            (``None`` for stdio and client-sent messages).
    """

    seq: int
    t_offset_ms: int
    sender: Sender
    kind: MessageKind
    method: str | None = None
    msg_id: str | int | None = None
    payload: dict[str, Any] | str
    redacted: bool = False
    exchange: int | None = None
    channel: Channel | None = None


class PackRef(BaseModel):
    """A redaction pack named by a cassette's manifest.

    Attributes:
        id: The pack's declared id.
        path: The path the pack was loaded from, as given — a human convenience that
            may be stale or absent (``builtin:<id>`` for a bundled pack).
        sha256: Content hash of the pack file; the identity replay resolves by, so a
            moved pack still matches and a modified one deliberately does not.
    """

    id: str
    path: str | None = None
    sha256: str


class RedactionManifest(BaseModel):
    """Evidence of what scrubbed a recording — never the values found, never the salt.

    Attributes:
        profile: The team's name for this redaction setup (``--redact-profile``),
            which ``lint --require-redaction`` gates on.
        backends: Redactor backends that ran, e.g. ``["structural", "regex-pii"]``.
        packs: The redaction packs applied.
        rule_ids: Pack rule ids that were enabled, qualified as ``<pack>/<rule>``.
        salt_mode: ``stable`` (diff-stable pseudonyms) or ``env`` (keyed by
            ``MCP_CASSETTE_REDACT_SALT``).
        applied_at: When the recording was scrubbed.
    """

    profile: str | None = None
    backends: list[str] = Field(default_factory=list)
    packs: list[PackRef] = Field(default_factory=list)
    rule_ids: list[str] = Field(default_factory=list)
    salt_mode: SaltMode = "stable"
    applied_at: datetime


class Cassette(BaseModel):
    """An ordered recording of one MCP session (stdio or Streamable HTTP).

    Attributes:
        server_url: The recorded remote server URL (http only; provenance).
        session_id: The server's recorded ``Mcp-Session-Id`` (http only). Evidence
            only — replay issues its own fresh id and never reuses this one.
        redaction: What scrubbed this recording (``None`` for recordings made before
            v4, whose replay skips the request transform entirely).
    """

    format_version: int = FORMAT_VERSION
    recorded_at: datetime
    transport: Transport = "stdio"
    server_url: str | None = None
    session_id: str | None = None
    protocol_version: str | None = None
    server_info: ServerInfo | None = None
    redaction: RedactionManifest | None = None
    messages: list[Message] = Field(default_factory=list)

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> Cassette:
        """Parse and validate a cassette file.

        Args:
            path: Path to the JSON cassette file.

        Returns:
            The validated :class:`Cassette`.

        Raises:
            UnsupportedFormatVersion: If the file's ``format_version`` is newer than
                this library understands.
            ValueError: If the file is not JSON at all, if the top level is not a JSON
                object, or if ``format_version`` is not an integer. All three are read
                before validation, so they cannot be left to pydantic.
            pydantic.ValidationError: If the file does not match the schema.
        """
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            # A bare JSONDecodeError names neither the file nor what a cassette is,
            # so pointing `serve` at any non-cassette read as "Expecting value:
            # line 1 column 1".
            raise ValueError(
                f"{path} is not a cassette: expected JSON, but parsing failed at "
                f"line {exc.lineno} column {exc.colno} ({exc.msg}). A cassette is "
                f"the JSON file written by 'mcp-cassette record --cassette PATH'."
            ) from exc
        if not isinstance(data, dict):
            raise ValueError(
                f"{path}: cassette must be a JSON object, got {type(data).__name__}"
            )
        version = data.get("format_version", FORMAT_VERSION)
        if not isinstance(version, int):
            raise ValueError(
                f"{path}: format_version must be an integer, got "
                f"{type(version).__name__}"
            )
        if version > FORMAT_VERSION:
            raise UnsupportedFormatVersion(
                f"cassette format_version {version} is newer than supported "
                f"{FORMAT_VERSION}; upgrade mcp-cassette"
            )
        return cls.model_validate(data)

    def save(self, path: str | os.PathLike[str]) -> None:
        """Atomically write the cassette to ``path``.

        Writes to a uniquely named temp file in the destination directory, then
        ``os.replace`` for atomicity. The name is unique per writer because two writers
        sharing one fixed ``.tmp`` name could splice their bytes and promote the
        splice; the directory is the destination's so the rename stays on one
        filesystem. Uses ``indent=2`` with pydantic field order (not ``sort_keys``) so
        diffs are stable and readable.

        Args:
            path: Destination path.
        """
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = self.model_dump(mode="json", exclude_none=False)
        # Every write is the current format, even for a cassette loaded as v1
        # (every widening since is optional-with-defaults, so the content round-trips).
        payload["format_version"] = FORMAT_VERSION
        text = json.dumps(payload, indent=2, ensure_ascii=False)
        fd, tmp_name = tempfile.mkstemp(
            dir=target.parent, prefix=f".{target.name}.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text + "\n")
            os.replace(tmp_name, target)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise


REMOVED_SETTINGS = ("ignore_params", "ordering", "match_on")
"""Comparing settings of 0.5.0, refused by name so that nobody's is ignored."""


def removed_setting(name: str) -> str:
    """The error text for a setting in :data:`REMOVED_SETTINGS`."""
    return (
        f"{name} was removed in 0.6.0, write a matcher: "
        "https://github.com/cheneeheng/mcp-cassette/blob/main/docs/guide/how-to/"
        "HT-12-write-a-matcher.md"
    )


class MatchConfig(BaseModel):
    """How incoming replay requests are matched against recorded messages.

    ``matcher`` is the path of a Python file whose function ``match`` decides which
    recorded answer a request gets. Without one, a request gets the first unused answer
    to an equal request (:func:`~mcp_cassette.exact`).

    ``on_unmatched`` decides what stdio replay does at a request the cassette has no
    answer for: ``stop`` (default) answers it with an error and ends the run there,
    with a divergence report, so a run is never compared past the step where it left
    the recording; ``error`` answers with the error and keeps serving. The HTTP
    transport always behaves as ``error``.
    """

    model_config = ConfigDict(extra="forbid")

    matcher: str | Path | None = None
    on_unmatched: Literal["stop", "error"] = "stop"
    rewrite_protocol_version: bool = False

    @model_validator(mode="before")
    @classmethod
    def _refuse_removed(cls, data: Any) -> Any:
        for name in REMOVED_SETTINGS:
            if isinstance(data, dict) and name in data:
                raise ValueError(removed_setting(name))
        return data


class PaceConfig(BaseModel):
    """Whether and how replay reproduces the recorded inter-message latency.

    Lives beside :class:`MatchConfig` for the same reason: it is replay policy that
    must serialize and cross a process boundary. Off by default — with
    ``mode="none"`` the response path performs no sleep and reads no clock.

    Attributes:
        mode: ``recorded`` replays the recorded ``t_offset_ms`` gaps; ``none``
            (default) answers instantly.
        scale: Multiplier on every recorded gap; must be greater than zero
            (``0`` would be indistinguishable from ``mode="none"`` but reads as a
            mistake, so it is rejected rather than silently accepted).
        cap_ms: Per-gap upper bound in milliseconds; ``0`` means uncapped. The
            default keeps one pathological recorded pause — a 40-second human
            think-time between interactive calls — from looking like a hung CI job.
    """

    mode: Literal["none", "recorded"] = "none"
    scale: float = Field(default=1.0, gt=0)
    cap_ms: int = Field(default=5000, ge=0)


class RedactionRule(BaseModel):
    """A rule scrubbing sensitive values from payloads at record time.

    ``locator`` is either a key-glob (e.g. ``*token*``) matched case-insensitively
    against every dict key at any depth, or a JSON pointer (e.g.
    ``/result/content/0/text``) addressing one location. Key-globs fold ``-`` and
    ``_`` together before matching, so ``*api_key*`` also catches ``X-API-Key``.
    """

    locator: str
    replacement: str = "REDACTED"

    @property
    def is_pointer(self) -> bool:
        """Whether ``locator`` is a JSON pointer rather than a key-glob."""
        return self.locator.startswith("/")

    def apply(self, payload: dict[str, Any] | str) -> dict[str, Any] | str:
        """Return a redacted deep copy of ``payload``.

        Args:
            payload: The message payload (dict for decoded JSON, str for ``raw``).

        Returns:
            A new payload with matching values replaced. ``raw`` string payloads are
            returned unchanged (structural redaction needs keys).
        """
        redacted, _ = self._apply(payload)
        return redacted

    def _apply(
        self, payload: dict[str, Any] | str
    ) -> tuple[dict[str, Any] | str, bool]:
        if isinstance(payload, str):
            return payload, False
        clone = copy.deepcopy(payload)
        if self.is_pointer:
            changed = _redact_pointer(clone, self.locator, self.replacement)
        else:
            changed = _redact_key_glob(clone, self.locator, self.replacement)
        return clone, changed


def default_redaction_rules() -> list[RedactionRule]:
    """The always-on default redaction rule set (key-globs, case-insensitive)."""
    globs = [
        "*token*",
        "*secret*",
        "*password*",
        "*apikey*",
        "*api_key*",
        "authorization",
    ]
    return [RedactionRule(locator=g) for g in globs]


def apply_redactions(
    payload: dict[str, Any] | str, rules: list[RedactionRule]
) -> tuple[dict[str, Any] | str, bool]:
    """Apply every rule in order, reporting whether any changed the payload.

    Args:
        payload: The message payload.
        rules: Redaction rules to apply in sequence.

    Returns:
        ``(redacted_payload, changed)`` where ``changed`` is True if any rule matched.
    """
    if isinstance(payload, str):
        return payload, False
    current: dict[str, Any] = copy.deepcopy(payload)
    changed_any = False
    for rule in rules:
        if rule.is_pointer:
            changed = _redact_pointer(current, rule.locator, rule.replacement)
        else:
            changed = _redact_key_glob(current, rule.locator, rule.replacement)
        changed_any = changed_any or changed
    return current, changed_any


def _fold_key(text: str) -> str:
    # Separator folding: `X-API-Key` and `x_api_key` are one spelling to a glob.
    # Listing hyphen variants would miss every spelling nobody thought of, which on a
    # fail-open surface is the whole problem.
    return text.lower().replace("-", "_")


def _redact_key_glob(value: Any, glob: str, replacement: str) -> bool:
    changed = False
    if isinstance(value, dict):
        for key in list(value.keys()):
            if fnmatch.fnmatch(_fold_key(key), _fold_key(glob)):
                value[key] = replacement
                changed = True
            else:
                changed = _redact_key_glob(value[key], glob, replacement) or changed
    elif isinstance(value, list):
        for item in value:
            changed = _redact_key_glob(item, glob, replacement) or changed
    return changed


def _redact_pointer(root: Any, pointer: str, replacement: str) -> bool:
    tokens = _parse_pointer(pointer)
    if not tokens:
        return False
    parent = root
    for token in tokens[:-1]:
        parent = _pointer_step(parent, token)
        if parent is _MISSING:
            return False
    last = tokens[-1]
    if isinstance(parent, dict) and last in parent:
        parent[last] = replacement
        return True
    if isinstance(parent, list):
        idx = _as_index(last, len(parent))
        if idx is not None:
            parent[idx] = replacement
            return True
    return False


class _Missing:
    pass


_MISSING = _Missing()


def _parse_pointer(pointer: str) -> list[str]:
    if pointer == "":
        return []
    parts = pointer.split("/")[1:]
    return [p.replace("~1", "/").replace("~0", "~") for p in parts]


def _pointer_step(node: Any, token: str) -> Any:
    if isinstance(node, dict):
        return node.get(token, _MISSING)
    if isinstance(node, list):
        idx = _as_index(token, len(node))
        return node[idx] if idx is not None else _MISSING
    return _MISSING


def _as_index(token: str, length: int) -> int | None:
    try:
        idx = int(token)
    except ValueError:
        return None
    if 0 <= idx < length:
        return idx
    return None


class Fault(BaseModel):
    """A single fault applied to a matched request at replay time."""

    target: FaultTarget
    type: FaultType
    params: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def delay(cls, method: str, ms: int, *, nth: int | None = None) -> Fault:
        """Sleep ``ms`` milliseconds, then respond normally."""
        return cls(
            target=FaultTarget(method=method, nth=nth),
            type="delay",
            params={"ms": ms},
        )

    @classmethod
    def timeout(cls, method: str, *, nth: int | None = None) -> Fault:
        """Never respond to the matched request; keep serving others."""
        return cls(target=FaultTarget(method=method, nth=nth), type="timeout")

    @classmethod
    def error(
        cls,
        method: str,
        *,
        code: int = -32603,
        message: str = "mcp-cassette injected error",
        nth: int | None = None,
    ) -> Fault:
        """Replace the recorded response with a JSON-RPC error object."""
        return cls(
            target=FaultTarget(method=method, nth=nth),
            type="error",
            params={"code": code, "message": message},
        )

    @classmethod
    def malformed(
        cls,
        method: str,
        *,
        strategy: MalformedStrategy = "truncate",
        nth: int | None = None,
    ) -> Fault:
        """Emit a corrupted response line per ``strategy``."""
        return cls(
            target=FaultTarget(method=method, nth=nth),
            type="malformed",
            params={"strategy": strategy},
        )

    @classmethod
    def disconnect(
        cls, method: str, *, after_response: bool = False, nth: int | None = None
    ) -> Fault:
        """Close the pipes and exit, simulating server death."""
        return cls(
            target=FaultTarget(method=method, nth=nth),
            type="disconnect",
            params={"after_response": after_response},
        )


class FaultTarget(BaseModel):
    """Which matched requests a fault applies to."""

    method: str
    nth: int | None = None


class FaultOverlay(BaseModel):
    """A sidecar collection of faults applied to a cassette at replay time.

    Recorded cassettes are never mutated; the overlay is a separate object built in
    test code or loaded from a ``<cassette>.faults.json`` sidecar.
    """

    faults: list[Fault] = Field(default_factory=list)

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> FaultOverlay:
        """Load a fault overlay from a JSON sidecar file."""
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.model_validate(data)


class UnsupportedFormatVersion(Exception):  # noqa: N818 — public API name per plan
    """Raised when a cassette's format_version is newer than supported."""


Fault.model_rebuild()
