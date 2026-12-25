# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Runner producing every MemProcFS capability from the MemProcFS catalog (docs/design/08-runner-contract.md, ADR-0208).

The capabilities it serves are declared by ``memprocfs_catalog.yaml`` (10.12); a capability whose CSV holds two or more times is pattern B, the others
are flat ``records``. MemProcFS runs in its own venv, started by ``memprocfs_driver/driver.py`` with the venv's Python, never inside this process; the task
copies its own CSV into ``raw/memprocfs/`` and converts it by the rules of 10.12 (``memprocfs_convert.py``).
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from atoami.config import MemProcFSOptions
from atoami.core.operation_control import current_operation_id
from atoami.runners.base import TOOL_VERSION_TIMEOUT_SECONDS, BaseRunner, ChildTableRunner
from atoami.runners.memory.inputs import is_hibernation_image, resolve_memory_inputs
from atoami.runners.memory.memprocfs_catalog import load_memprocfs_catalog
from atoami.runners.memory.memprocfs_convert import check_shape, convert_rows
from atoami.runners.memory.memprocfs_share import SharedCsvs, input_identity, shared_csv_dir
from atoami.runners.memory.memprocfs_yara import parse_yara_library, reader_library_paths, yara_library_paths
from atoami.runners.schema import CHILD_TABLE_SPECS
from atoami.runners.tool_exec import require_tool, run_tool, run_tool_to_file
from atoami.vocabulary import ArtifactType

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Iterable, Iterator, Mapping

    from atoami.runners.base import RunContext
    from atoami.runners.memory.memprocfs_catalog import MemProcFSCapability

W_SWAP_FILE_SKIPPED = "W_MEMPROCFS_SWAP_FILE_SKIPPED"
W_YARA_UNAVAILABLE = "W_MEMPROCFS_YARA_UNAVAILABLE"
W_HIBERNATION_PARTIAL = "W_MEMORY_HIBERNATION_PARTIAL"
#: The CSVs written by YARA: FindEvil's ``YR_*`` detections and ``yara.csv`` (ADR-0209).
_YARA_CSVS = frozenset({"findevil", "yara"})
E_TOOL_EXEC_FAILED = "E_TOOL_EXEC_FAILED"

_TOOL_NAME = "memprocfs"

#: The driver script, started with the venv's Python (``-I``: neither the environment's settings nor the script's directory reaches ``sys.path``).
DRIVER_PATH = Path(__file__).parent / "memprocfs_driver" / "driver.py"

#: The artifact's shared forensic-mode results, under ``<artifact_id>/`` (docs/design/09-result-store.md), and the driver's report inside it.
SHARE_DIR = "_memprocfs"
REPORT_FILE = "report.json"

#: Where a task's copy of its CSV goes, relative to the capability directory (docs/design/08-runner-contract.md「出力」).
RAW_DIR = Path("raw") / "memprocfs"

#: The page files MemProcFS takes, by the file name Windows gives them: it numbers a page file by its kind (``-pagefile0``, ``-pagefile1``).
_PAGEFILE_OPTIONS = {"pagefile.sys": "-pagefile0", "swapfile.sys": "-pagefile1"}
#: ``MAX_PATH``: the field MemProcFS and LeechCore copy a device string into, with its terminator.
_DEVICE_FIELD_BYTES = 260


