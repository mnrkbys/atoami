# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The ``typedjsonl`` renderer inside the pinned Volatility environment (docs/design/14-quality-and-ops.md 14.14 VOL-010).

The renderer runs in Volatility's own virtual environment, so these tests start that environment's Python. They are
skipped, and say so, when it cannot be found: set ``ATOAMI_VOLATILITY_PYTHON`` to its interpreter, or
install it where ``setup-tools`` puts it (``tools/volatility3/venv``).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import textwrap
from pathlib import Path

import pytest

from atoami.runners.memory.volatility import PLUGIN_DIR

_CANDIDATES = (
    Path("tools/volatility3/venv/bin/python"),
    Path("tools/volatility3/venv/Scripts/python.exe"),
)


def _volatility_python() -> Path | None:
    configured = os.environ.get("ATOAMI_VOLATILITY_PYTHON")
    candidates = (Path(configured),) if configured else _CANDIDATES
    return next((path for path in candidates if path.is_file()), None)


pytestmark = pytest.mark.skipif(
    _volatility_python() is None,
    reason="the pinned Volatility environment is not installed (set ATOAMI_VOLATILITY_PYTHON to run the renderer test)",
)

_SCRIPT = textwrap.dedent(
    """
    import datetime, importlib.util, sys

    from volatility3.framework import renderers
    from volatility3.framework.renderers import format_hints

    spec = importlib.util.spec_from_file_location("typedjsonl", sys.argv[1])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    utc = datetime.timezone.utc
    columns = [
        ("PID", int),
        ("Addr", format_hints.Hex),
        ("Name", str),
        ("Flag", bool),
        ("When", datetime.datetime),
        ("Raw", bytes),
        ("Other", int),
        ("Data", format_hints.MultiTypeData),
    ]
    rows = [
        (0, (4, format_hints.Hex(0xFFFF800012345678), "System", False, datetime.datetime(2026, 8, 19, 1, 39, 20, tzinfo=utc), b"\\x00\\xab", 1, format_hints.MultiTypeData("Hello".encode("utf-16-le"), encoding="utf-16-le"))),
        (1, (100, format_hints.Hex(16), "child", True, renderers.NotApplicableValue(), b"", renderers.UnreadableValue(), renderers.NotApplicableValue())),
        (2, (200, format_hints.Hex(32), renderers.UnparsableValue(), True, datetime.datetime(2026, 8, 19, 1, 39, 20, 250000, tzinfo=utc), b"", renderers.NotAvailableValue(), renderers.NotApplicableValue())),
        (1, (101, format_hints.Hex(48), "sibling", False, renderers.NotAvailableValue(), b"\\xff", 2, renderers.NotApplicableValue())),
        (0, (5, format_hints.Hex(64), "N/A", False, renderers.UnparsableValue(), b"", 3, renderers.NotApplicableValue())),
    ]
    selected = rows if sys.argv[2] == "rows" else []
    grid = renderers.TreeGrid(columns, iter(selected) if selected else iter(()))
    module.TypedJsonlRenderer().render(grid)
    sys.stderr.write("package-imported=" + str(any(name.startswith("atoami") for name in sys.modules)) + "\\n")
    """,
)


