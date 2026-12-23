# ADR-0154: Give Several Files to One ripgrep, and End a `search_strings` Page at the Deadline

- Status: Accepted
- Date: 2026-11-10
- Scope: `docs/mcp/06-evidence-access.md`「`search_strings`」, `docs/mcp/03-error-model.md`, `docs/mcp/07-tool-catalog.md`「`search_strings`」, `docs/design/14-quality-and-ops.md`（MCP-003, 14.42）

## Context

ADR-0153 replaced the two search tools with one `search_strings`. It started one ripgrep for each file it read: a text file was searched line by line, and a binary without a TSV was scanned directly for the pattern's encoded bytes, a part of at most 8 MiB at a time. It bounded a page by a byte budget (`max_scan_bytes`, 1 GiB by default) and a call by a deadline (`timeout_seconds`, 30 seconds by default). At the deadline the call failed with `E_EVIDENCE_SEARCH_TIMEOUT` and returned no match, because a scan stopped part way cannot tell what it has not read.

MCP-003 (2026-11-10) measured the tool on the default extraction of `Lenovo ThinkPad.E01`, with an ad-hoc `file_collection` of INF files and logs, on WSL's ext4 with the files cached, searching for a literal found nowhere:

| Artifact | Size / files | One page | Rate |
| --- | --- | --- | --- |
| `registry_dir` | 177 MB / 36 | 0.47 s | about 390 MB/s |
| `evtx_dir` | 100 MB / 163 | 0.59 s | about 177 MB/s |
| `file_collection` (text) | 204 MB / 1,549 | 3.6 s | about 57 MB/s |
| `browser_dir` | 2.06 GiB / 17,325 | 20 to 22 s for a 1 GiB page | about 50 MB/s |

ripgrep alone read the same `browser_dir` in 0.1 seconds. A profile put the time in starting a ripgrep for each file: about 2.3 ms a file, so 17,000 files cost most of the page. Passing the same files to ripgrep in batches (`-j1 --json`) took 25.8 seconds one file at a time, 1.2 seconds 50 at a time, 0.67 seconds 200 at a time and 0.47 seconds 1,000 at a time; hashing them all for the integrity check took 0.69 seconds. Batches held to 8 MiB each (202 batches) took 1.14 seconds. A 1 GiB page of `browser_dir` used 70 per cent of the deadline, and the first page failed with `E_EVIDENCE_SEARCH_TIMEOUT` under the profiler. Windows starts a process much more slowly than Linux, so a host-wide search or a `browser_dir` there is likely to fail on every page and return nothing at all, however the caller narrows it by `artifact_id`.

ripgrep reads the paths it is given in their order when it runs on one thread (`-j1`); with its default threads the order varies from run to run (checked with 300 files, three runs each). Its JSON output has a beginning, the matches and an end only for a file with a match; for a file without one it prints nothing (checked with three files, the middle one alone matching, and with none matching: then only the summary). So inside a batch the server learns how far ripgrep has read only from the files that match.

## Decision

**A. Give several files to one ripgrep.** The files that come next in the reading order are passed to one ripgrep when each is read whole (no offset range, no resume inside it) and they are read the same way: binaries that fit in one part of the direct scan, or text files judged to have the same encoding. TSVs are never batched. A batch ends at the first file that does not qualify, stays within the size of one part of the direct scan and within what is left of the page's byte budget, and is capped in file count and in the length of its paths (for the Windows command line). Holding a batch to the size of one part keeps what one ripgrep reads, and so what a page can lose at the deadline, the same as for one part. ripgrep runs with `-j1` and `--json`, and the file of each record comes from the JSON. Every file of a batch is verified before ripgrep starts; a file that fails verification ends the batch before it, so it fails with `E_INPUT_HASH_MISMATCH` when its turn comes, as before. When a batched ripgrep exits with something other than 0 or 1, the batch is read again one file at a time, so the error is the one a single file gives. The result of a call (items, order, cursor, `scanned_bytes`, warnings, errors) is the same as reading one file at a time.

**B. End a page at the deadline where reading is complete.** At the deadline the server stops ripgrep and ends the page at the last point before which it knows everything has been read: where a ripgrep ran to its end (the end of a file read alone, of a part of the direct scan, or of a batch), or, inside a batch, the start of a file ripgrep reported a match in, since with `-j1` every file before it has been read. When the deadline comes inside a run of files without a match, the page ends at the start of the batch, or of the last file in it that matched. A text file or a TSV read alone completes only at its end. The page returns the matches before that point, `scanned_bytes` up to it, and a `next_cursor` that starts there, as a page cut by the byte budget does. Matches already found in the part that was stopped are dropped and found again by the next page. When the page has completed nothing before the deadline, the call still fails with `E_EVIDENCE_SEARCH_TIMEOUT` and returns no match.

The cursor, its bindings and the configuration keys do not change, and neither do their defaults.

## Alternatives Considered

- **Lower the default `max_scan_bytes`.** A smaller page of `browser_dir` would finish within the deadline on this host. The cost is per file, not per byte, so a slower host or a directory of smaller files still fails, and every artifact pages more often for no gain. Rejected.
- **Raise the default `timeout_seconds`.** It hides the cost instead of removing it, and a client that waits a minute for a page it may then lose is no better off. Rejected.
- **Return the matches found so far at the deadline without a cursor, or with a flag that the page is partial.** The caller could not tell what was not read, which is the reason ADR-0153 gave for returning nothing. Ending at a point before which everything was read keeps the pages complete and needs no new field. Rejected.
- **Learn the end of every file in a batch, matching or not.** ripgrep's JSON says nothing about a file without a match. A sentinel (an extra pattern, or a file of the server's between the evidence files) would show progress, but it adds a pattern every evidence file is also matched against, or a file that is not evidence to the search. Holding a batch to the size of one part bounds the loss without either. Rejected.
- **End the page inside a text file or a TSV at the deadline.** ripgrep reports only the lines that match, so the server does not know how far it has read. Splitting those files into parts would give a finer point to stop at, at the cost of a second way of reading them; the deadline still bounds a file too large to read in time, and the caller narrows that by `path` and offsets. Not done.
- **One ripgrep per artifact, or several threads.** One ripgrep over a whole artifact cannot stop at the byte budget between files or keep the files that fail verification out; ripgrep's threads read the files in no fixed order, and the cursor needs the order. Rejected.
- **Search in Python without ripgrep for small files.** ADR-0153 kept every match with ripgrep so that a pattern means the same thing in every file. Rejected.

## Consequences

- Searching an artifact of many small files costs a fraction of what it did; the integrity check and the JSON output remain.
- Where a page ends now depends on how much was read before the deadline, so the same call can page differently on another host or under load. The union of the pages does not change.
- `E_EVIDENCE_SEARCH_TIMEOUT` now means that the page could not finish even its first file or part in time, and the caller narrows the call by `path` and offsets.
- A file that fails verification inside a batch is verified again when it is read alone, so its hash is computed twice in that case.
- MCP-003 is measured again after the change, on Linux and on Windows, and now includes `browser_dir`.

## Revisit When

- A text file or a TSV regularly cannot be read within the deadline, and a finer point to stop at inside them is needed.
- ripgrep changes the order in which it reads its paths with `-j1`, or the form of its JSON output.

## References

- ADR-0153: [Replace the Two Search Tools with One `search_strings`](0153-replace-the-two-search-tools-with-one-search-strings.md)
- ADR-0042: [Search Evidence with ripgrep](0042-search-evidence-with-ripgrep.md)
- ADR-0041: [Narrow Evidence-Read Verification to the File Read](0041-narrow-evidence-read-verification-to-the-file-read.md)
