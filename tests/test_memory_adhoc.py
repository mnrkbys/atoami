# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The ad-hoc Volatility allowlist, its argument checks, argv, and rows (docs/design/14-quality-and-ops.md 14.23 AHM-001 to AHM-005, AHM-014).

An ad-hoc run sends caller-chosen arguments to Volatility against the evidence, so the refusals carry the weight here,
as in 14.7. AHM-001 and the real-CLI half of AHM-005 ask the installed Volatility itself and skip where it is absent.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from atoami.runners.memory import adhoc
from atoami.runners.memory.adhoc import (
    MAX_ADDRESSES,
    MAX_COMMAND_LINE_CHARS,
    MAX_FILE_OFFSET,
    MAX_INTEGER_VALUE,
    MAX_MODULE_BYTES,
    MAX_PID_VALUE,
    MAX_PIDS,
    MAX_STRINGS,
    MAX_STRINGS_ENTRY_BYTES,
    MAX_SYMBOL_BYTES,
    MAX_SYMBOLS,
    PLUGINS,
    AdhocParamError,
    build_adhoc_command,
    command_line_units,
    convert_adhoc_rows,
    validate_args,
    validate_strings_files,
    write_strings_file,
)
from atoami.runners.memory.inputs import MemoryInputs
from atoami.runners.memory.volatility import PLUGIN_DIR
from tests.adhoc_command_line import PESYMBOLS, args_of_length

#: ``tools/`` is set up by ``setup-tools``, not by ``uv sync``, so the reviewed Volatility is there on some machines only.
VOL_BIN_DIR = Path(__file__).resolve().parents[1] / "tools" / "volatility3" / "venv" / "bin"

requires_volatility = pytest.mark.skipif(not (VOL_BIN_DIR / "vol").is_file(), reason="the reviewed Volatility is not installed under tools/")

VOL = Path("/venv/bin/vol")
IMAGE = MemoryInputs(image_path=Path("/evidence/mem.raw"), swap_paths=(None,))
PLUGIN = "windows.memmap.Memmap"

#: The smallest argument set each plugin on the list accepts.
MINIMAL_ARGS: dict[str, dict[str, Any]] = {
    "windows.memmap.Memmap": {"pid": 4},
    "windows.pe_symbols.PESymbols": {"source": "kernel", "module": "ntdll.dll", "symbols": ["NtReadFile"]},
    "string_mappings.StringMappings": {"strings": [{"file": "mem.raw", "file_offset": 4096}]},
    "windows.vadregexscan.VadRegExScan": {"pattern": "cmd\\.exe"},
    "windows.vadyarascan.VadYaraScan": {"yara_string": "cmd.exe"},
    "windows.mftscan.ADS": {},
    "windows.mftscan.MFTScan": {},
    "windows.mftscan.ResidentData": {},
    "pe_headers.PEHeaders": {"pid": [4]},
    "windows.registry.printkey.PrintKey": {},
}

HEADER = {
    "columns": [
        {"name": "Offset(V)", "type": "volatility3.framework.renderers.format_hints.Hex"},
        {"name": "Action", "type": "builtins.str"},
        {"name": "CreatedTime", "type": "datetime.datetime"},
        {"name": "Data", "type": "builtins.bytes"},
    ]
}


def _command(plugin: str, args: dict[str, Any], tmp_path: Path, *, inputs: MemoryInputs = IMAGE) -> list[str]:
    strings_file = None
    if "strings" in args:
        strings_file = write_strings_file(args["strings"], tmp_path / "strings.txt")
    return build_adhoc_command(vol_path=VOL, inputs=inputs, tool=plugin, args=args, strings_file=strings_file)


# --- AHM-002: 表に無い plugin・引数、型違い、必須の欠落、範囲外、上限超え ---------------------------------------