def _render(which: str) -> tuple[list[dict[str, object]], str]:
    python = _volatility_python()
    assert python is not None
    completed = subprocess.run(  # noqa: S603
        [str(python), "-c", _SCRIPT, str(PLUGIN_DIR / "typedjsonl.py"), which],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    return [json.loads(line) for line in completed.stdout.splitlines()], completed.stderr


def test_the_first_line_declares_the_columns_with_their_full_type_names() -> None:
    lines, _ = _render("rows")

    assert lines[0] == {
        "columns": [
            {"name": "PID", "type": "builtins.int"},
            {"name": "Addr", "type": "volatility3.framework.renderers.format_hints.Hex"},
            {"name": "Name", "type": "builtins.str"},
            {"name": "Flag", "type": "builtins.bool"},
            {"name": "When", "type": "datetime.datetime"},
            {"name": "Raw", "type": "builtins.bytes"},
            {"name": "Other", "type": "builtins.int"},
            {"name": "Data", "type": "volatility3.framework.renderers.format_hints.MultiTypeData"},
        ],
    }


def test_the_rows_follow_depth_first_with_the_top_level_at_depth_one() -> None:
    lines, _ = _render("rows")

    assert [line["depth"] for line in lines[1:]] == [1, 2, 3, 2, 1]
    assert [line["values"][0] for line in lines[1:]] == [4, 100, 200, 101, 5]  # type: ignore[index]


def test_values_are_json_scalars_with_hex_bytes_and_time_zone_aware_dates() -> None:
    lines, _ = _render("rows")
    first = lines[1]["values"]

    assert first == [4, 0xFFFF800012345678, "System", False, "2026-08-19T01:39:20+00:00", "00ab", 1, "Hello"]
    assert lines[3]["values"][4] == "2026-08-19T01:39:20.250000+00:00"  # type: ignore[index]


def test_a_missing_value_is_marked_with_the_kind_of_its_absence_not_with_null_or_na() -> None:
    lines, _ = _render("rows")

    assert lines[2]["values"][4] == {"absent": "NotApplicableValue"}  # type: ignore[index]
    assert lines[2]["values"][6] == {"absent": "UnreadableValue"}  # type: ignore[index]
    assert lines[3]["values"][2] == {"absent": "UnparsableValue"}  # type: ignore[index]
    assert lines[3]["values"][6] == {"absent": "NotAvailableValue"}  # type: ignore[index]
    assert lines[4]["values"][4] == {"absent": "NotAvailableValue"}  # type: ignore[index]
    # A string a plugin prints stays that string, whatever it says.
    assert lines[5]["values"][2] == "N/A"  # type: ignore[index]


def test_a_grid_with_no_rows_prints_its_header_only() -> None:
    lines, _ = _render("none")

    assert len(lines) == 1
    assert "columns" in lines[0]


def test_the_renderer_does_not_import_the_package() -> None:
    _, stderr = _render("rows")

    assert "package-imported=False" in stderr


# --- G7F-001: a LayerData is read from the layer (ADR-0190) ----------------------------------------------------------

_LAYER_SCRIPT = textwrap.dedent(
    """
    import importlib.util, json, sys

    from volatility3.cli import text_renderer
    from volatility3.framework import interfaces, renderers

    spec = importlib.util.spec_from_file_location("typedjsonl", sys.argv[1])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    PAGE = 16


    class Layer(interfaces.layers.TranslationLayerInterface):
        # A real translation layer, so that render_bytes takes its mapping branch. It reads the bytes of the mapped
        # pages and zeros for the rest, as read(pad=True) does.
        def __init__(self, mapped):
            self.mapped = mapped

        dependencies = []
        minimum_address = 0
        maximum_address = 1 << 20

        def is_valid(self, offset, length=1):
            return (offset // PAGE) in self.mapped

        def mapping(self, offset, length, ignore_errors=False):
            for page in range(offset // PAGE, (offset + length - 1) // PAGE + 1):
                if page in self.mapped:
                    yield page * PAGE, PAGE, page * PAGE, PAGE, "layer"

        def read(self, offset, length, pad=False):
            assert pad
            return bytes((i % 251) + 1 if (i // PAGE) in self.mapped else 0 for i in range(offset, offset + length))


    class Context:
        def __init__(self, mapped):
            self.layers = {"layer": Layer(mapped)}


    def hexed(mapped, offset, length):
        data = renderers.LayerData(Context(mapped), "layer", offset, length)
        try:
            volatility = text_renderer.LayerDataRenderer().render_bytes(data)[0].hex()
        except StopIteration:
            volatility = "StopIteration"
        return module._text_form(data), volatility


    out = {}
    for name, mapped in (("none", set()), ("some", {1}), ("all", {0, 1, 2})):
        out[name] = hexed(mapped, 0, 3 * PAGE)
    print(json.dumps(out))
    """,
)


def test_a_layer_data_is_the_layers_padded_read_whatever_pages_are_mapped() -> None:
    python = _volatility_python()
    assert python is not None
    completed = subprocess.run(  # noqa: S603
        [str(python), "-c", _LAYER_SCRIPT, str(PLUGIN_DIR / "typedjsonl.py")],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    ours = {name: pair[0] for name, pair in json.loads(completed.stdout).items()}

    # Volatility 2.28.2 stops on a range no page of which is mapped; ours reads zeros.
    assert json.loads(completed.stdout)["none"][1] == "StopIteration"
    assert ours["none"] == "00" * 48
    assert ours["some"] == "00" * 16 + json.loads(completed.stdout)["some"][1][32:64] + "00" * 16
    assert len(ours["some"]) == 96
    assert ours["all"] == json.loads(completed.stdout)["all"][1]


_CONVERSION_SCRIPT = textwrap.dedent(
    """
    import importlib.util, json, sys

    from volatility3.framework.renderers import conversion

    original = conversion.wintime_to_datetime
    spec = importlib.util.spec_from_file_location("typedjsonl", sys.argv[1])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def text(result):
        return result.isoformat() if hasattr(result, "isoformat") else type(result).__name__

    values = [0, 133578000000000000, 100000000000000000, -81305777245000, 2**63 - 1]
    # Only dates from 1970 on, which the original converts on every host.
    shared = [0, 9999999, 116444736010000000, 133578000000000000]
    print(json.dumps({
        "replaced": [text(conversion.wintime_to_datetime(value)) for value in values],
        "same_as_original": [text(original(value)) == text(conversion.wintime_to_datetime(value)) for value in shared],
        "root": conversion.__file__.rsplit("framework", 1)[0],
    }))
    """,
)


def test_loading_the_renderer_makes_the_filetime_conversion_independent_of_the_host() -> None:
    """Dates before 1970 are converted, where Windows' ``fromtimestamp`` refuses them (ADR-0275)."""
    python = _volatility_python()
    assert python is not None
    completed = subprocess.run(  # noqa: S603
        [str(python), "-c", _CONVERSION_SCRIPT, str(PLUGIN_DIR / "typedjsonl.py")],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )

    result = json.loads(completed.stdout)
    assert result["same_as_original"] == [True] * 4
    # A plugin that imported the function by name would keep the original one.
    sources = list(Path(result["root"]).rglob("*.py"))
    assert sources
    assert not [
        path
        for path in sources
        if re.search(r"import[^\n(]*\bwintime_to_datetime\b|=\s*(conversion\.)?wintime_to_datetime\b(?!\()", path.read_text("utf-8"))
    ]
    assert result["replaced"] == [
        "NotApplicableValue",
        "2024-04-17T04:00:00+00:00",
        "1917-11-21T17:46:40+00:00",
        "1600-09-28T21:30:22+00:00",
        "UnparsableValue",
    ]
