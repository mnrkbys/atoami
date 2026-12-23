# ADR-0069: Name Known Shell Folders in Separate Columns, from dissect.target's Table

- Status: Accepted
- Date: 2026-10-17
- Scope: `docs/design/10-normalized-schema.md`「shellbag_access」, `docs/design/14-quality-and-ops.md` 14.15, `docs/mcp/02-query-contract.md`, `docs/mcp/08-capability-query-profile.md`, `artifact_processor/runners/registry/shellbags.py`

## Context

ADR-0067 wrote every shell item name as the hive holds it and did not map GUIDs to folder names. On the reference host, 230 of the 301 ShellBags paths differ from SBECmd's only because a GUID such as `{20d04fe0-3aea-1069-a2d8-08002b30309d}` is left as it is where SBECmd writes `This PC`. An analyst has to look each GUID up by hand. The user asked for the names.

A name needs a table from GUIDs to names. The candidates were checked against the nine GUIDs of the reference host's ShellBags (This PC, Control Panel, Home, OneDrive, Desktop, Users Files, the Search Folder, and This PC's Downloads and Documents) and the Power Options control panel item.

- **Microsoft's KNOWNFOLDERID page** (CC BY 4.0, 124 known folders) holds only Desktop. The shell namespace roots are CLSIDs, not known folder IDs, and Microsoft does not publish a list of them.
- **`dissect.target.helpers.shell_folder_ids.DESCRIPTIONS`** (AGPL-3.0, about 380 entries) holds seven of the nine and Power Options. `dissect.target` is already a dependency under the same license, so the table is imported, not copied.
- **plaso's `shell_folders` and `known_folders` helpers** (Apache-2.0, 193 and 93 entries) hold six of the nine; the known folders map to paths, not names.
- **shellbagsparser.com** gives three GUIDs and is "All rights reserved".
- **The evidence's own registry.** This PC's Downloads and Documents, which no table holds, are named in the SOFTWARE hive: `Classes\CLSID\{GUID}\Instance\InitPropertyBag\TargetKnownFolder` points to a known folder whose `Explorer\FolderDescriptions\{GUID}\Name` is `Local Downloads` or `Local Documents`. That needs a second artifact, the same problem as cross-referencing SRUM with SOFTWARE.

## Decision

- **Two new columns, `guid_name` and `named_path`, and `name` and `path` stay as they are.** The GUID remains the value the hive holds; the name is an interpretation from a table and is kept apart from it.
- **`guid_name` is the name `dissect.target`'s table gives for the GUID in `name`**, and null when `name` is not a GUID or the table does not hold it. Names are the table's English names.
- **`named_path` is `path` with each GUID replaced by its `guid_name` where there is one.**
- **Control panel category numbers are not named.** Microsoft publishes the names, but the same number has different names in XP, Vista and 7.
- **The SOFTWARE hive is not read.** The two GUIDs the table lacks stay as GUIDs until cross-artifact lookups are designed.

## Alternatives Considered

- **Replace the GUID in `name` and `path`.** Simplest to read, but the value the hive holds would be lost, and a wrong or outdated table entry could not be told from the evidence.
- **Build the table in-house from Microsoft's documentation.** It names one GUID of nine.
- **Copy plaso's table.** Apache-2.0 allows it, but it covers fewer GUIDs than a table the project already depends on.
- **Name the GUIDs from the SOFTWARE hive.** Host-specific and complete for that host, but needs a second artifact (see Revisit When).

## Consequences

- `ShellBagRunner`'s `rules_version` goes to 2, so existing cases re-run it on the next `run`.
- The names depend on the `dissect.target` version in `uv.lock`. Its helper module is not a documented interface; if it moves, the import fails at test time rather than silently.

## Revisit When

- Cross-artifact lookups (SOFTWARE with SRUM or ShellBags) are designed. The `TargetKnownFolder` chain can then name what the table lacks.
- `dissect.target` removes or renames `helpers.shell_folder_ids`.

## References

- [ADR-0067](0067-parse-shellbags-in-house-with-yarp-and-libfwsi.md)
- [KNOWNFOLDERID (Microsoft Learn)](https://learn.microsoft.com/en-us/windows/win32/shell/knownfolderid), [Assigning Control Panel Categories](https://learn.microsoft.com/en-us/windows/win32/shell/assigning-control-panel-categories)
- [fox-it/dissect.target](https://github.com/fox-it/dissect.target) `dissect/target/helpers/shell_folder_ids.py`
- [log2timeline/plaso](https://github.com/log2timeline/plaso) `plaso/helpers/windows/shell_folders.py`, `known_folders.py`
