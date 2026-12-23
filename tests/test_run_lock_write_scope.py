# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The write scope the case run lock publishes (docs/design/07-job-scheduler.md「書き込みスコープ」, ADR-0024).

The scope is what lets a reader that takes no lock tell whether a writer is active over the stores it wants.
Two things make it dangerous when wrong: a scope that is too narrow lets a read through while a store is being
written, and a scope written into somebody else's lock misdescribes its holder. So the tests pin the shape of the
lock file, the rule that only the holder rewrites it, and that every operation publishes what the chapter's table
says it does.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from atoami.core.run_lock import (
    NO_NORMALIZED_WRITE_OPERATIONS,
    adopt_reserved_run_lock,
    case_run_lock,
    read_lock_holder,
    reserve_run_lock,
    rewrite_write_hosts,
    run_lock_path,
)
from atoami.mcp.errors import ToolFailure
from atoami.mcp.read_scope import check_write_scope
from tests.mcp_harness import make_context, write_case

PACKAGE = Path(__file__).resolve().parents[1] / "atoami"
SCHEDULER_DOC = (Path(__file__).resolve().parents[1] / "docs" / "design" / "07-job-scheduler.md").read_text(encoding="utf-8")


def _hold(case_dir: Path, operation_id: str = "op-1", **kwargs: object):
    return case_run_lock(case_dir=case_dir, case_id="IR-1", operation="run", operation_id=operation_id, actor_username="u", **kwargs)


def test_a_lock_taken_without_a_scope_publishes_none(tmp_path: Path) -> None:
    """A missing scope means the whole case: the direction every path that does not say falls to."""
    with _hold(tmp_path):
        assert "write_hosts" not in read_lock_holder(tmp_path)


@pytest.mark.parametrize("scope", [[], ["h1"], ["h1", "h2"]])
def test_a_lock_taken_with_a_scope_publishes_it(tmp_path: Path, scope: list[str]) -> None:
    with _hold(tmp_path, write_hosts=scope):
        assert read_lock_holder(tmp_path)["write_hosts"] == scope


def test_a_reservation_of_an_operation_that_writes_no_normalized_store_publishes_that_from_the_start(tmp_path: Path) -> None:
    """The name settles it: ``[]`` is true before the worker has started, so a read racing the worker's start is not refused (ADR-0270)."""
    for operation in sorted(NO_NORMALIZED_WRITE_OPERATIONS):
        run_lock_path(tmp_path).unlink(missing_ok=True)
        reserve_run_lock(case_dir=tmp_path, case_id="IR-1", operation=operation, operation_id="op-1", actor_username="u")
        holder = read_lock_holder(tmp_path)
        assert (holder["state"], holder["write_hosts"]) == ("reserved", []), operation
        assert adopt_reserved_run_lock(case_dir=tmp_path, operation_id="op-1", write_hosts=[])
        holder = read_lock_holder(tmp_path)
        assert (holder["state"], holder["write_hosts"]) == ("running", []), operation


@pytest.mark.parametrize("operation", ["run", "reanalyze", "delete-host", "delete-artifact", "replace-artifact", "delete-case", "unknown-operation"])
def test_a_reservation_of_any_other_operation_carries_no_scope_and_the_adopter_publishes_its_own(tmp_path: Path, operation: str) -> None:
    """The whole case until the operation says otherwise: ``run`` narrows it itself, the host-scoped ones publish theirs when they adopt."""
    reserve_run_lock(case_dir=tmp_path, case_id="IR-1", operation=operation, operation_id="op-1", actor_username="u")
    assert read_lock_holder(tmp_path)["state"] == "reserved"
    assert "write_hosts" not in read_lock_holder(tmp_path)
    assert adopt_reserved_run_lock(case_dir=tmp_path, operation_id="op-1", write_hosts=["h1"])
    holder = read_lock_holder(tmp_path)
    assert (holder["state"], holder["write_hosts"]) == ("running", ["h1"])


def test_a_read_during_the_reservation_is_refused_only_when_the_operation_may_write_a_store(tmp_path: Path) -> None:
    case_dir = write_case(tmp_path / "cases", "IR-1")
    context = make_context(tmp_path / "cases")
    reserve_run_lock(case_dir=case_dir, case_id="IR-1", operation="extract", operation_id="op-1", actor_username="u")
    check_write_scope(context, "IR-1", None)
    check_write_scope(context, "IR-1", "DC01")
    run_lock_path(case_dir).unlink()
    reserve_run_lock(case_dir=case_dir, case_id="IR-1", operation="run", operation_id="op-2", actor_username="u")
    for host in (None, "DC01"):
        with pytest.raises(ToolFailure) as caught:
            check_write_scope(context, "IR-1", host)
        assert caught.value.error_object.error_code == "E_QUERY_STORE_BUSY"


