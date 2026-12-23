# ADR-0075: Build Host Values from the SOFTWARE Hive Before Each Run, and Name Identifiers at Analysis Time

- Status: Accepted
- Date: 2026-10-19
- Scope: `docs/design/07-job-scheduler.md`「ホスト共通の値の構築」「差分実行」「RunContextの構築」, `docs/design/08-runner-contract.md`「ホスト共通の値」, `docs/design/09-result-store.md`「`_host_values.json`」「\_meta.jsonスキーマ」, `docs/design/10-normalized-schema.md`「ホスト共通の値による名前」10.8, `docs/design/03-data-model.md` 3.3, `docs/design/11-entrypoints.md`, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.16・14.19, `docs/mcp/02-query-contract.md`, `docs/mcp/08-capability-query-profile.md`, `artifact_processor/core/scheduler.py`, `artifact_processor/runners/srum/`

## Context

Some values that the analysis of one artifact needs are recorded in another artifact, the host's SOFTWARE hive:

- **SRUM providers.** A SRUM table the catalog does not know is stored in `srum_other_records` with its GUID as `table_name`. The provider's name and DLL are in `SOFTWARE\Microsoft\Windows NT\CurrentVersion\SRUM\Extensions\{GUID}` (ADR-0071).
- **Wi-Fi profiles.** `l2_profile_id` of `srum_network_usage` and `srum_network_connectivity` is a number. On a Windows 10 22H2 sample, `l2_profile_id` 268435457 equals the `ProfileIndex` of a profile under `SOFTWARE\Microsoft\WlanSvc\Interfaces\{interface}\Profiles\{profile}`. That profile's `MetaData\Channel Hints` value holds the SSID "Skynet": a little-endian 32-bit length, then a 32-byte buffer. The row's `interface_luid` has 71 (wireless) in its upper 16 bits.
- **Shell folder names.** ShellBags GUIDs are named in `Classes\CLSID` and `Explorer\FolderDescriptions` (ADR-0069, ADR-0070, ADR-0076).

A runner reads only its own artifact. The scheduler's tasks are a flat list with no ordering (chapter 7), and a runner reads its auxiliary inputs itself so that no capability waits for another (chapter 3, chapter 10 「解析順序を要求しない」). Chapter 12 left the question open and suggested a mapping capability on the SOFTWARE side, joined at query time.

Chapter 10 also says that correlation happens at MCP query time and that no joined, derived column is written. ShellBags' `guid_name` (ADR-0069) already breaks that rule in spirit: it is a name from a table, written next to the raw GUID.

A host can have several registry artifacts:

- a live collection;
- `registry_dir` artifacts extracted from each partition and shadow copy of a disk image;
- single hives registered on their own.

They describe different points in time, and a value can differ between them.

## Decision

- **A generated file per host, `<case>/<host_id>/_host_values.json`, holds the host values.** It is not `case.yaml`, which the user writes and whose definition hash must not change at every run. Each entry keeps its provenance: artifact, source file, key path, value name and the key's last-written time.
- **The file is rebuilt at the start of every `run` and `reanalyze`, for each host in scope, before the skip decision.** It runs at the same point as the orphan-source cleanup (ADR-0058) and is not a task.
  - It reads the SOFTWARE hives of all the host's `registry_dir` and `registry_hive` artifacts, derived ones included.
  - It reads them in-process with yarp and applies transaction logs in memory, as `ShellBagRunner` does. A single hive is read without logs (ADR-0043). Evidence is never written.
  - It never reads runner output, so it adds no ordering between tasks.
  - The registry artifacts it reads are integrity-checked like the run's targets (chapter 3, ADR-0002).
- **A SOFTWARE hive is recognised by its content, not by its file name:** a file with the hive signature whose root holds `Microsoft\Windows NT\CurrentVersion`. Hives are already found by signature (ADR-0015), and collection kits rename files.
- **Four groups to start with:**
  - `srum_extensions`: provider GUID to name and `DllName`.
  - `wlan_profiles`: `ProfileIndex` to SSID, interface GUID and profile GUID. The SSID is decoded as UTF-8 when valid, otherwise written as lowercase hex.
  - `known_folders`: `FolderDescriptions\{GUID}` to `Name`.
  - `shell_folders`: `Classes\CLSID\{GUID}` to the name given by the naming rule of ADR-0076.
