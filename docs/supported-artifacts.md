# Supported artifacts

What AtoAmi can read: the evidence you register, what extraction collects from a disk image, the
capabilities that turn each artifact into queryable tables, and the ad-hoc tools.

The capability, runner, extraction and ad-hoc tables are generated: the capability names, artifact types, runners, host OS and
on/off state come from `config/config.yaml`, the extraction targets from `config/extract_profiles/`, and the ad-hoc tools from
the catalog that `list_adhoc_tools` returns. Run `uv run python scripts/supported_artifacts/generate.py` to refresh them after a
change; a test fails when they are stale. The text outside the generated blocks is written by hand.

Terms:

- **Capability**: one normalized table, such as `prefetch_execution`. `list_capabilities` and `query_records` use these names.
- **Host OS**: the operating system of the machine the evidence came from.
- **Tool**: "In-house" is a parser of this repository. The others are external tools that `atoami setup-tools`
  installs; they are not part of this repository (see the README).
- **Analysis machine**: where AtoAmi runs. A capability whose tool names a platform runs only there.

## Register evidence

`atoami add-artifact --case-id <case> --host-id <host> --type <type> --path <path>` registers one artifact of a host. `--type list` prints the types.

| Artifact type | What it is | Accepted input |
| --- | --- | --- |
| `disk_image` | A disk image of one machine. Not analysed directly: `extract` collects the files below from it. | raw (dd), E01, VMDK, VHD, VHDX and QCOW2 containers, read with dissect. NTFS volumes (Windows) and ext4 and XFS volumes (Linux). |
| `collection_dir` | The output folder of a collection tool. Like `disk_image`, it is not analysed directly: `extract` collects the files below from it. | The output of the [Kumade](../config/collection_layouts/kumade.yaml) collector, with a folder per drive and the records Kumade writes. Other layouts are refused. |
| `memory_dir` | One directory with a memory image and the files that help read it. | Volatility 3 recognizes the image by content: raw, LiME or AVML, VMware (`.vmem` with `.vmsn` or `.vmss`) and Windows crash dumps (`.dmp`). A compressed AVML image (`.lime.compressed`) needs the snappy library on the analysis machine for Volatility; the strings extraction expands it itself. A `hiberfil.sys` serves as the main image when nothing else is there: Volatility skips it, and MemProcFS and the strings extraction read it. Companions: `pagefile.sys`, `swapfile.sys`, `.vmsn`, `.vmss`, `hiberfil.sys`. |
| `evtx_dir` | Windows event logs. | A directory of `.evtx` files. |
| `registry_hive` | One registry hive. | A single hive file (`SYSTEM`, `NTUSER.DAT` and so on). |
| `registry_dir` | Several hives of a host. | `SYSTEM`, `SOFTWARE`, `SAM`, `SECURITY`, `NTUSER.DAT`, `UsrClass.dat` and their transaction logs. |
| `ntfs_metadata_dir` | NTFS metadata of one volume. | `$MFT` (required), and optionally `$J` (`$UsnJrnl:$J`), `$LogFile`, `$SDS` (`$Secure:$SDS`) and `$Boot` in one directory. |
| `bodyfile` | A file system timeline. | A Sleuth Kit style bodyfile (used for Linux hosts). |
| `prefetch_dir` | Prefetch files. | `.pf` files, including the compressed files of Windows 10 and 11. |
| `pca_dir` | Program Compatibility Assistant logs of Windows 11 22H2 and later. | `PcaAppLaunchDic.txt` and `PcaGeneralDb*.txt`. |
| `amcache_dir` | Amcache. | `Amcache.hve` with its transaction logs. On Windows 11 26H1 and later the `Inventory*.db` databases are collected beside it, but no capability stores their rows yet. |
| `recentfilecache_dir` | The program list of Windows 7. | `RecentFileCache.bcf`. |
| `lnk_dir` | Shortcuts. | `.lnk` files. |
| `jumplist_dir` | Jump Lists. | `.automaticDestinations-ms` and `.customDestinations-ms` files. |
| `recycle_bin_dir` | Recycle Bin records. | `$I` files, or `INFO2` of older Windows. |
| `srum_dir` | System Resource Usage Monitor. | `SRUDB.dat` with its transaction logs. |
| `ual_dir` | User Access Logging of Windows Server. | The `Sum` directory: the year databases, `SystemIdentity.mdb` and their logs. |
| `wmi_repository_dir` | The WMI repository. | `OBJECTS.DATA`, `INDEX.BTR` and `MAPPING*.MAP` together. |
| `scheduled_tasks_dir` | Task definitions. | The XML files of `Windows/System32/Tasks` and the `.job` files of `Windows/Tasks`, kept at their paths from the volume root. |
| `defender_log_dir` | Microsoft Defender support logs. | `MPLog-*.log` and `MPDetection-*.log`, kept at their paths from the volume root. |
| `powershell_history_dir` | PowerShell command history of the users. | The PSReadLine files (`*_history.txt`), kept at their paths from the volume root. |
| `windows_search_dir` | The Windows Search index. | `Windows.edb` with its logs, or `Windows.db` and `Windows-gather.db` (either one alone is read too). Keep the `-wal` and `-shm` files of each database with it: without `-wal`, rows can be missing. All at their paths from the volume root. |
| `activity_timeline_dir` | Windows Timeline activities. | `ActivitiesCache.db` with `-wal` and `-shm` for each user, kept at their paths from the volume root. |
| `cryptnet_url_cache_dir` | The CryptoAPI URL cache. | The `MetaData` and `Content` files of `CryptnetUrlCache`, kept at their paths from the volume root. |
| `web_log_dir` | Web server logs. | IIS (W3C) and HTTPERR logs, rotated `.gz` files included, kept at their paths from the volume root. |
| `remote_access_dir` | Records of remote access tools. | The logs of AnyDesk, TeamViewer, Splashtop, RustDesk and Atera and the `user.config` of ScreenConnect, kept at their paths from the volume root. |
| `rdp_cache_dir` | Bitmap caches of the RDP client. | `Cache????.bin` and `bcache*.bmc`, kept at their paths from the volume root. |
| `onedrive_dir` | OneDrive sync records and logs of a user. | The `settings` and `logs` folders of `AppData/Local/Microsoft/OneDrive`, at their paths below the user's home. One OneDrive folder also works. |
| `bits_dir` | The BITS transfer queue. | The files of `ProgramData/Microsoft/Network/Downloader`: `qmgr.db` with its ESE logs, or `qmgr0.dat` and `qmgr1.dat`. |
| `office_macro_dir` | Office files that run at startup. | The Word `STARTUP` files and `Normal.dotm`, the Excel `XLSTART` files, add-ins that hold VBA (native `.wll` and `.xll` add-ins are not read) and Outlook's `VbaProject.OTM`, kept at their paths from the volume root. Outlook's `NormalEmail.dotm`, which is not counted as a startup file, and other Office documents you want to check may be added. |
| `outlook_dir` | Outlook mail. | A directory of PST, OST, MSG or OFT files, subdirectories included. Register the directory, also for a single file: a file path is not read. From a disk image, the OST and PST files of the usual Outlook folders are collected, at their paths from the volume root. |
| `windows_notification_dir` | Notification databases of the users. | `<username>/wpndatabase.db` with its `-wal`, `-shm` and `-journal` files. |
| `browser_dir` | The browser data of a user. | The Chromium family `User Data` directories (Chrome, Edge, Brave, Vivaldi, Opera), Firefox profiles and caches, Internet Explorer WebCache and `index.dat`. |
| `windows_dpapi_dir` | DPAPI and CNG key files of one Windows volume. | Support only: no capability reads it. With `run --secrets` the scheduler uses it to decrypt the same host's browser secrets. |
| `file_collection` | Any files you want to keep with the case. | Reference only: no capability runs on it. Ad-hoc tools and the evidence tools read it. |