@pytest.mark.parametrize(
    ("plugin", "args"),
    [
        pytest.param("windows.evil.Plugin", {}, id="plugin not on the list"),
        pytest.param("windows.memmap.Memmap", {"pid": 4, "dump": True}, id="argument not on the list"),
        pytest.param("windows.mftscan.ADS", {"pid": 4}, id="argument for a plugin that takes none"),
        pytest.param("windows.memmap.Memmap", {"pid": "4"}, id="integer given as text"),
        pytest.param("windows.memmap.Memmap", {"pid": True}, id="boolean in place of an integer"),
        pytest.param("windows.memmap.Memmap", {"pid": 1.5}, id="non-integer pid"),
        pytest.param("windows.memmap.Memmap", {"pid": -1}, id="negative pid"),
        pytest.param("windows.memmap.Memmap", {}, id="required argument missing"),
        pytest.param("string_mappings.StringMappings", {}, id="required strings missing"),
        pytest.param("string_mappings.StringMappings", {"strings": []}, id="no strings"),
        pytest.param(
            "windows.pe_symbols.PESymbols",
            {"source": "kernel", "module": "ntdll.dll", "symbols": []},
            id="an empty array does not fill the required pair",
        ),
        pytest.param("string_mappings.StringMappings", {"strings": {"file": "mem.raw", "file_offset": 1}}, id="strings not an array"),
        pytest.param(
            "string_mappings.StringMappings",
            {"strings": [{"file": "mem.raw", "file_offset": 1}] * (MAX_STRINGS + 1)},
            id="strings over the count limit",
        ),
        pytest.param("string_mappings.StringMappings", {"strings": [{"file": "mem.raw", "file_offset": -1}]}, id="negative offset"),
        pytest.param("string_mappings.StringMappings", {"strings": [{"file": "me\x00m.raw", "file_offset": 1}]}, id="file holding a NUL character"),
        pytest.param("string_mappings.StringMappings", {"strings": [{"file": "mem.raw", "file_offset": 1}], "pid": ["4"]}, id="pid array of text"),
        pytest.param("windows.vadregexscan.VadRegExScan", {"pattern": ""}, id="empty pattern"),
        pytest.param("windows.vadregexscan.VadRegExScan", {"pattern": "a" * 1025}, id="pattern over the byte limit"),
        pytest.param("windows.vadregexscan.VadRegExScan", {"pattern": "found", "maxsize": 0}, id="maxsize below its range"),
        pytest.param("windows.vadregexscan.VadRegExScan", {"pattern": "found", "maxsize": 4097}, id="maxsize over its range"),
        pytest.param("windows.vadregexscan.VadRegExScan", {"pattern": "cmd\x00.exe"}, id="pattern holding a NUL character"),
        pytest.param("windows.vadyarascan.VadYaraScan", {"yara_string": "cmd\x00.exe"}, id="yara_string holding a NUL character"),
        pytest.param("windows.vadyarascan.VadYaraScan", {"yara_string": "x" * 4097}, id="yara_string over the byte limit"),
        pytest.param("windows.vadyarascan.VadYaraScan", {"yara_string": "value", "max_size": 1}, id="max_size, which the plugin does not read"),
        pytest.param("windows.vadyarascan.VadYaraScan", {"yara_string": "value", "wide": "yes"}, id="boolean given as text"),
        pytest.param(
            "windows.pe_symbols.PESymbols",
            {"source": "kernel", "module": "ntdll.dll", "symbols": ["Nt\x00ReadFile"]},
            id="symbol holding a NUL character",
        ),
        pytest.param("windows.pe_symbols.PESymbols", {"source": "kernel", "module": "ntdll.dll"}, id="neither symbols nor addresses"),
        pytest.param(
            "windows.pe_symbols.PESymbols",
            {"source": "kernel", "module": "ntdll.dll", "symbols": ["NtReadFile"], "addresses": [1]},
            id="both symbols and addresses",
        ),
        pytest.param("windows.pe_symbols.PESymbols", {"module": "ntdll.dll", "symbols": ["NtReadFile"]}, id="source missing"),
        pytest.param(
            "windows.pe_symbols.PESymbols",
            {"source": "services", "module": "ntdll.dll", "symbols": ["NtReadFile"]},
            id="source outside its choices",
        ),
        pytest.param("windows.pe_symbols.PESymbols", {"source": "kernel", "symbols": ["NtReadFile"]}, id="module missing"),
        pytest.param(
            "windows.pe_symbols.PESymbols",
            {"source": "kernel", "module": "", "symbols": ["NtReadFile"]},
            id="module empty",
        ),
        pytest.param(
            "windows.pe_symbols.PESymbols",
            {"source": "kernel", "module": "ntdll\x00.dll", "symbols": ["NtReadFile"]},
            id="module holding a NUL character",
        ),
        pytest.param(
            "windows.pe_symbols.PESymbols",
            {"source": "kernel", "module": "ntdll.dll", "symbols": ["-NtReadFile"]},
            id="symbol starting with a dash",
        ),
        pytest.param("windows.pe_symbols.PESymbols", {"source": "kernel", "module": "ntdll.dll", "symbols": [""]}, id="empty symbol"),
        pytest.param("string_mappings.StringMappings", {"strings": [{"file": "mem.raw", "file_offset": 1}], "pid": []}, id="empty pid array"),
        pytest.param("windows.memmap.Memmap", {"pid": [4]}, id="pid array in place of the integer"),
        pytest.param(
            "string_mappings.StringMappings",
            {"strings": [{"file": "mem.raw", "file_offset": 1}], "pid": list(range(MAX_PIDS + 1))},
            id="pid array over the count limit",
        ),
        pytest.param("pe_headers.PEHeaders", {}, id="pe_headers without pid"),
        pytest.param("pe_headers.PEHeaders", {"pid": []}, id="pe_headers with no pid at all"),
        pytest.param("pe_headers.PEHeaders", {"pid": list(range(17))}, id="pe_headers pid over the limit of 16"),
        pytest.param("pe_headers.PEHeaders", {"pid": [4], "address": 4096}, id="pe_headers argument that is not in the table"),
        pytest.param("windows.registry.printkey.PrintKey", {"recurse": True}, id="printkey recurse without a key or an offset"),
        pytest.param("windows.registry.printkey.PrintKey", {"recurse": "yes", "key": "Software"}, id="printkey recurse given as text"),
        pytest.param("windows.registry.printkey.PrintKey", {"key": ""}, id="printkey empty key"),
        pytest.param("windows.registry.printkey.PrintKey", {"key": "a" * 1025}, id="printkey key over the byte limit"),
        pytest.param("windows.registry.printkey.PrintKey", {"key": "Soft\x00ware"}, id="printkey key holding a NUL character"),
        pytest.param("windows.registry.printkey.PrintKey", {"key": "Software\nRun"}, id="printkey key holding a line break"),
        pytest.param("windows.registry.printkey.PrintKey", {"key": "\\Software\\Run"}, id="printkey key with a leading backslash"),
        pytest.param(
            "windows.registry.printkey.PrintKey", {"key": "\\??\\C:\\Users\\x\\NTUSER.DAT\\Software"}, id="printkey key that starts with an NT path"
        ),
        pytest.param("windows.registry.printkey.PrintKey", {"key": "Software\\\\Run"}, id="printkey key with a doubled backslash"),
        pytest.param("windows.registry.printkey.PrintKey", {"key": "Software\\Run\\\\"}, id="printkey key with two trailing backslashes"),
        pytest.param("windows.registry.printkey.PrintKey", {"offset": -1}, id="printkey negative offset"),
        pytest.param("windows.registry.printkey.PrintKey", {"offset": 2**64}, id="printkey offset over 64 bits"),
        pytest.param("windows.registry.printkey.PrintKey", {"key": "Software", "hive": 1}, id="printkey argument that is not in the table"),
        pytest.param("windows.vadregexscan.VadRegExScan", {"pattern": "found", "pid": list(range(MAX_PIDS + 1))}, id="regexscan pid over the limit"),
        pytest.param("windows.vadyarascan.VadYaraScan", {"yara_string": "value", "pid": list(range(MAX_PIDS + 1))}, id="yarascan pid over the limit"),
        pytest.param(
            "windows.pe_symbols.PESymbols",
            {"source": "kernel", "module": "ntdll.dll", "addresses": list(range(MAX_ADDRESSES + 1))},
            id="addresses over the count limit",
        ),
        pytest.param(
            "windows.pe_symbols.PESymbols",
            {"source": "kernel", "module": "ntdll.dll", "symbols": ["Nt"] * (MAX_SYMBOLS + 1)},
            id="symbols over the count limit",
        ),
        pytest.param(
            "windows.pe_symbols.PESymbols",
            {"source": "kernel", "module": "ntdll.dll", "symbols": ["N" * (MAX_SYMBOL_BYTES + 1)]},
            id="symbol over the byte limit",
        ),
        pytest.param(
            "windows.pe_symbols.PESymbols",
            {"source": "kernel", "module": "n" * (MAX_MODULE_BYTES + 1), "symbols": ["NtReadFile"]},
            id="module over the byte limit",
        ),
        pytest.param(
            "windows.pe_symbols.PESymbols",
            {"source": "kernel", "module": "ntdll.dll", "symbols": ["あ" * (MAX_SYMBOL_BYTES // 3 + 1)]},
            id="symbol over the byte limit in multibyte characters",
        ),
        pytest.param(
            "string_mappings.StringMappings",
            {"strings": [{"file": "a" * (MAX_STRINGS_ENTRY_BYTES + 1), "file_offset": 1}]},
            id="file over the byte limit",
        ),
        pytest.param(
            "windows.pe_symbols.PESymbols",
            {"source": "kernel", "module": "ntdll.dll", "symbols": ["NtReadFile"], "addresses": []},
            id="an empty addresses array beside symbols",
        ),
        pytest.param("windows.memmap.Memmap", {"pid": MAX_PID_VALUE + 1}, id="pid past 32 bits"),
        pytest.param(
            "string_mappings.StringMappings",
            {"strings": [{"file": "mem.raw", "file_offset": 1}], "pid": [MAX_PID_VALUE + 1]},
            id="pid in an array past 32 bits",
        ),
        pytest.param(
            "windows.pe_symbols.PESymbols",
            {"source": "kernel", "module": "ntdll.dll", "addresses": [MAX_INTEGER_VALUE + 1]},
            id="address past 64 bits",
        ),
        pytest.param(
            "string_mappings.StringMappings",
            {"strings": [{"file": "mem.raw", "file_offset": MAX_FILE_OFFSET + 1}]},
            id="offset past what a stored offset holds",
        ),
        pytest.param("windows.memmap.Memmap", {"pid": 10**400}, id="a pid of four hundred digits"),
    ],
)
def test_a_request_the_allowlist_does_not_describe_is_refused(plugin: str, args: dict[str, Any]) -> None:
    with pytest.raises(AdhocParamError) as caught:
        validate_args(plugin, args)
    assert str(caught.value).startswith("E_ADHOC_PARAM_INVALID: ")
    assert caught.value.field


@pytest.mark.parametrize(("plugin", "args"), list(MINIMAL_ARGS.items()))
def test_what_the_table_describes_is_taken(plugin: str, args: dict[str, Any]) -> None:
    validate_args(plugin, args)


def test_pe_headers_takes_one_to_sixteen_pids() -> None:
    """PEH-007: the limits themselves are taken."""
    validate_args("pe_headers.PEHeaders", {"pid": [4]})
    validate_args("pe_headers.PEHeaders", {"pid": list(range(16))})
    validate_args("pe_headers.PEHeaders", {"pid": [MAX_PID_VALUE]})


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"key": "Software\\Microsoft\\Windows\\CurrentVersion\\Run"},
        {"offset": 4096},
        {"key": "Software\\Run\\"},
        {"key": "Software", "recurse": True},
        {"offset": 4096, "recurse": True},
        {"key": "Software", "offset": MAX_INTEGER_VALUE, "recurse": False},
        {"recurse": False},
    ],
)
def test_printkey_takes_a_key_or_an_offset_and_recurses_only_from_one(args: dict[str, Any]) -> None:
    """MFR-011: the requests that pass (ADR-0185)."""
    validate_args("windows.registry.printkey.PrintKey", args)


