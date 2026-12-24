# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
# ruff: noqa: RUF001 -- the tool description and parameter texts are the catalog's own Japanese strings
"""``start_adhoc_derivation``: write files out of a registered artifact and register them as a ``derived_files``.

The tool accepts two kinds of job, chosen by the request's ``tool`` through its declaration in the catalog:

* a dump of a ``memory_dir`` with Volatility (:data:`DUMP_JOB`): accepted as ``start_adhoc_analysis`` accepts a job -- the same warm-up,
  deletion refusal, concurrency limit and worker start (:func:`atoami.mcp.adhoc_memory.accept_job`) -- over the table of
  dump plugins instead of the ad-hoc one, with a byte cap recorded in ``job.json`` (docs/mcp/06-evidence-access.md
  「Volatilityによるファイルのダンプ」, ADR-0092);
* ``carve.range`` (:data:`CARVE_JOB`): copies a byte range of one file of any artifact an analysis reads but a ``memory_dir`` (06章「対象」).
  It is accepted as a job that reads one file is -- the same deletion refusal and the limit of ``mcp.adhoc.files`` -- but runs no
  external tool, so it needs no tool path (docs/mcp/06-evidence-access.md「ファイルの範囲の切り出し」, ADR-0168).

What the worker does with either job, and the promotion of its output into the case, are in those chapters.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from atoami.config import DEFAULT_TOOLS_CONFIG_PATH, load_tool_path
from atoami.core.adhoc_jobs import DUMP_FILES_DIRNAME
from atoami.mcp import adhoc_cyberchef
from atoami.mcp.adhoc_catalog import DERIVATION, InputUnit, declaration, is_file_job, tool_names
from atoami.mcp.adhoc_memory import (
    BASIS_SCHEMA,
    FILE_JOB,
    FILE_PATH_FIELD_MESSAGE,
    HEX_INTEGER_NOTE,
    INPUT_REF_SHAPES,
    PLUGIN_JOB,
    TOOL_NAME,
    JobKind,
    JobLimits,
    StartMemoryPluginResult,
    _validated_file_request,
    accept_job,
    audit_start,
    derivable_file_target,
    file_stored_fields,
    prepare_file,
    resolved_details,
    with_hex_integers_read,
)
from atoami.mcp.errors import ToolFailure
from atoami.mcp.evidence_target import (
    EvidenceTarget,
    check_relative_path,
    resolve_inside,
    unreadable_as_failure,
)
from atoami.mcp.tools import AUDITED_READ_ANNOTATIONS, CASE_ID_PROPERTY, ToolSpec
from atoami.runners.files import carve, cyberchef, sevenzip, speakeasy
from atoami.runners.memory import memprocfs_regions
from atoami.runners.memory.adhoc import DUMP_PLUGINS, AdhocParamError, build_dump_command, validate_dump_args

if TYPE_CHECKING:
    from pathlib import Path

    from pydantic import BaseModel

    from atoami.mcp.access_log import AccessEntry
    from atoami.mcp.context import McpContext
    from atoami.runners.memory.inputs import MemoryInputs


def _refused(exc: AdhocParamError) -> ToolFailure:
    return ToolFailure(error_code="E_ADHOC_PARAM_INVALID", message=exc.reason, details={"field": exc.field})


def _validated_dump_request(arguments: dict[str, Any], context: McpContext) -> None:
    """Run the dump allowlist, the narrowing each plugin needs, and the cap, as the worker will not re-check them."""
    try:
        validate_dump_args(
            arguments.get("tool"),
            arguments.get("args"),
            max_bytes=arguments.get("max_bytes"),
            limit=context.mcp_config.mcp.adhoc.memory.dump_max_bytes,
        )
    except AdhocParamError as exc:
        raise _refused(exc) from exc


def _require_dump_launchable(context: McpContext, arguments: dict[str, Any], inputs: MemoryInputs, job: Path) -> None:
    """Refuse a request whose command line, built as the worker will build it, is too long to start (06章「対象とするプラグインと引数」)."""
    vol_path = load_tool_path(context.tools_config_path or DEFAULT_TOOLS_CONFIG_PATH, TOOL_NAME, missing_error="E_CONFIG_TOOL_VOLATILITY3_REQUIRED")
    try:
        build_dump_command(
            vol_path=vol_path,
            inputs=inputs,
            tool=arguments["tool"],
            args=arguments.get("args") or {},
            output_dir=job / DUMP_FILES_DIRNAME,
        )
    except AdhocParamError as exc:
        raise _refused(exc) from exc


def _stored_fields(arguments: dict[str, Any], context: McpContext) -> dict[str, Any]:
    """The bound the job keeps in ``job.json``: the request's ``max_bytes`` (never above the server's), else the server's."""
    requested = arguments.get("max_bytes")
    return {"max_bytes": context.mcp_config.mcp.adhoc.memory.dump_max_bytes if requested is None else int(requested)}


