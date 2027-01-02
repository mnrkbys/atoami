# ADR索引

決定の記録（ADR）の一覧と、ADRの書き方・ステータス・書き換えない規約。章の表と設計書は[ドキュメント索引](../index.md)にある。

`NNNN-*.md`

公開前のADRにある`artifact-processor` / `artifact_processor`は、AtoAmiの旧名である。

| #    | 決定                                                                                                                                             |
| ---- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| 0001 | [Process Model for Task Execution](0001-task-process-model.md)                                                                               |
| 0002 | [Artifact Integrity Verification Timing](0002-artifact-integrity-verification-timing.md)                                                     |
| 0003 | [Globbing Alternate Data Stream Names in Extract Profiles](0003-ads-stream-glob-in-extract-profiles.md)                                      |
| 0004 | [Withdrawing Extract Manifest Entries](0004-withdrawing-extract-manifest-entries.md)                                                         |
| 0005 | [Ad-hoc `--path` Accumulates Instead of Replacing](0005-adhoc-path-accumulates.md)                                                           |
| 0006 | [Selective Ad-hoc Withdrawal by Pattern](0006-selective-adhoc-withdrawal.md)                                                                 |
| 0007 | [Normalize IP Address Values in Runners](0007-normalize-ip-values-in-runners.md)                                                             |
| 0008 | [Declare Pattern-B Parent Columns as Data](0008-declare-pattern-b-parent-columns-as-data.md)                                                 |
| 0009 | [Align Pattern-B Column Nullability with Chapter 10](0009-align-pattern-b-nullability-with-chapter-10.md)                                    |
| 0010 | [Additive Schema Reconciliation for operations_log.sqlite](0010-additive-schema-reconciliation-for-operations-log.md)                        |
| 0011 | [Trust the Embedded Offset of CCM_RecentlyUsedApps.LastUsedTime](0011-ccm-rua-lastusedtime-timezone.md)                                      |
| 0012 | [Define the Shared Vocabulary Enums in a Leaf Module](0012-vocabulary-leaf-module.md)                                                        |
| 0013 | [Copy Registry Transaction Logs Alongside Their Hives](0013-registry-transaction-logs-in-extract.md)                                         |
| 0014 | [Treat amcache as a Directory Artifact](0014-amcache-as-a-directory-type.md)                                                                 |
| 0015 | [Detect an Unparsable Hive from Its Header](0015-dirty-hive-detection.md)                                                                    |
| 0016 | [Detach the Background Worker from the Launching Console](0016-detach-background-worker-from-console.md)                                     |
| 0017 | [Store the EVTX Channel and Level in a Tool-Independent Vocabulary](0017-evtx-channel-and-level-vocabulary.md)                               |
| 0018 | [Keep Every Volume a Prefetch File References](0018-prefetch-volume-list.md)                                                                 |
| 0019 | [Keep Both Machine Identities a Jump List Records](0019-jumplist-two-machine-identities.md)                                                  |
| 0020 | [Give an Unreadable CIM Instance Key a Provisional Identity](0020-provisional-identity-for-unresolved-wmi-keys.md)                           |
| 0021 | [Record the Creating Operation ID in `case.yaml`](0021-creation-operation-id-in-case-manifest.md)                                            |
| 0022 | [Issue a Start Cursor from `count_only`](0022-start-cursor-from-count-only.md)                                                               |
| 0023 | [Reject a Continuation Cursor with `count_only`](0023-reject-continuation-cursor-with-count-only.md)（Superseded by ADR-0245） |
| 0024 | [Reject Queries by the Lock's Write Scope, Not by Lock Presence](0024-reject-queries-by-lock-write-scope.md)                                 |
| 0025 | [Merge Per-Store Queries in Python Rather Than Through a Second Query Engine](0025-merge-per-store-queries-in-python.md)                     |
| 0026 | [Bound `summarize_records` by a Group Cap and Per-Process Serialization](0026-bound-summarize-by-group-cap-and-per-process-serialization.md) |
| 0027 | [Select Runners by Execution Platform in `config.yaml`](0027-select-runners-by-execution-platform-in-config.md)                              |
| 0028 | [Run EZ Tools on Linux with a Private .NET Runtime and Required ICU](0028-run-ez-tools-on-linux-with-a-private-dotnet-runtime.md)            |
| 0029 | [Select the gnu Builds of Hayabusa and evtx_dump on Linux](0029-select-gnu-builds-for-linux-setup-tools.md)                                  |
| 0030 | [Decode MAM-Compressed Prefetch Files with an In-House MS-XCA Decoder](0030-decode-mam-prefetch-with-an-in-house-ms-xca-decoder.md)          |
| 0031 | [Place the Prefetch Run Count by the File's Layout, as libscca Does](0031-place-the-prefetch-run-count-by-the-file-layout.md)                |
| 0032 | [Link Transaction Logs Under the Name the Registry Tools Look For](0032-link-transaction-logs-under-the-name-the-registry-tools-look-for.md)（Superseded by ADR-0107） |
| 0033 | [Pin the Culture EZ Tools Format Timestamps With](0033-pin-the-culture-ez-tools-format-timestamps-with.md)                                   |
| 0034 | [Detect Unparsed Hives from the RECmd Debug Log, and Stop Deduplicating Hives](0034-detect-unparsed-hives-from-the-recmd-debug-log.md)       |
| 0035 | [Number Plugin Rows Within Their Hive](0035-number-plugin-rows-within-their-hive.md)                                                         |
| 0036 | [Zero-Fill Past the Valid Data Length](0036-zero-fill-past-the-valid-data-length.md)                                                         |
| 0037 | [Require Hayabusa 4 and Its `dfir-timeline` Command](0037-require-hayabusa-4-and-its-dfir-timeline-command.md)（版の下限と引数はADR-0281） |
| 0038 | [Read the Prefetch Structures with ctypes](0038-read-the-prefetch-structures-with-ctypes.md)                                                 |
| 0039 | [Validate Tool Input in the Server's Shared Layer](0039-validate-tool-input-in-the-server-layer.md)                                         |
| 0040 | [Ask RECmd Once per Hive and Return Only What a Search Prints](0040-ask-recmd-per-hive-and-return-what-a-search-prints.md)（出力の行の読み方はADR-0240） |
| 0041 | [Narrow Evidence-Read Verification to the File Read](0041-narrow-evidence-read-verification-to-the-file-read.md)                            |
| 0042 | [Search Evidence with ripgrep](0042-search-evidence-with-ripgrep.md)（Superseded by ADR-0153）                                                              |
| 0043 | [A Single Registry Hive Is Its Whole Input](0043-a-single-registry-hive-is-its-whole-input.md)                                              |
| 0044 | [Store an Unreadable RECmd Value Name as NULL](0044-store-an-unreadable-recmd-value-name-as-null.md)                                        |
| 0045 | [Pin setup-tools Artifacts by Version and SHA-256](0045-pin-setup-tools-artifacts-by-version-and-sha256.md)（YARA Forgeの固定はADR-0225） |
| 0046 | [Verify EZ Tools by Authenticode Signature Instead of a SHA-256 Pin](0046-verify-eztools-by-authenticode-signature.md)                      |
| 0047 | [Stream Tool Output and the Compatibility JSON Instead of Bounding Memory by Estimate](0047-stream-tool-output-instead-of-estimating-memory.md) |
| 0048 | [Merge Enumeration Rows That Differ Only in Offset(V)](0048-merge-process-rows-that-differ-only-in-offset.md) |
| 0049 | [Narrow the Jump List Extraction Patterns by Extension](0049-narrow-the-jumplist-extraction-patterns-by-extension.md) |
| 0050 | [Warn on Query Sources Whose Last Run Did Not Complete](0050-warn-on-sources-whose-last-run-did-not-complete.md) |
| 0051 | [Reconcile Inside the Differential Skip Decision and Do Not Regenerate a Missing `_meta.json`](0051-reconcile-in-the-skip-decision-and-do-not-regenerate-meta-json.md) |
| 0052 | [Parse `$LogFile` In-House, with Events and Raw Records as Two Capabilities](0052-parse-logfile-in-house.md) |
| 0053 | [Emit Only `$LogFile` Events the Log Establishes, and Detect Tunneling by the Removed Name](0053-emit-only-events-the-log-establishes.md) |
| 0054 | [Leave a `$LogFile` Event Untimed When Its USN Bracket Exceeds an Hour, and Rank `CreationTime Update Event` First](0054-cap-the-usn-bracket-and-rank-creationtime-update-first.md) |
| 0055 | [Report `CreationTime Update Event` Only When the Creation Time Moves Forward](0055-report-creationtime-update-only-when-the-time-moves-forward.md) |
| 0056 | [Retire NTFS Log Tracker](0056-retire-ntfs-log-tracker.md) |
| 0057 | [Reconstruct the FILE Record Layout from the Log, and Place `$STANDARD_INFORMATION` by the Freed Record's Header](0057-reconstruct-the-file-record-layout-from-the-log.md) |
| 0058 | [Clean Up Orphan Sources at the Start of Every Run, Keep Them Only on Request with a Reason, and Do It from MCP Too](0058-clean-up-orphan-sources-at-the-start-of-every-run.md) |
| 0059 | [Replay the Operations That Resize an Attribute, Anchor the `$MFT` Copy at Its Own LSN, and Recognize a Directory's Index Root by the Key's Parent](0059-replay-attribute-resizes-and-anchor-the-mft-copy-at-its-lsn.md) |
| 0060 | [Rerun a Runner Whose Rules Version Changed](0060-rerun-a-runner-whose-rules-version-changed.md) |
| 0061 | [Parse `$SDS` In-House, Store Each ACE as a Row, and Record Which Descriptor a Change Moved a File To](0061-parse-sds-in-house-and-store-each-ace-as-a-row.md) |
| 0062 | [Make `$LogFile` Events of Truncation, Named Streams, Hard Links and Attribute Creation](0062-make-events-of-truncation-streams-links-and-attribute-changes.md) |
| 0063 | [Attribute Writes to an Extension Record to the Base File, and Name Its Allocation Separately](0063-attribute-extension-record-writes-to-the-base-file.md) |
| 0064 | [Parse `$J` In-House and Name Every USN Reason and File Attribute Bit](0064-parse-the-usn-journal-in-house.md)（`extension`の点の有無はADR-0239） |
| 0065 | [Keep Each USN V4 Range Record as a `usn_journal` Row](0065-keep-usn-v4-range-records-as-rows.md) |
| 0066 | [Drive Volatility Plugins Through One Catalog-Driven Runner](0066-drive-volatility-plugins-through-one-catalog-driven-runner.md)（Capability名の接頭辞はADR-0219） |
| 0067 | [Parse ShellBags In-House with yarp and libfwsi](0067-parse-shellbags-in-house-with-yarp-and-libfwsi.md) |
| 0068 | [Parse the Recycle Bin and RecentFileCache In-House](0068-parse-the-recycle-bin-and-recentfilecache-in-house.md) |
| 0069 | [Name Known Shell Folders in Separate Columns, from dissect.target's Table](0069-name-known-shell-folders-in-separate-columns.md) |
| 0070 | [Name This PC's Local Folders from a Built-In Table](0070-name-this-pcs-local-folders-from-a-built-in-table.md) |
| 0071 | [Parse SRUM In-House Through a Table Catalog](0071-parse-srum-in-house-through-a-table-catalog.md) |
| 0072 | [Parse UAL In-House, with Daily Access Counts as Child Rows on UTC Days](0072-parse-ual-in-house-with-daily-counts-as-child-rows.md) |
| 0073 | [Make Every Event Time of a SRUM or UAL Row a Child Row](0073-make-every-event-time-of-a-srum-or-ual-row-a-child-row.md) |
| 0074 | [Replay ESE Transaction Logs In-House onto a Copy](0074-replay-ese-transaction-logs-in-house-onto-a-copy.md) |
| 0075 | [Build Host Values from the SOFTWARE Hive Before Each Run, and Name Identifiers at Analysis Time](0075-build-host-values-from-the-software-hive-before-each-run.md) |
| 0076 | [Name ShellBag GUIDs from the Evidence First, Then from a Windows 11 Registry-String Table](0076-name-shellbag-guids-from-the-evidence-first.md) |
| 0077 | [Number Page Files from the Kernel's Paging-File Table](0077-number-page-files-from-the-kernel-table.md) |
| 0078 | [Read the Windows 7 Paging-File Table from `MmPagingFile`](0078-read-the-windows-7-paging-file-table-from-mmpagingfile.md) |
| 0079 | [Record Plugins Volatility Does Not Support as Skipped](0079-record-plugins-volatility-does-not-support-as-skipped.md) |
| 0080 | [Share One ESE Log Replay per Database Across Capabilities and Runs](0080-share-one-ese-log-replay-per-database.md) |
| 0081 | [Tie Each External Tool's Lifetime to the Worker That Started It](0081-tie-each-tool-s-lifetime-to-its-worker.md) |
| 0082 | [Make Every Time of Amcache, ShellBag and Multi-Time Memory Rows a Child Row, and Read Pattern B with an Outer Join](0082-make-every-time-of-a-multi-time-row-a-child-row.md) |
| 0083 | [Name the Windows 11 Home Root by Hand, with Its Evidence](0083-name-the-windows-11-home-root-by-hand.md) |
| 0084 | [Run Ad-Hoc Volatility Plugins as Jobs Outside the Case Lock](0084-run-ad-hoc-volatility-plugins-as-jobs-outside-the-case-lock.md)（結果の保持とツールの名前はADR-0164） |
| 0085 | [Extract Binary Strings with pstrings into an Indexed Capability, and Map Them to Processes with Our Own Plugin](0085-extract-binary-strings-with-pstrings-into-an-indexed-capability.md)（Superseded by ADR-0086） |
| 0086 | [Store `binary_strings` as Parent Files and Child Strings](0086-store-binary-strings-as-parent-files-and-child-strings.md)（Superseded by ADR-0087） |
| 0087 | [Search Binary Strings in the pstrings Output with ripgrep](0087-search-binary-strings-in-the-pstrings-output-with-ripgrep.md)（ripgrepの呼び方はADR-0088） |
| 0088 | [Search Strings as a Fixed Literal Unless the Pattern Fits in the Other Fields](0088-search-strings-as-a-fixed-literal-unless-it-fits-in-the-other-fields.md) |
| 0089 | [Report a Full Disk as `E_DISK_FULL`, and Stop the Run When It Fills or Its State Cannot Be Written](0089-report-a-full-disk-as-e-disk-full-and-stop-the-run.md) |
| 0090 | [Accept CRLF Line Ends in the pstrings TSV](0090-accept-crlf-line-ends-in-the-pstrings-tsv.md)（書き手の行末はADR-0157） |
| 0091 | [Let the CLI Read a Failed SQLite Write on a Nearly Full Disk as a Full Disk](0091-let-the-cli-read-a-failed-sqlite-write-on-a-nearly-full-disk-as-a-full-disk.md) |
| 0092 | [Dump Files from Memory into Derived Artifacts, Registered Under a Short Manifest Lock](0092-dump-memory-files-into-derived-artifacts-under-a-manifest-lock.md)（ツールの名前はADR-0164、型の名前はADR-0168） |
| 0093 | [Parse Browser SQLite and JSON Files In-House, Not with Hindsight](0093-parse-browser-sqlite-and-json-in-house.md) |
| 0094 | [Parse Chromium Session Files (SNSS) In-House, One Row per Command](0094-parse-chromium-snss-in-house-one-row-per-command.md) |
| 0095 | [Name Edge's Session Commands from a Controlled Experiment](0095-name-edge-session-commands-from-a-controlled-experiment.md) |
| 0096 | [Read LevelDB In-House and Keep Every Record of Local and Session Storage](0096-read-leveldb-in-house-and-keep-every-record.md) |
| 0097 | [Decode Chromium IndexedDB Records In-House, with Values as JSON](0097-decode-chromium-indexeddb-values-in-house-into-json.md) |
| 0098 | [Read Extension Storage, Service Workers and Notifications from Chromium's LevelDB](0098-read-extension-storage-service-workers-and-notifications.md) |
| 0099 | [Read Extension State, Site Characteristics and the GCM Store from Chromium's LevelDB](0099-read-extension-state-site-characteristics-and-the-gcm-store.md) |
| 0100 | [Read Chromium's Sync Data, Decoding Devices, Sessions and Sync Metadata](0100-read-chromium-sync-data-decoding-devices-sessions-and-metadata.md) |
| 0101 | [Read Chromium's Blockfile HTTP Cache In-House, from the Index, Without the Bodies](0101-read-chromium-blockfile-http-cache-in-house.md) |
| 0102 | [Read Firefox's cache2 In-House, Every Entry File, and Find It in the Local Profile](0102-read-firefox-cache2-in-house.md) |
| 0103 | [Read Firefox's IndexedDB In-House, Decoding Keys and Structured Clones into the Same JSON](0103-read-firefox-indexeddb-in-house.md) |
| 0104 | [Store Omnibox Shortcuts, Top Sites, Favicons and a Firefox Tab's Address Bar, Form and Session Storage State](0104-store-shortcuts-top-sites-favicons-and-firefox-tab-input.md) |
| 0105 | [Follow EZ Tools to .NET 10, and Pin the Unsigned Native Libraries by SHA-256](0105-follow-ez-tools-to-dotnet-10-and-pin-unsigned-native-libraries.md) |
| 0106 | [Read the Output of a Directory-Walking EZ Tool That Exits with Code 1](0106-read-the-output-of-a-directory-walking-ez-tool-that-exits-with-code-1.md) |
| 0107 | [Stop Linking Transaction Logs Now That the Tools Find Them in Any Case](0107-stop-linking-transaction-logs-now-that-the-tools-find-them-in-any-case.md) |
| 0108 | [Keep evtx_dump for Raw Event Records Rather Than Switch to EvtxECmd](0108-keep-evtx-dump-rather-than-switch-to-evtxecmd.md) |
| 0109 | [Reject Evidence That Cannot Be Read with `E_INPUT_UNREADABLE`](0109-reject-evidence-that-cannot-be-read-with-e-input-unreadable.md) |
| 0110 | [Collect Amcache's SQLite Databases Now, and Store Their Rows Once a Real Sample Exists](0110-collect-amcache-databases-now-and-store-them-later.md) |
| 0111 | [Read a Dedicated GitHub Token for `setup-tools pin`, and Report Fetch Failures as `E_SETUP_DOWNLOAD_FAILED`](0111-read-a-dedicated-github-token-for-pin.md)（`yara_forge`でのAPIの呼び出しはADR-0225） |
| 0112 | [Let an Extraction Target List Paths Whose Absence Is Normal](0112-let-an-extraction-target-list-paths-whose-absence-is-normal.md) |
| 0113 | [Confirm the Prefetch Executable's Full Path by the File's Hash, and Keep Reading Prefetch In-House on Linux](0113-confirm-the-prefetch-full-path-by-its-hash.md) |
| 0114 | [Stop Tracking `config/tools.yaml`](0114-stop-tracking-tools-config.md) |
| 0115 | [Answer Unreadable Evidence over MCP with `E_EVIDENCE_UNREADABLE`](0115-answer-unreadable-evidence-over-mcp.md) |
| 0116 | [Read Chromium's File System Storage and Storage Buckets, and Leave the Files' Own Times to a Cross-Cutting Join](0116-read-chromium-file-system-storage-and-storage-buckets.md) |
| 0117 | [Return Each Extracted File's MFT Entry and Sequence from `list_evidence_files`](0117-return-each-extracted-files-mft-entry-and-sequence.md) |
| 0118 | [Warn When the Host Has No .NET Runtime That Can Run EZ Tools](0118-warn-when-the-host-has-no-dotnet-runtime-for-ez-tools.md)（警告の決定はADR-0211が置き換えた） |
| 0119 | [Read Chromium's Simple-Format Caches In-House, as the HTTP Cache, the Code Cache and Cache Storage](0119-read-chromium-simple-format-caches-in-house.md) |
| 0120 | [Decrypt Browser Secrets from Ephemeral Run Inputs](0120-decrypt-browser-secrets-from-ephemeral-run-inputs.md)（flag 3のKSP鍵の探し方はADR-0149） |
| 0121 | [Read Microsoft Edge's App-Bound Key as a Flag-Less 32-Byte Key, and Ignore the Padding After a DPAPI Blob](0121-read-microsofts-edge-app-bound-key-as-a-flag-less-key.md) |
| 0122 | [Store the Omnibox Predictor, DIPS, Search Engines, Addresses, Firefox Permissions and Local Storage, and Find Opera and Linux Root Browsers](0122-store-the-predictor-dips-keywords-addresses-and-firefox-permissions-and-local-storage.md)（版133以前の住所はADR-0144、`TransportSecurity`はADR-0145） |
| 0123 | [Decode the Other Chromium Sync Data Types That Real Profiles Hold](0123-decode-the-other-chromium-sync-data-types.md) |
| 0124 | [Decode Chromium's Page State into Frame and Form Control Rows](0124-decode-chromium-page-state-into-frames-and-form-controls.md) |
| 0125 | [Read Chromium's Shared Proto Database, Decoding Downloads and Feature Engagement](0125-read-chromium-shared-proto-db-and-decode-downloads-and-feature-engagement.md) |
| 0126 | [Extract Search Terms from Visited URLs into a Separate Capability](0126-extract-search-terms-from-visited-urls-in-a-separate-capability.md) |
| 0127 | [Accept an NT Hash and Derive Domain Account Master Keys](0127-accept-an-nt-hash-and-derive-domain-account-master-keys.md) |
| 0128 | [Accept Raw DPAPI Master Keys and Browser Keys in the Secrets File](0128-accept-raw-dpapi-master-keys-and-browser-keys.md) |
| 0129 | [Extract DPAPI Master Keys From a Memory Image as a Procedure Outside the Run](0129-extract-dpapi-master-keys-from-a-memory-image-outside-the-run.md) |
| 0130 | [Warn on a Stale External Rules Digest Instead of Rerunning, and Scope Reanalysis by Capability](0130-warn-on-stale-rules-digest-and-scope-reanalyze-by-capability.md) |
| 0131 | [Rename `rules_version` to `runner_version`](0131-rename-rules-version-to-runner-version.md) |
| 0132 | [Add `setup-tools update-rules`, a Rule-Data-Only Refresh for Already-Installed Tools](0132-add-setup-tools-update-rules.md)（`yara_forge`の追加はADR-0225） |
| 0133 | [Name Each Time of Prefetch, LNK and Jump List Rows with `time_kind`, and Keep Equal Times Apart](0133-name-each-time-of-prefetch-lnk-and-jumplist-rows.md) |
| 0134 | [Identify Prefetch, LNK and Jump List Rows by Their Place in the Artifact, and Store `source_file` Relative to It](0134-identify-prefetch-lnk-and-jumplist-rows-by-their-place.md) |
| 0135 | [Split Amcache into One Capability per AmcacheParser CSV, Each Keeping the CSV's Own Columns](0135-split-amcache-into-one-capability-per-csv.md) |
| 0136 | [Store Amcache's PnP Devices and Driver Packages, Keeping Their Install Dates as Dates](0136-store-amcache-pnp-devices-and-driver-packages.md) |
| 0137 | [Identify an Event Log Row by Its EVTX File and Rule ID, and Leave `level` Null Without a Rule](0137-identify-event-log-rows-by-file-and-rule-id.md) |
| 0138 | [Identify a Registry Row by Its Hive, Batch and Place, and Store the Value Type and Deletion as Columns](0138-identify-registry-rows-by-hive-batch-and-place.md) |
| 0139 | [Always Run MFTECmd with `--at`, and Identify a File Timeline Row by Its Source Row](0139-always-run-mftecmd-with-at-and-key-file-timeline-by-source-row.md) |
| 0140 | [Check That a RECmd Plugin Line Names the Row's Key Before Storing It](0140-check-recmd-plugin-lines-against-the-row-key.md) |
| 0141 | [Declare Each Capability Once, and Derive the Schema and Query Profile Tables from the Declarations](0141-declare-each-capability-once.md) |
| 0142 | [Read the Jump List `EntryNumber` as Hexadecimal and Store `entry_number` as an Integer](0142-read-jumplist-entry-number-as-hexadecimal.md) |
| 0143 | [Type-Check the Package with mypy, and Revisit ty Once It Is Stable](0143-type-check-with-mypy.md) |
| 0144 | [Read the Older Address Layouts of `Web Data`, Merging the Same-Shaped Tables into the Existing Capabilities](0144-read-the-older-address-layouts.md) |
| 0145 | [Store `TransportSecurity` Entries, Naming Their Hashed Hosts from the Same Profile](0145-store-transport-security-naming-hashed-hosts-from-the-profile.md) |
| 0146 | [Read the Chromium Caches Kept Outside the Profile, as Local Profiles](0146-read-chromium-caches-kept-outside-the-profile.md) |
| 0147 | [Read the Encrypted and Account Bookmark Files as More Files of `chromium_bookmarks`](0147-read-encrypted-and-account-bookmarks.md) |
| 0148 | [Store Edge's `autofill_profile_edge_extended` as Its Own Capability, Without Warning Where It Is Absent](0148-store-edges-extended-address-table.md) |
| 0149 | [Look for Chrome's KSP Key in All Three CNG Key Stores, and Name Its Absence](0149-look-for-chromes-ksp-key-in-all-three-cng-key-stores.md) |
| 0150 | [Store RECmd Plugin Values as Written, and Rely on JSON Escaping for Their Control Characters](0150-store-recmd-plugin-values-as-written.md) |
| 0151 | [Take pstrings from Our Fork](0151-take-pstrings-from-our-fork.md) |
| 0152 | [Check Ad-Hoc Output Names for Collisions, Skip the Later File, and Keep a File Both Origins Reach as a Profile File](0152-check-ad-hoc-output-names-for-collisions.md) |
| 0153 | [Replace the Two Search Tools with One `search_strings`, Matching with ripgrep and Scanning Other Binaries for the Pattern's Encoded Bytes](0153-replace-the-two-search-tools-with-one-search-strings.md)（バイナリへの正規表現はADR-0188が置き換えた） |
| 0154 | [Give Several Files to One ripgrep, and End a `search_strings` Page at the Deadline](0154-batch-small-files-into-one-ripgrep-and-end-a-search-page-at-the-deadline.md) |
| 0155 | [Do Not Extract an Empty File Whose Name Has the Shape of a Short Name](0155-skip-empty-files-with-a-short-name-shape.md) |
| 0156 | [Extract the Strings of NTFS Free Clusters into a Derived Artifact That `search_strings` Reads](0156-extract-strings-from-ntfs-free-clusters-into-a-derived-artifact.md)（一致しないボリュームはADR-0226） |
| 0157 | [Write Every pstrings TSV with LF Line Ends, on Every OS](0157-write-pstrings-tsv-with-lf-on-every-os.md) |
| 0158 | [Store Chromium's Content Settings and Permission Actions from `Preferences`](0158-store-chromium-content-settings-and-permission-actions.md) |
| 0159 | [Store the Older Layouts of `Top Sites` and Firefox's Permissions, Downloads and Logins as Capabilities of Their Own](0159-store-the-older-layouts-of-top-sites-firefox-permissions-downloads-and-logins.md) |
| 0160 | [Read Internet Explorer's WebCache and `index.dat` In-House, in `browser_dir`](0160-read-internet-explorer-webcache-and-index-dat-in-house.md)（`iedownload`の4つ目・5つ目の文字列はADR-0179） |
| 0161 | [Keep Hayabusa's Error Log in the Case and Report Each Unreadable EVTX File](0161-keep-hayabusa-error-log-in-the-case.md) |
| 0162 | [Rebuild a Pattern-B Store by Carrying the Other Sources' Rows Over](0162-rebuild-pattern-b-store-carrying-rows-over.md) |
| 0163 | [Observe Cancellation Cooperatively in In-House Runners, Without a Task Timeout](0163-observe-cancellation-cooperatively-in-in-house-runners.md) |
| 0164 | [Generalize Ad-Hoc Jobs into a Tool Catalog, and Keep Their Results Until Deleted](0164-generalize-ad-hoc-jobs-into-a-tool-catalog-and-keep-their-results.md) |
| 0165 | [Record the External Tool's Version in Run Results, Once per Runner per Run](0165-record-the-external-tools-version-in-run-results.md) |
| 0166 | [Find PE Headers in Process Memory with Our Own Plugin, and Dump a Region As It Is](0166-find-pe-headers-in-process-memory-with-our-own-plugin.md) |
| 0167 | [Run Analysis Tools on One File of an Artifact, Starting with YARA-X and Refusing `include`](0167-run-analysis-tools-on-one-file-of-an-artifact-starting-with-yara-x.md) |
| 0168 | [Carve a Byte Range out of a File into a Derived Artifact, and Rename `memory_dump` to `derived_files`](0168-carve-a-byte-range-into-a-derived-artifact-and-rename-memory-dump.md) |
| 0169 | [Add PE Information, Detect It Easy, capa and FLOSS as File Tools, One Table per Tool and One Item per Row](0169-add-pe-information-detect-it-easy-capa-and-floss-as-file-tools.md)（決定10のDetect It Easyの警告はADR-0211が置き換えた） |
| 0170 | [Select Server-Side YARA Rule Sets by Name, and Scan a Directory of an Artifact](0170-select-server-side-yara-rule-sets-by-name-and-scan-a-directory.md)（YARA Forgeの版の固定はADR-0225） |
| 0171 | [List the Ad-Hoc Tools a Server Can Run, with Their Choices, in a Tool of Its Own](0171-list-the-ad-hoc-tools-a-server-can-run.md) |
| 0172 | [Keep Operator YARA Rules in `config/yara-rules/`, Named in `mcp.yaml`, and Ship One Sample Rule Set](0172-keep-operator-yara-rules-in-config-yara-rules-and-ship-a-sample.md) |
| 0173 | [Shrink the Discovery Responses, Filter Ad-Hoc Results, Accept Hexadecimal Addresses, and Check the Executable at Acceptance](0173-shrink-discovery-responses-filter-adhoc-results-and-accept-hex-addresses.md)（`list_capabilities`の要約はADR-0235） |
| 0174 | [Publish the Investigation Guide by Cross-Cutting Topic, from One Packaged File per Topic](0174-publish-the-investigation-guide-by-cross-cutting-topic.md) |
| 0175 | [Add the Disk Topics to the Investigation Guide, and Require a Coverage List in Its Report](0175-add-the-disk-topics-and-require-a-coverage-list.md) |
| 0176 | [Add `not_contains` and `not_prefix`, Each Taking One String, and Keep Refusing an Empty `not_in`](0176-add-not-contains-and-not-prefix-and-keep-refusing-an-empty-not-in.md)（文字列の演算子の値はADR-0220） |
| 0177 | [Name the Arguments a Cursor Does Not Match, and Stop Binding `fields` in `get_adhoc_result`](0177-name-the-arguments-a-cursor-does-not-match.md) |
| 0178 | [Return the Derived Artifacts an Operation Produced as `derived_artifact_ids`, for Extraction Too](0178-return-derived-artifact-ids-for-extraction-too.md) |
| 0179 | [Name the Fourth and Fifth `iedownload` Strings by the Shape of the Fourth, Not by the Container](0179-name-iedownload-strings-by-the-shape-of-the-fourth.md) |
| 0180 | [Let Memory Capabilities Be Summarized by Their Integer Columns](0180-let-memory-capabilities-be-summarized-by-integer-columns.md) |
| 0181 | [Read Bytes as a Hexdump, Count FLOSS Strings' Characters, and Say That `yr` Reads the File Layout](0181-read-bytes-as-a-hexdump-count-floss-characters-and-note-the-file-layout.md) |
| 0182 | [Filter `get_case_status` by Task State, Report Strings-TSV Bytes Apart, and Stop Searching `segments.tsv`](0182-filter-case-status-report-string-bytes-and-skip-segments.md) |
| 0183 | [Run CyberChef Recipes as an Ad-Hoc Tool, on a File Range or a Value from the Request](0183-run-cyberchef-recipes-as-an-ad-hoc-tool.md) |
| 0184 | [Show the Allocation State of an `index.dat` Record in a Column, Keeping Records the Bitmap Frees](0184-show-the-allocation-state-of-an-index-dat-record.md) |
| 0185 | [Read the EVTX, Prefetch and Registry Keys That Remain in Memory with File Tools and a Volatility Tool, and Report What the Zero-Filled Pages Hid](0185-read-evtx-prefetch-and-registry-keys-from-memory-files.md) |
| 0186 | [Report a Host Out of Memory as `E_RESOURCE_EXHAUSTED`, Not as Unreadable Evidence](0186-report-a-host-out-of-memory-as-e-resource-exhausted.md) |
| 0187 | [Always Return the Time Columns of a Pattern-B Row, and Make `registry_entries` Pattern B with the Times RECmd's Plugins Write](0187-return-pattern-b-time-columns-always-and-make-registry-entries-pattern-b.md) |
| 0188 | [Search Regular Expressions in Binaries as Bytes, with a Byte Range](0188-search-regular-expressions-in-binaries-as-bytes.md)（ADR-0153のバイナリへの正規表現の決定を置き換える） |
| 0189 | [Suggest Close Field Names, Count the Zero Pages of Each Derived File, and Allow Four File Jobs at Once](0189-suggest-close-field-names-count-zero-pages-and-allow-four-file-jobs.md) |
| 0190 | [Read `LayerData` from the Layer Directly, and Warn Once for an Ad-Hoc Path That No Volume Has](0190-read-layer-data-directly-and-warn-once-for-an-ad-hoc-path-missing-everywhere.md) |
| 0191 | [Bound Each Registry Value by Length, Read a Long Value in Parts, and Return 100 Rows by Default](0191-bound-registry-values-by-length-and-read-long-values-in-parts.md) |
| 0192 | [Bound Every Returned String by Length in `query_records`, `query_by_intent` and `get_adhoc_result`, and Mark Cut Values by JSON Pointer](0192-bound-every-returned-string-by-length-in-query-and-adhoc-results.md) |
| 0193 | [Accept 0 and 1 as Well as true and false in Filters on Boolean Columns](0193-accept-0-and-1-for-boolean-filters.md) |
| 0194 | [Store MFTECmd's `ResidentDataDecoded` in a Column of `mft_entries`, as Written](0194-store-mftecmd-resident-data-decoded-as-a-column.md) |
| 0195 | [Take SRUM out of the `program_execution` Intent](0195-take-srum-out-of-the-program-execution-intent.md) |
| 0196 | [Wait in `get_operation_status` Until Any of Several Operations Ends](0196-wait-for-any-of-several-operations-in-get-operation-status.md)（既に終わった操作の扱いはADR-0261が置き換えた） |
| 0197 | [Filter `query_registry_adhoc` by a Key's Last-Write Time, and List the Keys Written in a Range with yarp](0197-filter-registry-queries-by-key-write-time-and-list-written-keys.md) |
| 0198 | [Mark the Rows RECmd Recovered as `is_deleted` by Asking Twice, and Start a Search Row's Key Path with the Root's Name](0198-mark-recovered-registry-rows-and-name-the-root-in-search-rows.md) |
| 0199 | [Replay a Single `.LOG1` or `.LOG2` in `ShellBagRunner` When yarp's Automatic Recovery Refuses It](0199-replay-a-single-transaction-log-in-shellbag-runner.md) |
| 0200 | [Emulate Windows Samples with speakeasy as an Ad-Hoc File Tool, and Register the Code They Build](0200-emulate-windows-samples-with-speakeasy-as-an-ad-hoc-file-tool.md) |
| 0201 | [Refer to a Value of a Tool's Result as a File Tool's Input, and Let Derivations Read Extracted Files](0201-refer-to-a-result-value-as-a-file-tools-input-and-derive-from-extracted-files.md)（結果を持たずに終わったジョブの`reason`はADR-0221。`key_path`の形はADR-0237） |
| 0202 | [Walk Each Page-Table Page Once in `ProcessStrings` Instead of Calling `mapping()` over Every Layer](0202-walk-page-tables-once-in-process-strings.md) |
| 0203 | [End a Page of `query_records`, `query_by_intent` and `get_adhoc_result` at a Bound on the Response's Size](0203-end-a-query-page-at-a-response-size-bound.md)（`query_registry_adhoc`と監査の警告の分はADR-0238） |
| 0204 | [Name the Source in `_ref` by the Runner's Class Name Alone](0204-name-the-source-in-ref-by-the-runner-class-name.md) |
| 0205 | [Bound Every Returned Array by Its Number of Items in `query_records`, `query_by_intent` and `get_adhoc_result`](0205-bound-every-returned-array-by-its-number-of-items.md)（`max_array_items`の下限はADR-0220） |
| 0206 | [Return a Tool Error as TextContent Only, Without `structuredContent`](0206-return-a-tool-error-as-text-content-only.md) |
| 0207 | [Return `parent_record_count` from `get_case_status` for Pattern-B Capabilities](0207-return-parent-record-count-from-get-case-status.md) |
| 0208 | [Analyze Memory with MemProcFS's Forensic Mode as One Capability per CSV, Run in Its Own venv](0208-analyze-memory-with-memprocfs-forensic-mode.md)（同梱の有効・無効はADR-0215、導入元はADR-0231） |
| 0209 | [Take the YARA Library for MemProcFS on Linux from Its Release Tarball](0209-take-the-yara-library-for-memprocfs-on-linux-from-its-release.md)（Superseded by ADR-0231） |
| 0210 | [Stop When the Host Lacks the OS Library MemProcFS Loads, and Name the Required OS Packages](0210-stop-when-a-host-library-a-managed-tool-loads-is-missing.md) |
| 0211 | [Stop `setup-tools` When Detect It Easy or the .NET Runtime Is Missing](0211-stop-setup-tools-when-detect-it-easy-or-the-dotnet-runtime-is-missing.md) |
| 0212 | [Report What `pe_headers` Could Read in a Result-Level `coverage` Key, Counting Only Unbacked Executable Regions](0212-report-what-pe-headers-could-read-in-a-coverage-key.md) |
| 0213 | [Attribute Memory Strings with the MemProcFS PFN Database and Keep the Volatility Plugin as `string_mappings.StringMappings`](0213-attribute-memory-strings-with-the-memprocfs-pfn-database-and-keep-the-volatility-plugin-as-string-mappings.md) |
| 0214 | [Widen `E_DISK_FULL` to Any Place the Server Writes, and Name the Kind of Place in `details.location`](0214-name-the-place-that-is-full-in-e-disk-full.md) |
| 0215 | [Ship the MemProcFS Capabilities Enabled, Like Volatility](0215-ship-the-memprocfs-capabilities-enabled-by-default.md) |
| 0216 | [Probe the Temp Directory for the Ad-Hoc Tools That Extract Themselves There](0216-probe-the-temp-directory-for-tools-that-extract-themselves-there.md) |
| 0217 | [Report the Pages a Region Dump Could Not Read in `absent_pages`, Beside `zero_pages`](0217-report-the-pages-a-region-dump-could-not-read.md) |
| 0218 | [Read Process Regions and PE Headers with MemProcFS as `memprocfs.vad_dump` and `memprocfs.pe_headers`, and Keep the Volatility Tools](0218-read-process-regions-and-pe-headers-with-memprocfs.md) |
| 0219 | [Rename the Volatility Capability Prefix from `mem_` to `vol_`](0219-rename-the-volatility-capability-prefix-to-vol.md) |
| 0220 | [Split the Not-Ready Result Code, Let the Text-Matching Operators Take Arrays, and Allow `max_array_items: 0`](0220-split-the-not-ready-result-code-and-widen-the-text-operators.md) |
| 0221 | [Tell an `input_ref` to an Ended Job from One to a Running Job](0221-tell-an-input-ref-to-an-ended-job-from-one-to-a-running-job.md) |
| 0222 | [Answer a Condition on an Integer Beyond 64 Bits by the Comparison Itself](0222-answer-an-integer-beyond-64-bits-by-the-comparison.md) |
| 0223 | [Bound the Size of `where`, and Bind a Long Argument in a Cursor by Its SHA-256](0223-bound-where-and-bind-long-cursor-arguments-by-digest.md) |
| 0224 | [List and Extract Archives with 7-Zip, Writing the Files Ourselves](0224-list-and-extract-archives-with-7-zip.md) |
| 0225 | [Follow the Latest YARA Forge Release Instead of Pinning It](0225-follow-the-latest-yara-forge-release.md) |
| 0226 | [Let a Profile Apply the Unallocated Strings Target to Unmatched NTFS Volumes](0226-apply-unallocated-strings-to-unmatched-ntfs-volumes.md) |
| 0227 | [Expand Compressed Memory Images into pstrings, with Physical Addresses as Offsets](0227-expand-compressed-memory-images-into-pstrings.md)（`hiberfil.sys`を主イメージにしない点はADR-0228、`leechcorepyc`で読む点はADR-0231） |
| 0228 | [Analyze a Hibernation File as the Main Image with MemProcFS](0228-analyze-a-hibernation-file-as-the-main-image-with-memprocfs.md) |
| 0229 | [Record the Applied Profile of Each Volume in the Extract Manifest](0229-record-the-applied-profile-of-each-volume.md) |
| 0230 | [Install the Run-Time Libraries MemProcFS Needs on Linux](0230-install-the-run-time-libraries-memprocfs-needs-on-linux.md)（Superseded by ADR-0231） |
| 0231 | [Install MemProcFS from Its Release Archives and Read Hibernation Files Through LeechCore's C Interface](0231-install-memprocfs-from-its-release-archives.md) |
| 0232 | [Extract the Strings of Windows Compressed-Memory Pages with Their Owners](0232-extract-strings-of-compressed-memory-pages-with-their-owners.md) |
| 0233 | [Return the Rich Header, the Data Directories and the Certificates of a PE](0233-return-the-rich-header-data-directories-and-certificates-of-a-pe.md) |
| 0234 | [Bundle the Forensic Method in the Client Skill](0234-bundle-the-forensic-method-in-the-client-skill.md) |
| 0235 | [Return Only Capability Names, Grouped by Prefix, from `list_capabilities` Without `capability`](0235-return-only-capability-names-from-list-capabilities.md) |
| 0236 | [Warn When Every Source a Query Reads Completed Without Rows](0236-warn-when-every-source-read-completed-without-rows.md) |
| 0237 | [Accept Registry Key Paths Without the Root Name, and Name Missing Keys and Unreadable Hives](0237-accept-registry-key-paths-without-the-root-name.md)（RECmdの行の位置はADR-0240） |
| 0238 | [Bound the Size of a `query_registry_adhoc` Response](0238-bound-the-size-of-a-registry-ad-hoc-response.md) |
| 0239 | [Store File Extensions Without the Dot in `usn_journal`, `mft_entries` and `amcache_file_entries`](0239-store-file-extensions-without-the-dot.md) |
| 0240 | [Read RECmd's Own Lines by Their Place in Its Output](0240-read-recmds-own-lines-by-their-place.md) |
| 0241 | [Stop yarp's Recursion on a Key Name with a Backslash, and Treat Such a Hive's Key Times as Unreadable](0241-stop-yarps-recursion-on-a-key-name-with-a-backslash.md) |
| 0242 | [Read a Tool's Line Only Where It Names a Path the Server Gave It, and Keep a 7-Zip Comment out of the Archive Header](0242-read-tool-lines-only-where-they-name-a-known-path.md) |
| 0243 | [Explain an Empty Result by a Dotted Extension or a Missing Artifact Type, and State the Radix of Registry Numbers](0243-explain-an-empty-result.md) |
| 0244 | [Use Bounded Commands for the Optional Forensic Ledger](0244-use-bounded-commands-for-the-optional-forensic-ledger.md)（Superseded by ADR-0260） |
| 0245 | [Reject a Start Cursor with `count_only`](0245-reject-a-start-cursor-with-count-only.md) |
| 0246 | [Refuse a CyberChef Option Argument That Matches No Listed Choice](0246-refuse-a-cyberchef-option-argument-that-matches-no-choice.md) |
| 0247 | [Do Not Hash the Source Image for an Extraction Preview](0247-do-not-hash-the-source-image-for-an-extraction-preview.md) |
| 0248 | [Cover Every File an Image Reader Opens in the Registered Hash](0248-cover-every-file-an-image-reader-opens-in-the-registered-hash.md) |
| 0249 | [Reuse a Per-File Verification for 24 Hours While Its Attributes Are Unchanged](0249-reuse-a-per-file-verification-for-24-hours-while-its-attributes-are-unchanged.md) |
| 0250 | [Promote a Plugin's Main Name to a Filterable `registry_entries` Column](0250-promote-a-plugins-main-name-to-a-filterable-registry-column.md) |
| 0251 | [Declare What Each `time_kind` Is, and Return It from `list_capabilities`](0251-declare-what-each-time-kind-is-and-return-it-from-list-capabilities.md) |
| 0252 | [Describe Each Memory Time Column in Its Catalog](0252-describe-each-memory-time-column-in-its-catalog.md) |
| 0253 | [Refresh the Verification Record When an MCP Read Recomputes a Whole-File Hash](0253-refresh-the-verification-record-when-an-mcp-read-recomputes-the-hash.md) |
| 0254 | [Describe Each Browser Time Column in Its Catalog](0254-describe-each-browser-time-column-in-its-catalog.md) |
| 0255 | [Carry a Recorded File Hash Forward Through an Extraction, and Hash Each Staged File Once](0255-carry-a-recorded-file-hash-forward-through-an-extraction.md) |
| 0256 | [Accept `evtx_dump` Exit Code 3 as a Partial Read](0256-accept-evtx-dump-exit-3-as-a-partial-read.md) |
| 0257 | [List the Memory Regions a Report Must Account For, Joined at Call Time from What the Case Stores](0257-list-the-memory-regions-a-report-must-account-for.md) |
| 0258 | [Remove Older Tool Versions After a Successful Install](0258-remove-older-tool-versions-after-a-successful-install.md) |
| 0259 | [Warn When a Link Keeps a Large File's Verification from Being Reused](0259-warn-when-a-link-keeps-a-verification-from-being-reused.md) |
| 0260 | [Keep the Investigation Record on the Server, with Every Report as a Saved Milestone](0260-keep-the-investigation-record-on-the-server-with-every-report-as-a-milestone.md)（ADR-0244を置き換える） |
| 0261 | [Exclude Operations That Have Already Ended from the Wait in `get_operation_status`](0261-exclude-ended-operations-from-the-wait-in-get-operation-status.md) |
| 0262 | [Fill a Cited Row's Context Key Columns from Its `_ref`](0262-fill-a-cited-rows-context-key-columns-from-its-ref.md) |
| 0263 | [Always Return the Columns That Identify a Row](0263-always-return-the-columns-that-identify-a-row.md) |
| 0264 | [Report the Rows Dropped for Being Null When a Result Is Empty](0264-report-the-rows-dropped-for-being-null-when-a-result-is-empty.md) |
| 0265 | [Match Substrings of the Values in `details`](0265-match-substrings-of-details-values.md) |
| 0266 | [Store the Columns of Old-Format Amcache File Entries](0266-store-the-old-format-amcache-file-entries.md) |
| 0267 | [Pair Source and Destination Columns in `event_timeline`](0267-pair-source-and-destination-columns-in-event-timeline.md) |
| 0268 | [Fill the Dimension Columns of Hayabusa Rows from `AllFieldInfo`](0268-fill-hayabusa-row-dimensions-from-allfieldinfo.md) |
| 0269 | [Show Where the Same Path Exists in `E_EVIDENCE_NOT_FOUND`](0269-show-where-the-same-path-exists-in-evidence-not-found.md) |
| 0270 | [Publish an Empty Write Scope at the Reservation for Operations That Write No Normalized Store](0270-publish-an-empty-write-scope-at-the-reservation.md)（ADR-0024を補う） |
| 0271 | [Allow a PEP 440 Pre-Release Suffix in the Product Version](0271-allow-a-pep-440-pre-release-suffix-in-the-product-version.md) |
| 0272 | [Name the Memory Region Coverage Tool and Its Result Without an Operating System](0272-name-the-memory-region-coverage-tool-and-its-result-without-an-os.md) |
| 0273 | [Return Every `files_loaded` Entry](0273-return-every-files-loaded-entry.md) |
| 0274 | [Read Prefetch In-House on Every Platform and Drop PECmd](0274-read-prefetch-in-house-on-every-platform.md) |
| 0275 | [Store a Volatility Date Before 1601 as Absent, and Convert FILETIMEs the Same Way on Every Host](0275-reject-dates-before-1601-from-volatility.md)|
| 0276 | [Save Triage Reports by Default](0276-save-triage-reports-by-default.md) |
| 0277 | [Keep the Unreadable Value Name Handling After the Upstream Fix](0277-keep-the-unreadable-value-name-handling-after-the-upstream-fix.md)（ADR-0044を補う） |
| 0278 | [Support Python 3.13 Only](0278-support-python-3-13-only.md)                                                                                          |
| 0279 | [Run MemProcFS with UTC as Local Time](0279-run-memprocfs-with-utc-as-local-time.md)（Superseded by ADR-0283） |
| 0280 | [End a Task Process When Its Parent Process Dies](0280-end-a-task-process-when-its-parent-dies.md) |
| 0281 | [Require Hayabusa 4.6 and Keep Its SACL Rules Enabled](0281-require-hayabusa-4-6-and-keep-its-sacl-rules-enabled.md) |
| 0282 | [Search Indicators Across a Case as a Background Job](0282-search-indicators-across-a-case-as-a-background-job.md) |
| 0283 | [Require MemProcFS 5.19.8 Outside Windows Instead of Running It in UTC](0283-require-memprocfs-5-19-8-outside-windows.md) |
| 0284 | [Report What Each Event Log File Covers](0284-report-what-each-event-log-file-covers.md) |
| 0285 | [Use a Re-dated File of the Same Version When the Pinned One Is Gone](0285-use-a-redated-file-of-the-same-version-when-the-pinned-one-is-gone.md) |
| 0286 | [Answer a Failed Extraction Preview with Its Own Error Code](0286-answer-an-extraction-preview-failure-with-its-own-code.md) |
| 0287 | [Do Not Take `maxsize` for `VadRegExScan`](0287-do-not-take-maxsize-for-vadregexscan.md) |
| 0288 | [Ship `vol_windows_statistics` Disabled](0288-ship-windows-statistics-disabled.md) |
| 0289 | [Compare Record Header Times in Event Log Coverage](0289-compare-record-header-times-in-event-log-coverage.md) |
| 0290 | [Keep Shortcuts at Their Volume Paths](0290-keep-shortcuts-at-their-volume-paths.md) |
| 0291 | [Keep What the EZ Tools Report About Damaged and Unusual Files](0291-keep-what-the-ez-tools-report-about-damaged-files.md) |
| 0292 | [Extract From a Collection Folder With the Disk Image Profiles](0292-extract-from-a-collection-folder.md) |
| 0293 | [Read More Persistence Locations With a RECmd Batch](0293-read-more-persistence-locations-with-a-recmd-batch.md) |
| 0294 | [Parse Task Definitions, Defender Logs and PowerShell History With Juntei](0294-parse-tasks-defender-logs-and-powershell-history-with-juntei.md) |
| 0295 | [Read OneDrive Sync Databases and Logs With Own Parsers](0295-read-onedrive-sync-databases-and-logs-with-own-parsers.md) |
| 0296 | [Extract Persistence Files Into a File Collection](0296-extract-persistence-files-into-a-file-collection.md) |
| 0297 | [Read BITS Queues With an Own Parser](0297-read-bits-queues-with-an-own-parser.md) |
| 0298 | [Read the Search Index, Timeline, CryptoAPI URL Cache and Web Logs With Juntei](0298-read-search-index-timeline-url-cache-and-web-logs-with-juntei.md) |
| 0299 | [Take Shortcuts From Documents and OneDrive](0299-take-shortcuts-from-documents-and-onedrive.md) |
| 0300 | [Read Host Settings, Service Account Hives and Text Records](0300-read-host-settings-service-hives-and-text-records.md) |
| 0301 | [Read RDP Bitmap Caches With Juntei and Show Their Tiles as Sheets](0301-read-rdp-bitmap-caches-with-juntei-and-show-tile-sheets.md) |
| 0302 | [Read Office VBA Source With oletools](0302-read-office-vba-source-with-oletools.md) |
| 0303 | [Read Text From RDP Cache Sheets With Tesseract](0303-read-text-from-rdp-cache-sheets-with-tesseract.md) |
| 0304 | [Read Windows Notification Databases With an Own Parser](0304-read-windows-notification-databases-with-an-own-parser.md) |
| 0305 | [Refuse Links in the Output Paths of a Case](0305-refuse-links-in-the-output-paths-of-a-case.md) |
| 0306 | [Read PCA Logs With Juntei](0306-read-pca-logs-with-juntei.md) |
| 0307 | [Read Remote Access Tool Logs With Juntei](0307-read-remote-access-tool-logs-with-juntei.md) |
| 0309 | [Read Outlook Mail With Juntei](0309-read-outlook-mail-with-juntei.md) |
| 0310 | [Install Tesseract With setup-tools](0310-install-tesseract-with-setup-tools.md) |
| 0311 | [Read Notifications That the Write-Ahead Log Removes](0311-read-notifications-that-the-write-ahead-log-removes.md) |
| 0312 | [Serve Ad-hoc Tool Notes With the Calls That Need Them](0312-serve-ad-hoc-tool-notes-with-the-calls-that-need-them.md) |
| 0313 | [Export a Saved Report as One Inert HTML File](0313-export-a-saved-report-as-one-inert-html-file.md) |
| 0315 | [Link Observation Markers of a Report to Their Sources](0315-link-observation-markers-of-a-report-to-their-sources.md) |
| 0318 | [Name Rows in a Report Without Recording Observations](0318-name-rows-in-a-report-without-recording-observations.md) |

- 目的: 設計書は「あるべき姿の最終形態」を書く場であり、選定の経緯・却下した代替案・その根拠を残す場を持たない。ADRはその履歴を担う。
- 使い分け: 現在の仕様は`design/`が正本。ADRは決定時点の記録であり、現在の仕様の説明としては読まない。
- 起こす基準: 複数の妥当な選択肢があり、選ばなかった側の理由を後から問われうる決定。
- 記述言語: **ADRは英語で書く**（`design/`配下と本索引は日本語のまま）。見出しは`## Context` / `## Decision` / `## Alternatives Considered` / `## Consequences` / `## Revisit When` / `## References`、冒頭のメタ情報は`Status` / `Date` / `Scope`で統一する。設計書内の章タイトルを指すときは原文の日本語をそのまま引用する。

**ADRは書き換えない。** 決定が覆った場合も本文は当時のまま残し、新しいADRを起こして古い側の`Status`だけを更新する。記録を書き換えると「なぜ当時その判断が妥当だったか」が失われ、同じ検討を繰り返すことになるためである。誤字修正、個人情報を伏せるための値の置き換え（機器の識別子を作り物にする等。決定の内容は変えない）、下表のステータス遷移のみを例外とする。

| ステータス               | 意味                                                    |
| ------------------------ | ------------------------------------------------------- |
| `Proposed`               | 提案済み・未決定。合意前のADRを共有する場合に用いる     |
| `Accepted`               | 採用済み。対応する仕様は`design/`に反映されている       |
| `Superseded by ADR-NNNN` | 後続のADRに置き換えられた。本文は当時のまま残す         |
| `Deprecated`             | 前提が消滅し、置き換えるADRもない（当該機能の廃止など） |

新しいADRを起こす側は、置き換える対象を`## Context`で明示し、`## References`に旧ADRへのリンクを置く。番号は連番で、欠番も再利用もしない。
