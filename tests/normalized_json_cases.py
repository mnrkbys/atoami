# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The normalized.sqlite files whose compatibility JSON export is pinned byte for byte.

``tests/fixtures/normalized_json/<case>.json`` holds what the export wrote, from the code before it was made
incremental (docs/design/14-quality-and-ops.md MEM-004). Each case builds one database; a test exports it and
compares the bytes with the fixture.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from atoami.runners.base import RunContext
from atoami.runners.evtx.evtx_dump import EvtxDumpRunner
from atoami.runners.prefetch.scca import SccaPrefetchRunner
from atoami.runners.registry.amcache_parser import AmcacheParserChildTableRunner
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    from collections.abc import Callable

    from atoami.runners.base import BaseRunner


def _context(capability: str, artifact_type: ArtifactType) -> RunContext:
    return RunContext(host_id="host-1", artifact_id="art-001", artifact_type=artifact_type, capability=capability, output_dir=Path())


def event_timeline_rows() -> list[dict[str, object]]:
    """Rows with text that stresses the encoder: non-ASCII, escapes, control characters, nested and empty JSON, a second source."""
    base = {"_host_id": "host-1", "_artifact_id": "art-001", "_source": "EvtxDumpRunner", "action": None, "source_file": "Security.evtx"}
    return [
        {
            **base,
            "timestamp": "2026-05-01T12:00:00.123456Z",
            "timestamp_unix_ms": 1777636800123,
            "level": "information",
            "channel": "Security",
            "event_id": 4688,
            "record_id": 10,
            "computer": "WS-01.例え.example",
            "details": {
                "EventData": {
                    "CommandLine": 'cmd /c "echo \\ \u00e9 \u65e5\u672c\u8a9e \U0001f600" \t\n',
                    "Empty": {},
                    "List": [],
                    "Nested": [1, 2.5, None, True, {"k": ["v"]}],
                }
            },
        },
        {
            **base,
            "timestamp": "2026-05-01T12:00:01Z",
            "timestamp_unix_ms": 1777636801000,
            "event_id": 4624,
            "record_id": 11,
            "details": None,
            "process_id": 500,
        },
        {
            **base,
            "timestamp": "2026-05-01T12:00:02Z",
            "timestamp_unix_ms": 1777636802000,
            "event_id": 1,
            "record_id": 12,
            "details": {"control": "\u0001\u001f\u007f"},
        },
        {
            **base,
            "_source": "HayabusaRunner",
            "action": "rule",
            "timestamp": "2026-05-01T12:00:03Z",
            "timestamp_unix_ms": 1777636803000,
            "event_id": 4688,
            "rule_title": "Susp. \u00e9",
            "rule_id": "rule-4688",
            "details": {"Details": "x"},
        },
    ]


def _event_timeline(db_path: Path) -> type[BaseRunner]:
    EvtxDumpRunner().merge_normalized_records(
        db_path, "event_timeline", event_timeline_rows(), _context("event_timeline", ArtifactType.EVTX_DIR), return_records=False
    )
    return EvtxDumpRunner


def _event_timeline_empty(db_path: Path) -> type[BaseRunner]:
    EvtxDumpRunner().merge_normalized_records(db_path, "event_timeline", [], _context("event_timeline", ArtifactType.EVTX_DIR), return_records=False)
    return EvtxDumpRunner


def _amcache(db_path: Path) -> type[BaseRunner]:
    base = {"_host_id": "host-1", "_artifact_id": "art-001", "_source": "AmcacheParserChildTableRunner", "source_file": "Amcache.hve"}
    rows = [
        {
            **base,
            "row_index": 0,
            "is_associated": 0,
            "full_path": "C:\\Windows\\System32\\cmd.exe",
            "events": [(None, "2026-04-15T01:29:30Z", "file_key_last_write_timestamp"), (None, "2026-01-02T03:04:05Z", "link_date")],
            "size": 289792,
            "is_os_component": 1,
            "product_name": "Microsoft\u00ae Windows\u00ae",
            "sha1": "abc",
            "details": {},
        },
        {
            **base,
            "row_index": 0,
            "is_associated": 1,
            "full_path": "D:\\tools\\\u30c4\u30fc\u30eb.exe",
            "events": [(None, "2026-04-16T00:00:00Z", "file_key_last_write_timestamp")],
            "size": None,
            "is_os_component": 0,
            "details": {"unconvertible_columns": {"Usn": "abc"}},
        },
    ]
    AmcacheParserChildTableRunner()._merge_records(  # noqa: SLF001 -- the merge the Runner's own run performs
        normalized_db_path=db_path, incoming=rows, context=_context("amcache_file_entries", ArtifactType.AMCACHE_DIR)
    )
    return AmcacheParserChildTableRunner


def _prefetch_records() -> list[dict[str, object]]:
    base = {"_source": "PECmdRunner", "_artifact_id": "art-001", "_host_id": "host-1"}
    return [
        {
            **base,
            "executable_name": "CMD.EXE",
            "pf_hash": "ABCD1234",
            "size": 12345,
            "run_count": 5,
            "source_file": "C:/Windows/Prefetch/CMD.EXE-ABCD1234.pf",
            "files_loaded": ["\\VOLUME{1}\\WINDOWS\\SYSTEM32\\NTDLL.DLL", "\\VOLUME{1}\\USERS\\\u30e6\u30fc\u30b6\u30fc\\X.DLL"],
            "directories": ["\\VOLUME{1}\\WINDOWS"],
            "execution_timestamps": [("2026-04-15T01:29:30Z", "last_run"), ("2026-04-14T10:00:00Z", "previous_run_0")],
            "details": '{"Version":30,"Note":"\u00e9"}',
        },
        {
            **base,
            "executable_name": "NOTEPAD.EXE",
            "pf_hash": "EEEE0001",
            "size": 1,
            "run_count": 1,
            "source_file": "n.pf",
            "files_loaded": [],
            "execution_timestamps": [("2026-04-16T00:00:00Z", "last_run")],
        },
    ]


def _prefetch(db_path: Path) -> type[BaseRunner]:
    SccaPrefetchRunner()._merge_records(  # noqa: SLF001 -- the merge the Runner's own run performs
        normalized_db_path=db_path,
        incoming=_prefetch_records(),
        context=_context("prefetch_execution", ArtifactType.PREFETCH_DIR),
    )
    return SccaPrefetchRunner


def _prefetch_empty(db_path: Path) -> type[BaseRunner]:
    SccaPrefetchRunner()._merge_records(normalized_db_path=db_path, incoming=[], context=_context("prefetch_execution", ArtifactType.PREFETCH_DIR))  # noqa: SLF001
    return SccaPrefetchRunner


#: Case name -> builder of that case's database, returning the Runner class that exports it.
CASES: dict[str, Callable[[Path], type[BaseRunner]]] = {
    "event_timeline": _event_timeline,
    "event_timeline_empty": _event_timeline_empty,
    "amcache_file_entries": _amcache,
    "prefetch_execution": _prefetch,
    "prefetch_execution_empty": _prefetch_empty,
}
