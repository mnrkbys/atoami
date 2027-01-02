# Development guide

We do not accept issues or pull requests during the alpha. Report vulnerabilities
privately as described in the [security policy](SECURITY.md).

Use Python 3.13 and [uv](https://docs.astral.sh/uv/). From the repository root, run
`uv sync`. See the [installation instructions](README.md#getting-started) for external tools.

## Check a change

Start with the affected tests. For example, after editing the triage skill:

```sh
uv run pytest -x -q tests/test_forensic_skill.py
```

Run the following checks before integration:

```sh
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -x -q -n logical --dist worksteal
```

On machines with limited resources, replace `logical` with a smaller worker count.

CI runs the same checks, plus a scan for strings that must not be published
(`python scripts/check_public_strings.py`; a made-up example goes into
`scripts/public_strings_allowlist.txt`; patterns that name an organization or a person stay out of the repository, in a private file given with `--private` or `PUBLIC_STRINGS_PRIVATE`) and gitleaks. To run them before each commit, install
[pre-commit](https://pre-commit.com/) (`uv tool install pre-commit`) and run `pre-commit install`.
CI has none of the external analysis tools, so a test that needs one skips itself.
After a merge to `main`, a separate workflow runs the tests on Windows as well.
Use a private temporary directory per test and avoid fixed ports and shared mutable state.
Keep real case data and credentials out of fixtures.

## Keep code and documentation in sync

- Update the relevant [design chapter](docs/index.md) when changing behavior.
  Write design text in Japanese and code comments and commit messages in English.
- Keep timestamps in UTC. Runners write analysis results. The scheduler owns task
  status and metadata. Preserve this division when adding a runner.
- Check MCP changes against the [tool catalog](docs/mcp/07-tool-catalog.md).
- When changing dependencies, edit `pyproject.toml`, run `uv lock` and commit `uv.lock`.
- When changing the CyberChef version (`config/cyberchef/package.json` and its lock), regenerate
  `atoami/runners/files/cyberchef_operations.json`, check that no added operation reaches the network,
  and update the version in `THIRD_PARTY_NOTICES.md`. When the set of operation names changes,
  a test fails until you record the new digest in `tests/test_cyberchef_operations.py`. It does not
  fail for a release with the same names, so do the review on every upgrade.
- The capability, runner, extraction and ad-hoc tables of
  [docs/supported-artifacts.md](docs/supported-artifacts.md) are generated. After changing what they come from
  (`config/config.yaml`, `config/extract_profiles/`, the ad-hoc tool catalog), run
  `uv run python scripts/supported_artifacts/generate.py`; a test fails when they are stale.
- Add a line to the `Unreleased` section of [CHANGELOG.md](CHANGELOG.md) for each change a user can notice.
  A release is tagged `vYYYY.M.N` (with `aN`, `bN` or `rcN` for a pre-release), and its section becomes the release notes.
- For the triage skill, edit the [source documents](docs/forensic-triage.md),
  regenerate the skill and commit the generated output alongside the source.

```sh
uv run python scripts/forensic_triage/generate.py
uv run python scripts/forensic_triage/generate.py --check
```
