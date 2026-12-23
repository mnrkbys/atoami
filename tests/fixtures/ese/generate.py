# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: INP001, T201 -- a script run on Windows to make the fixtures, not a module of a package
"""Make the dirty ESE databases of tests/test_ese_replay.py with the Windows ESE engine (esent.dll).

Run it on Windows (docs/design/14-quality-and-ops.md 14.18)::

    uv run --no-project --python 3.13 generate.py <output directory> [<scenario> ...]

For each scenario it writes ``<output directory>/<scenario>/``: a database, made on a first instance that is shut down
cleanly (so the tables exist), and the transaction logs of a second instance that attaches it, does what the scenario says
and exits the process without ``JetTerm``. The database is then dirty, and what the second instance did is only in the logs.
Recover a copy with ``esentutl /r`` (README.md) to get the rows the tests compare against.

Every value is made up here; nothing comes from a real host.
"""

import ctypes
import os
import subprocess
import sys
import time
from ctypes import Structure, byref, c_long, c_size_t, c_ulong, c_ushort, c_wchar_p
from pathlib import Path

# ESE column types and flags (JET_coltyp*, JET_bitColumn*).
LONG, LONGBINARY, LONGTEXT, TEXT, LONGLONG = 4, 11, 12, 10, 15
FIXED, TAGGED, AUTOINC, ESCROW = 0x1, 0x2, 0x10, 0x800
UNICODE = 1200
MOVE_FIRST = -0x80000000
DB_NAME = "Db.edb"
DB2_NAME = "Db2.edb"
BASE_NAME = "Ese"


class COLUMNDEF(Structure):
    _fields_ = [
        ("cbStruct", c_ulong),
        ("columnid", c_ulong),
        ("coltyp", c_ulong),
        ("wCountry", c_ushort),
        ("langid", c_ushort),
        ("cp", c_ushort),
        ("wCollate", c_ushort),
        ("cbMax", c_ulong),
        ("grbit", c_ulong),
    ]