def test_printkey_names_the_argument_it_refuses() -> None:
    with pytest.raises(AdhocParamError) as caught:
        validate_args("windows.registry.printkey.PrintKey", {"recurse": True})
    assert caught.value.field == "recurse"
    with pytest.raises(AdhocParamError) as caught:
        validate_args("windows.registry.printkey.PrintKey", {"key": "a\nb"})
    assert caught.value.field == "key"


def test_printkey_values_are_options_with_the_flag_alone_for_recurse(tmp_path: Path) -> None:
    command = _command(
        "windows.registry.printkey.PrintKey",
        {"key": "-Software\\Run", "offset": 4096, "recurse": True},
        tmp_path,
    )
    assert command[-4:] == ["windows.registry.printkey.PrintKey", "--key=-Software\\Run", "--offset=4096", "--recurse"]
    plain = _command("windows.registry.printkey.PrintKey", {"key": "Run", "recurse": False}, tmp_path)
    assert plain[-2:] == ["windows.registry.printkey.PrintKey", "--key=Run"]


def test_the_ends_of_the_integer_ranges_are_taken() -> None:
    validate_args("windows.memmap.Memmap", {"pid": MAX_PID_VALUE})
    validate_args("string_mappings.StringMappings", {"strings": [{"file": "mem.raw", "file_offset": MAX_FILE_OFFSET}], "pid": [0, MAX_PID_VALUE]})
    validate_args("windows.pe_symbols.PESymbols", {"source": "kernel", "module": "ntdll.dll", "addresses": [0, MAX_INTEGER_VALUE]})