#: A dump job is accepted as an analysis of a ``memory_dir`` is -- the same warm-up, limit and worker -- over its own allowlist.
DUMP_JOB = replace(
    PLUGIN_JOB,
    operation=DERIVATION,
    validate=_validated_dump_request,
    validate_files=None,
    require_launchable=_require_dump_launchable,
    stored_fields=_stored_fields,
)


# --- carve.range (06章「ファイルの範囲の切り出し」, ADR-0168) --------------------------------------------------------------


def _validated_carve_request(arguments: dict[str, Any], context: McpContext) -> None:
    """Run the table of ``carve.range``, the ``max_bytes`` rules and the need for ``path``; the range is checked against the file in :func:`_prepare_carve`."""
    try:
        carve.validate_args(
            arguments.get("tool"), arguments.get("args"), max_bytes=arguments.get("max_bytes"), limit=context.mcp_config.mcp.adhoc.carve.max_bytes
        )
    except AdhocParamError as exc:
        raise _refused(exc) from exc
    if "input_ref" not in arguments and not isinstance(arguments.get("path"), str):
        raise ToolFailure(error_code="E_ADHOC_PARAM_INVALID", message=FILE_PATH_FIELD_MESSAGE, details={"field": "path"})


def _prepare_carve(context: McpContext, target: EvidenceTarget, arguments: dict[str, Any]) -> None:
    """Check the file as a file job does, then that the range lies inside it; a range past the end is refused, never cut (06章「引数」)."""
    prepare_file(context, target, arguments)
    offset, length = int(arguments["args"]["offset"]), int(arguments["args"]["length"])
    file = resolve_inside(target, check_relative_path(str(arguments["path"])))
    with unreadable_as_failure(target, fallback=file):
        size = file.stat().st_size
    if offset + length > size:
        raise ToolFailure(
            error_code="E_ADHOC_PARAM_INVALID",
            message=f"offset {offset} + length {length} is past the end of the file, which is {size} bytes; the range is not cut to fit",
            details={"field": "args", "file_size": size, **resolved_details(target)},
        )


def _carve_stored_fields(arguments: dict[str, Any], context: McpContext) -> dict[str, Any]:
    """The path and the byte bound ``job.json`` keeps: the request's ``max_bytes`` (never above the server's), else the server's."""
    requested = arguments.get("max_bytes")
    limit = context.mcp_config.mcp.adhoc.carve.max_bytes
    return {**file_stored_fields(arguments, context), "max_bytes": limit if requested is None else int(requested)}


def _carve_limits(context: McpContext, _arguments: dict[str, Any]) -> JobLimits:
    """A carve job is counted with the file jobs. It runs no tool and stores no rows; the worker is handed the bounds of the first file tool."""
    adhoc = context.mcp_config.mcp.adhoc
    return JobLimits(adhoc.files.max_concurrent, adhoc.yara.timeout_seconds, adhoc.yara.max_rows)


#: A carve job is accepted as a file job is -- the same deletion refusal, the same limit of ``mcp.adhoc.files`` -- without a tool path to resolve.
CARVE_JOB = JobKind(
    operation=DERIVATION,
    validate=_validated_carve_request,
    validate_files=None,
    require_launchable=lambda _context, _arguments, _prepared, _job: None,
    stored_fields=_carve_stored_fields,
    available=lambda context, _arguments: context.mcp_config.mcp.adhoc.carve.enabled,
    unavailable_message=lambda _arguments: f"{carve.TOOL} is not available on this server (mcp.adhoc.carve.enabled)",
    limits=_carve_limits,
    target=derivable_file_target,
    prepare=_prepare_carve,
    unit=InputUnit.FILE,
)


