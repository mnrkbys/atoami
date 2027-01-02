# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions follow calendar
versioning, `YYYY.M.N` (`N` counts releases within the month, from 0), with an
optional pre-release suffix `aN`, `bN` or `rcN` ([ADR-0271](docs/adr/0271-allow-a-pep-440-pre-release-suffix-in-the-product-version.md)).

Record each change under `Unreleased` as it is made. A release's section takes its
version and date when it is tagged, and its text becomes the notes of the GitHub release.

## [Unreleased]

### Added

- Outlook mail is analyzed with Juntei: `outlook_items` (items of every kind with folder, sender, recipients, subject,
  times and the first 256 characters of a plain-text body; HTML bodies are not read) and `outlook_attachments` (names,
  sizes and SHA-256, not the content; one attachment is written out on request with the
  `outlook.attachment` derivation). PST and OST files are extracted from Outlook's usual folders as `outlook_dir`
  ([ADR-0309](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0309-read-outlook-mail-with-juntei.md)).
- A report section can name rows without recording observations: `rows` (`mark`, `_ref`, `where`) with
  `[row:<mark>]` in its text. Saving checks each row, and `export-report` writes the rows at the end of the file and
  links the markers to them. Such a row is not evidence for a finding
  ([ADR-0318](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0318-name-rows-in-a-report-without-recording-observations.md)).
- In an exported report, `[obs:<observation id>]` written after a source in a section's text links to that observation
  at the end of the file, when the section cites it. Other markers stay text: `export-report` names them on standard
  error, and `get_investigation_record` `view: check` lists them as `unresolved_marker`
  ([ADR-0315](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0315-link-observation-markers-of-a-report-to-their-sources.md)).
- `export-report` writes a saved report of the investigation record as one self-contained HTML file. It ends with the
  cited observations grouped under the findings that rest on them, in time order, with the tool call and stored row of
  each folded. It runs no script and loads nothing from outside. Rows can
  contain secrets; `--without-records` leaves them out, and the facts, tool arguments and locators remain
  ([ADR-0313](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0313-export-a-saved-report-as-one-inert-html-file.md)).
  It adds the dependency `markdown-it-py`; run `uv sync` after updating.
- `setup-tools` installs Tesseract 5.5.6 with English and Japanese `tessdata_fast` 4.1.0 on Windows x64 and Linux
  x86_64, so `rdp_cache_text` needs no manual installation
  ([ADR-0310](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0310-install-tesseract-with-setup-tools.md)).
  Windows takes upstream's installer (unsigned); Linux takes AlexanderP's AppImage, which upstream's guide points to
  and is not an official build. It is part of `--all` and replaces a `tools.tesseract` you wrote; `run` still works
  without it. For a Tesseract of your own, use 5.5.6 or later.
- The default Windows profile also takes `NormalEmail.dotm`, the template Outlook edits mail with, into
  `office_macro_dir`, so `office_vba_modules` reads its macros. Whether such a macro ever runs on its own is not
  confirmed. Existing cases need the disk image extracted again.
- `remote_access_logs` reads the logs of AnyDesk, TeamViewer, Splashtop, RustDesk and Atera, and ScreenConnect's
  `user.config`, with Juntei, from the new artifact type `remote_access_dir`: connections, addresses, file transfers
  and commands, as the tools wrote them
  ([ADR-0307](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0307-read-remote-access-tool-logs-with-juntei.md)).
  Only AnyDesk and TeamViewer were checked with real logs. Existing cases need the disk image extracted again.
- RDP bitmap caches: `rdp_cache_tiles` reads each user's `Cache????.bin` and `bcache*.bmc` with Juntei, one row
  per screen tile from the new artifact type `rdp_cache_dir`, and keeps the tiles as PNG sheets in both
  horizontal orders. The new MCP tool `read_rdp_cache_sheet` returns a sheet as an image.