def test_vadyarascan_refuses_max_size_naming_the_field() -> None:
    """Volatility 3 2.28.2 declares ``max_size`` but no plugin reads it (``vadyarascan`` skips VADs over a fixed 1 GiB), so it is refused like any unknown argument."""
    with pytest.raises(AdhocParamError) as caught:
        validate_args("windows.vadyarascan.VadYaraScan", {"yara_string": "value", "max_size": 1})
    assert caught.value.field == "max_size"
    assert "is not an argument of windows.vadyarascan.VadYaraScan" in str(caught.value)


def test_the_limits_of_the_table_are_themselves_taken() -> None:
    validate_args(
        "string_mappings.StringMappings", {"strings": [{"file": "a" * MAX_STRINGS_ENTRY_BYTES, "file_offset": 1}], "pid": list(range(MAX_PIDS))}
    )
    validate_args("windows.pe_symbols.PESymbols", {"source": "kernel", "module": "m" * MAX_MODULE_BYTES, "addresses": list(range(MAX_ADDRESSES))})
    validate_args(
        "windows.pe_symbols.PESymbols",
        {"source": "kernel", "module": "ntdll.dll", "symbols": ["s" * MAX_SYMBOL_BYTES] * MAX_SYMBOLS},
    )


# --- AHM-003: yara_string の3書式 -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("", id="empty"),
        pytest.param("{41 42} condition: $a", id="hex string leaving the rule"),
        pytest.param("{41 42", id="hex string never closed"),
        pytest.param("{zz zz}", id="hex string holding non-hex digits"),
        pytest.param("{41} condition: $a}", id="a rule closed early and another started"),
        pytest.param("/ab/cd/", id="regular expression holding an unescaped slash"),
        pytest.param("/ab\\\\/cd/", id="a slash a pair of backslashes leaves unescaped"),
        pytest.param('/a\\\\/ condition: $a} include "f.yar" \\/', id="a pair closing the regex and an include beyond it"),
        pytest.param("/ab/i/x", id="regular expression holding text after the flags"),
        pytest.param("/ab/x", id="a flag Volatility does not know"),
        pytest.param('text with "a quote', id="text holding a double quote"),
        pytest.param("text with \\ a backslash", id="text holding a backslash"),
        pytest.param('text}\nimport "http://host/r.yar"', id="an include written outside the rule"),
        pytest.param("{41\n42}", id="a hex string holding a line break"),
        pytest.param("/ab\ncd/", id="a regular expression holding a line break"),
    ],
)
def test_a_yara_string_that_could_leave_its_rule_is_refused(value: str) -> None:
    with pytest.raises(AdhocParamError, match="E_ADHOC_PARAM_INVALID"):
        validate_args("windows.vadyarascan.VadYaraScan", {"yara_string": value})


#: The yara_strings the validator takes and the installed yara-python compiles, in each format with its escape
#: parities. A regression test embeds every one of them the way the installed Volatility does and shows none of them
#: reaches the include_callback.
_YARA_TAKEN = [
    pytest.param("{41 42 43}", id="hex string"),
    pytest.param("/NtReadFile/i", id="regular expression with a flag"),
    pytest.param("/ab\\/cd/", id="regular expression with an escaped slash"),
    pytest.param("/ab\\\\\\/cd/", id="a slash escaped by a lone backslash after a pair of them"),
    pytest.param("/ab/is", id="regular expression with both flags"),
    pytest.param("cmd.exe", id="text"),
    pytest.param("cmd} exe", id="text holding a brace, which Volatility quotes"),
]

#: The hex body the validator takes by the table's character class (06章「yara_string」) while this machine's
#: yara-python refuses it (its jumps take decimal bounds only, and it has no ``~``). Such a value ends its job in a
#: compile error; it cannot leave the rule, so the compile regression does not carry it.
_YARA_HEX_TAKEN_BY_THE_TABLE_ONLY = pytest.param(
    "{6a [41-5f] 6a? (ab|cd) |~ef}",
    id="hex string with scanner syntax the installed yara-python itself refuses",
)


@pytest.mark.parametrize("value", [*_YARA_TAKEN, _YARA_HEX_TAKEN_BY_THE_TABLE_ONLY])
def test_a_yara_string_in_one_of_the_three_formats_is_taken(value: str) -> None:
    validate_args("windows.vadyarascan.VadYaraScan", {"yara_string": value})


# The probe embeds the way the installed Volatility's ``process_yara_options`` and ``get_rule`` do (06章「yara_string」):
# text is quoted, hex and regex are placed as they stand, and the whole makes one rule line. The callback records every
# file an ``include`` directive asks yara to read; a validator that let a value leave its rule would see it called.
_YARA_RULE_PROBE = """
import json, sys
try:
    import yara
except ImportError:
    print(json.dumps({"yara": False}))
    raise SystemExit(0)
included = []
def include_callback(namespace, filename):
    included.append(filename)
    return ""
results = {}
for index, value in enumerate(json.loads(sys.argv[1])):
    rule = value if value[:1] in {"{", "/"} else f'"{value}"'
    try:
        yara.compile(sources={"n": f"rule r1 {{strings: $a = {rule} condition: $a}}"}, include_callback=include_callback)
        results[str(index)] = None
    except yara.Error as error:
        results[str(index)] = str(error)
print(json.dumps({"yara": True, "included": included, "results": results}))
"""


@requires_volatility
def test_a_taken_yara_string_never_reaches_the_include_callback() -> None:
    answered = subprocess.run(  # noqa: S603
        [str(VOL_BIN_DIR / "python"), "-c", _YARA_RULE_PROBE, json.dumps([param.values[0] for param in _YARA_TAKEN])],
        capture_output=True,
        text=True,
        timeout=180,
        check=True,
    )
    report = json.loads(answered.stdout)
    if not report["yara"]:
        pytest.skip("yara-python is not installed under tools/")
    assert report["included"] == []
    assert report["results"] == {str(index): None for index in range(len(_YARA_TAKEN))}