# --- speakeasy.emulate (06章「エミュレーション」の「派生で登録するもの」, ADR-0200) -----------------------------------------------------


def _validated_speakeasy_derivation(arguments: dict[str, Any], context: McpContext) -> None:
    """The file tool's allowlist and the rules of ``path``, and ``max_bytes``: an integer from 1 up to the server's one budget, never above it."""
    _validated_file_request(arguments, context)
    requested = arguments.get("max_bytes")
    limit = int(context.mcp_config.mcp.adhoc.speakeasy.max_output_bytes)
    if requested is None:
        return
    if isinstance(requested, bool) or not isinstance(requested, int) or requested < 1:
        msg = "max_bytes must be an integer of at least 1"
        raise ToolFailure(error_code="E_ADHOC_PARAM_INVALID", message=msg, details={"field": "max_bytes"})
    if requested > limit:
        msg = f"max_bytes must be at most {limit}, the most one speakeasy.emulate job may read"
        raise ToolFailure(error_code="E_ADHOC_PARAM_INVALID", message=msg, details={"field": "max_bytes", "limit": limit})


def _speakeasy_stored_fields(arguments: dict[str, Any], context: McpContext) -> dict[str, Any]:
    """What ``job.json`` keeps: the file tool's fields, the one budget (``max_bytes``) and the zip's limit on its items."""
    settings = context.mcp_config.mcp.adhoc.speakeasy
    requested = arguments.get("max_bytes")
    return {
        **file_stored_fields(arguments, context),
        "max_bytes": int(settings.max_output_bytes) if requested is None else int(requested),
        "max_output_files": int(settings.max_output_files),
    }


#: A ``speakeasy.emulate`` derivation is accepted as the analysis is -- one file of any artifact a derivation reads.
SPEAKEASY_DERIVATION_JOB = replace(
    FILE_JOB,
    operation=DERIVATION,
    validate=_validated_speakeasy_derivation,
    stored_fields=_speakeasy_stored_fields,
    target=derivable_file_target,
)


# --- sevenzip.extract (06章「7-Zip」, ADR-0224) -------------------------------------------------------------------------------------


def _validated_sevenzip_extract(arguments: dict[str, Any], context: McpContext) -> None:
    """The tool's arguments and ``path``, and ``max_bytes``: an integer from 1 up to the server's bound, never above it."""
    _validated_file_request(arguments, context)
    requested = arguments.get("max_bytes")
    limit = int(context.mcp_config.mcp.adhoc.sevenzip.max_output_bytes)
    if requested is None:
        return
    if isinstance(requested, bool) or not isinstance(requested, int) or requested < 1:
        msg = "max_bytes must be an integer of at least 1"
        raise ToolFailure(error_code="E_ADHOC_PARAM_INVALID", message=msg, details={"field": "max_bytes"})
    if requested > limit:
        msg = f"max_bytes must be at most {limit}, the most one sevenzip.extract job may write"
        raise ToolFailure(error_code="E_ADHOC_PARAM_INVALID", message=msg, details={"field": "max_bytes", "limit": limit})


def _sevenzip_stored_fields(arguments: dict[str, Any], context: McpContext) -> dict[str, Any]:
    """What ``job.json`` keeps: the file tool's fields and the two bounds of an extraction."""
    settings = context.mcp_config.mcp.adhoc.sevenzip
    requested = arguments.get("max_bytes")
    return {
        **file_stored_fields(arguments, context),
        "max_bytes": int(settings.max_output_bytes) if requested is None else int(requested),
        "max_output_files": int(settings.max_output_files),
    }


#: ``sevenzip.extract`` is accepted as a file derivation -- one file of any artifact a derivation reads.
SEVENZIP_EXTRACT_JOB = replace(
    FILE_JOB,
    operation=DERIVATION,
    validate=_validated_sevenzip_extract,
    stored_fields=_sevenzip_stored_fields,
    target=derivable_file_target,
)


