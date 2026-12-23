# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""``search_strings`` over the strings of NTFS free clusters (docs/mcp/06-evidence-access.md「未確保領域の文字列」, UNS-009, UNS-010, UNS-014).

The artifact is laid out the way extract publishes it: a directory of two strings TSVs and the segment table, an extract manifest
that records each file's size and the directory's hash, and a ``case.yaml`` entry that carries the same hash.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from atoami.core import integrity
from atoami.core.case import _sha256_for_path
from atoami.mcp import evidence_target
from atoami.mcp import search_strings as search_module
from tests.mcp_harness import error, make_context, ok, write_case
from tests.test_mcp_search_strings import _context, requires_rg

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.context import McpContext

CASE_ID = "IR-U"
HOST = "WS01"
ARTIFACT = "unallocated_strings-001"
ASCII_TSV = "strings-ascii.tsv"
WIDE_TSV = "strings-utf16le-ascii.tsv"
SEGMENTS = "segments.tsv"

ASCII_LINES = [(1000, "ASCII", "alpha needle one"), (2000, "ASCII", "beta"), (5000, "ASCII", "needle two"), (9000, "ASCII", "gamma needle")]
WIDE_LINES = [(1500, "UTF16LE", "wide needle")]


def _tsv_bytes(lines: list[tuple[int, str, str]], eol: str = "\n") -> bytes:
    return "".join(f"{offset:020d}\t{encoding}\t{text}{eol}" for offset, encoding, text in lines).encode("utf-8")