# --- AHM-004: strings の各要素 -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "pair",
    [
        pytest.param({"file": "mem.raw", "file_offset": -1}, id="negative offset"),
        pytest.param({"file": "mem.raw", "file_offset": "1"}, id="offset given as text"),
        pytest.param({"file": "mem.raw", "file_offset": True}, id="offset given as a boolean"),
        pytest.param({"file": "", "file_offset": 1}, id="empty file"),
        pytest.param({"file": "../mem.raw", "file_offset": 1}, id="file climbing out of the directory"),
        pytest.param({"file": "sub/../../mem.raw", "file_offset": 1}, id="file climbing out later in the path"),
        pytest.param({"file": "..\\mem.raw", "file_offset": 1}, id="file climbing out with a backslash"),
        pytest.param({"file": "/etc/passwd", "file_offset": 1}, id="absolute file"),
        pytest.param({"file": "C:\\Windows\\mem.raw", "file_offset": 1}, id="absolute Windows file"),
        pytest.param({"file": "mem.raw\nother", "file_offset": 1}, id="file holding a line break"),
        pytest.param({"file": "mem.raw"}, id="pair without an offset"),
        pytest.param({"file_offset": 1}, id="pair without a file"),
        pytest.param({"file": "mem.raw", "file_offset": 1, "string": "cmd.exe"}, id="pair carrying the string"),
        pytest.param({"file": "mem.raw", "file_offset": 1, "pid": 4}, id="pair holding another key"),
        pytest.param({"offset": 1, "string": "a1"}, id="the pair of the windows.strings plugin"),
    ],
)
def test_a_position_that_is_not_a_file_and_an_offset_is_refused(pair: dict[str, Any]) -> None:
    with pytest.raises(AdhocParamError, match="E_ADHOC_PARAM_INVALID"):
        validate_args("string_mappings.StringMappings", {"strings": [pair]})


def test_a_position_must_name_a_file_the_extraction_scanned() -> None:
    """The files of a result of ``search_strings``: the main image and the page files, not the other files of the directory."""
    scanned = {"mem.vmem", "pagefile.sys"}

    validate_strings_files({"strings": [{"file": "mem.vmem", "file_offset": 1}, {"file": "pagefile.sys", "file_offset": 2}]}, scanned)
    for file in ("mem.vmsn", "hiberfil.sys", "other.bin", "MEM.VMEM"):
        with pytest.raises(AdhocParamError, match="E_ADHOC_PARAM_INVALID") as caught:
            validate_strings_files({"strings": [{"file": "mem.vmem", "file_offset": 1}, {"file": file, "file_offset": 2}]}, scanned)
        assert caught.value.field == "strings[1]", file


def test_the_positions_are_written_as_one_json_line_each_and_given_as_a_file(tmp_path: Path) -> None:
    command = _command(
        "string_mappings.StringMappings",
        {"strings": [{"file": "mem.raw", "file_offset": 4096}, {"file": "日本 語.vmem", "file_offset": 8192}], "pid": [4]},
        tmp_path,
    )
    assert (tmp_path / "strings.txt").read_text(encoding="utf-8").splitlines() == [
        '{"file": "mem.raw", "file_offset": 4096}',
        '{"file": "日本 語.vmem", "file_offset": 8192}',
    ]
    assert f"--strings-file={tmp_path / 'strings.txt'}" in command


def test_an_invalid_request_cannot_build_a_command(tmp_path: Path) -> None:
    with pytest.raises(AdhocParamError, match="E_ADHOC_PARAM_INVALID"):
        _command(PLUGIN, {}, tmp_path)


def test_a_strings_file_is_demanded_only_by_the_plugin_that_needs_one(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="write the strings argument"):
        build_adhoc_command(
            vol_path=VOL, inputs=IMAGE, tool="string_mappings.StringMappings", args={"strings": [{"file": "mem.raw", "file_offset": 1}]}
        )
    with pytest.raises(ValueError, match="takes no strings file"):
        build_adhoc_command(vol_path=VOL, inputs=IMAGE, tool=PLUGIN, args={"pid": 4}, strings_file=tmp_path / "strings.txt")


def test_the_coverage_file_is_the_workers_option_and_only_pe_headers_takes_it(tmp_path: Path) -> None:
    """PEH-014 (ADR-0212): ``--coverage-file`` follows the plugin's own arguments; no other plugin takes it, and a request cannot name it."""
    target = tmp_path / "pe_coverage.json"
    command = build_adhoc_command(vol_path=VOL, inputs=IMAGE, tool="pe_headers.PEHeaders", args={"pid": [4, 8]}, coverage_file=target)

    assert command[-4:] == ["--pid", "4", "8", f"--coverage-file={target}"]
    with pytest.raises(ValueError, match="writes no coverage file"):
        build_adhoc_command(vol_path=VOL, inputs=IMAGE, tool=PLUGIN, args={"pid": 4}, coverage_file=target)
    with pytest.raises(AdhocParamError):
        validate_args("pe_headers.PEHeaders", {"pid": [4], "coverage_file": str(target)})
    assert "coverage_file" not in PLUGINS["pe_headers.PEHeaders"]


# --- AHM-005: argv の形 ----------------------------------------------------------------------------------


def test_every_value_is_its_own_argv_element_after_the_analysis_startup(tmp_path: Path) -> None:
    inputs = MemoryInputs(image_path=Path("/evidence/mem.raw"), swap_paths=(None, Path("/evidence/pagefile.sys")))
    command = _command("windows.vadregexscan.VadRegExScan", {"pattern": "-not-an-option", "pid": [4, 8], "maxsize": 64}, tmp_path, inputs=inputs)
    assert command[:12] == [
        str(Path("/venv/bin/vol")),
        "-q",
        "-p",
        command[3],
        "-r",
        "typedjsonl",
        "--single-swap-locations",
        "",
        str(Path("/evidence/pagefile.sys")),
        "-f",
        str(Path("/evidence/mem.raw")),
        "windows.vadregexscan.VadRegExScan",
    ]
    assert command[12:] == ["--pattern=-not-an-option", "--pid", "4", "8", "--maxsize=64"]
    assert all(isinstance(element, str) for element in command)


