# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Every capability's declaration, in one place (docs/design/08-runner-contract.md「Capability追加時の読み取り側実装ポイント」, ADR-0141).

:data:`CAPABILITY_SPECS` holds one :class:`CapabilitySpec` per capability. The twenty capabilities whose runners convert a tool's
output with code are written out here; the memory, SRUM, browser, UAL and Amcache ones are produced from their catalogs by
:mod:`atoami.runners.catalog_specs`. ``schema.py`` and ``mcp/query_profile.py`` compute the tables the rest of the code
reads (``CAPABILITY_COLUMNS``, ``CAPABILITY_DEFAULT_FIELDS`` and the others) from this set.
"""

from __future__ import annotations

from types import MappingProxyType

from atoami.runners.capability_spec import CapabilitySpec, FlatSchema
from atoami.runners.catalog_specs import amcache_specs, browser_specs, memory_specs, mpfs_specs, srum_specs, ual_specs
from atoami.runners.child_table import (
    INTEGER,
    JSON_ARRAY,
    JSON_OBJECT,
    NULLABLE_INTEGER,
    NULLABLE_JSON_OBJECT,
    NULLABLE_TEXT,
    TEXT,
    TIME_EVENTS,
    TIME_KIND,
    ChildTableSpec,
    EventSource,
    UniqueIndex,
)

PREFETCH_TABLE_SPEC = ChildTableSpec(
    parent_table="pf_files",
    link_column="pf_file_id",
    parent_columns=MappingProxyType(
        {
            "_partition": NULLABLE_JSON_OBJECT,
            "executable_name": TEXT,
            # Null when the prefix match found no candidate or could not pick between
            # several, so `detected_full_path IS NULL` selects the entries whose
            # executable could not be resolved (docs/design/10-normalized-schema.md).
            "detected_full_path": NULLABLE_TEXT,
            "pf_hash": TEXT,
            "size": INTEGER,
            "run_count": INTEGER,
            # Every volume the Prefetch file references, in the file's own order. The
            # first element is not the primary one: on the reference host the entry
            # for BITLOCKERWIZARDELEV.EXE names an uncollected volume first and the
            # collected one second, so a correlation has to look at all of them
            # (docs/design/10-normalized-schema.md「参照ボリューム」, ADR-0018).
            "volumes": JSON_ARRAY,
            "source_file": TEXT,
            "files_loaded": JSON_ARRAY,
            # The folders the execution referenced. Kept whole for the same reason
            # files_loaded is: which paths matter is the investigator's call, not the
            # runner's (docs/design/10-normalized-schema.md「prefetch_execution」).
            "directories": JSON_ARRAY,
            "details": JSON_OBJECT,
        },
    ),
    events=EventSource(key="execution_timestamps", action="EXECUTE"),
    record_columns=TIME_KIND,
    unique_indexes=(
        UniqueIndex(
            name="ux_pf_files",
            columns=("_host_id", "_artifact_id", "_source", "source_file"),
        ),
    ),
)


ONEDRIVE_ITEMS_TABLE_SPEC = ChildTableSpec(
    parent_table="onedrive_items",
    link_column="onedrive_item_id",
    parent_columns=MappingProxyType(
        {
            "_partition": NULLABLE_JSON_OBJECT,
            "account": TEXT,
            "item_type": TEXT,
            "resource_id": NULLABLE_TEXT,
            "parent_resource_id": NULLABLE_TEXT,
            "parent_scope_id": NULLABLE_TEXT,
            "name": NULLABLE_TEXT,
            "path": NULLABLE_TEXT,
            "size": NULLABLE_INTEGER,
            # The stored values as they are: their meaning is not verified (10.14).
            "file_status": NULLABLE_INTEGER,
            "folder_status": NULLABLE_INTEGER,
            "last_known_pin_state": NULLABLE_INTEGER,
            "disk_creation_time": NULLABLE_INTEGER,
            "local_hash_algorithm": NULLABLE_INTEGER,
            "local_hash_digest": NULLABLE_TEXT,
            "server_hash_algorithm": NULLABLE_INTEGER,
            "server_hash_digest": NULLABLE_TEXT,
            "volume_id": NULLABLE_INTEGER,
            "item_index": NULLABLE_INTEGER,
            "shared_item": NULLABLE_INTEGER,
            "etag": NULLABLE_TEXT,
            "created_by": NULLABLE_TEXT,
            "modified_by": NULLABLE_TEXT,
            "hydration_count": NULLABLE_INTEGER,
            "last_hydration_type": NULLABLE_TEXT,
            "web_url": NULLABLE_TEXT,
            "library_type": NULLABLE_INTEGER,
            "source_file": TEXT,
            "details": JSON_OBJECT,
        },
    ),
    events=EventSource(key="events"),
    record_columns=TIME_KIND,
    unique_indexes=(
        UniqueIndex(name="onedrive_items_identity", columns=("_host_id", "_artifact_id", "_source", "source_file", "item_type", "resource_id")),
    ),
)

BITS_JOBS_TABLE_SPEC = ChildTableSpec(
    parent_table="bits_jobs",
    link_column="bits_job_id",
    parent_columns=MappingProxyType(
        {
            "_partition": NULLABLE_JSON_OBJECT,
            "job_id": NULLABLE_TEXT,
            "job_name": NULLABLE_TEXT,
            "description": NULLABLE_TEXT,
            "job_type": NULLABLE_TEXT,
            "priority": NULLABLE_TEXT,
            "state": NULLABLE_TEXT,
            "owner_sid": NULLABLE_TEXT,
            "notify_program": NULLABLE_TEXT,
            "notify_arguments": NULLABLE_TEXT,
            "notify_flags": NULLABLE_INTEGER,
            "error_count": NULLABLE_INTEGER,
            "transient_error_count": NULLABLE_INTEGER,
            "retry_delay": NULLABLE_INTEGER,
            "no_progress_timeout": NULLABLE_INTEGER,
            "file_count": NULLABLE_INTEGER,
            "file_id": NULLABLE_TEXT,
            "url": NULLABLE_TEXT,
            "local_path": NULLABLE_TEXT,
            "temp_path": NULLABLE_TEXT,
            "bytes_transferred": NULLABLE_INTEGER,
            "bytes_total": NULLABLE_INTEGER,
            "drive": NULLABLE_TEXT,
            "volume": NULLABLE_TEXT,
            "volume_serial": NULLABLE_INTEGER,
            "record_origin": NULLABLE_TEXT,
            "source_file": NULLABLE_TEXT,
            "source_offset": NULLABLE_INTEGER,
            "file_record_origin": NULLABLE_TEXT,
            "file_source_file": NULLABLE_TEXT,
            "file_source_offset": NULLABLE_INTEGER,
            "details": JSON_OBJECT,
        },
    ),
    events=EventSource(key="events"),
    record_columns=TIME_KIND,
    unique_indexes=(
        UniqueIndex(
            name="bits_jobs_identity",
            columns=(
                "_host_id",
                "_artifact_id",
                "_source",
                "source_file",
                "source_offset",
                "record_origin",
                "file_source_file",
                "file_source_offset",
                "file_record_origin",
                "job_id",
                "file_id",
            ),
        ),
    ),
)

LNK_TABLE_SPEC = ChildTableSpec(
    parent_table="lnk_files",
    link_column="lnk_file_id",
    parent_columns=MappingProxyType(
        {
            "_partition": NULLABLE_JSON_OBJECT,
            # Null for an SMB or other network target, which has no LinkInfo local path.
            # This column is part of the unique key below, and SQLite treats NULLs in a
            # unique index as distinct, so those rows are not deduplicated by it
            # (docs/design/08-runner-contract.md「normalized.sqliteマージ規約」, ADR-0009).
            "local_path": NULLABLE_TEXT,
            # Null when the LNK carries no Shell ID List to reconstruct the path from.
            "target_id_path": NULLABLE_TEXT,
            "arguments": TEXT,
            "size": INTEGER,
            "relative_path": TEXT,
            "working_directory": TEXT,
            "volume_serial": TEXT,
            "volume_label": TEXT,
            "machine_id": TEXT,
            "mac_addr": TEXT,
            # The shell item records the target's MFT reference; joining mft_entries on
            # (entry, sequence) is exact where matching on path is not, and a target
            # without a shell item has neither (docs/design/10-normalized-schema.md).
            "target_mft_entry": NULLABLE_INTEGER,
            "target_mft_sequence": NULLABLE_INTEGER,
            # Null when LinkInfo carries no volume information (docs/design/10-normalized-schema.md「lnk_files table」).
            "drive_type": NULLABLE_TEXT,
            # Null when the shortcut has none, as LECmd then writes none (ADR-0291).
            "environment_variables": NULLABLE_TEXT,
            "icon_location": NULLABLE_TEXT,
            "show_window": NULLABLE_TEXT,
            "anomalies": NULLABLE_TEXT,
            "source_file": TEXT,
            "details": JSON_OBJECT,
        },
    ),
    events=EventSource(key="timestamps"),
    record_columns=TIME_KIND,
    unique_indexes=(
        UniqueIndex(
            name="ux_lnk_files",
            columns=("_host_id", "_artifact_id", "_source", "source_file"),
        ),
    ),
)


JUMPLIST_TABLE_SPEC = ChildTableSpec(
    parent_table="jumplist_files",
    link_column="jumplist_file_id",
    parent_columns=MappingProxyType(
        {
            "_partition": NULLABLE_JSON_OBJECT,
            "source_file": TEXT,
            "app_id": TEXT,
            # Null when the AppId could not be resolved to an application name.
            "app_id_description": NULLABLE_TEXT,
            "entry_type": TEXT,
            # Assigned by the Runner for every row, so it is never absent; this is
            # what the `custom` partial index below discriminates on.
            "entry_index": INTEGER,
            "entry_number": NULLABLE_INTEGER,
            "mru": NULLABLE_INTEGER,
            "interaction_count": NULLABLE_INTEGER,
            "pin_status": NULLABLE_INTEGER,
            # Automatic entries have no category label at all, which is distinct from
            # the empty label Tasks-equivalent custom categories carry
            # (docs/design/10-normalized-schema.md「jumplist_files table」).
            "entry_name": NULLABLE_TEXT,
            # The four below are null on custom entries, which carry no DestList.
            "destlist_path": NULLABLE_TEXT,
            "local_path": NULLABLE_TEXT,
            "target_id_path": NULLABLE_TEXT,
            "arguments": TEXT,
            # As lnk_files holds them: empty when the entry has none, so the two capabilities read alike.
            "relative_path": TEXT,
            "working_directory": TEXT,
            "drive_type": NULLABLE_TEXT,
            "size": NULLABLE_INTEGER,
            # The embedded LNK's TrackerDataBlock, which is what lnk_access stores
            # under these same names, so the two capabilities join on them. Null when
            # the entry carries no tracker block to read them from.
            "machine_id": NULLABLE_TEXT,
            "mac_addr": NULLABLE_TEXT,
            # The DestList entry's own pair. A different structure, usually agreeing
            # with the tracker but not always, and absent from CustomDestinations
            # entirely (docs/design/10-normalized-schema.md「2つのマシン識別情報」, ADR-0019).
            "destlist_hostname": NULLABLE_TEXT,
            "destlist_mac_addr": NULLABLE_TEXT,
            "volume_serial": NULLABLE_TEXT,
            "volume_label": NULLABLE_TEXT,
            # Same MFT reference as lnk_access, and joined the same way
            # (docs/design/10-normalized-schema.md「ターゲットのMFT参照」).
            "target_mft_entry": NULLABLE_INTEGER,
            "target_mft_sequence": NULLABLE_INTEGER,
            "details": JSON_OBJECT,
        },
    ),
    events=EventSource(key="_timestamps"),
    # One key for both destination kinds: the entry's position in its Jump List file. Automatic entries have an
    # entry_number, Custom ones do not, and the position is stable because every run rewrites the runner's rows
    # (docs/design/10-normalized-schema.md「jumplist_files table」, ADR-0134).
    unique_indexes=(UniqueIndex(name="ux_jumplist_files", columns=("_host_id", "_artifact_id", "_source", "source_file", "entry_index")),),
    record_columns=TIME_KIND,
)


#: ``scheduled_tasks``: one record of a task definition is a parent; its times that state a zone are its children (10.13).
_SCHEDULED_TASKS_TABLE_SPEC = ChildTableSpec(
    parent_table="task_actions",
    link_column="task_action_id",
    parent_columns=MappingProxyType(
        {
            "_partition": NULLABLE_JSON_OBJECT,
            "task_name": NULLABLE_TEXT,
            "enabled": NULLABLE_INTEGER,
            "hidden": NULLABLE_INTEGER,
            "action_index": NULLABLE_INTEGER,
            "action_count": NULLABLE_INTEGER,
            "action_type": NULLABLE_TEXT,
            "command": NULLABLE_TEXT,
            "args": NULLABLE_TEXT,
            "working_directory": NULLABLE_TEXT,
            "com_class_id": NULLABLE_TEXT,
            "action_data": NULLABLE_TEXT,
            "user": NULLABLE_TEXT,
            "user_source": NULLABLE_TEXT,
            "logon_type": NULLABLE_TEXT,
            "run_level": NULLABLE_TEXT,
            "triggers": NULLABLE_JSON_OBJECT,
            "registration_date": NULLABLE_TEXT,
            "registration_time_zone": NULLABLE_TEXT,
            "last_run_time": NULLABLE_TEXT,
            "last_run_time_zone": NULLABLE_TEXT,
            "exit_code": NULLABLE_TEXT,
            "status": NULLABLE_TEXT,
            "author": NULLABLE_TEXT,
            "description": NULLABLE_TEXT,
            "uri": NULLABLE_TEXT,
            "path_matches_uri": NULLABLE_INTEGER,
            "security_descriptor": NULLABLE_TEXT,
            "format": NULLABLE_TEXT,
            "problems": NULLABLE_JSON_OBJECT,
            "source_file": TEXT,
            "row_index": INTEGER,
            "details": JSON_OBJECT,
        },
    ),
    events=TIME_EVENTS,
    record_columns=TIME_KIND,
    unique_indexes=(UniqueIndex(name="ux_task_actions", columns=("_host_id", "_artifact_id", "_source", "source_file", "row_index")),),
)


def _juntei_table_spec(parent_table: str, link_column: str, texts: str, integers: str = "") -> ChildTableSpec:
    """One record of a Juntei parser as a parent, its times as children (design 10.16). ``texts``/``integers`` name its columns."""
    columns = {"_partition": NULLABLE_JSON_OBJECT}
    columns.update(dict.fromkeys(texts.split(), NULLABLE_TEXT))
    columns.update(dict.fromkeys(integers.split(), NULLABLE_INTEGER))
    columns.update({"problems": NULLABLE_JSON_OBJECT, "source_file": TEXT, "row_index": INTEGER, "details": JSON_OBJECT})
    return ChildTableSpec(
        parent_table=parent_table,
        link_column=link_column,
        parent_columns=MappingProxyType(columns),
        events=TIME_EVENTS,
        record_columns=TIME_KIND,
        unique_indexes=(UniqueIndex(name=f"ux_{parent_table}", columns=("_host_id", "_artifact_id", "_source", "source_file", "row_index")),),
    )


_OUTLOOK_TABLE_SPEC = _juntei_table_spec(
    "outlook_items",
    "outlook_item_id",
    "item_id folder_path item_type message_class subject sender_name sender_address to cc bcc internet_message_id in_reply_to body_preview",
    "hidden size attachment_count",
)
_SEARCH_TABLE_SPEC = _juntei_table_spec(
    "search_items",
    "search_item_id",
    "in_tables item_path item_url name item_type kind store file_owner comp_name title author auto_summary target_url "
    "activity_app activity_text activity_content_uri user",
    "document_id is_folder is_deleted size",
)
_TIMELINE_TABLE_SPEC = _juntei_table_spec(
    "activities",
    "activity_row_id",
    "record_type status activity_id parent_activity_id app_activity_id activity_group platform_device_id account_folder "
    "operation_type_name activity_type_name app app_display_name app_path display_text description content_uri payload_type "
    "user_timezone recovered_from confidence",
    "is_local_only activity_type activity_status active_duration_seconds",
)
_URL_CACHE_TABLE_SPEC = _juntei_table_spec(
    "url_cache_entries",
    "url_cache_entry_id",
    "url host profile package object_type content_kind md5 sha1 sha256 etag response_type content_file",
    "content_size",
)
_REMOTE_ACCESS_TABLE_SPEC = _juntei_table_spec(
    "remote_access_events",
    "remote_access_event_id",
    "tool log event_type direction remote_id remote_name remote_address local_id local_address local_user profile_user "
    "authentication connection_type connection_id file file_action time end_time time_written time_zone detail message",
    "line",
)
_WEB_LOG_COLUMNS = {
    "_partition": "TEXT",
    "timestamp": "TEXT",
    "timestamp_unix_ms": "INTEGER",
    "time_kind": "TEXT",
    **dict.fromkeys(("log_type", "site", "server_computer", "client_ip"), "TEXT"),
    "client_port": "INTEGER",
    "server_ip": "TEXT",
    "server_port": "INTEGER",
    **dict.fromkeys(("host_header", "method", "uri_stem", "uri_query"), "TEXT"),
    **dict.fromkeys(("status", "substatus", "win32_status", "bytes_sent", "bytes_received", "time_taken"), "INTEGER"),
    **dict.fromkeys(("user", "user_agent", "referer", "error_reason"), "TEXT"),
    "source_line": "INTEGER",
    "source_file": "TEXT",
    "row_index": "INTEGER",
    "details": "TEXT",
}


#: ``shellbag_access``: one ``BagMRU`` value is a parent, and its times are one child each: the key's last write, the subkey's
#: last write and the created, modified and accessed times the item recorded for its folder (docs/design/10-normalized-schema.md
#: 10.5, ADR-0082). The parent keeps none of them.
_SHELLBAG_TABLE_SPEC = ChildTableSpec(
    parent_table="shellbag_items",
    link_column="shellbag_item_id",
    parent_columns=MappingProxyType(
        {
            "_partition": NULLABLE_JSON_OBJECT,
            "source_file": TEXT,
            "key_path": TEXT,
            "value_name": TEXT,
            "mru_position": NULLABLE_INTEGER,
            "node_slot": NULLABLE_INTEGER,
            "path": TEXT,
            "name": TEXT,
            "item_type": TEXT,
            "guid_name": NULLABLE_TEXT,
            "guid_name_source": NULLABLE_TEXT,
            "named_path": TEXT,
            "class_type": NULLABLE_INTEGER,
            "short_name": NULLABLE_TEXT,
            "long_name": NULLABLE_TEXT,
            "file_size": NULLABLE_INTEGER,
            "file_attributes": NULLABLE_TEXT,
            "mft_entry": NULLABLE_INTEGER,
            "mft_sequence": NULLABLE_INTEGER,
            "details": JSON_OBJECT,
        },
    ),
    events=TIME_EVENTS,
    unique_indexes=(UniqueIndex(name="ux_shellbag_items", columns=("_host_id", "_artifact_id", "_source", "source_file", "key_path", "value_name")),),
    order_by=("p._source", "p.source_file", "p.key_path", "p.value_name", "r.timestamp_unix_ms", "r.time_kind"),
    record_columns=TIME_KIND,
)


#: ``registry_entries``: the row RECmd wrote is the parent, and its times are one child each: the key's ``LastWriteTimestamp`` and the times of a
#: ``(plugin)`` row's plugin file that ``atoami/runners/registry/plugin_times.py`` declares (docs/design/10-normalized-schema.md 10.3,
#: ADR-0187). A row is told by its hive, the batch whose output it was read from and its place among that hive's rows of that output: the content
#: columns are attributes, and ``value_name`` may be null (ADR-0138). ``sub_category`` (RECmd's Description) identifies the matched batch map entry:
#: DFIRBatch.reb holds several maps that match the same registry value and RECmd emits one row per map hit.
_REGISTRY_TABLE_SPEC = ChildTableSpec(
    parent_table="registry_items",
    link_column="registry_item_id",
    parent_columns=MappingProxyType(
        {
            "_partition": NULLABLE_JSON_OBJECT,
            "hive_path": TEXT,
            "batch": NULLABLE_TEXT,
            "row_index": INTEGER,
            "hive_type": TEXT,
            "category": TEXT,
            "sub_category": TEXT,
            "key_path": TEXT,
            "value_name": NULLABLE_TEXT,
            "value_type": NULLABLE_TEXT,
            "is_deleted": NULLABLE_INTEGER,
            "comment": NULLABLE_TEXT,
            # The declared field of the plugin's output that names what the row is about (ADR-0250); null for any other row.
            "main_name": NULLABLE_TEXT,
            "details": JSON_OBJECT,
        },
    ),
    events=TIME_EVENTS,
    unique_indexes=(UniqueIndex(name="ux_registry_items", columns=("_host_id", "_artifact_id", "_source", "hive_path", "batch", "row_index")),),
    order_by=("p._source", "p.hive_path", "p.batch", "p.row_index", "r.timestamp_unix_ms", "r.time_kind"),
    record_columns=TIME_KIND,
)


_HAND_DECLARED = (
    CapabilitySpec(
        name="event_timeline",
        flat=FlatSchema(
            columns={
                "_partition": "TEXT",
                "timestamp": "TEXT",
                "timestamp_unix_ms": "INTEGER",
                "level": "TEXT",
                "channel": "TEXT",
                "event_id": "INTEGER",
                "record_id": "INTEGER",
                "source_file": "TEXT",
                "rule_title": "TEXT",
                "rule_id": "TEXT",
                "computer": "TEXT",
                "process_id": "INTEGER",
                # Normalized dimensions; not part of the UNIQUE key because most
                # events leave them null (docs/design/10-normalized-schema.md).
                "subject_user": "TEXT",
                "target_user": "TEXT",
                "src_ip": "TEXT",
                "src_host": "TEXT",
                "dst_ip": "TEXT",
                "dst_host": "TEXT",
                "target_resource": "TEXT",
                "details": "TEXT",
            },
            # Identity is "which EVTX record, observed under which rule": (channel, record_id)
            # locates the record and rule_title separates Hayabusa's one-row-per-matched-rule
            # output.  timestamp/event_id/computer are attributes, not identifiers — Windows
            # writes several records in the same 100ns tick (docs/design/10-normalized-schema.md).
            # The record is told by its file and number, and a rule by its ID: two files of one channel (an archive made
            # when the log was cleared) can share record numbers, and two rules can share a title (ADR-0137).
            unique_key=(
                "_host_id",
                "_artifact_id",
                "_source",
                "source_file",
                "record_id",
                "rule_id",
            ),
            json_columns=frozenset({"_partition", "details"}),
        ),
        timestamp_text_columns=frozenset({"timestamp"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=(
            "timestamp",
            "level",
            "channel",
            "event_id",
            "computer",
            "rule_title",
            "subject_user",
            "target_user",
            "src_ip",
            "src_host",
            "dst_ip",
            "dst_host",
            "target_resource",
        ),
        summarizable_fields=(
            "level",
            "channel",
            "event_id",
            "computer",
            "rule_title",
            "subject_user",
            "target_user",
            "src_ip",
            "src_host",
            "dst_ip",
            "dst_host",
            "target_resource",
        ),
    ),
    CapabilitySpec(
        name="registry_entries",
        child=_REGISTRY_TABLE_SPEC,
        timestamp_text_columns=frozenset({"timestamp"}),
        boolean_columns=frozenset({"is_deleted"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=("timestamp", "time_kind", "category", "sub_category", "hive_type", "key_path", "value_name"),
        summarizable_fields=(
            "time_kind",
            "category",
            "sub_category",
            "hive_type",
            "hive_path",
            "key_path",
            "value_name",
            "value_type",
            "is_deleted",
            "batch",
            "main_name",
        ),
    ),
    CapabilitySpec(
        name="mft_entries",
        flat=FlatSchema(
            # Entity-oriented: one row per (MFT entry x file name x data stream).  action
            # is always null; the four $SI timestamps are attributes of the entry, not
            # separate events (that view is file_timeline).
            columns={
                "_partition": "TEXT",
                "mft_entry": "INTEGER",
                "sequence": "INTEGER",
                "parent_mft_entry": "INTEGER",
                "parent_sequence": "INTEGER",
                "file_name": "TEXT",
                "path": "TEXT",
                "path_source": "TEXT",
                "unresolved_path": "TEXT",
                "extension": "TEXT",
                "size": "INTEGER",
                "is_dir": "INTEGER",
                "is_deleted": "INTEGER",
                "is_ads": "INTEGER",
                "has_ads": "INTEGER",
                "created": "TEXT",
                "modified": "TEXT",
                "accessed": "TEXT",
                "mft_modified": "TEXT",
                "fn_created": "TEXT",
                "fn_modified": "TEXT",
                "fn_accessed": "TEXT",
                "fn_mft_modified": "TEXT",
                "timestomped": "INTEGER",
                "usec_zeros": "INTEGER",
                "copied": "INTEGER",
                "security_id": "INTEGER",
                "usn": "INTEGER",
                "logfile_sequence_number": "INTEGER",
                "reference_count": "INTEGER",
                "name_type": "INTEGER",
                "fn_attribute_id": "INTEGER",
                "other_attribute_id": "INTEGER",
                "si_flags": "INTEGER",
                "reparse_target": "TEXT",
                "object_id": "TEXT",
                "zone_id_contents": "TEXT",
                "resident_data_decoded": "TEXT",
                "source_file": "TEXT",
                "details": "TEXT",
            },
            # MFTECmd emits one row per (MFT entry x $FILE_NAME attribute x data stream).
            # Keying on (mft_entry, sequence) alone collapses hard links and ADS rows --
            # measured at 69,525 lost rows out of 788,693 on a real $MFT.  file_name is
            # the identity of the hard link here, not an attribute value
            # (docs/design/10-normalized-schema.md).
            unique_key=(
                "_host_id",
                "_artifact_id",
                "_source",
                "mft_entry",
                "sequence",
                "parent_mft_entry",
                "file_name",
                "other_attribute_id",
            ),
            json_columns=frozenset({"_partition", "details"}),
        ),
        timestamp_text_columns=frozenset(
            {
                "created",
                "modified",
                "accessed",
                "mft_modified",
                "fn_created",
                "fn_modified",
                "fn_accessed",
                "fn_mft_modified",
            },
        ),
        boolean_columns=frozenset({"is_dir", "is_deleted", "is_ads", "has_ads", "timestomped", "usec_zeros", "copied"}),
        time_alternative="file_timeline",
        default_fields=(
            "mft_entry",
            "sequence",
            "path",
            "path_source",
            "file_name",
            "extension",
            "size",
            "is_dir",
            "is_deleted",
            "created",
            "modified",
            "accessed",
            "mft_modified",
        ),
        summarizable_fields=(
            "extension",
            "path_source",
            "is_dir",
            "is_deleted",
            "is_ads",
            "has_ads",
            "timestomped",
            "security_id",
            "name_type",
        ),
    ),
    CapabilitySpec(
        name="file_timeline",
        flat=FlatSchema(
            columns={
                "_partition": "TEXT",
                "timestamp": "TEXT",
                "timestamp_unix_ms": "INTEGER",
                "time_kind": "TEXT",
                "path": "TEXT",
                "path_source": "TEXT",
                "unresolved_path": "TEXT",
                "size": "INTEGER",
                "is_dir": "INTEGER",
                "inode": "TEXT",
                "source_file": "TEXT",
                "row_index": "INTEGER",
            },
            # A row is told by the source row a time was taken from and which of its times it is; the time, the path (nullable) and
            # the inode are attributes of that row (ADR-0139).
            unique_key=(
                "_host_id",
                "_artifact_id",
                "_source",
                "source_file",
                "row_index",
                "time_kind",
            ),
            json_columns=frozenset({"_partition"}),
        ),
        timestamp_text_columns=frozenset({"timestamp"}),
        boolean_columns=frozenset({"is_dir"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=("timestamp", "time_kind", "action", "path", "path_source", "size", "is_dir"),
        summarizable_fields=("time_kind", "action", "path_source", "is_dir"),
    ),
    CapabilitySpec(
        name="usn_journal",
        flat=FlatSchema(
            columns={
                "_partition": "TEXT",
                "timestamp": "TEXT",
                "timestamp_unix_ms": "INTEGER",
                "usn": "INTEGER",
                "name": "TEXT",
                "extension": "TEXT",
                "path": "TEXT",
                "path_source": "TEXT",
                "unresolved_path": "TEXT",
                "mft_entry": "INTEGER",
                "sequence": "INTEGER",
                "parent_mft_entry": "INTEGER",
                "parent_sequence": "INTEGER",
                "update_reasons": "TEXT",
                "file_attributes": "TEXT",
                "is_dir": "INTEGER",
                "security_id": "INTEGER",
                "details": "TEXT",
            },
            # The USN is the record's offset inside one $J, so it is unique per journal.
            unique_key=("_host_id", "_artifact_id", "_source", "usn"),
            json_columns=frozenset({"_partition", "details"}),
        ),
        timestamp_text_columns=frozenset({"timestamp"}),
        boolean_columns=frozenset({"is_dir"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=("timestamp", "action", "name", "path", "path_source", "update_reasons", "is_dir"),
        summarizable_fields=("action", "extension", "path_source", "update_reasons", "file_attributes", "is_dir"),
    ),
    CapabilitySpec(
        name="logfile_transactions",
        flat=FlatSchema(
            columns={
                "_partition": "TEXT",
                "timestamp": "TEXT",
                "timestamp_unix_ms": "INTEGER",
                "timestamp_max": "TEXT",
                "timestamp_source": "TEXT",
                "lsn": "INTEGER",
                "lsn_first": "INTEGER",
                "lsn_last": "INTEGER",
                "transaction_id": "INTEGER",
                "event": "TEXT",
                "anomaly": "TEXT",
                "file_name": "TEXT",
                "old_file_name": "TEXT",
                "path": "TEXT",
                "path_source": "TEXT",
                "old_path": "TEXT",
                "is_dir": "INTEGER",
                "mft_entry": "INTEGER",
                "mft_entry_source": "TEXT",
                "sequence": "INTEGER",
                "sequence_source": "TEXT",
                "parent_mft_entry": "INTEGER",
                "parent_sequence": "INTEGER",
                "attr_created": "TEXT",
                "attr_modified": "TEXT",
                "attr_mft_modified": "TEXT",
                "attr_accessed": "TEXT",
                "security_id": "INTEGER",
                "old_security_id": "INTEGER",
                "stream_name": "TEXT",
                "reparse_tag": "TEXT",
                "size": "INTEGER",
                "old_size": "INTEGER",
                "details": "TEXT",
            },
            # One log record can imply two events (a $STANDARD_INFORMATION write that changes the times and the
            # attributes), so the LSN alone does not identify a row (docs/design/10-normalized-schema.md 10.6).
            unique_key=("_host_id", "_artifact_id", "_source", "lsn", "event"),
            json_columns=frozenset({"_partition", "details"}),
        ),
        timestamp_text_columns=frozenset(
            {"timestamp", "timestamp_max", "attr_created", "attr_modified", "attr_mft_modified", "attr_accessed"},
        ),
        boolean_columns=frozenset({"is_dir"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=("timestamp", "timestamp_source", "action", "event", "anomaly", "lsn", "file_name", "path", "mft_entry", "sequence"),
        summarizable_fields=(
            "action",
            "event",
            "anomaly",
            "timestamp_source",
            "path_source",
            "mft_entry_source",
            "sequence_source",
            "is_dir",
            "stream_name",
            "reparse_tag",
        ),
    ),
    CapabilitySpec(
        name="logfile_records",
        flat=FlatSchema(
            # Entity-oriented: one row per $LogFile log record. The log records carry no time, so
            # there is no time axis and action is always null (docs/design/10-normalized-schema.md 10.6).
            columns={
                "_partition": "TEXT",
                "lsn": "INTEGER",
                "previous_lsn": "INTEGER",
                "undo_next_lsn": "INTEGER",
                "transaction_id": "INTEGER",
                "record_type": "TEXT",
                "redo_operation": "TEXT",
                "undo_operation": "TEXT",
                "redo_length": "INTEGER",
                "undo_length": "INTEGER",
                "target_attribute": "INTEGER",
                "target_vcn": "INTEGER",
                "cluster_block_offset": "INTEGER",
                "record_offset": "INTEGER",
                "attribute_offset": "INTEGER",
                "attribute_type": "TEXT",
                "attribute_name": "TEXT",
                "mft_entry": "INTEGER",
                "mft_entry_source": "TEXT",
                "sequence": "INTEGER",
                "sequence_source": "TEXT",
                "file_name": "TEXT",
                "parent_mft_entry": "INTEGER",
                "parent_sequence": "INTEGER",
                "file_offset": "INTEGER",
                "details": "TEXT",
            },
            # One row per log record, and an LSN names exactly one position in one lap of the log.
            unique_key=("_host_id", "_artifact_id", "_source", "lsn"),
            json_columns=frozenset({"_partition", "details"}),
        ),
        time_alternative="logfile_transactions",
        default_fields=(
            "lsn",
            "transaction_id",
            "redo_operation",
            "undo_operation",
            "attribute_type",
            "attribute_name",
            "mft_entry",
            "sequence",
            "file_name",
        ),
        summarizable_fields=(
            "record_type",
            "redo_operation",
            "undo_operation",
            "attribute_type",
            "attribute_name",
            "mft_entry_source",
            "sequence_source",
        ),
    ),
    CapabilitySpec(
        name="ntfs_security_descriptors",
        flat=FlatSchema(
            # Reference table: security descriptors keyed by SecurityId, no time axis.
            columns={
                "_partition": "TEXT",
                "security_id": "INTEGER",
                "owner_sid": "TEXT",
                "group_sid": "TEXT",
                "control_flags": "TEXT",
                "dacl_ace_count": "INTEGER",
                "dacl_ace_types": "TEXT",
                "sacl_ace_count": "INTEGER",
                "sacl_ace_types": "TEXT",
                "details": "TEXT",
            },
            unique_key=("_host_id", "_artifact_id", "_source", "security_id"),
            json_columns=frozenset({"_partition", "details"}),
        ),
        default_fields=("security_id", "owner_sid", "group_sid", "dacl_ace_count", "dacl_ace_types"),
        summarizable_fields=("owner_sid", "group_sid", "control_flags", "dacl_ace_types", "sacl_ace_types"),
        evidence_derived=False,
    ),
    CapabilitySpec(
        name="ntfs_security_aces",
        flat=FlatSchema(
            # Reference table: one row per ACE of a security descriptor, no time axis (ADR-0061).
            columns={
                "_partition": "TEXT",
                "security_id": "INTEGER",
                "acl": "TEXT",
                "ace_index": "INTEGER",
                "ace_type": "TEXT",
                "ace_flags": "TEXT",
                "access_mask": "INTEGER",
                "access_rights": "TEXT",
                "sid": "TEXT",
                "details": "TEXT",
            },
            unique_key=("_host_id", "_artifact_id", "_source", "security_id", "acl", "ace_index"),
            json_columns=frozenset({"_partition", "details"}),
        ),
        default_fields=("security_id", "acl", "ace_index", "ace_type", "ace_flags", "access_rights", "sid"),
        summarizable_fields=("acl", "ace_type", "ace_flags", "access_rights", "sid"),
        evidence_derived=False,
    ),
    CapabilitySpec(
        name="event_log_coverage",
        flat=FlatSchema(
            # One row per .evtx file: what was read of it, and comparisons of its record numbers and times (ADR-0284).
            columns={
                "_partition": "TEXT",
                "source_file": "TEXT",
                "channel": "TEXT",
                "channel_from": "TEXT",
                "channel_count": "INTEGER",
                "status": "TEXT",
                "file_size": "INTEGER",
                "header_dirty": "INTEGER",
                "header_full": "INTEGER",
                "record_count": "INTEGER",
                "computer_count": "INTEGER",
                "computers": "TEXT",
                "time_min": "TEXT",
                "time_min_unix_ms": "INTEGER",
                "time_max": "TEXT",
                "time_max_unix_ms": "INTEGER",
                "time_unknown_count": "INTEGER",
                "interval_median_ms": "INTEGER",
                "interval_p95_ms": "INTEGER",
                "interval_p99_ms": "INTEGER",
                "longest_interval_ms": "INTEGER",
                "longest_interval_start": "TEXT",
                "longest_interval_end": "TEXT",
                "record_id_comparable": "INTEGER",
                "first_record_id": "INTEGER",
                "first_record_time": "TEXT",
                "last_record_id": "INTEGER",
                "last_record_time": "TEXT",
                "record_id_unknown_count": "INTEGER",
                "duplicate_record_id_count": "INTEGER",
                "missing_record_id_count": "INTEGER",
                "record_id_gap_count": "INTEGER",
                "cross_computer_gap_count": "INTEGER",
                "record_id_gaps": "TEXT",
                "time_reversal_over_1s_count": "INTEGER",
                "max_time_reversal_ms": "INTEGER",
                "time_reversals": "TEXT",
                "header_time_compared_count": "INTEGER",
                "header_time_gap_count": "INTEGER",
                "max_header_time_gap_ms": "INTEGER",
                "header_time_gaps": "TEXT",
                "chunk_count": "INTEGER",
                "damaged_chunk_count": "INTEGER",
                "zero_chunk_count": "INTEGER",
                "unreadable_record_count": "INTEGER",
            },
            unique_key=("_host_id", "_artifact_id", "_source", "source_file"),
            json_columns=frozenset({"_partition", "computers", "record_id_gaps", "time_reversals", "header_time_gaps"}),
        ),
        default_fields=(
            "channel",
            "channel_from",
            "status",
            "record_count",
            "zero_chunk_count",
            "time_unknown_count",
            "time_min",
            "time_max",
            "computer_count",
            "record_id_comparable",
            "first_record_id",
            "last_record_id",
            "missing_record_id_count",
            "cross_computer_gap_count",
            "time_reversal_over_1s_count",
            "header_time_gap_count",
            "longest_interval_ms",
            "longest_interval_start",
            "longest_interval_end",
            "source_file",
        ),
        summarizable_fields=("channel", "status"),
        timestamp_text_columns=frozenset(
            {"time_min", "time_max", "longest_interval_start", "longest_interval_end", "first_record_time", "last_record_time"},
        ),
        boolean_columns=frozenset({"header_dirty", "header_full", "record_id_comparable"}),
    ),
    CapabilitySpec(
        name="volume_info",
        flat=FlatSchema(
            # Reference table: one row describing the volume the artifact came from.
            columns={
                "_partition": "TEXT",
                "file_system": "TEXT",
                "bytes_per_sector": "INTEGER",
                "sectors_per_cluster": "INTEGER",
                "cluster_size": "INTEGER",
                "mft_entry_size": "INTEGER",
                "index_entry_size": "INTEGER",
                "total_sectors": "INTEGER",
                "mft_cluster": "INTEGER",
                "mft_mirror_cluster": "INTEGER",
                "volume_serial": "TEXT",
                "volume_serial_32": "TEXT",
                "details": "TEXT",
            },
            # One volume per artifact, so the scoping columns are the whole key.
            unique_key=("_host_id", "_artifact_id", "_source"),
            json_columns=frozenset({"_partition", "details"}),
        ),
        default_fields=("file_system", "cluster_size", "total_sectors", "volume_serial"),
        summarizable_fields=("file_system", "cluster_size"),
        evidence_derived=False,
    ),
    CapabilitySpec(
        name="wmi_subscriptions",
        flat=FlatSchema(
            # Entity-oriented: one row per WMI class instance.  action is always null --
            # a subscription is a state that persists, not a point-in-time event
            # (docs/design/10-normalized-schema.md 10.7).
            columns={
                "_partition": "TEXT",
                "timestamp": "TEXT",
                "timestamp_unix_ms": "INTEGER",
                "record_type": "TEXT",
                "namespace": "TEXT",
                "class_name": "TEXT",
                "instance_key": "TEXT",
                "key_status": "TEXT",
                "filter_name": "TEXT",
                "filter_query": "TEXT",
                "consumer_name": "TEXT",
                # Kept apart from script_text rather than merged into one payload
                # column: the two are different execution mechanisms, and filtering
                # on one of them being present is itself an investigative question.
                "command_line_template": "TEXT",
                "script_text": "TEXT",
                "creator_sid": "TEXT",
                "is_bound": "INTEGER",
                "details": "TEXT",
            },
            # instance_key rather than a name: __FilterToConsumerBinding has no Name
            # property, so a name-based key would put NULL in every binding row and
            # SQLite treats NULLs in a unique index as distinct -- the duplicate
            # assertion would stop working for exactly the rows that matter.  Every
            # CIM instance has an instance_key and it is never NULL: a class defining
            # no key properties gets "default", and an instance whose key could not be
            # decoded gets a provisional identity unique to its stored bytes rather
            # than a shared constant that would merge it with the next such instance
            # (docs/design/10-normalized-schema.md 10.7, docs/adr/0020-*).
            unique_key=(
                "_host_id",
                "_artifact_id",
                "_source",
                "namespace",
                "class_name",
                "instance_key",
            ),
            json_columns=frozenset({"_partition", "details"}),
        ),
        timestamp_text_columns=frozenset({"timestamp"}),
        boolean_columns=frozenset({"is_bound"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        # filter_query, command_line_template and script_text are large but stay in:
        # "which WQL fires and what does it run" is the only reason to read this
        # capability, and omitting them guarantees a second call.
        default_fields=(
            "timestamp",
            "record_type",
            "namespace",
            "class_name",
            "filter_name",
            "filter_query",
            "consumer_name",
            "command_line_template",
            "script_text",
            "is_bound",
        ),
        summarizable_fields=(
            "record_type",
            "namespace",
            "class_name",
            "consumer_name",
            "creator_sid",
            "is_bound",
            "key_status",
        ),
    ),
    CapabilitySpec(
        name="ccm_recently_used_apps",
        flat=FlatSchema(
            # Execution-oriented: one row per CCM_RecentlyUsedApps instance, action always
            # EXECUTE.  path is derived from folder_path and file_name so the row can be
            # joined to amcache_file_entries.full_path and prefetch_execution.detected_full_path;
            # GROUP BY works on stored values, so the join key has to exist as a column
            # (docs/design/10-normalized-schema.md 10.7).
            columns={
                "_partition": "TEXT",
                "timestamp": "TEXT",
                "timestamp_unix_ms": "INTEGER",
                "namespace": "TEXT",
                "instance_key": "TEXT",
                "key_status": "TEXT",
                "path": "TEXT",
                "folder_path": "TEXT",
                "file_name": "TEXT",
                "original_file_name": "TEXT",
                "last_user_name": "TEXT",
                "launch_count": "INTEGER",
                "size": "INTEGER",
                "file_version": "TEXT",
                "product_name": "TEXT",
                "product_version": "TEXT",
                "company_name": "TEXT",
                "file_description": "TEXT",
                "details": "TEXT",
            },
            # Same reasoning as above, minus class_name: this capability extracts one class,
            # so that column would contribute the same value to every key.
            unique_key=(
                "_host_id",
                "_artifact_id",
                "_source",
                "namespace",
                "instance_key",
            ),
            json_columns=frozenset({"_partition", "details"}),
        ),
        timestamp_text_columns=frozenset({"timestamp"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=(
            "timestamp",
            "path",
            "last_user_name",
            "launch_count",
            "original_file_name",
            "product_name",
            "company_name",
            "action",
        ),
        summarizable_fields=(
            "folder_path",
            "file_name",
            "original_file_name",
            "last_user_name",
            "product_name",
            "company_name",
            "file_description",
        ),
    ),
    CapabilitySpec(
        name="recentfilecache_entries",
        flat=FlatSchema(
            # One row per recorded path. The file records no time, so there is no time axis and action is null.
            columns={
                "_partition": "TEXT",
                "path": "TEXT",
                "entry_index": "INTEGER",
                "source_file": "TEXT",
                "details": "TEXT",
            },
            unique_key=(
                "_host_id",
                "_artifact_id",
                "_source",
                "source_file",
                "entry_index",
            ),
            json_columns=frozenset({"_partition", "details"}),
        ),
        default_fields=("path", "entry_index", "source_file"),
        summarizable_fields=("source_file", "path"),
    ),
    CapabilitySpec(
        name="bits_jobs",
        child=BITS_JOBS_TABLE_SPEC,
        timestamp_text_columns=frozenset({"timestamp"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=(
            "timestamp",
            "time_kind",
            "job_name",
            "state",
            "owner_sid",
            "url",
            "local_path",
            "notify_program",
            "notify_arguments",
            "record_origin",
        ),
        summarizable_fields=("time_kind", "job_name", "job_type", "state", "owner_sid", "record_origin", "source_file"),
    ),
    CapabilitySpec(
        name="onedrive_items",
        child=ONEDRIVE_ITEMS_TABLE_SPEC,
        timestamp_text_columns=frozenset({"timestamp"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=(
            "timestamp",
            "time_kind",
            "item_type",
            "account",
            "path",
            "name",
            "size",
            "file_status",
            "last_known_pin_state",
            "source_file",
        ),
        summarizable_fields=("time_kind", "item_type", "account", "file_status", "last_known_pin_state", "source_file"),
    ),
    CapabilitySpec(
        name="onedrive_deletions",
        flat=FlatSchema(
            columns={
                "_partition": "TEXT",
                "account": "TEXT",
                "timestamp": "TEXT",
                "timestamp_unix_ms": "INTEGER",
                "deletion_table": "TEXT",
                "name": "TEXT",
                "path": "TEXT",
                "resource_id": "TEXT",
                "parent_resource_id": "TEXT",
                "volume_id": "INTEGER",
                "file_id": "TEXT",
                "process": "TEXT",
                "notification_time": "INTEGER",
                "row_index": "INTEGER",
                "source_file": "TEXT",
                "details": "TEXT",
            },
            unique_key=("_host_id", "_artifact_id", "_source", "source_file", "deletion_table", "row_index"),
            json_columns=frozenset({"_partition", "details"}),
        ),
        timestamp_text_columns=frozenset({"timestamp"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=("timestamp", "deletion_table", "name", "path", "process", "notification_time", "source_file"),
        summarizable_fields=("deletion_table", "account", "process", "source_file"),
    ),
    CapabilitySpec(
        name="onedrive_logs",
        flat=FlatSchema(
            columns={
                "_partition": "TEXT",
                "account": "TEXT",
                "timestamp": "TEXT",
                "timestamp_unix_ms": "INTEGER",
                "log_type": "TEXT",
                "record_index": "INTEGER",
                "code_file": "TEXT",
                "function": "TEXT",
                "params": "TEXT",
                "params_raw": "TEXT",
                "key_state": "TEXT",
                "onedrive_version": "TEXT",
                "windows_version": "TEXT",
                "source_file": "TEXT",
                "details": "TEXT",
            },
            unique_key=("_host_id", "_artifact_id", "_source", "source_file", "record_index"),
            # params and params_raw hold a JSON array as text: they are what a log row says, so they are in the default fields.
            json_columns=frozenset({"_partition", "details"}),
        ),
        timestamp_text_columns=frozenset({"timestamp"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=("timestamp", "code_file", "function", "params", "account", "source_file"),
        summarizable_fields=("code_file", "function", "log_type", "account", "key_state", "source_file"),
    ),
    CapabilitySpec(
        name="outlook_items",
        child=_OUTLOOK_TABLE_SPEC,
        timestamp_text_columns=frozenset({"timestamp"}),
        boolean_columns=frozenset({"hidden"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=(
            "timestamp",
            "time_kind",
            "item_type",
            "folder_path",
            "sender_address",
            "to",
            "subject",
            "attachment_count",
            "source_file",
            "item_id",
        ),
        summarizable_fields=("item_type", "message_class", "folder_path", "sender_address", "source_file"),
    ),
    CapabilitySpec(
        name="outlook_attachments",
        flat=FlatSchema(
            columns={
                "_partition": "TEXT",
                "source_file": "TEXT",
                "item_id": "TEXT",
                "attachment_index": "INTEGER",
                "method": "TEXT",
                "filename": "TEXT",
                "extension": "TEXT",
                "mime_type": "TEXT",
                "content_id": "TEXT",
                "inline": "INTEGER",
                "hidden": "INTEGER",
                "size": "INTEGER",
                "data_size": "INTEGER",
                "sha256": "TEXT",
                "pathname": "TEXT",
                "embedded_subject": "TEXT",
                "problems": "TEXT",
                "row_index": "INTEGER",
                "details": "TEXT",
            },
            unique_key=("_host_id", "_artifact_id", "_source", "source_file", "row_index"),
            json_columns=frozenset({"_partition", "problems", "details"}),
        ),
        boolean_columns=frozenset({"inline", "hidden"}),
        default_fields=("filename", "size", "sha256", "method", "source_file", "item_id", "attachment_index"),
        summarizable_fields=("extension", "mime_type", "sha256", "filename", "source_file"),
    ),
    CapabilitySpec(
        name="pca_entries",
        flat=FlatSchema(
            columns={
                "_partition": "TEXT",
                "timestamp": "TEXT",
                "timestamp_unix_ms": "INTEGER",
                "log": "TEXT",
                "event_type": "TEXT",
                "record_type": "TEXT",
                "path": "TEXT",
                "path_user": "TEXT",
                "description": "TEXT",
                "vendor": "TEXT",
                "version": "TEXT",
                "program_id": "TEXT",
                "exit_code": "TEXT",
                "message": "TEXT",
                "time": "TEXT",
                "time_zone": "TEXT",
                "line": "INTEGER",
                "problems": "TEXT",
                "source_file": "TEXT",
                "row_index": "INTEGER",
                "details": "TEXT",
            },
            unique_key=("_host_id", "_artifact_id", "_source", "source_file", "row_index"),
            json_columns=frozenset({"_partition", "problems", "details"}),
        ),
        timestamp_text_columns=frozenset({"timestamp", "time"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=("timestamp", "event_type", "path", "exit_code", "message", "source_file", "line"),
        summarizable_fields=("event_type", "log", "path", "path_user", "exit_code", "source_file"),
    ),
    # The current notifications and those the write-ahead log removes are rows of one shape (10.20).
    *(
        CapabilitySpec(
            name=name,
            flat=FlatSchema(
                columns={
                    "_partition": "TEXT",
                    "user": "TEXT",
                    "timestamp": "TEXT",
                    "timestamp_unix_ms": "INTEGER",
                    "notification_order": "INTEGER",
                    "notification_id": "INTEGER",
                    "app_id": "TEXT",
                    "handler_type": "TEXT",
                    "handler_created_time": "TEXT",
                    "handler_modified_time": "TEXT",
                    "notification_type": "TEXT",
                    "payload_type": "TEXT",
                    "tag": "TEXT",
                    "group_name": "TEXT",
                    "texts": "TEXT",
                    "payload": "TEXT",
                    "payload_size": "INTEGER",
                    "expires_on_reboot": "INTEGER",
                    "expiry_time": "TEXT",
                    "boot_time": "TEXT",
                    "source_file": "TEXT",
                    "details": "TEXT",
                },
                unique_key=("_host_id", "_artifact_id", "_source", "source_file", "notification_order"),
                # texts holds a JSON array as text: it is what a notification says, so it is in the default fields.
                json_columns=frozenset({"_partition", "details"}),
            ),
            timestamp_text_columns=frozenset({"timestamp", "expiry_time", "boot_time"}),
            time_field=("timestamp", "timestamp_unix_ms"),
            default_fields=("timestamp", "user", "app_id", "notification_type", "texts", "source_file"),
            summarizable_fields=("user", "app_id", "notification_type", "handler_type", "source_file"),
        )
        for name in ("windows_notifications", "windows_notifications_removed")
    ),
    CapabilitySpec(
        name="office_vba_modules",
        flat=FlatSchema(
            # One row per module. The file records no time for its macros, so there is no time axis and action is null.
            columns={
                "_partition": "TEXT",
                "source_file": "TEXT",
                "container_member": "TEXT",
                "project_root": "TEXT",
                "module_stream": "TEXT",
                "module_name": "TEXT",
                "module_type": "TEXT",
                "code": "TEXT",
                "code_chars": "INTEGER",
                "row_index": "INTEGER",
            },
            unique_key=("_host_id", "_artifact_id", "_source", "source_file", "row_index"),
            json_columns=frozenset({"_partition"}),
        ),
        default_fields=("source_file", "container_member", "module_name", "module_type", "code_chars", "code"),
        summarizable_fields=("source_file", "module_name", "module_type"),
    ),
    CapabilitySpec(
        name="recycle_bin_entries",
        flat=FlatSchema(
            # One row per deletion, action DELETE at the time the item was moved to the Recycle Bin.
            columns={
                "_partition": "TEXT",
                "timestamp": "TEXT",
                "timestamp_unix_ms": "INTEGER",
                "original_path": "TEXT",
                "size": "INTEGER",
                "format": "TEXT",
                "sid": "TEXT",
                "content_name": "TEXT",
                "record_index": "INTEGER",
                "drive_number": "INTEGER",
                "record_offset": "INTEGER",
                "source_file": "TEXT",
                "details": "TEXT",
            },
            # A $I file holds one record at offset 0; an INFO2 file holds many, told apart by their offset.
            unique_key=(
                "_host_id",
                "_artifact_id",
                "_source",
                "source_file",
                "record_offset",
            ),
            json_columns=frozenset({"_partition", "details"}),
        ),
        timestamp_text_columns=frozenset({"timestamp"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=("timestamp", "action", "original_path", "size", "format", "sid", "content_name", "source_file"),
        summarizable_fields=("source_file", "sid", "format"),
    ),
    CapabilitySpec(
        name="scheduled_tasks",
        child=_SCHEDULED_TASKS_TABLE_SPEC,
        timestamp_text_columns=frozenset({"timestamp"}),
        boolean_columns=frozenset({"enabled", "hidden", "path_matches_uri"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=(
            "timestamp",
            "time_kind",
            "task_name",
            "enabled",
            "action_type",
            "command",
            "args",
            "com_class_id",
            "user",
            "registration_date",
            "registration_time_zone",
            "source_file",
        ),
        summarizable_fields=("action_type", "user", "logon_type", "run_level", "author", "task_name"),
    ),
    CapabilitySpec(
        name="defender_log_entries",
        flat=FlatSchema(
            columns={
                "_partition": "TEXT",
                "timestamp": "TEXT",
                "timestamp_unix_ms": "INTEGER",
                "time": "TEXT",
                "time_zone": "TEXT",
                "log": "TEXT",
                "entry_type": "TEXT",
                "threat_name": "TEXT",
                "process": "TEXT",
                "process_id": "INTEGER",
                "path": "TEXT",
                "command_line": "TEXT",
                "sha1": "TEXT",
                "sha256": "TEXT",
                "defender_action": "TEXT",
                "entry_details": "TEXT",
                "line": "INTEGER",
                "problems": "TEXT",
                "source_file": "TEXT",
                "row_index": "INTEGER",
                "details": "TEXT",
            },
            unique_key=("_host_id", "_artifact_id", "_source", "source_file", "row_index"),
            json_columns=frozenset({"_partition", "details", "entry_details", "problems"}),
        ),
        timestamp_text_columns=frozenset({"timestamp"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=("timestamp", "time", "time_zone", "entry_type", "threat_name", "process", "path", "source_file", "line"),
        summarizable_fields=("entry_type", "log", "threat_name", "process", "path", "source_file"),
    ),
    CapabilitySpec(
        name="powershell_history",
        flat=FlatSchema(
            columns={
                "_partition": "TEXT",
                "timestamp": "TEXT",
                "timestamp_unix_ms": "INTEGER",
                "line_number": "INTEGER",
                "entry_start_line": "INTEGER",
                "command": "TEXT",
                "shell_host": "TEXT",
                "user": "TEXT",
                "encoding": "TEXT",
                "problems": "TEXT",
                "source_file": "TEXT",
                "row_index": "INTEGER",
                "details": "TEXT",
            },
            unique_key=("_host_id", "_artifact_id", "_source", "source_file", "row_index"),
            json_columns=frozenset({"_partition", "details", "problems"}),
        ),
        timestamp_text_columns=frozenset({"timestamp"}),
        default_fields=("command", "user", "source_file", "line_number", "entry_start_line"),
        summarizable_fields=("user", "shell_host", "source_file", "command"),
    ),
    CapabilitySpec(
        name="rdp_cache_tiles",
        flat=FlatSchema(
            # One row per tile (10.17). A tile has no time; the sheet columns are null for a tile without an image.
            columns={
                "_partition": "TEXT",
                "timestamp": "TEXT",
                "timestamp_unix_ms": "INTEGER",
                "user": "TEXT",
                "tile_index": "INTEGER",
                "width": "INTEGER",
                "height": "INTEGER",
                "single_color": "INTEGER",
                "key": "TEXT",
                "format": "TEXT",
                "format_version": "INTEGER",
                "bits_per_pixel": "INTEGER",
                "compressed": "INTEGER",
                "flags": "INTEGER",
                "offset": "INTEGER",
                "sheet": "TEXT",
                "sheet_cell": "INTEGER",
                "sheet_rtl_sha256": "TEXT",
                "sheet_ltr_sha256": "TEXT",
                "problems": "TEXT",
                "source_file": "TEXT",
                "row_index": "INTEGER",
                "details": "TEXT",
            },
            unique_key=("_host_id", "_artifact_id", "_source", "source_file", "row_index"),
            json_columns=frozenset({"_partition", "details", "problems"}),
        ),
        timestamp_text_columns=frozenset({"timestamp"}),
        boolean_columns=frozenset({"single_color", "compressed"}),
        default_fields=("source_file", "tile_index", "sheet", "sheet_cell", "single_color"),
        summarizable_fields=("user", "source_file", "sheet", "single_color"),
    ),
    CapabilitySpec(
        name="remote_access_logs",
        child=_REMOTE_ACCESS_TABLE_SPEC,
        timestamp_text_columns=frozenset({"timestamp"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=("timestamp", "time_kind", "tool", "event_type", "direction", "remote_id", "remote_address", "file", "time", "source_file"),
        summarizable_fields=("tool", "event_type", "direction", "remote_id", "remote_name", "remote_address", "authentication", "source_file"),
    ),
    CapabilitySpec(
        name="rdp_cache_text",
        flat=FlatSchema(
            # One row per line OCR recognises on a sheet (10.19): an inferred lead, the image is the evidence.
            columns={
                "_partition": "TEXT",
                "timestamp": "TEXT",
                "timestamp_unix_ms": "INTEGER",
                "text": "TEXT",
                "text_compact": "TEXT",
                "confidence_mean": "REAL",
                "confidence_min": "REAL",
                "source_file": "TEXT",
                "sheet_index": "INTEGER",
                "order": "TEXT",
                "sheet_sha256": "TEXT",
                "left": "INTEGER",
                "top": "INTEGER",
                "width": "INTEGER",
                "height": "INTEGER",
                "engine_version": "TEXT",
                "language": "TEXT",
                "line_index": "INTEGER",
                "row_index": "INTEGER",
                "details": "TEXT",
            },
            unique_key=("_host_id", "_artifact_id", "_source", "source_file", "row_index"),
            json_columns=frozenset({"_partition", "details"}),
        ),
        timestamp_text_columns=frozenset({"timestamp"}),
        default_fields=("text", "confidence_mean", "source_file", "sheet_index", "order", "left", "top"),
        summarizable_fields=("source_file", "order", "language"),
    ),
    CapabilitySpec(
        name="search_index_items",
        child=_SEARCH_TABLE_SPEC,
        timestamp_text_columns=frozenset({"timestamp"}),
        boolean_columns=frozenset({"is_folder", "is_deleted"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=("timestamp", "time_kind", "item_path", "name", "item_type", "size", "file_owner", "title", "target_url", "source_file"),
        summarizable_fields=("item_type", "kind", "store", "file_owner", "comp_name", "source_file"),
    ),
    CapabilitySpec(
        name="activity_timeline",
        child=_TIMELINE_TABLE_SPEC,
        timestamp_text_columns=frozenset({"timestamp"}),
        boolean_columns=frozenset({"is_local_only"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=(
            "timestamp",
            "time_kind",
            "record_type",
            "status",
            "activity_type_name",
            "app_display_name",
            "display_text",
            "content_uri",
            "activity_id",
            "source_file",
        ),
        summarizable_fields=(
            "record_type",
            "status",
            "activity_id",
            "parent_activity_id",
            "activity_type_name",
            "app",
            "platform_device_id",
            "source_file",
        ),
    ),
    CapabilitySpec(
        name="cryptnet_url_cache",
        child=_URL_CACHE_TABLE_SPEC,
        timestamp_text_columns=frozenset({"timestamp"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=("timestamp", "time_kind", "url", "content_size", "sha256", "content_kind", "profile", "source_file"),
        summarizable_fields=("host", "profile", "object_type", "content_kind", "sha256", "source_file"),
    ),
    CapabilitySpec(
        name="web_access_logs",
        flat=FlatSchema(
            columns=_WEB_LOG_COLUMNS,
            unique_key=("_host_id", "_artifact_id", "_source", "source_file", "row_index"),
            json_columns=frozenset({"_partition", "details"}),
        ),
        timestamp_text_columns=frozenset({"timestamp"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=("timestamp", "log_type", "client_ip", "method", "host_header", "uri_stem", "uri_query", "status", "source_file"),
        summarizable_fields=("log_type", "client_ip", "method", "uri_stem", "status", "user_agent", "user", "source_file"),
    ),
    CapabilitySpec(
        name="binary_strings",
        flat=FlatSchema(
            # One row per scanned file: its path inside the artifact and the raw TSV that holds its strings. No time, no ``_partition`` (10.10).
            columns={
                "file": "TEXT",
                "raw_file": "TEXT",
                "raw_size": "INTEGER",
                "string_count": "INTEGER",
                "offset_space": "TEXT",
                "container": "TEXT",
                "owners_file": "TEXT",
                "owners_size": "INTEGER",
            },
            # One row per scanned file; its strings stay in the pstrings output (10.10).
            unique_key=(
                "_host_id",
                "_artifact_id",
                "_source",
                "file",
                "offset_space",
            ),
            json_columns=frozenset(),
        ),
        default_fields=("file", "string_count", "raw_size", "offset_space", "container"),
        summarizable_fields=("file",),
    ),
    CapabilitySpec(
        name="prefetch_execution",
        child=PREFETCH_TABLE_SPEC,
        timestamp_text_columns=frozenset({"timestamp"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=("timestamp", "time_kind", "executable_name", "detected_full_path", "run_count", "size"),
        summarizable_fields=("time_kind", "executable_name", "detected_full_path"),
    ),
    CapabilitySpec(
        name="lnk_access",
        child=LNK_TABLE_SPEC,
        timestamp_text_columns=frozenset({"timestamp"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=(
            "timestamp",
            "time_kind",
            "action",
            "local_path",
            "target_id_path",
            "relative_path",
            "environment_variables",
            "arguments",
            "working_directory",
            "anomalies",
            "machine_id",
            "source_file",
        ),
        summarizable_fields=(
            "time_kind",
            "local_path",
            "working_directory",
            "volume_serial",
            "volume_label",
            "machine_id",
            "mac_addr",
            "show_window",
        ),
    ),
    CapabilitySpec(
        name="jumplist_access",
        child=JUMPLIST_TABLE_SPEC,
        timestamp_text_columns=frozenset({"timestamp"}),
        boolean_columns=frozenset({"pin_status"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=(
            "timestamp",
            "time_kind",
            "action",
            "app_id",
            "app_id_description",
            "entry_type",
            "entry_name",
            "local_path",
            "target_id_path",
            "arguments",
            "source_file",
        ),
        summarizable_fields=(
            "time_kind",
            "app_id",
            "app_id_description",
            "entry_type",
            "pin_status",
            "machine_id",
            "mac_addr",
            "destlist_hostname",
            "destlist_mac_addr",
            "volume_serial",
            "volume_label",
        ),
    ),
    CapabilitySpec(
        name="shellbag_access",
        child=_SHELLBAG_TABLE_SPEC,
        timestamp_text_columns=frozenset({"timestamp"}),
        time_field=("timestamp", "timestamp_unix_ms"),
        default_fields=("timestamp", "time_kind", "named_path", "item_type", "mru_position", "source_file"),
        summarizable_fields=("source_file", "time_kind", "item_type", "name", "guid_name", "guid_name_source", "mru_position"),
    ),
)


def _declared() -> dict[str, CapabilitySpec]:
    specs: dict[str, CapabilitySpec] = {}
    for spec in (*memory_specs(), *srum_specs(), *browser_specs(), *mpfs_specs(), *ual_specs(), *amcache_specs(), *_HAND_DECLARED):
        if spec.name in specs:
            msg = f"capability {spec.name!r} is declared twice"
            raise ValueError(msg)
        specs[spec.name] = spec
    return specs


#: Capability name -> its declaration, for every capability.
CAPABILITY_SPECS: MappingProxyType[str, CapabilitySpec] = MappingProxyType(_declared())
