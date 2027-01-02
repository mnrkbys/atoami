# AtoAmi (跡編み)

AtoAmi follows an intruder's trail through the traces left on disk and in memory, and
helps you weave them into a single timeline. Every finding can cite the exact records
behind it.

The name (跡編み, ah-toh-ah-mee) comes from the Japanese *ato* (跡, trace) and *ami* (編み, weaving).

Turn disk images, memory captures and collected files into a searchable forensic case.
Run the analysis locally, then use a Model Context Protocol (MCP) client to investigate
across hosts. The included triage skill produces an initial report with sources and
coverage gaps. Follow up in the same conversation to check a claim against the records.

The current alpha is `v2026.12.0a4`, a calendar version (CalVer) tag on GitHub.
Install from the source tree. This alpha is not on PyPI.

## Supported artifacts

Register a disk image such as an E01 or raw image (`disk_image`) and extract
files for analysis. For memory analysis, register a directory containing the
capture and any accompanying page files (`memory_dir`). The output folder of the
Kumade collector (`collection_dir`) is extracted like a disk image. You can also register
collected evidence directly, including event logs, Registry hives, NTFS metadata,
browser profiles and file collections.

Each capability groups related records that you can query across hosts.
The following are common starting points.

- Logons and other events in Windows event logs
- Registry settings and startup entries
- NTFS file metadata and changes recorded in the master file table and USN journal
- Program execution traces in Prefetch and file access traces in shortcuts and Jump Lists
- Visits and downloads in Chromium-based browsers and Firefox
- Processes, loaded modules and network connections in Windows memory captures
- Scheduled tasks, BITS transfers, Office macros and records of remote access tools
- OneDrive sync records, Windows notifications and RDP client bitmap caches
- Outlook mail items and the names, sizes and hashes of their attachments

See [Supported artifacts and capabilities](docs/supported-artifacts.md) for the
input types and analysis available for each.

## Highlights

Most parsers are written for this project and read the files directly. A few examples,
each with the decision record that explains it:

