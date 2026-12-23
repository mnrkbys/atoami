# ADR-0007: Normalize IP Address Values in Runners

- Status: Accepted
- Date: 2026-08-25
- Scope: `docs/design/10-normalized-schema.md`「IPアドレス値の正規化」「network_connections」「値の正規化」

## Context

Chapter 10 carried exactly one rule about IP address spelling: IPv4-mapped IPv6 (`::ffff:<IPv4>`) is unwrapped to its IPv4 part. That rule sat under 「正規化ディメンション（subject_user / target_user / src_ip / target_server）」, so it governed `event_timeline.src_ip` and nothing else. `network_connections` had no rule at all and stored whatever Volatility printed.

That asymmetry is invisible until two tables are compared. `event_timeline.src_ip` would hold `10.1.1.50` where `network_connections.remote_addr` held `::ffff:10.1.1.50` — the same host, two strings, no equality. Volatility renders 16-byte addresses through `socket.inet_ntop(AF_INET6, ...)`, and a Windows dual-stack socket holds an IPv4 peer in mapped form, so the second spelling is reachable through the code path even though the reference image does not exercise it.

Measuring the reference image (`cases/IR-SAMPLE-20260629`, netscan, 111 rows) turned up something more concrete than the mapped-address question:

- `ForeignAddr` is `*` on 58 rows (all UDP), `0.0.0.0` on 19 (all `TCPv4` `LISTENING`), `::` on 11 (all `TCPv6` `LISTENING`), and absent on 2. Only 21 rows name a peer. All 90 placeholder rows carry `ForeignPort` `0`.
- `LocalAddr` is `0.0.0.0` on 44 rows and `::` on 26 — the same two strings as above, meaning the opposite thing: a listener bound to every interface.
- `::1` and `127.0.0.1` appear on 5 rows each.
- `::ffff:` appears on none.

The `*` case was also a mismatch between the chapter and the code: the table declared `remote_addr` as `null許容（観測不能）` while `plain_text()` folded only the empty string and `N/A`, so the placeholder reached the database as a one-character string.

The question is therefore not only which spelling to keep, but where the folding belongs — in the Runner at write time, or in the MCP layer at read time.

## Decision

**Runners normalize; the read side does not absorb spelling.** The rule moves out of the EventLog subsection into 「共通規約（DB設計・運用）」 as 「IPアドレス値の正規化」 and binds every IP-valued column: `event_timeline.src_ip` and `network_connections.local_addr` / `remote_addr`. `event_timeline` already behaved this way, so the change is that `network_connections` now follows the same rule and that the rule has one home.

The deciding fact is that `group_by` cannot be absorbed at read time. `summarize_records`'s `where` is an equality filter, so a query layer can expand one value into both spellings and match either. `GROUP BY` has no such move: SQLite groups on the stored value, so two spellings of one address produce two groups no matter what the caller passes. Spelling can only be unified where the value is written.

**Loopback is not unified.** `::1` and `127.0.0.1` are different addresses in different families, not two spellings of one address, and a local logon is itself an investigative fact. Both are stored verbatim.

**A placeholder that means "no peer" becomes null, and one that means "any interface" does not.** On `remote_addr`, `*`, `0.0.0.0`, and `::` all say the row has no peer, so they are folded to null along with the `0` in `remote_port` on those rows; `remote_addr IS NOT NULL` then selects the rows that name a host. On `local_addr` the same two strings say the socket listens on every interface, which is an observation worth keeping, so they are stored as they came. The same string means different things in different columns, and the column decides.

**The raw values go to `details`.** `event_timeline` already keeps the source `EventData`, but `network_connections.details` held only `Proto`, so folding an address would have erased the original spelling from the database entirely. `LocalAddr` and `ForeignAddr` are now recorded there as printed, following the precedent that `Proto` is kept raw even though `proto` and `address_family` are derived from it.

## Alternatives Considered

### A. Absorb the spelling in the MCP layer

Rejected, and this was the initially chosen option. Equality filters can be expanded into both spellings cheaply, and keeping raw values matches 10.1's principle that Memory-系 stores observations and defers interpretation to the query side. It fails on aggregation: `GROUP BY` groups on stored values, so `10.1.1.50` and `::ffff:10.1.1.50` would remain separate groups and the split would be invisible in the result. Making the group key an expression instead would defeat the `summarizable_fields` allowlist, whose stated reason is to avoid unindexed scans (`docs/mcp/07-tool-catalog.md`), and would return group keys that no longer match any stored value, breaking the aggregate-then-drill-down path. The rule would also have to be repeated in every query path, and any path reaching SQLite directly would bypass it.

### B. Add a STORED generated column and group by that

Rejected for now, and kept as the escape hatch. A `TEXT GENERATED ALWAYS AS (...) STORED` column holding the normalized address was verified to work on the bundled SQLite 3.50.4: the two spellings collapse into one group, an index on the column is used (`SCAN ... USING INDEX`), and the raw column is untouched. It solves aggregation without putting normalization in Runner code. It was not taken because it adds a column that surfaces in `fields[]`, because changing the expression requires rebuilding the table (`ALTER TABLE` refuses to add a STORED column), and because there is nothing to repair: the spelling it would reconcile does not occur in the reference data.

### C. Fold the wildcards in `local_addr` as well

Rejected. It would make the two address columns symmetric and let one helper serve both, but `0.0.0.0` on a listener is a positive observation — the socket accepts from anywhere — and nulling it would discard that. Asymmetry between the columns reflects asymmetry in what the values mean.

### D. Treat `::1` and `127.0.0.1` as one value

Rejected. They are distinct addresses, and folding them would misreport which stack a local connection used while gaining nothing: neither spelling is ambiguous.

## Consequences

### Positive

- `event_timeline.src_ip` and `network_connections.remote_addr` can be compared and joined directly, which is what correlating an authentication event with a connection resident in memory requires.
- `group_by` on either column yields one group per address, and the aggregate's keys are the stored values, so drilling down with `where` needs no translation.
- `remote_addr IS NOT NULL` expresses "this row names a peer", which on the reference image narrows 111 rows to 21.
- The rule has one home and one wording; adding an IP-valued column to another capability means citing it rather than restating it.
- The chapter and the implementation agree about `remote_addr` being nullable, which they did not before.

### Negative

- Existing `cases/*/normalized.sqlite` hold unnormalized values, so `network_connections` has to be re-analyzed to pick up the change.
- `remote_addr IS NULL` now covers both "no peer" and "not observed" — the reference image has 2 rows of the latter — and the two are no longer distinguishable without reading `details`.
- `details` carries two more fields on every row of the capability.
- Changing the rule later means re-analysis rather than a query-layer edit.
- The unwrap is unexercised by the reference data, so its first real exposure will be on an image nobody has measured yet.

## Revisit When

Normalization rules change often enough that re-analysis becomes the dominant cost, or a query path needs the raw spelling as a grouping axis. Alternative B covers both without moving normalization back out of the write path.

## References

- `docs/design/10-normalized-schema.md`「IPアドレス値の正規化」「network_connections」「値の正規化」「正規化ディメンション（subject_user / target_user / src_ip / target_server）」
- `docs/mcp/07-tool-catalog.md`「`summarize_records`」
- `artifact_processor/runners/evtx/dimensions.py`
- `artifact_processor/runners/memory/network_connections.py`