Two more types are created by the tool, not registered by you: `derived_files` (files that an ad-hoc job wrote from a memory
image or another file) and `unallocated_strings` (the strings of the free clusters of an NTFS volume).

## What extraction collects from a disk image

`atoami extract` picks a profile by the volume it finds: the Windows profile when `/Windows/System32/config/SYSTEM`
exists, the Linux profile when `/etc/fstab` exists. Each target becomes a derived artifact of the type shown, with the files
copied out of the image. `--profile` forces a profile, and `--path <glob>` collects any other volume path into a `file_collection`.

### Windows profile (`windows-default`)

<!-- BEGIN generated:extract-windows -->

| Artifact type | Collected from |
| --- | --- |
| `evtx_dir` | `/Windows/System32/winevt/Logs/*.evtx` |
| `registry_dir` | `/Windows/System32/config/SYSTEM`<br>`/Windows/System32/config/SOFTWARE`<br>`/Windows/System32/config/SAM`<br>`/Windows/System32/config/SECURITY`<br>`/Users/{username}/NTUSER.DAT`<br>`/Users/{username}/AppData/Local/Microsoft/Windows/UsrClass.dat`<br>`/Windows/System32/config/DEFAULT` (optional)<br>`/Windows/System32/config/systemprofile/NTUSER.DAT` (optional)<br>`/Windows/System32/config/systemprofile/AppData/Local/Microsoft/Windows/UsrClass.dat` (optional)<br>`/Windows/ServiceProfiles/LocalService/NTUSER.DAT` (optional)<br>`/Windows/ServiceProfiles/LocalService/AppData/Local/Microsoft/Windows/UsrClass.dat` (optional)<br>`/Windows/ServiceProfiles/NetworkService/NTUSER.DAT` (optional)<br>`/Windows/ServiceProfiles/NetworkService/AppData/Local/Microsoft/Windows/UsrClass.dat` (optional) |
| `windows_dpapi_dir` | `/Windows/System32/config/SYSTEM`<br>`/Windows/System32/config/SECURITY`<br>`/Users/{username}/AppData/Roaming/Microsoft/Protect/**`<br>`/Windows/System32/Microsoft/Protect/S-1-5-18/**` (optional)<br>`/Windows/ServiceProfiles/LocalService/AppData/Roaming/Microsoft/Crypto/Keys/**` (optional)<br>`/ProgramData/Microsoft/Crypto/Keys/**` (optional)<br>`/ProgramData/Microsoft/Crypto/SystemKeys/**` (optional) |
| `amcache_dir` | `/Windows/AppCompat/Programs/Amcache.hve`<br>`/Windows/AppCompat/Programs/*.db` (optional) |
| `wmi_repository_dir` | `/Windows/System32/wbem/Repository/*` |
| `prefetch_dir` | `/Windows/Prefetch/*.pf`<br>`/Windows/Prefetch/*:*.pf` |
| `lnk_dir` | `/Users/{username}/AppData/Roaming/Microsoft/Windows/Recent/*.lnk`<br>`/ProgramData/Microsoft/Windows/Start Menu/Programs/StartUp/*.lnk` (optional)<br>`/Users/{username}/AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Startup/*.lnk` (optional)<br>`/Users/{username}/Desktop/**/*.lnk` (optional)<br>`/Users/{username}/Downloads/**/*.lnk` (optional)<br>`/Users/{username}/Documents/**/*.lnk` (optional)<br>`/Users/{username}/OneDrive*/**/*.lnk` (optional) |
| `jumplist_dir` | `/Users/{username}/AppData/Roaming/Microsoft/Windows/Recent/AutomaticDestinations/*.automaticDestinations-ms`<br>`/Users/{username}/AppData/Roaming/Microsoft/Windows/Recent/CustomDestinations/*.customDestinations-ms` |
| `recycle_bin_dir` | `/$Recycle.Bin/{dir}/$I*`<br>`/Recycler/{dir}/INFO2` (optional)<br>`/Recycled/INFO2` (optional) |
| `scheduled_tasks_dir` | `/Windows/System32/Tasks/**` (optional)<br>`/Windows/Tasks/*.job` (optional) |
| `defender_log_dir` | `/ProgramData/Microsoft/Windows Defender/Support/MPLog-*.log` (optional)<br>`/ProgramData/Microsoft/Windows Defender/Support/MPDetection-*.log` (optional) |
| `powershell_history_dir` | `/Windows/System32/config/systemprofile/AppData/Roaming/Microsoft/Windows/PowerShell/PSReadLine/*_history.txt` (optional)<br>`/Windows/ServiceProfiles/*/AppData/Roaming/Microsoft/Windows/PowerShell/PSReadLine/*_history.txt` (optional)<br>`/Users/{username}/AppData/Roaming/Microsoft/Windows/PowerShell/PSReadLine/*_history.txt` (optional) |
| `windows_search_dir` | `/ProgramData/Microsoft/Search/Data/Applications/Windows/*.edb` (optional)<br>`/ProgramData/Microsoft/Search/Data/Applications/Windows/*.jtx` (optional)<br>`/ProgramData/Microsoft/Search/Data/Applications/Windows/*.jcp` (optional)<br>`/ProgramData/Microsoft/Search/Data/Applications/Windows/*.log` (optional)<br>`/ProgramData/Microsoft/Search/Data/Applications/Windows/*.chk` (optional)<br>`/ProgramData/Microsoft/Search/Data/Applications/Windows/Windows.db` (optional)<br>`/ProgramData/Microsoft/Search/Data/Applications/Windows/Windows.db-shm` (optional)<br>`/ProgramData/Microsoft/Search/Data/Applications/Windows/Windows-gather.db` (optional)<br>`/ProgramData/Microsoft/Search/Data/Applications/Windows/Windows-gather.db-shm` (optional) |
| `activity_timeline_dir` | `/Users/{username}/AppData/Local/ConnectedDevicesPlatform/*/ActivitiesCache.db*` (optional) |
| `cryptnet_url_cache_dir` | `/Windows/System32/config/systemprofile/AppData/LocalLow/Microsoft/CryptnetUrlCache/**` (optional)<br>`/Windows/SysWOW64/config/systemprofile/AppData/LocalLow/Microsoft/CryptnetUrlCache/**` (optional)<br>`/Windows/ServiceProfiles/*/AppData/LocalLow/Microsoft/CryptnetUrlCache/**` (optional)<br>`/Users/{username}/AppData/LocalLow/Microsoft/CryptnetUrlCache/**` (optional)<br>`/Users/{username}/AppData/Local/Packages/*/AC/Microsoft/CryptnetUrlCache/**` (optional) |
| `rdp_cache_dir` | `/Users/{username}/AppData/Local/Microsoft/Terminal Server Client/Cache/Cache????.bin` (optional)<br>`/Users/{username}/AppData/Local/Microsoft/Terminal Server Client/Cache/bcache*.bmc` (optional) |
| `remote_access_dir` | `/ProgramData/AnyDesk/**/connection_trace.txt` (optional)<br>`/ProgramData/AnyDesk/**/file_transfer_trace.txt` (optional)<br>`/ProgramData/AnyDesk/**/*.trace` (optional)<br>`/ProgramData/AnyDesk/**/*.trace.old` (optional)<br>`/Program Files/TeamViewer/**/Connections.txt` (optional)<br>`/Program Files/TeamViewer/**/Connections_incoming.txt` (optional)<br>`/Program Files/TeamViewer/**/TeamViewer*_Logfile.log` (optional)<br>`/Program Files/TeamViewer/**/TeamViewer*_Logfile_OLD.log` (optional)<br>`/Program Files (x86)/TeamViewer/**/Connections.txt` (optional)<br>`/Program Files (x86)/TeamViewer/**/Connections_incoming.txt` (optional)<br>`/Program Files (x86)/TeamViewer/**/TeamViewer*_Logfile.log` (optional)<br>`/Program Files (x86)/TeamViewer/**/TeamViewer*_Logfile_OLD.log` (optional)<br>`/Program Files/Splashtop/Splashtop Remote/Server/log/**/SPLog*.txt` (optional)<br>`/Program Files/Splashtop/Splashtop Remote/Server/log/**/FTCLog*.txt` (optional)<br>`/Program Files (x86)/Splashtop/Splashtop Remote/Server/log/**/SPLog*.txt` (optional)<br>`/Program Files (x86)/Splashtop/Splashtop Remote/Server/log/**/FTCLog*.txt` (optional)<br>`/Program Files/ATERA Networks/AteraAgent/Packages/AgentPackage*/log.txt` (optional)<br>`/Program Files (x86)/ATERA Networks/AteraAgent/Packages/AgentPackage*/log.txt` (optional)<br>`/Windows/ServiceProfiles/LocalService/AppData/Roaming/RustDesk/log/**/*.log` (optional)<br>`/ProgramData/ScreenConnect Client (*)/**/user.config` (optional)<br>`/Windows/System32/config/systemprofile/AppData/Local/ScreenConnect Client (*)/**/user.config` (optional)<br>`/Windows/SysWOW64/config/systemprofile/AppData/Local/ScreenConnect Client (*)/**/user.config` (optional)<br>`/Users/{username}/AppData/Roaming/AnyDesk/**/connection_trace.txt` (optional)<br>`/Users/{username}/AppData/Roaming/AnyDesk/**/file_transfer_trace.txt` (optional)<br>`/Users/{username}/AppData/Roaming/AnyDesk/**/*.trace` (optional)<br>`/Users/{username}/AppData/Roaming/AnyDesk/**/*.trace.old` (optional)<br>`/Users/{username}/AppData/Roaming/TeamViewer/**/Connections.txt` (optional)<br>`/Users/{username}/AppData/Roaming/TeamViewer/**/Connections_incoming.txt` (optional)<br>`/Users/{username}/AppData/Roaming/TeamViewer/**/TeamViewer*_Logfile.log` (optional)<br>`/Users/{username}/AppData/Roaming/TeamViewer/**/TeamViewer*_Logfile_OLD.log` (optional)<br>`/Users/{username}/AppData/Roaming/RustDesk/log/**/*.log` (optional)<br>`/Users/{username}/AppData/Local/ScreenConnect Client (*)/**/user.config` (optional) |
| `web_log_dir` | `/inetpub/logs/LogFiles/**/*.log` (optional)<br>`/inetpub/logs/LogFiles/**/*.log.gz` (optional)<br>`/Windows/System32/LogFiles/W3SVC*/*.log` (optional)<br>`/Windows/System32/LogFiles/W3SVC*/*.log.gz` (optional)<br>`/Windows/System32/LogFiles/HTTPERR/*.log` (optional)<br>`/Windows/System32/LogFiles/HTTPERR/*.log.gz` (optional) |
| `onedrive_dir` | `/Users/{username}/AppData/Local/Microsoft/OneDrive/settings`<br>`/Users/{username}/AppData/Local/Microsoft/OneDrive/logs` |
| `file_collection` | `/ProgramData/Microsoft/Windows/Start Menu/Programs/StartUp/**` (optional)<br>`/Windows/System32/inetsrv/config/applicationHost.config` (optional)<br>`/Windows/System32/WindowsPowerShell/v1.0/*profile.ps1` (optional)<br>`/Windows/SysWOW64/WindowsPowerShell/v1.0/*profile.ps1` (optional)<br>`/Program Files/PowerShell/7*/*profile.ps1` (optional)<br>`/Windows/System32/config/systemprofile/Documents/WindowsPowerShell/*profile.ps1` (optional)<br>`/Windows/System32/config/systemprofile/Documents/PowerShell/*profile.ps1` (optional)<br>`/Windows/System32/GroupPolicy/Machine/Scripts/**` (optional)<br>`/Windows/System32/GroupPolicy/User/Scripts/**` (optional)<br>`/Windows/System32/GroupPolicyUsers/*/User/Scripts/**` (optional)<br>`/Windows/SYSVOL/domain/Policies/*/Machine/Scripts/**` (optional)<br>`/Windows/SYSVOL/domain/Policies/*/User/Scripts/**` (optional)<br>`/Windows/SYSVOL/domain/scripts/**` (optional)<br>`/Program Files/Microsoft Office/root/Office*/XLSTART/**` (optional)<br>`/Program Files/Microsoft Office/root/Office*/STARTUP/**` (optional)<br>`/Program Files/Microsoft Office/Office*/XLSTART/**` (optional)<br>`/Program Files/Microsoft Office/Office*/STARTUP/**` (optional)<br>`/Program Files (x86)/Microsoft Office/root/Office*/XLSTART/**` (optional)<br>`/Program Files (x86)/Microsoft Office/root/Office*/STARTUP/**` (optional)<br>`/Program Files (x86)/Microsoft Office/Office*/XLSTART/**` (optional)<br>`/Program Files (x86)/Microsoft Office/Office*/STARTUP/**` (optional)<br>`/ProgramData/Microsoft/Windows/WER/ReportQueue/*/Report.wer` (optional)<br>`/ProgramData/Microsoft/Windows/WER/ReportArchive/*/Report.wer` (optional)<br>`/Windows/INF/setupapi*.log` (optional)<br>`/Windows/System32/drivers/etc/*` (optional)<br>`/Users/{username}/AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Startup/**` (optional)<br>`/Users/{username}/Documents/WindowsPowerShell/*profile.ps1` (optional)<br>`/Users/{username}/Documents/PowerShell/*profile.ps1` (optional)<br>`/Users/{username}/OneDrive*/*/WindowsPowerShell/*profile.ps1` (optional)<br>`/Users/{username}/OneDrive*/*/PowerShell/*profile.ps1` (optional)<br>`/Users/{username}/AppData/Local/Packages/Microsoft.WindowsTerminal*/LocalState/settings.json` (optional)<br>`/Users/{username}/AppData/Local/Microsoft/Windows Terminal/settings.json` (optional)<br>`/Users/{username}/AppData/Roaming/Microsoft/Word/STARTUP/**` (optional)<br>`/Users/{username}/AppData/Roaming/Microsoft/Excel/XLSTART/**` (optional)<br>`/Users/{username}/AppData/Roaming/Microsoft/AddIns/**` (optional)<br>`/Users/{username}/AppData/Roaming/Microsoft/Templates/Normal.dotm` (optional)<br>`/Users/{username}/AppData/Roaming/Microsoft/Outlook/VbaProject.OTM` (optional)<br>`/Users/{username}/AppData/Local/Microsoft/Windows/WER/ReportQueue/*/Report.wer` (optional)<br>`/Users/{username}/AppData/Local/Microsoft/Windows/WER/ReportArchive/*/Report.wer` (optional)<br>`/Users/{username}/Documents/Default.rdp` (optional)<br>`/Users/{username}/OneDrive*/*/Default.rdp` (optional) |
| `windows_notification_dir` | `/Users/{username}/AppData/Local/Microsoft/Windows/Notifications/wpndatabase.db` (optional)<br>`/Users/{username}/AppData/Local/Microsoft/Windows/Notifications/wpndatabase.db-shm` (optional) |
| `outlook_dir` | `/Users/{username}/AppData/Local/Microsoft/Outlook/*.ost` (optional)<br>`/Users/{username}/AppData/Local/Microsoft/Outlook/*.pst` (optional)<br>`/Users/{username}/Documents/Outlook Files/*.pst` (optional) |
| `pca_dir` | `/Windows/appcompat/pca/PcaAppLaunchDic.txt` (optional)<br>`/Windows/appcompat/pca/PcaGeneralDb*.txt` (optional) |
| `office_macro_dir` | `/Program Files/Microsoft Office/root/Office*/XLSTART/**` (optional)<br>`/Program Files/Microsoft Office/root/Office*/STARTUP/**` (optional)<br>`/Program Files/Microsoft Office/Office*/XLSTART/**` (optional)<br>`/Program Files/Microsoft Office/Office*/STARTUP/**` (optional)<br>`/Program Files (x86)/Microsoft Office/root/Office*/XLSTART/**` (optional)<br>`/Program Files (x86)/Microsoft Office/root/Office*/STARTUP/**` (optional)<br>`/Program Files (x86)/Microsoft Office/Office*/XLSTART/**` (optional)<br>`/Program Files (x86)/Microsoft Office/Office*/STARTUP/**` (optional)<br>`/Users/{username}/AppData/Roaming/Microsoft/Word/STARTUP/**` (optional)<br>`/Users/{username}/AppData/Roaming/Microsoft/Excel/XLSTART/**` (optional)<br>`/Users/{username}/AppData/Roaming/Microsoft/AddIns/**` (optional)<br>`/Users/{username}/AppData/Roaming/Microsoft/Templates/Normal.dotm` (optional)<br>`/Users/{username}/AppData/Roaming/Microsoft/Templates/NormalEmail.dotm` (optional)<br>`/Users/{username}/AppData/Roaming/Microsoft/Outlook/VbaProject.OTM` (optional) |
| `bits_dir` | `/ProgramData/Microsoft/Network/Downloader/*` (optional) |
| `recentfilecache_dir` | `/Windows/AppCompat/Programs/RecentFileCache.bcf` (optional) |
| `srum_dir` | `/Windows/System32/sru/*` |
| `ual_dir` | `/Windows/System32/LogFiles/Sum/*` (optional) |
| `ntfs_metadata_dir` | `/$MFT`<br>`/$LogFile`<br>`/$Extend/$UsnJrnl:$J`<br>`/$Secure:$SDS`<br>`/$Boot` |
| `browser_dir` | `/Users/{username}/AppData/Local/Google/Chrome/User Data`<br>`/Users/{username}/AppData/Local/Chromium/User Data`<br>`/Users/{username}/AppData/Local/Microsoft/Edge/User Data`<br>`/Users/{username}/AppData/Local/BraveSoftware/Brave-Browser/User Data`<br>`/Users/{username}/AppData/Local/Vivaldi/User Data`<br>`/Users/{username}/AppData/Roaming/Opera Software/Opera Stable`<br>`/Users/{username}/AppData/Roaming/Opera Software/Opera GX Stable`<br>`/Users/{username}/AppData/Local/Opera Software/Opera Stable`<br>`/Users/{username}/AppData/Local/Opera Software/Opera GX Stable`<br>`/Users/{username}/AppData/Roaming/Mozilla/Firefox`<br>`/Users/{username}/AppData/Local/Mozilla/Firefox`<br>`/Users/{username}/AppData/Local/Microsoft/Windows/WebCache`<br>`/Users/{username}/AppData/Local/Microsoft/Windows/History`<br>`/Users/{username}/AppData/Local/Microsoft/Windows/Temporary Internet Files`<br>`/Users/{username}/AppData/Roaming/Microsoft/Windows/Cookies` |
| `unallocated_strings` | Generated from the volume's free clusters |

