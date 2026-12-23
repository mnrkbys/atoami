# ADR-0092: Dump Files from Memory into Derived Artifacts, Registered Under a Short Manifest Lock

- Status: Accepted
- Date: 2026-10-26
- Scope: `docs/mcp/06-evidence-access.md`「Volatilityによるファイルのダンプ」, `docs/mcp/07-tool-catalog.md`, `docs/mcp/03-error-model.md`, `docs/mcp/05-open-issues.md`, `docs/design/03-data-model.md` 3.1・3.3, `docs/design/04-case-artifact-management.md` 4.8, `docs/design/05-configuration.md`, `docs/design/07-job-scheduler.md`「ケース定義の書き込みロック」「アドホックジョブ」, `docs/design/09-result-store.md`, `docs/design/11-entrypoints.md`, `docs/design/12-open-issues.md`, `docs/design/13-artifact-id-numbering.md`, `docs/design/14-quality-and-ops.md`, `docs/design/15-disk-image-extraction.md`

## Context

ADR-0084 runs Volatility plugins that write no file as ad-hoc jobs outside the case lock. It left out the plugins that write files: `windows.dumpfiles.DumpFiles`, `windows.pedump.PEDump` and `windows.memmap.Memmap` with `--dump`. The user had decided that their output is persistent derived evidence. It changes the case, so it should be registered as a derived artifact, as `extract` does, rather than returned by a reference operation (`docs/design/12-open-issues.md`「ファイルを書き出すVolatilityプラグインのアドホック実行」).

The user then described how dumping is used. An investigator dumps a file because the investigation has made it suspicious. The file to dump is almost never known before the investigation starts, so most dumps will be requested through MCP, in the middle of the work. The unallocated area of a disk image is different: whether to extract it can be decided before `run`, and normally it is extracted. That 12章 entry said the two should be designed together; they no longer share a flow.

What a dump job may write depends on the plugin. In Volatility 2.28.2:

- `dumpfiles` takes `pid`, `virtaddr`, `physaddr` and `filter`, all optional. With none of them it writes every file of every process. `filter` cannot be combined with an address, and with `virtaddr` or `physaddr` the plugin ignores `pid`.
- `pedump` requires `base` and exactly one of `pid` and `kernel_module`. One call writes one PE per selected process.
- `memmap --dump` takes an optional `pid`. Without it, it writes the address space of every process.

Even with a narrowing argument, the amount written is not bounded. `memmap --dump` for one process can be gigabytes, and a loose `filter` can match hundreds of files.

The case execution lock (`run.lock`) also guards `case.yaml`. `case.yaml` is read whole and written back whole, so `add-host` and `add-artifact` take `run.lock` to avoid lost updates (`docs/design/07-job-scheduler.md`「ケース実行ロック」). A dump job that registered its output under `run.lock` would be refused for as long as `run` (around 60 minutes for a medium case) or `extract` holds it. That is exactly when an investigator wants to look at a dumped file. 12章「解析・抽出の実行中におけるケース定義の変更」 had already recorded the remedy: split a short `case.yaml` lock from `run.lock`, and change `extract` and `delete-host` to re-read `case.yaml` just before writing it back.

We measured `case.yaml` with N derived entries of the shape a dump would add, with `derived_from` holding the plugin, the arguments and the `operation_id`. Each entry takes about 500 bytes. `yaml.safe_load` (pure Python, which the code uses today) took 48–61 ms for 100 entries and about 480 ms for 1,000. libyaml's `CSafeLoader` took about 58 ms for 1,000.

## Decision

1. **Dumping is an MCP tool of its own, `start_memory_dump`, and it is append-only.**
   - Like `start_extraction`, it adds evidence and never changes or removes existing evidence, so it needs no `--confirm` and is public (`docs/mcp/07-tool-catalog.md`「公開する書き込み操作の境界」).
   - It is not a value of `start_memory_plugin`'s `plugin`. `start_memory_plugin` changes no case state and returns rows. `start_memory_dump` registers an artifact, and `get_operation_status` returns its id as `dump_artifact_id`, apart from the `artifact_id` of the source `memory_dir` that the shared job machinery keys on. Keeping a reading tool and a writing tool apart lets a client approve them differently.
   - Removing a dump is `delete-artifact`, which needs `--confirm` and stays CLI-only.
