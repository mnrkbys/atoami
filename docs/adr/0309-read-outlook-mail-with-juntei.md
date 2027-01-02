# ADR-0309: Read Outlook Mail With Juntei

## Status

Accepted. Points 1 to 4 and 6 are implemented; the attachment derivation of point 5 is not yet.

## Context

AtoAmi reads no mail, so it cannot answer who sent what to whom and when, which insider investigations need. Juntei 1.5.1, already installed for other artifacts, reads PST, OST, MSG and OFT files. On the OST of the NIST CFReDS Data Leakage Case it matched 11 of the 12 messages of the official answers; the twelfth is recovered from unallocated space.

## Decision

Design: `docs/design/10-normalized-schema.md` 10.23.

1. Call `juntei parse-file outlook` as a separate program; copy none of its code or definitions.
2. A new artifact type for PST and OST files, extracted from the usual Outlook folders. Thunderbird is out of scope.
3. Every item becomes rows, whatever its class, with one row per time (submitted, delivered, created). Recipients are columns of the item; attachments are their own capability with name, size and SHA-256.
4. Store only the `BodyPreview` Juntei writes (256 characters).
5. Attachment content is written only when asked for, through an ad-hoc derivation into `derived_files`. Juntei cannot select one attachment, so the job writes one store's attachments to a private temporary directory, publishes only the file whose SHA-256 was asked for, and removes the rest.
6. Unreadable files become warnings, from Juntei's messages and the `Problems` count.

The user approved points 2 to 5 as written.

With point 4 the body is mostly not available, which the design and, once implemented, the MCP guide say. Text from HTML bodies is to be asked of Juntei rather than converted in AtoAmi. On the NIST OST only 1 of the 14 `IPM.Note` items has a `BodyPreview`: the bodies are in `PidTagHtml` (0x1013, 10 items), compressed RTF (0x1009, 3) and plain text (0x1000, 1). HTML is Outlook's default today. Juntei writes the HTML as bytes with `--properties`, cut at 4,096 bytes, and does not turn it into text. A preview taken from the HTML would be AtoAmi's own conversion, and most of the 4,096 bytes of an Outlook body can be styles before any text.

HTML is never rendered or stored; only text is kept, which can still hold strings such as `<script>`, so whoever displays it escapes it. Attachments and links are not opened.

## Alternatives Considered

- **Our own PST/OST parser, or another library.** Not chosen: the existing tool already gives the rows the questions need.
- **Store full bodies** (`--properties`). Text search and the IOC search would cover whole messages, and the investigator would not have to go back to the file. The result store, the query responses given to the AI agent and reports would then hold far more personal and confidential text, and the output grows (1.2 MB of properties from the 16.8 MB sample). HTML bodies are cut at 4,096 bytes even then.
- **Store no body at all.** Least exposure, but a message with an empty or vague subject cannot be told apart.
- **Extract every attachment at analysis.** Puts possible malware and more personal data into every case.

## Consequences

- Subjects, addresses, names and body previews reach the MCP client. Mail samples are not put into the repository, tests or documents; only counts are.
- Juntei's RPL-1.5 terms apply as for its other uses.
- Deleted items outside every folder are not recovered.
