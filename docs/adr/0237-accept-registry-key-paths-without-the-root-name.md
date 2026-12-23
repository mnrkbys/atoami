# ADR-0237: Accept Registry Key Paths Without the Root Name, and Name Missing Keys and Unreadable Hives

- Status: Accepted
- Date: 2026-12-05
- Scope: `docs/mcp/06-evidence-access.md`「アドホッククエリ」「ツールの結果の値を入力にする」, `docs/mcp/03-error-model.md`「警告コード」, `docs/mcp/07-tool-catalog.md`「`query_registry_adhoc`」「`start_adhoc_analysis`」「`start_adhoc_derivation`」, `docs/design/14-quality-and-ops.md`「14.81」, `artifact_processor/mcp/adhoc_registry.py`, `artifact_processor/mcp/registry_value_ref.py`, `artifact_processor/mcp/adhoc_memory.py`

## Context

The root key of a registry hive has a name of its own, and it is not the same on every system. It is known to vary: in the IR03 hives and IR04's WS-01 it is `ROOT`, and in IR04's DC-01 (Windows Server 2012 R2) every hive read (`SYSTEM`, `SOFTWARE`, `Administrator/NTUSER.DAT`) has the root `CsiTool-CreateHive-{00000000-0000-0000-0000-000000000000}`. Other tools meet the same names. keydet89's `regtime.pl` removes a first path element of `CsiTool-CreateHive…`, `CMI-CreateHive…` or `ROOT` (and `$$$PROTO.HIV` anywhere) before printing a key. In the dissect documentation's first steps for security analysts, the same `SOFTWARE` key of different hosts appears in `regf_key_path` once as `$$$PROTO.HIV\Classes\CLSID\…` and once as `CsiTool-CreateHive-{00000000-0000-0000-0000-000000000000}\Classes\CLSID\…`. Below those records, `dissect.regf` keeps the root's name out of `RegistryKey.path` ("it is never visible in e.g. regedit"), and `RegistryHive.open` takes a path below the root. yarp's `find_key` likewise takes a path "without a name of a root key".

`query_registry_adhoc` returns `key_path` as RECmd's `--kn` writes it, starting with the root's own name (ADR-0198, Decision 4), and the documentation said that `mode=key` and `input_ref.registry` (ADR-0201, Decision 4) take that form. In the IR04 blind runs, one run asked DC-01's `SOFTWARE` for `ROOT\Microsoft\Windows\CurrentVersion\Run` and received `warnings: []` and no rows. RECmd prints `Key … not found` to its console and writes no file, and the server reported an empty result, so the investigator could not tell a missing key from a wrong path. Another run noticed the difference only in its report.

