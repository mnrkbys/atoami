# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: RUF001 -- the meanings are the Japanese texts the tools return
"""The ``time_kind`` values of every pattern-B capability, each with a one-line meaning (docs/mcp/08, ADR-0251).

A pattern-B row is one time of one record, and ``time_kind`` names which. The name is the source's column or field in snake case, and it
says little about what the time is: ``modified_time`` of the shim cache is a file's modification time and not an execution time. This
module is where the meaning is declared, once, for ``list_capabilities`` to return and for the tables of docs/mcp/08 and
docs/design/10 to be checked against.

:data:`TIME_KIND_MEANINGS` is written for the capabilities whose runners name their times in code (everything but the registry, which
:mod:`atoami.runners.registry.plugin_time_meanings` covers by plugin, and the catalog families). The catalog families (the
Volatility and MemProcFS plugins and the browser databases) have their kinds read from the catalog's time columns, so the list is complete
by construction. The meaning of each is the catalog's own ``time_meanings`` / ``meaning`` for the column; where the catalog declares none the
entry says so (``meaning`` is ``None``) rather than leaving the kind out, so that a reader does not take an undeclared kind for an event time.
A text says what the field is and nothing about how to judge it.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from atoami.runners.browser.catalog import load_catalog as load_browser_catalog
from atoami.runners.memory.catalog.model import load_catalog as load_memory_catalog
from atoami.runners.memory.memprocfs_catalog import load_memprocfs_catalog
from atoami.runners.registry.plugin_time_meanings import KEY_LAST_WRITE_MEANING, PLUGIN_TIME_MEANINGS
from atoami.runners.registry.plugin_times import KEY_LAST_WRITE, PLUGIN_TIME_FIELDS
from atoami.runners.srum.catalog import load_catalog as load_srum_catalog

if TYPE_CHECKING:
    from collections.abc import Mapping


@dataclass(frozen=True, slots=True)
class TimeKindMeaning:
    """One ``time_kind`` of a capability: its meaning (``None`` where not declared yet) and, for ``registry_entries``, the RECmd plugin that writes it."""

    time_kind: str
    meaning: str | None
    scope: str | None = None


#: What the chapter tables say for a kind whose meaning is not declared (the tool returns ``meaning`` null and a note).
_NOT_DECLARED = "未宣言"

#: The meaning of ``timestamp`` of a SRUM record: the time the provider wrote it (docs/design/10 10.8).
_SRUM_TIMESTAMP = "SRUMのプロバイダが記録を書いた時刻（`TimeStamp`）"

#: Capability -> {``time_kind``: meaning}, for the capabilities whose runners name their times in code.
TIME_KIND_MEANINGS: Final[Mapping[str, Mapping[str, str]]] = MappingProxyType(
    {
        "prefetch_execution": {
            "last_run": "Prefetchファイルが記録する実行時刻の1つ目（最終実行）",
            **{
                f"previous_run_{n}": f"Prefetchファイルが記録する実行時刻の{n + 2}つ目（{'最終実行' if n == 0 else f'previous_run_{n - 1}'}の1つ前の実行）。番号は記録の位置で、空の時刻の後ろを詰めない"
                for n in range(7)
            },
        },
        "lnk_access": {
            "target_created": "ショートカットのターゲットのファイルの作成時刻（LNKに記録された値）",
            "target_modified": "ショートカットのターゲットのファイルの更新時刻（LNKに記録された値）",
            "target_accessed": "ショートカットのターゲットのファイルのアクセス時刻（LNKに記録された値）",
            "tracker_created_on": "TrackerDataBaseBlockが記録するショートカットの生成時刻",
        },
        "scheduled_tasks": {
            "registration_date": "タスクの定義に書かれた登録日時（RegistrationInfo/Date。時差のあるものだけ）",
            "last_run_time": ".jobに記録された最後の実行時刻（時差のあるものだけ）",
        },
        "outlook_items": {
            "submit_time": "項目が送信された時刻（`PidTagClientSubmitTime`）",
            "delivery_time": "項目がストアに届いた時刻（`PidTagMessageDeliveryTime`。利用者が読んだ時刻ではない）",
            "creation_time": "ストアで項目が作られた時刻（同期やコピーの時刻のことがある）",
        },
        "search_index_items": {
            "date_created": "索引が持つ項目の作成日時",
            "date_modified": "索引が持つ項目の更新日時",
            "date_accessed": "索引が持つ項目のアクセス日時",
            "item_date": "索引が持つ項目の代表の日時（種類により意味が違う）",
            "gather_time": "索引が項目を集めた時刻（利用者の操作の時刻ではない）",
            "gather_last_modified": "索引の収集が記録する項目の更新日時",
            "date_visited": "索引が持つ閲覧日時（閲覧の項目）",
            "activity_start_time": "索引が持つ活動の開始時刻",
            "activity_end_time": "索引が持つ活動の終了時刻",
        },
        "activity_timeline": {
            "start_time": "活動の開始時刻",
            "end_time": "活動の終了時刻",
            "created_time": "記録が作られた時刻",
            "last_modified_time": "記録が最後に変更された時刻（同期を含む）",
            "last_modified_on_client": "端末で記録が最後に変更された時刻",
            "original_last_modified_on_client": "元の記録が端末で最後に変更された時刻",
            "expiration_time": "記録が消える予定の時刻（起きた出来事の時刻ではない）",
            "local_expiration_time": "端末で記録が消える予定の時刻（起きた出来事の時刻ではない）",
            "operation_expiration_time": "送信待ちの記録が消える予定の時刻（起きた出来事の時刻ではない）",
        },
        "cryptnet_url_cache": {
            "last_sync_time": "CryptoAPIがそのURLを最後に取得した時刻（利用者がURLを開いた時刻とは限らない）",
            "last_modified": "取得元が返した更新日時（端末の出来事の時刻ではない）",
            "this_update": "取得した失効情報が持つ発行日時",
            "next_update": "取得した失効情報が持つ次の発行の予定日時",
            "publish_time": "取得した内容が持つ公開日時",
            "expire_time": "控えの期限（起きた出来事の時刻ではない）",
        },
        "remote_access_logs": {
            "time": "ツールがUTCか時差付きで書いた出来事の時刻",
            "end_time": "TeamViewerの接続の一覧が記録した接続の終了",
        },
        "jumplist_access": {
            "target_created": "ジャンプリストの項目のターゲットのファイルの作成時刻（項目のLNKに記録された値）",
            "target_modified": "ジャンプリストの項目のターゲットのファイルの更新時刻（項目のLNKに記録された値）",
            "target_accessed": "ジャンプリストの項目のターゲットのファイルのアクセス時刻（項目のLNKに記録された値）",
            "tracker_created_on": "TrackerDataBaseBlockが記録する項目のショートカットの生成時刻",
            "destlist_creation_time": "DestListの項目が作られた時刻（`CreationTime`）。Customのジャンプリストは持たない",
            "destlist_last_modified": "DestListの項目が最後に開かれた時刻（`LastModified`）。Customのジャンプリストは持たない",
        },
        "bits_jobs": {
            "created": "ジョブの作成時刻",
            "modified": "ジョブが最後に変更された時刻",
            "transfer_completed": "ジョブの転送が完了した時刻",
            "expiration": "ジョブが変更されなければBITSが削除する時刻（起きた出来事の時刻ではない）",
            "remote_modified": "ファイルの記録が持つ取得元の更新時刻（端末の出来事の時刻ではない）",
        },
        "onedrive_items": {
            "last_change": "同期データベースが持つ項目の`lastChange`",
            "disk_creation": "同期データベースが持つ`diskCreationTime`",
            "disk_last_access": "同期データベースが持つ`diskLastAccessTime`",
            "first_hydration": "`od_HydrationData`の`firstHydrationTime`（秒として読む。試料で確かめていない）",
            "last_hydration": "`od_HydrationData`の`lastHydrationTime`（秒として読む。試料で確かめていない）",
            "hydration_notification": "古い版の`od_HydrationData`の`notificationTime`（秒として読む。試料で確かめていない）",
        },
        "shellbag_access": {
            "timestamp": "値を持つキー（`key_path`）の最終書き込み時刻。そのキーの値（子の項目・`MRUListEx`）のいずれかが最後に書かれた時刻",
            "subkey_last_write": "項目のサブキー（`key_path\\value_name`）の最終書き込み時刻。その項目の子が最後に書かれた時刻",
            "created": "項目が記録されたときの、フォルダ自身の作成時刻（FAT形式で2秒単位。イベントの時刻ではない）",
            "modified": "項目が記録されたときの、ファイル項目の更新時刻（FAT形式で2秒単位。イベントの時刻ではない）",
            "accessed": "項目が記録されたときの、フォルダ自身のアクセス時刻（FAT形式で2秒単位。イベントの時刻ではない）",
        },
        "amcache_file_entries": {
            "file_key_last_write_timestamp": "項目のキーの最終書き込み時刻",
            "link_date": "実行ファイルのPEヘッダに記録されているリンク日時",
            "volume_id_last_write_timestamp": "旧形式のハイブの、ボリュームのキーの最終書き込み時刻",
            "last_modified": "旧形式のハイブの値`11`。ファイルの更新時刻",
            "created": "旧形式のハイブの値`12`。ファイルの作成時刻",
            "last_modified_store": "旧形式のハイブの値`17`。Server 2012 R2の実物ではファイルの`$SI`の更新時刻と一致した",
        },
        "amcache_driver_binaries": {
            "key_last_write_timestamp": "項目のキーの最終書き込み時刻",
            "driver_time_stamp": "ドライバのPEヘッダに記録されているリンク日時",
            "driver_last_write_time": "ドライバのファイルの最終書き込み時刻",
        },
        "amcache_driver_packages": {
            "key_last_write_timestamp": "項目のキーの最終書き込み時刻",
            "date": "パッケージのドライバの日付（INFの`DriverVer`）",
        },
        "ual_client_access": {
            "day": "アクセスがあった日（UTCの0時。精度は日で、0時にアクセスがあったことは意味しない）",
            "insert_date": "その年に初めてアクセスした時刻（`InsertDate`）",
            "last_access": "その年に最後にアクセスした時刻（`LastAccess`）",
        },
        "ual_role_access": {
            "first_seen": "ロールが初めて確認された時刻（`FirstSeen`）",
            "last_seen": "ロールが最後に確認された時刻（`LastSeen`）。年を越えることがある",
        },
        "ual_virtual_machines": {
            "creation_time": "仮想マシンの作成時刻（`CreationTime`）",
            "last_seen_active": "仮想マシンが最後にアクティブだった時刻（`LastSeenActive`）",
        },
        "ual_system_identity": {
            "creation_time": "構成の行が作られた時刻（`CreationTime`）",
            "os_last_boot_up_time": "OSの最終起動時刻（`OSLastBootUpTime`をUTCに直した時刻）",
        },
        "srum_network_connectivity": {"timestamp": _SRUM_TIMESTAMP, "connect_start_time": "接続の開始時刻（`ConnectStartTime`）"},
        "srum_app_timeline": {"timestamp": _SRUM_TIMESTAMP, "end_time": "区間の終了時刻（`EndTime`）"},
        "srum_vfu": {"timestamp": _SRUM_TIMESTAMP, "start_time": "区間の開始時刻（`StartTime`）", "end_time": "区間の終了時刻（`EndTime`）"},
        "srum_energy_usage": {"timestamp": _SRUM_TIMESTAMP, "event_timestamp": "イベントの時刻（`EventTimestamp`）"},
    }
)


def _catalog_kinds() -> dict[str, dict[str, str | None]]:
    """Each catalog family's ``time_kind`` names with the meaning the catalog declares for its time column (``None`` where it declares none)."""
    kinds: dict[str, dict[str, str | None]] = {}
    for volatility in load_memory_catalog().capabilities:
        if volatility.multi_time:
            kinds[volatility.name] = {column.name: column.meaning for column in volatility.datetime_columns}
    for memprocfs in load_memprocfs_catalog().capabilities:
        if memprocfs.multi_time:
            kinds[memprocfs.name] = {column.name: column.meaning for column in memprocfs.datetime_columns}
    for browser in load_browser_catalog().capabilities:
        if browser.multi_time:
            kinds[browser.capability] = {column.name: column.meaning for column in browser.time_columns}
    return kinds


