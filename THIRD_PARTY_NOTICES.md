# Third-Party Notices

AtoAmi is licensed under the GNU Affero General Public License,
version 3 or any later version (AGPL-3.0-or-later). See [LICENSE](LICENSE).

This file lists the third-party material that is included in this repository
and the projects whose formats or documentation the code was written from.
The external tools that `setup-tools` downloads are not part of this
repository; the README describes them. The public samples used to evaluate
the tool are credited in the README.

## 1. Third-party files included in this repository

### regipy test data (MIT License)

The registry hives in `tests/fixtures/shellbags/` (`UsrClass.dat.xz`,
`UsrClass.dat.LOG1.xz`, `UsrClass.dat.LOG2.xz` and `NTUSER_BAGMRU.DAT.xz`) are
taken from the test data of regipy
(<https://github.com/mkorman90/regipy>, commit `c272cb0`,
`regipy_tests/data/`). They are included unchanged, as the xz-compressed files
the upstream repository holds. These files remain under the MIT License below.
The AGPL does not apply to them.

```text
MIT License

Copyright (c) 2019

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### OneDrive log reading, adapted from ydkhatri/OneDrive (MIT License)

`atoami/runners/onedrive/logs.py` follows the record layout, the key files and
the de-obfuscation of `odl.py` in ydkhatri/OneDrive
(<https://github.com/ydkhatri/OneDrive>). Parts derived from it remain under the
MIT License below.

```text
MIT License

Copyright (c) 2022 Yogesh Khatri (@swiftforensics)

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### Data derived from other projects and from Windows

- `atoami/runners/registry/shell_folder_names/names.json` maps
  shell-folder GUIDs to names. The names were read from the registry of a
  Windows 11 25H2 installation (build 26200.8875). The set of GUIDs to look up
  started from the table in `dissect.target`
  (`dissect/target/helpers/shell_folder_ids.py`, AGPL-3.0-or-later,
  <https://github.com/fox-it/dissect.target>). The names in that table are not
  copied.
- `atoami/runners/files/cyberchef_operations.json` is data
  extracted from CyberChef 11.7.0 (Crown Copyright, GCHQ, Apache-2.0,
  <https://github.com/gchq/CyberChef>): the operation names, the operations
  that return a list of files, and the argument names and choice strings of
  the operations. CyberChef itself is not included. The Apache License,
  Version 2.0 is at <https://www.apache.org/licenses/LICENSE-2.0>.
- `atoami/tool_setup/trust/*.pem` are the public Sectigo Public
  Code Signing Root R46 and Sectigo Public Time Stamping Root R46
  certificates, used to verify the signatures of EZ Tools.
- `atoami/runners/browser/search_engines.yaml` includes the domains
  published at <https://www.google.com/supported_domains>.

## 2. Formats and implementations this code was written from

The following projects were read as references for file formats and behaviour.
The code in this repository is a separate implementation, and no source file of
these projects is included. They are credited because their work made the
formats readable.

- Microsoft Extensible-Storage-Engine (MIT License,
  <https://github.com/microsoft/Extensible-Storage-Engine>): the transaction
  log record layout used by `atoami/runners/ese_replay/`.
- Microsoft Open Specifications \[MS-XCA\]: the LZ77 and LZXPRESS Huffman
  compression used in Prefetch files and ESE log records.
- jschicht/LogFileParser (MIT License) and Sootmark/ntfslog (MIT License or
  Apache-2.0): NTFS `$LogFile` structures.
- CyberCX-DFIR/usnjrnl_rewind (MIT License,
  <https://github.com/CyberCX-DFIR/usnjrnl_rewind>) and the NTFS UsnJrnl Rewind
  technique it implements (<https://cybercx.com.au/blog/ntfs-usnjrnl-rewind/>):
  restoring the paths of deleted directories by walking `$UsnJrnl:$J` from the
  newest record. Only the technique is used; no code of the tool is included.
- Linux `fs/ntfs3` (GPL-2.0-only,
  <https://github.com/torvalds/linux/tree/master/fs/ntfs3>): read for the
  behaviour of the NTFS log file service. No code of it is included.
- libyal (Joachim Metz), format documentation of libscca, libmsiecf, libfwsi
  and libfwps: Windows Prefetch, MSIE Cache File and Windows Shell Item formats.
- EricZimmerman/Prefetch (PECmd, MIT License): Prefetch layouts.
- Chromium, V8 and LevelDB (BSD-3-Clause): session files, page state,
  IndexedDB, sync data, HTTP cache and LevelDB formats.
- Mozilla Firefox (MPL-2.0): structured clone and IndexedDB formats.
- Sootmark/bits (MIT License or Apache-2.0,
  <https://github.com/Sootmark/bits>): the record layout and the markers of the
  BITS queue files and database used in `atoami/runners/bits/`.
- KotlaAvinash/qmgr_bits_parser (MIT License,
  <https://github.com/KotlaAvinash/qmgr_bits_parser>): the job records that hold
  errors and no transient error count.
- Volatility 3 and MemProcFS: the plugin names and CSV column names recorded in
  the capability catalogs. Neither tool is included.

## 3. MITRE ATT&CK

The tool passes on the MITRE ATT&CK® and Malware Behavior Catalog entries that
capa reports for a file. ATT&CK® is a registered trademark of The MITRE
Corporation. MITRE's terms of use are at
<https://attack.mitre.org/resources/legal-and-branding/terms-of-use/>:

> The MITRE Corporation (MITRE) hereby grants you a non-exclusive,
> royalty-free license to use ATT&CK® for research, development, and
> commercial purposes. Any copy you make for such purposes is authorized
> provided that you reproduce MITRE's copyright designation and this license in
> any such copy.
>
> © 2026 The MITRE Corporation. This work is reproduced and distributed with
> the permission of The MITRE Corporation.

## 4. Dependencies

Python dependencies are installed by the package manager and are not part of
this repository. Their licenses are in the installed packages. They include
`dissect.target` and `flow.record` (AGPL-3.0-or-later), `yarp` (GPL-3.0),
`libfwsi-python` and `libfwps-python` (LGPL-3.0-or-later), and packages under
the MIT, BSD-3-Clause and Apache-2.0 licenses, among them `markdown-it-py` and
`mdurl` (MIT).
