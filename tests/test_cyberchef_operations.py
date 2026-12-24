# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The operations ``cyberchef.bake`` accepts (docs/design/14-quality-and-ops.md 14.58 CCF-010, docs/mcp/06-evidence-access.md「レシピ」).

What a recipe may name is the packaged roster of the pinned version's Node API, less the exclusions in code. The roster is checked
against the real package (skipped without it), so a version cannot be pinned without the list being looked at again.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest

from atoami.runners.files import cyberchef
from atoami.runners.files.cyberchef_ops import (
    EXCLUDED_OPERATIONS,
    NETWORK_OPERATIONS,
    NODE_API_ABSENT_OPERATIONS,
    ROSTER,
    allowed_operations,
    pinned_version,
    roster,
    sanitise,
)
from tests.cyberchef_support import installed

LIMITS = cyberchef.Limits(max_input_bytes=65536, max_file_bytes=2**28, max_recipe_bytes=2**20)
_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_JSON = _ROOT / "config" / "cyberchef" / "package.json"

#: SHA-256 of the roster's operation names as last reviewed: none that a recipe may name reaches the network.
#: Change it only after that review (the test below says how); regenerating the roster alone must not pass.
REVIEWED_OPERATIONS_SHA256 = "32d327ee20640d5b44bb65095e0f252edee441f02e901421ae7aaeced8a02acf"

requires_cyberchef = pytest.mark.skipif(installed() is None, reason="Node.js and CyberChef are not installed (setup-tools install --tool cyberchef)")


def _accepts(name: str) -> str | None:
    """The name the recipe check keeps for ``name``, or ``None`` when it refuses it."""
    try:
        return cyberchef.validate_args(
            {"recipe": [{"op": name}], "input": "x"}, path_given=False, allowed=allowed_operations(), limits=LIMITS
        ).operations[0]
    except cyberchef.CyberchefParamError:
        return None


def test_the_roster_is_for_the_cyberchef_version_the_repository_pins() -> None:
    """CCF-010: a version change in ``config/cyberchef/package.json`` without a new roster is caught."""
    pinned = json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))["dependencies"]["cyberchef"]

    assert pinned_version() == pinned


def test_the_operations_of_the_roster_have_been_reviewed() -> None:
    """CCF-010 (without the package): an operation new to the roster is accepted in a recipe as it is, so someone has to look at it first."""
    operations = roster()["operations"]
    assert isinstance(operations, dict)

    digest = hashlib.sha256("\n".join(sorted(operations.values())).encode("utf-8")).hexdigest()

    assert digest == REVIEWED_OPERATIONS_SHA256, (
        f"The operations of {ROSTER.name} changed. Look at each added one (git diff of the file) in the CyberChef source and add the "
        f"ones that reach the network to NETWORK_OPERATIONS; then set REVIEWED_OPERATIONS_SHA256 to {digest}."
    )


def test_the_third_party_notice_names_the_pinned_version() -> None:
    """The roster is CyberChef's data, so the notice says which version it was taken from."""
    notice = (_ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")

    named = re.findall(r"extracted from CyberChef (\d+\.\d+\.\d+)", notice)

    assert named == [json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))["dependencies"]["cyberchef"]]


def test_every_operation_of_the_roster_but_the_excluded_ones_is_accepted_under_its_shown_name() -> None:
    """CCF-010."""
    excluded = {sanitise(name) for name in EXCLUDED_OPERATIONS}
    operations = roster()["operations"]
    assert isinstance(operations, dict)

    accepted = {key: _accepts(shown) for key, shown in operations.items() if key not in excluded}

    assert len(accepted) > 400
    assert all(kept == operations[key] for key, kept in accepted.items())
    assert {key: _accepts(operations[key]) for key in excluded & set(operations)} == dict.fromkeys(excluded & set(operations))


@pytest.mark.parametrize("name", [*NETWORK_OPERATIONS, *NODE_API_ABSENT_OPERATIONS, "Magic", "Register", "Return", "Subsection", "Nonexistent"])
def test_what_is_excluded_flow_control_or_unknown_is_refused(name: str) -> None:
    """CCF-010: the network operations, the ones the Node API lacks, and the flow control its recipe refuses."""
    assert _accepts(name) is None


def test_the_exclusions_are_listed_once_each() -> None:
    """CCF-010 (without the package): the two groups of exclusions do not overlap."""
    assert len(set(EXCLUDED_OPERATIONS)) == len(EXCLUDED_OPERATIONS) == len(NETWORK_OPERATIONS) + len(NODE_API_ABSENT_OPERATIONS)


@requires_cyberchef
def test_the_roster_is_what_the_installed_node_api_runs_in_a_recipe() -> None:
    """CCF-010: the packaged roster equals ``--operations`` of the installed package; regenerate it when this fails
    (``node atoami/runners/files/cyberchef_runner.mjs --operations <tools/cyberchef/<version>> > atoami/runners/files/cyberchef_operations.json``)."""
    node, directory = installed()  # type: ignore[misc]
    completed = subprocess.run(  # noqa: S603 -- argv list, shell=False
        [str(node), "--no-warnings", str(cyberchef.RUNNER_SCRIPT), "--operations", str(directory)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=300,
    )

    assert json.loads(completed.stdout) == json.loads(ROSTER.read_text(encoding="utf-8"))


@requires_cyberchef
def test_every_excluded_name_exists_in_the_installed_operation_list_or_categories() -> None:
    """CCF-010: an exclusion that names nothing would exclude nothing; each is in the package's operation list or its categories."""
    _, directory = installed()  # type: ignore[misc]
    config = directory / "node_modules" / "cyberchef" / "src" / "core" / "config"
    listed = {sanitise(name) for name in json.loads((config / "OperationConfig.json").read_text(encoding="utf-8"))}
    listed |= {sanitise(name) for category in json.loads((config / "Categories.json").read_text(encoding="utf-8")) for name in category["ops"]}

    assert {sanitise(name) for name in EXCLUDED_OPERATIONS} <= listed
