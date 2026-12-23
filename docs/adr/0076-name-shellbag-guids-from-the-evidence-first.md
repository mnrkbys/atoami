# ADR-0076: Name ShellBag GUIDs from the Evidence First, Then from a Windows 11 Registry-String Table

- Status: Accepted
- Date: 2026-10-19
- Scope: `docs/design/10-normalized-schema.md`「shellbag_access」「ホスト共通の値による名前」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` 14.15, `docs/mcp/02-query-contract.md`, `docs/mcp/08-capability-query-profile.md`, `artifact_processor/runners/registry/shellbags.py`, `artifact_processor/runners/registry/shell_folder_names/`

## Context

`shellbag_access.guid_name` names a GUID from two tables:

- `dissect.target`'s table (ADR-0069);
- six of This PC's local folders that the table lacks (ADR-0070).

Both are fixed lists, and the first has problems:

- **`dissect.target`'s table states no source, and its names mix eras.**
  - It gives XP's `My Computer` for `{20d04fe0-3aea-1069-a2d8-08002b30309d}`, where the Windows 10 and 11 registry says `This PC`.
  - It has combined labels such as `Shared Documents Folder (Users Files)` and `Secure Startup (BitLocker Drive Encryption)`. The registry says `UsersFiles` and `Secure Startup`.
- **libfwsi's documentation states that the name of a shell folder is in its CLSID registry key and varies by Windows version.**
- **The user's own `UsrClass.dat` registers shell folders.** The OneDrive root `{04271989-c4d2-f06b-a5a5-996d313c0c98}` on a Lenovo Windows 10 22H2 sample is in no table. It is named `OneDrive` in that user's `UsrClass.dat`, which is the hive `ShellBagRunner` already reads.

ADR-0075 makes the host's SOFTWARE values available to a runner: `shell_folders` and `known_folders`.

A SOFTWARE hive of Windows 11 25H2 (build 26200.8875) was available, copied from the user's own PC through a shadow copy. Names were derived from it with the rule below. The result covers:

- the GUIDs of `dissect.target`'s table;
- every `FolderDescriptions` entry;
- the `Desktop\NameSpace` and `MyComputer\NameSpace` entries whose `InprocServer32` is under `%SystemRoot%`. That keeps OS components and excludes extensions of installed applications.

280 GUIDs got a name. The hive has since been deleted; only the GUID-to-name pairs were kept.

Compared with the `dissect.target` version in `uv.lock`:

- `dissect.target`'s table has 381 GUIDs;
- 246 GUIDs are in both tables, and 137 of them get a different name;
- 34 GUIDs are named only by the new table.

`{f874310e-b6b7-47dc-bc84-b9e6b38f5903}`, the Windows 11 Home root, has no name in either table or in the Windows 11 registry.

On the Lenovo sample:

- `My Computer` became `This PC`;
- `Shared Documents Folder (Users Files)` became `UsersFiles`;
- `Secure Startup (BitLocker Drive Encryption)` became `Secure Startup`;
- the OneDrive GUID above, unnamed before, became `OneDrive`.

## Decision

- **Evidence first.** A GUID is looked up in this order, and the first name wins:
  1. **The row's own hive:** `CLSID\{GUID}` at the root of the hive, which is where `UsrClass.dat` keeps it. A `TargetKnownFolder` found there is named from the host's `known_folders`.
  2. **The host's SOFTWARE values:** `shell_folders`, then `known_folders` for a GUID that is itself a known folder ID.
  3. **A reference table bundled with the runner,** built from the Windows 11 25H2 registry strings.
  4. **`dissect.target`'s `helpers.shell_folder_ids.DESCRIPTIONS`** (ADR-0069 stays in force as the last fallback).
- **One naming rule for a CLSID, used for `UsrClass.dat`, for SOFTWARE and to build the reference table.** The first usable string in this order is the name:
  1. the key's default value;
  2. the `Name` of the known folder that `Instance\InitPropertyBag\TargetKnownFolder` points to;
  3. `FolderDescriptions\{GUID}\Name`, when the GUID is itself a known folder;
  4. the default value of `Explorer\Desktop\NameSpace\{GUID}` or `Explorer\MyComputer\NameSpace\{GUID}`.

  A string is not a name when it:
  - is empty;
  - starts with `@` (a string-resource reference such as `@shell32.dll,-21798`);
  - starts with `CLSID_` (an internal name such as `CLSID_SearchFolder`);
  - is a braced GUID.

  Names are used verbatim: known folders keep canonical names such as `Personal` and `MyComputerFolder`.
- **The reference table is a data file in the runner's package,** with the 280 entries and the product and build it came from. The script that made it is kept beside it for maintenance. ADR-0070's six-entry table is removed; the reference table covers it.
- **A new column, `guid_name_source`, says which step gave the name:** `user_classes`, `software`, `reference` or `dissect`. It is null when `guid_name` is null.
- `ShellBagRunner`'s `rules_version` goes from 3 to 4.

## Alternatives Considered

- **Keep `dissect.target`'s table first and use the evidence only for GUIDs it lacks.** The host's own name would then lose to an XP-era label.
- **Evidence only, with no bundled table.** A collection with `UsrClass.dat` but no SOFTWARE hive would lose most names.
- **Explorer's display names** (`LocalizedName`, string resources in shell32.dll). They are what the screen shows, but they live in DLL resources rather than the registry, and they depend on the display language.
- **One reference table per Windows version, chosen by the evidence's OS version.** The OS version is not known at analysis time (chapter 12). Several tables would have to be maintained. When the host's SOFTWARE hive is present, it already gives the version's own names.
- **Include the `NameSpace` entries of installed applications.** They name third-party software found on one PC, not OS components, and they would publish that PC's software list.
- **Do not record which step gave the name.** The analyst could not tell the host's evidence from a reference.

## Consequences

- Existing cases rerun `ShellBagRunner` on the next `run`.
- Many `guid_name` and `named_path` values change. Queries that match old names such as `My Computer` no longer match.
- A name from `user_classes` is written by the user and can be anything. The query contract lists `guid_name` as attacker-controlled.
- The reference table is fixed at 25H2. Regenerating it needs a new SOFTWARE hive and the kept script.

## Revisit When

- A later Windows adds or renames shell folders that matter, and cases often lack the SOFTWARE hive.
- `dissect.target` removes or renames `helpers.shell_folder_ids`.
- The OS version becomes known at analysis time, which would also allow naming control panel categories.

## References

- [ADR-0067](0067-parse-shellbags-in-house-with-yarp-and-libfwsi.md), [ADR-0069](0069-name-known-shell-folders-in-separate-columns.md), [ADR-0070](0070-name-this-pcs-local-folders-from-a-built-in-table.md), [ADR-0075](0075-build-host-values-from-the-software-hive-before-each-run.md)
- [libyal/libfwsi](https://github.com/libyal/libfwsi) `documentation/Windows Shell Item format.asciidoc`
- [fox-it/dissect.target](https://github.com/fox-it/dissect.target) `dissect/target/helpers/shell_folder_ids.py`
