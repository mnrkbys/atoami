# Parse Task Definitions, Defender Logs and PowerShell History With Juntei

- Status: Accepted
- Date: 2026-12-29
- Scope: tool setup, new artifact types and capabilities, Windows extraction profile

## Context

AtoAmi reads neither task definition files, Defender logs nor PSReadLine history. Triage collectors and disk images both hold them. Juntei 1.5.1 parses all three from single files or directories and ran offline on two hosts' output.

## Decision

- Run Juntei as a separate program through `parse-file`. Pin its version and SHA-256 in tool setup. It is licensed under RPL-1.5: do not redistribute it or copy its code or definitions.
- Add three artifact types and capabilities, so that the disk image profiles (and collections read through them) pick the files up.
- Store the tool's values as they are. Do not convert a time without a zone, and do not store the history file's modification time.
- Leave Defender detection history, quarantine and PowerShell transcripts out.

## Alternatives Considered

- Own parsers: more code for formats a maintained tool already reads.
- `auto-parse` or the persistence hunter: they cover artifacts AtoAmi already parses and add the tool's own judgments.
- One capability for all three: the records share almost no columns.

## Consequences

- One more external tool to install and update.
- `.job` files and PowerShell history are not yet checked against real samples.

## Revisit When

- Real samples of detection history, quarantine or `.job` files are available.

## References

- `docs/design/10-normalized-schema.md` 10.13
