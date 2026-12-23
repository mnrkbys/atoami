# ADR-0181: Read Bytes as a Hexdump, Count FLOSS Strings' Characters, and Say That `yr` Reads the File Layout

- Status: Accepted
- Date: 2026-11-18
- Scope: `docs/mcp/06-evidence-access.md`「判定結果ごとに行える操作」「`read_evidence_file`」「PEの情報（`yara_x.pe_*`）」「FLOSS」「上限」, `docs/mcp/07-tool-catalog.md`「`read_evidence_file`」, `docs/design/05-configuration.md`, `docs/design/14-quality-and-ops.md` KIND-028・FTL-017, `docs/design/12-open-issues.md`

## Context

The tool feedback of the GUIDE-006 runs of 2026-11-16 to 18 asked for three things this ADR covers:

- **Reading bytes as text.** Agents read XOR-hidden configuration and code as `encoding: "hex"` and turned it back into characters by hand (two runs asked for a view with the printable characters beside the bytes).
- **Shorter FLOSS results.** `floss.strings` returns thousands of short strings; the agents could narrow them only by `offset` (two runs).
- **Empty PE tables.** `yara_x.pe_imports` and `pe_exports` returned no rows for a DLL written out by `windows.vadinfo.VadInfo`, and the agents could not tell "none" from "not readable" (five runs). The guide already says to write out an `image`-layout row with `windows.pedump.PEDump`, but the agents reached for `VadInfo` first.

A fourth item, telling a page that was not in memory from a page of zeros in a written-out region, is recorded in `docs/design/12-open-issues.md` and not decided here.

## Decision

1. `read_evidence_file` takes `encoding: "hexdump"`: one line per 16 bytes, the file offset in 16 hexadecimal digits, the bytes in hexadecimal, and the printable ASCII characters (0x20 to 0x7E, others `.`). It is allowed wherever `hex` is, and is bounded by a new limit, `mcp.evidence_access.max_hexdump_bytes` (16 KiB by default, since a line is about 78 characters for 16 bytes).
2. `floss.strings` gains `length`, the number of code points of `string`, so `where` can drop short strings.
3. The `yara_x.pe_*` section and the `args` description of `start_adhoc_analysis` say that `yr` reads the file layout, that a region written out as it lay in memory can give no imports, exports or resources, and that a row whose `layout` is `image` is to be written out with `windows.pedump.PEDump`. The server does not judge the layout.

## Alternatives Considered

- **Run CyberChef from `read_evidence_file`** (a `recipe` applied to the range read). It would also decrypt, but the only need seen is the view, and a transforming read tool raises questions this does not need to answer: results that are not kept, an allowlist of operations, output that grows on decompression. The user chose to take CyberChef up when something beyond a hexdump is asked of the read tool.
- **A hexdump under the `hex` limit (64 KiB).** A call that leaves out `length` would return about 320 KB of text.
- **Warn when a PE looks like it is in the memory layout.** That is a judgement about the bytes, which the server does not make; the reading belongs in the description and the guide.

## Consequences

- `read_evidence_file`'s `encoding` has three values. `hex` is unchanged.
- `floss.strings` rows carry one more integer column.

## References

- ADR-0169
- ADR-0173
