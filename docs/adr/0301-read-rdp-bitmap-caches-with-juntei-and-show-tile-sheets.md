# Read RDP Bitmap Caches With Juntei and Show Their Tiles as Sheets

- Status: Accepted
- Date: 2026-12-30
- Scope: new artifact type, capability and MCP tool, Windows extraction profile

## Context

A host used as an RDP client keeps fragments of the remote screen in `Cache????.bin` and `bcache*.bmc`. AtoAmi neither extracts nor reads them. Juntei 1.5.1 reads them; on an 83 MB cache it wrote 5,304 tiles (90 MB of BMP files and a 6 MB collage) in under two seconds. Only the `.bin` format was checked on a real sample. A tile carries no time and no destination.

## Decision

- Add the `rdp_cache_dir` type and the `rdp_cache_tiles` capability, one row per tile with Juntei's values.
- Keep the tiles as PNG sheets of 256, each in both horizontal orders (right to left and left to right), written with the standard library, and drop the BMP files and the collage.
- Add `read_rdp_cache_sheet`, which returns one sheet as standard MCP image content, right to left by default.
- Do not arrange tiles into screens. An arrangement is an inference; the extracted cache files can be given to an external tool.
- OCR is handled separately: an optional feature designed in its own change after this one.

## Alternatives Considered

- Keeping Juntei's collage only: one image of several thousand tiles is scaled down until a model cannot read it.
- Keeping a BMP per tile: thousands of files that repeat the pixels of the cache.
- Adding Pillow: a dependency for placing uncompressed bitmaps side by side.
- Bundling an assembler such as Puzzle Pieces: its result is inferred, it reads cache versions 1 and 6 only (the real sample is version 4), and fed with extracted tiles it placed 16% of them. RDPuzzle needs a separate licence for commercial use.
- One order only: on one real cache, large painted areas read on right to left and typed text left to right.

## Consequences

- Sheets are published per run and read only through committed rows, like the string tables of memory images.
- An 8-bit `.bmc` cache has no palette, so its colours may differ from the screen.
- The order of tiles is the order of storage, not a screen position; the reading-direction observation comes from a single host.
- AtoAmi returns images through MCP for the first time; a client that cannot show them still has the rows.
- A person can open the sheets or read them through the client.

## Revisit When

- A real `.bmc` sample or a cache from another host is available, or an assembler reads this format.

## References

- `docs/design/10-normalized-schema.md` 10.17
