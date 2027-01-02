# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: RUF002 -- the docstring names the chapter section by its own Japanese title
"""Where the files of a ``derived_files`` came from, read from its dump manifest.

docs/mcp/06-evidence-access.md「ダンプ由来（`dump`）」. Volatility named the dumped files after what it found in memory and
printed which original file or process each came from; those rows are the only record of that, kept in
``<host>/dumped/<memory_dir_id>/<artifact_id>.json`` (docs/design/09-result-store.md「`dumped/`」). The manifest is not part
of the artifact's hash, so what it says is not verified evidence -- and a manifest that cannot be read leaves the listing
whole, with ``dump`` null.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, model_serializer

from atoami.core.dump_promotion import dumped_dir
from atoami.runners.memory.dump_job import FILE_COLUMN

if TYPE_CHECKING:
    from pathlib import Path

    from atoami.mcp.evidence_target import EvidenceTarget

DERIVED_FILES_TYPE = "derived_files"

#: The column of each plugin's rows that names the file the row's dump wrote is ``dump_job.FILE_COLUMN``.

#: pedump reports the kernel module with a pid of its own (the System process) and no process name of its own.
_KERNEL_PID = 4
_KERNEL_NAME = "Kernel"


class DumpInfo(BaseModel):
    """The top-level ``dump`` of a ``derived_files`` listing: which job wrote it, from what, with which request."""

    model_config = ConfigDict(extra="forbid")

    source_artifact_id: str
    #: The file of the input the job read and its sha256; set only for a job that read one file (``carve.range``) (06章「ダンプ由来」).
    source_path: str | None = None
    source_sha256: str | None = None
    operation_id: str
    tool: str
    args: dict[str, Any]
    #: The rows the request named as its basis, from ``case.yaml``'s ``derived_from.basis`` (empty when it named none).
    basis: list[dict[str, Any]]

    @model_serializer(mode="wrap")
    def _omit_an_unset_source(self, handler: Any) -> dict[str, Any]:  # noqa: ANN401 -- pydantic's own serializer handler
        data = handler(self)
        for key in ("source_path", "source_sha256"):
            if key not in self.model_fields_set:
                data.pop(key, None)
        return data


#: The tools whose ``items[].dump`` is columns of the row that names the file, unchanged.
_COPIED_COLUMNS = {
    "carve.range": ("offset", "length"),
    "memprocfs.vad_dump": ("pid", "process_name", "region_start", "region_end", "protection", "vad_type"),
    "sevenzip.extract": ("path", "path_hex", "modified", "created", "accessed", "modified_local", "attributes", "crc", "encrypted", "method"),
    "outlook.attachment": ("item_id", "attachment_index", "filename", "mime_type", "occurrences"),
}


@dataclass(frozen=True, slots=True)
class DumpManifest:
    info: DumpInfo
    rows: list[dict[str, Any]]
    #: Each file's count of all-zero 4096-byte pages by path relative to the artifact; ``None`` for a manifest written without it (or with a malformed one).
    zero_pages: dict[str, int] | None = None
    #: Each file's absent pages (``pages``, ``ranges``, ``ranges_omitted``) by the same path; ``None`` for a manifest written without it.
    absent_pages: dict[str, dict[str, Any]] | None = None

    def absent_of(self, path: str) -> dict[str, Any] | None:
        """The absent pages the manifest holds for the file at ``path``, or ``None`` when it holds none (the coverage is not known)."""
        return None if self.absent_pages is None else self.absent_pages.get(path)

    def zero_pages_of(self, path: str) -> int | None:
        """The count the manifest holds for the file at ``path`` (relative to the artifact), or ``None`` when it holds none."""
        return None if self.zero_pages is None else self.zero_pages.get(path)

    def file_origin(self, name: str) -> dict[str, Any] | None:
        """What the manifest says about the dumped file ``name`` (``items[].dump``), or ``None`` when no row names it."""
        column = FILE_COLUMN.get(self.info.tool)
        matching = [row for row in self.rows if column is not None and row.get(column) == name]
        if not matching:
            return None
        row = matching[0]
        tool, args = self.info.tool, self.info.args
        if tool == "windows.dumpfiles.DumpFiles":
            return {"file_name": row.get("file_name"), "file_object": row.get("file_object"), "cache": row.get("cache")}
        if tool == "windows.pedump.PEDump":
            return _pedump_origin(row, args)
        if tool == "windows.vadinfo.VadInfo":
            return {
                "pid": row.get("pid"),
                "process_name": row.get("process"),
                "region_start": row.get("start_vpn"),
                "region_end": row.get("end_vpn"),
                "protection": row.get("protection"),
                "private_memory": row.get("private_memory"),
                "file": _vad_file(row.get("file")),
            }
        if tool in _COPIED_COLUMNS:
            return {key: row.get(key) for key in _COPIED_COLUMNS[tool]}
        return {"pid": args.get("pid"), "mapping_count": len(matching)}


def _pedump_origin(row: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """A PE the kernel module or a process was dumped as: the kernel has a pid of its own and no process name (06章「ダンプ由来」)."""
    if args.get("kernel_module") is True:
        return {"pid": _KERNEL_PID, "process_name": _KERNEL_NAME, "base": args.get("base")}
    return {"pid": row.get("pid"), "process_name": row.get("process"), "base": args.get("base")}


def _vad_file(value: object) -> str | None:
    """The file a region maps, or ``None`` when the manifest holds none (a missing value, or not text)."""
    return value if isinstance(value, str) else None


def manifest_path(target: EvidenceTarget) -> Path | None:
    """Where the target's dump manifest is, or ``None`` when the artifact does not say what it was dumped from."""
    source = target.derived_from.get("artifact_id") if target.derived_from else None
    if not isinstance(source, str):
        return None
    return dumped_dir(target.case_dir, target.host_id, source) / f"{target.artifact_id}.json"