class _Published:
    """An ``unallocated_strings`` artifact that can be published again, as extract does it, in whole or in part."""

    def __init__(self, tmp_path: Path) -> None:
        self.cases = tmp_path / "cases"
        self.case_dir = self.cases / CASE_ID
        self.root = self.case_dir / HOST / "extracted" / "disk_image-001" / "p2" / "unallocated_strings"
        self.manifest = self.case_dir / HOST / "extracted" / "disk_image-001" / "extract_manifest.json"
        self.write_files(ASCII_LINES, WIDE_LINES)
        write_case(self.cases, CASE_ID, hosts=[{"host_id": HOST, "hostname": None, "os": "windows", "artifacts": [self._entry()]}])
        self.write_manifest()

    def write_files(self, ascii_lines: list[tuple[int, str, str]], wide_lines: list[tuple[int, str, str]]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ASCII_TSV).write_bytes(_tsv_bytes(ascii_lines))
        (self.root / WIDE_TSV).write_bytes(_tsv_bytes(wide_lines))
        (self.root / SEGMENTS).write_text("1024\t1024\t65536\n8192\t4096\t65536\n", encoding="ascii")

    def _entry(self) -> dict[str, Any]:
        return {
            "artifact_id": ARTIFACT,
            "type": "unallocated_strings",
            "path": str(self.root),
            "sha256": _sha256_for_path(self.root),
            "registered_at": "2026-01-01T00:00:00Z",
            "metadata": {"derived_from": {"artifact_id": "disk_image-001", "partition_key": "p2"}},
        }

    def write_manifest(self, *, sha256: str | None = None) -> None:
        files = [
            {"relative_path": path.name, "size": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
            for path in sorted(self.root.iterdir())
        ]
        document = {"volumes": [{"derived_artifacts": [{"artifact_id": ARTIFACT, "sha256": sha256 or _sha256_for_path(self.root), "files": files}]}]}
        self.manifest.write_text(json.dumps(document), encoding="utf-8")

    def register(self) -> None:
        """Write the registered ``sha256`` (the last step of an extract)."""
        path = self.case_dir / "case.yaml"
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        document["hosts"][0]["artifacts"][0]["sha256"] = _sha256_for_path(self.root)
        path.write_text(yaml.safe_dump(document), encoding="utf-8")

    def regenerate(self, ascii_lines: list[tuple[int, str, str]]) -> None:
        """What an extract that made other TSVs does: the files, the manifest, then the registration."""
        self.write_files(ascii_lines, WIDE_LINES)
        self.write_manifest()
        self.register()


@pytest.fixture
def published(tmp_path: Path) -> _Published:
    return _Published(tmp_path)


def _call(context: McpContext, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the tool's own arguments
    return ok(context, "search_strings", {"case_id": CASE_ID, "host_id": HOST, **arguments})


def _failure(context: McpContext, **arguments: Any) -> dict[str, Any]:  # noqa: ANN401 -- the tool's own arguments
    return error(context, "search_strings", {"case_id": CASE_ID, "host_id": HOST, **arguments})


def _ctx(published: _Published, tmp_path: Path, **kwargs: Any) -> McpContext:  # noqa: ANN401 -- see _context
    return _context(published.cases, tmp_path, **kwargs)


# --- UNS-009 ---------------------------------------------------------------------------------------------------------------------


@requires_rg
def test_uns_009_a_literal_finds_strings_at_their_volume_offsets_without_a_hash(published: _Published, tmp_path: Path) -> None:
    body = _call(_ctx(published, tmp_path), artifact_id=ARTIFACT, pattern="needle", limit=50)

    found = {(item["path"], item["offset"], item["encoding"], item["text"]) for item in body["items"]}
    assert found == {
        (ASCII_TSV, 1000, "ascii", "alpha needle one"),
        (ASCII_TSV, 5000, "ascii", "needle two"),
        (ASCII_TSV, 9000, "ascii", "gamma needle"),
        (WIDE_TSV, 1500, "utf16le", "wide needle"),
    }
    assert all(item["kind"] == "string" and "sha256" not in item for item in body["items"])
    assert body["warnings"] == []


@requires_rg
def test_uns_009_a_regular_expression_matches_inside_the_string_field(published: _Published, tmp_path: Path) -> None:
    body = _call(_ctx(published, tmp_path), artifact_id=ARTIFACT, pattern="^needle", regex=True, limit=50)

    # The anchor does not match the start of the string, as for the memory image's TSV (the string starts after the offset).
    assert body["items"] == []
    body = _call(_ctx(published, tmp_path), artifact_id=ARTIFACT, pattern="needle (two|one)", regex=True, limit=50)
    assert {item["text"] for item in body["items"]} == {"alpha needle one", "needle two"}


@pytest.mark.parametrize(
    ("low", "high", "expected"), [(1000, 5000, ["alpha needle one", "beta", "needle two"]), (1001, 8999, ["beta", "needle two"])]
)
def test_uns_009_a_range_of_the_tsv_itself_is_read_without_a_pattern(
    published: _Published, tmp_path: Path, low: int, high: int, expected: list[str]
) -> None:
    body = _call(_ctx(published, tmp_path, rg=None), artifact_id=ARTIFACT, path=ASCII_TSV, offset_from=low, offset_to=high)

    assert [item["text"] for item in body["items"]] == expected
    assert all(item["path"] == ASCII_TSV and "sha256" not in item for item in body["items"])


def test_uns_009_a_range_without_a_pattern_needs_a_tsv_as_its_path(published: _Published, tmp_path: Path) -> None:
    body = _failure(_ctx(published, tmp_path, rg=None), artifact_id=ARTIFACT, path=SEGMENTS, offset_from=0, offset_to=99)

    assert body["error_code"] == "E_QUERY_INVALID_PARAM"


@requires_rg
def test_uns_009_a_literal_that_is_not_ascii_says_the_strings_are_ascii_only(published: _Published, tmp_path: Path) -> None:
    body = _call(_ctx(published, tmp_path), artifact_id=ARTIFACT, pattern="日本語")

    assert body["items"] == []
    assert "W_EVIDENCE_SEARCH_MEMORY_ASCII_ONLY" in body["warnings"]


@requires_rg
def test_uns_009_the_segment_table_is_not_searched(published: _Published, tmp_path: Path) -> None:
    """The table holds offsets and lengths given to pstrings, not evidence text: a literal only it contains finds nothing, named or not (ADR-0182)."""
    for arguments in ({"artifact_id": ARTIFACT}, {"artifact_id": ARTIFACT, "path": SEGMENTS}, {}):
        body = _call(_ctx(published, tmp_path), pattern="65536", limit=50, **arguments)

        assert body["items"] == [], arguments
        assert body["scanned_bytes"] == 0, arguments


def test_uns_009_the_segment_table_can_still_be_read(published: _Published, tmp_path: Path) -> None:
    read = ok(_ctx(published, tmp_path), "read_evidence_file", {"case_id": CASE_ID, "host_id": HOST, "artifact_id": ARTIFACT, "path": SEGMENTS})

    assert read["content"].startswith("1024\t1024\t65536")


@requires_rg
def test_uns_009_a_search_over_the_whole_host_pages_across_the_tsvs(published: _Published, tmp_path: Path) -> None:
    context = _ctx(published, tmp_path)
    items: list[dict[str, Any]] = []
    cursor = None
    for _ in range(20):
        body = _call(context, pattern="needle", limit=1, **({"cursor": cursor} if cursor else {}))
        items += body["items"]
        cursor = body["page"]["next_cursor"]
        if cursor is None:
            break

    assert sorted((item["path"], item["offset"]) for item in items) == [(ASCII_TSV, 1000), (ASCII_TSV, 5000), (ASCII_TSV, 9000), (WIDE_TSV, 1500)]


# --- UNS-010 ---------------------------------------------------------------------------------------------------------------------


def _read_range(published: _Published, tmp_path: Path) -> dict[str, Any]:
    return _failure(_ctx(published, tmp_path, rg=None), artifact_id=ARTIFACT, path=ASCII_TSV, offset_from=0, offset_to=99_999)


def test_uns_010_a_tsv_of_another_size_than_the_manifest_records_is_not_read(published: _Published, tmp_path: Path) -> None:
    tsv = published.root / ASCII_TSV
    tsv.write_bytes(tsv.read_bytes() + b"x")

    assert _read_range(published, tmp_path)["error_code"] == "E_INPUT_HASH_MISMATCH"


def test_uns_010_a_manifest_that_does_not_record_the_file_or_cannot_be_read_does_not_say_what_the_tsv_must_be(
    published: _Published, tmp_path: Path
) -> None:
    document = json.loads(published.manifest.read_text(encoding="utf-8"))
    document["volumes"][0]["derived_artifacts"][0]["files"] = [
        item for item in document["volumes"][0]["derived_artifacts"][0]["files"] if item["relative_path"] != ASCII_TSV
    ]
    published.manifest.write_text(json.dumps(document), encoding="utf-8")
    assert _read_range(published, tmp_path)["error_code"] == "E_INPUT_HASH_MISMATCH"

    published.manifest.write_text("not json", encoding="utf-8")
    assert _read_range(published, tmp_path)["error_code"] == "E_INPUT_HASH_MISMATCH"

    published.manifest.unlink()
    assert _read_range(published, tmp_path)["error_code"] == "E_INPUT_HASH_MISMATCH"


def test_uns_010_a_tsv_that_is_gone_is_not_read(published: _Published, tmp_path: Path) -> None:
    (published.root / ASCII_TSV).unlink()

    assert _read_range(published, tmp_path)["error_code"] == "E_INPUT_HASH_MISMATCH"


def _watch_hashing(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record the name of every file hashed through any of the places a search reaches the hash function from."""
    hashed: list[str] = []
    real = integrity.sha256_of_file

    def watching(path: Any, check: Any = None) -> str:  # noqa: ANN401 -- the function's own signature
        hashed.append(path.name)
        return real(path, check)

    for module in (integrity, search_module, evidence_target):
        monkeypatch.setattr(module, "sha256_of_file", watching)
    return hashed


@requires_rg
@pytest.mark.parametrize(
    "arguments",
    [
        {"artifact_id": ARTIFACT, "path": ASCII_TSV, "offset_from": 0, "offset_to": 99_999},
        {"artifact_id": ARTIFACT, "pattern": "needle"},
        {"pattern": "needle"},
    ],
)
def test_uns_010_the_tsvs_are_read_without_a_table_and_never_hashed(
    published: _Published, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, arguments: dict[str, Any]
) -> None:
    hashed = _watch_hashing(monkeypatch)
    assert not list(published.case_dir.rglob("integrity*")), "no integrity table exists in this case"

    body = _call(_ctx(published, tmp_path), limit=50, **arguments)

    assert body["items"]
    assert not {ASCII_TSV, WIDE_TSV} & set(hashed)


NOTES = "notes.txt"


def _publish_notes(published: _Published) -> None:
    """A text file next to the TSVs, listed in the manifest and registered like the rest (the segment table is not searched, so it cannot stand for one)."""
    (published.root / NOTES).write_text("note 65536\n", encoding="ascii")
    published.write_manifest()
    published.register()


@requires_rg
def test_uns_010_a_text_file_is_checked_against_the_hash_the_manifest_records(published: _Published, tmp_path: Path) -> None:
    _publish_notes(published)
    (published.root / NOTES).write_text("note 99999\n", encoding="ascii")  # as large as before is not required; the hash is

    body = _failure(_ctx(published, tmp_path), artifact_id=ARTIFACT, pattern="99999")

    assert body["error_code"] == "E_INPUT_HASH_MISMATCH"
    assert body["details"]["path"] == NOTES


def _forge_notes(published: _Published) -> None:
    """Change the text file and make the manifest agree with the change, leaving the directory hash it and case.yaml record as it was."""
    notes = published.root / NOTES
    notes.write_text("note 99999\n", encoding="ascii")
    document = json.loads(published.manifest.read_text(encoding="utf-8"))
    [item] = [item for item in document["volumes"][0]["derived_artifacts"][0]["files"] if item["relative_path"] == NOTES]
    item["sha256"] = hashlib.sha256(notes.read_bytes()).hexdigest()
    item["size"] = notes.stat().st_size
    published.manifest.write_text(json.dumps(document), encoding="utf-8")


@requires_rg
def test_uns_010_manifest_hashes_that_do_not_make_the_registered_hash_are_not_trusted(published: _Published, tmp_path: Path) -> None:
    _publish_notes(published)
    _forge_notes(published)

    body = _failure(_ctx(published, tmp_path), artifact_id=ARTIFACT, pattern="99999")

    assert body["error_code"] == "E_INPUT_HASH_MISMATCH"
    assert body["details"]["path"] == NOTES


@requires_rg
def test_uns_010_a_file_the_manifest_does_not_list_is_not_trusted_either(published: _Published, tmp_path: Path) -> None:
    (published.root / "extra.txt").write_text("not in the manifest", encoding="ascii")

    body = _failure(_ctx(published, tmp_path), artifact_id=ARTIFACT, pattern="65536")

    assert body["error_code"] == "E_INPUT_HASH_MISMATCH"


# --- UNS-014 ---------------------------------------------------------------------------------------------------------------------

NEW_LINES = [(1000, "ASCII", "alpha needle one"), (2000, "ASCII", "other"), (5000, "ASCII", "needle two"), (9000, "ASCII", "gamma needle")]


def _first_page(published: _Published, tmp_path: Path) -> tuple[McpContext, dict[str, Any]]:
    context = _ctx(published, tmp_path, rg=None)
    arguments = {"artifact_id": ARTIFACT, "path": ASCII_TSV, "offset_from": 0, "offset_to": 99_999, "limit": 2}
    body = _call(context, **arguments)
    assert body["page"]["next_cursor"] is not None
    return context, {**arguments, "cursor": body["page"]["next_cursor"]}


def _assert_changed(body: dict[str, Any]) -> None:
    assert body["error_code"] == "E_QUERY_STORE_CHANGED"
    assert body["details"]["reason"] == "targets_changed"


def test_uns_014_a_cursor_does_not_follow_a_regenerated_tsv(published: _Published, tmp_path: Path) -> None:
    context, next_page = _first_page(published, tmp_path)

    published.regenerate(NEW_LINES)

    _assert_changed(_failure(context, **next_page))


def test_uns_014_a_tsv_replaced_under_a_new_registration_of_the_same_id_is_a_change_too(published: _Published, tmp_path: Path) -> None:
    context, next_page = _first_page(published, tmp_path)

    # Deleted and registered again under the same id: the files and the registration are all new.
    published.regenerate([(1000, "ASCII", "another run, another bytes")])

    _assert_changed(_failure(context, **next_page))


def test_uns_014_a_tsv_regenerated_while_a_page_is_read_is_not_returned(
    published: _Published, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = search_module._tsv_targets  # noqa: SLF001 -- the read starts here
    done: list[bool] = []

    def regenerating(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 -- the function's own signature
        found = real(*args, **kwargs)
        if not done:
            done.append(True)
            published.regenerate(NEW_LINES)
        return found

    monkeypatch.setattr(search_module, "_tsv_targets", regenerating)

    _assert_changed(_failure(_ctx(published, tmp_path, rg=None), artifact_id=ARTIFACT, path=ASCII_TSV, offset_from=0, offset_to=99_999))


def test_uns_014_a_search_while_extract_is_between_the_manifest_and_the_registration_is_refused(published: _Published, tmp_path: Path) -> None:
    context, next_page = _first_page(published, tmp_path)

    # Extract has put the new TSVs and the manifest in place and has not yet rewritten the sha256 in case.yaml.
    published.write_files(NEW_LINES, WIDE_LINES)
    published.write_manifest()

    _assert_changed(_failure(context, **next_page))
    _assert_changed(_failure(context, artifact_id=ARTIFACT, path=ASCII_TSV, offset_from=0, offset_to=99_999))
    _assert_changed(_failure(context, artifact_id=ARTIFACT, path=ASCII_TSV, offset_from=0, offset_to=99_999, limit=2))

    published.register()
    assert len(_call(context, artifact_id=ARTIFACT, path=ASCII_TSV, offset_from=0, offset_to=99_999)["items"]) == len(NEW_LINES)


def test_a_search_of_an_unchanged_artifact_pages_to_its_end(published: _Published, tmp_path: Path) -> None:
    context, next_page = _first_page(published, tmp_path)

    body = _call(context, **next_page)

    assert [item["offset"] for item in body["items"]] == [5000, 9000]
    assert body["page"]["next_cursor"] is None
    assert make_context(published.cases) is not None


# --- SRS-021: scanned_string_bytes -------------------------------------------------------------------------------------------


def _tsv_sizes(published: _Published) -> int:
    return sum((published.root / name).stat().st_size for name in (ASCII_TSV, WIDE_TSV))


@requires_rg
def test_srs_021_an_unallocated_search_reports_its_tsv_bytes_apart_from_scanned_bytes(published: _Published, tmp_path: Path) -> None:
    body = _call(_ctx(published, tmp_path), artifact_id=ARTIFACT, pattern="needle", limit=50)

    assert body["scanned_string_bytes"] == _tsv_sizes(published)
    assert body["scanned_bytes"] == 0  # the segment table is not searched, so no text was read


@requires_rg
def test_srs_021_the_pages_of_a_limited_search_add_up_to_the_one_page_value(published: _Published, tmp_path: Path) -> None:
    context = _ctx(published, tmp_path)
    whole = _call(context, artifact_id=ARTIFACT, pattern="needle", limit=50)["scanned_string_bytes"]

    totals: list[int] = []
    cursor = None
    for _ in range(20):
        body = _call(context, artifact_id=ARTIFACT, pattern="needle", limit=1, **({"cursor": cursor} if cursor else {}))
        totals.append(body["scanned_string_bytes"])
        cursor = body["page"]["next_cursor"]
        if cursor is None:
            break

    assert len(totals) > 2
    assert sum(totals) == whole == _tsv_sizes(published)


@requires_rg
def test_srs_021_a_first_page_is_responsible_up_to_the_row_read_ahead(published: _Published, tmp_path: Path) -> None:
    """The ASCII TSV's rows are 1000, 2000, 5000, 9000: a one-match page ends where the next match (5000) starts, and that row is the next page's."""
    first = _call(_ctx(published, tmp_path), artifact_id=ARTIFACT, path=ASCII_TSV, pattern="needle", limit=1)

    owned = len(_tsv_bytes(ASCII_LINES[:2]))  # the rows before the lookahead match (alpha needle one, beta); needle two starts the next page
    assert [item["offset"] for item in first["items"]] == [1000]
    assert first["scanned_string_bytes"] == owned


def test_srs_021_a_range_counts_only_the_rows_in_it(published: _Published, tmp_path: Path) -> None:
    body = _call(_ctx(published, tmp_path, rg=None), artifact_id=ARTIFACT, path=ASCII_TSV, offset_from=1001, offset_to=8999)

    assert body["scanned_string_bytes"] == len(_tsv_bytes(ASCII_LINES[1:3]))  # beta and needle two; not the rows outside the range
    assert body["scanned_bytes"] == 0


@requires_rg
def test_srs_021_the_text_of_the_artifact_goes_to_scanned_bytes_and_the_tsvs_to_the_other(published: _Published, tmp_path: Path) -> None:
    _publish_notes(published)

    body = _call(_ctx(published, tmp_path), artifact_id=ARTIFACT, pattern="note", limit=50)

    assert [item["path"] for item in body["items"]] == [NOTES]
    assert body["scanned_bytes"] == (published.root / NOTES).stat().st_size
    assert body["scanned_string_bytes"] == _tsv_sizes(published)
