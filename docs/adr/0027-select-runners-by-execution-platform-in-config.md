# ADR-0027: Select Runners by Execution Platform in `config.yaml`

- Status: Accepted
- Date: 2026-09-25
- Scope: `docs/design/05-configuration.md`「実行環境による選択（`run_on`）」「run時のtools必須条件」「Capability割り当ての整合性検証」, `docs/design/06-capability-resolver.md`「実行環境による絞り込み（`run_on`）」, `docs/design/08-runner-contract.md`「Runner構成変更時のクリーンアップ規約」, `docs/design/14-quality-and-ops.md` 14.2（`E_NO_RUNNER_FOR_PLATFORM`）, `config/config.yaml`

## Context

The pipeline has to run on Linux as well as on Windows. Several runners drive Windows-only executables; `prefetch_execution` is the first capability to gain a second runner, DissectPrefetchRunner, which reads `.pf` files directly and needs no external tool. On a Windows host PECmdRunner should keep doing the work; on a Linux host DissectPrefetchRunner should.

The resolver already selects runners on three conditions: `enabled`, the runner entry's `os`, and the artifact types the runner accepts (chapter 6). None of them fits. `os` is the operating system of the *analyzed* host, recorded in `case.yaml`. The Prefetch files of a Windows host are Windows evidence wherever they are analyzed, so both runners carry `os: [windows]`. Which runner applies depends on a different axis: the operating system artifact-processor itself is running on.

Without a new condition, the only lever is `enabled`, and an operator moving between platforms would have to edit it before every run. Forgetting to do so leads to one of two outcomes. On Linux, PECmdRunner is selected and `run` refuses to start for lack of `tools.pecmd`. On Windows, if DissectPrefetchRunner was left enabled next to PECmdRunner, the same evidence is stored twice under two `_source` values.

## Decision

**Each runner entry in `config/config.yaml` may declare `run_on`, the list of execution platforms on which the resolver may select it.** The values are `windows` and `linux`, typed with the existing `HostOS` vocabulary; omitting the key means every platform. The execution platform is derived from `sys.platform` (`win32` → `windows`, `linux` → `linux`); any other platform matches no `run_on` value. The bundled configuration gives PECmdRunner `run_on: [windows]` and DissectPrefetchRunner `run_on: [linux]`, both with `os: [windows]`.

The resolver receives the platform as input data, like the accepted-type mapping. When every enabled runner that matches on OS and artifact type is excluded by `run_on` alone, the task is skipped with **`E_NO_RUNNER_FOR_PLATFORM`**, not `E_NO_ENABLED_RUNNER`. A runner excluded by `run_on` requires no `tools.*` key. V4 ignores `run_on`, as it already ignores OS.

## Alternatives Considered

### A. Declare supported platforms on the runner itself (catalog or class attribute)

Rejected. A `supported_platforms` field on `RunnerDispatchSpec` in `runners/catalog.py`, or a class attribute beside `supported_artifact_types`, would put the fact next to the code that embodies it and could never disagree with the configuration. The resolver would filter automatically, just as it filters on accepted types.

For PECmdRunner such a declaration would be accurate, because its restriction is intrinsic. PECmd decompresses the Windows 10 and later compressed Prefetch format (`MAM`) through `ntdll.dll` (`RtlDecompressBufferEx`), so PECmd does not run on Linux: not with a .NET runtime installed, and not under a compatibility layer such as Wine either. It is still not declared in code, for three reasons:

- The other half of the choice is a preference, not a fact. DissectPrefetchRunner is pure Python and runs on Windows too. Whether an operator uses it there, for example to compare it against PECmd on the same evidence, is a deployment decision. Chapter 5 holds that switching between existing runners is completed by editing `config/config.yaml` alone.
- PECmd's restriction is already fully expressed by `run_on: [windows]` in the bundled configuration. A code-side declaration would state the same fact a second time.
- A wrong `run_on` is not silent. Selecting PECmdRunner on a platform where it cannot work surfaces as a failed task, not as an omitted one.

The cost is that the fact about PECmd lives in configuration, where an operator can contradict it, and nothing checks `run_on` against what a runner can actually do.

### B. Keep one configuration per platform and switch with `enabled`

Rejected. It needs no schema change: a Linux deployment ships a `config.yaml` with PECmdRunner disabled. But the same case directory is meant to be analyzable from either platform, and configuration files are copied between machines. Two files that must stay identical except for a few `enabled` flags drift apart, and the drift leads to exactly the two outcomes in the Context. It also leaves no way to tell "disabled on purpose" from "not for this platform", so a skip on the wrong platform would be reported as `E_NO_ENABLED_RUNNER`, a configuration error, when the configuration is correct.

### C. Select by tool availability at run time

Rejected. The runner whose tool path is missing or not executable would be skipped, and the next one would take over. This needs no new configuration at all. But it turns a missing tool from an error into a silent substitution. Chapter 5 requires the tools of every runnable runner precisely so that a misconfigured path fails the run, not narrows it. Under this alternative a typo in `tools.pecmd` on Windows would quietly switch the analysis to another runner, whose rows differ in known ways (`docs/design/10-normalized-schema.md`「DissectPrefetchRunner」).

### D. Reuse `os` with a broader meaning

Rejected. Letting `os` mean "the analyzed host's OS or the platform we run on" would avoid a new key. But `os` is matched against `case.yaml` for every runner, and both prefetch runners need `os: [windows]` whatever platform analyzes the evidence. A single key cannot express "Windows evidence, analyzed on Linux".

## Consequences

### Positive

- One `config.yaml` serves both platforms, and the runner applied to a given platform is visible in it.
- A skip caused by the platform is reported as `E_NO_RUNNER_FOR_PLATFORM`, which tells the operator to run elsewhere or configure a runner, not to fix a configuration that is correct.
- `run` on Linux no longer requires `tools.pecmd` for a runner it will not execute.

### Negative

- A case analyzed on one platform and re-analyzed on the other holds rows from both runners. `_source` differs, so the second run does not replace the first (chapter 8, 「異なるRunner間の衝突」). The orphan-source cleanup of chapter 8 does not remove them either: a runner excluded by `run_on` still counts as enabled there, so a re-analysis that changed no configuration does not discard results produced on another platform. This is the existing behaviour of any capability with more than one runner, but here both runners claim `full` coverage of the same evidence, so a reader who does not filter by source sees each execution twice.
- `run_on` can claim a platform a runner does not support. Nothing validates it against the runner's actual portability; the mismatch shows only as failed tasks.

## Revisit When

An intrinsically platform-bound runner such as PECmdRunner is repeatedly misconfigured with a `run_on` it cannot honour. A code-side declaration of the platforms it can run on would then be added, checked against `run_on` at validation time, alongside this configuration key rather than replacing it. Or re-analysis on a second platform becomes common enough that the duplicated rows need a policy of their own.

## References

- `docs/design/05-configuration.md`「実行環境による選択（`run_on`）」「run時のtools必須条件」「Runner・Capabilityの追加/切り替え手順」
- `docs/design/06-capability-resolver.md`「実行環境による絞り込み（`run_on`）」
- `docs/design/08-runner-contract.md`「normalized.sqliteマージ規約」「Runner構成変更時のクリーンアップ規約」
- `docs/design/10-normalized-schema.md`「DissectPrefetchRunner」
- `docs/design/14-quality-and-ops.md` 14.2