- Optional OCR of those sheets: `rdp_cache_text` holds the lines your own Tesseract reads (English and Japanese
  data when installed), with confidence and position, as inferred leads. It runs when Tesseract is found
  (`tools.tesseract` and `tools.tessdata` in `config/tools.yaml`, or `PATH`), adds about two minutes for a
  large cache, and only warns when it is not installed.
- `pca_entries` reads the Program Compatibility Assistant logs of Windows 11 22H2 and later (`appcompat\pca`) with
  Juntei: the last launch of programs, abnormal exits and other compatibility events, from the new artifact type
  `pca_dir`, and `program_execution` includes it
  ([ADR-0306](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0306-read-pca-logs-with-juntei.md)). A program
  with no row may still have run. Existing cases need the disk image extracted again.
- `windows_notifications` reads each user's `wpndatabase.db` (toast, tile and badge notifications still stored), one row
  per notification with the application, the times, the XML and its `text` strings, from the new artifact type
  `windows_notification_dir`
  ([ADR-0304](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0304-read-windows-notification-databases-with-an-own-parser.md)).
  Existing cases need the disk image extracted again.
- `windows_notifications_removed` reads the notifications that are in the main `wpndatabase.db` file and are gone once
  its `-wal` is applied. When and why they were removed is not known
  ([ADR-0311](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0311-read-notifications-that-the-write-ahead-log-removes.md)).
  Existing cases get the rows by parsing again.
- `office_vba_modules` stores the VBA source of the Office files that run at startup (Word `STARTUP` and `Normal.dotm`, Excel
  `XLSTART`, `AddIns`, Outlook `VbaProject.OTM`), one row per module, read with oletools
  ([ADR-0302](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0302-read-office-vba-source-with-oletools.md)). No verdict is
  given. No rows does not mean no macros: a macro that exists only as p-code is not found in OOXML files. Extract the disk image
  of an existing case again to get the new `office_macro_dir`. New dependencies include `pcodedmp` (GPLv3).
- Juntei also reads the Windows Search index (`search_index_items`), the Windows Timeline (`activity_timeline`), the CryptoAPI
  URL cache (`cryptnet_url_cache`) and IIS/HTTPERR logs, including gzip-compressed rotations (`web_access_logs`)
  ([ADR-0298](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0298-read-search-index-timeline-url-cache-and-web-logs-with-juntei.md)).
  Parts of a database or log that could not be read are task warnings. IIS W3C logs are checked against hand-written lines only.
- `registry_entries` now reads the settings that decide what a host defends against and records (LSA and
  NTLM, when the audit policy key was last written (not its content), event log sizes, crash dumps, PowerShell logging policy, code integrity, safe mode,
  SIPs and trust providers, Security Center) from a new batch, `host-config.reb`. The default Windows
  extraction profile also takes the hives of `.DEFAULT` and the service accounts, and WER reports,
  `setupapi` logs, `drivers/etc` and `Default.rdp` into `file_collection`
  ([ADR-0300](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0300-read-host-settings-service-hives-and-text-records.md)).
  Extract a disk image again and run the analysis again to get them for an existing case.
- The default Windows extraction profile also takes the shortcuts under each user's `Documents` and
  `OneDrive*` folders, so those of a Desktop or Documents folder moved to OneDrive are no longer missed
  ([ADR-0299](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0299-take-shortcuts-from-documents-and-onedrive.md)).
  Not tried on a real image with shortcuts that OneDrive keeps only in the cloud. Extract a disk
  image again to get them for an existing case.
- The output folder of a collection tool can be registered as `collection_dir` and extracted with
  the same profiles as a disk image
  ([ADR-0292](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0292-extract-from-a-collection-folder.md)).
  Kumade is the layout shipped. A target missing from the folder does not mean the host lacked it.
- BITS jobs: `bits_jobs` reads `qmgr.db` (with its logs) and `qmgr0.dat`/`qmgr1.dat` from the new artifact
  type `bits_dir`, with the jobs recovered from the raw bytes beside the live ones
  ([ADR-0297](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0297-read-bits-queues-with-an-own-parser.md)).
  Extract a disk image again to add them to an existing case.
