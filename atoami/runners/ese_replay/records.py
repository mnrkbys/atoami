# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The record types of an ESE transaction log: their numbers, sizes and what replay does with each.

The numbers and the layouts are those the Extensible Storage Engine source documents (``microsoft/Extensible-Storage-Engine``,
MIT, ``dev/ese/src/inc/logapi.hxx`` and ``_log/logread.cxx``), read as a specification; the code is written here
(docs/design/08-runner-contract.md「ESEのトランザクションログの適用」, ADR-0074).

Every type the engine defines has a class in :data:`CLASSES`, and ``tests/fixtures/ese/record_types.json`` lists the same
classification so that the two cannot drift apart.
"""

from __future__ import annotations

import struct
from enum import StrEnum


class Class(StrEnum):
    """What replay does with a record type."""

    #: The record changes a page and is applied (and was shown to match ``esentutl /r`` by a test database).
    APPLY = "apply"
    #: The record opens or closes a transaction or a macro operation; replay tracks it to undo what is left open.
    DELIMIT = "delimit"
    #: The record names a database (create, attach, detach); replay binds a signature to the number the log uses.
    ATTACH = "attach"
    #: The record changes no page: replay reads past it.
    SKIP = "skip"
    #: The record would change a page, or is not known to; replay does not apply a log that holds one.
    UNSUPPORTED = "unsupported"


# --- type numbers (logapi.hxx) -----------------------------------------------------------------------------------------
NOP, INIT, TERM, MS, END = 0, 1, 2, 3, 4
BEGIN, COMMIT, ROLLBACK, BEGIN0, COMMIT0, REFRESH = 5, 6, 7, 8, 9, 10
MACRO_BEGIN, MACRO_COMMIT, MACRO_ABORT = 11, 12, 13
CREATE_DB, ATTACH_DB, DETACH_DB = 14, 15, 16
RECOVERY_UNDO, RECOVERY_QUIT, FULL_BACKUP, INC_BACKUP, JET_OP, TRACE, SHUTDOWN_MARK = 17, 18, 19, 20, 21, 22, 23
CREATE_MULTI_EXTENT_FDP, CREATE_SINGLE_EXTENT_FDP, CONVERT_FDP = 24, 25, 26
SPLIT, MERGE = 27, 28
INSERT, FLAG_INSERT, FLAG_INSERT_AND_REPLACE_DATA, FLAG_DELETE, REPLACE, REPLACE_D, DELETE = 29, 30, 31, 32, 33, 34, 35
UNDO_INFO, DELTA, SET_EXTERNAL_HEADER, UNDO = 36, 37, 38, 39
CHECKSUM, EXT_RESTORE, BACKUP = 42, 45, 46
EMPTY_TREE, INIT2, TERM2, RECOVERY_UNDO2, RECOVERY_QUIT2 = 48, 49, 50, 51, 52
BEGIN_DT, PREP_COMMIT, PREP_ROLLBACK, FORCE_WRITE_LOG = 53, 54, 55, 57
CONVERT_FDP2, EXT_RESTORE2, BACKUP2, FORCE_LOG_ROLLOVER = 58, 59, 60, 61
SPLIT2, MERGE2, SCRUB, PAGE_MOVE, PAGE_PATCH_REQUEST = 62, 63, 64, 65, 66
MACRO_INFO, EXTEND_DB, COMMIT_CTX, SCAN_CHECK, NOP2, REATTACH, MACRO_INFO2, FREE_FDP = 67, 68, 69, 70, 71, 72, 73, 74
FRAGMENT_BEGIN, FRAGMENT = 76, 77
SHRINK_DB, CREATE_DB_FINISH, RECOVERY_QUIT_KEEP_ATTACHMENTS, TRIM_DB = 78, 79, 80, 81
SET_DB_VERSION, DELTA64, SHRINK_DB2, NEW_PAGE, ROOT_PAGE_MOVE, SIGNAL_ATTACH_DB = 92, 93, 94, 95, 96, 97
SCAN_CHECK2, SHRINK_DB3, EXTENT_FREED, EXTENT_FREED2 = 98, 99, 100, 101

#: Types the engine keeps free for later use; a reader skips them by their length field.
_IGNORED = frozenset({*range(67, 76), *range(82, 92)})

NAMES: dict[int, str] = {
    NOP: "NOP",
    INIT: "Init",
    TERM: "Term",
    MS: "MS",
    END: "End",
    BEGIN: "Begin",
    COMMIT: "Commit",
    ROLLBACK: "Rollback",
    BEGIN0: "Begin0",
    COMMIT0: "Commit0",
    REFRESH: "Refresh",
    MACRO_BEGIN: "MacroBegin",
    MACRO_COMMIT: "MacroCommit",
    MACRO_ABORT: "MacroAbort",
    CREATE_DB: "CreateDB",
    ATTACH_DB: "AttachDB",
    DETACH_DB: "DetachDB",
    RECOVERY_UNDO: "RecoveryUndo",
    RECOVERY_QUIT: "RecoveryQuit",
    FULL_BACKUP: "FullBackup",
    INC_BACKUP: "IncBackup",
    JET_OP: "JetOp",
    TRACE: "Trace",
    SHUTDOWN_MARK: "ShutDownMark",
    CREATE_MULTI_EXTENT_FDP: "CreateMultipleExtentFDP",
    CREATE_SINGLE_EXTENT_FDP: "CreateSingleExtentFDP",
    CONVERT_FDP: "ConvertFDP",
    SPLIT: "Split",
    MERGE: "Merge",
    INSERT: "Insert",
    FLAG_INSERT: "FlagInsert",
    FLAG_INSERT_AND_REPLACE_DATA: "FlagInsertAndReplaceData",
    FLAG_DELETE: "FlagDelete",
    REPLACE: "Replace",
    REPLACE_D: "ReplaceD",
    DELETE: "Delete",
    UNDO_INFO: "UndoInfo",
    DELTA: "Delta",
    SET_EXTERNAL_HEADER: "SetExternalHeader",
    UNDO: "Undo",
    CHECKSUM: "Checksum",
    EXT_RESTORE: "ExtRestore",
    BACKUP: "Backup",
    EMPTY_TREE: "EmptyTree",
    INIT2: "Init2",
    TERM2: "Term2",
    RECOVERY_UNDO2: "RecoveryUndo2",
    RECOVERY_QUIT2: "RecoveryQuit2",
    BEGIN_DT: "BeginDT",
    PREP_COMMIT: "PrepCommit",
    PREP_ROLLBACK: "PrepRollback",
    FORCE_WRITE_LOG: "ForceWriteLog",
    CONVERT_FDP2: "ConvertFDP2",
    EXT_RESTORE2: "ExtRestore2",
    BACKUP2: "Backup2",
    FORCE_LOG_ROLLOVER: "ForceLogRollover",
    SPLIT2: "Split2",
    MERGE2: "Merge2",
    SCRUB: "Scrub",
    PAGE_MOVE: "PageMove",
    PAGE_PATCH_REQUEST: "PagePatchRequest",
    MACRO_INFO: "MacroInfo",
    EXTEND_DB: "ExtendDB",
    COMMIT_CTX: "CommitCtx",
    SCAN_CHECK: "ScanCheck",
    NOP2: "NOP2",
    REATTACH: "ReAttach",
    MACRO_INFO2: "MacroInfo2",
    FREE_FDP: "FreeFDP",
    75: "Ignored9",
    FRAGMENT_BEGIN: "FragmentBegin",
    FRAGMENT: "Fragment",
    SHRINK_DB: "ShrinkDB",
    CREATE_DB_FINISH: "CreateDBFinish",
    RECOVERY_QUIT_KEEP_ATTACHMENTS: "RecoveryQuitKeepAttachments",
    TRIM_DB: "TrimDB",
    SET_DB_VERSION: "SetDbVersion",
    DELTA64: "Delta64",
    SHRINK_DB2: "ShrinkDB2",
    NEW_PAGE: "NewPage",
    ROOT_PAGE_MOVE: "RootPageMove",
    SIGNAL_ATTACH_DB: "SignalAttachDb",
    SCAN_CHECK2: "ScanCheck2",
    SHRINK_DB3: "ShrinkDB3",
    EXTENT_FREED: "ExtentFreed",
    EXTENT_FREED2: "ExtentFreed2",
    **{number: f"Ignored{number - 72}" for number in range(82, 92)},
}

# The classification of every type. A type absent here is not one the engine defines (a retired or reserved number).
CLASSES: dict[int, Class] = {
    **dict.fromkeys(
        (
            NOP,
            INIT,
            TERM,
            MS,
            END,
            RECOVERY_UNDO,
            RECOVERY_QUIT,
            FULL_BACKUP,
            INC_BACKUP,
            JET_OP,
            TRACE,
            SHUTDOWN_MARK,
            CHECKSUM,
            EXT_RESTORE,
            BACKUP,
            INIT2,
            TERM2,
            RECOVERY_UNDO2,
            RECOVERY_QUIT2,
            FORCE_WRITE_LOG,
            EXT_RESTORE2,
            BACKUP2,
            FORCE_LOG_ROLLOVER,
            PAGE_PATCH_REQUEST,
            MACRO_INFO,
            EXTEND_DB,
            COMMIT_CTX,
            SCAN_CHECK,
            NOP2,
            REATTACH,
            MACRO_INFO2,
            FREE_FDP,
            75,
            FRAGMENT_BEGIN,
            FRAGMENT,
            SHRINK_DB,
            SHRINK_DB2,
            SHRINK_DB3,
            TRIM_DB,
            EXTENT_FREED,
            EXTENT_FREED2,
            RECOVERY_QUIT_KEEP_ATTACHMENTS,
            SET_DB_VERSION,
            SCAN_CHECK2,
            *range(82, 92),
        ),
        Class.SKIP,
    ),
    **dict.fromkeys(
        (BEGIN, COMMIT, ROLLBACK, BEGIN0, COMMIT0, REFRESH, MACRO_BEGIN, MACRO_COMMIT, MACRO_ABORT, BEGIN_DT, PREP_COMMIT, PREP_ROLLBACK),
        Class.DELIMIT,
    ),
    **dict.fromkeys((CREATE_DB, ATTACH_DB, DETACH_DB, CREATE_DB_FINISH, SIGNAL_ATTACH_DB), Class.ATTACH),
    **dict.fromkeys(
        (
            INSERT,
            FLAG_DELETE,
            REPLACE,
            REPLACE_D,
            DELETE,
            DELTA,
            DELTA64,
            SET_EXTERNAL_HEADER,
            UNDO,
            UNDO_INFO,
            FLAG_INSERT_AND_REPLACE_DATA,
            SPLIT2,
            MERGE2,
            NEW_PAGE,
            CREATE_MULTI_EXTENT_FDP,
            CREATE_SINGLE_EXTENT_FDP,
            CONVERT_FDP2,
        ),
        Class.APPLY,
    ),
    **dict.fromkeys(
        (FLAG_INSERT, CONVERT_FDP, SPLIT, MERGE, EMPTY_TREE, SCRUB, PAGE_MOVE, ROOT_PAGE_MOVE),
        Class.UNSUPPORTED,
    ),
}

# --- sizes -----------------------------------------------------------------------------------------------------------
_LR_PAGE = 32  # lrtyp, procid(2), dbid, pgno(4), dbtime(8), dbtimeBefore(8), trxBegin0(4), level, iline(2), flags
_LR_NODE = _LR_PAGE + 12  # + rceid, pgnoFDP, objidFDP
_DBMS_PARAM = 567

#: The length of the fixed part of each type; a type with a tail adds it in :func:`record_size`.
_FIXED: dict[int, int] = {
    NOP: 1,
    INIT: 1 + _DBMS_PARAM,
    TERM: 18,
    MS: 9,
    END: 1,
    BEGIN: 4,
    COMMIT: 4,
    ROLLBACK: 4,
    BEGIN0: 8,
    COMMIT0: 8,
    REFRESH: 7,
    MACRO_BEGIN: 11,
    MACRO_COMMIT: 11,
    MACRO_ABORT: 11,
    CREATE_DB: 43,
    ATTACH_DB: 75,
    DETACH_DB: 7,
    RECOVERY_UNDO: 1,
    RECOVERY_QUIT: 18,
    FULL_BACKUP: 3,
    INC_BACKUP: 3,
    JET_OP: 4,
    TRACE: 5,
    SHUTDOWN_MARK: 1,
    CREATE_MULTI_EXTENT_FDP: _LR_PAGE + 24,
    CREATE_SINGLE_EXTENT_FDP: _LR_PAGE + 16,
    CONVERT_FDP: _LR_PAGE + 28,
    SPLIT: _LR_PAGE + 70,
    MERGE: _LR_PAGE + 56,
    INSERT: _LR_NODE + 6,
    FLAG_INSERT: _LR_NODE + 4,
    FLAG_INSERT_AND_REPLACE_DATA: _LR_NODE + 8,
    FLAG_DELETE: _LR_NODE,
    REPLACE: _LR_NODE + 6,
    REPLACE_D: _LR_NODE + 6,
    DELETE: _LR_NODE,
    UNDO_INFO: _LR_NODE + 12,
    DELTA: _LR_NODE + 10,
    SET_EXTERNAL_HEADER: _LR_NODE + 2,
    UNDO: _LR_NODE + 7,
    EMPTY_TREE: _LR_NODE + 2,
    INIT2: 1 + _DBMS_PARAM + 8,
    TERM2: 26,
    RECOVERY_UNDO2: 9,
    RECOVERY_QUIT2: 26,
    BEGIN_DT: 8,
    PREP_COMMIT: 7,
    PREP_ROLLBACK: 3,
    FORCE_WRITE_LOG: 3,
    CONVERT_FDP2: _LR_PAGE + 36,
    EXT_RESTORE: 3,
    EXT_RESTORE2: 3,
    BACKUP: 5,
    BACKUP2: 32,
    FORCE_LOG_ROLLOVER: 5,
    SPLIT2: _LR_PAGE + 70 + 8,
    MERGE2: _LR_PAGE + 56 + 8,
    SCRUB: _LR_NODE + 10,
    PAGE_MOVE: _LR_PAGE + 64,
    PAGE_PATCH_REQUEST: 46,
    FRAGMENT_BEGIN: 7,
    FRAGMENT: 3,
    SHRINK_DB: 10,
    CREATE_DB_FINISH: 4,
    RECOVERY_QUIT_KEEP_ATTACHMENTS: 26,
    TRIM_DB: 10,
    SET_DB_VERSION: 14,
    DELTA64: _LR_NODE + 14,
    SHRINK_DB2: 10,
    NEW_PAGE: 20,
    ROOT_PAGE_MOVE: 16,
    SIGNAL_ATTACH_DB: 2,
    SHRINK_DB3: 18,
    EXTENT_FREED: 11,
    EXTENT_FREED2: 19,
    SCAN_CHECK2: 27,
}
_IGNORED_FIXED = 5  # lrtyp + a 4-byte length of the rest


def _u16(data: bytes | memoryview, offset: int) -> int:
    return struct.unpack_from("<H", data, offset)[0]


def _u32(data: bytes | memoryview, offset: int) -> int:
    return struct.unpack_from("<I", data, offset)[0]


class UnknownRecordTypeError(ValueError):
    """The bytes name a record type the engine does not define, or one whose length cannot be known here."""

    def __init__(self, record_type: int) -> None:
        super().__init__(f"record type {record_type}")
        self.record_type = record_type


#: For the types whose length depends on their own fields: the offsets of the 16-bit and of the 32-bit fields that are added to the
#: fixed length (the sizes of the key, the data and so on that follow it).
_TAIL_U16: dict[int, tuple[int, ...]] = {
    INSERT: (44, 46, 48),
    FLAG_INSERT: (44, 46),
    FLAG_INSERT_AND_REPLACE_DATA: (44, 46),
    UNDO_INFO: (54, 44, 46),
    DELTA: (44, 46),
    DELTA64: (44, 46),
    UNDO: (44, 46),
    SET_EXTERNAL_HEADER: (44,),
    EMPTY_TREE: (44,),
    SCRUB: (52,),
    TRACE: (3,),
    FORCE_LOG_ROLLOVER: (3,),
    FULL_BACKUP: (1,),
    INC_BACKUP: (1,),
    EXT_RESTORE: (1,),
    EXT_RESTORE2: (1,),
    BACKUP: (3,),
    BACKUP2: (30,),
    ATTACH_DB: (72,),
    DETACH_DB: (4,),
    SPLIT: (100, 96, 98),
    SPLIT2: (100, 96, 98),
    MERGE: (86,),
    MERGE2: (86,),
}
_TAIL_U32: dict[int, tuple[int, ...]] = {PAGE_MOVE: (88, 92), PREP_COMMIT: (4,), SPLIT2: (106,), MERGE2: (92,)}
_REPLACE_SIZE_MASK = 0x7FFF
_CREATE_DB_EXTRA_FLAG = 0x04


def record_size(data: bytes | memoryview, offset: int = 0) -> int:
    """The length in bytes of the record that starts at ``offset`` of ``data``; its own fixed fields decide it.

    Raises :class:`UnknownRecordTypeError` for a type this module has no layout for.
    """
    record_type = data[offset]
    if record_type in _IGNORED:
        return _IGNORED_FIXED + _u32(data, offset + 1)
    fixed = _FIXED.get(record_type)
    if fixed is None:
        raise UnknownRecordTypeError(record_type)
    if record_type in {REPLACE, REPLACE_D}:
        return fixed + (_u16(data, offset + 44) & _REPLACE_SIZE_MASK)
    if record_type == CREATE_DB:
        return fixed + _u16(data, offset + 40) + (4 if data[offset + 42] & _CREATE_DB_EXTRA_FLAG else 0)
    return (
        fixed
        + sum(_u16(data, offset + field) for field in _TAIL_U16.get(record_type, ()))
        + sum(_u32(data, offset + field) for field in _TAIL_U32.get(record_type, ()))
    )
