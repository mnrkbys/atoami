# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""An integer argument of an ad-hoc job also accepts hexadecimal (ADR-0173, BRF-009).

The request is read into integers before any check, so ``job.json``, the access log and the result carry the
integer and a value written two ways is one request.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from atoami.core import adhoc_jobs
from atoami.mcp import adhoc_derivation, adhoc_memory
from atoami.mcp.adhoc_catalog import ANALYSIS, declaration
from atoami.runners.files import floss
from atoami.runners.memory.adhoc import AdhocParamError, validate_args
from tests import test_carve_range as carve_tests
from tests.test_mcp_adhoc_derivation import (
    ARTIFACT_ID,
    CASE_ID,
    DUMPFILES,
    HOST_ID,
    PEDUMP,
    VADINFO,
    _arguments,
    _start,
)
from tests.test_mcp_adhoc_memory import _access_rows, _dispatched, _failure, _memory_case, _spawn_with

if TYPE_CHECKING:
    from pathlib import Path

ADDRESS = 0x1C69D8D1070


def _read(args: dict[str, Any], specs: Any) -> dict[str, Any]:  # noqa: ANN401 -- a table row of either allowlist
    request = {"args": args}
    adhoc_memory.with_hex_integers_read(specs, request)
    return request["args"]


@pytest.mark.parametrize(
    ("plugin", "spelled", "integers"),
    [
        (PEDUMP, {"base": "0x1c69d8d1070", "pid": ["0x1e90"]}, {"base": ADDRESS, "pid": [0x1E90]}),
        (DUMPFILES, {"virtaddr": ["0X1C69D8D1070", ADDRESS]}, {"virtaddr": [ADDRESS, ADDRESS]}),
        (VADINFO, {"pid": "0x1e90", "address": "0x1c69d8d1070"}, {"pid": 0x1E90, "address": ADDRESS}),
    ],
)
def test_a_dump_request_in_hex_is_the_same_request_as_in_integers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plugin: str, spelled: dict[str, Any], integers: dict[str, Any]
) -> None:
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "start")

    result = _start(context, _arguments(plugin, spelled))

    assert adhoc_jobs.read_job(case_dir, result.operation_id)["args"] == integers
    (row,) = _access_rows(case_dir)
    assert row["args"]["args"] == integers


def test_an_analysis_request_in_hex_records_integers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "start")
    arguments = {"case_id": CASE_ID, "host_id": HOST_ID, "artifact_id": ARTIFACT_ID, "tool": "pe_headers.PEHeaders", "args": {"pid": ["0x1e90", 4]}}

    result = _dispatched(adhoc_memory.START_MEMORY_PLUGIN_TOOL, context, arguments)

    assert adhoc_jobs.read_job(case_dir, result.operation_id)["args"] == {"pid": [0x1E90, 4]}
    assert _access_rows(case_dir)[0]["args"]["args"] == {"pid": [0x1E90, 4]}


@pytest.mark.parametrize("value", ["10", "1c69", "0x", "0x" + "1" * 17, "0x1g", " 0x10", "-0x10"])
def test_what_is_not_a_hex_integer_is_refused_as_not_an_integer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    context, case_dir = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "start")

    failure = _failure(lambda: _start(context, _arguments(PEDUMP, {"base": value, "pid": [4]})))

    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert failure.error_object.details["field"] == "base"
    assert adhoc_jobs._job_directories(case_dir) == []  # noqa: SLF001


def test_the_range_is_checked_on_the_integer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, _ = _memory_case(tmp_path)
    _spawn_with(monkeypatch, "start")
    failure = _failure(lambda: _start(context, _arguments(PEDUMP, {"base": 4096, "pid": ["0x100000000"]})))
    assert (failure.error_object.error_code, failure.error_object.details["field"]) == ("E_ADHOC_PARAM_INVALID", "pid[0]")


def test_a_file_tool_integer_is_read_and_checked_like_the_others() -> None:
    specs = declaration(ANALYSIS, "floss.strings").args  # type: ignore[union-attr]
    assert _read({"min_length": "0x10"}, specs) == {"min_length": 16}
    floss.validate_args("floss.strings", _read({"min_length": "0x10"}, specs))
    with pytest.raises(AdhocParamError) as refused:
        floss.validate_args("floss.strings", _read({"min_length": "0x1c69d8d1070"}, specs))
    assert refused.value.field == "min_length"
    # a string argument that merely looks like hex is left as it is
    assert _read({"format": "0x10"}, specs) == {"format": "0x10"}


def test_the_plugin_table_refuses_a_hex_string_that_was_not_read() -> None:
    with pytest.raises(AdhocParamError):
        validate_args("windows.memmap.Memmap", {"pid": "0x10"})


def test_carve_range_takes_hex_offset_and_length(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _ = carve_tests._case(tmp_path)  # noqa: SLF001
    _spawn_with(monkeypatch, "idle")

    operation_id = carve_tests._start(context, args={"offset": "0x10", "length": "0x64"}).operation_id  # noqa: SLF001

    assert adhoc_jobs.read_job(case_dir, operation_id)["args"] == {"offset": 16, "length": 100}
    assert carve_tests._access_rows(case_dir)[0]["args"]["args"] == {"offset": 16, "length": 100}  # noqa: SLF001


def test_carve_range_checks_the_range_on_the_integers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context, case_dir, _ = carve_tests._case(tmp_path)  # noqa: SLF001
    _spawn_with(monkeypatch, "idle")
    failure = _failure(lambda: carve_tests._start(context, args={"offset": "0x0", "length": "0x10000"}))  # noqa: SLF001
    assert failure.error_object.error_code == "E_ADHOC_PARAM_INVALID"
    assert carve_tests._nothing_accepted(case_dir)  # noqa: SLF001


@pytest.mark.parametrize("tool", [adhoc_memory.START_MEMORY_PLUGIN_TOOL, adhoc_derivation.START_ADHOC_DERIVATION_TOOL])
def test_both_start_tools_open_their_args_description_with_the_hex_sentence(tool: Any) -> None:  # noqa: ANN401
    assert tool.properties["args"]["description"].startswith(adhoc_memory.HEX_INTEGER_NOTE.rstrip())
    assert adhoc_memory.HEX_INTEGER_NOTE.startswith("integer の引数は整数か `0x` で始まる16進の文字列")  # noqa: RUF001 -- the catalog's own words


def test_a_strings_position_reads_its_file_offset_and_leaves_its_file_name() -> None:
    """The position of a ``string_mappings`` entry is a number inside an object, which the plain kinds do not reach."""
    from atoami.runners.memory.adhoc import PLUGINS  # noqa: PLC0415 -- used by this test only

    specs = PLUGINS["string_mappings.StringMappings"]
    args = _read({"strings": [{"file": "0x10", "file_offset": "0x10"}, {"file": "a.raw", "file_offset": 32}], "pid": ["0x4"]}, specs)
    assert args == {"strings": [{"file": "0x10", "file_offset": 16}, {"file": "a.raw", "file_offset": 32}], "pid": [4]}
    validate_args("string_mappings.StringMappings", args)
    too_big = _read({"strings": [{"file": "a.raw", "file_offset": "0xffffffffffffffff"}]}, specs)
    with pytest.raises(AdhocParamError) as refused:
        validate_args("string_mappings.StringMappings", too_big)
    assert refused.value.field.startswith("strings")