- The default Windows extraction profile now takes the files that persistence uses outside the registry
  (startup folders, PowerShell profiles, Windows Terminal settings, Group Policy scripts, Office startup
  files) into `file_collection`
  ([ADR-0296](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0296-extract-persistence-files-into-a-file-collection.md)).
  They are not parsed; extract a disk image again to get them for an existing case.
- `registry_entries` now reads the Office locations used for persistence: add-in registrations, the
  Excel options key and Word startup values, the Outlook home page and macro level, the macro and
  protected-content settings and trusted locations, per user (policies included) and per machine
  (Click-to-Run included). Completed `registry_entries` tasks run again.
- Scheduled task definitions, Microsoft Defender logs (MPLog, MPDetection) and PowerShell history (PSReadLine)
  are now analyzed, as `scheduled_tasks`, `defender_log_entries` and `powershell_history`
  ([ADR-0294](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0294-parse-tasks-defender-logs-and-powershell-history-with-juntei.md)).
  They need [Juntei](https://github.com/Yamato-Security/juntei): run `atoami setup-tools install --tool juntei`,
  and extract a disk image again to add the files to an existing case.
- OneDrive: `onedrive_items` (the files and folders of the sync database; whether a file was on
  the device is not decided), `onedrive_deletions` (`SafeDelete.db`) and `onedrive_logs` (the
  activity logs, with names revealed where the key or map is present), from the new artifact
  type `onedrive_dir`
  ([ADR-0295](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0295-read-onedrive-sync-databases-and-logs-with-own-parsers.md)).
  Extract a disk image again to add them to an existing case. The legacy `<UserCid>.dat` files
  are not read.
- `extract` now also takes shortcuts (`.lnk`) from each user's Startup, Desktop and Downloads
  folders and from the all-users Startup folder. Extract a disk image again to add them to an
  existing case.
- Extraction profiles accept `optional_per_user_paths`: per-user patterns whose absence is not
  warned about.
- A new analysis, `event_log_coverage`, reports for each Windows event log file whether it was
  read, gaps and duplicates of record numbers, times that go backwards and the intervals
  between records, so that no record in a period is not taken to mean that nothing happened.
  It also counts the records whose header time and `TimeCreated` differ by a second or more,
  a clue to an edited time and not a proof of one.
  It runs on the next `run` of cases analyzed before, and needs `evtx_dump`.
- `registry_entries` lists registry locations used for persistence that `DFIRBatch.reb` does not: LSA
  packages, print monitors, time providers, Active Setup, Netsh helpers, AppInit and AppCert DLLs, shell
  extensions, per-user COM servers and more, under the category `persistence`
  ([ADR-0293](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0293-read-more-persistence-locations-with-a-recmd-batch.md)).
  It runs again on the next `run` of cases analyzed before. A configuration of your own needs
  `persistence.reb` in `recmd.batches` and a `Persistence` entry in `recmd.maps`.
- What the EZ Tools report about damaged or unusual files is now kept
  ([ADR-0291](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0291-keep-what-the-ez-tools-report-about-damaged-files.md)).
  `lnk_access` gains `environment_variables`, `icon_location`, `show_window` and `anomalies`, and returns
  `relative_path`, `environment_variables` and `anomalies` by default. `jumplist_access` adds the entries that are
  outside the DestList (`details.Notes`, `W_JLECMD_ENTRY_NOT_IN_DESTLIST`). `mft_entries` keeps `details.ParseErrors`,
  and records MFTECmd could not parse are counted in `W_MFTECMD_RECORD_PROBLEM`.
  These three analyses run again on the next `run` of cases analyzed before.

### Changed

- `record_investigation` refuses an observation that cites an ad-hoc result row (`adhoc_row`) of a job that is not a
  completed one of the case, whose result was deleted, or beyond its row count. Before, neither was checked.
- The investigation guide explains how to match RDP cache tiles to connection logs, read long VBA modules
  in chunks, and interpret empty macro results.
- `lnk_dir` keeps each shortcut at its path on the volume (`Users/<user>/...`) instead of
  `<user>/<name>`, so `source_file` in `lnk_access` changes
  ([ADR-0290](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0290-keep-shortcuts-at-their-volume-paths.md)).
- `vol_windows_statistics` is now off by default: Volatility 3 2.28.2 counts wrongly there, it can
  take many minutes and nothing uses the result ([ADR-0288](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0288-ship-windows-statistics-disabled.md)).
  A `run` or `reanalyze` of an existing case that uses a configuration with it off removes its stored
  result for the artifacts in scope; add `--keep-orphan-sources <reason>` to keep it. To run it again,
  set `enabled: true` for it in `config/config.yaml`.
- The ad-hoc `windows.vadregexscan.VadRegExScan` no longer takes `maxsize`, which Volatility 3 2.28.2
  ignores; a request that gives it now fails. Its description, `VadYaraScan`'s and the disk-image guide
  now say what a match value holds, when not to rely on one, and that `has_ads` is the state of the
  `$MFT` read ([ADR-0287](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0287-do-not-take-maxsize-for-vadregexscan.md)).
- The `forensic-triage` skill now checks which parts of the requested period the logs cover
  before reporting no matches or the first occurrence. It uses `event_log_coverage` for
  Windows event logs when available.
- `setup-tools install` and `update` of MemProcFS no longer stop when upstream has replaced the
  pinned release file with one of the same version under a later date. They use that file,
  checked against the SHA-256 GitHub gives for it, and warn that AtoAmi has not been tested
  with it (`W_SETUP_PINNED_FILE_REPLACED`). The lock is not changed.
- Before leaving a question that could change the response unconfirmed or partially answered,
  the forensic triage skill checks what case evidence can answer, follows up on observed leads,
  and cites the results in the report.

### Fixed

- Claude Code cuts a tool description after 4,096 characters, and Codex removes every description from an input schema
  larger than 5,000 bytes, so cautions about the ad-hoc tools did not reach the model. What each tool takes and how its
  result is read now come from `list_adhoc_tools` with `tool` (`usage`, `result_notes`), from a refusal of `args`
  (`details.usage`), from every page of `get_adhoc_result` and, for a derivation, from `get_operation_status`
  (`result_notes`).
- `scheduled_tasks` stored `enabled`, `hidden` and `path_matches_uri` as null. Completed `scheduled_tasks` tasks run again
  on the next `run`; `reanalyze` is not needed.
- `scheduled_tasks` stored `enabled`, `hidden` and `path_matches_uri` as null.
- The ad-hoc `evtx_dump.records` tool can now count the records of an exported event log
  (for example one written by `wevtutil epl`). It reported `records.reliable: false`
  (`record_id_unattributed`) because it matched `EventRecordID`, rather than the number in
  each record's header, against the chunk headers.
- A failed MCP `start_extraction` dry run now answers with the cause's error code (`E_INPUT_NOT_FOUND`,
  `E_IMAGE_OPEN_FAILED`, `E_IMAGE_UNSUPPORTED_CONTAINER`, `E_EXTRACT_PROFILE_INVALID` or
  `E_EXTRACT_IO_FAILED`) instead of `E_INTERNAL` ([ADR-0286](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0286-answer-an-extraction-preview-failure-with-its-own-code.md)).