On a copy of DC-01's `SOFTWARE` (RECmd 2026.11.0), `--kn` found `Microsoft\Windows\CurrentVersion\Run`, `\Microsoft\…`, `CsiTool-CreateHive-{…}\Microsoft\…` and the lower-cased root name followed by the path, all as the same key, and wrote `KeyPath` with the root's name in every case. It did not find `ROOT\Microsoft\…`. On WS-01's `SOFTWARE` it found both `Microsoft\…` and `root\Microsoft\…`. The Registry library's `RegistryHive.GetKey`, which `--kn` calls, trims every leading and trailing `\` and `/`, looks the path up in its map of key paths (which start with the root's name, compared with `OrdinalIgnoreCase`), and, failing that, looks up the root's name joined to the path. When neither finds a key, RECmd takes the argument as given, before trimming, as an alias of the root if it is `ROOT` in any case. In the review, `ROOT` and `root` named the root of a hive without a `ROOT` subkey, `\ROOT` and `/ROOT/` named nothing, and in a hive with a direct subkey `ROOT`, `ROOT` named that subkey. In the review, a synthetic hive whose root `HiveAnchor` has a direct subkey `HiveAnchor` holding `Nested` answered `HiveAnchor\Nested` with `HiveAnchor\HiveAnchor\Nested`, because the path from the root's name did not exist. The documentation's statement that RECmd finds a key only by the root's name was wrong.

The review also showed that RECmd writing no file does not mean the key is missing. For a hive whose contents it cannot read (a synthetic hive of a `regf` header only: `Root nk record not found`), RECmd prints `1 hive(s) could not be processed`, exits 0 and writes nothing, the same outcome as a missing key apart from its console. RECmd prints `Key <path> not found` only after it has read the hive. Today such a hive reads as having no rows in every mode. `input_ref.registry`, which yarp resolves, accepted only the form with the root's name. When the key was missing, it named the hive's root in the job's end record, so it did not fail silently.

## Decision

1. **`mode=key`'s `query` and `input_ref.registry`'s `key_path` may start with the root's name or leave it out, resolved in RECmd's order.** Every leading and trailing `\` and `/` is removed (a `/` inside is part of a name). The path is looked up as starting with the root's name, then as a path below the root, and an argument that is `ROOT` in any case as given (before trimming), found neither way, is the root. `mode=key` passes `query` to RECmd unchanged, so this order is RECmd's own. `input_ref.registry` resolves the path in yarp in the same order, among allocated keys, comparing names as Windows does. A path without the root's name names the same key whatever the root is called, unless the reading from the root's name (tried first) finds a key, so one `query` serves every hive of a `registry_dir`. Where the root has a direct subkey of its own name `N`, `N\X` is `X` below the root when that exists, and `X` below `N` only otherwise.

2. **The rows keep `key_path` as it is.** Every mode still returns the root's name first (ADR-0198). The descriptions say that the row's `key_path` can be passed as it is, or the path without the root's name, and that the root's name differs between hives.

3. **`mode=key` returns `W_REGISTRY_KEY_NOT_FOUND` when no hive RECmd read has the key.** A hive has the key when RECmd writes its output for the question, which includes keys RECmd recovered from unallocated space, and lacks it when RECmd prints `Key <query> not found`. The warning needs at least one hive that lacks the key and none that has it. Rows removed by `from` / `to` do not make the key missing. A dirty hive without logs (skipped with `W_REGISTRY_DIRTY_HIVE_NO_LOGS`) and a hive RECmd could not read (4) count neither way. The search modes and `written_keys` do not return the new warning, because no rows is their answer to a search. A `mode=key` output with no file, no `not found` line and no line of (4) is RECmd output the server does not expect, and ends in `E_INTERNAL`.

4. **A hive RECmd could not read is named with `W_REGISTRY_HIVE_UNREADABLE`, in `mode=key` and the search modes.** When RECmd prints `hive(s) could not be processed` for a hive, the hive goes into the result's `unread_hives` (by `hive_path`) with the warning, and the other hives' rows are returned. This is how `W_REGISTRY_KEY_TIMES_UNREADABLE` already names a hive yarp could not open. The server names what RECmd is given: each hive goes to RECmd as a link (a copy where links cannot be made) under a fixed name in a temporary directory of its own, with its `.LOG1` and `.LOG2` under the same fixed name. This keeps strings from the evidence out of RECmd's own lines: a file name may hold line breaks and RECmd's words, and RECmd prints the path it processes. The line in which RECmd repeats its arguments (the query among them) is rebuilt from the arguments the server passed and removed before the output is read. Rows still name the hive by its original `hive_path`. `written_keys` does not start RECmd, and a hive yarp cannot open stays named by that warning and `key_times_unread_hives`.

5. **The end record of an `input_ref.registry` that finds no key names the hive's root.** It no longer suggests a corrected path, because the path without the root's name is now accepted as given.

## Alternatives Considered

- **Strip the root's name from returned `key_path`, as `regtime.pl` and `dissect.regf` do.** The path would be the same on every host. But `key_path` would no longer match RECmd's own output nor `registry_entries.key_path` (chapter 10), which RECmd also writes, and every existing comparison with them would change. Accepting both forms on input removes the failure without changing the output.
- **Rewrite a `ROOT\` prefix to the hive's actual root name.** This guesses at what the investigator meant, for one root name only, and a key under a subkey literally named `ROOT` would become unreachable.
- **Only correct the descriptions.** The investigator would still have to learn each hive's root from a search row before reading a known key, and a misspelt path would still return nothing without a warning.
- **Answer an unreadable hive with `E_EVIDENCE_UNREADABLE`.** One unreadable hive would then hide the answer of every other hive when `path` is left out, while the registry tool already answers per hive and names the hive yarp cannot open in a warning.
- **Name each hive's root in the warning.** Warnings are codes, and a root name is a string from the evidence. Once the path without the root's name is accepted, knowing the root is no longer needed to read a key.

## Consequences

- An investigator can read a known key on any host with the path a reference gives (`Microsoft\Windows\CurrentVersion\Run`), without first searching for the hive's root.
- A `mode=key` question that matches nothing now says so. An empty result with the warning means that no hive RECmd read has the key.
- A hive RECmd cannot read no longer looks like a hive without the key or without search hits.
- The server's `query` handling does not change. `input_ref.registry` gains the same rule, and its tests and the descriptions change.

## Revisit When

- RECmd changes how `--kn` resolves a path, or the lines it prints for a missing key or an unreadable hive.
- A tool other than RECmd reads `mode=key`.

## References

- [ADR-0198](0198-mark-recovered-registry-rows-and-name-the-root-in-search-rows.md)
- [ADR-0201](0201-refer-to-a-result-value-as-a-file-tools-input-and-derive-from-extracted-files.md)
- https://docs.dissect.tools/en/latest/usage/first-steps/security-analyst.html
- https://github.com/keydet89/Tools/blob/master/source/regtime.pl