<!-- END generated:extract-windows -->

`{username}` stands for each user profile of the volume. A registry hive or an Amcache database is collected with its `.LOG1` and `.LOG2` transaction logs
or its `-wal` and `-journal` files; they are left out of the table.

### Linux profile (`linux-default`)

The Linux profile collects browser data only.

<!-- BEGIN generated:extract-linux -->

| Artifact type | Collected from |
| --- | --- |
| `browser_dir` | `/home/{username}/.config/google-chrome`<br>`/home/{username}/.config/chromium`<br>`/home/{username}/.config/microsoft-edge`<br>`/home/{username}/.config/BraveSoftware/Brave-Browser`<br>`/home/{username}/.config/vivaldi`<br>`/home/{username}/.config/opera`<br>`/home/{username}/.mozilla/firefox`<br>`/home/{username}/snap/chromium/common/chromium`<br>`/home/{username}/snap/firefox/common/.mozilla/firefox`<br>`/home/{username}/.var/app/com.google.Chrome/config/google-chrome`<br>`/home/{username}/.var/app/org.chromium.Chromium/config/chromium`<br>`/home/{username}/.var/app/com.microsoft.Edge/config/microsoft-edge`<br>`/home/{username}/.var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser`<br>`/home/{username}/.var/app/org.mozilla.firefox/.mozilla/firefox`<br>`/home/{username}/.cache/mozilla/firefox`<br>`/home/{username}/snap/firefox/common/.cache/mozilla/firefox`<br>`/home/{username}/.var/app/org.mozilla.firefox/cache/mozilla/firefox`<br>`/home/{username}/.cache/google-chrome`<br>`/home/{username}/.cache/chromium`<br>`/home/{username}/.cache/microsoft-edge`<br>`/home/{username}/.cache/BraveSoftware/Brave-Browser`<br>`/home/{username}/.cache/vivaldi`<br>`/home/{username}/.cache/opera`<br>`/home/{username}/snap/chromium/common/.cache/chromium`<br>`/home/{username}/.var/app/com.google.Chrome/cache/google-chrome`<br>`/home/{username}/.var/app/org.chromium.Chromium/cache/chromium`<br>`/home/{username}/.var/app/com.microsoft.Edge/cache/microsoft-edge`<br>`/home/{username}/.var/app/com.brave.Browser/cache/BraveSoftware/Brave-Browser` |

