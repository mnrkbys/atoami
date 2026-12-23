# ADR-0182: Filter `get_case_status` by Task State, Report Strings-TSV Bytes Apart, and Stop Searching `segments.tsv`

- Status: Accepted
- Date: 2026-11-18
- Scope: `docs/mcp/07-tool-catalog.md`「`get_case_status`」「結果エンベロープ」, `docs/mcp/06-evidence-access.md`「ファイルごとの読み方」「未確保領域の文字列」「結果の形」, `docs/design/14-quality-and-ops.md` UNS-009・BRF-012・SRS-021

## Context

Three findings from the GUIDE-006 runs of 2026-11-18 on the public Case 001 desktop:

- **`get_case_status` is large.** On the disk-and-memory case it returned about 36,000 characters for 194 tasks, most of them browser capabilities that completed with no rows. ADR-0173 already cut each task to its status, count and errors; what remains is the number of tasks. An agent checking for failures read all of them.
- **`scanned_bytes` read as "hardly searched".** A search of an `unallocated_strings` artifact read 288 MB of strings TSV and reported `scanned_bytes: 7516`. The field counts what the scan cap counts (text files and directly scanned binaries), and the strings TSVs of memory images and unallocated space are outside the cap. The agent wrote that only 7.5 KB had been searched and could not tell what its zero hits meant.
- **`segments.tsv` is searched as text.** The 7,516 bytes were `segments.tsv`, the list of unallocated ranges given to pstrings during extraction. Its lines are offsets and lengths. A numeric pattern can match them and come back beside matches in the strings, and an investigator does not know what the file is.

## Decision

1. `get_case_status` takes `status`, a non-empty array of task states without duplicates, declared in the input schema (`items.enum`, `minItems`, `uniqueItems`) so a wrong value is a protocol error like `group_by`'s. `results` keeps only tasks in those states; hosts, artifacts and capabilities left with none are omitted. `status`, `status_counts` and `warnings` stay the whole case's values. The description gives `["failed", "skipped"]` as the way to check failed and skipped tasks.
2. `search_strings` returns `scanned_string_bytes`, the bytes read from extracted-strings TSVs (memory image, page file, unallocated space), counted over the range each page is responsible for: from where the page starts to where the next page starts, so a row read ahead to find the next cursor belongs to the next page and pages add up without double counting. `scanned_bytes` keeps its meaning and its relation to the scan cap. On a page ended by the deadline both stop at the last completed boundary.
3. An `unallocated_strings` artifact's `segments.tsv` is not searched. It still appears in `list_evidence_files` and can be read with `read_evidence_file`.

## Alternatives Considered

- **Omit completed tasks with no rows** (`omit_empty`). Closer to an overview, but what was left out has to be counted somewhere else, and a check for failures still reads every other completed task. A state filter answers the question agents asked.
- **Add the TSV bytes to `scanned_bytes`.** One field, but it would no longer be what the scan cap counts, so a page ended by the cap and `scanned_bytes` would disagree.
- **Keep searching `segments.tsv`.** A match names the file, but the name means nothing to the investigator, and the file holds no evidence text.

## Consequences

- One more optional input on `get_case_status` and one more top-level key on `search_strings`.
- A search that used to report a `segments.tsv` line no longer does; the 14章 test that expected it is changed.

## References

- ADR-0154
- ADR-0156
- ADR-0173
