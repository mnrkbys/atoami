# Read Notifications That the Write-Ahead Log Removes

- Status: Accepted
- Date: 2026-12-31
- Scope: new capability over `windows_notification_dir`; narrows the deleted-row point of ADR-0304

## Context

`windows_notifications` reads the state with the `-wal` applied (ADR-0304). A notification that the log removes is not reported, although the main database file still holds it until a checkpoint. In the one public image that has such a log, 6 notifications are only in the main file. Other SQLite artifacts were measured too; only notifications showed a clear gain from reading the main file alone, and no row was found that existed only between two commits of the log.

## Decision

- Add the capability `windows_notifications_removed`: the `Notification` rows of the main database file that are not in the database with its `-wal` applied. Same input, extraction and columns as `windows_notifications`.
- A separate capability, so that the rows, counts and timeline of `windows_notifications` stay the current state.
- Read the working copy of the main file alone with `mode=ro&immutable=1`. No log frame is parsed. The result is the difference between what the collected main file shows and what it shows with the log applied; a checkpoint copies pages one by one and can stop halfway, so the main file alone is not necessarily any committed past state, and this is not a history of removals.
- A row is the same notification when `Order`, `HandlerId` and `Id` are equal. An older content of a notification that is still there is not reported.
- Report no removal time and no cause. Expiry, the user, the application and the system cannot be told apart.
- Without a `-wal`, report nothing. A rollback `-journal` is not used: what it would undo was never committed.

## Alternatives Considered

- A flag column in `windows_notifications`: every count, list and time range would need to filter it out.
- Parsing the log frame by frame: finds states between commits, which held no removed notification in the samples.
- A generic mechanism for every SQLite artifact: the other artifacts measured do not justify it.
- Recovering rows from free pages or from frames left after the valid end of the log: a different kind of result with its own error rate.

## Consequences

- A checkpoint removes these rows from the main file, so an empty result does not mean that no notification was removed.
- Removed notifications can hold one-time codes and other personal text. No real payload goes into the repository or its tests.
- Existing cases get the rows by parsing again; no new extraction is needed.

## Revisit When

- A case needs removed rows of another SQLite artifact, or the older content of a rewritten row.

## References

- `docs/design/10-normalized-schema.md` 10.20
- [ADR-0304](0304-read-windows-notification-databases-with-an-own-parser.md)
