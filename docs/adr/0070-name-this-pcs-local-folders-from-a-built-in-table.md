# ADR-0070: Name This PC's Local Folders from a Built-In Table

- Status: Superseded by ADR-0076
- Date: 2026-10-17
- Scope: `docs/design/10-normalized-schema.md`「shellbag_access」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.15, `artifact_processor/runners/registry/shellbags.py`

## Context

ADR-0069 names shell item GUIDs from `dissect.target`'s table only, and leaves a GUID the table lacks as it is. On the reference host, This PC's Downloads and Documents stayed GUIDs. The user asked whether they could be written into the runner.

All the folders under This PC were checked in two SOFTWARE hives: a Windows 10 host (the SRUM sample) and the analyst's Windows 11 host (build 26200, read live with `reg.exe`). Each folder's CLSID has `Classes\CLSID\{GUID}\Instance\InitPropertyBag\TargetKnownFolder`, which points to a known folder, and that known folder's `Microsoft\Windows\CurrentVersion\Explorer\FolderDescriptions\{GUID}\Name` is the folder's name. Both hosts give the same six names for the six CLSIDs `dissect.target`'s table lacks:

| CLSID | Known folder | `Name` |
| --- | --- | --- |
| `{088e3905-0323-4b02-9826-5d99428e115f}` | `{7d83ee9b-2244-4e70-b1f5-5393042af1e4}` | Local Downloads |
| `{d3162b92-9365-467a-956b-92703aca08af}` | `{f42ee2d3-909f-4907-8871-4c22fc0bf756}` | Local Documents |
| `{24ad3ad4-a569-4530-98e1-ab02f9417aa8}` | `{0ddd015d-b06c-45d5-8c4c-f59713854639}` | Local Pictures |
| `{3dfdf296-dbec-4fb4-81d1-6a3438bcf4de}` | `{a0c69a99-21c8-4671-8703-7934162fcf1d}` | Local Music |
| `{f86fa3ab-70d2-4fc7-9c99-fcbf05467f3a}` | `{35286a68-3c57-41a1-bbb1-0eae73d76c95}` | Local Videos |
| `{0db7e03f-fc29-4dc6-9020-ff41b59e513a}` | `{31c0dd25-9439-4f12-bf41-7ff4eda38722}` | 3D Objects |

The CLSIDs under This PC that `dissect.target`'s table does hold (`{374de290-…}` Downloads, `{a8cdff1c-…}` Documents, …) point to known folders named `Downloads`, `Personal` and so on. The known folders of both sets carry a `LocalizedName` that refers to a string in shell32.dll (`@%SystemRoot%\system32\shell32.dll,-21798` for Local Downloads), which is what Explorer displays.

## Decision

- **The runner holds these six CLSIDs and their names**, and looks a GUID up in `dissect.target`'s table first and in these six second. The two never overlap.
- **The names are the `Name` values the registry gives** (`Local Downloads`), not the names Explorer displays (`Downloads`). They tell these CLSIDs apart from the CLSID the table names `Downloads`, and they are values Windows records rather than our reading of them.
- No other GUID is added. `{f874310e-b6b7-47dc-bc84-b9e6b38f5903}`, which shellbagsparser.com gives as the Windows 11 Home root, has a CLSID key on the Windows 11 host but no name in the registry, so it stays a GUID.

## Alternatives Considered

- **Explorer's display names (`Downloads`).** What the analyst sees on screen, but the same name as a different CLSID in the table, and taken from a DLL's resources rather than from the registry.
- **Read the SOFTWARE hive of the case.** Host-specific and complete, but needs a second artifact (ADR-0069, open issue in chapter 12). The six names do not differ between the two hosts checked.
- **Wait for `dissect.target` to add them.** No control over when, and its naming may differ from the registry's.

## Consequences

- `ShellBagRunner`'s `rules_version` goes to 3.
- The six names come from two hosts of Windows 10 and 11. If a later Windows changes what these CLSIDs point to, the names would be wrong for it.

## Revisit When

- `dissect.target`'s table adds any of the six, or a Windows version gives them another `TargetKnownFolder`.
- Cross-artifact lookups are designed (chapter 12), which would name these from the case's own SOFTWARE hive.

## References

- [ADR-0069](0069-name-known-shell-folders-in-separate-columns.md)
