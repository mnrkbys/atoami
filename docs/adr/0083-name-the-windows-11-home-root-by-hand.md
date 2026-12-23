# ADR-0083: Name the Windows 11 Home Root by Hand, with Its Evidence

- Status: Accepted
- Date: 2026-10-21
- Scope: `docs/design/10-normalized-schema.md`「GUIDの名前」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` SHB-010, `artifact_processor/runners/registry/shell_folder_names/`, `artifact_processor/runners/registry/shellbags.py`

## Context

ADR-0076 names ShellBag GUIDs from the evidence, then from a reference table built from a Windows 11 25H2 SOFTWARE hive. The table holds the strings the registry gives, and nothing else. `{f874310e-b6b7-47dc-bc84-b9e6b38f5903}` is the root of Home in the Windows 11 navigation pane. It has no name in the registry, so it stays a GUID at the head of the `named_path` of every ShellBag item under Home (12章).

The user found web articles calling this GUID "Home", but none gave evidence. They queried a Windows 11 machine:

- `Explorer\Desktop\NameSpace\{f874310e-…}` has the default value `CLSID_MSGraphHomeFolder`, an internal name. 10章「CLSIDの名前」 does not take names starting with `CLSID_`.
- `CLSID\{f874310e-…}` has no default value and no `LocalizedString`. It has `System.Home.PropList.Sort` (`prop:System.Home.SortOrder;…`), `System.IsPinnedToNameSpaceTree` = 1, and `InProcServer32` = `windows.storage.dll`.
  - Its `pintohome` verb reads 「現在のフォルダーをクイック アクセスにピン留め」, so the verb is not evidence of the name.
- `Shell.Application`'s `Namespace("shell:::{f874310e-…}").Self.Name` returns 「ホーム」 on a ja-JP system.
- Microsoft's "File Explorer in Windows" support article calls this folder "Home": Quick access was renamed File Explorer Home in Windows 11 22H2.
- No English-UI Windows 11 was available to read the English display name directly.

## Decision

1. **A shell folder the OS ships without a registry name may be named by a hand-written entry.**
   - Entries live in `shell_folder_names/manual.json`: each has the GUID, the name and the evidence.
   - `generate.py` neither reads nor writes the file, so rebuilding `names.json` keeps the entries.
   - Lookup treats both files as one reference table, and `guid_name_source` stays `reference`.
   - A GUID may not be in both files. If `names.json` gains a name for it, the entry is removed.
2. **An entry needs two kinds of evidence:** the GUID's own keys, and the display name the OS returns for it.
3. **`{f874310e-b6b7-47dc-bc84-b9e6b38f5903}` is `Home`.** The table's names are the registry's English strings, not display-language names. The English UI name comes from Microsoft's description, since the OS display name was read in Japanese.
4. **`ShellBagRunner`'s `rules_version` goes up**, because `guid_name` and `named_path` change for these rows.

## Alternatives Considered

- **Keep the GUID unnamed (12章's status).** Rejected by the user: the GUID heads the path of every item under Home, so those paths stay unreadable.
- **Add the entry to `names.json` through `generate.py`.** Rejected: `names.json` records what the registry says, and an entry the registry does not hold would be indistinguishable from the rest.
- **Read the name from the DLL's string resources at analysis time.** Rejected:
  - the name is not exposed as a resource reference anywhere in the registry;
  - the result would follow the display language;
  - the DLL is not part of the evidence a case holds.
- **Use the web articles or a third-party GUID list as the source.** Rejected: none of them shows where the name comes from.

## Consequences

- ShellBag paths under Windows 11 Home read `Home\…` instead of starting with the GUID.
- `manual.json` is a second, hand-maintained source in the reference table. Each entry carries its own evidence, so a later reader can check it.
- Existing cases re-run `ShellBagRunner` on the next `run`.

## Revisit When

- The registry starts naming the GUID. Remove the entry then.
- Another unnamed OS shell folder needs a name.

## References

- [ADR-0076](0076-name-shellbag-guids-from-the-evidence-first.md)
- [ADR-0067](0067-parse-shellbags-in-house-with-yarp-and-libfwsi.md)
- Microsoft, "File Explorer in Windows": https://support.microsoft.com/en-us/windows/experience/fileexplorer/file-explorer-in-windows