@dataclass(frozen=True, slots=True)
class MemProcFSInputs:
    """What MemProcFS is given: the image and the page files it understands, by option (``-pagefile0``, ``-pagefile1``)."""

    image_path: Path
    page_files: Mapping[str, Path]

    def device(self) -> str:
        """What ``-device`` names: the image, as ``hibr://file=<path>`` for a hibernation main image (ADR-0228).

        MemProcFS also recognizes a hibernation file from its plain path, but one it did not recognize would be read as a raw
        dump. The device string is cut at ``,``, ``;`` and ``=``, so a path that holds one is refused.
        """
        path = str(self.image_path)
        if not is_hibernation_image(self.image_path):
            return path
        if any(character in path for character in ",;="):
            msg = f"E_INPUT_INVALID: the path of a hibernation file cannot hold ',', ';' or '=': {path}"
            raise ValueError(msg)
        device = f"hibr://file={path}"
        if (length := len(os.fsencode(device))) >= _DEVICE_FIELD_BYTES:
            # MemProcFS copies the value into a MAX_PATH field; one that does not fit would be cut short.
            msg = f"E_INPUT_INVALID: the device string of a hibernation file is {length} bytes and has to be under {_DEVICE_FIELD_BYTES}: {path}"
            raise ValueError(msg)
        return device

    def arguments(self, *, accept_elastic_license_2_0: bool) -> list[str]:
        """The arguments of ``memprocfs.Vmm``, fixed by 08章「起動」; no external YARA rules are ever passed during analysis."""
        arguments = ["-device", self.device()]
        for option, path in sorted(self.page_files.items()):
            arguments.extend([option, str(path)])
        arguments.extend(["-forensic", "1", "-disable-python", "-waitinitialize", "-vm"])
        if accept_elastic_license_2_0:
            arguments.append("-license-accept-elastic-license-2-0")
        return arguments

    def scan_arguments(self) -> list[str]:
        """The arguments of ``memprocfs.Vmm`` for ``memprocfs.yara``: the image and page files, and no forensic mode, no Elastic License acceptance."""
        arguments = ["-device", self.device()]
        for option, path in sorted(self.page_files.items()):
            arguments.extend([option, str(path)])
        return [*arguments, "-disable-python", "-waitinitialize"]


def resolve_memprocfs_inputs(artifact_dir: Path, *, swap_files: Mapping[str, str] | None, warnings: list[str]) -> MemProcFSInputs:
    """The image of ``artifact_dir`` and its page files named for MemProcFS.

    A page file is ``pagefile.sys`` or ``swapfile.sys``: the ones ``metadata.swap_files`` names by those kernel file names, or, without a mapping, the
    files of those names in the directory. A page file under any other name (``D:\\pagefile2.sys``) is not passed and is reported, since MemProcFS
    numbers page files by kind and could not tell which one it is.
    """
    image_path = resolve_memory_inputs(artifact_dir, swap_files=swap_files, warnings=warnings).image_path
    by_name = {entry.name.lower(): entry for entry in sorted(artifact_dir.iterdir()) if entry.is_file()}
    page_files: dict[str, Path] = {}
    # What the mapping names is decided by the mapping alone: a file it names is never also taken by its default name, and a role it names
    # (``C:\\pagefile.sys``) is not filled by another file, whether or not the mapping could be followed.
    mapped_files = {file_name.lower() for file_name in (swap_files or {}).values()}
    mapped_options = {
        _PAGEFILE_OPTIONS[base] for kernel_path in (swap_files or {}) if (base := kernel_path.rsplit("\\", 1)[-1].lower()) in _PAGEFILE_OPTIONS
    }
    for kernel_path, file_name in sorted((swap_files or {}).items()):
        option = _PAGEFILE_OPTIONS.get(kernel_path.rsplit("\\", 1)[-1].lower())
        collected = by_name.get(file_name.lower())
        if option is None or collected is None or option in page_files:
            reason = "no such file is collected" if collected is None else "MemProcFS takes one pagefile.sys and one swapfile.sys, by those names"
            warnings.append(f"{W_SWAP_FILE_SKIPPED}: {kernel_path} ({file_name}) was not passed to MemProcFS: {reason}")
            continue
        page_files[option] = collected
    for name, option in _PAGEFILE_OPTIONS.items():
        if option not in page_files and option not in mapped_options and name in by_name and name not in mapped_files:
            page_files[option] = by_name[name]
    return MemProcFSInputs(image_path=image_path, page_files=page_files)


