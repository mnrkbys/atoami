# ADR-0124: Decode Chromium's Page State into Frame and Form Control Rows

- Status: Accepted
- Date: 2026-11-01
- Scope: `docs/design/10-normalized-schema.md` 10.11「Chromiumのセッションのページの状態」, `docs/design/05`・`08`・`12`・`14`, `docs/mcp/02-query-contract.md`

## Context

`chromium_session_navigations` stored each navigation's `page_state` as hexadecimal (ADR-0094). `page_state` is Blink's serialization of the page as it stood (`page_state_serialization.cc`). It holds:

- every frame's URL, referrer and target, with child frames nested inside;
- scroll position and scale;
- the `history.pushState` value, as `SerializedScriptValue` bytes packed into a UTF-16 string by `ToWireString`;
- the POST body, with Chromium's `contains_passwords` mark;
- the paths of files a form referenced;
- the form controls' saved state (`document_state`).

Its versions run from 11 to 33:

- -1 holds a URL only.
- 11 to 25 are a Pickle whose fields change by version (`ReadLegacyFrameState`). A UTF-16 string is its byte length followed by the bytes.
- 26 to 33 carry a mojo-serialized `PageState` (`page_state.mojom`) inside one Pickle data field. Field offsets there follow mojo's packing rule (`pack.py`: in ordinal order, each field goes into the first hole it fits). `[MinVersion]` fields beyond the struct header's version are absent.

`document_state` is a flat string vector: a signature, then for each form its key, a control count, and per control the name, type, value count and values (`form_controller.cc`). A file control saves path, name and relative path for each file.

A prototype written from the Blink sources read every `page_state` in the samples:

- Chrome and Edge 156 (version 33): 2,800 values, 11,049 frames and 6,604 form controls, including 677 file controls that list local paths.
- The 2018 public Chrome (versions 23 and 27): 75 values and 367 form controls.

The form state signatures seen are version 10 (current) and version 9 (2018), which share one layout.

The user chose:

1. Two new capabilities, frames and form controls, so that values can be filtered.
2. Store the POST body as it is.
3. Decode `state_object` into JSON with the IndexedDB value decoder.
4. Read versions 11 to 33.

## Decision

- **`chromium_session_frames`:** one row per frame, in pre-order, with `frame_index`, `parent_frame_index` and `depth`.
  - Each row carries the navigation's `file_kind`, `tab_id`, `nav_index`, `navigation_time` and `nav_row_id`. `navigation_time` is its time axis (pattern A).
  - The frame's own values become columns. `state_object` is JSON by ADR-0097's rules. `http_body` is JSON whose data elements carry both hexadecimal and, when valid UTF-8, the text. `referenced_files` sits on the top frame.
  - The remaining values go to `fields`.
- **`chromium_session_form_controls`:** one row per saved control state, with `form_key`, `name`, `type`, the first value as `value` (filterable) and all values as `values`.
  - Only signatures 9 and 10 are decoded. Other signatures, and vectors that do not parse, keep the string vector in the frame row's `details.unparsed_document_state`.
- **Both read the same SNSS files as the navigations**, after the same decryption for version 5 files. A `page_state` that cannot be read creates no frame row and records `W_BROWSER_PAGE_STATE_UNPARSED`. The hexadecimal `page_state` stays on the navigation row.
- **Values are stored as saved, including POST bodies and password fields.** This follows the evidence-as-is rule and the user's decision.
- **Tags:** form controls are registered as `user_activity` and `web_activity`. Frames are not registered, because their time repeats the navigation's.

## Alternatives Considered

- **Frames only, with form controls as a JSON column.** MCP cannot filter inside JSON columns, and finding a typed value or a file path is the main use.
- **Put the decoded state into the navigation row's `details`.** This adds no capability, but the values could not be searched and the rows would grow by the whole frame tree.
- **Store only the POST body's size and the password mark.** The body is evidence of what was submitted. The user chose to keep it, as other values are kept.
- **Read only versions 26 and later.** The 2018 sample has versions 23 and 27, and the legacy layout is fully defined in the current source.
- **Use a mojo library or generated bindings.** None is available for Python. The packing rule is short and deterministic, so the decoder computes the offsets from the field list.

## Consequences

- `BrowserRunner`'s `rules_version` rises (two new capabilities on existing files).
- File paths a user selected in forms, and text typed into fields still on screen when the session was saved, become searchable.
- The time of a form row is the navigation time, not the typing time. The design says so.
- New `[MinVersion]` fields of `FrameState` and its sub-structs appear as unknown until the field list in the code is extended.

## Revisit When

- Blink raises the `page_state` version past 33 or the form state signature past 10.
- Samples with form state signature 8 or earlier, or Android's version 11, turn up.

## References

- ADR-0094 (SNSS), ADR-0097 (V8 and Blink values), ADR-0120 (version 5 decryption)
- Chromium `third_party/blink/common/page_state/page_state_serialization.cc`, `third_party/blink/public/mojom/page_state/page_state.mojom`, `third_party/blink/renderer/core/html/forms/form_controller.cc`, `third_party/blink/renderer/core/fileapi/file.cc`, `third_party/blink/renderer/bindings/core/v8/serialization/serialized_script_value.cc`, `mojo/public/tools/mojom/mojom/generate/pack.py`
