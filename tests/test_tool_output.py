# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The fixture guard itself: an unchecked guard is no guard."""

from __future__ import annotations

import pytest

from tests.tool_output import (
    AMCACHE_DRIVER_FIELDS,
    AMCACHE_FILE_ENTRY_FIELDS,
    JLECMD_AUTOMATIC_FIELDS,
    JLECMD_CUSTOM_FIELDS,
    LECMD_FIELDS,
    amcache_driver_row,
    amcache_file_entry_row,
    jlecmd_destlist_row,
    lecmd_row,
)


@pytest.mark.parametrize(
    ("builder", "misspelling"),
    [
        # The three that shipped as empty columns, each spelled the way the runner
        # spelled it rather than the way its tool does.
        (lecmd_row, "MACAddress"),
        (jlecmd_destlist_row, "MACAddress"),
        (amcache_file_entry_row, "IsOSComponent"),
    ],
)
def test_a_field_no_tool_emits_is_refused(builder, misspelling: str) -> None:
    with pytest.raises(AssertionError, match="not a field this tool emits"):
        builder(**{misspelling: "x"})


def test_the_real_spelling_is_accepted() -> None:
    assert lecmd_row(MachineMACAddress="AA:BB:CC:DD:EE:FF")["MachineMACAddress"] == "AA:BB:CC:DD:EE:FF"
    assert amcache_file_entry_row(IsOsComponent="False")["IsOsComponent"] == "False"
    assert amcache_driver_row(DriverInBox="False")["DriverInBox"] == "False"


def test_the_two_mac_fields_are_distinct_columns() -> None:
    """JLECmd reports the DestList's MAC and the LNK tracker's MAC separately."""
    assert "MacAddress" in JLECMD_AUTOMATIC_FIELDS
    assert "MachineMACAddress" in JLECMD_AUTOMATIC_FIELDS
    # Only the tracker one survives into the Custom CSV, which has no DestList.
    assert "MacAddress" not in JLECMD_CUSTOM_FIELDS
    assert "MachineMACAddress" in JLECMD_CUSTOM_FIELDS


@pytest.mark.parametrize(
    "fields",
    [LECMD_FIELDS, JLECMD_AUTOMATIC_FIELDS, JLECMD_CUSTOM_FIELDS, AMCACHE_FILE_ENTRY_FIELDS, AMCACHE_DRIVER_FIELDS],
)
def test_a_field_list_has_no_repeats(fields: tuple[str, ...]) -> None:
    """A repeated name would mean the capture was transcribed rather than copied."""
    assert len(set(fields)) == len(fields)