2. **A dump runs as an ADR-0084 job, outside `run.lock`.**
   - It uses the same acceptance lock, job lock, start deadline, warm-up condition, concurrency limit, timeout and cancellation as `start_memory_plugin`.
   - Volatility writes into the job directory. When the job succeeds, the worker promotes the output into a derived artifact.
3. **The case manifest lock (`manifest.lock`, an OS lock) is split off from `run.lock`.**
   - Every write of `case.yaml` takes it, re-reads `case.yaml` inside it, applies only its own change, and writes the file back atomically.
   - `extract`, `delete-*`, `replace-artifact`, `add-host` and `add-artifact` still take `run.lock` as before. They take the manifest lock only around their final read-modify-write.
   - The promotion of a dump takes only the manifest lock, so it lands within seconds even while `run` or `extract` holds `run.lock`.
   - Readers do not take it. `case.yaml` is replaced by an atomic rename, so a reader sees the old or the new file.
4. **One job is one derived artifact of the new type `memory_dump`.**
   - It is a directory holding every file that one job wrote. It has no Runner.
   - Its `metadata.derived_from` records the source `memory_dir`, the plugin, the arguments and the `operation_id`.
   - Once registered, it never changes. A promotion only appends an entry to `case.yaml`; it never rewrites the `sha256` or the integrity table of an existing artifact.
   - The rows Volatility prints while dumping are kept in a dump manifest next to the artifact, not in `case.yaml`. They are the only record of which original file each dumped file came from. `list_evidence_files` returns them per file.
   - A job that dumps no file completes without registering anything.
   - `list_artifacts` returns each artifact's `derived_from` without the arguments, which can reach about 15 KB per dump, so a client can tell the dumps of one plugin from another without opening each with `list_evidence_files`. It holds only ids, the operation handle and the plugin name, so `list_artifacts` stays a discovery tool without `content_trust`.
5. **Each plugin has its own required narrowing, and every job has a byte cap.**
   - `dumpfiles` needs at least one of `pid`, `virtaddr`, `physaddr` and `filter`. `filter` is refused with an address, and `pid` is refused with an address. `pedump` follows Volatility's rule. `memmap` needs `pid`.
   - The worker watches the total size of the job's output, and checks it once more after Volatility exits. When it passes the cap (`mcp.adhoc.memory.dump_max_bytes`, default 4 GiB; a request may lower it but not raise it), the worker stops Volatility, deletes the whole output, and fails the job with `E_ADHOC_DUMP_TOO_LARGE`.

6. **A dump says what it could not write, and a dump that wrote nothing it was asked for fails.**
   - Volatility exits with 0 even when it cannot write a target. `pedump` cannot rebuild a PE whose header page the process's page table does not reach, prints no row, and leaves an empty file. `dumpfiles` prints `Error dumping file`. The reason is only in Volatility's debug log.
   - Only the files that a row names are registered. The rest are deleted.
   - The worker runs Volatility with `-vv`, and keeps the debug lines of the plugin's own logger as `tool_messages`, verbatim, without interpreting or matching them.
   - The unwritten targets and those lines are returned as `dump_failures` by `get_operation_status`. With some files written the job completes with `W_ADHOC_DUMP_PARTIAL`. With none written it fails with `E_ADHOC_DUMP_NOTHING_WRITTEN`. A job with neither files nor failures completes with nothing registered, which is a correct empty result.
   - The Snapshot38 check found this. `pedump` of WUDFHost.exe (PID 848) failed on a page table entry that points to a prototype PTE, while `dumpfiles` of the same file returned it with its `MZ` header.

## Alternatives Considered

