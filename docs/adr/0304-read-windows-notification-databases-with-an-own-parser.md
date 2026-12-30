# Read Windows Notification Databases With an Own Parser

- Status: Accepted
- Date: 2026-12-31
- Scope: new artifact type and capability, Windows extraction profile

## Context

Windows keeps delivered toast, tile and badge notifications in each user's `wpndatabase.db`, a SQLite database. Security products and applications report there what they told the user, such as protection being turned off. Nothing in the project reads it. Juntei has no parser for it. The other readers looked at are a Plaso SQLite plugin, a Velociraptor artifact and the scripts in `labcif/YPA`; the first two belong to their own platforms and the third needs `lxml` and ships a binary tool for deleted rows.

## Decision

- Add the artifact type `windows_notification_dir` and the capability `windows_notifications`: one row per `Notification` row, joined with its handler.
- Read the database in process with `sqlite3`, from a working copy with its `-wal` and `-journal` (both extracted beside it), as the browser runners do.
- Keep the payload as stored and add the strings of its `text` elements. Parse the XML with `expat`, refuse any `DOCTYPE`, and do not parse payloads over 1 MiB or with a `text` element inside another.
- Judge nothing about the content.

## Alternatives Considered

- Reusing Plaso: a large dependency for one small database, with its own event model.
- Keeping only the XML: a reader and the search tools would have to deal with markup to read a sentence.
- Recovering deleted rows from free pages: a different kind of result, with its own error rate. Not attempted.

## Consequences

- Existing cases need the disk image extracted again.
- Notification text can hold personal information. No real payload goes into the repository or its tests.
- Checked against public Windows 10 and 11 samples without a `-wal` file and a public Windows 10 exercise image, where one user's `-wal` changes 8 rows into 14 and removes 6 of the 8. Badge notifications are not checked against real data.

## Revisit When

- A case needs removed notifications, push channels or the image cache.
- A maintained library that reads the database alone appears.

## References

- `docs/design/10-normalized-schema.md` 10.20
- Plaso `plaso/parsers/sqlite_plugins/windows_push_notification.py`
