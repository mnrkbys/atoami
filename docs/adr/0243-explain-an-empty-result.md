# ADR-0243: Explain an Empty Result by a Dotted Extension or a Missing Artifact Type, and State the Radix of Registry Numbers

- Status: Accepted
- Date: 2026-12-07
- Scope: `docs/mcp/02-query-contract.md`「型のアーティファクトが無いソース」「点を付けた拡張子の条件」, `docs/mcp/03-error-model.md`「警告コード」, `docs/mcp/07-tool-catalog.md`「取得系ツール」, `docs/mcp/06-evidence-access.md`, `docs/design/10-normalized-schema.md`「registry_entries」, `docs/design/14-quality-and-ops.md`「14.86」, `artifact_processor/mcp/read_scope.py`, `query_records.py`, `query_by_intent.py`, `summarize_records.py`, `query_profile.py`

## Context

Four blind runs on IR05 (the DEF CON 2019 Triage VM, 2026-12-06) produced three more zeros that read as "nothing there".

1. **A dotted extension.** ADR-0239 stores `usn_journal.extension`, `mft_entries.extension` and `amcache_file_entries.file_extension` without the dot (`vbs`). One investigator still wrote `.vbs`, got zero rows with no warning, and nearly concluded that the host had no VBS file. The stored values never start with a dot (the extension runs from the last dot, and the dot is removed), so an exact condition that names a value with a leading dot cannot match.
2. **A Capability whose artifact type is not registered.** Three of the four runs asked `prefetch_execution` and got zero rows with no warning. The disk image had no file under `/Windows/Prefetch/*.pf`, so extraction registered no `prefetch_dir`, and no `_meta.json` and no store existed. `W_QUERY_SOURCE_EMPTY` (ADR-0236) is decided from the `_meta.json` entries, so it did not apply, and ADR-0236 decision 4 deliberately keeps silent for an artifact with no entry. The investigators could not tell "the host has no Prefetch" from "Prefetch was never analyzed". The extract manifest records only the types that matched files, so it cannot say that a target matched nothing; the case catalog (`case.yaml`) says which artifacts exist and which were derived from which disk image.
3. **A registry number whose radix is not stated.** RECmd printed the DWORD `GlobalFlag` of `IFEO\taskmgr.exe` as `1298`. The investigator could not tell decimal from hexadecimal, and the reading decides whether `FLG_MONITOR_SILENT_PROCESS_EXIT` (`0x200`) is set. Reading the hive with yarp gives the bytes `12 05 00 00`, which is `0x512` = 1298, so RECmd prints decimal; `RegQword` values print as unsigned decimal too (`9223372036854775808`). In IR05's `registry_entries`, 1409 of 1414 `RegDword` and 418 of 419 `RegQword` rows are such numbers; the others are values a map converted to a date.

The user decided on 2026-12-07: warn for the dotted extension (neither refuse nor normalize); add warnings for a missing artifact type, split in two codes by whether the disk image was extracted; and only document the radix.

## Decision

1. **`W_QUERY_EXTENSION_DOT` is returned when a response has no row and a condition gives a value that starts with `.`**, as a note about the form of the input, not as the cause of the empty result (for `ne` and `not_in`, dropping the dot excludes more rows from dotless stores and fewer from stores written before ADR-0239). The condition is `eq`, `ne`, `in` or `not_in` on a column of `DOTLESS_FIELDS` (the three columns above, declared in `query_profile.py`). `query_records`, `summarize_records` and `count_only` carry it; a continuation page does not. The condition is not rewritten and not refused: `contains` and `prefix` can mean a dot, and a store that has not been rewritten since ADR-0239 still holds the dot, so refusing would reject a correct condition. A response with rows does not warn: the dotted value is then not the reason it is empty.
2. **Two warnings say that no artifact of the Capability's type is registered.** They apply to `query_records`, `query_by_intent` and `summarize_records`.
   - The Capability's types are `artifact_types` of `config.yaml`. A host is "without" the type when none of its registered artifacts has one of them. The warning is returned only when every host in scope is without it, and for `query_by_intent` only when that holds for every Capability read; it is not returned when any `_meta.json` entry exists for the scope, when any participating store exists (analysis ran, and the entry was lost or the configured types changed), or when `artifact_id` is given.
   - `W_QUERY_ARTIFACT_NOT_FOUND`: the type is one an extraction makes, and every `disk_image` of the host was extracted with a profile (its `extract_manifest.json` has a volume with a `profile_name` and a non-empty `profile_sha256`). The extraction registered no artifact of the type. It does not say that the image holds no such file, and it does not check that the profile targets the type; a path-only extraction (`--path`) searches for no type and does not count.
   - `W_QUERY_ARTIFACT_NOT_REGISTERED`: any other host. The disk image has not been extracted or was extracted by paths only (also on an extracted disk), the artifacts were registered by hand, or the type is one extraction never makes (`memory_dir`).
   - When the scope holds hosts of both kinds, both codes are returned.
3. **The radix is documented, not added to the data.** The `ValueData` of `RegDword` and `RegQword` is an unsigned decimal number unless a map converted it to a date. Chapter 10, the evidence-access chapter, the `query_registry_adhoc` description and the Registry topic of the guide say so. No field and no hexadecimal copy is added (ADR-0150 stores the tool's value as written; ADR-0240 reads RECmd's lines as it wrote them).

## Alternatives Considered

### Normalize the leading dot in the condition (proposal A)

Rejected, as in ADR-0239: it needs a per-column rewrite in the shared condition code, applies to `contains` and `prefix` only by guessing, and `summarize_records` would still return the dotless form. The cursor binding would need the same rewrite.

### Refuse a dotted value (proposal B)

Rejected: a store written before ADR-0239 and not rerun holds the dot, and a refusal would reject a correct condition there. The warning loses nothing in that case, because the response then has rows.

### One code for a missing artifact type, with the reason in text

Rejected by the user. Two codes let a client act without parsing text: one says that the image was searched, the other that it was not.

### Record the matched targets in the extract manifest

Would say per target that nothing matched, with no catalog inference. Rejected for now: it changes the manifest of every extraction and cases already made keep no such record, so the warning would still need the catalog for them.

### Add a `value_data_hex` or a radix field to registry rows

Rejected: it adds a value the tool did not write, for the flag reading that investigators do themselves, and the radix is the same for every row.

## Consequences

### Positive

- A zero from a dotted extension, from an unextracted image and from an extraction that found no file each says why, in the same response.
- `NOT_FOUND` and `NOT_REGISTERED` tell the investigator whether to call `start_extraction` or to look for another source of the evidence.

### Negative

- Every query of a Capability with no entry now reads the case catalog once (`case.yaml`), as `_scoped_artifacts` already does for the other warnings. When the warning may be `NOT_FOUND`, it also reads each disk image's `extract_manifest.json` (about 3 MB for a full Windows volume).
- A dotted extension that finds rows (a `not_in`) is not reported.

## Revisit When

- Investigators put a dotted value in a column outside `DOTLESS_FIELDS`, or a store written before ADR-0239 keeps being read after the dotted warning.
- The extract manifest records the targets that matched nothing.

## References

- `docs/adr/0236-warn-when-every-source-read-completed-without-rows.md`
- `docs/adr/0239-store-file-extensions-without-the-dot.md`
- `docs/adr/0150-store-recmd-plugin-values-as-written.md`
- `docs/mcp/02-query-contract.md`「行を1件も出さなかったソース」