- **NTFS paths of deleted directories.** `$UsnJrnl:$J` is read in the process and walked
  backwards to restore the full paths that `$MFT` alone no longer holds, following the
  [UsnJrnl Rewind](https://cybercx.com.au/blog/ntfs-usnjrnl-rewind/) technique
  ([ADR-0064](docs/adr/0064-parse-the-usn-journal-in-house.md)).
- **`$LogFile` events.** `$LogFile` is parsed in the process, and the redo and undo
  operations are rebuilt into events such as file creation, deletion, rename and
  timestamp change, kept beside the raw log records
  ([ADR-0052](docs/adr/0052-parse-logfile-in-house.md),
  [ADR-0057](docs/adr/0057-reconstruct-the-file-record-layout-from-the-log.md),
  [ADR-0062](docs/adr/0062-make-events-of-truncation-streams-links-and-attribute-changes.md)).
- **Dirty ESE databases.** SRUM and UAL databases copied while in use are recognized by
  their header, and their transaction logs are replayed onto a copy of the database
  ([ADR-0074](docs/adr/0074-replay-ese-transaction-logs-in-house-onto-a-copy.md),
  [ADR-0080](docs/adr/0080-share-one-ese-log-replay-per-database.md)).
- **Dirty registry hives.** A hive with changes pending in its transaction logs is
  detected from its header, and the logs are collected with the hive and replayed by
  the tools that read it
  ([ADR-0015](docs/adr/0015-dirty-hive-detection.md),
  [ADR-0013](docs/adr/0013-registry-transaction-logs-in-extract.md),
  [ADR-0199](docs/adr/0199-replay-a-single-transaction-log-in-shellbag-runner.md)).
- **Prefetch files.** They are read in-house, and the compressed files of Windows 10 and 11
  are decompressed with an in-house MS-XCA decoder
  ([ADR-0030](docs/adr/0030-decode-mam-prefetch-with-an-in-house-ms-xca-decoder.md)).
- **Chromium session, LevelDB and IndexedDB data.** Session files, LevelDB stores
  (Local Storage, Session Storage) and IndexedDB values are decoded from the format.
  The updates and deletions that the files still hold are kept as rows, and damaged
  blocks are skipped with a warning
  ([ADR-0094](docs/adr/0094-parse-chromium-snss-in-house-one-row-per-command.md),
  [ADR-0096](docs/adr/0096-read-leveldb-in-house-and-keep-every-record.md),
  [ADR-0097](docs/adr/0097-decode-chromium-indexeddb-values-in-house-into-json.md)).
- **Browser secrets.** Chromium cookie values and saved passwords, and Firefox saved
  logins, are decrypted from a secrets file that stays outside the case. It holds Windows
  passwords or master keys (used with the key files collected from the disk image), the
  Firefox primary password, or the browser keys themselves. The decrypted values are stored
  beside the encrypted ones
  ([ADR-0120](docs/adr/0120-decrypt-browser-secrets-from-ephemeral-run-inputs.md),
  [ADR-0127](docs/adr/0127-accept-an-nt-hash-and-derive-domain-account-master-keys.md),
  [ADR-0128](docs/adr/0128-accept-raw-dpapi-master-keys-and-browser-keys.md)).
- **Who owns a memory string.** For a Windows memory image, a string found at an offset
  is traced, where the image allows it, to the process, the kernel or the page file that
  holds it, and the strings of compressed-memory pages are extracted with their owners,
  which can be several
  ([ADR-0213](docs/adr/0213-attribute-memory-strings-with-the-memprocfs-pfn-database-and-keep-the-volatility-plugin-as-string-mappings.md),
  [ADR-0232](docs/adr/0232-extract-strings-of-compressed-memory-pages-with-their-owners.md)).
- **Citable records.** Every normalized record that `query_records` and `query_by_intent`
  return carries a `_ref` that names its case, host, artifact, capability, source and row,
  so a finding can cite the exact record
  ([ADR-0204](docs/adr/0204-name-the-source-in-ref-by-the-runner-class-name.md)).

## Getting started

We tested the analysis workflow on Linux. Windows support is experimental.

### Antivirus software on Windows

Microsoft Defender or another antivirus product may detect files that AtoAmi
handles, and may quarantine them.

- **Tools and their dependencies.** During setup on Windows, Defender has
  detected a temporary file of [`pypykatz`](https://github.com/skelsec/pypykatz) (a Volatility dependency) in the uv
  cache, and the compiled [YARA Forge](https://github.com/YARAHQ/yara-forge) rules (`core.yarc`) that setup writes under
  `%TEMP%` to check them. See the detected path under Windows Security > Virus &
  threat protection > Protection history, and whether setup failed. A detection
  of a temporary file does not mean that an installed tool is damaged. Do not
  restore a detected file only because setup wrote it. If an installed tool is
  incomplete, running setup again may not restore the missing file: delete only
  that tool's folder under `tools/` (tools that setup installs together, such as
  the EZ Tools, share one), for a Python package run
  `uv cache clean <package>`, and install it again.
- **YARA scans.** A scan writes the compiled rules into its job folder under
  `cases_dir`, where Defender has quarantined those of the `forge-core` rule set.
  The scan then fails with `E_TOOL_EXEC_FAILED` and names antivirus software as a
  possible cause. In the same test `forge-extended` and `forge-full` ran without an
  exclusion.
- **Evidence.** Evidence can contain real malware. If a copy of it is
  quarantined or removed, AtoAmi reports `E_INPUT_HASH_MISMATCH` or cannot read
  the file.
- **Exclusions.** AtoAmi does not change your antivirus settings. Consider an
  exclusion only on a dedicated analysis machine or an isolated VM where you do
  static analysis and never open or execute evidence, and limit it to
  `cases_dir` and the folder that holds the registered evidence. It does not
  cover the temporary files of setup under `%TEMP%`. Do not extend it to
  `tools/`, the repository or your user profile. It lowers protection: malware
  in an excluded folder may be neither detected nor blocked. It also does not
  turn off every protection feature, so detections can still happen. Remove the
  exclusion when you finish. We do not recommend exclusions on a computer you
  use for daily work.

  On a dedicated analysis machine or an isolated VM, use PowerShell as an
  administrator, with your `cases_dir` in place of the example path. Before the
  analysis, list the current exclusions, and add the folder if it is not there:

  ```powershell
  (Get-MpPreference).ExclusionPath
  ```

  ```powershell
  Add-MpPreference -ExclusionPath "D:\atoami-cases"
  ```

  When you have finished the analysis, remove the exclusion if you added it here:

  ```powershell
  Remove-MpPreference -ExclusionPath "D:\atoami-cases"
  ```

  On a computer managed by an organization, a policy may block the change; ask its
  administrator instead of working around it.

See [where to put the case directory on Windows](docs/design/04-case-artifact-management.md#windowsでのケースディレクトリの置き場所)
(in Japanese).

### Install on Linux

Use an x86-64 analysis machine with git and enough space for the input,
extracted files and results. First
[install uv](https://docs.astral.sh/uv/getting-started/installation/), which sets
up the Python environment. AtoAmi needs Python 3.13, but you do not have to
install it yourself: on Linux and Windows, `uv sync` downloads it if it is missing.

Clone the repository and run the following commands from its root.

```sh
git clone https://github.com/mnrkbys/atoami.git
cd atoami
```

Install ICU, libusb 1.0, OpenSSL 3 and libatomic, using the package names of your
distribution. For example, on Ubuntu 26.04 (`libicu78` is the ICU package of that release):

```sh
sudo apt install libicu78 libusb-1.0-0 libssl3t64 libatomic1
```

Install the [Detect It Easy](https://github.com/horsicq/DIE-engine/releases)
package for your distribution. Its command-line tool must be on `PATH` before setup.

```sh
diec --version
uv sync
uv run atoami setup-tools install --all
```

Setup downloads third-party tools into `tools/` and records their paths in
`config/tools.yaml`. It needs network access, and `uv sync` fetches two
dependencies from GitHub with git. When setup succeeds, the JSON it prints shows
`status: success` for every tool. Review the
[tool sources](config/setup-tools.yaml) and their licenses before installation.

### Install on Windows

Windows support is experimental. Read [Antivirus software on Windows](#antivirus-software-on-windows)
first, and use an x86-64 machine with enough space, as on Linux.

1. Install [Git](https://git-scm.com/downloads/win) and
   [uv](https://docs.astral.sh/uv/getting-started/installation/). uv provides Python 3.13.
2. Install the x64 [.NET 10 runtime](https://dotnet.microsoft.com/download/dotnet/10.0),
   which the EZ Tools (RECmd and others) need. Without it setup stops with
   `E_SETUP_DOTNET_NOT_FOUND`.
3. Open a new PowerShell window and run the following commands. Administrator rights
   are not needed.

```powershell
git clone https://github.com/mnrkbys/atoami.git
cd atoami
uv sync
uv run atoami setup-tools install --all
```

Unlike on Linux, setup also installs Detect It Easy. It succeeded when the JSON it
prints shows `status: success` for every tool.

The commands below are the same in PowerShell, but write a command that ends in `\`
on one line. Choose [where to put the case directory](docs/design/04-case-artifact-management.md#windowsでのケースディレクトリの置き場所)
(in Japanese) before you process evidence.

### Process a Windows disk image

Allow tens of minutes to process one host and generate the initial report.
Timing varies with hardware, evidence volume and model. Expect roughly 20–30 minutes
of case preparation and processing for two hosts with disk images and memory captures.
The time grows with the size of the memory captures. Measured examples:

- A disk image of one host (4.7 GB): about 2 minutes.
- A memory capture of one host (2 GB, with a 1.2 GB page file): about 7 minutes.
  `windows.desktops` failed in that run, a
  [known limitation](docs/design/12-open-issues.md) (in Japanese) with this capture.
- Rebuilding a two-host case: about 25 minutes.

Investigation and reporting took another 12–19 minutes.

Use an authorized working copy. Replace the example path with the first E01
segment and keep the other segments beside it. Keep the source available after
registration. The default case directory is `cases/` under the working directory.

```sh
uv run atoami create-case --case-id demo
uv run atoami add-host --case-id demo --host-id ws01 --os windows
uv run atoami add-artifact --case-id demo --host-id ws01 \
  --artifact-id disk01 --type disk_image --path /evidence/workstation.E01
uv run atoami extract --case-id demo --host-id ws01 --artifact-id disk01
uv run atoami run --case-id demo
uv run atoami status --case-id demo
```

Extraction detects the system volume and registers derived inputs such as event
logs and registry hives. Check the [Windows profile](config/extract_profiles/windows-default.yaml)
for the paths it selects. If you already have collected files, use
`uv run atoami add-artifact --type list` to find their input type.
Register them directly and skip disk extraction.

Check failed and skipped tasks before interpreting an empty result. After fixing
a failure, run the same `run` command again to process unfinished work.

One failed task makes `run` exit with code 1 (`E_CASE_RUN_FAILED`) and `status`
report the whole case as `failed`. The results of the completed tasks are still
usable. Some failures repeat on the same input: for example, with Volatility 3
2.28.2, `vol_windows_desktops` fails on some memory images.

### Query the case over MCP

Choose one client. From the repository root, register a local stdio server.
The absolute directory keeps the server on the same configuration and case store
even if the client launches it elsewhere.

```sh
# Codex (user configuration)
codex mcp add atoami -- uv --directory "$PWD" run atoami mcp

# Claude Code
claude mcp add --scope local atoami -- uv --directory "$PWD" run atoami mcp
```

The client starts the server. Only connect a client and model provider authorized
to receive the evidence. The server can read every case in its configured directory
and can start analysis. Treat text from evidence as untrusted data.

Start a new session and try this prompt:

> Use the atoami server to list cases and hosts. For case demo, check the status of
> ws01 and list the available capabilities. If event_timeline is available, use
> query_records to show five events with their sources. Report any warnings.

A warning such as `W_RECMD_HIVE_SKIPPED` means that RECmd did not process one input.
Check its `reason`. `not_found` means that a hive file of the input did not appear in
RECmd's output.

See the [MCP tool catalog](docs/mcp/07-tool-catalog.md) for inputs and results.

### Use the triage skill

We tuned the skill primarily in Codex with GPT-6.2 Sol (high reasoning effort)
and GPT-6.3 Astra (medium reasoning effort).

By default, a fresh subagent in the same client checks the report for consistent
confidence and caveats. It receives only the draft with secrets removed and must
use a provider authorized to receive the evidence. If you decline sharing or no
eligible subagent is available, the reporting agent checks its own draft. The
report states which method it used.

Claude Code 2.1.354 provides the Agent tool by default. In Codex 0.179.0,
`multi_agent_v2` is off by default. To use the configuration we tested, set
`multi_agent_v2 = true` under `[features]` in `~/.codex/config.toml` or start
a session with `codex --enable multi_agent_v2`.

Copy the entire [skill directory](skills/forensic-triage), including its references,
into the project where you start the client. For a fresh installation in this checkout,
run the commands for your client.

```sh
# Codex
mkdir -p .agents/skills
cp -R skills/forensic-triage .agents/skills/

# Claude Code
mkdir -p .claude/skills
cp -R skills/forensic-triage .claude/skills/
```

Start a new session in that directory. In Codex, enter:

```text
$forensic-triage Investigate case demo using atoami. Cite the evidence and identify gaps.
```

In Claude Code, enter:

```text
/forensic-triage Investigate case demo using atoami. Cite the evidence and identify gaps.
```

Then ask a focused question such as “Which records support the earliest sign of
access on ws01, and what other explanations fit them?”

Read the sample report for **DFIR Madness Case 001 (The Stolen Szechuan Sauce)**
in [English](docs/examples/dfirmadness-case001-szechuan-sauce.md) or
[Japanese](docs/examples/dfirmadness-case001-szechuan-sauce.ja.md).

#### Save and reopen an investigation

When you ask for an initial, partial, consolidated or final report, the skill
saves the full report with its sources in the case by default. You do not need
to ask for it. Individual questions and follow-up answers stay in the
conversation unless you request a detailed record. Ask for a consolidated
report in the same conversation to include those answers in the next version.

Before it investigates, the skill is meant to tell you that it will save the
report, that you can decline, and that deleting the case deletes the record.
**You may not see this message**: some clients or models hide it or leave it
out. The skill does not wait for a reply either, so if you do not want the
report saved, say so in your request:

```text
$forensic-triage Investigate case demo using atoami. Do not save the report.
```

The record is `investigation-<generation>.sqlite` in the case directory.
Do not edit the file. Deleting the case deletes the record too. The audit
archive contains no copy. The record can quote evidence, so protect it as
you protect the case.

To keep findings, supporting observations, coverage and each question and
answer as well, ask for a detailed record from the start:

```text
$forensic-triage Investigate case demo using atoami. Keep a detailed investigation record, including follow-up questions and answers.
```

The first line of the final response gives the save status. For a saved
report it includes the case, investigation ID and report number. If the
skill cannot confirm publication, it explains why and gives you the full
redacted report in the conversation. Earlier updates, including
individual sections of an unfinished report, may still be in the case.

A new conversation, or another client, can read the record through an atoami
server that uses the same cases directory. A case can hold several
investigations, each with its own report numbers, so choose one first:

```text
Using atoami, list the investigation records of case demo with their IDs and latest report numbers.
```

Then use that ID in place of `<investigation-id>`:

```text
Using atoami, show the full text of the latest report of investigation <investigation-id> in case demo.
```

```text
$forensic-triage Resume investigation <investigation-id> of case demo from its record. Read the latest report and any recorded changes, then produce a consolidated report.
```

You can also ask for an earlier report or for the changes after a given report.

#### Export a saved report as HTML

To hand a saved report to a reader, write it as one HTML file with an appendix
of the observations it cites and the rows it names. The `[obs:<id>]` and `[row:<mark>]`
markers in the text link to them:

```bash
uv run atoami export-report --case-id demo --investigation-id <investigation-id> --output demo-report.html
```

It takes the latest report unless you give `--report <n>`, and `--cases-dir` if
the case is not under `./cases`. It does not overwrite a file and does not write
under a case directory. The rows can contain secrets, such as passwords on a
command line. `--without-records` leaves them out, but the facts, tool arguments
and cited values remain: check the file before you pass it on. Only saved
reports can be exported, and there is no Word output.

See [`record_investigation`](docs/mcp/07-tool-catalog.md#record_investigation)
and [`get_investigation_record`](docs/mcp/07-tool-catalog.md#get_investigation_record),
and the [triage workflow](docs/forensic-triage.md) (all in Japanese).

## How it works

```mermaid
flowchart LR
    A[Register case, hosts and inputs] -->|Disk image| B[Extract files]
    A -->|Collected files or memory| C[Run analysis tasks]
    B --> C
    C --> D[Runners]
    D --> E[(Normalized SQLite results)]
    E --> F[MCP server]
    F <--> G[Client with triage skill]
```

A task runs one runner on an input for a particular capability. The scheduler
records progress in `status.json`. A runner can skip an unsupported input.
Other tasks can continue after a failure.

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> running
    pending --> canceled
    running --> completed
    running --> failed
    running --> skipped
    running --> canceled
```

An **ad hoc job** handles a separate request such as an on-demand memory analysis.
Its state describes the worker lifecycle. A finished worker can still have failed.

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> expired : Start deadline missed or job abandoned
    pending --> running
    running --> finished : Worker releases the lock
```

For an **MCP operation**, poll `get_operation_status` with the returned operation ID
while the state is `accepted` or `running`. The diagram shows typical outcomes.
An incomplete record can leave the outcome `indeterminate`. Check the evidence
and case status before relying on the result.

```mermaid
stateDiagram-v2
    [*] --> accepted
    accepted --> running
    accepted --> failed
    accepted --> indeterminate
    running --> completed
    running --> canceled
    running --> failed
    running --> indeterminate
```

See the [scheduler](docs/design/07-job-scheduler.md) and
[entry points](docs/design/11-entrypoints.md) for details.

## Limitations

- MCP defaults to stdio. Streamable HTTP binds only to loopback. Remote hosting
  and HTTP authentication are unsupported.
- Analysis coverage depends on the input, operating system and installed tools.
  A report can miss important activity. Verify findings against the original sources.
- Use the CLI to create cases, register evidence and delete data.

## Documentation

The [design documents](docs/index.md) are authoritative in Japanese.
An English edition is planned for the beta period. See also the
[triage workflow](docs/forensic-triage.md) and [contributor guide](CONTRIBUTING.md).

## How we develop the project

AI coding agents (Codex and Claude Code) develop the software under human direction and review.
We write the design before implementation and record key decisions in
[architecture decision records](docs/adr/). The agents review each other's
work. People set the direction and decide which changes to accept.

We do not accept issues or pull requests during the alpha. To report a
vulnerability privately, follow the [security policy](SECURITY.md).

## Related projects and acknowledgments

[Mecha Hayabusa](https://github.com/Yamato-Security/mecha-hayabusa) informed
the investigation workflow and report structure. We also studied
[REA](https://github.com/morluto/rea), [dissect.target](https://github.com/fox-it/dissect.target), [Hindsight](https://github.com/RyanDFIR/hindsight), [NTFS Log Tracker](https://sites.google.com/site/forensicnote/ntfs-log-tracker),
[libscca](https://github.com/libyal/libscca), [libfwsi](https://github.com/libyal/libfwsi), [yarp](https://github.com/msuhanov/yarp) and [Plaso](https://github.com/log2timeline/plaso).

Thanks to the maintainers of the tools and rules used in analysis, including
[Hayabusa](https://github.com/Yamato-Security/hayabusa), [evtx_dump](https://github.com/omerbenamram/evtx), [EZ Tools](https://ericzimmerman.github.io/), [Volatility 3](https://github.com/volatilityfoundation/volatility3), [MemProcFS](https://github.com/ufrisk/MemProcFS), [YARA-X](https://github.com/VirusTotal/yara-x), [YARA Forge](https://github.com/YARAHQ/yara-forge),
[capa](https://github.com/mandiant/capa), [FLOSS](https://github.com/mandiant/flare-floss), [Detect It Easy](https://github.com/horsicq/Detect-It-Easy), [CyberChef](https://github.com/gchq/CyberChef), [Speakeasy](https://github.com/mandiant/speakeasy), [7-Zip](https://www.7-zip.org/), [Tesseract](https://github.com/tesseract-ocr/tesseract) (on Linux, [AlexanderP's AppImage](https://github.com/AlexanderP/tesseract-appimage), not an official build), [pstrings](https://github.com/mnrkbys/pstrings), [ripgrep](https://github.com/BurntSushi/ripgrep) and [Juntei](https://github.com/Yamato-Security/juntei).
See the [setup manifest](config/setup-tools.yaml) for upstream sources.

Public training materials used in evaluation included:

- [DEATHCon 2025 Memory Analysis](https://github.com/kyrre/deathcon-2025-memory-analysis)
  by Kyrre Wahl Kongsgård and Anja Olsen, with a memory dump by Øyvind Brusethaug.
- [The Stolen Szechuan Sauce](https://dfirmadness.com/the-stolen-szechuan-sauce/)
  by James Smith of DFIR Madness.
- The Triage VM from the [2019 Unofficial DEF CON DFIR CTF](https://www.hecfblog.com/2019/08/2019-unofficial-defcon-dfir-ctf.html)
  by Champlain College’s Digital Forensic Association and David Cowen.
- [2019 Owl](https://digitalcorpora.org/corpora/scenarios/2019-owl/) from Digital Corpora.
- [DFIRArtifactMuseum](https://github.com/AndrewRathbun/DFIRArtifactMuseum) (MIT License):
  OneDrive folders of many versions.

These training images are distributed separately by their providers.

## License

[GNU Affero General Public License v3.0 or later](LICENSE).