def _is_carve(arguments: dict[str, Any]) -> bool:
    """Whether the request is for a tool that reads one file of an artifact, which its declaration in the catalog decides."""
    return is_file_job({"operation": DERIVATION, "tool": arguments.get("tool")})


def start_adhoc_derivation(context: McpContext, arguments: dict[str, Any]) -> StartMemoryPluginResult:
    """Accept a derivation job and start its worker; the dispatch records the call through :func:`audit_adhoc_derivation`."""
    tool = arguments.get("tool")
    declared = declaration(DERIVATION, tool) if _is_carve(arguments) or tool == memprocfs_regions.VAD_DUMP_TOOL else None
    with_hex_integers_read(declared.args if declared is not None else DUMP_PLUGINS.get(str(tool)), arguments)
    if tool == memprocfs_regions.VAD_DUMP_TOOL:
        from atoami.mcp.adhoc_memprocfs import VAD_DUMP_JOB  # noqa: PLC0415 -- that module builds on this one

        return accept_job(context, arguments, VAD_DUMP_JOB)
    if tool == cyberchef.TOOL:
        return accept_job(context, arguments, adhoc_cyberchef.DERIVATION_JOB)
    if tool == speakeasy.TOOL:
        return accept_job(context, arguments, SPEAKEASY_DERIVATION_JOB)
    if tool == sevenzip.EXTRACT_TOOL:
        return accept_job(context, arguments, SEVENZIP_EXTRACT_JOB)
    return accept_job(context, arguments, CARVE_JOB if _is_carve(arguments) else DUMP_JOB)


def audit_adhoc_derivation(context: McpContext, arguments: dict[str, Any], outcome: BaseModel | ToolFailure) -> AccessEntry:
    """The ``adhoc_query`` entry of one ``start_adhoc_derivation`` call: the plugin, its arguments and ``max_bytes`` (docs/design/03-data-model.md 3.7節)."""
    if arguments.get("tool") == cyberchef.TOOL:
        return adhoc_cyberchef.audit_cyberchef_start(context, arguments, outcome, derivation=True)
    if arguments.get("tool") == speakeasy.TOOL:
        return audit_start(context, arguments, outcome, table={}, extra_keys=("max_bytes",), tool_name=speakeasy.TOOLS_KEY, file_job=True)
    if arguments.get("tool") == sevenzip.EXTRACT_TOOL:
        return audit_start(context, arguments, outcome, table={}, extra_keys=("max_bytes",), tool_name=sevenzip.TOOLS_KEY, file_job=True)
    if arguments.get("tool") == memprocfs_regions.VAD_DUMP_TOOL:
        table = {memprocfs_regions.VAD_DUMP_TOOL: memprocfs_regions.VAD_DUMP_ARGS}
        return audit_start(context, arguments, outcome, table=table, extra_keys=("max_bytes",), tool_name=memprocfs_regions.TOOLS_KEY)
    if _is_carve(arguments):
        return audit_start(context, arguments, outcome, table=DUMP_PLUGINS, extra_keys=("max_bytes",), tool_name=carve.TOOLS_KEY, file_job=True)
    return audit_start(context, arguments, outcome, table=DUMP_PLUGINS, extra_keys=("max_bytes",))