def test_an_adoption_that_publishes_nothing_leaves_the_scope_missing(tmp_path: Path) -> None:
    """``run`` and ``reanalyze`` adopt before they know their scope; until they narrow it, it is the whole case."""
    reserve_run_lock(case_dir=tmp_path, case_id="IR-1", operation="run", operation_id="op-1", actor_username="u")
    assert adopt_reserved_run_lock(case_dir=tmp_path, operation_id="op-1")
    assert "write_hosts" not in read_lock_holder(tmp_path)


def test_the_holder_can_replace_its_scope_and_nothing_else_changes(tmp_path: Path) -> None:
    with _hold(tmp_path):
        before = read_lock_holder(tmp_path)
        assert rewrite_write_hosts(case_dir=tmp_path, operation_id="op-1", write_hosts=["a", "b"])
        assert rewrite_write_hosts(case_dir=tmp_path, operation_id="op-1", write_hosts=["b"])
        after = read_lock_holder(tmp_path)
    assert after["write_hosts"] == ["b"]
    assert {key: value for key, value in after.items() if key != "write_hosts"} == before


def test_a_scope_is_never_written_into_a_lock_that_is_not_the_callers(tmp_path: Path) -> None:
    """After ``unlock`` another operation may hold the file; writing a scope into it would misdescribe that holder."""
    with _hold(tmp_path, operation_id="op-1"):
        assert not rewrite_write_hosts(case_dir=tmp_path, operation_id="someone-else", write_hosts=["x"])
        assert "write_hosts" not in read_lock_holder(tmp_path)
    assert not rewrite_write_hosts(case_dir=tmp_path, operation_id="op-1", write_hosts=["x"])  # no lock at all
    assert not run_lock_path(tmp_path).exists()
    run_lock_path(tmp_path).write_text("{not json", encoding="utf-8")
    assert not rewrite_write_hosts(case_dir=tmp_path, operation_id="op-1", write_hosts=["x"])  # unreadable: not provably ours
    assert run_lock_path(tmp_path).read_text(encoding="utf-8") == "{not json"


def test_a_rewrite_leaves_a_complete_file_a_reader_can_parse(tmp_path: Path) -> None:
    with _hold(tmp_path, write_hosts=["h1"]):
        for scope in (["h1", "h2"], [], ["h3"]):
            rewrite_write_hosts(case_dir=tmp_path, operation_id="op-1", write_hosts=scope)
            assert json.loads(run_lock_path(tmp_path).read_text(encoding="utf-8"))["write_hosts"] == scope


# --- every operation publishes what the chapter's table says -------------------------------------------------------


def _documented_scopes() -> dict[str, str]:
    """``operation -> scope`` from the chapter's lock table, keeping only the rows this module sets at acquisition."""
    section = SCHEDULER_DOC.split("| 操作 ", 1)[1].split("\n\n", 1)[0]
    scopes: dict[str, str] = {}
    for line in section.splitlines()[2:]:
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        for operation in re.findall(r"`([a-z-]+)`", cells[0]):
            scopes[operation] = cells[2].strip("`")
    return scopes


def _lock_calls() -> dict[str, str | None]:
    """``operation -> source of the write_hosts argument`` (``None`` when absent) for every ``case_run_lock`` call."""
    found: dict[str, str | None] = {}
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "case_run_lock":
                keywords = {keyword.arg: keyword.value for keyword in node.keywords}
                operation = keywords.get("operation")
                if isinstance(operation, ast.Constant):
                    scope = keywords.get("write_hosts")
                    found[operation.value] = ast.unparse(scope) if scope is not None else None
    return found


def test_each_command_publishes_the_scope_the_table_gives_it() -> None:
    documented = _documented_scopes()
    calls = _lock_calls()
    expected = {
        "extract": "[]",
        "prune-extracted": "[]",
        "add-host": "[]",
        "add-artifact": "[]",
        "verify-artifact": "[]",
        "delete-host": "[args.host_id]",
        "delete-artifact": "[args.host_id]",
        "replace-artifact": "[args.host_id]",
        "delete-case": None,
        "create-case": None,
    }
    for operation, source in expected.items():
        assert operation in documented, operation
        shown = documented[operation]
        wording = {"[]": "[]", "[args.host_id]": "[<host_id>]", None: "欠落（ケース全体）"}  # noqa: RUF001 -- the chapter's own wording
        assert shown == wording[source], (operation, shown)
        assert calls[operation] == source, operation


def test_the_operations_that_reserve_an_empty_scope_are_exactly_those_that_publish_one() -> None:
    """A name added to one side and not the other would publish a scope at the reservation that the operation does not keep (or the reverse)."""
    published_empty = {operation for operation, source in _lock_calls().items() if source == "[]"}
    assert published_empty == NO_NORMALIZED_WRITE_OPERATIONS
