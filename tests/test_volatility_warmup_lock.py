# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The warm-up of a memory image is run once by the tasks that ask for it at the same time (VOL-015; docs/design/14-quality-and-ops.md, 8章「MEMORY_DIRの処理方針」)."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

WORKER = """
import sys
import time
from pathlib import Path

from atoami.runners.memory import volatility
from atoami.runners.memory.inputs import MemoryInputs

image, work, mode, marker = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4])


def warm_up(job):
    with marker.open("a") as handle:
        handle.write("warmed\\n")
    time.sleep(600 if mode == "hang" else 0.5)


volatility._warm_up = warm_up
volatility.ensure_warm_symbols(
    vol_path=Path("vol"), inputs=MemoryInputs(image_path=image, swap_paths=()), work_dir=work, host_os="windows", timeout_seconds=5
)
print("done")
"""


def _start(script: Path, image: Path, work: Path, mode: str, marker: Path) -> subprocess.Popen[str]:
    return subprocess.Popen(  # noqa: S603 -- the interpreter running this test and a script of this test
        [sys.executable, str(script), str(image), str(work), mode, str(marker)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _setup(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    image, script = tmp_path / "image.raw", tmp_path / "worker.py"
    image.write_bytes(b"\0" * 64)
    script.write_text(WORKER, encoding="utf-8")
    return image, script, tmp_path / "work", tmp_path / "warmups.txt"


def test_two_processes_asking_at_once_warm_up_once(tmp_path: Path) -> None:
    image, script, work, marker = _setup(tmp_path)

    processes = [_start(script, image, work, "run", marker) for _ in range(2)]
    results = [process.communicate(timeout=120) for process in processes]

    assert [process.returncode for process in processes] == [0, 0], results
    assert marker.read_text(encoding="utf-8").count("warmed") == 1
    assert (work / "warmup.json").exists()


def test_a_task_killed_while_it_holds_the_lock_does_not_make_the_next_one_wait(tmp_path: Path) -> None:
    image, script, work, marker = _setup(tmp_path)

    holder = _start(script, image, work, "hang", marker)
    deadline = time.monotonic() + 60
    while not marker.exists():
        assert time.monotonic() < deadline, "the first task never reached the warm-up"
        time.sleep(0.05)
    holder.kill()
    holder.communicate()
    assert not (work / "warmup.json").exists()

    follower = _start(script, image, work, "run", tmp_path / "second.txt")
    out, err = follower.communicate(timeout=60)

    assert follower.returncode == 0, err
    assert out.strip() == "done"
    assert (work / "warmup.json").exists()