<!-- END generated:extract-linux -->

## Capabilities

Each group lists what a capability reads, its artifact type, the tool, the host OS and a note. A capability is the
name you pass to `query_records`, except `binary_strings`, whose strings `search_strings` reads. The memory and browser groups have too many capabilities for a row each, so they are listed
by name under one description.

### Event logs

<!-- BEGIN generated:event-logs -->

| Capability | Reads | Artifact type | Tool | Host OS | Note |
| --- | --- | --- | --- | --- | --- |
| `event_log_coverage` | Each event log file: what was read of it, record number gaps, time reversals, record header times and the intervals between records | `evtx_dir` | evtx_dump | Windows |  |
| `event_timeline` | Windows event log records: one row per detection-rule match (Hayabusa) and one per event record (evtx_dump) | `evtx_dir` | Hayabusa; evtx_dump | Windows | Both tools write to the same table |

<!-- END generated:event-logs -->

### Registry

ShimCache, UserAssist and similar keys are read through `registry_entries`. `vol_windows_shimcachemem` reads ShimCache from memory.

<!-- BEGIN generated:registry -->

| Capability | Reads | Artifact type | Tool | Host OS | Note |
| --- | --- | --- | --- | --- | --- |
| `registry_entries` | Registry keys and values of the system and user hives, through RECmd batches and plugins (for example AppCompatCache and UserAssist) | `registry_hive`, `registry_dir` | RECmd (EZ Tools) | Windows |  |
| `shellbag_access` | ShellBags (BagMRU) of NTUSER.DAT and UsrClass.dat, with the shell items decoded | `registry_hive`, `registry_dir` | In-house | Windows |  |