def test_a_boolean_goes_as_the_flag_alone_and_only_when_it_is_true(tmp_path: Path) -> None:
    base = {"yara_string": "cmd.exe"}
    both = _command("windows.vadyarascan.VadYaraScan", {**base, "insensitive": True, "wide": True}, tmp_path)
    neither = _command("windows.vadyarascan.VadYaraScan", {**base, "insensitive": False, "wide": False}, tmp_path)
    assert "--insensitive" in both
    assert "--wide" in both
    assert not any(option.startswith(("--insensitive", "--wide")) for option in neither)


def test_an_argument_name_reaches_the_cli_with_its_underscores_as_dashes(tmp_path: Path) -> None:
    command = _command("windows.vadyarascan.VadYaraScan", {"yara_string": "cmd.exe"}, tmp_path)
    assert "--yara-string=cmd.exe" in command
    assert not any("_" in option for option in command if option.startswith("--"))


def test_a_plugin_that_takes_no_arguments_ends_the_argv_with_its_name(tmp_path: Path) -> None:
    assert _command("windows.mftscan.MFTScan", {}, tmp_path)[-1] == "windows.mftscan.MFTScan"


def test_a_value_holding_a_nul_never_reaches_the_argv(tmp_path: Path) -> None:
    # execve reads an argument only up to a NUL, so a value holding one must be refused before any command is built.
    with pytest.raises(AdhocParamError, match="E_ADHOC_PARAM_INVALID"):
        _command("windows.vadregexscan.VadRegExScan", {"pattern": "cmd\x00.exe"}, tmp_path)
    symbols = {"source": "kernel", "module": "ntdll.dll", "symbols": ["Nt\x00ReadFile"]}
    with pytest.raises(AdhocParamError, match="E_ADHOC_PARAM_INVALID"):
        _command("windows.pe_symbols.PESymbols", symbols, tmp_path)


def test_only_a_plugin_from_the_table_ever_reaches_the_plugin_loader(tmp_path: Path) -> None:
    # The element in the plugin-name position is what Volatility's loader imports (06章「引数の受け渡し」).
    for plugin in PLUGINS:
        command = _command(plugin, MINIMAL_ARGS[plugin], tmp_path)
        assert command[command.index("-f") + 2] == plugin


# The shapes AHM-005 names, plus every plugin at its smallest. The image is a plain file: the CLI parses its options
# before it looks at the file, so an argparse refusal is what this asks about, and a parsed argv that then fails on
# the image is the answer we want.
_CLI_CASES: list[tuple[str, dict[str, Any]]] = [
    *[(plugin, MINIMAL_ARGS[plugin]) for plugin in PLUGINS],
    *[
        ("windows.vadregexscan.VadRegExScan", {"pattern": "-cmd\\.exe", "pid": [4, 8], "maxsize": 64}),
        ("windows.vadyarascan.VadYaraScan", {"yara_string": "/cmd\\/x/i", "insensitive": True, "wide": False}),
        ("string_mappings.StringMappings", {"strings": [{"file": "mem.raw", "file_offset": 4096}], "pid": [4]}),
    ],
]


@requires_volatility
@pytest.mark.parametrize(
    ("plugin", "args"),
    _CLI_CASES,
    ids=[f"{index}-{plugin}" for index, (plugin, _) in enumerate(_CLI_CASES)],
)
def test_the_installed_volatility_accepts_the_argv(plugin: str, args: dict[str, Any], tmp_path: Path) -> None:
    image = tmp_path / "mem.raw"
    image.write_bytes(b"not an image")
    strings_file = write_strings_file(args["strings"], tmp_path / "strings.txt") if "strings" in args else None
    command = build_adhoc_command(
        vol_path=VOL_BIN_DIR / "vol",
        inputs=MemoryInputs(image_path=image, swap_paths=(None,)),
        tool=plugin,
        args=args,
        strings_file=strings_file,
    )
    answered = subprocess.run(command, capture_output=True, text=True, timeout=180, check=False)  # noqa: S603
    assert answered.returncode != 2, answered.stderr
    assert "usage:" not in answered.stderr, answered.stderr
    assert "unrecognized arguments" not in answered.stderr, answered.stderr


# --- AHM-001: 許可リストと get_requirements() -----------------------------------------------------------

#: The requirement class the CLI registers an option from, for each kind the table describes.
REQUIREMENT_CLASS: dict[str, set[str]] = {
    "string": {"StringRequirement"},
    "yara": {"StringRequirement"},
    "integer": {"IntRequirement"},
    "boolean": {"BooleanRequirement"},
    "enum": {"ChoiceRequirement"},
    "string_array": {"ListRequirement"},
    "integer_array": {"ListRequirement"},
    "strings": {"URIRequirement"},
}

#: The element type a list requirement declares for each of the table's array kinds.
LIST_ELEMENT_TYPE = {"string_array": "str", "integer_array": "int"}

#: The arguments Volatility reads as a path or URL, which the table must never offer (06章).
URI_ARGUMENTS = {"strings_file", "yara_file", "yara_compiled_file"}

