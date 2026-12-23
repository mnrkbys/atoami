# ADR-0132: Add `setup-tools update-rules`, a Rule-Data-Only Refresh for Already-Installed Tools

- Status: Accepted
- Date: 2026-11-02
- Scope: `docs/design/11-entrypoints.md`「`setup-tools`仕様」「`setup-tools update-rules`」, `docs/design/14-quality-and-ops.md`（STL-062〜STL-073、CLI-004）, `docs/index.md`, `artifact_processor/cli/_parser.py`, `artifact_processor/cli/setup_command.py`, `artifact_processor/tool_setup/update_rules.py`, `artifact_processor/tool_setup/handlers/hayabusa.py`, `artifact_processor/tool_setup/handlers/eztools.py`

## Context

Two of `setup-tools`' tools carry rule data that their own upstream publishes independently of a new release of the executable itself: Hayabusa's `rules/` (a git checkout `hayabusa update-rules` refreshes in place) and RECmd's `BatchExamples/` (refreshed by `RECmd --sync`). `setup-tools install` and `update` already run both of these once, as part of placing a newly downloaded executable (`HayabusaSetupHandler._run_update_rules`, `EZToolsSetupHandler._sync_recmd`), but neither command runs them again without also re-downloading and re-verifying the executable itself. An investigator who wants fresher Hayabusa rules or a fresher RECmd batch set, without also wanting to re-fetch and re-verify a binary that has not changed, has no `setup-tools` command for that: the only way to make either upstream command run again today is `setup-tools update`, which repeats the entire download-verify-publish cycle to get there.

ADR-0130 separately gave the differential run a way to notice that a Runner's recorded `rules_digest` (the content of exactly these two rule sources) no longer matches what is on disk, and to warn (`W_RULES_DIGEST_STALE`) rather than rerun anything by itself. That mechanism only notices a change that has already happened; it has no part in making one happen. The user decided, on 2026-11-02, to add the command that makes rule data stale on purpose: `setup-tools update-rules`, which touches only the rule data of tools already installed and never downloads an executable.

## Decision

- **New subcommand, `setup-tools update-rules`**, accepting `--tool <name>` (repeatable, `hayabusa` or `eztools` only) or `--all` (both, in that fixed order), plus `--setup-config` / `--setup-lock` / `--volatility3-requirements` (read for output-shape consistency with the other subcommands; neither the lock nor the requirements file is actually read), `--tools-config` (read to find the already-installed paths), `--dry-run` and `--verbose-setup-logs`. It does not accept `--tools-root`: nothing is installed anywhere, so there is no install root to name.
- **It requires the tool to already be installed.** `--tool hayabusa` reads `tools.hayabusa` from `--tools-config`; `--tool eztools` reads `tools.recmd` (and, on Linux, `tools.dotnet`, the same split `install`/`update` already make for running a `.dll` tool). A missing key, or a recorded path with no file at it, is `E_SETUP_TOOL_NOT_INSTALLED` before anything runs, naming the missing `tools.*` key and pointing at `setup-tools install --tool <name>`. This is a new code: no existing `E_SETUP_*` answers "this tool was never installed" specifically — `E_SETUP_NOT_PINNED` is about the *lock* missing an entry for this platform, a different cause this command never reaches (it reads no lock), and `E_SETUP_NOT_IMPLEMENTED` is about a platform this project cannot install the tool on at all, not about whether this particular host happens to have it yet.
- **It runs exactly the upstream commands `install`/`update` already run**, against the already-installed executable: `<hayabusa executable> update-rules` for `hayabusa`; `RECmd --sync` (through the recorded `dotnet` on Linux) for `eztools`. Neither executable is replaced, re-downloaded, or re-verified. A .NET host that cannot start `RECmd --sync` is the existing `W_SETUP_DOTNET_NOT_FOUND` warning (`EZToolsSetupHandler._sync_recmd`, reused as-is), not a failure: the same behaviour `install`/`update` already have for the same condition.
- **Failure safety follows the self-managed-root pattern (`docs/design/11-entrypoints.md`「冪等性と安全性」), narrowed to the rule directory alone.** Before running the upstream command, the directory it is about to rewrite — `rules/` for Hayabusa, `BatchExamples/` for RECmd — is copied aside; a failure of the upstream command restores that copy. Nothing else under the tool's installation is touched or copied, which keeps the backup to the size of the rule data rather than the whole tool (`BatchExamples/` is a small fraction of an EZ Tools install; `rules/` likewise beside a Hayabusa binary). `artifact_processor.tool_setup._publish.recoverable_in_place` already implements exactly this copy-aside/restore contract for an arbitrary root; this reuses it unchanged, pointed at the narrower directory instead of the whole install.
- **`config/recmd_batches/` is out of scope.** It is a repository-tracked, git-managed set of batch files this project maintains itself (`docs/design/05-configuration.md`「リポジトリ所有のRECmdバッチ」); `RECmd --sync` only ever rewrites RECmd's own `BatchExamples/`, and nothing in this command touches a path under `config/`.
- **Result shape matches `install`/`update`** (`tool` / `action` / `status` / `installed_path` / `details`), with `action: "update-rules"` and `installed_path` unchanged (the executable did not move). No `artifacts[]`: nothing was fetched or verified, so there is nothing to list there. `hayabusa`'s `details` carries `rules_commit_before`/`rules_commit_after` (the `rules/` git commit, read with the existing `read_rules_commit`, before and after the upstream command runs) when each side is readable — cheap, since the function already exists and is called once more than `install`/`update` already call it. `eztools`'s `details` carries `recmd_sync=true`/`false`, the same field `install`/`update` already report for the same outcome.
- **This command never touches a case.** A `rules/` or `BatchExamples/` change it makes is picked up by the existing ADR-0130 mechanism on the next `run`/`reanalyze` of any case that uses the affected Runner: the recorded `_meta.json.runners[].rules_digest` no longer matches `current_rules_digest()`, the differential run still skips the completion, and it warns `W_RULES_DIGEST_STALE`. Rebuilding a result under the refreshed rules is the investigator's own later call, through `reanalyze --capability`, exactly as ADR-0130 already decided for any `rules_digest` change — this command does not shortcut that decision or rerun anything itself.