class Session:
    """One session of the engine's instance, with the database open and its tables by name."""

    def __init__(self, engine: "Engine", name: str = DB_NAME) -> None:
        self.engine = engine
        self.ese = engine.ese
        self.handle = c_size_t(0)
        engine.check("BeginSession", self.ese.JetBeginSessionW(engine.instance, byref(self.handle), None, None))
        self.database = c_ulong(0)
        self.path = engine.directory / name
        path = c_wchar_p(str(self.path))
        if name not in engine.attached:
            engine.check("AttachDatabase", self.ese.JetAttachDatabaseW(self.handle, path, c_ulong(0)))
            engine.attached.add(name)
        engine.check("OpenDatabase", self.ese.JetOpenDatabaseW(self.handle, path, None, byref(self.database), c_ulong(0)))
        self.tables: dict[str, tuple[c_size_t, dict[str, int]]] = {}

    def check(self, name: str, rc: int) -> None:
        self.engine.check(name, rc)

    def begin(self) -> None:
        self.check("Begin", self.ese.JetBeginTransaction(self.handle))

    def commit(self) -> None:
        self.check("Commit", self.ese.JetCommitTransaction(self.handle, 0))

    def rollback(self) -> None:
        self.check("Rollback", self.ese.JetRollback(self.handle, c_ulong(0)))

    def open_table(self, name: str) -> tuple[c_size_t, dict[str, int]]:
        if name not in self.tables:
            table = c_size_t(0)
            self.check("OpenTable", self.ese.JetOpenTableW(self.handle, self.database, c_wchar_p(name), None, c_ulong(0), c_ulong(0), byref(table)))
            ids = {}
            for column in COLUMNS:
                info = COLUMNDEF(ctypes.sizeof(COLUMNDEF))
                self.check(
                    "ColumnInfo",
                    self.ese.JetGetTableColumnInfoW(self.handle, table, c_wchar_p(column), byref(info), c_ulong(ctypes.sizeof(info)), c_ulong(0)),
                )
                ids[column] = info.columnid
            self.tables[name] = (table, ids)
        return self.tables[name]

    def create_table(self, name: str) -> None:
        table = c_size_t(0)
        self.begin()
        self.check("CreateTable", self.ese.JetCreateTableW(self.handle, self.database, c_wchar_p(name), c_ulong(0), c_ulong(100), byref(table)))
        for column, coltyp, grbit in COLUMN_DEFS:
            definition = COLUMNDEF(ctypes.sizeof(COLUMNDEF), 0, coltyp, 0, 0, UNICODE if coltyp in {TEXT, LONGTEXT} else 0, 0, 0, grbit)
            default = bytes(8 if coltyp == LONGLONG else 4) if grbit & ESCROW else None
            self.check(
                "AddColumn " + column,
                self.ese.JetAddColumnW(
                    self.handle,
                    table,
                    c_wchar_p(column),
                    byref(definition),
                    ctypes.c_char_p(default),
                    c_ulong(len(default) if default else 0),
                    byref(c_ulong(0)),
                ),
            )
        self.commit()
        self.check("CloseTable", self.ese.JetCloseTable(self.handle, table))

    def set_column(self, table: c_size_t, column: int, data: bytes) -> None:
        self.check(
            "SetColumn", self.ese.JetSetColumn(self.handle, table, c_ulong(column), ctypes.c_char_p(data), c_ulong(len(data)), c_ulong(0), None)
        )

    def insert(self, name: str, number: int, blob_length: int = 40) -> None:
        table, ids = self.open_table(name)
        self.check("PrepareInsert", self.ese.JetPrepareUpdate(self.handle, table, c_ulong(0)))
        self.set_column(table, ids["N"], number.to_bytes(8, "little"))
        self.set_column(table, ids["S"], f"row-{number:06d}-{'x' * (number % 40)}".encode("utf-16-le"))
        self.set_column(table, ids["B"], bytes([number % 251]) * blob_length)
        self.check("Update", self.ese.JetUpdate(self.handle, table, None, c_ulong(0), None))

    def move(self, name: str, rows: int) -> int:
        table, _ = self.open_table(name)
        return self.ese.JetMove(self.handle, table, c_long(rows), c_ulong(0))

    def update_current(  # noqa: PLR0913 -- one parameter per thing a scenario changes
        self, name: str, *, number: int | None = None, text: str | None = None, blob: bytes | None = None, escrow: int = 0, escrow64: int = 0
    ) -> None:
        table, ids = self.open_table(name)
        self.check("PrepareReplace", self.ese.JetPrepareUpdate(self.handle, table, c_ulong(2)))
        if number is not None:
            self.set_column(table, ids["N"], number.to_bytes(8, "little"))
        if text is not None:
            self.set_column(table, ids["S"], text.encode("utf-16-le"))
        if blob is not None:
            self.set_column(table, ids["B"], blob)
        self.check("Update", self.ese.JetUpdate(self.handle, table, None, c_ulong(0), None))
        if escrow64:
            self.check(
                "Escrow64",
                self.ese.JetEscrowUpdate(
                    self.handle,
                    table,
                    c_ulong(ids["C8"]),
                    ctypes.c_char_p(escrow64.to_bytes(8, "little", signed=True)),
                    c_ulong(8),
                    None,
                    c_ulong(0),
                    None,
                    c_ulong(0),
                ),
            )
        if escrow:
            self.check(
                "Escrow",
                self.ese.JetEscrowUpdate(
                    self.handle,
                    table,
                    c_ulong(ids["C"]),
                    ctypes.c_char_p(escrow.to_bytes(4, "little", signed=True)),
                    c_ulong(4),
                    None,
                    c_ulong(0),
                    None,
                    c_ulong(0),
                ),
            )

    def delete_current(self, name: str) -> None:
        table, _ = self.open_table(name)
        self.check("Delete", self.ese.JetDelete(self.handle, table))


COLUMN_DEFS = [
    ("Id", LONG, FIXED | AUTOINC),
    ("N", LONGLONG, FIXED),
    ("S", TEXT, 0),
    ("B", LONGBINARY, TAGGED),
    ("C", LONG, FIXED | ESCROW),
    ("C8", LONGLONG, FIXED | ESCROW),
]
COLUMNS = [column for column, _, _ in COLUMN_DEFS]


