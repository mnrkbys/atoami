# USN V4 test volume

NTFS metadata of a small test volume whose USN journal has range tracking on, used by `tests/test_usn_v4_volume.py` (docs/design/14-quality-and-ops.md 14.13, USN-041; ADR-0065).

- Built on Windows on 2026-10-16 with `make_usn_v4_volume.ps1`: an expandable 1 GiB VHDX with one NTFS partition, the USN journal created and range tracking turned on (chunk 16 KiB, file size threshold 1 MiB).
- The script then created, overwrote, extended and truncated a 64 MiB file (`big.bin`) and wrote a small file below the threshold (`small.bin`). `operations.csv` logs every operation with its UTC time, offset and length.
- `queryjournal_after.txt` is `fsutil usn queryjournal` after the operations.
- `$J`, `$LogFile`, `$MFT` and `$Boot` were read from the detached VHDX with dissect and gzip-compressed (`J.gz`, `LogFile.gz`, `MFT.gz`, `Boot.gz`). Tests decompress them into a temporary `ntfs_metadata_dir`.
