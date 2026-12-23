# ADR-0093: Parse Browser SQLite and JSON Files In-House, Not with Hindsight

- Status: Accepted
- Date: 2026-10-27
- Scope: `docs/design/02-architecture.md`, `docs/design/03-data-model.md` 3.1.11・3.2, `docs/design/05-configuration.md`, `docs/design/08-runner-contract.md`, `docs/design/10-normalized-schema.md` 10.11, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md`, `docs/design/15-disk-image-extraction.md`, `docs/mcp/02-query-contract.md`, `docs/mcp/08-capability-query-profile.md`, `config/extract_profiles/`, `artifact_processor/runners/browser/`

## Context

The user asked to add web browser forensics for Chromium-based browsers (Chrome, Edge, Brave, Vivaldi) and Firefox; Internet Explorer, legacy Edge and Safari are out of scope (chapter 12). The first plan was to call Hindsight (https://github.com/RyanDFIR/hindsight, Apache-2.0) as a pinned single-file binary, since it covers the most artifacts and runs on Windows and Linux.

Hindsight was run on two users' Chrome and Edge profiles taken from a Windows 10 image (2026-10-27), comparing the latest release v2026.06 with `main` at `c53de56`, and its source and issue tracker were read.

- **v2026.06 drops records from JSONL without failing.** The encoder returns nothing for classes it has no branch for: all 1,868 Service Worker records of one Chrome user, and per the source Firefox history and downloads, never reach the file; the log says only "Skipped 1868 unparsed JSONL record(s)". Saved-password rows are not emitted when the analysis host is not Windows (upstream #310); one Edge profile gave 4 login rows instead of 6, 0 Session Storage rows instead of 361. `--temp_dir` is removed with `shutil.rmtree`, whatever else is in it. `main` fixes these, but 179 commits are unreleased, and the PyPI package does not install a working copy (#331).
- **The output shape is still being decided upstream.** IndexedDB, site-setting and some preference values are Python `repr` strings, not JSON (#328); Firefox records carry `chrome:` data types (#324); `profile` is the input string as typed and varies by platform (#325); what a JSONL record may contain is an open question (#338); cache records carry parser internals (#337); what was parsed, skipped or failed reaches only the log (#329). Untimed Preferences rows carry no profile at all, so with several profiles they cannot be attributed. Chrome 140's `visit_source` 6 and 7 are read as Edge imports (#365), and only the decoded name is written.
- **Times are off by up to 2 µs.** `to_datetime` converts through `float`; 61,659 of 100,000 random WebKit microsecond values came out different, and 48 of 75 visits in one History database did not match the database. It also guesses the epoch and unit from the magnitude. Reported upstream as #393.
- **Hindsight adds its own interpretation** (`interpretation`: query strings split, Google searches decoded, "potential timestamp" guesses), which the project's runners do not do.

Using Hindsight would mean working around each of these and following its output changes release by release. The user judged that maintenance worse than writing the parsers, and asked for an estimate. The artifacts split by format. The SQLite and JSON files (History, Cookies, Login Data, Web Data, Bookmarks, Preferences, Local State; Firefox `places.sqlite`, `cookies.sqlite`, `formhistory.sqlite`, `logins.json`, `extensions.json`, `sessionstore.jsonlz4`) need only `sqlite3`, `json` and LZ4, which `dissect.util.compression` already has. The binary formats (LevelDB, IndexedDB values, SNSS, the Chromium disk cache, Firefox `cache2` and IndexedDB) need real parsers: `dfindexeddb` (Google, Apache-2.0) is the candidate for LevelDB and IndexedDB, and the cache and SNSS would be written in-house.

## Decision

- **Parse the SQLite and JSON files in-house, and do not use Hindsight.** The binary formats are left for later (chapter 12).
- **Capabilities follow the browser engine and the source table**: `chromium_*` for every Chromium-based browser, `firefox_*` for Firefox. History is `chromium_visits` and `firefox_visits`, not one `browser_history`: the same idea has different columns and value domains (`transition` bits against `visit_type` codes). Columns that mean the same keep the same name (`url`, `title`, `visit_time`). Twenty capabilities in all (10.11).
- **A catalog in the package declares the capabilities, their source tables and columns**, as for SRUM (ADR-0071). Each time column declares its encoding (WebKit microseconds, PRTime, Unix milliseconds, Unix seconds); there is no guessing by magnitude. Times are converted with integer arithmetic. A column the catalog does not declare goes to `details.undeclared_columns` with a warning (Edge adds columns Chrome does not have).
- **Values stay as stored.** Encrypted values (`encrypted_value`, `password_value`, Firefox's encrypted user names and passwords) are kept as their bytes in hexadecimal, not decrypted (chapter 12). Enumerations and bit fields stay numbers. URLs are not split; extracting search terms is not done (chapter 12), but Chrome's own `keyword_search_terms` is a capability.
- **Each SQLite database is read from a working copy** with its `-wal` and `-journal`, opened normally, so SQLite gives the committed state; the evidence is never opened for writing. Rows left in free pages are not recovered.
- **A new artifact type `browser_dir`** holds a user's browser directories. The runner finds Chromium profiles (a directory with `Preferences`) and Firefox profiles (a directory with `prefs.js` or `places.sqlite`) in it, and names the browser from where the directory sits under the user's home.
- **Extraction copies whole directory trees, keeping their paths.** A new profile key `per_user_trees` copies each listed directory under `<username>/` with its path below the user's home, so an extracted tree looks like the same tree collected by a triage kit. The Windows profile lists the Chromium `User Data` directories and `AppData/Roaming/Mozilla/Firefox`; a new Linux profile lists `~/.config/...`, `~/.mozilla/firefox` and the snap and flatpak locations.

## Alternatives Considered

- **Hindsight as a pinned binary, working around its defects.** Rejected for the reasons in Context: silent record loss in the latest release, an output shape still changing, inexact times, and interpretation mixed into the records.
- **Hindsight `main` installed from a commit.** setup-tools pins release artifacts by SHA-256 (ADR-0045); a git commit cannot be verified the same way, and the defects of the output shape remain.
- **dissect.target's browser plugins.** Already a dependency, but they cover history, cookies, downloads, extensions and passwords only, through `Target`, in their own record shapes.
- **One capability per concept across engines** (`browser_history`, `browser_cookies`). It forces Firefox and Chromium columns into one shape, leaving half of each row null or mapping one browser's values onto the other's meaning.
- **Flatten the tree as other targets do.** Profiles nest (`Default/Network/Cookies`, `Profile 1/Extensions/<id>/<version>/manifest.json`); file names alone collide and lose which profile a file belongs to.
- **A short label per tree (`chrome/`) instead of the path below the home.** Saves about 35 characters of path, but an extracted tree would then differ from a collected one, and the runner would need two ways to tell the browser.

## Consequences

- History, downloads, cookies, logins, form data, bookmarks, extensions, profiles and Firefox sessions are parsed with exact times and raw values; Local Storage, IndexedDB, Session Storage, Chromium sessions and the caches are not parsed yet.
- Following Chrome's schema changes is the project's work: a new column shows as a warning until the catalog lists it.
- Paths in an extracted `browser_dir` are long. On Windows the existing check (15.5) rejects an extraction whose paths pass 260 characters unless long paths are enabled.
- Hindsight is not installed by setup-tools.

## Revisit When

- The binary formats are designed (chapter 12): `dfindexeddb`'s dependency pins or an in-house parser.
- A browser in the catalog moves its data to a location or format the runner does not read.
- Decryption is designed (chapter 12).

## References

- [ADR-0045](0045-pin-setup-tools-artifacts-by-version-and-sha256.md)
- [ADR-0071](0071-parse-srum-in-house-through-a-table-catalog.md)
- [ADR-0073](0073-make-every-event-time-of-a-srum-or-ual-row-a-child-row.md)
- [ADR-0082](0082-make-every-time-of-a-multi-time-row-a-child-row.md)
- Hindsight issues [#310](https://github.com/RyanDFIR/hindsight/issues/310), [#324](https://github.com/RyanDFIR/hindsight/issues/324), [#325](https://github.com/RyanDFIR/hindsight/issues/325), [#328](https://github.com/RyanDFIR/hindsight/issues/328), [#329](https://github.com/RyanDFIR/hindsight/issues/329), [#331](https://github.com/RyanDFIR/hindsight/issues/331), [#338](https://github.com/RyanDFIR/hindsight/issues/338), [#343](https://github.com/RyanDFIR/hindsight/issues/343), [#365](https://github.com/RyanDFIR/hindsight/issues/365), [#393](https://github.com/RyanDFIR/hindsight/issues/393)
- [google/dfindexeddb](https://github.com/google/dfindexeddb)