class Engine:
    """One ESE instance, with the database attached on its first session."""

    def __init__(self, directory: Path, *, shrink: bool = False) -> None:
        self.directory = directory
        self.ese = ctypes.WinDLL("esent.dll")
        self.instance = c_size_t(0)
        self.attached: set[str] = set()
        self.check("SetPageSize", self.ese.JetSetSystemParameterW(None, c_size_t(0), c_ulong(64), c_size_t(4096), None))
        self.check("CreateInstance", self.ese.JetCreateInstanceW(byref(self.instance), c_wchar_p(f"esegen-{os.getpid()}")))
        for parameter, path in ((0, f"{directory}\\"), (1, f"{directory}\\tmp\\"), (2, f"{directory}\\")):
            self.check(
                "SetPath", self.ese.JetSetSystemParameterW(byref(self.instance), c_size_t(0), c_ulong(parameter), c_size_t(0), c_wchar_p(path))
            )
        self.check("BaseName", self.ese.JetSetSystemParameterW(byref(self.instance), c_size_t(0), c_ulong(3), c_size_t(0), c_wchar_p(BASE_NAME)))
        self.check("LogFileSize", self.ese.JetSetSystemParameterW(byref(self.instance), c_size_t(0), c_ulong(11), c_size_t(64), None))
        if shrink:
            # Let the engine give back the free pages at the end of the file, and zero the unused ones.
            for parameter, value in ((184, 0x1 | 0x2), (191, 1)):
                self.check(
                    "SetParameter", self.ese.JetSetSystemParameterW(byref(self.instance), c_size_t(0), c_ulong(parameter), c_size_t(value), None)
                )
        self.check("Init", self.ese.JetInit(byref(self.instance)))

    def check(self, name: str, rc: int) -> None:
        if rc < 0:
            msg = f"{name} failed: {rc}"
            raise SystemExit(msg)

    def create_database(self, name: str = DB_NAME) -> Session:
        session = Session.__new__(Session)
        session.engine = self
        session.ese = self.ese
        session.handle = c_size_t(0)
        self.check("BeginSession", self.ese.JetBeginSessionW(self.instance, byref(session.handle), None, None))
        session.database = c_ulong(0)
        session.path = self.directory / name
        self.check("CreateDatabase", self.ese.JetCreateDatabaseW(session.handle, c_wchar_p(str(session.path)), None, byref(session.database), 0))
        self.attached.add(name)
        session.tables = {}
        return session

    def shut_down(self, *sessions: Session) -> None:
        for session in sessions:
            self.check("CloseDatabase", self.ese.JetCloseDatabase(session.handle, session.database, c_ulong(0)))
            self.check("DetachDatabase", self.ese.JetDetachDatabaseW(session.handle, c_wchar_p(str(session.path))))
            self.check("EndSession", self.ese.JetEndSession(session.handle, c_ulong(0)))
        self.check("Term", self.ese.JetTerm(self.instance))


# --- the scenarios --------------------------------------------------------------------------------------------------------
def populate(session: Session, name: str, count: int, *, blob_length: int = 40) -> None:
    for start in range(0, count, 25):
        session.begin()
        for number in range(start, min(start + 25, count)):
            session.insert(name, number, blob_length)
        session.commit()


def base(session: Session, scenario: str) -> None:
    """The tables a scenario starts from, made in the first instance."""
    session.create_table("T")
    if scenario in {"update", "delete", "rollback", "open", "nested", "values", "drop", "twodb"}:
        populate(session, "T", 300 if scenario != "values" else 60, blob_length=600 if scenario == "update" else 40)
    if scenario in {"shrink", "move"}:
        populate(session, "T", 600, blob_length=300)


def scenario_insert(session: Session, _other: Session) -> None:
    populate(session, "T", 700)
    session.begin()
    for number in range(700, 760):
        session.insert("T", number)
    session.commit()


def scenario_update(session: Session, _other: Session) -> None:
    session.begin()
    session.move("T", MOVE_FIRST)
    for step in range(200):
        if step % 4 == 0:
            session.update_current("T", number=step * 7)
        elif step % 4 == 1:
            session.update_current("T", text=f"changed-{step}-{'y' * step}")
        elif step % 4 == 2:
            session.update_current("T", blob=bytes([step % 200]) * (600 + step), escrow=1)
        else:
            session.update_current("T", escrow=step, escrow64=step * 1000)
        if session.move("T", 1) < 0:
            break
    session.commit()


def scenario_delete(session: Session, _other: Session) -> None:
    session.begin()
    session.move("T", MOVE_FIRST)
    for _ in range(250):
        session.delete_current("T")
        if session.move("T", 1) < 0:
            break
    session.commit()
    time.sleep(6)  # let the cleanup of the deleted rows run and merge pages
    populate(session, "T", 20)


def scenario_rollback(session: Session, _other: Session) -> None:
    session.begin()
    for number in range(1000, 1060):
        session.insert("T", number)
    session.move("T", MOVE_FIRST)
    for step in range(30):
        session.update_current("T", number=step, escrow=3)
        session.move("T", 1)
    session.move("T", MOVE_FIRST)
    for _ in range(20):
        session.delete_current("T")
        session.move("T", 1)
    session.rollback()
    populate(session, "T", 30)


def scenario_open(session: Session, other: Session) -> None:
    """A transaction is open when the process ends; another session's commit makes the log hold what it did."""
    populate(session, "T", 30)
    session.begin()
    for number in range(2000, 2040):
        session.insert("T", number)
    session.move("T", MOVE_FIRST)
    for step in range(15):
        session.update_current("T", number=90000 + step, escrow=5)
        session.move("T", 1)
    for _ in range(10):
        session.delete_current("T")
        session.move("T", 1)
    other.begin()
    other.insert("T", 3000)
    other.commit()


def scenario_nested(session: Session, _other: Session) -> None:
    session.begin()
    for number in range(4000, 4020):
        session.insert("T", number)
    session.begin()
    for number in range(4020, 4040):
        session.insert("T", number)
    session.begin()
    for number in range(4040, 4050):
        session.insert("T", number)
    session.rollback()
    session.commit()
    session.commit()
    session.begin()
    session.insert("T", 5000)


