# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Check the generated tables of docs/supported-artifacts.md against the configuration and the code."""

import re
import subprocess
import sys
from pathlib import Path

from atoami.vocabulary import ArtifactType


def test_supported_artifacts_tables_are_current() -> None:
    generator = Path(__file__).resolve().parents[1] / "scripts" / "supported_artifacts" / "generate.py"
    subprocess.run([sys.executable, str(generator), "--check"], check=True)  # noqa: S603 -- repository-owned generator


def test_the_register_evidence_table_lists_every_type_that_is_registered() -> None:
    page = (Path(__file__).resolve().parents[1] / "docs" / "supported-artifacts.md").read_text(encoding="utf-8")
    section = page.split("## Register evidence")[1].split("\n## ")[0]
    listed = re.findall(r"^\| `([a-z_]+)` \|", section, flags=re.MULTILINE)
    # the types `add-artifact --type list` prints; the other two are made by the tool
    registered = {item.value for item in ArtifactType} - {ArtifactType.DERIVED_FILES.value, ArtifactType.UNALLOCATED_STRINGS.value}
    assert sorted(listed) == sorted(registered)