_REQUIREMENTS_PROBE = """
import json, sys

from volatility3 import framework, plugins

framework.require_interface_version(2, 0, 0)
# The project's own plugins sit beside Volatility's: ``-p <directory>`` loads them the same way.
plugins.__path__ = framework.constants.PLUGINS_PATH + [sys.argv[2]]
framework.import_files(plugins, True)
available = framework.list_plugins()
found = []
for name in json.loads(sys.argv[1]):
    plugin = available[name]
    found.append({
        "plugin": name,
        "requirements": [
            {
                "name": requirement.name,
                "class": type(requirement).__name__,
                "optional": bool(requirement.optional),
                "choices": list(getattr(requirement, "choices", []) or []),
                "element_type": getattr(getattr(requirement, "element_type", None), "__name__", None),
            }
            for requirement in plugin.get_requirements()
        ],
    })
print(json.dumps(found))
"""


@pytest.fixture(scope="module")
def requirements() -> list[dict[str, Any]]:
    """What the installed Volatility says each plugin needs, asked in one subprocess."""
    answered = subprocess.run(  # noqa: S603
        [str(VOL_BIN_DIR / "python"), "-c", _REQUIREMENTS_PROBE, json.dumps(list(PLUGINS)), str(PLUGIN_DIR)],
        capture_output=True,
        text=True,
        timeout=180,
        check=True,
    )
    return json.loads(answered.stdout)


@requires_volatility
def test_the_table_matches_what_the_installed_volatility_needs(requirements: list[dict[str, Any]]) -> None:
    for entry in requirements:
        plugin = entry["plugin"]
        by_name = {requirement["name"]: requirement for requirement in entry["requirements"]}
        listed = PLUGINS[plugin]
        assert not URI_ARGUMENTS & listed.keys(), f"{plugin}: the table offers an argument that reads any path or URL"
        for name, spec in listed.items():
            # ``strings`` stands in for the file Volatility reads, because a URI argument is not published (06章).
            requirement = by_name.get("strings_file" if spec.kind == "strings" else name)
            assert requirement is not None, f"{plugin}: {name} is not a requirement of the plugin"
            assert requirement["class"] in REQUIREMENT_CLASS[spec.kind], f"{plugin}: {name} is a {requirement['class']}, the table says {spec.kind}"
            assert requirement["optional"] or spec.required, f"{plugin}: {name} is optional here but Volatility needs it"
            if spec.kind == "enum":
                assert sorted(spec.choices) == sorted(requirement["choices"]), f"{plugin}: {name} offers other choices"
            if spec.kind in LIST_ELEMENT_TYPE:
                assert requirement["element_type"] == LIST_ELEMENT_TYPE[spec.kind], f"{plugin}: {name} lists {requirement['element_type']}"


# --- AHM-014: 行の変換 -----------------------------------------------------------------------------------


def _rows(*values: list[Any]) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    lines = [HEADER, *({"depth": 1, "values": row} for row in values)]
    columns, converted = convert_adhoc_rows(plugin=PLUGIN, lines=lines)
    return columns, list(converted)


def test_the_columns_come_from_the_declaration_with_the_10_1_names_and_classes() -> None:
    columns, _ = _rows()
    assert columns == [
        {"name": "offset_v", "type": "address"},
        {"name": "vol_action", "type": "text"},
        {"name": "created_time", "type": "datetime"},
        {"name": "created_time_unix_ms", "type": "integer"},
        {"name": "data", "type": "hex"},
    ]


def test_a_row_holds_the_10_1_values_and_the_time_as_milliseconds_too() -> None:
    _, rows = _rows([26, "created", "2024-01-02T03:04:05.500Z", "deadbeef"])
    assert rows == [
        {
            "offset_v": "0x000000000000001a",
            "vol_action": "created",
            "created_time": "2024-01-02T03:04:05.500000Z",
            "created_time_unix_ms": 1704164645500,
            "data": "deadbeef",
            "details": {},
        }
    ]


def test_a_missing_value_stays_missing_with_the_reason_the_plugin_gave() -> None:
    _, rows = _rows([{"absent": "UnreadableValue"}, None, {"absent": "NotAvailableValue"}, {"absent": "BaseAbsentValue"}])
    assert rows == [
        {
            "offset_v": None,
            "vol_action": None,
            "created_time": None,
            "created_time_unix_ms": None,
            "data": None,
            "details": {"absent": {"offset_v": "Unreadable", "created_time": "NotAvailable", "data": "BaseAbsent"}},
        }
    ]


def test_a_column_type_10_1_has_no_rule_for_refuses_the_output() -> None:
    header = {"columns": [{"name": "Oddity", "type": "volatility3.framework.renderers.format_hints.Unknown"}]}
    with pytest.raises(ValueError, match="has no rule for"):
        convert_adhoc_rows(plugin=PLUGIN, lines=[header])


def test_a_stream_that_stops_before_its_declaration_refuses_the_output() -> None:
    with pytest.raises(ValueError, match="E_TOOL_OUTPUT_SCHEMA_MISMATCH"):
        convert_adhoc_rows(plugin=PLUGIN, lines=[])


def test_a_row_short_of_the_declaration_refuses_the_output() -> None:
    with pytest.raises(ValueError, match="E_TOOL_OUTPUT_SCHEMA_MISMATCH"):
        list(convert_adhoc_rows(plugin=PLUGIN, lines=[HEADER, {"depth": 1, "values": [26, "created"]}])[1])


def test_a_value_of_the_wrong_kind_for_its_column_refuses_the_output() -> None:
    with pytest.raises(ValueError, match="E_TOOL_OUTPUT_SCHEMA_MISMATCH"):
        list(_rows(["not an address", "created", "2024-01-02T03:04:05Z", "deadbeef"])[1])


# --- AHM-002: the command line as a whole ---------------------------------------------------------------------


def _symbols_command(symbols: list[str]) -> list[str]:
    return build_adhoc_command(
        vol_path=VOL,
        inputs=IMAGE,
        tool="windows.pe_symbols.PESymbols",
        args={"source": "kernel", "module": "ntdll.dll", "symbols": symbols},
    )


