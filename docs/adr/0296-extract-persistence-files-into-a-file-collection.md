# Extract Persistence Files Into a File Collection

- Status: Accepted
- Date: 2026-12-29
- Scope: Windows extraction profile

## Context

Persistence outside the registry (startup folders, PowerShell profiles, Windows Terminal settings, Group Policy scripts, Office startup files) is not extracted, so an investigator has to know the paths and extract them one by one. `docs/design/12-open-issues.md` lists the gap.

## Decision

- The default Windows profile extracts these files into `file_collection`, keeping their volume paths.
- Every pattern is optional, so their absence is not warned about.
- No runner parses them.

## Alternatives Considered

- A new artifact type: it would behave exactly as `file_collection` and add vocabulary, numbering and guidance for no difference.
- Leaving them to ad-hoc extraction: the investigator may not know to ask.
- A size limit on the extraction: a new mechanism; the patterns are narrow enough except for a domain controller whose `domain/scripts` holds software.

## Consequences

- Extraction takes more time and space, mostly on domain controllers.
- Startup shortcuts are extracted twice, once for `lnk_dir`.
- A SYSVOL moved from `/Windows/SYSVOL` is not covered.

## Revisit When

- A parser for one of these files is added, or `domain/scripts` proves too large in practice.

## References

- `docs/design/15-disk-image-extraction.md`「永続化に使われるファイル」
