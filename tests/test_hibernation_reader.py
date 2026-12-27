# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi
"""The driver's reading of a hibernation file through LeechCore's C interface, and the bound on the device string (14章 MPF-030, MPF-032, ADR-0231)."""

# ruff: noqa: S101

from __future__ import annotations

import ctypes
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from atoami.runners.memory.memprocfs import MemProcFSInputs
from atoami.runners.memory.memprocfs_driver import driver

#: Runs the driver's ``hibernation`` with a LeechCore made of Python functions: its standard output is the real one, as in the product.
_RUNNER = textwrap.dedent(
    """
    import ctypes, json, sys
    from atoami.runners.memory.memprocfs_driver import driver

    plan = json.loads(sys.argv[1])

    class Function:
        def __init__(self, call):
            self.call = call
        def __call__(self, *args):
            return self.call(*args)

    def create(config):
        c = config._obj
        print(f"create version={c.dwVersion:#x} device={c.szDevice.decode()} printf={c.dwPrintfVerbosity}", file=sys.stderr)
        return None if plan.get("create_fails") else 7

    def option(handle, which, value):
        value._obj.value = plan["highest"]
        return int(which == 0x1000000800000000 and not plan.get("option_fails"))

    def read(handle, address, length, buffer):
        if address == plan.get("read_fails_at"):
            return 0
        ctypes.memmove(buffer, bytes([address >> 20]) * length, length)
        return 1

    class Library:
        LcCreate, LcGetOption, LcRead = Function(create), Function(option), Function(read)
        LcClose = Function(lambda handle: print(f"close {handle}", file=sys.stderr))

    driver.load_leechcore = lambda: Library()
    driver.version = lambda _name: "5.19.8"
    raise SystemExit(driver.main(["hibernation", *sys.argv[2:]]))
    """
)


def _run(plan: str, *arguments: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run([sys.executable, "-c", _RUNNER, plan, *arguments], capture_output=True, check=False, timeout=60)  # noqa: S603


def test_the_size_is_the_highest_address_rounded_up_to_a_page() -> None:
    done = _run('{"highest": 5242881}', "--file", "/case/hiberfil.sys")

    assert (done.returncode, done.stdout) == (0, b"5246976\n")
    assert b"create version=0xc0fd0002 device=hibr://file=/case/hiberfil.sys printf=1" in done.stderr
    assert b"close 7" in done.stderr


def test_read_writes_the_whole_physical_memory_and_nothing_else() -> None:
    done = _run('{"highest": 2101248}', "--file", "/case/hiberfil.sys", "--read")

    assert done.returncode == 0
    assert done.stdout == b"\x00" * (1 << 20) + b"\x01" * (1 << 20) + b"\x02" * 4096


@pytest.mark.parametrize(
    ("plan", "message"),
    [
        ('{"highest": 4096, "create_fails": true}', b"LeechCore could not open the file"),
        ('{"highest": 4096, "option_fails": true}', b"did not give the highest address"),
        ('{"highest": 3145728, "read_fails_at": 1048576}', b"could not read 1048576 bytes at 0x100000"),
    ],
    ids=["open", "highest-address", "read"],
)
def test_a_failure_of_leechcore_fails_the_run(plan: str, message: bytes) -> None:
    done = _run(plan, "--file", "/case/hiberfil.sys", "--read")

    assert done.returncode == 1
    assert message in done.stderr
    assert len(done.stdout) in (0, 1 << 20), "what was read before the failure is all there is"


def test_a_device_string_that_does_not_fit_is_not_handed_over() -> None:
    done = _run('{"highest": 4096}', "--file", "/" + "d" * 260)

    assert done.returncode == 1
    assert b"takes fewer than 260" in done.stderr
    assert b"create" not in done.stderr


def test_the_config_structure_has_the_layout_of_the_header() -> None:
    assert (driver.LcConfig.szDevice.offset, driver.LcConfig.szRemote.offset) == (8, 268)
    assert (driver.LcConfig.paMax.offset, driver.LcConfig.szDeviceName.offset) == (536, 560)
    assert ctypes.sizeof(driver.LcConfig) == 824


@pytest.mark.parametrize(("platform", "name"), [("linux", "leechcore.so"), ("win32", "leechcore.dll")])
def test_the_library_loaded_is_the_one_in_the_memprocfs_package(monkeypatch: pytest.MonkeyPatch, platform: str, name: str) -> None:
    loaded: list[str] = []

    class _Distribution:
        @staticmethod
        def locate_file(path: str) -> Path:
            return Path("/venv/site-packages") / path

    monkeypatch.setattr(driver, "distribution", lambda _name: _Distribution())
    monkeypatch.setattr(driver.ctypes, "CDLL", loaded.append)
    monkeypatch.setattr(driver.sys, "platform", platform)

    driver.load_leechcore()

    assert loaded == [str(Path("/venv/site-packages/memprocfs") / name)]


@pytest.mark.parametrize("length", [259, 260])
def test_mpf_032_a_hibernation_main_image_is_refused_when_its_device_string_does_not_fit(tmp_path: Path, length: int) -> None:
    """The bound is on the string MemProcFS is given, ``hibr://file=`` included."""
    name = "hiberfil.sys"
    padding = length - len(f"hibr://file={tmp_path}//{name}")
    assert 0 < padding < 250
    image = tmp_path / ("d" * padding) / name
    image.parent.mkdir()
    image.write_bytes(b"HIBR")
    inputs = MemProcFSInputs(image_path=image, page_files={})

    if length < 260:
        assert len(inputs.device()) == length
    else:
        with pytest.raises(ValueError, match=r"^E_INPUT_INVALID: the device string of a hibernation file is 260 bytes"):
            inputs.device()
