# Read Remote Access Tool Logs With Juntei

- Status: Accepted
- Date: 2026-12-31
- Scope: new artifact type and capability

## Context

Remote access tools are used for hands-on access and file transfer, and write logs of their own that AtoAmi neither extracts nor reads. Juntei 1.5.1 `parse-file remote-access` reads AnyDesk, TeamViewer, Splashtop, RustDesk, Atera and ScreenConnect files.

## Decision

- Add `remote_access_dir` and one capability, `remote_access_logs`, for all six tools, with Juntei's values and no verdict.
- One parent row per event with child rows for `time` and `end_time` only when they are UTC; local times and times without a year stay as written.
- Do not pair session start and end.
- Never pass `--all-lines`, so that only the listed events and, from `user.config`, two settings are stored.
- Collect the logs and `user.config` with their paths, not the tools' other configuration files.

## Alternatives Considered

- A capability per tool: the same columns six times, and one question ("who connected") split in six.
- Converting local times with the host time zone: the log does not say which zone it used.
- Storing every line: idle chatter, and every setting of `user.config`, secrets included.
- Own parsers: Juntei already reads the formats.

## Consequences

- Real samples exist for AnyDesk and TeamViewer only; Splashtop is an excerpt and the other three are self-made, so their rows are less certain.
- Events whose wording Juntei does not know are not rows; the files remain searchable.
- Only the default locations listed in 10.22 are collected; a portable copy elsewhere needs `extract --path`.
- ScreenConnect sessions are in the Application event log, not here.
- Commands in Atera and AnyDesk rows can carry secrets.

## Revisit When

- Real logs of the other tools are available, or Juntei reads ScreenConnect's server database.

## References

- `docs/design/10-normalized-schema.md` 10.22
