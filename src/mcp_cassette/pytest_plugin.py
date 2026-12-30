"""pytest plugin: the ``mcp_cassette`` fixture, marker, and ini options.

Registered via the ``pytest11`` entry point. Importing this module without pytest
installed is guarded so the core library never hard-depends on pytest.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .cassette import REMOVED_SETTINGS, MatchConfig, PaceConfig, removed_setting
from .matchers import answers_text
from .report import read_report
from .session import (
    CassetteError,
    CassetteSession,
    Mode,
    _validate_mode,
    resolve_mode,
)

try:
    import pytest
except ImportError:  # pragma: no cover - pytest is a test-only extra
    pytest = None  # type: ignore[assignment]

if TYPE_CHECKING:
    from collections.abc import Generator

    from _pytest.config import Config
    from _pytest.config.argparsing import Parser
    from _pytest.fixtures import FixtureRequest
    from _pytest.nodes import Item
    from _pytest.reports import TestReport
    from _pytest.runner import CallInfo

_SANITIZE = re.compile(r"[^A-Za-z0-9_.-]+")
_MARKER_NAMES = (
    "mode",
    "cassette",
    "matcher",
    "on_unmatched",
    "rewrite_protocol_version",
    "pace",
    "pace_scale",
    "pace_cap_ms",
    "pii_packs",
)


def pytest_addoption(parser: Parser) -> None:
    """Register ini options for cassette mode and directory."""
    parser.addini(
        "mcp_cassette_mode",
        help="Default record mode: once|none|all|new_episodes.",
        default="once",
    )
    parser.addini(
        "mcp_cassette_dir",
        help="Base directory for cassettes (default: tests/cassettes).",
        default="",
    )


def pytest_configure(config: Config) -> None:
    """Register the ``mcp_cassette`` marker."""
    config.addinivalue_line(
        "markers",
        f"mcp_cassette({', '.join(f'{name}=' for name in _MARKER_NAMES)}): "
        "configure the mcp_cassette fixture.",
    )


def _check_names(marker_kwargs: dict[str, Any]) -> None:
    """Refuse a marker argument that nothing reads, removed or misspelled."""
    for name in marker_kwargs:
        if name in REMOVED_SETTINGS:
            raise CassetteError(removed_setting(name))
        if name not in _MARKER_NAMES:
            raise CassetteError(
                f"unknown mcp_cassette marker argument '{name}' "
                f"(valid: {', '.join(_MARKER_NAMES)})"
            )


def _resolve_mode(marker_kwargs: dict[str, Any], config: Config) -> Mode:
    # Precedence: env var > marker > ini > "once". Env is read here, at fixture setup
    # time, and nothing is cached module-level, so monkeypatch-set env behaves. What
    # counts as a valid mode is delegated to session.resolve_mode so the fixture and
    # the library door cannot drift; only the tier names are local.
    if os.environ.get("MCP_CASSETTE_MODE"):
        return resolve_mode()
    if "mode" in marker_kwargs:
        return _validate_mode(marker_kwargs["mode"], "marker mode=")
    return _validate_mode(
        str(config.getini("mcp_cassette_mode")) or "once", "ini mcp_cassette_mode"
    )


def _cassette_path(request: FixtureRequest, marker_kwargs: dict[str, Any]) -> Path:
    if "cassette" in marker_kwargs:
        return Path(marker_kwargs["cassette"])
    base_ini = str(request.config.getini("mcp_cassette_dir"))
    root = Path(request.config.rootpath)
    # A relative ini value resolves against rootpath, never the cwd: cassettes are
    # committed next to the tests, so the same run must find them whether pytest was
    # invoked from the repo root or a subdirectory. An absolute value wins as written.
    base = root / base_ini if base_ini else root / "tests" / "cassettes"
    # node.path, not node.fspath: the legacy py.path attribute exists only while the
    # deprecated `legacypath` plugin is loaded, so `-p no:legacypath` broke the fixture.
    module: str = request.node.path.stem
    node_name = _SANITIZE.sub("_", request.node.name)
    return base / module / f"{node_name}.mcp.json"


def _match_config(marker_kwargs: dict[str, Any], root: Path) -> MatchConfig:
    matcher = marker_kwargs.get("matcher")
    return MatchConfig(
        # Against rootpath, as mcp_cassette_dir: the file is committed with the tests.
        matcher=None if matcher is None else root / matcher,
        on_unmatched=marker_kwargs.get("on_unmatched", "stop"),
        rewrite_protocol_version=bool(
            marker_kwargs.get("rewrite_protocol_version", False)
        ),
    )


def _pace_config(marker_kwargs: dict[str, Any]) -> PaceConfig | None:
    if "pace" not in marker_kwargs:
        return None
    return PaceConfig(
        mode=marker_kwargs["pace"],
        scale=float(marker_kwargs.get("pace_scale", 1.0)),
        cap_ms=int(marker_kwargs.get("pace_cap_ms", 5000)),
    )


if pytest is not None:  # pragma: no branch — pytest is always present in the test env
    _FAILED = pytest.StashKey[bool]()

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(
        item: Item, call: CallInfo[None]
    ) -> Generator[None, TestReport, TestReport]:
        """Record whether the test body failed, for the fixture's teardown."""
        report = yield
        if report.when == "call" and report.failed:
            item.stash[_FAILED] = True
        return report

    @pytest.fixture
    def mcp_cassette(request: FixtureRequest, tmp_path: Path) -> Any:
        """Provide a :class:`CassetteSession` for the test, finalized on teardown.

        First run records through the proxy; every run after replays offline. On
        teardown the session report is checked and the test fails on an empty recording
        or any replay miss — unless the test body already failed, in which case the
        session is only closed, so its own failure is what the report shows.
        """
        marker = request.node.get_closest_marker("mcp_cassette")
        marker_kwargs: dict[str, Any] = dict(marker.kwargs) if marker else {}
        _check_names(marker_kwargs)
        mode = _resolve_mode(marker_kwargs, request.config)
        cassette_path = _cassette_path(request, marker_kwargs)
        report_path = tmp_path / "mcp_cassette_report.json"
        session = CassetteSession(
            mode=mode,
            cassette_path=cassette_path,
            match=_match_config(marker_kwargs, request.config.rootpath),
            pace=_pace_config(marker_kwargs),
            report_path=report_path,
            pii_packs=list(marker_kwargs.get("pii_packs", [])),
            node_id=request.node.nodeid,
        )
        yield session
        session.close()
        # An agent rarely shows the stderr of its MCP server, so the names of the
        # answers a matcher gave come from the report. A failed test needs them most.
        answers = (read_report(str(report_path)) or {}).get("matcher_answers")
        if answers:
            print(f"mcp-cassette: {answers_text(session.match.matcher, answers)}")
        # When the test already failed on its own terms, a teardown ERROR on top of
        # the FAILED only buries it. Matches use_cassette, which skips the report
        # checks when its block raised.
        if not request.node.stash.get(_FAILED, False):
            session.finalize()
