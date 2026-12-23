# ADR-0095: Name Edge's Session Commands from a Controlled Experiment

- Status: Accepted
- Date: 2026-10-27
- Scope: `docs/design/10-normalized-schema.md` 10.11, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`, `artifact_processor/runners/browser/snss.py`, `artifact_processor/runners/browser/session_files.py`

## Context

ADR-0094 reads SNSS files from the Chromium source and keeps a command id the reader does not know as bytes, noting that naming Edge's private commands needs Edge's source, which is not public. Microsoft's licence terms also restrict reverse engineering the Edge binary.

Reading Edge files with Chromium's table goes wrong in one place: Edge writes session command 34 as an 8-byte struct `{int32 window_id; int32 value}`, while Chromium's 34 is `AddWindowExtraData`, a pickle of a window id and two strings. Every Edge window gets a row named `AddWindowExtraData` that fails to decode and raises `W_BROWSER_SESSION_COMMAND_UNPARSED`. Edge 127 (2024) and Edge 156 (2026) both write it.

To see what Edge's commands mean without its source, Edge 156.0.4314.42 was started with an empty, isolated profile on Windows 11, and the user performed one action at a time (navigate, new tab, pin, group, new window, maximize, minimize, restore, resize, vertical tabs on and off, split screen, close a tab, close a window, quit). The session files were copied from a volume shadow copy after each action and the appended commands compared. What the experiment established:

- 34 is written once per window with value 1, and again with 2 when vertical tabs are turned on and 1 when they are turned off.
- 136 has exactly the layout of Chromium's `SetSplitTab` (36): tab id, split token, has-split flag. It is written for both tabs when the split is made and with a zero token when it ends. 137 has exactly the layout of Chromium's `SetSplitTabData` (37): the same token, the ratio (0.5) and the layout as a string (`Vertical`).
- In the tab-restore file, 116 has exactly the layout of Chromium's `SetTabSplitData` (16), and 10 is Chromium's `SetTabGroupData` with a string and two 32-bit integers inserted after the color. Chromium's reader takes the string's length as `is_saved` and reports a wrong value.
- 39 and 40 (a group token and the integer 1, when a group is made), 50 (a tab id and an empty value, with each restored tab), 131 (a window id and an empty string) and 132 (a window id and 0) did not change with any action, so their meaning is not known. 44, seen in Edge 127, did not appear.
- Every Edge navigation has 8 bytes after Chromium's values (zero, or `00000000 01000000`).

## Decision

- **Read Edge's files with an Edge table first**, chosen by the row's `browser` (`edge`), falling back to Chromium's table for the ids it does not hold.
- **Name only what the experiment established**: session 34 `EdgeSetWindowTabOrientation` (`window_id`, `tab_orientation` as a number), 136 `EdgeSetSplitTab`, 137 `EdgeSetSplitTabData`, tab-restore 116 `EdgeSetTabSplitData`, and tab-restore 10 as `SetTabGroupData` in Edge's layout, with the three inserted values as `edge_value1` to `edge_value3`. Names start with `Edge` so they are not mistaken for Chromium's constants; tab-restore 10 keeps Chromium's name because it is the same command with added values.
- **Leave the rest unknown.** 39, 40, 44, 50, 131 and 132 stay unknown commands with `W_BROWSER_SESSION_UNKNOWN_COMMAND`; the 8 bytes after a navigation stay in `details.unparsed_payload`.

## Alternatives Considered

- **Treat Edge's 34 as an unknown command.** No inferred meaning enters the output, but the row loses what the experiment showed (that it records the tab orientation of a window), and every Edge window still raises a warning. The user preferred names, to be revised if Edge's format is published.
- **Keep reading 34 as `AddWindowExtraData`.** Nothing changes, but every Edge window carries a wrong name and a warning.
- **Name 131 and 132 after Chromium's 31 (`SetWindowUserTitle`) and 32 (`SetWindowVisibleOnAllWorkspaces`), whose layouts they share.** The same layout does not establish the same meaning, and no action changed their values.
- **Reverse engineer the Edge binary.** Restricted by the licence terms.

## Consequences

- Edge rows for vertical tabs and split screen carry names and decoded values, and Edge windows no longer raise `W_BROWSER_SESSION_COMMAND_UNPARSED`.
- The names are inferences from one version of Edge. A later Edge may reuse or change an id; a payload that does not fit the Edge layout is reported as `W_BROWSER_SESSION_COMMAND_UNPARSED`, as for Chromium's commands.
- The reader now depends on the browser of the profile, not only on the file.

## Revisit When

- Microsoft or a third party publishes Edge's session commands.
- `W_BROWSER_SESSION_COMMAND_UNPARSED` appears for an Edge-table command on a newer Edge.
- An investigation needs one of the commands left unknown; a further experiment varying the related setting can name it.

## References

- ADR-0094 (Parse Chromium Session Files (SNSS) In-House, One Row per Command)
- Chromium `components/sessions/core/session_service_commands.cc`, `tab_restore_service_impl.cc` (commit `c395e00902199ca565d42f97edfb8fd7dfc41dd6`)