class MemProcFSRunner(ChildTableRunner):
    """Runner of the ``mpfs_*`` capabilities."""

    supported_artifact_types = (ArtifactType.MEMORY_DIR,)

    #: The driver reports the version of the ``memprocfs`` package; ``tools.memprocfs`` is the venv's Python, which has none of its own.
    tool_version_args = ("-I", str(DRIVER_PATH), "--version")

    #: Raised with any change to the conversion rules, the catalog or the arguments given to MemProcFS (docs/design/08-runner-contract.md).
    #: Version 2 (ADR-0230): Linux has the libraries for compressed memory and PDB symbols, which change what the same input gives.
    #: Version 3 (ADR-0278): the host's time zone no longer shifts times on Linux.
    runner_version = 3

    def _merge_records(self, *, normalized_db_path: Path, incoming: Iterable[dict[str, Any]], context: RunContext) -> None:
        """Merge into the parent/child tables of a pattern-B capability, into flat ``records`` for the rest."""
        writer = ChildTableRunner if context.capability in CHILD_TABLE_SPECS else BaseRunner
        writer._merge_records(self, normalized_db_path=normalized_db_path, incoming=incoming, context=context)  # noqa: SLF001

    @classmethod
    def _iter_records_for_export(cls, cursor: sqlite3.Cursor, capability: str | None) -> Iterator[dict[str, object]]:
        reader = ChildTableRunner if capability in CHILD_TABLE_SPECS else BaseRunner
        return reader._iter_records_for_export.__func__(cls, cursor, capability)  # type: ignore[attr-defined]  # noqa: SLF001

    @classmethod
    def read_yara_library(cls, *, tool_path: Path) -> bool | None:
        """Whether the driver says the YARA library is in the ``memprocfs`` package; ``None`` when it could not be asked (as for the version)."""
        try:
            completed = run_tool([str(tool_path), *cls.tool_version_args], tool_name=cls.__name__, timeout_seconds=TOOL_VERSION_TIMEOUT_SECONDS)
        except (RuntimeError, OSError, ValueError):
            return None
        return parse_yara_library(completed.stdout)

    def _run(self, *, context: RunContext, tool_path: Path, artifact_path: Path) -> Path:
        require_tool(tool_path, _TOOL_NAME)
        capability = load_memprocfs_catalog().capability(context.capability)
        options = (context.runner_config.memprocfs if context.runner_config is not None else None) or MemProcFSOptions()
        if options.accept_elastic_license_2_0 and capability.csv in _YARA_CSVS and self.read_yara_library(tool_path=tool_path) is False:
            context.warnings.append(
                f"{W_YARA_UNAVAILABLE}: the memprocfs package has no YARA library, so the YR_* detections of FindEvil and yara.csv are empty "
                "(run setup-tools install --tool memprocfs)"
            )
        inputs = resolve_memprocfs_inputs(artifact_path, swap_files=context.swap_files, warnings=context.warnings)
        if is_hibernation_image(inputs.image_path):
            context.warnings.append(
                f"{W_HIBERNATION_PARTIAL}: {inputs.image_path.name} is a hibernation file: pages it has no data for read as zeros, and a "
                "resumed one (WAKE) holds what the last hibernation wrote, so no rows is not evidence of absence"
            )

        shared = self._shared_csvs(context=context, tool_path=tool_path, inputs=inputs, options=options)
        source = shared.directory / f"{capability.csv}.csv"
        # Only what forensic mode wrote for these inputs is read: a file the record does not list is nothing this run produced.
        if source.name not in shared.names:
            if not capability.optional:
                msg = f"{E_TOOL_EXEC_FAILED}: MemProcFS did not write {source.name}, which capability={context.capability} reads"
                raise RuntimeError(msg)
            # A CSV the pinned version writes only under a condition (an old Windows build, no YARA rules): nothing to read.
            context.raw_output_paths = []
            return self._merge_and_export(context=context, incoming=iter(()))
        raw_copy = self.raw_dir(context, _TOOL_NAME) / source.name
        shutil.copyfile(source, raw_copy)

        # The copy is what is read and what is recorded (``raw_output_paths``), so the rows can be traced to a file that stays.
        context.raw_output_paths = [(RAW_DIR / raw_copy.name).as_posix()]  # stored the same on every OS
        check_shape(capability, raw_copy)
        return self._merge_and_export(context=context, incoming=self._records(context=context, capability=capability, path=raw_copy))

    def _records(self, *, context: RunContext, capability: MemProcFSCapability, path: Path) -> Iterator[dict[str, Any]]:
        provenance = {"_source": self.source_name, "_artifact_id": context.artifact_id, "_host_id": context.host_id}
        return convert_rows(capability=capability, path=path, provenance=provenance)

    def _shared_csvs(self, *, context: RunContext, tool_path: Path, inputs: MemProcFSInputs, options: MemProcFSOptions) -> SharedCsvs:
        """The directory of the CSVs of forensic mode, which runs once per artifact for all the tasks (docs/design/08-runner-contract.md)."""
        # Asked before the shared results are looked for, so that a hibernation file whose path the device string cannot carry
        # is refused whatever an earlier run left.
        device = inputs.device()
        identity = input_identity(
            image=inputs.image_path,
            page_files=dict(inputs.page_files),
            accept_elastic_license_2_0=options.accept_elastic_license_2_0,
            yara_libraries=yara_library_paths(tool_path),
            reader_libraries=reader_library_paths(tool_path),
        )
        if device != str(inputs.image_path):
            # Results made from the plain path of a hibernation file are not reused; other images keep their identity.
            identity = {**identity, "device": "hibr"}

        def make(directory: Path) -> str | None:
            report = run_forensic_mode(
                tool_path=tool_path, inputs=inputs, options=options, csv_dir=directory, report_path=directory.parent / REPORT_FILE
            )
            version = report.get("memprocfs_version")
            return version if isinstance(version, str) else None

        return shared_csv_dir(
            context.output_dir / SHARE_DIR,
            identity=identity,
            memprocfs_version=self.read_tool_version(tool_path=tool_path, dotnet_path=None),
            operation_id=current_operation_id(),
            make=make,
        )


