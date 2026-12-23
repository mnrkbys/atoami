# ADR-0215: Ship the MemProcFS Capabilities Enabled, Like Volatility

- Status: Accepted
- Date: 2026-11-26
- Scope: `config/config.yaml`, `docs/design/05-configuration.md`「ツール実行パス」「MemProcFS系Capabilityの設定」, `docs/design/14-quality-and-ops.md` MPF-002, `artifact_processor/mcp/guide/memory.md`, `tests/test_volatility_catalog.py`, `tests/test_memprocfs_catalog.py`, `tests/test_memprocfs_runner.py`

## Context

ADR-0208 shipped all 38 `mpfs_*` entries in `config/config.yaml` with `enabled: false`, so that a host without `memprocfs` would still start a `run` and analyze everything else: the scheduler stops a `run` whose enabled tasks need a tool the host has not configured (chapter 7 「設定整合エラー（fail-fast）」, ADR-0210 in the same way for libraries), and the disabled default kept a missing MemProcFS from blocking Volatility. In practice the disabled default hides the capabilities where they are usable. `setup-tools install` with no `--tool` already installs `memprocfs` on every platform it has a wheel for, so the same command that provisions the other tools provisions this one, yet the shipped configuration still asks the operator to edit 38 entries to use it. The memory guide directs investigators from Volatility's rows to `mpfs_*` rows (the owners of connections Volatility could not attribute, ADR-0208's Context), but a case built on the shipped configuration has no such rows until someone enables them and re-analyzes.

The one platform where MemProcFS genuinely cannot run is Linux aarch64: `memprocfs` publishes no wheel for it, so `setup-tools install` stops there with `E_SETUP_NOT_IMPLEMENTED` (ADR-0208, ADR-0209).

## Decision

1. **The shipped `config.yaml` sets `enabled: true` on every `mpfs_*` entry**, like the Volatility capabilities. Only the three mftscan capabilities still ship disabled (their own runtime-cost rule, chapter 5). `tools.memprocfs` therefore becomes a key the shipped configuration requires, and the example in chapter 5 「ツール実行パス」 carries it.
2. **The fail-fast rule is unchanged and nothing is added for its exception.** A host without `tools.memprocfs` does not start a `run` with the shipped configuration (`E_CONFIG_TOOL_MEMPROCFS_REQUIRED`); it runs `setup-tools install`, which includes `memprocfs`, or removes the `mpfs_*` entries. On Linux aarch64, where no wheel exists, the operator disables or removes the entries themselves; no skipping mechanism is introduced for that platform.

## Alternatives Considered

- **Keep the disabled default.** A host that installed MemProcFS still has to know the 38 entries exist and flip them; a case analyzed with the shipped configuration silently lacks the rows the guide sends investigators to.
- **Skip `mpfs_*` tasks when the platform has no wheel (Linux aarch64).** A new mechanism for one platform, and a `run` that silently omits a whole tool's capabilities wherever the install was skipped. Rejected: the operator can say so once, in the configuration.
- **Downgrade the missing tool to per-task skips instead of stopping the `run`.** Rejected: that changes the fail-fast rule of chapter 7 for every tool's benefit, not just MemProcFS's; `run` should not report a partial analysis as if the host were complete.
- **Auto-enable the entries when `tools.memprocfs` is configured.** Rejected: the configuration would no longer state what runs; an accidental key in `tools.yaml` would change the analysis.

## Consequences

- A host that has never run `setup-tools install` sees `run` stop before analysis where it previously ran Volatility alone: with no `tools.yaml` at all, `E_CONFIG_FILE_NOT_FOUND` names `setup-tools install` (chapter 5 「ツール実行パス」); with a `tools.yaml` that lacks the `memprocfs` key, the run's tool check stops it with `E_CONFIG_TOOL_MEMPROCFS_REQUIRED` (chapter 7 「設定整合エラー（fail-fast）」). Only a configured path whose executable was removed afterwards passes the check and fails per task with `E_TOOL_NOT_FOUND`, as every other tool's does. Installing the tool is the fix on every platform that has a wheel; on Linux aarch64 the documentation tells the operator to disable the entries.
- `mpfs_*` rows appear in cases analyzed on supported hosts without any operator step, and the guide's Volatility-to-MemProcFS paths become reachable by default.
- The MPF-002 and STL-060 expectations flip with the configuration: every `mpfs_*` entry is enabled, and `memprocfs` joins the tool keys the chapter 5 example must cover.
- MemProcFS's runtime cost is now inside every default `run` on a `memory_dir`; forensic mode is the run shared by all 38 tasks (ADR-0208), not 38 separate runs.

## Revisit When

- `memprocfs` publishes a Linux aarch64 wheel: the disable-by-hand note can go.
- A default `run` on the reference scale shows MemProcFS's shared forensic mode does not fit 14.1's scale S, as the mftscan trio did: then the runtime-cost rule, not the tool's availability, decides which entries ship disabled.

## References

- ADR-0208 (supersedes its shipped-`enabled: false` part of Decision 3; the rest stands), ADR-0209, ADR-0210
- `docs/design/05-configuration.md`「MemProcFS系Capabilityの設定」, `docs/design/07-job-scheduler.md`「設定整合エラー（fail-fast）」, `docs/design/14-quality-and-ops.md` MPF-002, STL-060
