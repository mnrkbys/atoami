# ADR-0179: Name the Fourth and Fifth `iedownload` Strings by the Shape of the Fourth, Not by the Container

- Status: Accepted
- Date: 2026-11-18
- Scope: `docs/design/10-normalized-schema.md` 10.11「WebCacheのエントリ」と既定の射影の表, `docs/design/14-quality-and-ops.md` BRW-078, `artifact_processor/runners/browser/webcache.py`

## Context

ADR-0160 decoded an `iedownload` row's `ResponseHeaders` as far as the samples agreed. The last three strings are the saved path, the source URL and the temporary file in every sample. The two before them differed by browser in plaso's test data: IE 11 had the MIME type fourth from the end and the referrer fifth; the legacy Edge file had the referrer fourth and the publisher fifth. ADR-0160 chose the layout by the container's `Directory` (legacy Edge's package path or not) and refused to guess it from the values.

The legacy Edge download in a public case (DFIR Madness Case 001, a Windows 10 19041 desktop, September 2020) has IE's layout: `http://194.61.24.102/` fifth, `application/x-msdos-program` fourth. Read by the container rule, `download_referrer` held the MIME type and `download_publisher` held the referrer. Legacy Edge changed the layout between versions, and nothing found so far in the value or the container says which version wrote it.

The default projection of `ie_webcache_entries` also leaves out `download_url`. In GUIDE-006 an agent looked for the download in `url` (which is `iedownload:{GUID}` for these rows), found nothing, and searched the raw database file for the source URL that `download_url` already held.

## Decision

1. Name the fourth and fifth strings by the shape of the fourth, for every `iedownload` container:
   - the fourth is a MIME type (`type/subtype`, each a token of letters, digits and `!#$&^_.+-` starting with a letter or digit, optionally followed by `;` parameters): MIME type and referrer, no publisher;
   - the fourth is a URL (`scheme://`, the scheme a letter followed by letters, digits and `+.-`): referrer and publisher, no MIME type;
   - the fourth is empty and the fifth is a URL: an IE layout with no MIME type, so the fifth is the referrer;
   - anything else: the three columns are null, and `response_headers` keeps the value.
   The values are not changed (an empty string stays empty). The last three strings, the fewer-than-five rule and `response_headers` are as before.
2. Add `download_url` to the default projection of `ie_webcache_entries`.
3. The browser runner's `runner_version` goes up, so existing results are produced again (ADR-0131).

## Alternatives Considered

- **Keep deciding by the container.** It is wrong for at least one real legacy Edge version, and nothing in the container separates the versions.
- **Name the two strings by position only** (`download_string_4`, `download_string_5`). No wrong label, but the referrer, which both layouts carry, could no longer be asked for by name.
- **Look for a version mark in the fixed head first.** The head has no public description, and two samples are not enough to tell a version mark from other data. Until more samples exist, the columns would have to be null for legacy Edge.

A MIME type and a URL do not share a shape: a MIME type has no `:`, and a URL has `://` after its scheme. A publisher name could in principle look like neither, which is the "anything else" case and gives nulls rather than a guess.

## Consequences

- On the public case, `download_mime_type` is `application/x-msdos-program` and `download_referrer` is `http://194.61.24.102/`; on plaso's legacy Edge rows the result does not change.
- This replaces ADR-0160's rule for the two strings ("never guessed from the values") with a rule on their shape. ADR-0160's other decisions stand.

## Revisit When

- A row turns up whose fourth string is a MIME type or a URL but means something else, or a sample shows a version mark in the head.

## References

- ADR-0160
- ADR-0131
