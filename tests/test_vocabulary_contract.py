# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The vocabulary enums against everything that has to agree with them.

Three separate drifts are covered here, none of which any other test would catch:

1. The design chapter's enum blocks (03-data-model.md 3.1 and 3.2) are the
   specification; the enums in atoami/vocabulary.py follow them. Updating
   one side alone used to pass every check.
2. The capability declarations (runners/capabilities.py) must name exactly the members of
   ``Capability``, the lookups in runners/schema.py computed from them must cover every Capability
   that is not pattern B, and the memory capabilities must carry the key 10.1 specifies. A
   declaration cannot omit its unique key (ADR-0141); before that, a missing
   CAPABILITY_UNIQUE_COLUMNS entry produced no runtime symptom at all.
3. Extraction profiles name artifact types as plain strings in YAML; a typo must be
   rejected while loading, not part-way through an extract.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from atoami.extract.profile import DEFAULT_PROFILES_DIR, ExtractProfileError, load_profiles
from atoami.runners.capabilities import CAPABILITY_SPECS
from atoami.runners.schema import (
    CAPABILITY_COLUMNS,
    CAPABILITY_UNIQUE_COLUMNS,
    CHILD_TABLE_SPECS,
    JSON_COLUMNS,
    PATTERN_B_CAPABILITIES,
)
from atoami.vocabulary import ArtifactType, Capability

DATA_MODEL_CHAPTER = Path("docs/design/03-data-model.md")
NORMALIZED_SCHEMA_CHAPTER = Path("docs/design/10-normalized-schema.md")

#: `    MEMORY_DIR    = "memory_dir"     # comment` -> ("MEMORY_DIR", "memory_dir")
_MEMBER = re.compile(r'^\s+([A-Z0-9_]+)\s*=\s*"([a-z0-9_]+)"', re.MULTILINE)

#: The chapter states each table's key as one `UNIQUE(col, col, ...)` code span.
_UNIQUE_DECLARATION = re.compile(r"`UNIQUE\(([^)]*)\)`")


def _enum_block(heading: str) -> list[tuple[str, str]]:
    """Return the (name, value) pairs of the python block that follows a heading.

    Raises rather than returning nothing when the block cannot be found, so that
    restructuring the chapter fails loudly instead of quietly disabling the check.
    """
    chapter = DATA_MODEL_CHAPTER.read_text(encoding="utf-8")
    try:
        fence_start = chapter.index("```python", chapter.index(heading))
        fence_end = chapter.index("```", fence_start + len("```python"))
    except ValueError as exc:  # pragma: no cover -- only reachable if the chapter is restructured
        msg = f"no python block found under {heading!r} in {DATA_MODEL_CHAPTER}"
        raise AssertionError(msg) from exc

    members = _MEMBER.findall(chapter[fence_start:fence_end])
    assert members, f"the python block under {heading!r} parsed to zero members; the format changed"
    return members


def _unique_key_of(heading: str) -> tuple[str, ...]:
    """Return the columns of the first `UNIQUE(...)` span following a chapter 10 heading.

    Raises rather than returning nothing when the span cannot be found, so that
    restructuring the chapter fails loudly instead of quietly disabling the check.
    """
    chapter = NORMALIZED_SCHEMA_CHAPTER.read_text(encoding="utf-8")
    try:
        section_start = chapter.index(heading)
    except ValueError as exc:  # pragma: no cover -- only reachable if the chapter is restructured
        msg = f"no {heading!r} section found in {NORMALIZED_SCHEMA_CHAPTER}"
        raise AssertionError(msg) from exc

    declaration = _UNIQUE_DECLARATION.search(chapter, section_start)
    assert declaration is not None, f"no UNIQUE(...) declaration follows {heading!r} in {NORMALIZED_SCHEMA_CHAPTER}"
    return tuple(column.strip() for column in declaration.group(1).split(","))


