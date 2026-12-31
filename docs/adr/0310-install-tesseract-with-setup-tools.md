# Install Tesseract With setup-tools

- Status: Accepted
- Date: 2026-12-31
- Scope: setup-tools, `rdp_cache_text` requirements

## Context

[ADR-0303](0303-read-text-from-rdp-cache-sheets-with-tesseract.md) left Tesseract and its language data to the user, partly because there was no official binary to pin. That is no longer true for Windows: upstream publishes an x64 installer (unsigned, with a SHA-256) on its GitHub releases. Linux still has no official binary; upstream's installation guide points to AlexanderP/tesseract-appimage, a distribution by one person that carries its own glibc and loader and shows no licence of its own. Releases up to 5.5.4 have advisories for memory errors on crafted input, 5.5.6 fixed more of them, and OCR reads images made from evidence.

## Decision

- `setup-tools` installs `tesseract` on Windows x64 (upstream's installer) and Linux x86_64 (the AppImage), with English and Japanese `tessdata_fast` 4.1.0, all pinned in the lock by SHA-256. It is part of `--all`, like every other tool. Tesseract stays optional for `run`.
- Nothing is installed or mounted: the Linux image is read with `dissect.squashfs`, already a dependency; the Windows installer is unpacked with the 7-Zip the lock pins, fetched into a temporary directory, so the tool needs no other tool installed first.
- Only the OCR program, its libraries, the licence files and the two languages are placed; the training programs are not.
- The design says that the Linux build is not an official one and recommends 5.5.6 or later for a Tesseract the user installs.

## Verification

- Linux x86_64 (WSL2): the AppImage of 5.5.6 was unpacked by the handler, started (`--version`, `--list-langs`) and read a small image with each language, without a network.
- On the RDP bitmap cache of one public image, 5.5.6 read 21 of 26 expected lines in 121 s (7,955 rows) and 5.5.0 read 22 in 128 s (7,883 rows), with mean confidence 71.0 and 71.4. One image and one cache: close enough to take the release with the fixes.
- Windows: the GitHub workflow installed it and read the small image.

## Alternatives Considered

- Running the Windows installer: it changes the host and needs privileges.
- Unpacking the AppImage with 7-Zip or by running it: the first adds a dependency on another tool, the second runs the download before anything is placed.
- Using `tools.sevenzip` on Windows: it makes `tesseract` depend on the order of installation and on a path the user may have pointed elsewhere.
- conda-forge (about 180 MB with its dependencies) and the `tesseract-bin` package on PyPI (no mention in upstream's guide).
- Building it ourselves: a build and a distribution to maintain.

## Consequences

- The Linux binary and its libraries come from a person, not from upstream; the lock fixes their bytes but says nothing of how they were built.
- Libraries bundled with either distribution get no updates from the OS; an update is a new pin.
- `setup-tools` replaces a `tools.tesseract` the user wrote when this tool is installed, as it does for other tools.
- Other platforms keep the Tesseract the user installs.

## Revisit When

- Upstream publishes a Linux binary.

## References

- `docs/design/11-entrypoints.md`「Tesseractの導入」, `docs/design/10-normalized-schema.md` 10.19