def _dump_arguments_note() -> str:
    """The per-plugin input contract (06章「対象とするプラグインと引数」) the catalog asks for in ``args`` の description."""
    return (
        HEX_INTEGER_NOTE
        + "プラグインごとの args の形（*は必須、?は省略可）。表に無い引数・型の違い・範囲外・絞り込みの欠落は E_ADHOC_PARAM_INVALID:\n"
        "- windows.dumpfiles.DumpFiles: pid・virtaddr・physaddr・filter の少なくとも1つ。pid（integer、0〜4294967295）、"
        "virtaddr / physaddr（integer[]、1〜256件、0〜18446744073709551615）、filter（string、1024バイト以下、正規表現）、"
        "ignore_case（boolean、filter があるときだけ）。filter と pid は virtaddr / physaddr と併用できない。"
        "virtaddr は _FILE_OBJECT のカーネルの仮想アドレス、physaddr は物理アドレス。vol_windows_filescan の offset がどちらかはWindowsの版で決まり、Windows 10以降は virtaddr、それ以前（7〜8.1等）はおそらく physaddr。違う方に渡すと読めない。"
        "書き出せなかったアドレスについて、Volatility が出した診断の一部が get_operation_status の dump_failures.tool_messages に返る（20行まで、出力の順。アドレスとの対応付けはしない）。理由が見えなければ、そのアドレスだけに絞って依頼し直す。"
        "メモリにあるページだけが書かれ、欠けたページは0のままになるが、それは失敗として報告されない\n"
        '- windows.pedump.PEDump: base*（integer、0〜18446744073709551615）と、pid（integer[]、1〜256件。1つのプロセスでも配列で、例 `{"pid": [4]}`）か kernel_module（boolean、true のみ）のちょうど一方\n'
        "- windows.memmap.Memmap: pid*（integer、0〜4294967295）\n"
        "- windows.vadinfo.VadInfo: pid*（integer、0〜4294967295。配列でなく整数1つ）、address*（integer、0〜18446744073709551615）。address を含む領域を1つ書き出す（領域ごとに1回依頼する）\n"
        "- memprocfs.vad_dump: pid*（integer、0〜4294967295）、address*（integer、0〜18446744073709551615）。windows.vadinfo.VadInfo と同じ（pid は配列でなく整数1つ。memprocfs.pe_headers の pid の配列とは違う）。address を含む領域を1つ書き出す（領域ごとに1回依頼する）\n"
        "- sevenzip.extract（`path` で指すアーカイブを7-Zipで展開する）: password（string、1〜1024文字、改行とNULを含まない。記録には渡したことだけが残る）、name_encoding（string、UTF-8でない名前を読む文字コード。値は sevenzip.list と同じ）、paths（string[]、1〜100件、合計16 KiBまで。sevenzip.list の path と完全一致。区切りは /。省略時は全項目）。項目の数か合計の大きさが上限（max_bytes）を超えるジョブは何も登録せずに失敗する\n"
        "- speakeasy.emulate（`path` で指す1つのファイルをエミュレーターで動かし、標本が動的に作って実行したコードの領域と、書いたファイルを書き出す）: format（string、`pe` / `shellcode`。省略時 `pe`）、"
        "arch（string、`x86` / `x64`。`shellcode` では必須、`pe` では渡せない）、offset（integer、0以上でファイルの大きさ未満。`shellcode` で、シェルコードが始まる位置。省略時0）、"
        "entry_point（integer、0以上。`pe` で、エントリーポイントの代わりに実行を始めるRVA）。読んで展開する大きさの合計が max_bytes を超えるジョブは何も登録せずに失敗する\n"
        "- cyberchef.bake（CyberChefのレシピの出力のバイト列を書き出す）: recipe*（object[]、1〜32件。`{op, args}`。CyberChefの操作名と引数。`HTTP request`・`DNS over HTTPS`とNode APIに無い操作は使えない。選択肢から選ぶ引数は選択肢の文字列で渡す。`SHA2`の`Size`は、数の256でなく文字列の256）と、入力のどちらか一方: ファイルの範囲（offset（integer、0以上、省略時0）・length（integer、1以上、省略時はファイルの終わりまで）。`path` が要る）、または依頼に含めた値（input（string）・input_encoding（string、`utf8`（既定。文字列をそのまま渡すときはこれ）/ `hex` / `base64`）。`path` は渡さない）、または `input_ref`（offset・length は渡さない）。出力が max_bytes を超えるジョブは何も登録せずに失敗する\n"
        "- carve.range: offset*（integer、0以上）、length*（integer、1以上）。path のファイルの offset から length バイトを書き出す。offset + length がファイルの大きさを超える依頼と、length が max_bytes を超える依頼は E_ADHOC_PARAM_INVALID\n"
        "起動するコマンドライン全体が32,000 UTF-16コード単位（Windowsの引用規則で数える）を超える値の組み合わせは E_ADHOC_PARAM_INVALID"
    )


