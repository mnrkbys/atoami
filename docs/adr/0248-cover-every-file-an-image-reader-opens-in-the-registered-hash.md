# ADR-0248: Cover Every File an Image Reader Opens in the Registered Hash

- Status: Accepted
- Date: 2026-12-11
- Scope: `docs/design/03-data-model.md`「ディスクイメージの登録値」, `docs/design/04-case-artifact-management.md`, `docs/design/15-disk-image-extraction.md`, `artifact_processor/core/image_files.py`, `artifact_processor/core/case.py`, `artifact_processor/core/integrity.py`, `artifact_processor/extract/image_source.py`

## Context

A `disk_image` is registered by one path, and ADR-0002 decided that `extract` verifies the registered hash of that artifact before it reads the image. The hash was the sha256 of the one registered file. A reader may open more than that file: the later segments of an E01 (`.E02`...), the `.002` of a split raw image, the extents of a VMDK, the backing file of a qcow2. A test on scratch copies (an E01 of 2.5 GB + 2.3 GB, a split raw image, a VMDK with two flat extents, a qcow2 with a backing file) changed one byte in a file other than the registered one: `verify_artifact_integrity` passed, `E_INPUT_HASH_MISMATCH` was not raised, and the reader opened the changed file. ADR-0002's guarantee ("a runner or extractor must not silently process bytes that differ from the hash recorded in the case definition") did not hold for a multi-file image.

The real IR05 image (a monolithic sparse VMDK, no parent) is a single file and is not affected.

## Decision

**The registered hash of a `disk_image` covers every file the image reader opens.**

- The set of files is asked of the reader: the files opened for reading, in the calling thread, while `dissect.target` opens the image (an audit hook on the `open` event). An open made from inside an import is ignored, by where it was asked from and not by where the file is stored, so an image kept beside the interpreter keeps all of its members. A `..` in an opened name is kept and no link is followed, since the operating system resolves a link before the `..` after it. The registered path must be among them. No per-format naming rule is kept.
- The registered path and the name the reader resolves it to (when the registered path is reached through a link and the reader reopens the same file under the resolved name, after the format detection) are one member, named as registered. Nothing else is merged: two segment names that lead to one file (hard links, a symlink to another segment) are two members, because the reader reads both. Where the two cannot be told apart (the registered path is reached through a link and two other names lead to the same file) the image is refused. The comparison with the verified set derives the members the same way on both sides.
- An image whose set is the registered path alone is recorded by that file's sha256, as before; no case needs registering again for it. An image of several files is recorded by the fold `sha256("IMG\0" + for each file, in key order: key + "\0FILE\0" + sha256)`. A key is the path relative to the registered path's directory when inside it, else the absolute path, `/`-separated.
- The per-file hashes of an image of several files are kept in the ADR-0041 table (`integrity/<host_id>/<artifact_id>.json`, with `fold: "image"`), written when a verification matches the recorded hash, and trusted only if its entries fold back to it. A mismatch names the changed file; a missing file is `E_INPUT_NOT_FOUND`. `add-artifact` and `replace-artifact` write it from the measurement the registration already made (the image is not read twice), so a missing or changed member is named before any verification; `create-case` does not, and the first verification writes it. A failed verification keeps the table. A preview writes nothing.
- Registration refuses an image the reader cannot open (`E_IMAGE_UNSUPPORTED_CONTAINER`, `E_IMAGE_OPEN_FAILED`), since a registered value narrower than what the reader reads is the gap this ADR closes.
- `extract` passes the set it verified to `open_image`, which compares it with the files the reader actually opens and stops with `E_INPUT_HASH_MISMATCH` for any file outside it (a segment added after the verification) and for any verified file the reader no longer opens (a segment removed). The covered range and the read range are the same at the moment of reading.
- `replace-artifact` checks every file of the new image, not only its path, against what the replacement deletes.
- An image of several files registered before this ADR carries the hash of its first file alone and no longer verifies. It is registered again; there is no compatibility layer (the product is unreleased).

This amends ADR-0002's registration and extract-verification decisions for `disk_image`. ADR-0002 keeps `Accepted` and its text, as ADR-0041 did.

## Alternatives Considered

### A. Per-format resolvers

Rejected. Keeping the naming rules of E01, split raw, VMDK (extents and parent), VHDX and qcow2 repeats what the reader does; any difference between the two is a silent narrowing of the covered range, which is the defect being fixed.

### B. The user lists every file at registration

Rejected. It leaves the omission to the operator, which is what a verification is there to prevent.

### C. One digest over the concatenated bytes

Rejected. It depends on an order, cannot name the file that changed, and cannot be computed per file.

### D. Per-file records in `case.yaml`

Rejected, for the reason ADR-0041 rejected it for directories: `case.yaml` is read by every command, and an E01 of a terabyte has hundreds of segments.

## Consequences

### Positive

- A change to any file the reader reads is caught, and named.
- Images of one file are unaffected; the rule follows the reader as formats change.
- The per-file hashes can carry the attributes that a later reuse of a verification needs (ADR-0249).

### Negative

- Registration opens the image (about 0.9 s on the 24.4 GB VMDK) and refuses one that cannot be opened.
- The set is whatever the reader opens during construction; a reader that opened a file later would escape it. The extractor's own check at `open_image` closes this for files opened while the volumes are discovered.
- An audit hook is process-wide (installed once, active for the recording thread only).
- A multi-file image registered earlier must be registered again.

## Revisit When

`dissect.target` opens image files after the container is constructed, or another reader is used for `disk_image`.

## References

- [ADR-0002: Artifact Integrity Verification Timing](0002-artifact-integrity-verification-timing.md)
- [ADR-0041: Narrow Evidence-Read Verification to the File Read](0041-narrow-evidence-read-verification-to-the-file-read.md)
- `docs/design/03-data-model.md`「ディスクイメージの登録値」