<!-- END generated:registry -->

### NTFS metadata

<!-- BEGIN generated:ntfs -->

| Capability | Reads | Artifact type | Tool | Host OS | Note |
| --- | --- | --- | --- | --- | --- |
| `mft_entries` | $MFT file records: names, `$STANDARD_INFORMATION` and `$FILE_NAME` times and paths; a Recycle Bin `$I` file kept in a resident `$DATA` is decoded into one column | `ntfs_metadata_dir` | MFTECmd (EZ Tools) | Windows |  |
| `file_timeline` | The file system timeline, from $MFT or from a bodyfile | `ntfs_metadata_dir`, `bodyfile` | MFTECmd (EZ Tools); In-house | Linux, Windows | MFTECmd reads Windows hosts' `ntfs_metadata_dir`; the in-house reader takes Linux hosts' `bodyfile` |
| `usn_journal` | $UsnJrnl:$J change journal records (USN V2, V3 and V4) | `ntfs_metadata_dir` | In-house | Windows | Two in-house readers: one for `$J` alone, one for the records only `$LogFile` holds |
| `logfile_records` | $LogFile log records, with the redo and undo operation | `ntfs_metadata_dir` | In-house | Windows |  |
| `logfile_transactions` | $LogFile events rebuilt from the log (creates, deletes, renames, timestamp changes) | `ntfs_metadata_dir` | In-house | Windows |  |
| `ntfs_security_descriptors` | $Secure:$SDS security descriptors | `ntfs_metadata_dir` | In-house | Windows |  |
| `ntfs_security_aces` | $Secure:$SDS access control entries, one row each | `ntfs_metadata_dir` | In-house | Windows |  |
| `volume_info` | $Boot volume geometry | `ntfs_metadata_dir` | In-house | Windows |  |

<!-- END generated:ntfs -->

### Execution traces

<!-- BEGIN generated:execution -->

| Capability | Reads | Artifact type | Tool | Host OS | Note |
| --- | --- | --- | --- | --- | --- |
| `amcache_file_entries` | Amcache.hve: file inventory entries, with or without an installed program (key last-write time and link date) | `amcache_dir` | AmcacheParser (EZ Tools) | Windows | On Windows 11 26H1 and later the `Inventory*.db` files are collected but not stored, so the five Amcache capabilities can be nearly empty |
| `amcache_driver_binaries` | Amcache.hve: driver binaries | `amcache_dir` | AmcacheParser (EZ Tools) | Windows |  |
| `amcache_device_containers` | Amcache.hve: device containers | `amcache_dir` | AmcacheParser (EZ Tools) | Windows |  |
| `amcache_driver_packages` | Amcache.hve: driver packages | `amcache_dir` | AmcacheParser (EZ Tools) | Windows |  |
| `amcache_device_pnps` | Amcache.hve: Plug and Play devices | `amcache_dir` | AmcacheParser (EZ Tools) | Windows |  |
| `prefetch_execution` | Prefetch files: executable, run count, run times, volumes, loaded files | `prefetch_dir` | In-house | Windows |  |
| `scheduled_tasks` | Scheduled task definition files (XML and `.job`) | `scheduled_tasks_dir` | Juntei | Windows |  |
| `powershell_history` | PSReadLine history files; a command carries no execution time | `powershell_history_dir` | Juntei | Windows |  |
| `search_index_items` | Windows Search index: items with their paths, times and properties | `windows_search_dir` | Juntei | Windows |  |
| `activity_timeline` | Windows Timeline activities, live and recovered | `activity_timeline_dir` | Juntei | Windows |  |
| `cryptnet_url_cache` | CryptoAPI URL cache: what Windows fetched, with the hashes of the kept content | `cryptnet_url_cache_dir` | Juntei | Windows |  |
| `web_access_logs` | IIS and HTTPERR requests | `web_log_dir` | Juntei | Windows |  |
| `recentfilecache_entries` | RecentFileCache.bcf, the program list of Windows 7 | `recentfilecache_dir` | In-house | Windows |  |
| `bits_jobs` | BITS jobs and their files, live and recovered | `bits_dir` | In-house | Windows |  |
| `windows_notifications` | Windows notifications still stored: application, times, text and XML | `windows_notification_dir` | In-house | Windows |  |
| `windows_notifications_removed` | Windows notifications in the main database file that its `-wal` removes (no removal time or cause) | `windows_notification_dir` | In-house | Windows |  |
| `pca_entries` | PCA logs: last launches, abnormal exits and other compatibility events | `pca_dir` | Juntei | Windows |  |
| `outlook_items` | Outlook items: folder, sender, recipients, subject, times and the first 256 characters of a plain-text body | `outlook_dir` | Juntei | Windows |  |
| `outlook_attachments` | Outlook attachments: names, sizes and SHA-256 (no content) | `outlook_dir` | Juntei | Windows |  |
| `office_vba_modules` | VBA modules of the Office files that run at startup: names and source (no verdicts) | `office_macro_dir` | oletools | Windows |  |
| `srum_app_resource_usage` | SRUM: CPU, memory and I/O use per application | `srum_dir` | In-house | Windows |  |
| `srum_network_usage` | SRUM: bytes sent and received per application and interface | `srum_dir` | In-house | Windows |  |
| `srum_network_connectivity` | SRUM: connected time per network interface | `srum_dir` | In-house | Windows |  |
| `srum_app_timeline` | SRUM: application focus and use time | `srum_dir` | In-house | Windows |  |
| `srum_push_notifications` | SRUM: push notifications per application | `srum_dir` | In-house | Windows |  |
| `srum_vfu` | SRUM: the vfuprov provider | `srum_dir` | In-house | Windows |  |
| `srum_energy_usage` | SRUM: energy use | `srum_dir` | In-house | Windows |  |
| `srum_energy_usage_long_term` | SRUM: energy use, long-term table | `srum_dir` | In-house | Windows |  |
| `srum_tagged_energy` | SRUM: tagged energy use | `srum_dir` | In-house | Windows |  |
| `srum_energy_estimation` | SRUM: energy estimation | `srum_dir` | In-house | Windows |  |
| `srum_id_map` | SRUM: the table that maps application and user numbers to names and SIDs | `srum_dir` | In-house | Windows |  |
| `srum_other_records` | SRUM: tables of providers that have no capability of their own | `srum_dir` | In-house | Windows |  |
| `ccm_recently_used_apps` | CCM_RecentlyUsedApps instances of the WMI repository (SCCM client) | `wmi_repository_dir` | In-house | Windows |  |

