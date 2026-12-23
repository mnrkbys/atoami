# ADR-0224: List and Extract Archives with 7-Zip, Writing the Files Ourselves

- Status: Accepted
- Date: 2026-11-29
- Scope: `docs/mcp/06-evidence-access.md`, `docs/mcp/03-error-model.md`, `docs/mcp/07-tool-catalog.md`, `docs/design/05-configuration.md`, `docs/design/09-result-store.md`, `docs/design/11-entrypoints.md`, `docs/design/14-quality-and-ops.md`

## Context

An archive on a disk can be opened only through `cyberchef.bake` (ADR-0183). CyberChef passes names and contents alone, so times, attributes and links are lost, `Untar` truncates long paths, and 7z, RAR and CAB cannot be read. The user decided to add 7-Zip as ad-hoc file tools (2026-11-29): listing as an analysis and extraction as a derivation, one archive file as input, nested archives one level at a time, split archives left out, and times and attributes kept in the columns of the result.

7-Zip 26.06 for Linux x86_64 was run on generated and crafted archives before the design was fixed:

- Without `-p`, it reads the password from standard input when it needs one, and the output of `x -so` stays clean. An empty line makes it fail instead of waiting.
- `x -o` rewrites unsafe names and creates symbolic links itself.
- `x -so` writes the contents of the items one after another with no separator. A failed item may contribute fewer bytes than listed, or none.
- A file that is one volume of a split archive makes it read the other volumes beside it.
- `-slt` replaces a newline in an item's value with `_`; the comment of the whole archive is printed over several lines.
- `-slmu` prints UTC, but a ZIP entry that holds only a DOS time is converted with the time zone of the host.
- A name that is not UTF-8 is printed as its raw bytes on Linux.
- A name given to select an item also selects every item below `<name>/`, and a name rewritten in another encoding selects nothing while 7-Zip exits with 0.

## Decision

1. Two tools, `sevenzip.list` and `sevenzip.extract`, installed by `setup-tools` as tool `sevenzip` with the version and SHA-256 pinned (ADR-0045), on Linux x64 (`7zz`) and Windows x64. Windows takes `7z.exe` and `7z.dll` from the official MSI with an administrative unpack, because `7za.exe` cannot read RAR. 7-Zip is under the GNU LGPL and its RAR code carries the unRAR restriction; it is neither bundled nor linked, only started as a process.
2. The password is an argument. Its value is kept in `job.json` alone; every other record says only that one was given, without a hash, because a short password can be found from its hash. 7-Zip receives it on standard input, never on the command line. A missing or wrong one is `E_ADHOC_PASSWORD_REQUIRED` with the reason `missing` or `wrong`.
3. The input is placed alone in a directory of the job, so that no other volume is read without being verified.
4. 7-Zip writes no file. The worker reads one `x -so` stream, cuts it by the listed sizes, checks the names by the rules of a list of files (ADR-0183, ADR-0152) and writes the files itself. Symbolic links, hard links, devices and FIFOs are not written (`unsupported_type`). A selected name that is also a directory, or that other names lie below, is not given to 7-Zip (`conflict`).
5. The cut is trusted only when 7-Zip exits with 0, the length equals the sum of the sizes and every known CRC matches. Otherwise nothing is registered; `paths` lets the caller take the items that can be read. So that the caller knows what to leave out, the failed job returns the items it can identify in `dump_failures` with the reason `unreadable` (the user's decision): those 7-Zip names in its `ERROR` lines, or, when it exits with 0 and the length is right, those whose CRC does not match. Only items 7-Zip names or whose CRC fails are returned. In a solid archive the later items of the same block may be named too, and the output does not tell the first damage from them; other blocks stay readable. The unit is the value of `path`, since items of one name can be neither told apart in the messages nor selected apart. Standard error is matched line by line as it arrives, keeping no more than the selection's names and the head of the diagnostics. A failure reported as a wrong password returns the items in the same way, with its code and reason unchanged, because 7-Zip says the same of damaged encrypted data even with the right password (the user's decision). Where no item can be identified, none is returned.
6. A name that is not UTF-8 keeps its raw bytes in `path_hex`. `name_encoding`, one of a fixed list of code pages, lets the caller have such names decoded; names that are valid UTF-8 are left as they are. The decoded name goes through the same rules, as reading the stored bytes in a stated encoding does not rewrite the name. Without it, or where it fails, the name is shown with replacement characters and is not written. 7-Zip is given the original name when items are selected. The Windows build prints names it has converted itself, so there `name_encoding` is passed to it as `-mcp=<code page>` for a ZIP only, as 7-Zip rejects the switch for other formats (seen with 7z on Linux), and `path_hex` is empty; the Windows behaviour is unverified.
7. A time goes into the UTC columns only where the format says its zone. Otherwise the wall-clock value goes into `modified_local`.
8. Limits: 10,000 items and 4 GiB per extraction (the bound of one carve), lowered by `max_bytes`; the declared sizes are checked first and the bytes actually read are counted as well. Time and memory are bounded as for the other file tools.

## Alternatives Considered

- **Let 7-Zip extract into a directory of the job and walk the result.** Safety would rest on 7-Zip's rewriting of names and links, rewritten names cannot be matched back to listed items, and the limits could only be watched on disk.
- **One 7-Zip process per item.** The boundaries would be certain, but a solid archive is decoded again for each item, which grows with the square of the number of items.
- **Keep the items before a failed one.** Which bytes belong to which item is not known after a failure without relying on 7-Zip's messages.
- **Call 7z.dll / 7z.so through its COM-like interface.** Items and passwords would be exact, but it needs a binding of a C++ interface, and the Linux release has no shared library.
- **Treat DOS times as UTC.** Times that are off by the zone of the creating machine would enter a timeline as UTC.
- **Write a name that is not UTF-8 with replacement characters.** A rewritten name cannot be told from another name of the same archive (ADR-0183).
- **Refuse such names with no way to decode them.** A cp932 ZIP without the UTF-8 flag, common in Japanese, could not be extracted at all.
- **Detect the encoding.** A short name does not identify its code page reliably.

## Consequences

- Times, attributes, long paths and passwords are available for archives, including formats CyberChef cannot read.
- One unreadable item makes a whole extraction fail until the caller selects with `paths`.
- Names that are not UTF-8 need `name_encoding` to be extracted. On Linux this rests on the raw bytes 7-Zip prints; on Windows it rests on `-mcp`.
- The Windows build has not been run; its behaviour is unverified.

## Revisit When

- A split archive has to be read.
- A 7-Zip release changes the listing, the password prompt or the `-so` stream.

## References

- ADR-0045, ADR-0152, ADR-0164, ADR-0183, ADR-0214