#: The most one symbol can cost on the Windows command line: every character a quote (or a backslash before one) is
#: escaped, and the space makes the whole element quoted.
_QUOTE_HEAVY = '"' * (MAX_SYMBOL_BYTES - 1) + " "
_BACKSLASH_HEAVY = '\\"' * ((MAX_SYMBOL_BYTES - 1) // 2) + " "


@pytest.mark.parametrize("symbol", [_QUOTE_HEAVY, _BACKSLASH_HEAVY], ids=["quotes", "backslashes before quotes"])
def test_every_bound_at_its_limit_with_quoting_is_refused_for_the_command_line_as_a_whole(symbol: str) -> None:
    """Sixty-four symbols of 256 bytes are inside every bound, and escaping makes the line pass what Windows can start."""
    symbols = [symbol] * MAX_SYMBOLS
    assert len(subprocess.list2cmdline(["x", *symbols])) > MAX_COMMAND_LINE_CHARS
    with pytest.raises(AdhocParamError, match="command line") as caught:
        _symbols_command(symbols)
    assert caught.value.field == "args"


def test_the_command_line_limit_is_met_to_the_character() -> None:
    """The last symbol that still fits is taken and the one past it is refused, by the length list2cmdline gives."""
    taken = 1
    while taken < MAX_SYMBOLS:
        try:
            _symbols_command([_QUOTE_HEAVY] * (taken + 1))
        except AdhocParamError:
            break
        taken += 1
    assert 1 <= taken < MAX_SYMBOLS
    command = _symbols_command([_QUOTE_HEAVY] * taken)
    assert len(subprocess.list2cmdline(command)) <= MAX_COMMAND_LINE_CHARS
    with pytest.raises(AdhocParamError, match="command line"):
        _symbols_command([_QUOTE_HEAVY] * (taken + 1))
    # Plain values of the same length cost only their length, so the full count of them is inside the limit.
    assert len(subprocess.list2cmdline(_symbols_command(["s" * MAX_SYMBOL_BYTES] * MAX_SYMBOLS))) <= MAX_COMMAND_LINE_CHARS


def test_long_tool_and_image_paths_count_against_the_command_line_too() -> None:
    long_inputs = MemoryInputs(image_path=Path("/evidence/" + "d" * 4000 + "/mem.raw"), swap_paths=(None,))
    args = {"source": "kernel", "module": "ntdll.dll", "symbols": [_QUOTE_HEAVY] * MAX_SYMBOLS}
    with pytest.raises(AdhocParamError, match="command line"):
        build_adhoc_command(vol_path=VOL, inputs=long_inputs, tool="windows.pe_symbols.PESymbols", args=args)


def _unlimited_command(inputs: MemoryInputs, args: dict[str, Any]) -> list[str]:
    """The command ``args`` build with the limit lifted, to measure what the limit would judge."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(adhoc, "MAX_COMMAND_LINE_CHARS", 10**9)
        return build_adhoc_command(vol_path=VOL, inputs=inputs, tool=PESYMBOLS, args=args)


def test_the_limit_counts_utf16_code_units_as_windows_does_not_characters() -> None:
    """A path with characters outside the BMP is longer to Windows than to Python: two units each, one character."""
    astral = MemoryInputs(image_path=Path("/evidence/" + "\U0001f600" * 200 + "/mem.raw"), swap_paths=(None,))

    def measure(args: dict[str, Any]) -> int:
        return command_line_units(_unlimited_command(astral, args))

    at_limit = args_of_length(measure, MAX_COMMAND_LINE_CHARS)
    command = build_adhoc_command(vol_path=VOL, inputs=astral, tool=PESYMBOLS, args=at_limit)
    assert command_line_units(command) == MAX_COMMAND_LINE_CHARS
    assert len(subprocess.list2cmdline(command)) == MAX_COMMAND_LINE_CHARS - 200

    over = args_of_length(measure, MAX_COMMAND_LINE_CHARS + 1)
    assert len(subprocess.list2cmdline(_unlimited_command(astral, over))) < MAX_COMMAND_LINE_CHARS
    with pytest.raises(AdhocParamError, match="UTF-16 code units"):
        build_adhoc_command(vol_path=VOL, inputs=astral, tool=PESYMBOLS, args=over)


# --- AHM-014: the rows string_mappings writes ---------------------------------------------------------------------

PROCESS_STRINGS_HEADER = {
    "columns": [
        {"name": "file", "type": "builtins.str"},
        {"name": "file_offset", "type": "builtins.int"},
        {"name": "physical_address", "type": "volatility3.framework.renderers.format_hints.Hex"},
        {"name": "owner", "type": "builtins.str"},
        {"name": "pid", "type": "builtins.int"},
        {"name": "process_name", "type": "builtins.str"},
        {"name": "virtual_address", "type": "volatility3.framework.renderers.format_hints.Hex"},
    ]
}


def test_a_string_mappings_row_is_converted_by_the_rules_of_10_1_with_the_missing_values_kept_as_such() -> None:
    absent = {"absent": "NotApplicableValue"}
    lines = [
        PROCESS_STRINGS_HEADER,
        {"depth": 1, "values": ["mem.raw", 8, 0x22407D4DA, "process", 848, "svchost.exe", 0x1C8F88724DA]},
        {"depth": 1, "values": ["pagefile.sys", 4096, absent, absent, absent, absent, absent]},
    ]

    columns, rows = convert_adhoc_rows("string_mappings.StringMappings", lines)
    records = list(rows)

    assert [column["name"] for column in columns] == ["file", "file_offset", "physical_address", "owner", "pid", "process_name", "virtual_address"]
    assert (records[0]["physical_address"], records[0]["virtual_address"]) == ("0x000000022407d4da", "0x000001c8f88724da")
    assert (records[0]["owner"], records[0]["pid"], records[0]["process_name"]) == ("process", 848, "svchost.exe")
    assert records[1]["physical_address"] is None
    assert (records[1]["owner"], records[1]["pid"], records[1]["virtual_address"]) == (None, None, None)
    assert records[1]["details"]["absent"], "the reason for each missing value stays in details.absent"
