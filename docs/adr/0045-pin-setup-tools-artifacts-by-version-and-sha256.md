# ADR-0045: Pin setup-tools Artifacts by Version and SHA-256

- Status: Accepted
- Date: 2026-10-08
- Scope: `docs/design/05-configuration.md`「setup-tools.lock.yaml」「volatility3-requirements.txt」「NTFS Log Trackerの取得」「EZ ToolsのLinuxでの実行」, `docs/design/11-entrypoints.md`「`setup-tools`仕様」, `docs/design/12-open-issues.md`, `docs/design/14-quality-and-ops.md` STL-026–STL-043, `config/setup-tools.yaml`, `config/setup-tools.lock.yaml`, `config/volatility3-requirements.txt`

## Context

`setup-tools` installed whatever the upstream endpoint served at that moment. Hayabusa and evtx_dump resolved the latest GitHub release. NTFS Log Tracker took the newest file in a public Drive folder. EZ Tools on Windows ran `Get-ZimmermanTools` (a mutable ZIP holding a PowerShell script) with `ExecutionPolicy Bypass`, which in turn fetched every tool from the vendor page. EZ Tools on Linux fetched `<Tool>.zip` from a URL with no version in it, and ran Microsoft's `dotnet-install.sh` to obtain the .NET runtime. Nothing was checked against a value the repository controls; the digest of what was installed was not recorded anywhere (CR-001 H-04, F-0014).

HTTPS authenticates the endpoint, not the content. A compromised release account, Drive folder or distribution endpoint would have its content installed and run with the operator's privileges on a forensic workstation. The installed parser could also drop or alter evidence while producing plausible normalized results. The design accepted this explicitly for NTFS Log Tracker, whose vendor publishes no checksum, and implicitly for the rest ("取得する版は固定しない", `docs/design/11-entrypoints.md`). This ADR reverses that.

Facts established on 2026-10-08 that the decision rests on:

- GitHub shows a `sha256:` digest on every release asset of the releases checked (Hayabusa v3.6.0 to v4.1.0, evtx_dump v0.11.1 to v0.12.3). Both projects keep old releases under versioned URLs.
- Microsoft publishes versioned runtime tarballs (`dotnet-runtime-<version>-linux-x64.tar.gz`) and a SHA-512 for each in `releases.json` (itself signed, `.p7s`). Older runtime versions stay listed there with their URLs and hashes. The tarball unpacks to the layout `dotnet-install.sh` produces (`dotnet`, `host/`, `shared/`).
- EZ Tools publishes `net9/<Tool>.zip` at a URL without a version and replaces the content in place. No official location keeps older builds: the vendor page links only the current ones, and the RECmd repository has no releases. A pinned digest therefore stops matching when the vendor updates, and the old bytes cannot be fetched again.
- `Get-ZimmermanTools` downloads the same `net9/<Tool>.zip` files the Linux path uses and expands them into `<root>/net9/`. The archives hold `<Tool>.exe` and `<Tool>.dll` together, so the Windows and Linux archives are one file per tool.
- Hayabusa's `update-rules` leaves `rules/` as a git checkout of `hayabusa-rules`, so the rule set's commit can be read after the fact.
- NTFS Log Tracker, Drive and every other source publish no digest of their own.

## Decision

**Every artifact `setup-tools` installs is pinned by version, URL and SHA-256 in a committed lock file, `config/setup-tools.lock.yaml`, per tool and per execution environment (Windows x64, Linux x86_64, Linux aarch64).** The lock is generated and never edited by hand. It is separate from `config/setup-tools.yaml`, which stays human-written (and commented) and says where to resolve artifacts from. A program rewrites the lock; a program does not rewrite a file that carries comments.

**`install` and `update` install what the lock names, and nothing else.** The downloaded file is hashed before it is unpacked, executed or published, and the verified file itself is what gets unpacked. A mismatch stops with `E_SETUP_DIGEST_MISMATCH` inside the existing commit boundary, so the installed tree and `config/tools.yaml` are left exactly as they were. `results[]` reports the version, URL and SHA-256 that were installed.

**A new subcommand, `setup-tools pin`, is the only way the lock moves.** It resolves the latest release from the source in `setup-tools.yaml`, downloads the artifact of every execution environment, computes SHA-256 and replaces the lock through a temporary file. It unpacks nothing, runs nothing and touches neither the installation nor `config/tools.yaml`, so a Linux host can produce the Windows values. `--check` reports the difference without writing. Where upstream publishes its own digest (GitHub's per-asset digest, Microsoft's SHA-512), `pin` compares it with what it computed and refuses a mismatch.

**When an artifact no longer matches its pin, the error says to run `setup-tools pin --tool <name>`.** For EZ Tools this is the normal case after a vendor update, and the operator re-pins deliberately; the new digest then appears as a reviewable change to the lock.

**EZ Tools on Windows fetch `<Tool>.zip` directly, as on Linux.** `Get-ZimmermanTools` and PowerShell with `ExecutionPolicy Bypass` are no longer run. Only the tools the runners use are installed, PECmd included on Windows. The .NET runtime on Windows is still the operator's own.

**The Linux .NET runtime is the version-pinned tarball, fetched directly and verified.** `dotnet-install.sh` is no longer run.

**Hayabusa's rules and RECmd's synced batch files are not pinned.** `update-rules` still installs the latest, and the commit it installed is recorded in `results[]` when it can be read. `RECmd --sync` still fetches the newest batch files from upstream's repository on every install; RECmd prints no version for them, so none is recorded (the user decided to treat both data sets alike, 2026-10-08). Authenticode verification is out of scope here and recorded in chapter 12.

