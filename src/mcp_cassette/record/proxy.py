"""Transparent stdio recording proxy.

Sits between an MCP client and a real MCP server on stdio, forwarding newline-delimited
JSON-RPC verbatim in both directions while a :class:`SessionRecorder` taps the traffic.
On any shutdown path the captured session is finalized into a valid cassette.
"""

from __future__ import annotations

import os
import signal
import sys
from collections.abc import Callable, Sequence
from typing import NoReturn

import anyio
from anyio.abc import ByteReceiveStream, ByteSendStream, Process

from .._stdio import stderr_stream, stdin_stream, stdout_stream
from ..cassette import Cassette, RedactionRule, SaltMode
from ..redaction.redactor import build_redactor
from ..report import write_report as _write_report
from ..session.claim import ClaimFile
from . import checkpoint
from .checkpoint import DEFAULT_CHECKPOINT_INTERVAL
from .pump import pump_lines
from .recorder import SessionRecorder


async def exit_on_server_death(
    process: Process, finalize: Callable[[], None]
) -> NoReturn:
    """Finalize the session and hard-exit with the server's own exit code.

    Called when the wrapped server closes stdout while the client still holds our
    stdin open — the agent is alive and waiting, but there is nothing left to proxy.
    The exit has to be hard for the same reason the interrupt path's does: the client
    stdin read is parked in an anyio ``FileReadStream`` worker thread, which is
    un-cancellable *and* non-daemon, so neither cancelling the task group nor
    returning from ``anyio.run`` can get past it — the interpreter would join that
    blocked thread at exit and hang forever. Persist what was captured, then leave
    without unwinding; the thread dies with the process.

    Args:
        process: The dead (or dying) server process, awaited for its exit code.
        finalize: The caller's finalize step, run before exiting.
    """
    with anyio.CancelScope(shield=True):
        code = await process.wait()
    finalize()
    # Windows reports a crash as an unsigned number (0xC0000005) that os._exit refuses.
    # The same bits as a signed number come out as that code again.
    os._exit(code - 2**32 if code > 0x7FFFFFFF else code)