class TestDesignChapterParity:
    """3.2.1: the chapter and the enum hold one value set, checked rather than remembered."""

    def test_artifact_type_matches_section_3_1(self) -> None:
        assert _enum_block("## 3.1 ArtifactType") == [(member.name, member.value) for member in ArtifactType]

    def test_capability_matches_section_3_2(self) -> None:
        # The memory members come from the plugin catalog, the SRUM members from the table catalog and the browser members
        # from the browser catalog, not from the chapter's list (3.2.1); test_volatility_catalog.py, test_srum_runner.py
        # and test_browser_catalog.py hold them to their catalogs.
        assert _enum_block("## 3.2 Capability") == [
            (member.name, member.value)
            for member in Capability
            if not member.value.startswith(("vol_", "srum_", "chromium_", "firefox_", "ie_", "mpfs_"))
        ]


class TestNormalizedSchemaCoverage:
    """8章: every Capability is either in the three lookups or declared pattern B."""

    @pytest.mark.parametrize(
        ("name", "lookup"),
        [
            ("CAPABILITY_COLUMNS", CAPABILITY_COLUMNS),
            ("CAPABILITY_UNIQUE_COLUMNS", CAPABILITY_UNIQUE_COLUMNS),
            ("JSON_COLUMNS", JSON_COLUMNS),
        ],
    )
    def test_lookup_covers_every_pattern_a_capability(self, name, lookup) -> None:
        expected = {member.value for member in Capability} - PATTERN_B_CAPABILITIES
        assert set(lookup) == expected, f"{name} does not cover exactly the pattern-A capabilities"

    def test_the_declarations_name_exactly_the_capabilities(self) -> None:
        """14.8: the names of the ``CapabilitySpec`` set are the members of ``Capability``, no more and no fewer."""
        assert set(CAPABILITY_SPECS) == {member.value for member in Capability}

    def test_pattern_b_capabilities_are_real_capabilities(self) -> None:
        """A renamed Capability must not leave a stale name excusing a missing lookup."""
        assert PATTERN_B_CAPABILITIES.issubset({member.value for member in Capability})

    def test_memory_capabilities_unique_key_matches_section_10_1(self) -> None:
        """10.1: the plugin and the row's position in its output are what identify a memory row.

        The chapter is the specification, so the columns are read from it rather than restated here: dropping
        ``row_index`` on either side alone would otherwise pass, and 14.2's duplicate-record policy classifies
        a capability by whether it has a UNIQUE key at all.
        """
        expected = _unique_key_of("### 共通カラムと一意性")
        memory = [member.value for member in Capability if member.value.startswith("vol_")]
        flat = [name for name in memory if name not in PATTERN_B_CAPABILITIES]

        assert memory
        assert {CAPABILITY_UNIQUE_COLUMNS[name] for name in flat} == {expected}
        # A pattern-B memory capability keeps the same key on its parent table (10.1「時刻を2つ以上持つCapability」).
        pattern_b = [name for name in memory if name in PATTERN_B_CAPABILITIES]
        assert pattern_b
        assert {index.columns for name in pattern_b for index in CHILD_TABLE_SPECS[name].unique_indexes} == {expected}


class TestExtractProfileArtifactTypes:
    """15.4節: profiles name artifact types as strings, so the enum is what validates them."""

    def test_shipped_profiles_name_known_artifact_types(self) -> None:
        for profile in load_profiles(DEFAULT_PROFILES_DIR):
            for target in profile.targets:
                assert target.artifact_type in ArtifactType

    def test_unknown_artifact_type_is_rejected_while_loading(self, tmp_path: Path) -> None:
        profile = tmp_path / "broken.yaml"
        profile.write_text(
            "schema_version: '1.0'\n"
            "name: broken\n"
            "os: windows\n"
            "targets:\n"
            "  - artifact_type: evtx_directory\n"
            "    paths: ['/Windows/System32/winevt/Logs/*.evtx']\n",
            encoding="utf-8",
        )

        with pytest.raises(ExtractProfileError, match="E_EXTRACT_PROFILE_INVALID"):
            load_profiles(tmp_path)
