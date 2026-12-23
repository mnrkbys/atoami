# ADR-0172: Keep Operator YARA Rules in `config/yara-rules/`, Named in `mcp.yaml`, and Ship One Sample Rule Set

- Status: Accepted
- Date: 2026-11-16
- Scope: `docs/design/05-configuration.md`「YARAの規則の置き場所」, `docs/design/02-architecture.md`, `docs/mcp/06-evidence-access.md`「規則の集まり」, `docs/design/14-quality-and-ops.md` 14.56

## Context

ADR-0170 lets an operator name rule sets in `mcp.adhoc.yara.rule_sets` of `config/mcp.yaml`, each pointing at a rule file or a directory anywhere on the server. It gave no place to keep them and shipped no example, so the setting started empty and a reader had nothing to copy.

`config/mcp.yaml` is tracked by git. An organization's own rules should not end up in the repository, which is public.

## Decision

1. **Operator rules are kept in `config/yara-rules/` by convention**, and a rule set's path can be written relative to `config/` (`yara-rules/<file>`). Rules elsewhere stay possible with an absolute path.
2. **`config/yara-rules/` is ignored by git, except `config/yara-rules/sample.yar`.**
3. **Rule sets are still named in `config/mcp.yaml`.** The default configuration names the sample as `sample`.
4. **The sample is a small rule set an investigation can use as it is**: a PE that starts after the first byte, a UPX-packed PE, a Base64-encoded PE header, and a PowerShell command line with an encoded command. Each rule states what it found, not a verdict, and carries `description`, `hint` and `reference` in its metadata.

## Alternatives Considered

- **Turn every file and directory placed in `config/yara-rules/` into a rule set automatically**, named after it, with a setting only for the directory. No edit of a tracked file and no restart to add rules. Rejected by the user: names stay declared in one place, and the implementation of ADR-0170 stays as it is. Adding a name means editing `config/mcp.yaml` and restarting the server.
- **Both a scanned directory and the `rule_sets` mapping.** Rejected: two sources of names need a rule for a name present in both.
- **A sample that only shows the syntax** (a rule matching a harmless string). Rejected by the user: the default configuration would offer a name that is useless in an investigation.
- **No sample.** Rejected: an empty setting is the hardest one to start from, and the metadata convention the rows return would have no example.

## Consequences

- An operator who adds a rule set changes `config/mcp.yaml` locally; the rule files themselves stay out of git.
- `rule_set: "sample"` works out of the box, and `list_adhoc_tools` lists it.
- The sample's rules are maintained with the code; they are checked by compiling them with the pinned `yr` and by files they must and must not match.

## Revisit When

- Operators routinely keep many rule sets and editing `config/mcp.yaml` for each becomes a burden.
- A sample rule turns out to match common benign files.

## References

- [ADR-0170](0170-select-server-side-yara-rule-sets-by-name-and-scan-a-directory.md)
- [ADR-0171](0171-list-the-ad-hoc-tools-a-server-can-run.md)
- `docs/design/05-configuration.md`, `docs/mcp/06-evidence-access.md`
