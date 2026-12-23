# ADR-0233: Return the Rich Header, the Data Directories and the Certificates of a PE

- Status: Accepted
- Date: 2026-12-02
- Scope: `docs/mcp/06-evidence-access.md`「ツールの出力を行にする規則」「PEの情報（`yara_x.pe_*`）」, `docs/mcp/07-tool-catalog.md`「`start_adhoc_analysis`」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` AHM-019・FTL-018

## Context

ADR-0169 added seven `yara_x.pe_*` tools, each a table of `yr dump --module pe`'s output. `docs/design/12-open-issues.md` listed what `yr` prints but no tool returned: the Rich header, the data directories, the certificate chains and the countersignatures of a signature, and the .NET module (`yr dump --module dotnet`). Chapter 6 kept a rule that anything nested deeper than an array of small values (the certificate chain was the example) is not returned and only counted, and said the .NET module is not covered.

Detect It Easy does not take their place. Run on the same files (`cmd.exe`, a signed .NET DLL, a MinGW PE), `diec` 4.0.0 gives verdicts drawn from these structures (`Compiler: Microsoft Visual C/C++ (19.38.33145)`, `Tool: Microsoft Visual Studio (2022, 17.8)`, `Sign tool: Windows Authenticode (2.0)`, the names of the main .NET libraries), but not the structures: not the Rich header's entries, not the data directories, not the certificates. Its `-i` gives eleven values of file information and `-w` lists no structure beyond information, hashes, entropy and a format check.

What `yr` 1.25.0 prints for them:

- `rich_signature`: `offset`, `length`, `key`, `raw_data` and `clear_data` (base64) and `tools`, a list of `{toolid, version, times}` (11 entries for `cmd.exe`). A PE without a Rich header (the MinGW one) has no `rich_signature` key.
- `data_directories`: a list of `{virtual_address, size}`, 16 entries for each PE tried, by position only.
- Each element of `signatures`: `certificates` (every certificate in the signature, 5 for the .NET DLL), `signer_info.chain` (the signer's chain, 2) and `countersignatures`, each with `verified`, `sign_time`, `digest`, `digest_alg` and its own `chain` (3). Every certificate has `issuer`, `subject`, `thumbprint`, `version`, `algorithm`, `algorithm_oid`, `serial`, `not_before` and `not_after`. In the DLL tried, the certificates of the two chains are the five of `certificates`, but a signature can carry certificates that are in no chain.

## Decision

1. Four tools are added, each one table of the same `yr dump --module pe` run, named after `yr`'s keys like the seven before them:
   - `yara_x.pe_rich_signature`: one row per entry of `tools`, with `index` (its position), `toolid`, `version` and `times`, and the header's `offset`, `length` and `key` repeated on each row. A PE without a Rich header gives no rows.
   - `yara_x.pe_data_directories`: one row per entry, with `index`, `name`, `virtual_address` and `size`.
   - `yara_x.pe_certificates`: one row per certificate per place it appears, with `signature_index` (the position of its signature, the same as the row number of `yara_x.pe_signatures` for the same file), `source` (`certificates`, `signer_info.chain` or `countersignatures.chain`), `countersignature_index` (for `countersignatures.chain` only), `index` (its position in that list) and the certificate's own values.
   - `yara_x.pe_countersignatures`: one row per countersignature, with `signature_index`, `index`, `verified`, `sign_time`, `digest` and `digest_alg`.
2. `name` of a data directory is the PE format's constant for its position with the `IMAGE_DIRECTORY_ENTRY_` prefix removed, written in PascalCase by our vocabulary rule (`Export`, `Import`, ..., `ComDescriptor`). Position 15, which has no constant, and any position past it have no `name`. The `virtual_address` of `Security` (4) is, by the PE format, the file offset of the certificate table and not an RVA; chapter 6 says so.
3. Values `yr` prints as base64 bytes with no text meaning are not returned: `raw_data` and `clear_data` of the Rich header. `raw_data` is the file's bytes at `offset` for `length`, readable with `read_evidence_file`; `clear_data` is those bytes XORed with `key`.
4. Chapter 6's rule for deeper nesting keeps its default (not returned, only counted; capa's match tree stays in `output.json`), with one addition: nesting chosen for return, the certificate chains here, is a table of its own, each row carrying the position of the item it belongs to.
5. The .NET module stays out. Its useful parts are six or so more tables (the module, assembly references, classes, methods, resources, user strings), and ADR-0173 shrank the discovery responses that would list them.

## Alternatives Considered

- **Return the certificate chains inside the `yara_x.pe_signatures` row as JSON text.** One row per signature would keep the tool count, but a `where` could not select a certificate by its subject or validity, and the value would be the deep nesting the row rule avoids.
- **Return only `certificates`, or only the two chains.** The chains alone lose certificates a signature carries outside them; `certificates` alone loses which certificate signs the file and which signs the timestamp, and in what order.
- **Leave `name` out of the data directories.** `yr` gives positions only, and the reader would need the PE format's table to read the rows. The names are fixed by the format, so adding them interprets nothing.
- **Return the Rich header's bytes as hexadecimal text.** The entries already carry their content, and the bytes are reachable by `offset` and `length`.
- **Take the structures from Detect It Easy.** It prints verdicts, not structures (Context).
- **Add the .NET module now.** No investigation has yet asked for it; see Revisit When.

## Consequences

- `start_adhoc_analysis` accepts 38 `tool` values (the `yara_x.pe_*` group goes from 7 to 11); `tools/list` still has 24 tools.
- The Rich header's entries are returned raw; turning a `toolid` into a product name is left to the reader, as Detect It Easy's verdict already does.
- `subject` and `issuer` of a certificate come from the evidence and are marked as such.
- `verified` means two things: on a signature, `yr` matched it against the file's digest; on a countersignature, `yr` verified the countersignature against the signature it signs, which says nothing about the file. Changing the signed bytes of a signed DLL turned the first `false` and left the second `true` (yr 1.25.0); chapter 6 says so.

## Revisit When

- An investigation of a .NET sample needs its assemblies, classes or user strings and cannot get them from the strings tools.

## References

- ADR-0169
- ADR-0173
- ADR-0181
