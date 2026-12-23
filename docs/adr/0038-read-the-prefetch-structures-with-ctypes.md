# ADR-0038: Read the Prefetch Structures with ctypes

- Status: Accepted
- Date: 2026-09-28
- Scope: `docs/design/02-architecture.md`, `artifact_processor/runners/prefetch/_scca_reader.py`

## Context

`SccaPrefetchRunner` reads `.pf` files in-process (chapter 10). Its reader, `_scca_reader.py`, is the only module in the project that knows the format. Since ADR-0030 it decodes MAM compression itself, and it reads the variable-length parts itself: the filename strings, the volume entries and the directory strings. What it still took from a library was the unpacking of seven fixed-layout structures: `MAM_HEADER`, `SCCA_HEADER`, the file information blocks of versions 17, 23, 26 and 30 variant 2, and `VOLUME_ENTRY`. It also read one bare `uint32`, the metrics offset that tells version 30's two layouts apart. They were declared in C syntax and unpacked with dissect.cstruct.

This module is the only place in the project that uses dissect.cstruct. The project does not depend on it directly. It arrives with `dissect.target`, which requires `dissect.cstruct>=4,<5`. Development releases of dissect.cstruct 5.0 are published (`5.0.dev9` at the time of writing), and a major version may change the API the reader calls. The reader would then break when `dissect.target` moves to 5, through a dependency the project never chose.

The structures themselves are plain. All fields are little-endian 32-bit and 64-bit integers, plus fixed-size byte arrays and one array of 64-bit FILETIMEs per block. There are no unions, bit fields or variable-length members.

## Decision

**The reader declares the seven structures as `ctypes.LittleEndianStructure` subclasses and reads them with `from_buffer_copy`.** Each has `_pack_ = 1` and names its fields in `_fields_`, in the file's order. The nine fields every file information block starts with are declared once and shared. The version 30 metrics offset is a one-field structure of its own.

Two details keep the results as they were:

- Byte fields (`signature`, `executable_name` and the `unknown` gaps) are `c_ubyte` arrays, not `c_char` arrays. ctypes returns a `c_char` array as a string cut at its first NUL, and the UTF-16 executable name has a NUL in nearly every character. The reader takes `bytes()` of the array and applies its own NUL handling, as before.
- ctypes raises `ValueError` on a buffer shorter than the structure, where dissect.cstruct raised `EOFError`. The reader checks the length before unpacking and raises its own `PrefetchReadError`, with the same message as before.

Nothing outside `_scca_reader.py` changes.

## Alternatives Considered

### A. Keep dissect.cstruct

Rejected. It works today, and the C-syntax declarations read well. But the reader would stay tied to the API of a package the project does not declare, with a new major version already in development. What the reader uses from it, fixed-layout unpacking by field name, is also in the standard library.

### B. The `struct` module

Rejected. It adds no dependency, and it is the obvious tool for a single record. But its format strings are positional (`"<4sIII60sII"`), so field names would have to be kept in a separate list, and array fields come back flattened into the tuple. For seven structures that share a nine-field head and carry arrays, the declarations would no longer show the layout they describe. That is the one thing a reader of this module needs to check against libscca's notes.

### C. construct

Rejected. It is declarative and names every field, and it could express more of the format than the fixed part. But it is a new third-party dependency, added to replace one that the project is trying not to rely on for this. It would also go unused beyond seven fixed structures, because the variable-length parts are read by hand on purpose (the partial-reading rules of chapter 10「読めたところまで残す」).

### D. cstruct (the `cstruct` package on PyPI)

Rejected. It keeps the C-syntax declarations almost unchanged, so the diff would be smallest. But it trades one third-party dependency for another, with a smaller user base and no other use in the project.

### E. Kaitai Struct

Rejected. A `.ksy` description can cover the whole format, variable-length parts included. But it needs the Kaitai compiler, a Java program, to generate Python code, which would then be kept in the repository. The `kaitaistruct` runtime would become a dependency. And the generated parser reads the file as the description says, while this reader deliberately keeps whatever can be read when a later part is cut or corrupt. That rule would have to be rebuilt around the generated code.

## Consequences

### Positive

- The reader no longer imports dissect.cstruct. Its fixed structures depend only on the standard library.
- Field offsets and sizes can be inspected (`sizeof`, `<Struct>.<field>.offset`). They were checked against the dissect.cstruct declarations and match field by field.
- On the 512 Windows 11 samples, every `ParsedPrefetch`, every normalized row and every raw output line is the same as before. Each file was also cut at 16 lengths, both as stored and decompressed, and the result for each of those 16,384 inputs is the same too, error messages included. Unpacking the structures of the 512 decompressed files takes 21 ms instead of 27 ms. Whole-file reading is unchanged at about 6 seconds, almost all of it MAM decoding.

### Negative

- ctypes is mainly a foreign-function interface. Using it as a parser brings two traps that the declarations have to avoid: `c_char` arrays that stop at NUL, and short buffers that raise `ValueError`. Both are handled in the reader and described there. A new structure added carelessly could hit either again.
- The message for a buffer that ends early still reads `... unreadable: EOFError`, so raw output keeps its wording. No `EOFError` is raised any more.

## Revisit When

The reader has to handle structures that ctypes expresses badly: unions chosen by a tag, bit fields, or variable-length members inside the fixed part. Or the project takes on a structure-parsing library for other formats. The Prefetch reader should then use the same library.

## References

- ADR-0030: Decode MAM-Compressed Prefetch Files with an In-House MS-XCA Decoder (at the time, the structures were still read with dissect.cstruct)
- libscca, "Windows Prefetch File (PF) format"
- `docs/design/10-normalized-schema.md`「SccaPrefetchRunner」「読めたところまで残す」
- Python documentation, `ctypes` — "Structures and unions", "Structure/union alignment and byte order"