## Alternatives Considered

### Fold this into `setup-tools update`

Rejected. `update` always re-downloads, re-verifies and re-publishes the executable (`docs/design/11-entrypoints.md`「`setup-tools`仕様」: "`install`と`update`は...lockが定める版だけを導入する"); an investigator who only wants fresher rules would pay for a full re-fetch of a binary that has not changed, and `update`'s own safety story (commit boundary around the whole publication) does not need to apply to a change this much smaller. A separate command lets the blast radius of a failure (and of the backup it takes) match the size of what actually changes.

### Reuse `E_SETUP_NOT_PINNED` for "not installed"

Rejected. `E_SETUP_NOT_PINNED` is defined around the *lock* (`config/setup-tools.lock.yaml` missing an entry this platform needs); `update-rules` never reads the lock at all, so recycling that code would describe a cause this command cannot have. A reader debugging the failure would look at the lock and find nothing wrong with it.

### Back up the whole tool installation, not just the rule directory

Rejected. `recoverable_in_place` already supports pointing at any root; backing up the whole `hayabusa/<version>/` or `eztools/` tree to protect a change confined to `rules/` or `BatchExamples/` would cost a full extra copy of the tool for no corresponding safety benefit, since nothing outside the rule directory is ever written.

### No new command; document `update` as the way to refresh rules

Rejected by the user. This was the status quo this ADR replaces; see Context.

## Consequences

- Two existing, already-tested behaviours (`_run_update_rules`, `_sync_recmd`) gain a second caller; neither changes.
- A new backup/restore boundary, narrower than any existing one in `tool_setup`, is added for exactly two directories (`rules/`, `BatchExamples/`).
- A new error code, `E_SETUP_TOOL_NOT_INSTALLED`, is added to the `E_SETUP_*` family for the one precondition no prior `setup-tools` command needed to check (every other command starts from the lock, not from what is already on disk).
- An investigator can refresh Hayabusa's or RECmd's rules without re-downloading either executable, at the cost of a new command to learn; `--all` covers both with one invocation.
- This command creates exactly the situation ADR-0130 already designed for (a `rules_digest` that no longer matches a case's recorded one); no new warning, error, or rerun behaviour is needed on the case side.

## Revisit When

- A future tool gains its own in-place-refreshable rule data; it would use the same `recoverable_in_place`-on-a-subdirectory pattern this ADR establishes.
- `E_SETUP_TOOL_NOT_INSTALLED` turns out to be the right code for a "not installed yet" precondition some other `setup-tools` command later needs too, in which case its definition should move out of this ADR's scope into a shared one.

## References

- ADR-0130: [Warn on a Stale External Rules Digest Instead of Rerunning, and Scope Reanalysis by Capability](0130-warn-on-stale-rules-digest-and-scope-reanalyze-by-capability.md) (the mechanism that notices a `rules_digest` this command changes, and the `reanalyze --capability` that rebuilds a result under it)
- `docs/design/11-entrypoints.md`「冪等性と安全性」（自己管理ルート, the pattern `recoverable_in_place` implements and this command reuses narrowed to one subdirectory）
- `docs/design/05-configuration.md`「リポジトリ所有のRECmdバッチ」（`config/recmd_batches/`, confirmed out of scope）
- `artifact_processor/tool_setup/_publish.py` (`recoverable_in_place`)
- `artifact_processor/tool_setup/handlers/hayabusa.py` (`_run_update_rules`), `artifact_processor/tool_setup/handlers/eztools.py` (`_sync_recmd`) — the upstream-command callers this reuses