def declared_srum_kinds() -> dict[str, tuple[str, ...]]:
    """The ``time_kind`` names of the pattern-B SRUM tables, as the runner writes them (``timestamp`` first)."""
    return {
        table.capability: ("timestamp", *(column.name for column in table.time_columns)) for table in load_srum_catalog().tables if table.time_columns
    }


def time_kinds(capability: str) -> tuple[TimeKindMeaning, ...]:
    """The ``time_kind`` values ``capability`` can write, with their meanings; empty for a capability that has no ``time_kind``.

    The kinds of a catalog family carry the meaning their catalog declares for the time column, or ``None`` where it declares none.
    """
    if capability == "registry_entries":
        plugin_kinds = (
            TimeKindMeaning(kind, PLUGIN_TIME_MEANINGS[(plugin, kind)], plugin) for plugin, fields in PLUGIN_TIME_FIELDS.items() for _, kind in fields
        )
        return (TimeKindMeaning(KEY_LAST_WRITE, KEY_LAST_WRITE_MEANING), *plugin_kinds)
    declared = TIME_KIND_MEANINGS.get(capability)
    if declared is not None:
        return tuple(TimeKindMeaning(kind, meaning) for kind, meaning in declared.items())
    return tuple(TimeKindMeaning(kind, meaning) for kind, meaning in _catalog_kinds().get(capability, {}).items())