**Volatility 3 is pinned through its own hash-locked requirements file, not the lock.** `config/volatility3-requirements.txt` is an ordinary pip requirements file (`name==version` with `--hash=sha256:` for every wheel), generated by `pin --tool volatility3` with `uv pip compile --universal --generate-hashes --only-binary :all:` from the `pip_package` and `extra_pip_packages` settings. Before it is written, `pin` checks that the file installs from wheels alone on Windows x64, Linux x86_64 and Linux aarch64 under Python 3.12 and 3.13 (the range `requires-python` allows), and fails otherwise. `install` and `update` make the venv match the file with `uv pip sync --require-hashes --only-binary :all:`. `uv` is a prerequisite found through `UV` and then `PATH`; it is not a Python dependency of this project.

## Alternatives Considered

### A. Record the digest at install time (trust on first use)

Rejected. The first fetch on each machine would be the one trusted, so an attacker who controls the endpoint at that moment is trusted for good, and different machines can hold different bytes under the same version label. The lock moves trust from "whatever each host first received" to "what a person reviewed and committed".

### B. Verify against the digests upstream publishes

Rejected as the sole control. Only some sources publish one (GitHub assets and Microsoft's runtime do; EZ Tools and Drive do not), so the rule would differ by tool and leave the most mutable sources unchecked. A digest published by the same account or host that serves the file also falls with that account or host. The upstream digests are kept as a cross-check at `pin` time, where they catch a corrupted or substituted download, not as the root of trust.

### C. Keep our own copies of the EZ Tools archives

Rejected. It would give the pin something to match after the vendor updates, but it makes the repository (or a project-run store) the distributor of third-party binaries, with the licensing, storage and hosting that implies. Re-pinning after a vendor update costs one command and leaves a reviewable diff.

### D. Continue or re-pin automatically when a digest does not match

Rejected. A warning that installs anyway, or an install that rewrites the lock to the new digest, is the unverified install again with an audit line. A mismatch has to stop, and moving the pin has to be a separate, explicit act.

### E. A maintainer script outside `setup-tools`

Rejected. Resolving the latest release and choosing the artifact for each environment is logic `setup-tools` already holds, and it would be duplicated. Operators also need to re-pin themselves when EZ Tools changes underneath the lock, so the capability has to ship in the command they already run.

### F. Install with pip, and use `uv` only to produce the file

Rejected. `pip install --require-hashes --only-binary :all:` would take `uv` off the install path, but it leaves in the venv whatever the file does not list, so after an update that drops a dependency the venv would no longer equal the reviewed file. `uv pip sync` makes the venv exactly the file's content. `uv` is needed to pin either way; requiring it to install as well adds one prerequisite for a host that only installs.

### G. Add `uv` to the project's Python dependencies

Rejected. The `uv` package ships its own copy of the binary, so the project would carry a second `uv` next to the operator's, with a version of its own, and drift between the two is a failure nobody asked for. `UV`, which `uv run` sets to its own path, and then `PATH` find the copy the operator already uses.

## Consequences

### Positive

- An installation is reproducible by version and verified by digest. The digest of everything installed is in the output.
- A compromised or silently replaced upstream artifact fails at `setup-tools` rather than running.
- `pin` can run on any host and is the single place that decides versions; installs have no network lookup of "latest".
- The PowerShell downloader and `dotnet-install.sh` are gone from the trust path.

### Negative

- Versions move only when someone runs `pin` and commits the lock (and the Volatility 3 requirements file). Staying current is now a task.
- The first `pin` is itself a trust-on-first-use step: it trusts what the endpoint serves then (cross-checked where upstream publishes a digest). The control is that the result is committed and reviewed, not that `pin` is infallible.
- EZ Tools break on every vendor update until the operator re-pins, and the old build cannot be recovered.
- Hayabusa's rules and RECmd's `--sync` batch files still follow upstream. Both are data, not executables, but they change what is detected and extracted.
- Existing Windows installations keep the extra tools `Get-ZimmermanTools` once installed; they are no longer updated.
- `uv` must be installed to pin or install Volatility 3. Wheel-only installation also means a dependency that publishes no wheel for one supported environment or Python blocks the pin until that changes.

## Revisit When

EZ Tools starts publishing versioned URLs or digests, or Authenticode verification is adopted (chapter 12), which could replace the EZ Tools pin with a signature check. Or the manual re-pin burden becomes a recurring problem and a scheduled `pin --check` is wanted. Or Volatility 3 needs a platform or Python outside the checked matrix, or a dependency that only ships as source.

## References

- `docs/reviews/CR-001.md` H-04 and `docs/reviews/README.md` F-0014
- `docs/design/05-configuration.md`「setup-tools.lock.yaml」
- `docs/design/11-entrypoints.md`「`setup-tools`仕様」「`setup-tools pin`」
- ADR-0028 (private .NET runtime): its use of `dotnet-install.sh` is replaced by the pinned tarball; the private runtime and required ICU stand
- ADR-0029 (gnu builds on Linux): the asset selection stands and now happens in `pin`
- Microsoft .NET 9.0 release metadata, https://builds.dotnet.microsoft.com/dotnet/release-metadata/9.0/releases.json (checked 2026-10-08)
- Hayabusa and evtx releases, https://github.com/Yamato-Security/hayabusa/releases and https://github.com/omerbenamram/evtx/releases (asset digests, checked 2026-10-08)