def _registered_basis(target: EvidenceTarget) -> list[dict[str, Any]]:
    """The ``basis`` the definition keeps in ``derived_from``; an absent or malformed value is an empty list (06章「ダンプ由来（`dump`）」)."""
    basis = target.derived_from.get("basis") if target.derived_from else None
    return [dict(entry) for entry in basis if isinstance(entry, dict)] if isinstance(basis, list) else []


def read_dump_manifest(target: EvidenceTarget) -> DumpManifest | None:
    """The target's dump manifest, or ``None`` when it is missing, unreadable or not the shape 09章 defines."""
    path = manifest_path(target)
    if path is None:
        return None
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(body, dict) or not isinstance(body.get("rows"), list) or not all(isinstance(row, dict) for row in body["rows"]):
        return None
    source = {"source_path": body["source_path"], "source_sha256": body.get("input_sha256")} if "source_path" in body else {}
    try:
        info = DumpInfo(
            source_artifact_id=body["source_artifact_id"],
            **source,
            operation_id=body["operation_id"],
            tool=body["tool"],
            args=body["args"],
            basis=_registered_basis(target),
        )
    except (KeyError, ValueError):
        return None
    return DumpManifest(
        info=info, rows=body["rows"], zero_pages=_zero_pages(body.get("zero_pages")), absent_pages=_absent_pages(body.get("absent_pages"))
    )


def _zero_pages(value: object) -> dict[str, int] | None:
    """The manifest's ``zero_pages`` map, keeping the entries that are a count; anything else is no map at all."""
    if not isinstance(value, dict):
        return None
    return {
        key: count for key, count in value.items() if isinstance(key, str) and isinstance(count, int) and not isinstance(count, bool) and count >= 0
    }


def _absent_pages(value: object) -> dict[str, dict[str, Any]] | None:
    """The manifest's ``absent_pages`` map, keeping the entries of the documented shape; anything else is no map at all."""
    if not isinstance(value, dict):
        return None
    return {key: entry for key, entry in value.items() if isinstance(key, str) and _absent_entry(entry)}


def _absent_entry(entry: object) -> bool:
    """Whether ``entry`` is ``{pages, ranges, ranges_omitted}`` with counts and ``{offset, pages}`` runs."""
    if not isinstance(entry, dict) or set(entry) != {"pages", "ranges", "ranges_omitted"} or not isinstance(entry["ranges"], list):
        return False
    counts = (entry["pages"], entry["ranges_omitted"])
    runs_ok = all(isinstance(run, dict) and set(run) == {"offset", "pages"} and all(_count(run[key]) for key in run) for run in entry["ranges"])
    return all(_count(value) for value in counts) and runs_ok


def _count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0