- **An entry is used only when every source that has it agrees.** Otherwise it is left out and the conflict is recorded in the file. A runner that needed the entry treats it as absent and records `W_HOST_VALUE_CONFLICT`.
- **Runners declare the groups they use (`host_value_groups`), and the scheduler passes only those through `RunContext.host_values`.** Runners never read the file.
- **Each group has a digest, and the differential run treats it like `rules_version` (ADR-0060).** The digest covers the entries' values and the sorted keys in conflict, not the sources: a key that turns into a conflict, or stops being one, changes whether a runner must record `W_HOST_VALUE_CONFLICT`.
  - The scheduler records the digests of the runner's groups in `_meta.json.runners[].host_value_digests`.
  - A completed runner whose recorded digests differ from the current ones is run again.
  - The rerun is logged as `scheduler_reconcile` (`rejected`) and adds no case warning.
- **Names are attached at analysis time by the runner, as separate columns next to the raw identifiers.** The raw values stay as they are. This is an explicit exception to chapter 10's query-time correlation rule.
  - `srum_other_records` gains `provider_name` and `provider_dll`.
  - The table of `srum_network_usage` and `srum_network_connectivity` that holds `l2_profile_id` gains `l2_profile_ssid`: `records` for the first, the parent `srum_rows` for the second (ADR-0073).
  - `SrumRunner` and `SrumChildTableRunner` go from `rules_version` 3 to 4.
- **Out of scope.** MCP gets no tool to read host values. The interface type in `interface_luid` stays out of the columns. Control panel category numbers stay unnamed, since naming them needs per-version tables.

## Alternatives Considered

- **A mapping capability on the SOFTWARE side, joined at query time** (the chapter 12 suggestion).
  - It keeps chapter 10's rule.
  - But every client has to know the join, and `summarize_records` could not group by SSID.
  - MCP would need a join across stores; today it merges per-store queries in Python (ADR-0025).
- **The runner reads the SOFTWARE hive itself, finding it through `case.yaml`.** No new step, but:
  - the runner would reach outside its artifact;
  - each of the twelve SRUM capabilities would read the hive again;
  - every runner would carry its own conflict rule.
- **A SOFTWARE task that runs first, with dependent tasks reading its output.** It brings ordering, failure propagation and a cross-task write-scope question into a flat task list (chapter 7).
- **Store the values in `case.yaml`.** Generated values with provenance would mix with what the user wrote, and the definition hash (chapter 11) would change at every run.
- **Take the newest source when sources disagree.** "Newest" is not defined across shadow copies and live collections. Key last-written times are per key and come from the evidence's clock. A wrong name is worse than no name.
- **Cache the file and rebuild it only when a registry artifact changes.** Every add, replace, delete and extract would need an invalidation rule. Rebuilding at every run needs none.
- **One digest for the whole file.** A new shell folder name would then rerun the SRUM runners. A digest per group reruns only the runners that use the group.

## Consequences

- Adding, replacing or extracting a registry artifact that changes a group reruns the runners that declare it on the next differential `run`.
- Every `run` reads the SOFTWARE hives of the hosts in scope. A run scoped to one artifact also verifies the host's registry artifacts.
- A conflict leaves a name null even when one source is right. The file shows the competing values, and the warning points the analyst there.
- An SSID is whatever the access point announced, so the MCP query contract lists the new columns as attacker-controlled.
- Groups are declared per runner. `SrumRunner` declares `srum_extensions` and `wlan_profiles`, so a change in either reruns all of its capabilities.

## Revisit When

- A runner needs a value from a hive other than SOFTWARE.
- Rebuilding at every run becomes a noticeable share of run time.
- Conflicts between shadow copies turn out to be common, which would call for a rule per point in time.

## References

- [ADR-0002](0002-artifact-integrity-verification-timing.md), [ADR-0015](0015-dirty-hive-detection.md), [ADR-0025](0025-merge-per-store-queries-in-python.md), [ADR-0043](0043-a-single-registry-hive-is-its-whole-input.md)
- [ADR-0058](0058-clean-up-orphan-sources-at-the-start-of-every-run.md), [ADR-0060](0060-rerun-a-runner-whose-rules-version-changed.md)
- [ADR-0069](0069-name-known-shell-folders-in-separate-columns.md), [ADR-0071](0071-parse-srum-in-house-through-a-table-catalog.md), [ADR-0073](0073-make-every-event-time-of-a-srum-or-ual-row-a-child-row.md), [ADR-0076](0076-name-shellbag-guids-from-the-evidence-first.md)
