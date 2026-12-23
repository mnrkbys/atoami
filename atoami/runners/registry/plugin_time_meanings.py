# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: RUF001 -- the meanings are the Japanese texts the tools return
"""What each time a RECmd plugin writes is, in one line (docs/design/10-normalized-schema.md 10.3, ADR-0251).

:data:`plugin_times.PLUGIN_TIME_FIELDS` says *which* of a plugin's fields are times; this table says *what each one is*, so that
``list_capabilities`` can give a reader the meaning of a ``time_kind`` it would otherwise guess from the name (a ``modified_time`` is not
an execution time). A text states what the field is and nothing about how to judge it. The tests hold the two tables to the same keys.

``registry_items`` stores no plugin, so the entry is keyed by the plugin and the text begins with the artifact's usual name; the row's
``sub_category`` is RECmd's own description of the batch line and is read from the data (``summarize_records`` over ``sub_category`` and
``time_kind``).
"""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping

#: The meaning of the key's own ``LastWriteTimestamp`` child (``plugin_times.KEY_LAST_WRITE``).
KEY_LAST_WRITE_MEANING: Final = "行のキー（`key_path`）自体の最終書き込み時刻。行の特定の値が書かれた時刻とは限らない"


#: (plugin, ``time_kind``) -> the meaning, or ``None`` where it is not confirmed yet (the plugin's own ``Timestamp`` whose source is not
#: checked); ``list_capabilities`` then says so. The keys are exactly those of ``plugin_times.PLUGIN_TIME_FIELDS``.
PLUGIN_TIME_MEANINGS: Final[Mapping[tuple[str, str], str | None]] = MappingProxyType(
    {
        ("AppCompat", "modified_time"): "ShimCache（AppCompatCache）の項目が持つファイルの最終更新時刻。実行時刻でも、キャッシュに入った時刻でもない",
        ("AppPaths", "timestamp"): None,
        ("BamDam", "execution_time"): "BAM/DAMが記録するプログラムの最終実行時刻",
        ("CIDSizeMRU", "opened_on"): "CIDSizeMRU（開く・保存するダイアログの履歴）の項目が開かれた時刻（`OpenedOn`）。時刻が付く項目だけである",
        ("DeviceClasses", "timestamp"): "デバイスのクラスの項目（デバイスのサブキー）の最終書き込み時刻（`Timestamp`）",
        ("JumplistData", "executed_on"): "JumplistDataの項目が実行された時刻（`ExecutedOn`）",
        (
            "LastVisitedPidlMRU",
            "opened_on",
        ): "LastVisitedPidlMRU（最後に使ったフォルダの履歴）の項目が開かれた時刻（`OpenedOn`）。時刻が付く項目だけである",
        ("NetworkAdapters", "timestamp"): None,
        ("OfficeMRU", "last_opened"): "Office MRUの項目が最後に開かれた時刻（`LastOpened`）",
        (
            "OpenSavePidlMRU",
            "opened_on",
        ): "OpenSavePidlMRU（開く・保存するダイアログの履歴）の項目が開かれた時刻（`OpenedOn`）。時刻が付く項目だけである",
        ("Products", "timestamp"): None,
        ("ProfileList", "timestamp"): None,
        ("ProfileList", "last_logon_time"): "プロファイルの前回のログオン時刻（`LastLogonTime`）",
        ("ProfileList", "last_logoff_time"): "プロファイルの前回のログオフ時刻（`LastLogoffTime`）",
        ("RADAR", "last_detection_time"): "RADARが記録した最後の検出時刻（`LastDetectionTime`）",
        ("RecentDocs", "opened_on"): "RecentDocsの項目が開かれた時刻（`OpenedOn`）。時刻が付く項目だけである",
        ("RecentDocs", "extension_last_opened"): "RecentDocsの拡張子ごとのキーの最終書き込み時刻（`ExtensionLastOpened`）",
        ("SCSI", "timestamp"): None,
        ("SCSI", "initial_timestamp"): None,
        ("SCSI", "installed"): "SCSIデバイスのインストール時刻（`Installed`）",
        ("SCSI", "first_installed"): "SCSIデバイスの最初のインストール時刻（`FirstInstalled`）",
        ("SCSI", "last_connected"): "SCSIデバイスの最後の接続時刻（`LastConnected`）",
        ("Services", "name_key_last_write"): "サービスのキーの最終書き込み時刻（`NameKeyLastWrite`）",
        ("Services", "parameters_key_last_write"): "サービスの`Parameters`サブキーの最終書き込み時刻（`ParametersKeyLastWrite`）",
        ("TaskCache", "created_on"): "TaskCacheが記録するタスクの作成時刻（`CreatedOn`）",
        ("TaskCache", "last_start"): "TaskCacheが記録するタスクの最後の開始時刻（`LastStart`）",
        ("TaskCache", "last_stop"): "TaskCacheが記録するタスクの最後の停止時刻（`LastStop`）",
        ("UnInstall", "timestamp"): None,
        ("USB", "installed"): "USBデバイスのインストール時刻（`Installed`）",
        ("USB", "first_installed"): "USBデバイスの最初のインストール時刻（`FirstInstalled`）",
        ("USB", "last_connected"): "USBデバイスの最後の接続時刻（`LastConnected`）",
        ("USBSTOR", "timestamp"): None,
        ("USBSTOR", "installed"): "USBストレージのインストール時刻（`Installed`）",
        ("USBSTOR", "first_installed"): "USBストレージの最初のインストール時刻（`FirstInstalled`）",
        ("USBSTOR", "last_connected"): "USBストレージの最後の接続時刻（`LastConnected`）",
        ("UserAccounts", "created_on"): "アカウントの作成時刻（`CreatedOn`）",
        ("UserAccounts", "last_password_change"): "アカウントのパスワードの最終変更時刻（`LastPasswordChange`）",
        ("UserAccounts", "last_login_time"): "アカウントの最終ログオン時刻（`LastLoginTime`）",
        ("UserAccounts", "last_incorrect_password"): "アカウントの最後の誤ったパスワードの入力時刻（`LastIncorrectPassword`）",
        (
            "UserAssist",
            "last_executed",
        ): "プログラムの最終実行時刻（`LastExecuted`）。最後の1回だけで、それ以前の実行は残らない。値が0のときは時刻なし",
        ("VolumeInfoCache", "timestamp"): None,
        ("WindowsApp", "install_time"): "Windowsアプリのインストール時刻（`InstallTime`）",
        ("WindowsPortableDevices", "timestamp"): None,
    }
)