<!-- END generated:execution -->

### User activity, WMI and server logs

<!-- BEGIN generated:activity -->

| Capability | Reads | Artifact type | Tool | Host OS | Note |
| --- | --- | --- | --- | --- | --- |
| `defender_log_entries` | Microsoft Defender MPLog and MPDetection: the kinds of entry Juntei knows, not every line | `defender_log_dir` | Juntei | Windows |  |
| `rdp_cache_tiles` | RDP bitmap caches: one row per cached screen tile, with PNG sheets of the tiles; a tile has no time | `rdp_cache_dir` | Juntei | Windows |  |
| `rdp_cache_text` | RDP bitmap caches: lines read from the tile sheets by OCR, when Tesseract is installed; inferred, not evidence | `rdp_cache_dir` | Juntei and Tesseract | Windows |  |
| `remote_access_logs` | Remote access tools' own logs: connections, addresses, file transfers and commands | `remote_access_dir` | Juntei | Windows |  |
| `lnk_access` | Shortcut (.lnk) files: target, times, volume and machine identifiers | `lnk_dir` | LECmd (EZ Tools) | Windows |  |
| `onedrive_items` | OneDrive sync database: files and folders it lists | `onedrive_dir` | In-house | Windows |  |
| `onedrive_deletions` | OneDrive SafeDelete.db: deletion records | `onedrive_dir` | In-house | Windows |  |
| `onedrive_logs` | OneDrive activity logs (ODL), with names revealed where the key or map is present | `onedrive_dir` | In-house | Windows |  |
| `recycle_bin_entries` | Recycle Bin $I files and INFO2: original path, size, deletion time | `recycle_bin_dir` | In-house | Windows |  |
| `ual_client_access` | User Access Logging: clients with daily access counts | `ual_dir` | In-house | Windows |  |
| `ual_role_access` | User Access Logging: role access rows | `ual_dir` | In-house | Windows |  |
| `ual_dns` | User Access Logging: DNS rows | `ual_dir` | In-house | Windows |  |
| `ual_virtual_machines` | User Access Logging: virtual machines | `ual_dir` | In-house | Windows |  |
| `ual_system_identity` | User Access Logging: the server's identity | `ual_dir` | In-house | Windows |  |
| `ual_chained_databases` | User Access Logging: the databases chained to the current one | `ual_dir` | In-house | Windows |  |
| `jumplist_access` | Jump Lists: automatic and custom destinations, DestList entries | `jumplist_dir` | JLECmd (EZ Tools) | Windows |  |
| `wmi_subscriptions` | WMI permanent event subscriptions: filters, consumers and bindings | `wmi_repository_dir` | In-house | Windows |  |

<!-- END generated:activity -->

### Browsers

<!-- BEGIN generated:browser -->

| Capability | Reads | Artifact type | Tool | Host OS | Note |
| --- | --- | --- | --- | --- | --- |
| `ie_webcache_entries` | Internet Explorer 10 and 11 and legacy Edge: WebCacheV01.dat history, cache and download entries | `browser_dir` | In-house | Linux, Windows |  |
| `ie_webcache_cookies` | Internet Explorer WebCache: cookies | `browser_dir` | In-house | Linux, Windows |  |
| `ie_webcache_hsts` | Internet Explorer WebCache: HSTS hosts | `browser_dir` | In-house | Linux, Windows |  |
| `ie_index_dat` | Internet Explorer 9 and earlier: index.dat records | `browser_dir` | In-house | Linux, Windows |  |

**Chromium browsers** (50 capabilities, `chromium_*`): Chrome, Edge, Brave, Vivaldi, Opera: history, downloads, cookies, logins, autofill, bookmarks, extensions, sessions, storage, caches and sync data.
Artifact type `browser_dir`; tool: In-house; host OS: Linux, Windows.

`chromium_visits`, `chromium_url_search_terms`, `chromium_urls`, `chromium_downloads`, `chromium_search_terms`, `chromium_cookies`, `chromium_logins`, `chromium_autofill`, `chromium_credit_cards`, `chromium_bookmarks`, `chromium_extensions`, `chromium_profiles`, `chromium_shortcuts`, `chromium_top_sites_thumbnails`, `chromium_top_sites`, `chromium_favicons`, `chromium_favicon_bitmaps`, `chromium_network_action_predictor`, `chromium_dips_bounces`, `chromium_dips_popups`, `chromium_keywords`, `chromium_addresses`, `chromium_address_tokens`, `chromium_address_edge_extended`, `chromium_autofill_profiles`, `chromium_transport_security`, `chromium_content_settings`, `chromium_permission_actions`, `chromium_server_addresses`, `chromium_session_navigations`, `chromium_session_frames`, `chromium_session_form_controls`, `chromium_session_commands`, `chromium_local_storage`, `chromium_session_storage`, `chromium_indexeddb`, `chromium_extension_storage`, `chromium_service_workers`, `chromium_notifications`, `chromium_site_characteristics`, `chromium_file_system_origins`, `chromium_file_system_entries`, `chromium_storage_buckets`, `chromium_shared_proto_db`, `chromium_gcm_store`, `chromium_sync_data`, `chromium_sync_navigations`, `chromium_cache`, `chromium_code_cache`, `chromium_cache_storage`

**Firefox** (26 capabilities, `firefox_*`): places, downloads, cookies, form history, logins, extensions, permissions, sessions, storage and cache.
Artifact type `browser_dir`; tool: In-house; host OS: Linux, Windows.

`firefox_visits`, `firefox_url_search_terms`, `firefox_places`, `firefox_downloads`, `firefox_input_history`, `firefox_bookmarks`, `firefox_cookies`, `firefox_form_history`, `firefox_logins`, `firefox_extensions`, `firefox_favicons`, `firefox_favicon_icons`, `firefox_legacy_downloads`, `firefox_disabled_hosts`, `firefox_signons`, `firefox_signons_disabled_hosts`, `firefox_signons_deleted_logins`, `firefox_host_permissions`, `firefox_permissions`, `firefox_origin_interactions`, `firefox_webappsstore`, `firefox_sessions`, `firefox_session_files`, `firefox_cache`, `firefox_indexeddb`, `firefox_local_storage`

<!-- END generated:browser -->

### Memory

<!-- BEGIN generated:memory -->

