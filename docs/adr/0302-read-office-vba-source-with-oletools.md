# Read Office VBA Source With oletools

- Status: Accepted
- Date: 2026-12-30
- Scope: new artifact type and capability, Windows extraction profile, dependencies

## Context

The default profile takes the Office files that run at startup into `file_collection` (ADR-0296), where their macros cannot be read or searched: the source is compressed inside an OLE project. oletools 0.60.2 and MaldocTrace 1.2.0 were compared on hand-made files and on add-ins shipped with Office. Both returned the same source for every module of the Microsoft files.

## Decision

- Add the artifact type `office_macro_dir`, filled by the extraction profile beside `file_collection`, and the capability `office_vba_modules`: one row per VBA module with its full source.
- Use `olevba` as a library, as an ordinary dependency (`oletools>=0.60.2,<0.61`). Store names and source only, with p-code output disabled.
- Run it in a child process per file with a memory and a time limit.
- The runner adds what `olevba` does not say: it checks the file's magic bytes, turns logged errors and encrypted documents into warnings, and names a project whose listed modules were not all returned.

## Alternatives Considered

- MaldocTrace as the runner: it judges files and emulates macros, neither of which is wanted here; its analysis report has no source; and it is young and changes fast.
- An own MS-OVBA reader on `olefile`: fewer dependencies, more code and verification for a format a maintained library reads.
- A runner over `file_collection`: no new extraction, but `file_collection` is the type that nothing parses, and any file fetched ad hoc would be parsed without being asked.
- Writing the source to files and keeping only an index in rows: the existing queries could not search it.

## Consequences

- Seven new packages, one of them (`pcodedmp`) GPLv3. None is redistributed with the repository.
- The last oletools release is from 2024-07-02.
- Macros that exist only as p-code are not reported for OOXML files.
- Not verified: a `VbaProject.OTM` written by Outlook, encrypted documents, Windows.
- Existing cases need the disk image extracted again.

## Revisit When

- oletools stops working with a supported Python, or a maintained alternative appears.
- A case needs p-code or Excel 4.0 macros.

## References

- `docs/design/10-normalized-schema.md` 10.17
- ADR-0296
