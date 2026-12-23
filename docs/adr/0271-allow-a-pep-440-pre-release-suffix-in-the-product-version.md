# ADR-0271: Allow a PEP 440 Pre-Release Suffix in the Product Version

- Status: Accepted
- Date: 2026-12-21
- Scope: `docs/design/05-configuration.md`「バージョン番号表」, `docs/design/11-entrypoints.md`, `docs/design/14-quality-and-ops.md` 14.6, `artifact_processor/version.py`, `VERSION`

## Context

The product version was CalVer `YYYY.MM.MICRO` and nothing else; `validate_version_format` rejected any suffix, and `artifact_processor` validates the version at import, so a `VERSION` such as `2026.12.0a1` would have broken every command. The first public release is an alpha (decided 2026-12-17): the version is `2026.12.0a1`, the Git tag `v2026.12.0a1`, the next alpha `a2` and the beta `2026.12.0b1`.

The version is only displayed (`version`, the MCP server version) and recorded as a string (`updates.server_version`, `tool_version` of ad-hoc and file jobs). Nothing parses or orders it, and `case.yaml` does not carry it. The package metadata, built from `VERSION` through setuptools, is normalized to the PEP 440 canonical form, so a version that is already canonical is the same string in `VERSION`, and in `importlib.metadata`.

## Decision

1. **`YYYY.MM.MICRO` takes one optional pre-release suffix: `aN`, `bN` or `rcN`**, with `N` at least 1 and no zero padding. The pattern stays a single regular expression in `version.py`.
2. **The value is written in the PEP 440 canonical form** in `VERSION` and everywhere else (`2026.12.0a1`, lower case, no separator). `VERSION` has no `v`; only the Git tag does.
3. **Nothing else is added**: no `.devN`, `.postN`, local version (`+…`) or hyphenated spelling (`-alpha.1`, `-a1`). The existing rule against `.postN` stays.
4. **Numbering**: the alpha, beta and release candidate of a release share its `YYYY.MM.MICRO` and count `N` from 1 (`2026.12.0a1`, `2026.12.0a2`, `2026.12.0b1`, `2026.12.0`).

## Alternatives Considered

### A. SemVer-style spellings (`2026.12.0-alpha.1`)

Rejected. setuptools and `pip` rewrite it to `2026.12.0a1`, so the metadata would differ from `VERSION`, which is what the version command and the records show, and the stated form would no longer be the one in every place.

### B. A `.devN` or date-based suffix for every build

Rejected. Nothing needs an ordering finer than the planned alpha, beta and release candidate, and a free-form suffix makes the format a second thing to validate.

### C. Keep the format and publish the alpha as `2026.12.0`

Rejected. A public alpha would take the number of the first stable release of the month, and the next fix would have to be `2026.12.1`.

### D. Validate with `packaging.version.Version`

Rejected. It accepts `.post`, `.dev`, local and spellings such as `2026.12.0alpha1`, which the format deliberately excludes, and it does not enforce the `YYYY.MM` shape; the regular expression stays.

## Consequences

- The version tests cover accepted and rejected suffixes, and that `VERSION` is canonical under `packaging.version.Version`.
- The release procedure (14.6) names the tag form `vYYYY.MM.MICRO[aN|bN|rcN]`.

## Revisit When

- A tool needs to order or compare the product version, or a post-release (`.postN`) is wanted.

## References

- PEP 440 (version identifiers and normalization)