| Capability | Reads | Artifact type | Tool | Host OS | Note |
| --- | --- | --- | --- | --- | --- |
| `binary_strings` | Strings of the main image, the page files and `hiberfil.sys` of a memory_dir (ASCII, and UTF-16LE text within the ASCII range). Each row records one scan and its strings file; the strings stay in the pstrings output | `memory_dir` | pstrings | Linux, Windows | Search the strings with `search_strings`, not `query_records` |

**Volatility 3** (78 capabilities, `vol_*`): one capability per Windows plugin (process, module, handle, network, registry, malware and kernel structures).
Artifact type `memory_dir`; tool: Volatility 3; host OS: Windows.
Off by default: `vol_windows_mftscan_ads`, `vol_windows_mftscan_mft_scan`, `vol_windows_mftscan_resident_data`, `vol_windows_statistics`.

`vol_windows_bigpools`, `vol_windows_callbacks`, `vol_windows_cmdline`, `vol_windows_cmdscan`, `vol_windows_consoles`, `vol_windows_debugregisters`, `vol_windows_deskscan`, `vol_windows_desktops`, `vol_windows_devicetree`, `vol_windows_dlllist`, `vol_windows_driverirp`, `vol_windows_driverscan`, `vol_windows_envars`, `vol_windows_etwpatch`, `vol_windows_filescan`, `vol_windows_getservicesids`, `vol_windows_getsids`, `vol_windows_handles`, `vol_windows_iat`, `vol_windows_info`, `vol_windows_joblinks`, `vol_windows_kpcrs`, `vol_windows_malware_direct_system_calls`, `vol_windows_malware_drivermodule`, `vol_windows_malware_hollowprocesses`, `vol_windows_malware_indirect_system_calls`, `vol_windows_malware_ldrmodules`, `vol_windows_malware_malfind`, `vol_windows_malware_pebmasquerade`, `vol_windows_malware_processghosting`, `vol_windows_malware_psxview`, `vol_windows_malware_skeleton_key_check`, `vol_windows_malware_suspicious_threads`, `vol_windows_malware_svcdiff`, `vol_windows_malware_unhooked_system_calls`, `vol_windows_mbrscan`, `vol_windows_mftscan_ads`, `vol_windows_mftscan_mft_scan`, `vol_windows_mftscan_resident_data`, `vol_windows_modscan`, `vol_windows_modules`, `vol_windows_mutantscan`, `vol_windows_connections`, `vol_windows_orphan_kernel_threads`, `vol_windows_poolscanner`, `vol_windows_privileges`, `vol_windows_processes`, `vol_windows_pstree`, `vol_windows_registry_amcache`, `vol_windows_registry_cachedump`, `vol_windows_registry_certificates`, `vol_windows_registry_getcellroutine`, `vol_windows_registry_hashdump`, `vol_windows_registry_hivelist`, `vol_windows_registry_hivescan`, `vol_windows_registry_lsadump`, `vol_windows_registry_printkey`, `vol_windows_registry_scheduled_tasks`, `vol_windows_registry_userassist`, `vol_windows_sessions`, `vol_windows_shimcachemem`, `vol_windows_ssdt`, `vol_windows_statistics`, `vol_windows_suspended_threads`, `vol_windows_svclist`, `vol_windows_svcscan`, `vol_windows_symlinkscan`, `vol_windows_thrdscan`, `vol_windows_threads`, `vol_windows_timers`, `vol_windows_truecrypt`, `vol_windows_unloadedmodules`, `vol_windows_vadinfo`, `vol_windows_vadwalk`, `vol_windows_verinfo`, `vol_windows_virtmap`, `vol_windows_windows`, `vol_windows_windowstations`

**MemProcFS** (38 capabilities, `mpfs_*`): the CSV files of its forensic mode (processes, modules, handles, network, services, timelines, FindEvil).
Artifact type `memory_dir`; tool: MemProcFS; host OS: Windows.

`mpfs_amcache_applications`, `mpfs_amcache_device_containers`, `mpfs_amcache_devices_pnp`, `mpfs_amcache_driver_binaries`, `mpfs_amcache_driver_packages`, `mpfs_amcache_files`, `mpfs_amcache_shortcuts`, `mpfs_devices`, `mpfs_drivers`, `mpfs_eventlog`, `mpfs_eventlog_data`, `mpfs_eventlog_summary`, `mpfs_files`, `mpfs_findevil`, `mpfs_handles`, `mpfs_modules`, `mpfs_net`, `mpfs_netdns`, `mpfs_prefetch`, `mpfs_process`, `mpfs_services`, `mpfs_tasks`, `mpfs_threads`, `mpfs_timeline_all`, `mpfs_timeline_amcache`, `mpfs_timeline_eventlog`, `mpfs_timeline_kernelobject`, `mpfs_timeline_net`, `mpfs_timeline_ntfs`, `mpfs_timeline_prefetch`, `mpfs_timeline_process`, `mpfs_timeline_registry`, `mpfs_timeline_task`, `mpfs_timeline_thread`, `mpfs_timeline_web`, `mpfs_unloaded_modules`, `mpfs_virtualmachines`, `mpfs_yara`

<!-- END generated:memory -->

## Runners

A runner reads one or more artifact types and writes one or more capabilities. A row groups the runners of one parser or tool, which
can differ by table layout or by the analysis machine. "In-house" means a
parser of this repository; the others drive an external tool.

<!-- BEGIN generated:runners -->