def run_forensic_mode(*, tool_path: Path, inputs: MemProcFSInputs, options: MemProcFSOptions, csv_dir: Path, report_path: Path) -> dict[str, Any]:
    """Start the driver with the venv's Python and wait for it; the names and sizes of the CSVs it copied into ``csv_dir``.

    The timeout and a cancellation end the process and the processes it started (``E_TOOL_TIMEOUT``, ``E_CANCELED_*``; ADR-0081, ADR-0163).
    A CSV the catalog does not list as ``optional`` that MemProcFS did not write fails the run inside the driver.
    """
    required = [f"{capability.csv}.csv" for capability in load_memprocfs_catalog().capabilities if not capability.optional]
    command = [
        str(tool_path),
        "-I",
        str(DRIVER_PATH),
        "--output-dir",
        str(csv_dir),
        "--required",
        *required,
        "--",
        *inputs.arguments(accept_elastic_license_2_0=options.accept_elastic_license_2_0),
    ]
    try:
        run_tool_to_file(command, tool_name=_TOOL_NAME, stdout_path=report_path, timeout_seconds=options.timeout_seconds)
        report = json.loads(report_path.read_text(encoding="utf-8"))
    finally:
        report_path.unlink(missing_ok=True)
    if not isinstance(report, dict) or not isinstance(report.get("csv"), dict):
        msg = f"{E_TOOL_EXEC_FAILED}: {_TOOL_NAME} driver printed no report of the CSVs it copied"
        raise RuntimeError(msg)  # noqa: TRY004 -- a failure of the tool's run, not of a type
    return report
