# ADR-0225: Follow the Latest YARA Forge Release Instead of Pinning It

- Status: Accepted
- Date: 2026-11-30
- Scope: `docs/design/11-entrypoints.md`「`setup-tools`仕様」「YARA Forgeの導入」「`setup-tools update-rules`」「`setup-tools pin`」, `docs/design/05-configuration.md`「`setup-tools.lock.yaml`」, `docs/design/14-quality-and-ops.md`, `docs/mcp/06-evidence-access.md`「規則の集まり」, `artifact_processor/tool_setup/`, `config/setup-tools.lock.yaml`

## Context

ADR-0170 decision 3 pins YARA Forge in the setup lock by release tag and SHA-256, like the tools. YARA Forge rebuilds its packages daily. Newer rules reach a server only after someone runs `pin`, reviews the lock diff, commits it and runs `update`.

The packages are rule data, not code that runs. The project already follows upstream without a pin for the other rule data it installs: Hayabusa's `rules/` and RECmd's batch files (ADR-0045). The user decided, on 2026-11-30, that nobody needs to review a lock diff for YARA Forge, that every command that places it takes the latest release, and that the server keeps the latest and the one before.

This ADR replaces ADR-0170 decision 3 (the pin; the compile check before publishing stands) and, for YARA Forge only, the parts of ADR-0045 (`install` and `update` install what the lock names), ADR-0111 (only `pin` calls GitHub's API and sends the token) and ADR-0132 (`update-rules` downloads nothing and runs only the upstream tool's own command).

## Decision

1. **`yara_forge` leaves the setup lock and `pin`.** `install`, `update` and `update-rules` take the latest release. For a command that reads the lock, a `yara_forge` entry left in it is an unknown tool, `E_SETUP_CONFIG_INVALID`, like any other; no compatibility path reads or drops it.
2. **`update-rules` covers `yara_forge`**, last in `--all` after `hayabusa` and `eztools`. As for the other two, the tool must already be installed (`E_SETUP_TOOL_NOT_INSTALLED`). The new release goes beside the recorded one, so the recorded directory must have the layout `setup-tools` makes: `yara_forge/<tag>/`.
3. **The latest release is the one GitHub's "latest release" API names**, read the way `pin` reads it, including the optional token and `E_SETUP_DOWNLOAD_FAILED`. The tag must be eight digits, and the release must hold all three packages.
4. **Each package is checked against the asset's `sha256:` digest from that API.** A release without a digest for a package is refused. Nothing is placed unchecked.
5. **When the recorded directory is already the latest tag and holds the three rule files, nothing is fetched.** When a file is missing, the release is fetched and placed again. The result reports `version_before` and `version_after`.
6. **Two releases are kept.** After a new release is published and recorded, the tag directories under the same `yara_forge/` are removed, except the new one and the one `tools.yara_forge` named just before. Nothing is removed when there was no such directory there, when the tag did not change, or when placing or recording YARA Forge failed. The removal follows that commit; a later tool's failure under `--all` does not undo it. A directory that cannot be removed is left with a warning and goes at a later replacement.
7. **One writer per `yara_forge/`.** `setup-tools` does not lock it. Runs that change it must not overlap, and it serves one `tools.yaml`, because the removal looks only at that file's record.

## Alternatives Considered

- **Keep the pin and let `pin` run unattended.** The lock would keep a record in git of what was installed. Rejected by the user: the step exists only to be reviewed, and the review is what they want to drop. A result already names the release and the SHA-256 of the compiled rules.
- **Let `install` and `update` keep the pin and only `update-rules` follow the latest.** Two sources of truth for one directory: a later `update` would move the rules back to the locked release.
- **Download without a digest check when GitHub publishes none.** TLS alone would cover the transfer. Rejected: the rules decide what a scan reports, and a release without a digest is expected to be rare enough to stop at.
- **Keep every release, as other tools do.** Rejected by the user: a release is about 60 MB and a new one appears daily.
- **Keep the two newest tags by name.** Rejected: the release in use before the update is the one to go back to, and accepted jobs hold its path. Its age does not matter.
- **Lock `yara_forge/` while changing and pruning it.** It would serialize overlapping runs. Rejected: no `setup-tools` target is safe against overlapping runs today, and a lock alone would still not tell which releases other `tools.yaml` files name.
- **Remove leftovers on a run that fetches nothing.** It would clear a directory that could not be removed sooner. Rejected: such a run does not know which directory was in use before the current one.
- **Compile the unchanged rules again with the current `yr` on a run that fetches nothing.** It would report a new `yr` that cannot read them. Not done: such a run changes nothing, and the first scan reports the same error.

## Consequences

- The rules on a server are as new as its last `setup-tools` run. Two hosts set up on different days can hold different rules; each result names its release.
- Reinstalling an earlier state of this repository no longer reinstalls the rules of that time. Only the one release before the current one remains on disk.
- `install` and `update` of `yara_forge` call GitHub's API, so the unauthenticated limit of 60 requests per hour applies to them.
- The expected digest and the file come from the same publisher over separate requests. The check finds a damaged or swapped download, not a bad release.
- `update` of `yr` alone no longer proves that an already installed, still latest rule release compiles with it.
- A job accepted against a release that two later replacements removed ends with `E_ADHOC_TOOL_UNAVAILABLE` if it had not yet looked for the rule files.
- A `tools.yaml` that shares a `yara_forge/` with another can be left naming a removed release.

## Revisit When

- A release of YARA Forge breaks scans often enough that a way to hold a release back is needed.
- Upstream changes its tag format or stops publishing asset digests.

## References

- [ADR-0045](0045-pin-setup-tools-artifacts-by-version-and-sha256.md)
- [ADR-0111](0111-read-a-dedicated-github-token-for-pin.md)
- [ADR-0132](0132-add-setup-tools-update-rules.md)
- [ADR-0170](0170-select-server-side-yara-rule-sets-by-name-and-scan-a-directory.md)
- `docs/design/11-entrypoints.md`「YARA Forgeの導入」
