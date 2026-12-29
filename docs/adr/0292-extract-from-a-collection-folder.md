# Extract From a Collection Folder With the Disk Image Profiles

- Status: Accepted
- Date: 2026-12-29
- Scope: `collection_dir` artifact type, `extract`, collection layouts

## Context

Triage collectors write many kinds of files into one folder, keeping the original path below a folder per drive. Registering such output meant one `add-artifact` per artifact type, with the user translating the collector's layout: stream names, escaped characters and drive folders. Directly registered files also have no recorded origin, so MCP could only offer `$MFT` candidates as `same_host_unverified`.

## Decision

- Register the folder as a new container type, `collection_dir`, and let `extract` treat each drive folder as a volume, applying the same extraction profiles as for a disk image.
- Describe collector differences in a small collection layout (detection, volume folders, record reader). The original path of each file comes from the collector records, not from the output file name. Do not keep a per-collector list of artifacts.
- Copy the matched files into `extracted/`. Read the rest in place as evidence files.
- Report a missing target as not collected, never as absent from the host.
- Ship only the Kumade layout for extracted folders. Reject folders no layout recognizes.
- Read collector output only. No code or definitions from Kumade (RPL-1.5) are included.

## Alternatives Considered

- A new command: the same processing under another name, with provenance rebuilt from scratch.
- Decoding output names (for example `%25`): it loses files the collector stored under shortened names.
- A generator for `add-artifact-batch`: it points at the original files, so it cannot fix stream placement or names, and records no `derived_from`.
- A table mapping collector target categories to artifact types: it duplicates the extraction profiles and has to follow every collector release.
- Reading the collection in place without copies: runners expect one directory per artifact type with the original names.

## Consequences

- A target added to an extraction profile is also taken from a collection that has the file.
- Extracted files take disk space in addition to the collection.
- Files without a usable record are not extracted.
- Original MFT sequence numbers and, for some inputs, record numbers are unknown; matching then uses paths.
- Absence of records from a collection is weaker evidence than from a disk image.

## Revisit When

- Real samples of KAPE output, container outputs (ZIP, VHDX, E01) or snapshot generations are available.

## References

- `docs/design/15-disk-image-extraction.md` 15.13
