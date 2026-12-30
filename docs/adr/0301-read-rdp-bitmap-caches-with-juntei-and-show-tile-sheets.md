# Read RDP Bitmap Caches With Juntei and Show Their Tiles as Sheets

- Status: Proposed
- Date: 2026-12-30
- Scope: new artifact type, capability and MCP tool, Windows extraction profile

## Context

A host used as an RDP client keeps fragments of the remote screen in `Cache????.bin` and `bcache*.bmc`. AtoAmi neither extracts nor reads them. Juntei 1.5.1 reads them; on an 83 MB cache it wrote 5,304 tiles (90 MB of BMP files and a 6 MB collage) in under two seconds. Only the `.bin` format was checked on a real sample. A tile carries no time and no destination.

## Decision

- Add the `rdp_cache_dir` type and the `rdp_cache_tiles` capability, one row per tile with Juntei's values.
- Keep the tiles as PNG sheets of 256, written with the standard library, and drop the BMP files and the collage.
- Add `read_rdp_cache_sheet`, which returns one sheet as standard MCP image content.
- Do not arrange tiles into screens. An arrangement is an inference; the extracted cache files can be given to an external tool.
- No OCR for now.

## Alternatives Considered

- Keeping Juntei's collage only: one image of several thousand tiles is scaled down until a model cannot read it.
- Keeping a BMP per tile: thousands of files that repeat the pixels of the cache.
- Adding Pillow: a dependency for placing uncompressed bitmaps side by side.
- Bundling an assembler such as Puzzle Pieces: its result is inferred. RDPuzzle needs a separate licence for commercial use.
- OCR: fragments of 64 pixels give little readable text.

## Consequences

- AtoAmi returns images through MCP for the first time; a client that cannot show them still has the rows.
- A person can open the sheets or read them through the client.

## Revisit When

- A real `.bmc` sample is available, or an assembler has been tried on real tiles.

## References

- `docs/design/10-normalized-schema.md` 10.17
