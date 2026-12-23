# ADR-0094: Parse Chromium Session Files (SNSS) In-House, One Row per Command

- Status: Accepted
- Date: 2026-10-27
- Scope: `docs/design/05-configuration.md`, `docs/design/08-runner-contract.md`, `docs/design/10-normalized-schema.md` 10.11, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`, `docs/mcp/02-query-contract.md`, `config/config.yaml`, `config/mcp.yaml`, `artifact_processor/runners/browser/`

## Context

ADR-0093 parsed the browser SQLite and JSON files in-house and left the binary formats for later (chapter 12「ブラウザのバイナリ形式のアーティファクト」). With the SQLite and JSON side done, the user chose to take the binary formats one at a time, starting with SNSS: the files Chromium writes to restore the open windows and tabs (`Sessions/Session_*`, `Sessions/Apps_*`) and the recently closed tabs and windows (`Sessions/Tabs_*`), and, in older versions, `Current Session`, `Last Session`, `Current Tabs` and `Last Tabs` in the profile directory.

The format was read from the Chromium source (`components/sessions/core/`, `base/pickle.cc`, at commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`, 2026-10-27) and checked against 22 files of Chrome and Edge 127 from a Windows 10 image (2024).

- A file is an 8-byte header (`SNSS`, a 32-bit version) and a sequence of commands: a 16-bit size, an 8-bit command id, and a payload that is either a fixed C struct (a tab or window id with an index, a time, a flag) or a `base::Pickle`. Version 1 was written until 2021; version 3 adds a marker command (id 255) after the commands that describe the state when the file was opened, and appends changes after it.
- Session files and tab-restore files use different id spaces (id 1 is a navigation in one and an obsolete window-bounds command in the other). The navigation command is the same pickle in both: the tab, the index in the tab's history, the URL, the title, the serialized page state (which holds form-field values and scroll positions), the transition, the referrer, the HTTP status and the time.
- Chromium rewrites a navigation each time its title or state changes, so a session file holds several commands for the same history entry. Commands that close a tab or prune a tab's history remove what came before them when Chromium replays the file.
- Since 2026 Chromium also writes per-command encrypted files (version 5) under `Sessions_Encrypted/`, enabled by default. The current stage writes both the cleartext and the encrypted file; later stages write only the encrypted one. Decrypting needs the same OS key as the Cookie and password values, which the project does not decrypt yet (chapter 12「ブラウザの暗号化された値の復号」).
- The samples hold Edge-only command ids (44 and 132 in session files) that Chromium does not define, files whose bytes are all zero, and a file that becomes zeros part way through.

## Decision

- **Parse SNSS in-house**, in the browser runner, from the Chromium source. No library covers it (dfindexeddb reads LevelDB and IndexedDB only; dissect has no reader).
- **One row per command, as written.** Two capabilities: `chromium_session_navigations` (the navigation commands of every SNSS file, all fields of the pickle) and `chromium_session_commands` (every other command: its id and Chromium name, the tab and window ids, the time where the command carries one, the decoded fields as JSON, and the payload in hexadecimal). The runner does not replay the commands into windows and tabs. Each row records the file kind (`session`, `app`, `tab_restore`), the command's position and offset, and whether it precedes the version 3 marker.
- **Read versions 1 and 3.** The command layout is the same; version 1 has no marker.
- **Do not decrypt version 5.** An encrypted file is not read and is reported with `W_BROWSER_SESSION_ENCRYPTED`; decryption belongs with the other encrypted browser values (chapter 12).
- **Keep the page state as hexadecimal**, without decoding it (chapter 12).
- **A command id the reader does not know** becomes a `chromium_session_commands` row with its payload in hexadecimal and is reported with `W_BROWSER_SESSION_UNKNOWN_COMMAND`, as an undeclared column is.
- **Stop where Chromium stops.** A file without a valid header gives no rows; a command whose size is zero or runs past the end ends the file, keeping the rows before it; both are reported with `W_BROWSER_SESSION_INVALID` and the offset. Bytes after that point are not carved.

## Alternatives Considered

- **Replay the commands into one row per tab, like `firefox_sessions`.** Easier to read, but replaying drops what closing a tab or pruning its history removed, keeps only the last of the rewritten navigations, and embeds Chromium's restore rules in the runner. Firefox's sessionstore is already a tree of windows and tabs; an SNSS file is a log, and the log is what the runner stores as-is. A replayed view can be added later without losing anything.
- **One capability for all commands.** The navigation commands carry about twenty fields the other commands do not; one table would be mostly empty columns, and filtering visits by URL or time would scan the other commands too.
- **Read version 3 only.** Chromium itself no longer reads version 1, but images from before 2021 hold only version 1 files, and the commands are the same.
- **Decrypt version 5 now.** It needs the DPAPI and app-bound key handling that chapter 12 has not settled (where the user's password comes from, whether keys may be stored in the case).
- **Drop the page state.** It is the only place the session keeps form-field values; `read_evidence_file` could read it, but only with the offset of the command, so keeping it in the row is simpler for the investigator.

## Consequences

- An investigator sees every navigation the files record, including those of tabs closed since, and can join the commands of one file by `tab_id` and `window_id` to see which tabs were in which window, pinned or closed and when. Rewritten navigations appear several times; `tab_id`, `nav_index` and the command position tell them apart.
- When Chromium moves to writing only encrypted files, these capabilities give no rows for newer profiles until decryption is implemented; `W_BROWSER_SESSION_ENCRYPTED` makes that visible.
- Edge's private commands are kept as bytes; naming them needs Edge's source, which is not public.

## Revisit When

- Chromium stops writing cleartext session files by default.
- Investigations repeatedly need the open tabs at the time of the last save, which a replayed view would give directly.
- A new SNSS version or a command id appears in `W_BROWSER_SESSION_UNKNOWN_COMMAND` on real data.

## References

- ADR-0093 (Parse Browser SQLite and JSON Files In-House, Not with Hindsight)
- Chromium `components/sessions/core/command_storage_backend.cc`, `session_service_commands.cc`, `tab_restore_service_impl.cc`, `serialized_navigation_entry.cc`, `base/pickle.cc` (commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`)
