# ADR-0281: Require Hayabusa 4.6 and Keep Its SACL Rules Enabled

- Status: Accepted
- Date: 2026-12-26
- Scope: `docs/design/08-runner-contract.md`「Hayabusaの起動（HayabusaRunner）」, `docs/design/11-entrypoints.md` 11.1, `atoami/runners/evtx/hayabusa.py`

## Context

Hayabusa 4.6.0 leaves the Sigma rules that need file or registry auditing (SACLs) off unless `-L` (`--enable-sacl-rules`) is given ([Hayabusa pull request 2004](https://github.com/Yamato-Security/hayabusa/pull/2004)). Until then `HayabusaRunner` used them, with `-w` and the command that [ADR-0037](0037-require-hayabusa-4-and-its-dfir-timeline-command.md) set for Hayabusa 4.0 or later. Without `-L`, a host that had such auditing on would lose detections and nothing would say so. Versions before 4.6.0 refuse `-L` (`unexpected argument '-L' found`).

## Decision

**`HayabusaRunner` passes `-L` and requires Hayabusa 4.6 or later.** An older version's refusal stays `E_TOOL_EXEC_FAILED`, with the same update hint as for 3.x. No branch for older versions is added. The rest of ADR-0037 stands.

## Alternatives Considered

### Keep Hayabusa's default and leave the SACL rules off

Rejected: detections disappear silently for the hosts that collect the events those rules need. On a host without the auditing the rules simply match nothing.

### Pass `-L` only to a version that has it

Rejected: it needs version detection and two command lines, and the same evidence would give different rows depending on the installed version.

## Consequences

- A host that recorded an earlier Hayabusa fails its Hayabusa tasks until `setup-tools install --tool hayabusa` is run.
- The runner version is not raised: the argument keeps the rules that were in use before.

## Revisit When

Hayabusa changes which rules are on by default, or how they are turned on.

## References

- [ADR-0037](0037-require-hayabusa-4-and-its-dfir-timeline-command.md)
- [Hayabusa 4.6.0 release notes](https://github.com/Yamato-Security/hayabusa/releases/tag/v4.6.0)
- [Hayabusa `dfir-timeline` options](https://github.com/Yamato-Security/hayabusa/blob/main/website/docs/commands/dfir-timeline.ja.md)