def scenario_drop(session: Session, _other: Session) -> None:
    """A table is made, filled and dropped, so its pages are made, used and freed."""
    session.create_table("T2")
    populate(session, "T2", 150)
    table, _ = session.open_table("T2")
    session.check("CloseTable", session.ese.JetCloseTable(session.handle, table))
    del session.tables["T2"]
    session.begin()
    session.check("DeleteTable", session.ese.JetDeleteTableW(session.handle, session.database, c_wchar_p("T2")))
    session.commit()
    time.sleep(12)  # let the engine free the dropped table's pages
    populate(session, "T", 40)


def scenario_shrink(session: Session, _other: Session) -> None:
    """Most rows are deleted and the file is shrunk, so pages are emptied, freed and given back."""
    session.begin()
    session.move("T", MOVE_FIRST)
    for _ in range(540):
        session.delete_current("T")
        if session.move("T", 1) < 0:
            break
    session.commit()
    time.sleep(8)  # let the cleanup of the deleted rows run
    actual = c_ulong(0)
    session.check("Resize", session.ese.JetResizeDatabase(session.handle, session.database, c_ulong(0), byref(actual), c_ulong(0x2)))
    populate(session, "T", 20)


def scenario_move(session: Session, _other: Session) -> None:
    """A table is emptied in front of another one and the file is shrunk, so the other one's pages move toward the front."""
    session.create_table("T3")
    populate(session, "T3", 200, blob_length=300)
    session.begin()
    session.move("T", MOVE_FIRST)
    while True:
        session.delete_current("T")
        if session.move("T", 1) < 0:
            break
    session.commit()
    time.sleep(10)  # let the cleanup of the deleted rows run, merging and emptying pages
    actual = c_ulong(0)
    session.check("Resize", session.ese.JetResizeDatabase(session.handle, session.database, c_ulong(0), byref(actual), c_ulong(0x2)))
    time.sleep(6)
    populate(session, "T3", 10)


def scenario_two_databases(session: Session, second: Session) -> None:
    """Two databases in one instance share one log stream, and the operations on them are interleaved."""
    for start in range(0, 150, 10):
        session.begin()
        second.begin()
        for number in range(start, start + 10):
            session.insert("T", number)
            second.insert("T", 1000 + number)
        session.commit()
        second.commit()
    second.begin()
    second.move("T", MOVE_FIRST)
    for step in range(20):
        second.update_current("T", number=step + 50000, escrow=2)
        second.move("T", 1)
    second.commit()


def scenario_values(session: Session, _other: Session) -> None:
    session.begin()
    for number in range(6000, 6020):
        session.insert("T", number, 30000)
    session.commit()
    session.begin()
    session.move("T", MOVE_FIRST)
    for step in range(10):
        session.update_current("T", blob=bytes([step]) * 25000)
        session.move("T", 1)
    session.commit()


SCENARIOS = {
    "move": scenario_move,
    "drop": scenario_drop,
    "twodb": scenario_two_databases,
    "shrink": scenario_shrink,
    "insert": scenario_insert,
    "update": scenario_update,
    "delete": scenario_delete,
    "rollback": scenario_rollback,
    "open": scenario_open,
    "nested": scenario_nested,
    "values": scenario_values,
}


def run_scenario(directory: Path, scenario: str) -> None:
    """The second instance: attach the database, do the scenario, and end the process unclean."""
    engine = Engine(directory, shrink=scenario in {"shrink", "move"})
    session = Session(engine)
    other = Session(engine, DB2_NAME) if scenario == "twodb" else Session(engine)
    session.open_table("T")  # opened outside a transaction, so a rollback does not close it
    other.open_table("T")
    SCENARIOS[scenario](session, other)
    print("exiting without JetTerm", scenario, flush=True)
    os._exit(0)  # noqa: SLF001 -- the point is to leave the database unclosed


def make_scenario(root: Path, scenario: str) -> None:
    directory = root / scenario
    directory.mkdir(parents=True)
    engine = Engine(directory)
    session = engine.create_database()
    base(session, scenario)
    second = None
    if scenario == "twodb":
        second = engine.create_database(DB2_NAME)
        base(second, scenario)
    engine.shut_down(*([session] if second is None else [session, second]))
    result = subprocess.run([sys.executable, __file__, "--run", str(directory), scenario], check=False)  # noqa: S603
    if result.returncode != 0:
        msg = f"scenario {scenario} failed"
        raise SystemExit(msg)


def main() -> None:
    if sys.argv[1] == "--run":
        run_scenario(Path(sys.argv[2]), sys.argv[3])
        return
    root = Path(sys.argv[1]).resolve()
    for scenario in sys.argv[2:] or list(SCENARIOS):
        make_scenario(root, scenario)


if __name__ == "__main__":
    main()