### Security

- Nothing in a case is written or removed through a symbolic link or junction below the case directory: `run`,
  `reanalyze`, `extract`, pruning, deletion, ad-hoc jobs and the logs refuse it with `E_CASE_SCHEMA_INVALID` (a linked
  log is a warning). A case that keeps some of its folders elsewhere through links no longer runs; the case folder
  itself may still be a link
  ([ADR-0305](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0305-refuse-links-in-the-output-paths-of-a-case.md)).
- CyberChef now installs `node-forge` 1.5.0 instead of 1.4.5. Version 1.5.0 includes the
  upstream security fixes listed in the
  [node-forge changelog](https://github.com/digitalbazaar/forge/blob/v1.5.0/CHANGELOG.md).
  CyberChef itself is unchanged.
- CyberChef now installs `ua-parser-js` 2.0.11 instead of 2.0.10, which fixes a regular
  expression that a crafted User-Agent string could keep busy for a long time
  ([GHSA-xmcr-vgrj-vxj8](https://github.com/advisories/GHSA-xmcr-vgrj-vxj8)). "Parse User Agent"
  uses it, and the string may come from the evidence.

When updating, run `uv run atoami setup-tools update --tool cyberchef`.

## [2026.12.0a4] - 2026-12-28

When updating from 2026.12.0a3:

- Run `uv run atoami setup-tools install --tool hayabusa`. The `event_timeline` analysis with
  Hayabusa now needs 4.6 or later and fails with an older one.
- Run `uv run atoami setup-tools install --tool memprocfs`. On Linux, MemProcFS analysis and
  scans now need 5.19.8 or later and fail with an older one.
- Cases analyzed before keep their results: `run` does not analyze them again because a tool
  was updated, and MemProcFS results need no redoing. To analyze the event logs of a case with
  Hayabusa 4.6.0, run `uv run atoami reanalyze --case-id <case> --capability event_timeline`.
- If you copied the `forensic-triage` skill into an investigation directory, copy it again.

### Added

- The MCP tool `start_indicator_search` looks for up to 1,000 indicators (IP addresses,
  domains, URLs, hashes, file names, paths and other strings) across every host of a case: the
  normalized results, the extracted strings and the text files of file collections, gzip,
  bzip2 and xz ones included. Each value is answered as found, not found, not searchable or
  partial, and the result says which sources were not searched and why. It needs ripgrep;
  install it with `uv run atoami setup-tools install --tool rg`. Removing or replacing an
  artifact, host or case that a search read also deletes its result, and the dry run says how
  many. When files change, an artifact is analyzed again or `prune-extracted` removes extracted
  files, the result is kept and says that it is out of date.
- `status` lists the ad-hoc jobs that are waiting or running, and `--json` adds them as
  `adhoc_jobs`. `cancel --operation-id <id>` stops one of them, so a job left running after
  its conversation no longer needs an MCP client to be stopped.

### Changed

- Hayabusa is pinned to 4.6.0. It is run with `-L`, so the Sigma rules that need file or
  registry auditing (SACLs), which 4.6.0 leaves off by default, are still used.
- The `forensic-triage` skill looks up indicators across hosts with `start_indicator_search`
  where it is available, and checks which sources of each host the search could read.
- MemProcFS is pinned to 5.19.8, which converts times correctly on Linux, so it is no longer
  run with `TZ=UTC0`. Upstream replaced the 5.19.7 files, so 2026.12.0a3 and earlier can no
  longer install MemProcFS.

### Fixed

- When a file the setup lock pins answers HTTP 404, because upstream replaced or removed the
  release, `setup-tools` now says what to do next.
- When a `run`, `reanalyze` or their background worker was killed, the process of the task
  that was running kept going, with its external tool, and could write the same files as the
  next run. It now ends with its parent, usually within a second.
- The operation log record of an ad-hoc job's cancel request names the job's host and artifact.

## [2026.12.0a3] - 2026-12-25

When updating from 2026.12.0a2:

- Run `uv sync`. AtoAmi now needs Python 3.13, which uv downloads if it is missing.
- If you remove Python 3.12 afterwards, install the tools that ran on it again:
  `uv run atoami setup-tools install --tool volatility3 --tool speakeasy --tool memprocfs`.
- Run `uv run atoami run --case-id <case>` again for each case with a memory image that was
  analyzed on a Linux computer not set to UTC. Some process times in it are wrong (see Fixed).
- The next `run` of any case with a memory image repeats its MemProcFS analysis, on Windows
  and on Linux set to UTC too, so it takes longer once.
- If you copied the `forensic-triage` skill into an investigation directory, copy it again.

### Changed

- **Breaking:** Python 3.13 is required; 3.12 is no longer supported
  ([ADR-0278](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0278-support-python-3-13-only.md)).
- `setup-tools install` makes the environment of Volatility 3 or speakeasy again when the
  Python it was made from is gone, and the error of a failed analysis names the command to run.
- The `forensic-triage` skill saves each requested report in the case by default, so a
  new conversation can read it. Individual questions and follow-up answers are not saved
  unless you ask for a detailed record. The first line of the final answer says whether
  the report was saved, with its investigation ID and report number. To opt out, say so
  in the request: the notice before saving may not be shown in every client
  ([ADR-0276](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0276-save-triage-reports-by-default.md)).
- RECmd 2026.11.0 reads and searches registry value names that are not ASCII, such as
  Japanese ones. A store analyzed with an older RECmd keeps a null `value_name` for them
  until it is analyzed again.

### Fixed

- On Windows, a case could stay locked after an analysis or another operation had finished,
  when another process was reading the lock at the moment it was released; it then had to
  be released with `atoami unlock`. The release is now retried for about two seconds. If the
  lock still cannot be removed, a warning says how to release it.
- On Windows, reading a case, a job, a result or an extraction record while it is being
  rewritten could fail or make it look missing. A refused read is now retried. A file that
  is not found is looked for again where it is expected to exist, but not for job and
  extraction records, which are often absent.
- On Windows, saving a case no longer fails when a virus scanner or another reader holds
  the file for more than a moment: the replacement is retried for about two seconds, and a
  reader that meets the file while it is being replaced tries again.
- On Windows, `sevenzip.list` and `sevenzip.extract` give the names of a tar as they do on
  Linux, except that a CR in a name becomes `_`. A name that is not UTF-8 (Shift-JIS, EUC-JP and so on) came out as unreadable
  characters that `name_encoding` did not change and without `path_hex`, and a `\` in a
  name came out as `U+F05C`. Rows and written file names of such tars differ from before.
- MemProcFS results on Linux no longer depend on the time zone of the analysis host. On a
  host not set to UTC, the create and exit times of terminated processes in `mpfs_process`,
  `mpfs_timeline_process` and `mpfs_timeline_all` were off by the UTC offset, and
  `mpfs_findevil` could report a `TIME_CHANGE` that was not there. Run `atoami run` again for
  memory images analyzed on such a host; ad-hoc `memprocfs` results made there are not redone.
- A query with `in` or `not_in` on a value that holds a NUL character, as some registry
  values do, returns the right rows where Python comes with an older SQLite (3.43.1, as
  in Python 3.12.2 for Windows). It compared only the part before the NUL.
- `search_strings` no longer leaves a traceback such as `read of closed file` in the server's
  error output when a search stops early. The results were not affected.

## [2026.12.0a2] - 2026-12-24

When updating from 2026.12.0a1:

- Replace `mcp-serve` with `mcp` in your MCP client's configuration.
- Run `uv sync`.
- If you keep your own `config.yaml`, remove the PECmdRunner entry and `run_on` from
  the SccaPrefetchRunner entry.
- Remove `mcp.query.files_loaded` from your MCP configuration (`config/mcp.yaml`, or the
  file given with `--mcp-config`) if it is there; `atoami mcp` does not start with it.

### Changed

- **Breaking:** the command that starts the MCP server is now `atoami mcp`; the former
  name `mcp-serve` is not accepted.
- Prefetch is read by the in-house reader on Windows too. Rows hold every volume a
  file references, and Prefetch analysis no longer needs PECmd or .NET.
- A case analyzed with PECmd keeps those rows, but their short row references
  (`…/PECmdRunner/…`) and a `source` naming the former runner
  (`atoami.runners.prefetch.pecmd.PECmdRunner`) are now rejected. A `query_records`
  without `source` still returns the rows, with references that carry the full class
  name. To replace them, run `run` or `reanalyze` over the artifact and query again;
  by default the rows of the removed source are deleted first
  (`--keep-orphan-sources` keeps them).
- When `query_records` is asked for `files_loaded` in `fields`, the whole stored list
  of a Prefetch row is now readable, in stored order, within the usual array bounds
  (`max_array_items`, `array_offset`). The default no longer filters it by path
  prefix, an estimate of what a non-privileged user can write that could hide a DLL
  planted in a system folder. The `files_loaded_filter` argument, the
  `mcp.query.files_loaded` configuration in `mcp.yaml`, the `files_loaded_total` field
  and the `W_QUERY_FILES_LOADED_FILTERED` warning are gone
  ([ADR-0273](https://github.com/mnrkbys/atoami/blob/main/docs/adr/0273-return-every-files-loaded-entry.md)).
- When a YARA rules file that a scan wrote is gone or cannot be opened, for example
  because antivirus software removed or blocked it, `yara_x.scan` and
  `memprocfs.yara` now say so (`E_TOOL_EXEC_FAILED`) instead of reporting invalid
  rules or an internal error.

### Removed

- PECmd and PECmdRunner. `setup-tools` no longer installs PECmd, and a `tools.pecmd`
  line in `tools.yaml` is ignored.

### Fixed

- Memory analysis no longer reports an exit time in the year 1600 for threads that are
  still running: a date before 1601 is not a time and is stored as absent. Times between
  1601 and 1970 are now the same on Windows and Linux (Windows dropped them). Memory
  capabilities are run again for an existing case.
- An MCP cursor edited into deeply nested JSON is answered with
  `E_QUERY_CURSOR_INVALID` instead of an internal error.
- Closing a split raw disk image closes every segment.
- On Windows, a circular link in a case directory is refused with
  `E_CASE_SCHEMA_INVALID`; a dump job ended with an internal error.
- On Windows, `raw_output_paths` of MemProcFS and pstrings results is stored with `/`
  as on Linux, so the cleanup of a removed source deletes those files.
- On Windows, reading `case.yaml` while it is being rewritten is tried again.
- On Windows, a time before 1970 in a bodyfile or on an evidence file is kept.
- On Windows, a server log file named for an impossible process ID no longer stops the
  server from starting.
- On Windows, the size limit of a memory dump is checked against the current size of
  the files while the tool runs.
- On Windows, `sevenzip.list` and `sevenzip.extract` give the names in an archive with
  `/` between them, as on Linux, and `paths` is matched in that form.

### Security

- The lock file takes opentelemetry-api 1.46.2 (GHSA-xcq7-p3pf-p88h, GHSA-mf5v-w3w3-f6cg). In
  2026.12.0a1 an MCP client, over stdio or HTTP, could keep the server busy with an oversized
  `tracestate` in a request's `_meta`. An environment installed without `uv sync` needs
  opentelemetry-api 1.45.2 or later.

## [2026.12.0a1] - 2026-12-23

The first public alpha. Until the first stable release, interfaces, case stores and
capability names may change without a migration.

### Added

- Cases that hold hosts and their evidence: Windows disk images, memory captures
  with their page files, and collected files such as event logs, Registry hives and
  NTFS metadata. Files are extracted from a disk image with a profile.
- Analysis tasks that run external tools (EZ Tools, Hayabusa, Volatility 3, MemProcFS and
  others) and parsers written for this project, and store the results as normalized
  SQLite tables per capability. `setup-tools` installs the external tools pinned by
  version and SHA-256.
- An MCP server (stdio, and Streamable HTTP on loopback) for querying records across
  hosts, summarizing them, reading evidence files and running ad hoc analysis such as
  YARA scans. Records returned by a query carry a `_ref` that names their source.
- The `forensic-triage` skill for Codex and Claude Code, which investigates several hosts and
  writes a report with its sources and coverage gaps. Coverage is grouped by eight
  viewpoints, and the report explains which analyses were disabled by default and
  available on demand but not run.
- A sample investigation report for DFIR Madness Case 001 in English, with a
  Japanese translation.
