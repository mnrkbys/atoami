# ADR-0030: Decode MAM-Compressed Prefetch Files with an In-House MS-XCA Decoder

- Status: Accepted
- Date: 2026-09-25
- Scope: `docs/design/10-normalized-schema.md`「DissectPrefetchRunner」「読めたところまで残す」, `docs/design/02-architecture.md`, `artifact_processor/runners/prefetch/_scca_reader.py`

## Context

DissectPrefetchRunner reads `.pf` files in-process (chapter 10). Since Windows 10, Prefetch files are stored compressed: an 8-byte `MAM\x04` header that records the decompressed size, followed by an LZXPRESS Huffman stream as specified in MS-XCA. The reader was built on dissect.cstruct for the structures and on dissect.util's `lzxpress_huffman.decompress` for the stream.

Checked against 512 Windows 11 Prefetch files, all of them compressed, 31 (6%) produced no row. Their decoded data was 1 to 4 bytes shorter than the size in the MAM header, and the reader treats a short decompression as a failure: a cut stream decodes to a prefix, and a prefix is not the file. libfwnt decodes all 512 to their full size, and what dissect.util produced for the 31 is an exact prefix of libfwnt's output.

The cause is where dissect.util stops. An MS-XCA decoder holds a 32-bit window of bits ahead of the code it is decoding and refills it 16 bits at a time. dissect.util ends when its read position reaches the end of the input. By then the last words of the stream are already in the window, and the codes they hold have not been decoded. Windows ends each stream with the end-of-data symbol and a flush. But its tables give frequent bytes, such as the zero byte of UTF-16 text, codes of a few bits, so the last word can still hold several data codes. MS-XCA, PECmd (which passes the output size to `RtlDecompressBufferEx`) and libfwnt all decode until the output reaches the stated size.

The test helper that synthesizes MAM files appended four zero bytes to every stream. That let dissect.util's loop run past the real end, so the defect never showed in the tests.

## Decision

**The reader decodes LZXPRESS Huffman itself, following MS-XCA 2.2.4, until the output reaches the size the MAM header states.** A stream that runs out before that is a failed decompression, as it was before, and the file produces no row. dissect.util's decoder is no longer used; dissect.cstruct still reads the structures.

The decoder is about a hundred lines: a 15-bit lookup table per 64 KiB block, the bit window, and the match lengths in their 4-bit, 8-bit, 16-bit and 32-bit forms. Its output is identical to libfwnt's for all 512 files, and it decodes their 62 MB in 9 seconds where dissect.util took 19.

## Alternatives Considered

### A. Keep dissect.util and pad its input with zero bytes

Rejected. A few zero bytes after the stream keep dissect.util's loop going past the real end, so the codes left in the window get decoded, and truncating to the stated size gives the right bytes. The test helper did exactly this. But:

- The padding is decoded as codes, and what zero bits decode to depends on each file's table. If the all-zero code is a match whose length continues in the byte stream, the decoder reads past the input and dissect.util fails with a `TypeError`. If the data ends exactly on a 64 KiB block boundary, the padding is read as the next block's code table, which is too short, and dissect.util fails with a `ValueError`. Either way a valid file is rejected, and which files are affected cannot be known before decoding them.
- How much padding is enough depends on how far ahead dissect.util reads. That is an internal detail its interface does not promise.
- It fixes only the ending. dissect.util has no 32-bit match length. It takes the 16-bit zero that announces one as a length of zero and emits three bytes where there should be more than 65,000, without an error. None of the 512 samples uses that form, but the format allows it.

### B. Depend on libfwnt (`libfwnt-python`)

Rejected. It decodes correctly, and it is what the decoder was verified against. But it is a C extension, a compiled dependency added for one function. The project otherwise reads Windows artifacts with pure-Python dissect packages on both platforms, and the decoder the format needs is short and fully specified.

### C. Have dissect.util fixed upstream and wait for the release

Not chosen as the fix. The defect belongs to dissect.util too, and whether to report it to fox-it/dissect.util is left to the project's owner. But the runner reads evidence now, and 6% of current Windows 11 Prefetch files silently missing from the timeline is not something to leave in place until an upstream release.

## Consequences

### Positive

- All 512 sample files decode and produce rows, where 481 did before.
- Decoding stops where the format says it stops, so whether a file reads no longer depends on how its stream happens to end.
- Decoding is about twice as fast on the samples.

### Negative

- The project maintains a decompressor. Its tests encode data with an MS-XCA encoder in the test helper, which was checked once against libfwnt. libfwnt is not part of the test suite.
- The helper's encoder uses one fixed code table, with a one-bit code for the zero byte, not tables computed from symbol counts as Windows does. The tests reproduce the failing kind of stream ending, not every table Windows can produce.

## Revisit When

dissect.util decodes to a stated output size and supports the 32-bit match length. Its decoder could then replace this one. Or decoding becomes a noticeable share of analysis time on large Prefetch sets.

## References

- [MS-XCA] Xpress Compression Algorithm, 2.2.4 "LZ77+Huffman Decompression Algorithm Details"
- libscca, "Windows Prefetch File (PF) format", section "Compressed Prefetch file - MAM file format"
- `docs/design/10-normalized-schema.md`「DissectPrefetchRunner」「読めたところまで残す」
- `docs/design/08-runner-contract.md`「外部プロセスを持たないRunnerのraw出力規約」