def undeclared_capabilities() -> tuple[str, ...]:
    """The pattern-B capabilities with a ``time_kind`` whose meaning is not declared, sorted."""
    return tuple(sorted(name for name, kinds in _catalog_kinds().items() if name not in TIME_KIND_MEANINGS and None in kinds.values()))


def render_meaning_tables() -> str:
    """The Markdown tables of docs/mcp/08「`time_kinds`」, from the declarations: the registry by plugin, the other declared capabilities, then the catalog families that declare any."""
    lines = ["| プラグイン | `time_kind` | 意味 |", "| --- | --- | --- |"]
    lines.extend(
        f"| `{plugin}` | `{kind}` | {PLUGIN_TIME_MEANINGS[(plugin, kind)]} |" for plugin, fields in PLUGIN_TIME_FIELDS.items() for _, kind in fields
    )
    lines += ["", "| Capability | `time_kind` | 意味 |", "| --- | --- | --- |"]
    lines.extend(f"| `{capability}` | `{kind}` | {meaning} |" for capability, kinds in TIME_KIND_MEANINGS.items() for kind, meaning in kinds.items())
    declared_catalogs = {name: kinds for name, kinds in _catalog_kinds().items() if name not in TIME_KIND_MEANINGS and any(kinds.values())}
    lines += ["", "| カタログのCapability | `time_kind` | 意味 |", "| --- | --- | --- |"]
    lines.extend(
        f"| `{capability}` | `{kind}` | {meaning or _NOT_DECLARED} |"
        for capability, kinds in declared_catalogs.items()
        for kind, meaning in kinds.items()
    )
    return "\n".join(lines)
