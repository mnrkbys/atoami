# ADR-0126: Extract Search Terms from Visited URLs into a Separate Capability

- Status: Accepted
- Date: 2026-11-01
- Scope: `docs/design/10-normalized-schema.md` 10.11「URLから取り出した検索語」, `docs/design/05`・`08`・`12`・`14`, `docs/mcp/02-query-contract.md`

## Context

Runners store URLs as they are and do not interpret them (10.11「列の変換規則」). Chapter 12 left open whether, and where, search terms should be extracted from search engine URLs. Hindsight does this in plugins and writes a sentence into an `interpretation` column.

Chromium already records search terms in `History`'s `keyword_search_terms` (stored as `chromium_search_terms`). `TemplateURLService::UpdateKeywordSearchTermsForURL` writes it for every visited URL that matches a search engine registered in the profile's `Web Data` `keywords`, typed in the omnibox or not. It has limits:

- It keeps one row per URL without a time.
- It skips sites not registered as search engines (YouTube, shops, ...) and AI mode URLs.
- Firefox has no equivalent at all.

The samples' search visits were mostly Google.

The user chose a separate capability, and to proceed knowing that its main gain is Firefox, unregistered sites and per-visit times.

## Decision

- **Two capabilities, `chromium_url_search_terms` and `firefox_url_search_terms`**. Catalog names must start with the engine, so there is one per engine. Each reads the same tables and joins as `chromium_visits` and `firefox_visits` (a new format, `url_search`), and keeps only the visits whose URL matches a rule.
  - A row keeps the visit's ID, URL, title, time (its time axis, pattern A) and transition or visit type, and adds `engine`, `search_parameter` and `search_term`.
  - `row_id` is the visit's `rowid`, so a row joins back to its visit.
- **The rules are a hand-written file in the runner package** (`search_engines.yaml`): name, exact host names (no wildcard; Google's from its published `supported_domains` list, Yandex and Amazon by hand), paths and parameter names. A change of rules raises `rules_version`. The design lists the initial twelve: Google, Bing, Yahoo, DuckDuckGo, Baidu, Yandex, Ecosia, Naver, Brave, Startpage, YouTube and Amazon.
- **Decoding follows `application/x-www-form-urlencoded`** (`+` is a space, `%XX` bytes, UTF-8). An undecodable value keeps the row with a null term and the raw value in `details.undecodable_columns`. Empty values and URLs without the parameter make no row.
- **The interpretation is explicit:** the capability name and the design say the terms are derived, and `engine` names the rule that matched.
- **Tags:** `user_activity` and `web_activity`.

## Alternatives Considered

- **Add the term to the MCP response for visit rows.** That would put parsing into the MCP server, against the rule that MCP returns stored values. The rules would also live outside the versioned analysis.
- **Add columns to `chromium_visits` and `firefox_visits`.** That would mix an interpretation into rows that otherwise hold the file's values as they are, and would change every visit row whenever the rules change.
- **A trailing-label wildcard (`google.*`).** It would also match unrelated domains that merely begin with the brand (`www.google.com.example.test`), and put another site's parameter on the timeline as a search.
- **Reuse the profile's `keywords` table as the rules.** Firefox has none. It would also make the result depend on each profile's registered engines, which is the gap this capability fills.
- **Read the SNSS, sync and cache URLs too.** Visits are the record of pages opened. The other sources repeat them with weaker timing, and they can be added later if a case needs it.
- **Firefox only.** Unregistered sites and per-visit times are also missing for Chromium. The user chose both engines.

## Consequences

- A search on a site outside the rules, by POST, or after `#` yields nothing (chapter 12).
- Every rule change re-runs the two capabilities through `rules_version` (ADR-0060).

## Revisit When

- A case needs a search site the rules do not list, or the terms in non-visit URLs.
- A listed engine changes its URL shape.

## References

- ADR-0093 (in-house browser SQLite), ADR-0060 (rules version)
- Chromium `components/search_engines/template_url_service.cc` (`UpdateKeywordSearchTermsForURL`)