| Runner | Reads | Tool | Capabilities |
| --- | --- | --- | --- |
| Hayabusa | Event logs, matched against detection rules: one row per match | Hayabusa | `event_timeline` |
| evtx_dump | Event logs: every event record | evtx_dump | `event_timeline` |
| Event log coverage (in-house, with evtx_dump) | Event logs: what each file holds | evtx_dump | `event_log_coverage` |
| RECmd | Registry hives, through RECmd batches and plugins | RECmd (EZ Tools) | `registry_entries` |
| Juntei | Scheduled task definitions, Microsoft Defender logs and PSReadLine history | Juntei | `scheduled_tasks`, `defender_log_entries`, `powershell_history` |
| Windows Search index | Windows Search: `Windows.edb`, `Windows.db` and `Windows-gather.db` | Juntei | `search_index_items` |
| Windows Timeline | Windows Timeline: `ActivitiesCache.db` | Juntei | `activity_timeline` |
| CryptnetUrlCache | CryptoAPI URL cache: `CryptnetUrlCache` `MetaData` and `Content` | Juntei | `cryptnet_url_cache` |
| IIS logs | IIS (W3C) and HTTPERR logs, also gzip-compressed rotations | Juntei | `web_access_logs` |
| RDP bitmap cache | `Cache????.bin` and `bcache*.bmc` of the RDP client: screen tiles as rows and PNG sheets | Juntei | `rdp_cache_tiles` |
| RDP bitmap cache text | The same caches: lines Tesseract reads on the sheets, as inferred leads | Juntei and Tesseract | `rdp_cache_text` |
| Remote access tools | Logs of AnyDesk, TeamViewer, Splashtop, RustDesk and Atera, and ScreenConnect's `user.config` | Juntei | `remote_access_logs` |
| ShellBags | ShellBags of NTUSER.DAT and UsrClass.dat, decoded into shell items | In-house | `shellbag_access` |
| Prefetch | Prefetch files, including the compressed files of Windows 10 and 11 | In-house | `prefetch_execution` |
| RecentFileCache | RecentFileCache.bcf of Windows 7 | In-house | `recentfilecache_entries` |
| LECmd | Shortcut (.lnk) files | LECmd (EZ Tools) | `lnk_access` |
| JLECmd | Jump Lists | JLECmd (EZ Tools) | `jumplist_access` |
| Recycle Bin | Recycle Bin `$I` files and INFO2 | In-house | `recycle_bin_entries` |
| BITS jobs | BITS: `qmgr.db`, its logs and `qmgr*.dat` | In-house | `bits_jobs` |
| Office macros | VBA of the Office files that run at startup, or other Office documents given as `office_macro_dir` | oletools | `office_vba_modules` |
| Windows notifications | Notification database of each user: `wpndatabase.db` | In-house | `windows_notifications` |
| Removed Windows notifications | The same database, when it has a `-wal` file | In-house | `windows_notifications_removed` |
| Outlook mail | Outlook: PST and OST files of the usual folders, or files given as `outlook_dir` | Juntei | `outlook_items` |
| Outlook attachments | Outlook: the same files | Juntei | `outlook_attachments` |
| PCA logs | Program Compatibility Assistant: `appcompat\pca` of Windows 11 22H2 and later | Juntei | `pca_entries` |
| OneDrive sync database | OneDrive: `SyncEngineDatabase.db` | In-house | `onedrive_items` |
| OneDrive deletions | OneDrive: `SafeDelete.db` | In-house | `onedrive_deletions` |
| OneDrive logs | OneDrive: activity logs | In-house | `onedrive_logs` |
| AmcacheParser | Amcache.hve, through the AmcacheParser CSVs; the `_Databases_*` and `_OldFormat_*` CSVs stay in the raw output and are not normalized | AmcacheParser (EZ Tools) | `amcache_file_entries`, `amcache_driver_binaries`, `amcache_device_containers`, `amcache_driver_packages`, `amcache_device_pnps` |
| SRUM | SRUDB.dat, with its transaction logs replayed | In-house | `srum_*` (12) |
| UAL | User Access Logging databases of Windows Server, with their logs replayed | In-house | `ual_client_access`, `ual_role_access`, `ual_dns`, `ual_virtual_machines`, `ual_system_identity`, `ual_chained_databases` |
| MFTECmd | $MFT file records | MFTECmd (EZ Tools) | `mft_entries`, `file_timeline` |
| Bodyfile | A Sleuth Kit style bodyfile | In-house | `file_timeline` |
| USN journal | $UsnJrnl:$J, with paths restored from $MFT and the journal itself, and the USN records only $LogFile holds | In-house | `usn_journal` |
| $LogFile | $LogFile log records and the events rebuilt from them | In-house | `logfile_records`, `logfile_transactions` |
| Security descriptors | $Secure:$SDS descriptors and their access control entries | In-house | `ntfs_security_descriptors`, `ntfs_security_aces` |
| Volume info | $Boot volume geometry | In-house | `volume_info` |
| WMI repository | The WMI CIM repository: event subscriptions and CCM_RecentlyUsedApps | In-house | `wmi_subscriptions`, `ccm_recently_used_apps` |
| Browsers | Chromium-family browsers, Firefox and Internet Explorer: SQLite, JSON, LevelDB, session and cache files | In-house | `chromium_*` (50), `firefox_*` (26), `ie_*` (4) |
| Volatility 3 | Memory images, one capability per plugin | Volatility 3 | `vol_*` (78) |
| MemProcFS | Memory images, one capability per forensic-mode CSV | MemProcFS | `mpfs_*` (38) |
| pstrings | Strings of memory images, page files and hibernation files | pstrings | `binary_strings` |

<!-- END generated:runners -->

## Ad-hoc tools

The ad-hoc tools run on one artifact, one file or, for CyberChef, a value in the request (`start_adhoc_analysis`, `start_adhoc_derivation`) and keep their
results until you delete them. `list_adhoc_tools` shows which of them the server can run now. They read evidence the capabilities do not
parse, or read it a second way: scan a file with YARA rules, carve a byte range, list an archive, emulate a sample.

<!-- BEGIN generated:adhoc-tools -->

| Tool | Job kind | Reads | Names |
| --- | --- | --- | --- |
| Volatility 3 | analysis | `memory_dir` | `windows.memmap.Memmap`, `windows.pe_symbols.PESymbols`, `string_mappings.StringMappings`, `windows.vadregexscan.VadRegExScan`, `windows.vadyarascan.VadYaraScan`, `windows.mftscan.ADS`, `windows.mftscan.MFTScan`, `windows.mftscan.ResidentData`, `pe_headers.PEHeaders`, `windows.registry.printkey.PrintKey` |
| MemProcFS | analysis | `memory_dir` | `memprocfs.yara`, `memprocfs.string_owner`, `memprocfs.pe_headers` |
| YARA-X | analysis | one file or directory of any artifact except `disk_image` | `yara_x.scan` |
| YARA-X | analysis | one file of any artifact except `disk_image` | `yara_x.pe_header`, `yara_x.pe_sections`, `yara_x.pe_imports`, `yara_x.pe_exports`, `yara_x.pe_resources`, `yara_x.pe_signatures`, `yara_x.pe_version_info`, `yara_x.pe_rich_signature`, `yara_x.pe_data_directories`, `yara_x.pe_certificates`, `yara_x.pe_countersignatures` |
| Detect It Easy | analysis | one file of any artifact except `disk_image` | `die.scan`, `die.entropy` |
| capa | analysis | one file of any artifact except `disk_image` | `capa.scan` |
| FLOSS | analysis | one file of any artifact except `disk_image` | `floss.strings` |
| evtx_dump | analysis | one file or directory of any artifact except `disk_image` | `evtx_dump.records` |
| Built in | analysis | one file or directory of any artifact except `disk_image` | `prefetch.header`, `prefetch.runs`, `prefetch.volumes`, `prefetch.files_loaded`, `prefetch.directories` |
| CyberChef | analysis | one file of any artifact except `disk_image`, or a value given in the request | `cyberchef.bake` |
| 7-Zip | analysis | one file of any artifact except `disk_image` | `sevenzip.list` |
| speakeasy | analysis | one file of any artifact except `disk_image` | `speakeasy.emulate` |
| Volatility 3 | derivation | `memory_dir` | `windows.dumpfiles.DumpFiles`, `windows.pedump.PEDump`, `windows.memmap.Memmap`, `windows.vadinfo.VadInfo` |
| MemProcFS | derivation | `memory_dir` | `memprocfs.vad_dump` |
| Built in | derivation | one file of any artifact except `disk_image` and `memory_dir` | `carve.range` |
| CyberChef | derivation | one file of any artifact except `disk_image` and `memory_dir`, or a value given in the request | `cyberchef.bake` |
| 7-Zip | derivation | one file of any artifact except `disk_image` and `memory_dir` | `sevenzip.extract` |
| Juntei | derivation | one file of any artifact except `disk_image` and `memory_dir` | `outlook.attachment` |
| speakeasy | derivation | one file of any artifact except `disk_image` and `memory_dir` | `speakeasy.emulate` |

<!-- END generated:adhoc-tools -->

A file tool can also take a value from the result of an earlier job (`input_ref`) in place of a file.
