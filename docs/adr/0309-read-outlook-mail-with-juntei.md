# ADR-0309: Read Outlook Mail With Juntei

## Status

Proposed (draft; nothing is implemented)

## Context

AtoAmi reads no mail, so it cannot answer who sent what to whom and when, which insider investigations need. Juntei 1.5.1, already installed for other artifacts, reads PST, OST, MSG and OFT files. On the OST of the NIST CFReDS Data Leakage Case it matched 11 of the 12 messages of the official answers; the twelfth is recovered from unallocated space.

## Decision

Design: `docs/design/10-normalized-schema.md` 10.23.

1. Call `juntei parse-file outlook` as a separate program; copy none of its code or definitions.
2. A new artifact type for PST and OST files, extracted from the usual Outlook folders. Thunderbird is out of scope.
3. Every item becomes rows, whatever its class, with one row per time (submitted, delivered, created). Recipients are columns of the item; attachments are their own capability with name, size and SHA-256.
4. Store the 256-character body preview only.
5. Attachment content is written only when asked for, through an ad-hoc derivation into `derived_files`.
6. Unreadable files become warnings, from Juntei's messages and the `Problems` count.

Points 2 to 5 wait for the user's decision.

## Alternatives Considered

- **Our own PST/OST parser, or another library.** Not chosen: the existing tool already gives the rows the questions need.
- **Store full bodies** (`--properties`). Text search and the IOC search would cover whole messages, and the investigator would not have to go back to the file. The result store, the query responses given to the AI agent and reports would then hold far more personal and confidential text, and the output grows (1.2 MB of properties from the 16.8 MB sample). HTML bodies are cut at 4,096 bytes even then.
- **Store no body at all.** Least exposure, but a message with an empty or vague subject cannot be told apart.
- **Extract every attachment at analysis.** Puts possible malware and more personal data into every case.

## Consequences

- Subjects, addresses, names and body previews reach the MCP client. Mail samples are not put into the repository, tests or documents; only counts are.
- Juntei's RPL-1.5 terms apply as for its other uses.
- Deleted items outside every folder are not recovered.
