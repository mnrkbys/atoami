# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
r"""Names of a tar come out the same from the Windows 7-Zip as from the Linux one (docs/mcp/06-evidence-access.md「名前の文字コード」).

The Windows 7-Zip prints a byte that is no UTF-8 as ``U+EF00`` plus the byte and a ``\`` of a name as ``U+F05C``, which a name that
holds those characters cannot be told from, so the application reads a tar there one character for each byte. The expected values here
are worked out from the stored bytes, and the same test runs on every platform with the real 7-Zip.
"""

from __future__ import annotations

import io
import sys
import tarfile
from typing import TYPE_CHECKING

import pytest

from atoami.runners.files import sevenzip
from tests.test_sevenzip_extract import _output
from tests.test_sevenzip_extract import _run as _extract
from tests.test_sevenzip_list import SEVENZIP, _case, _fast_start_watch, _result, _run, _status, needs_sevenzip

if TYPE_CHECKING:
    from pathlib import Path

#: ``(format of the entry, stored bytes of its name)``: every way a tar stores a name, in one archive.
NAMES: list[tuple[int, bytes]] = [
    (tarfile.GNU_FORMAT, "表示.txt".encode("cp932")),  # second bytes 0x5C
    (tarfile.GNU_FORMAT, "ソフト/能力.txt".encode("cp932")),
    (tarfile.GNU_FORMAT, b"a\\b.txt"),
    (tarfile.PAX_FORMAT, "日本/ユニコード.txt".encode()),  # in a PAX header
    (tarfile.PAX_FORMAT, ("長" * 40 + ".txt").encode()),
    (tarfile.GNU_FORMAT, ("表" * 60).encode("cp932")),  # a GNU long name
    (tarfile.USTAR_FORMAT, b"p" * 90 + b"/" + "表".encode("cp932")),  # split into prefix and name
    (tarfile.GNU_FORMAT, "\uef95g".encode()),  # really holds what 7-Zip prints for the byte 0x95
    (tarfile.GNU_FORMAT, "\uf05cg".encode()),  # and for a backslash
    (tarfile.GNU_FORMAT, b"c\x85\x9b"),
    (tarfile.GNU_FORMAT, b"lf\nx"),
    (tarfile.GNU_FORMAT, b"cr\ry"),
]
#: Names no extraction may write.
REFUSED: list[bytes] = [b"a\\..\\..\\b", b"/abs", b"..\\up"]
LINK_TARGET = b"x\\y/" + "表".encode("cp932")


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    _fast_start_watch.__wrapped__(monkeypatch)


def _tar() -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", encoding="latin-1", format=tarfile.GNU_FORMAT) as archive:
        for number, (form, raw) in enumerate(NAMES + [(tarfile.GNU_FORMAT, raw) for raw in REFUSED]):
            archive.format = form
            # A PAX header holds the characters as UTF-8; the others hold the bytes, one character each.
            info = tarfile.TarInfo(raw.decode("utf-8" if form == tarfile.PAX_FORMAT else "latin-1"))
            content = f"content{number}".encode()
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
        archive.format = tarfile.GNU_FORMAT
        for name, kind in (("sym", tarfile.SYMTYPE), ("hard", tarfile.LNKTYPE)):
            info = tarfile.TarInfo(name)
            info.type, info.linkname = kind, LINK_TARGET.decode("latin-1")
            archive.addfile(info)
    return buffer.getvalue()


def _shown(raw: bytes) -> tuple[str, str | None]:
    """``(path, path_hex)`` of a stored name under ``name_encoding=cp932``; 7-Zip prints a newline, and on Windows a CR, as ``_``."""
    raw = raw.replace(b"\n", b"_")
    if sys.platform == "win32":
        raw = raw.replace(b"\r", b"_")
    name, path_hex, _exact = sevenzip.decode_name(raw, "cp932")
    return name, path_hex


@needs_sevenzip
def test_a_tar_lists_its_stored_names_and_link_targets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-018."""
    context, case_dir = _case(tmp_path, {"n.tar": _tar()}, executable=SEVENZIP)

    operation_id = _run(context, case_dir, monkeypatch, "n.tar", name_encoding="cp932")

    assert _status(context, operation_id).state == "completed", _status(context, operation_id).message
    items = _result(context, operation_id).items
    expected = [_shown(raw) for _form, raw in NAMES] + [_shown(raw) for raw in REFUSED]
    assert [(row["path"], row["path_hex"]) for row in items[: len(expected)]] == expected
    assert [(row["path"], row["link_target"]) for row in items[len(expected) :]] == [(name, _shown(LINK_TARGET)[0]) for name in ("sym", "hard")]


@needs_sevenzip
def test_a_tar_is_extracted_under_the_same_names_and_never_outside(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-019: a ``\\`` separates in the written path, so one that climbs is refused."""
    context, case_dir = _case(tmp_path, {"n.tar": _tar()}, executable=SEVENZIP)

    operation_id = _extract(context, case_dir, monkeypatch, "n.tar", name_encoding="cp932")

    status = _status(context, operation_id)
    assert status.state == "completed", (status.message, status.tool_error)
    files = _output(case_dir)[0]
    refused = {(target["name"], target["reason"]) for target in status.dump_failures.model_dump()["targets"]}
    assert {(raw.decode(), "invalid_name") for raw in REFUSED} <= refused
    written = {name.replace("\\", "/"): f"content{number}".encode() for number, (name, _hex) in enumerate(_shown(raw) for _form, raw in NAMES)}
    assert files == {name: content for name, content in written.items() if (name, "invalid_name") not in refused}
    assert {"表示.txt", "ソフト/能力.txt", "a/b.txt", "\uef95g", "\uf05cg", "p" * 90 + "/表", "表" * 60} <= set(files)
    assert not list(tmp_path.rglob("up"))


@needs_sevenzip
def test_paths_select_items_of_a_tar_by_the_names_listed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """SZP-020: 7-Zip is given the names as it printed them."""
    context, case_dir = _case(tmp_path, {"n.tar": _tar()}, executable=SEVENZIP)
    wanted = ["表示.txt", "ソフト/能力.txt", "a\\b.txt", "日本/ユニコード.txt", "\uef95g", "\uf05cg"]

    operation_id = _extract(context, case_dir, monkeypatch, "n.tar", name_encoding="cp932", paths=wanted)

    status = _status(context, operation_id)
    assert (status.state, status.warnings) == ("completed", []), (status.message, status.tool_error)
    assert set(_output(case_dir)[0]) == {name.replace("\\", "/") for name in wanted}
