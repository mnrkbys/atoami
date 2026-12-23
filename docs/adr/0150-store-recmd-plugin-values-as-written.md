# ADR-0150: Store RECmd Plugin Values as Written, and Rely on JSON Escaping for Their Control Characters

- Status: Accepted
- Date: 2026-11-06
- Scope: `docs/design/10-normalized-schema.md` 「registry_entries」 and 「detailsカラムの共通仕様」, `docs/design/12`・`14`

## Context

Chapter 12 carried an open issue: RECmd plugins such as `MountedDevices` write raw binary data as strings with control characters, so storing them unchanged might break the requirement that `details` is strict JSON. It asked whether the runner should sanitize those values (escape bad bytes, or convert them to hex) or keep them as written, and deferred the decision until real data showed how far the problem reached.

Since then, `RECmdRunner` has come to read each plugin line with `json.loads` and write `details` with `json.dumps`, so control characters are escaped (`\u0000`) and `details` is strict JSON by construction. The question left was whether the stored values still carry the evidence.

We checked this on the SYSTEM hive of the user's Windows 11 host (copied from a VSS snapshot with its transaction logs, run through `RECmdRunner` with RECmd 2026.10.2, and compared with the hive read by yarp, independent of RECmd and of the runner):

- All 7,217 rows of `registry_entries` are strict JSON (`json.loads` and SQLite `json_valid`). The 3,175 plugin rows equal the plugin files' lines exactly; the runner loses nothing.
- Control characters appear only in `MountedDevices` `DeviceData` (one MBR value) and in a trailing NUL of `SCSI` (5) and `USB` (4) `DeviceName`. One `0x7F` is part of a real USB device ID.
- The `MountedDevices` plugin (RegistryPlugins `99180c7`, `MountedDevices.cs`) writes a value starting with `DMIO:ID` as `Partition: GPT DMIO:ID: ` and the last 16 bytes in hex (11 of 11 match the raw bytes); a value whose first byte is `{`, `\` or `_` as UTF-16LE (7 of 7 match); and any other value, such as the 12-byte MBR signature and offset, as CP1252, one character per byte. .NET's CP1252 (checked with .NET 9 on Windows; RECmd runs on .NET 10) maps the five undefined bytes 0x81, 0x8D, 0x8F, 0x90 and 0x9D to U+0081 and so on, so every CP1252 value can be turned back into its bytes.
- In SQLite, `length()` counts only the characters before a NUL, but `instr()` and equality on the value `json_extract` returns see the whole string (10 of 10 values with a NUL match exactly, and none matches its text cut at the NUL).

## Decision

- **Store plugin values as the plugin wrote them; the runner converts nothing.** `details` stays strict JSON through standard JSON escaping.
- **Close the chapter 12 issue,** and describe in chapter 10 how the `MountedDevices` plugin writes each kind of value, what cannot be turned back (UTF-16LE parts .NET replaced with U+FFFD), and that values may hold a NUL.
- **Add test viewpoint RCM-010:** a plugin value with control characters gives strict JSON whose extracted value equals the plugin's value.

## Alternatives Considered

- **Escape or hex-encode values in the runner.** `details` is already strict JSON, so this would only change how values look. The runner cannot know which plugin field holds binary, and rewriting a field would make it differ from RECmd's own output (`raw/recmd/`) without recovering anything the CP1252 text loses, because it loses nothing.
- **Decode the MBR value into a disk signature and a partition offset.** It would make the value readable, but it adds a new specification for one plugin's field. The user chose to close the issue without it.
- **Strip the trailing NUL of REG_SZ values.** It departs from storing values as written, and the NUL does not affect JSON validity or exact comparison.

## Consequences

- No code change. RCM-010 needs a test.
- An investigator reading an MBR `DeviceData` has to map the CP1252 text back to bytes to get the signature and the offset.
- Values with a NUL can surprise SQLite string functions; chapter 10 says to compare them as whole values.

## Revisit When

- A RECmd plugin is found writing a value that cannot be turned back into its bytes in practice (other than malformed UTF-16).
- Investigators need the MBR signature and offset as numbers.

## References

- RegistryPlugins `RegistryExplorer.MountedDevices/MountedDevices.cs` at `99180c7368e35e14f54c7fa80d5bd231435e478d`
- ADR-0140 (matching plugin lines to rows)