START_ADHOC_DERIVATION_TOOL = ToolSpec(
    name="start_adhoc_derivation",
    description=(
        "登録済みのアーティファクトからファイルを書き出し、派生アーティファクト（`derived_files`）として登録する。`tool` で入力が決まる。\n"
        "`cyberchef.bake` は、CyberChefのレシピ（`args.recipe`）の出力のバイト列を書き出す。出力が `Unzip`・`Untar` 等のファイルの並びなら、各ファイルを名前のパスのとおりに書き出す（時刻・属性は残らない）。入力は、`artifact_id`・`path` で指すファイルの範囲、`args.input` に渡した値、`input_ref`（`artifact_id`・`path`・`args.input`・`args.offset`・`args.length` は渡さない）のどれか1つ。\n"
        "`sevenzip.extract` は、アーカイブ（zip・7z・tar・gzip・RAR・CAB等）を7-Zipで展開する。時刻・属性は各ファイルの行（`list_evidence_files` の `dump`）に残る。`args.paths` に `sevenzip.list` の `path`（区切りは `/`）を指定すると、その項目だけを取り出す（ディレクトリの配下は含まない）。パスワードは `args.password`。名前が置換文字になる項目は `args.name_encoding` を付ける。読めない項目が1つでもあると何も登録しないので、`get_operation_status` の `dump_failures`（`unreadable`）を見て、`paths` で他の項目を選び直す。シンボリックリンク等は書き出さない。入れ子は1段ずつ展開し、分割したアーカイブは扱わない。\n"
        "`speakeasy.emulate` は、エミュレーターで動かした標本が動的に作って実行したコードの領域と、書いたファイルを書き出す（受信データはエミュレーターの擬似の応答なので書き出さず、それだけでできた領域も書き出さない）。入力は `start_adhoc_analysis` の `speakeasy.emulate` と同じ。\n"
        "解析済みのメモリイメージ（`memory_dir`）からは、ファイル・PE・メモリ領域・プロセスのメモリをVolatility 3で書き出す。\n"
        "`vadinfo` は `address` を含むメモリ領域を1つ、そのまま書き出す（ファイルと同じ配置で置かれた実行ファイルに使う）。領域のうちメモリに無いページは0で埋まる。何ページが無かったかは、完了後に `list_evidence_files` の `absent_pages` で読む（データがもともと無かったことは意味しない）。\n"
        "`memprocfs.vad_dump` は、`vadinfo` と同じく `address` を含むメモリ領域を1つ、同じ名前のファイルに書き出すが、MemProcFSで読む（圧縮されたページも展開する。解析済みでなくてよい）。メモリに無かったページ（`absent_pages`）は、書き出したのと同じ処理で数える。行は `protection`（MemProcFSの文字）と `vad_type` を持つ。\n"
        "`carve.range` は、`artifact_id` と `path` で指した1つのファイルから、`offset` から `length` バイトをそのまま切り出す。\n"
        "書き出した領域の途中に埋め込まれた実行ファイルを、1つのファイルとして読めるようにするときに使う（位置と長さは `pe_headers` の行から取る）。\n"
        "`carve.range` の入力は、ファイルを対象にする解析と同じく、抽出したファイルを含むファイルのアーティファクトである（`disk_image` と `memory_dir` を除く）。ファイルの代わりに `input_ref` で値を渡せる（`path` と `artifact_id` は渡さない）。"
        + INPUT_REF_SHAPES
        + "\n"
        "同じ対象を取り出し済みでないかは `list_adhoc_jobs` と `list_artifacts` で確かめられる。使えるツールは `list_adhoc_tools` で確かめる。\n"
        "調査で疑わしいと分かったものを取り出すときに使う。`tool` ごとに絞り込みの引数が必須で、全件の書き出しは受け付けない。\n"
        "処理は非同期で、本ツールは受理と同時に `operation_id` を返す。**完了確認は `get_operation_status` の `operation_ids` にこの `operation_id` を入れて行い、\n"
        "この操作の `operations[]` の要素が `completed` になったら、その要素の `derived_artifact_ids` の各要素を1つずつ `artifact_id` として `list_evidence_files` / `read_evidence_file` に渡す（空の配列なら書き出したファイルは無い）。**\n"
        "書き出した合計が `max_bytes` を超えたジョブは何も登録せずに失敗する。その場合は絞り込みを強めて呼び直すこと。\n"
        "メモリに無いページを含む対象は書き出せないことがある。1つも書き出せなければ `E_ADHOC_DUMP_NOTHING_WRITTEN` で失敗し、\n"
        "一部だけなら `W_ADHOC_DUMP_PARTIAL` を付けて完了する。どちらも `get_operation_status` のこの操作の要素の `dump_failures` に書けなかった対象と\n"
        "Volatilityのメッセージを返す。`pedump` で書けなかった実行ファイル・DLLは、`dumpfiles` の `pid` と `filter` で取れる場合がある。\n"
        "中断は `cancel_analysis` で行う。メモリイメージは `start_analysis` で解析済みでなければ受理しない。\n"
        "**登録したアーティファクトの削除は提供しない。** 必要な場合は調査者へ依頼すること。"
    ),
    properties={
        "case_id": CASE_ID_PROPERTY,
        "host_id": {"type": "string"},
        "artifact_id": {
            "type": "string",
            "description": "`input_ref`を渡すときは渡さず、それ以外は必須。Volatilityのツールは`memory_dir`。`carve.range`と`cyberchef.bake`のファイルの範囲は、入力のファイルを持つアーティファクト（抽出による派生アーティファクトを含む）。`cyberchef.bake`に`args.input`で値を渡すときは、値を得たアーティファクトのID（`query_records`・`query_by_intent`の行なら行の`_artifact_id`、`query_registry_adhoc`の値なら応答の`input.artifact_id`、`search_strings`の文字列なら一致した行の`artifact_id`。例: 4104のスクリプトブロックなら`evtx_dir-001`）。値の出所として記録し、登録する`derived_files`をそのホストに置く。値の検証には使わない",
        },
        "path": {
            "type": "string",
            "description": "`carve.range`・`sevenzip.extract`と、`cyberchef.bake`のファイルの範囲で必須（`input_ref`を渡すときは渡さない）。アーティファクト内の相対パス。Volatilityのツールと、`cyberchef.bake`に`args.input`で値を渡すときは渡さない",
        },
        "input_ref": {
            "type": "object",
            "description": "ファイルの代わりに渡すツールの結果の値の参照（`adhoc`・`record`・`registry`のどれか1つ。`docs/mcp/06-evidence-access.md`「入力の参照（`input_ref`）」）。`path`・`artifact_id`と同時には渡さない",
        },
        "tool": {
            "type": "string",
            "enum": tool_names(DERIVATION),
            "description": "列挙値（`docs/mcp/06-evidence-access.md`「対象とするプラグインと引数」）",
        },
        "args": {"type": "object", "description": _dump_arguments_note()},
        "basis": {
            **BASIS_SCHEMA,
            "description": '依頼の根拠にした行。要素は`{"operation_id": 解析ジョブの`operation_id`, "row": その結果の行の`_row`}`のオブジェクトで、0〜16件。例: `[{"operation_id": "e0ef998a60634261ab78978fa026d72a", "row": 6}]`。登録する定義の`derived_from.basis`に残る',
        },
        "max_bytes": {
            "type": "integer",
            "description": "書き出しの上限（バイト）。既定・上限は、Volatilityのツールでは`mcp.adhoc.memory.dump_max_bytes`、`carve.range`では`mcp.adhoc.carve.max_bytes`、`speakeasy.emulate`では`mcp.adhoc.speakeasy.max_output_bytes`、`sevenzip.extract`では`mcp.adhoc.sevenzip.max_output_bytes`",
        },
    },
    required=("case_id", "host_id", "tool", "args"),
    result_model=StartMemoryPluginResult,
    handler=start_adhoc_derivation,
    annotations=AUDITED_READ_ANNOTATIONS,
    audit=audit_adhoc_derivation,
)