class StdioRecordingProxy:
    """Record a live MCP stdio session into a cassette.

    The proxy spawns ``server_cmd`` and runs three concurrent pumps in one anyio task
    group: client stdin to server stdin, server stdout to client stdout, and server
    stderr to our stderr (stderr is never swallowed — dropping it hides server logs and
    can deadlock a server whose stderr pipe buffer fills).
    """

    def __init__(
        self,
        server_cmd: list[str],
        cassette_path: str,
        redaction: list[RedactionRule] | None = None,
        include_default_redactions: bool = True,
        report_path: str | None = None,
        checkpoint_interval: float | None = DEFAULT_CHECKPOINT_INTERVAL,
        pii_packs: Sequence[str | os.PathLike[str]] = (),
        redact_profile: str | None = None,
        salt_mode: SaltMode = "stable",
        claim: ClaimFile | None = None,
    ) -> None:
        """Initialize the proxy.

        Args:
            server_cmd: The real server command and its arguments.
            cassette_path: Where the recorded cassette is written on shutdown.
            redaction: Additional redaction rules beyond the defaults.
            include_default_redactions: Whether to include the default structural
                rules and the bundled PII packs.
            report_path: Optional path to write a JSON session report (message count),
                used by the pytest fixture to detect empty recordings across processes.
            checkpoint_interval: Seconds between crash-safety checkpoints to
                ``<cassette>.partial``; ``None`` or non-positive disables them.
            pii_packs: Extra redaction pack files.
            redact_profile: Profile name stamped on the redaction manifest.
            salt_mode: ``stable`` or ``env`` pseudonym keying.
            claim: The single-writer claim held for ``cassette_path``, released at
                the end of every finalize path — including the ones that hard-exit.

        Raises:
            ValueError: On a malformed redaction pack or an unset env salt.
            OSError: If a redaction pack cannot be read.
        """
        self.server_cmd = server_cmd
        self.cassette_path = cassette_path
        self.report_path = report_path
        self.checkpoint_interval = checkpoint_interval
        self.claim = claim
        self._recorder = SessionRecorder(
            redactor=build_redactor(
                redaction or [],
                include_defaults=include_default_redactions,
                pii_packs=pii_packs,
                profile=redact_profile,
                salt_mode=salt_mode,
            )
        )
        self._signal_received = False
        self._client_eof = False

    def run(self) -> int:
        """Run the proxy to completion, returning a process exit code."""
        return anyio.run(self._arun)

    async def _arun(self) -> int:
        exit_code = 0
        try:
            async with await anyio.open_process(self.server_cmd) as process:
                assert process.stdin is not None
                assert process.stdout is not None
                assert process.stderr is not None
                client_in = stdin_stream()
                client_out = stdout_stream()
                our_err = stderr_stream()
                async with anyio.create_task_group() as tg:
                    tg.start_soon(self._watch_signals, process)
                    tg.start_soon(self._client_to_server, client_in, process.stdin)
                    tg.start_soon(
                        self._server_to_client,
                        process.stdout,
                        client_out,
                        tg.cancel_scope,
                        process,
                    )
                    tg.start_soon(self._forward_stderr, process.stderr, our_err)
                    tg.start_soon(
                        checkpoint.run,
                        self.checkpoint_interval,
                        self._snapshot,
                        self.cassette_path,
                    )
                await process.wait()
                exit_code = process.returncode or 0
        finally:
            # Reached only on the normal (server-EOF) path; an interrupt hard-exits
            # from the signal watcher before unwinding here (see _interrupt_shutdown).
            self._finalize()
        return exit_code

    async def _client_to_server(
        self, source: ByteReceiveStream, dest: ByteSendStream
    ) -> None:
        await pump_lines(
            source, dest, tap=lambda line: self._recorder.on_line("client", line)
        )
        self._client_eof = True
        await dest.aclose()  # forward EOF so the server can shut down

    async def _server_to_client(
        self,
        source: ByteReceiveStream,
        dest: ByteSendStream,
        cancel_scope: anyio.CancelScope,
        process: Process,
    ) -> None:
        await pump_lines(
            source, dest, tap=lambda line: self._recorder.on_line("server", line)
        )
        # Server closed stdout -> session over. How we end it depends on whether the
        # client is still holding stdin: cancelling is only safe once that read has
        # already finished (see exit_on_server_death).
        if self._client_eof:
            cancel_scope.cancel()
            return
        await process.wait()
        if self._signal_received:
            # Ctrl+Break reached the server too, and it died before the watcher looked.
            self._interrupt_shutdown(process)
        else:
            await exit_on_server_death(process, self._finalize)

    async def _forward_stderr(
        self, source: ByteReceiveStream, dest: ByteSendStream
    ) -> None:
        await pump_lines(source, dest, tap=None)

    async def _watch_signals(self, process: Process) -> None:
        try:
            with anyio.open_signal_receiver(signal.SIGINT, signal.SIGTERM) as signals:
                async for _ in signals:
                    self._interrupt_shutdown(process)
                    return
        except (NotImplementedError, ValueError):
            # asyncio has no add_signal_handler on Windows; fall back to a plain
            # signal.signal handler that we poll from the loop.
            await self._watch_signals_windows(process)

    async def _watch_signals_windows(self, process: Process) -> None:
        # Install a stdlib handler for SIGINT and SIGBREAK (Ctrl+C / Ctrl+Break) that
        # flips a flag; overriding SIGBREAK also pre-empts the OS default abrupt
        # termination (STATUS_CONTROL_C_EXIT) so we get to shut down on our terms.
        self._signal_received = False

        def _handler(signum: int, frame: object) -> None:
            self._signal_received = True

        installed = False
        for name in ("SIGINT", "SIGBREAK"):
            sig = getattr(signal, name, None)
            if sig is None:
                continue
            try:
                signal.signal(sig, _handler)
                installed = True
            except (ValueError, OSError):
                # Not the main thread; can't install a handler here.
                pass
        if not installed:
            # No graceful-interrupt path available; rely on EOF-driven shutdown.
            await anyio.sleep_forever()
        while not self._signal_received:
            await anyio.sleep(0.1)
        self._interrupt_shutdown(process)

    def _interrupt_shutdown(self, process: Process) -> None:
        """Terminate the child, finalize the cassette, and hard-exit with code 130.

        The client's stdin read runs in an un-cancellable worker thread on every
        platform (anyio ``FileReadStream`` reads via a worker thread), so a targeted
        SIGINT/SIGTERM cannot interrupt it and a task-group unwind would hang waiting
        on it. Stop the child so its pipes close, persist whatever was captured, then
        exit without joining that thread — it dies with the process.

        Args:
            process: The spawned server process to terminate.
        """
        with anyio.CancelScope(shield=True):
            try:
                process.terminate()
            except (ProcessLookupError, OSError):
                pass
        self._finalize()
        os._exit(130)

    def _snapshot(self) -> Cassette | None:
        # None for a session that captured nothing, so no file exists for it — a
        # checkpoint is skipped and _finalize writes nothing. An empty cassette cannot
        # replay anything, and in `once` mode its mere existence would send every later
        # run down the replay branch, so a mis-wired first run could never re-record
        # itself.
        if self._recorder.message_count == 0:
            return None
        return self._recorder.build()

    def _finalize(self) -> None:
        self._recorder.warn_unrecognized()
        cassette = self._snapshot()
        if cassette is not None:
            cassette.save(self.cassette_path)
        else:
            # Say it, or the CLI's most common first-run mistake is invisible:
            # `record` returns the wrapped server's exit code, and a server that
            # started and stopped cleanly returns 0, so a session nothing ever drove
            # looks exactly like a successful one — right down to the absent file the
            # user is not looking for yet. The fixture door already fails loudly here
            # (`session.py` raises on an empty recording); this is the same fact on
            # the door that has no test to fail.
            sys.stderr.write(
                "mcp-cassette record: captured zero messages, so no cassette was "
                f"written to {self.cassette_path}. Nothing drove the proxy: its "
                "stdin is the client's, so point your agent at this command, or "
                "pipe JSON-RPC lines into it.\n"
            )
            sys.stderr.flush()
        checkpoint.discard(self.cassette_path)
        if self.report_path is not None:
            _write_report(self.report_path, {"messages": self._recorder.message_count})
        # Every path that reaches os._exit runs _finalize first, and os._exit skips
        # finally blocks — so the claim is released here, not by a context manager.
        if self.claim is not None:
            self.claim.release()