- **A. Keep `case.yaml` under `run.lock` and promote later.** A job that finished during `run` would hold its files in the job directory until `run.lock` came free, then be promoted at the next acceptance, at the end of `run`, or by an explicit call. Rejected: the dumped file could not be read until the analysis ended, which is when it is least needed. It also adds a "waiting for promotion" state and several triggers to promote.
- **Also take `add-host` and `add-artifact` out of `run.lock`.** The manifest lock alone is enough for them, since `run` reads `case.yaml` only at its start, and an artifact added later is picked up by the next `run`. This would close the whole 12章 entry. Deferred by the user: this work only needs promotion outside `run.lock`. The entry stays in 12章 for `add-*`.
- **One accumulating derived artifact per `memory_dir`, as `extract --path` accumulates.** `case.yaml` would not grow. Rejected: each promotion would rewrite the artifact's `sha256` and its integrity table, rehashing every earlier dump, which can reach gigabytes, inside the manifest lock. The growth of one entry per job is small. A case is expected to have tens of dumps, around 50 ms of parsing at 100 entries. If it ever matters, switching the loader to `CSafeLoader` is an implementation choice and needs no change to the design.
- **Add the dump plugins to `start_memory_plugin`.** Rejected for the reason in Decision 1: one tool would both read and register evidence. Its result shape (rows to page through) also does not fit a dump.
- **Keep dumps outside `case.yaml`, in a ledger of their own.** Rejected: the user decided that a dump is a derived artifact. A separate ledger would also need its own path resolution, integrity table and deletion rules beside the ones every artifact already has.
- **Promote what was written before the cap was reached, marked as cut.** Rejected by the user. Which files made it in depends on the order in which Volatility walks the memory, which makes a partial dump a poor basis for a finding. A narrower request is clearer.
- **Complete a dump that wrote nothing, with nothing registered, whatever the reason.** Rejected: the caller could not tell a filter that matched nothing from targets Volatility could not write, and so could not choose between narrowing, trying `dumpfiles`, or asking the investigator.
- **Ask the investigator to rerun Volatility with `-vv` for the reason.** Rejected: they would have to rebuild the worker's command line (swap layer order, symbol location), and an MCP client cannot do it for them.
- **Parse the reason out of Volatility's debug lines and attach it to each target.** Rejected: the wording is internal to Volatility and changes between versions. The lines are returned as they are.
- **Bound the output by the narrowing arguments alone.** Rejected: as the Context shows, no argument bounds what `memmap --dump` or a loose `filter` writes.

## Consequences

- An investigator can dump a file during `run` or `extract` and read it with `read_evidence_file` as soon as the job completes.
- Every `case.yaml` writer now re-reads the file under the manifest lock. `extract` no longer writes back the copy it read at its start. It applies its own derived-artifact changes to the current file, so a dump promoted during the extraction is kept.
- `case.yaml` grows by about 500 bytes per dump. Parsing grows linearly; at 1,000 dumps the pure-Python loader takes about half a second per read.
- `memory_dump` is a derived type. `add-artifact` refuses it, and deleting or replacing the source `memory_dir` deletes its dumps, as deleting a `disk_image` deletes its extracted artifacts.
- The cap protects the case disk from one job. It does not bound the total of all dumps in a case.

## Revisit When

- An investigation needs to add evidence through `add-artifact` while `run` is in progress.
- A case collects enough dumps that reading `case.yaml` becomes slow.
- The 4 GiB default turns out to be too small for real `memmap --dump` requests, or too large for the case disks in use.

## References

- ADR-0084: Run Ad-Hoc Volatility Plugins as Jobs Outside the Case Lock
- ADR-0041: Narrow Evidence-Read Verification to the File Read
- ADR-0005: Ad-hoc `--path` Accumulates Instead of Replacing
- `docs/design/12-open-issues.md`「解析・抽出の実行中におけるケース定義の変更」
- Volatility 3 2.28.2: `volatility3/framework/plugins/windows/dumpfiles.py`, `pedump.py`, `memmap.py`
