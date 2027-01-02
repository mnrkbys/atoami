# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The Outlook runners (docs/design/10-normalized-schema.md 10.23), with Juntei replaced by a fake.

The fake writes JSON Lines in the shape Juntei 1.5.1 writes them. Every value here is made up.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.juntei import outlook
from atoami.runners.juntei.outlook import OutlookAttachmentsRunner, OutlookItemsRunner
from atoami.vocabulary import ArtifactType


def _run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: Any,  # noqa: ANN401 -- either of the two runners
    records: list[dict[str, Any]],
    *,
    files: tuple[str, ...],
    stdout: str = "",
) -> tuple[list[dict[str, Any]], list[str]]:
    artifact = tmp_path / "artifact"
    for name in files:
        (artifact / name).parent.mkdir(parents=True, exist_ok=True)
        (artifact / name).write_bytes(b"x")

    def run_tool(command: list[str], *, tool_name: str) -> subprocess.CompletedProcess[str]:
        assert tool_name == "juntei"
        assert "--extract-attachments" not in command
        # Juntei names every file with the folder it was given in front.
        lines = [json.dumps(record | {"SourceFile": f"{artifact}/{record['SourceFile']}"}) for record in records]
        Path(command[command.index("-o") + 1]).write_text("".join(line + "\n" for line in lines), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, stdout.format(folder=artifact), "")

    monkeypatch.setattr(outlook, "run_tool", run_tool)
    capability = "outlook_items" if runner is OutlookItemsRunner else "outlook_attachments"
    context = RunContext(
        host_id="host-1", artifact_id="a-001", artifact_type=ArtifactType.OUTLOOK_DIR, capability=capability, output_dir=tmp_path / "out"
    )
    tool = tmp_path / "juntei"
    tool.write_bytes(b"")
    db_path = runner().run(context=context, tool_path=tool, artifact_path=artifact)
    json_path = tmp_path / "readback.json"
    runner().export_db_to_json(db_path=db_path, json_path=json_path, capability=capability)
    return json.loads(json_path.read_text(encoding="utf-8")), context.warnings


def _item(source_file: str, item_id: str, **values: object) -> dict[str, Any]:
    return dict.fromkeys(outlook._ITEM_FIELDS) | {"Table": "Items", "SourceFile": source_file, "ItemID": item_id} | values  # noqa: SLF001


def _recipient(source_file: str, item_id: str, kind: str, name: str, address: str | None) -> dict[str, Any]:
    values = {"Table": "Recipients", "SourceFile": source_file, "ItemID": item_id, "RecipientType": kind, "Name": name}
    return values | {"Address": address, "SMTP-Address": None}


def _file(source_file: str, problems: int = 0) -> dict[str, Any]:
    return {"Table": "Files", "SourceFile": source_file, "Problems": problems}


def test_items_take_their_recipients_and_kind_values_from_the_same_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    records = [
        _item("a/one.ost", "5", Subject="first", SubmitTime="2024-03-05T09:12:44.123456700Z", To="Shown Name", SenderAddress="/o=ex"),
        _item("b/one.ost", "5", Subject="second", MessageClass="IPM.Appointment", CreationTime="2024-03-06T00:00:00Z", Hidden=True),
        _recipient("a/one.ost", "5", "To", "To One", "one@example.com"),
        _recipient("a/one.ost", "5", "To", "To Two", None),
        _recipient("a/one.ost", "5", "Bcc", "Blind", "blind@example.com"),
        {"Table": "Calendar", "SourceFile": "b/one.ost", "ItemID": "5", "StartTime": "2024-03-07T01:00:00Z", "Subject": "second", "Location": ""},
        _file("a/one.ost"),
        _file("b/one.ost"),
    ]

    rows, warnings = _run(tmp_path, monkeypatch, OutlookItemsRunner, records, files=("a/one.ost", "b/one.ost"))

    assert warnings == []
    by_file = {row["source_file"]: row for row in rows}
    first, second = by_file["a/one.ost"], by_file["b/one.ost"]
    assert (first["time_kind"], first["timestamp"]) == ("submit_time", "2024-03-05T09:12:44.123456Z")
    assert (first["to"], first["cc"], first["bcc"]) == ("To One <one@example.com>; To Two", None, "Blind <blind@example.com>")
    assert first["sender_address"] == "/o=ex"
    assert first["details"]["display_to"] == "Shown Name"
    assert (second["time_kind"], second["hidden"], second["to"]) == ("creation_time", True, None)
    assert second["details"]["calendar"] == {"start_time": "2024-03-07T01:00:00Z"}
    # The lookup of the other tables is a working file, not an output.
    assert not list((tmp_path / "out").rglob("lookup.sqlite"))


def test_attachments_are_rows_without_content(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    attachment = dict.fromkeys(outlook._ATTACHMENT_FIELDS) | {  # noqa: SLF001
        "Table": "Attachments",
        "SourceFile": "one.pst",
        "ItemID": 7,
        "Index": 0,
        "Filename": "report.xlsx",
        "Size": 12,
        "SHA256": "a" * 64,
        "Inline": False,
    }

    rows, warnings = _run(tmp_path, monkeypatch, OutlookAttachmentsRunner, [attachment, _file("one.pst")], files=("one.pst",))

    assert warnings == []
    [row] = rows
    assert (row["source_file"], row["item_id"], row["attachment_index"], row["filename"], row["inline"]) == (
        "one.pst",
        "7",
        0,
        "report.xlsx",
        False,
    )


def test_a_file_that_was_not_read_and_a_counted_problem_are_warned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, warnings = _run(
        tmp_path,
        monkeypatch,
        OutlookItemsRunner,
        [_item("good.pst", "1"), _file("good.pst", problems=2)],
        files=("good.pst", "broken.pst", "junk.msg", "note.txt"),
        stdout="Could not parse {folder}/broken.pst: failed to fill whole buffer\n",
    )

    assert [warning.split(":")[0] for warning in warnings] == ["W_JUNTEI_FILE_UNREADABLE", "W_JUNTEI_PROBLEMS"]
    # Two of the three Outlook files were not read; the text file is not one.
    assert "reason=failed to fill whole buffer count=2 first=broken.pst" in warnings[0]
    assert "first=good.pst" in warnings[1]


def test_a_failed_write_leaves_no_lookup_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        msg = "disk failure"
        raise RuntimeError(msg)

    monkeypatch.setattr(OutlookItemsRunner, "_upsert_record", fail)

    # The caught error keeps its traceback, and with it the frames that held the rows.
    with pytest.raises(RuntimeError, match="disk failure") as caught:
        _run(tmp_path, monkeypatch, OutlookItemsRunner, [_item("one.pst", "1"), _file("one.pst")], files=("one.pst",))

    assert caught.traceback
    assert not list((tmp_path / "out").rglob("lookup.sqlite*"))
