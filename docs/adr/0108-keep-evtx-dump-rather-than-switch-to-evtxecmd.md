# ADR-0108: Keep evtx_dump for Raw Event Records Rather Than Switch to EvtxECmd

- Status: Accepted
- Date: 2026-10-29
- Scope: `docs/design/10-normalized-schema.md` 10.2「event_timeline」, `config/config.yaml` (`event_timeline`)

## Context

`event_timeline` has two runners. Hayabusa emits a row for each rule match. `EvtxDumpRunner` emits one row for every EVTX record, using `evtx_dump` from the Rust `evtx` crate (pinned at 0.12.3 in `config/setup-tools.lock.yaml`). EvtxECmd, the EZ Tools EVTX parser, was never used.

The EZ Tools 2026.10 release rewrote EvtxECmd. According to its change log:

- The new parser follows MS-EVEN6, the specification of the BinXml grammar and substitution types inside an EVTX record (§2.2.3–2.2.4, arrays in §3.1.4.7.5).
- It was validated against the Rust `evtx` crate and reports "the same count except one chunk".
- Across 1,039 logs it recovers about 330,000 more records than the previous EvtxECmd.
- It reads forwarded events (`ForwardedEvents`) and adds a `RenderingInfo` column.
- Its maps now support XPath. A map turns selected fields of an event into the `PayloadData1`–`PayloadData6`, `UserName`, `RemoteHost` and `MapDescription` columns.

The Rust `evtx` crate cites the same MS-EVEN6 sections in its BinXml code: `src/binxml/tokens.rs` (§2.2.3.1) and `value_variant.rs` (§2.2.4.1, §3.1.4.7.5). This was checked at `master` `1a99f28` on 2026-10-28. The file and chunk structure, which MS-EVEN6 does not cover, follows the libevtx documentation.

With EZ Tools moving to .NET 10 (ADR-0105), the question was whether to switch `EvtxDumpRunner` to EvtxECmd or to add EvtxECmd as a third runner.

## Decision

**Keep `evtx_dump` and do not adopt EvtxECmd.**

- No coverage gain has been shown. EvtxECmd's own report compares record counts with the Rust `evtx` crate that `evtx_dump` uses, and finds them equal except for one chunk. That does not show the two read the same records with the same content, and nobody has compared EvtxECmd 2026.10 with the `evtx_dump` 0.12.3 pinned here. Until such a comparison shows records or content that `evtx_dump` misses, there is no reason to switch or to add a runner.
- What EvtxECmd adds over `evtx_dump` is mostly its maps, an interpretation layer. `event_timeline` stores what the record holds: the canonical columns are read from named fields, and the rest goes to `details` as written (chapter 10, 10.2). Map output would put upstream interpretations into the stored data. Maps also change when they are synced, so the same record would not always produce the same row. Readers can interpret `details` themselves.
- Hayabusa already covers rule-based interpretation of events.

## Alternatives Considered

### Switch `EvtxDumpRunner` to EvtxECmd

Rejected for the reasons above. It would also move EVTX parsing onto .NET on Linux and onto EZ Tools' unversioned archives (ADR-0046, ADR-0105), in place of a pinned native binary (ADR-0029, ADR-0045).

### Add EvtxECmd as a third `event_timeline` runner

Rejected. It would emit a second raw row for every record `evtx_dump` already emits. Its known differences are the map columns and `RenderingInfo`, and neither has been shown to be needed (see Consequences). The uniqueness rule of `event_timeline` keys raw rows on `(channel, record_id)` with a null `rule_title`, and is defined around `evtx_dump` emitting one row per record (chapter 10). A second raw source would need its own reason to exist.

## Consequences

- `event_timeline` has no `RenderingInfo` (the rendered message). `evtx_dump` 0.13.0 does not produce it either. Its unreleased `--mta` option reads it from `LocaleMetaData\*.MTA`.
- Whether to move to `evtx_dump` 0.13.0, and whether to emit the records its `--recover-records` carves from chunk slack, is a separate decision. The user wants to look at the actual difference first.

## Revisit When

- A comparison of EvtxECmd and the pinned `evtx_dump` on real logs shows records, or record content, that `evtx_dump` misses.
- The rendered message (`RenderingInfo`) becomes something investigators need from `event_timeline`, and `evtx_dump` does not provide it.

## References

- ADR-0029: Select the gnu Builds of Hayabusa and evtx_dump on Linux
- ADR-0045: Pin setup-tools Artifacts by Version and SHA-256
- ADR-0105: Follow EZ Tools to .NET 10, and Pin the Unsigned Native Libraries by SHA-256
- EZ Tools change log, 2026.10 (October 2026), EvtxECmd, https://ericzimmerman.github.io/changelog/ (read 2026-10-28)
- omerbenamram/evtx, https://github.com/omerbenamram/evtx (`master` `1a99f28`, checked 2026-10-28; release v0.13.0, 2026-10-22)
- [MS-EVEN6]: EventLog Remoting Protocol Version 6.0, §2.2.3–2.2.4, §3.1.4.7.5
