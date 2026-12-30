# Read the Search Index, Timeline, CryptoAPI URL Cache and Web Logs With Juntei

- Status: Accepted
- Date: 2026-12-30
- Scope: new artifact types and capabilities, Windows extraction profile

## Context

AtoAmi reads none of the Windows Search index, the Windows Timeline database, CryptnetUrlCache or IIS and HTTPERR logs. Juntei 1.5.1, already installed for ADR-0294, parses all four. On copies of real samples its rows matched the source tables and files for the Search index (ESE and SQLite), the Timeline and the URL cache; for web logs only HTTPERR had a real sample.

## Decision

- Use Juntei for the four, one artifact type and capability each, storing its values as they are.
- Let Juntei replay the Search index's ESE logs. Turn its console messages about a dirty database, an ignored or missing SQLite WAL and an unread file into warnings.
- Name the capability for web logs `web_access_logs`, so that other servers' logs can join it. Decompress `.gz` rotations in the runner, and report skipped rows and files.
- Extract the default log folders only, and take `applicationHost.config` so that another location can be seen and fetched with `extract --partition ... --path ... --as-artifact-type web_log_dir`.

## Alternatives Considered

- Own parsers: more code for formats a maintained tool already reads.
- AtoAmi's ESE replay before Juntei: a second copy of a large database for a replay Juntei already does.
- Merging with the browser history capabilities: the index and the Timeline record other things and would be counted twice.
- Keeping web logs as a `file_collection` to search directly: no fields, and compressed rotations are not read.

## Consequences

- The runner depends on the wording of Juntei's messages; a version change has to check it.
- IIS W3C logs are checked only against hand-written lines.

## Revisit When

- A real IIS log sample is available, or Apache and proxy logs are added.

## References

- `docs/design/10-normalized-schema.md` 10.16
- [ADR-0294](0294-parse-tasks-defender-logs-and-powershell-history-with-juntei.md)
