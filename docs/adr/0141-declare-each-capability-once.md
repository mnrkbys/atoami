# ADR-0141: Declare Each Capability Once, and Derive the Schema and Query Profile Tables from the Declarations

- Status: Accepted
- Date: 2026-11-04
- Scope: `docs/design/08-runner-contract.md`「Capability追加時の読み取り側実装ポイント」, `docs/design/10-normalized-schema.md`「パターンA」「Capabilityの宣言の出所」, `docs/design/02-architecture.md`, `docs/design/14-quality-and-ops.md` 14.8, `docs/mcp/08-capability-query-profile.md`, `artifact_processor/runners/schema.py`, `artifact_processor/mcp/query_profile.py`, the catalog loaders

## Context

This is the sixth and last stage of the redesign of the early runners' columns (ADR-0133 to ADR-0140). The user deferred it until stages 1 to 5 were done, and then chose option 2 of three: gather each capability's declaration in one Python place, rather than doing nothing or moving the early capabilities to YAML catalogs.

Nineteen capabilities are declared by hand (fifteen pattern A, four pattern B); 164 come from catalogs (memory, SRUM, browser, UAL, Amcache). A hand-declared capability is spelled out in up to thirteen tables across two modules: `CAPABILITY_COLUMNS`, `CAPABILITY_UNIQUE_COLUMNS`, `JSON_COLUMNS`, `TIMESTAMP_TEXT_COLUMNS`, `BOOLEAN_COLUMNS`, `HEX_COLUMNS`, `TIME_INDEX_COLUMNS` or `CHILD_TABLE_SPECS` in `schema.py`, and `CAPABILITY_TIME_FIELDS`, `CAPABILITY_TIME_ALTERNATIVES`, `CAPABILITY_DEFAULT_FIELDS`, `CAPABILITY_SUMMARIZABLE_FIELDS` and `NON_EVIDENCE_DERIVED_CAPABILITIES` in `query_profile.py`. During stages 1 to 5 every added column meant editing several of them, and one omission reached code review (`pin_status` missing from `BOOLEAN_COLUMNS`, stage 1). Chapter 8 documented that an omission from `CAPABILITY_UNIQUE_COLUMNS` fails silently: no unique index, no duplicate detection.

The catalogs already keep one declaration per capability. The early capabilities cannot be fully catalog-driven, because their runners convert tool output with code (path resolution, `$SI`/`$FN` comparison, plugin-line pairing, hexadecimal and process-ID parsing), so a YAML catalog would not shrink the runners.

## Decision

1. Each capability has one declaration, `CapabilitySpec`, holding its physical schema (pattern A: columns, unique key, JSON columns; pattern B: its `ChildTableSpec`), the value-type notes (timestamp text, boolean, hex columns), its time axis (`time_field`, `time_alternative`; the time index follows from it), and its MCP read declarations (`default_fields`, `summarizable_fields`, `evidence_derived`).
2. Hand-declared capabilities are written as `CapabilitySpec` values in Python. The catalog loaders produce `CapabilitySpec` values too, so both kinds form one set.
3. The thirteen tables become read-only views computed from the set. Code that reads them does not change.
4. A declaration validates itself when it is built: a pattern-A declaration must have a unique key, and its unique key, JSON columns, value-type notes, time field, default fields and summarizable fields must be among its own columns (for pattern B, the parent's and the child's). An inconsistent declaration fails at import.
5. `SOURCE_COVERAGE` and `SOURCE_SUMMARIZABLE_FIELDS` stay in `query_profile.py`, keyed by capability and runner: they belong to a runner, not to a capability.
6. Nothing a runner writes or MCP returns changes. No `runner_version` changes.

## Alternatives Considered

- **Do nothing.** Keep the tables and rely on the consistency tests and review. The tables keep drifting apart on each change, and the silent unique-key omission remains possible.
- **YAML catalogs for the early capabilities**, with each tool field mapped to its column and a warning for undeclared tool fields. The conversion logic would stay in code, so the catalog would add an indirection without removing much; the undeclared-field check can be done when an EZ Tools release is adopted.
- **Keep the tables and only add a cross-check.** It finds an omission later than a single declaration prevents it.

## Consequences

- Adding or changing a capability edits one declaration instead of several tables.
- A missing unique key or a field list naming an unknown column fails at import instead of at query time or never.
- The chapter 8 table of how each omission shows up is no longer needed.
- `schema.py` gets shorter in its table section and gains the declaration type; module layout is an implementation choice.

## Revisit When

- Several early runners need tool-field checks that a catalog would give for free.

## References

- ADR-0008: Declare Pattern-B Parent Columns as Data ([0008](0008-declare-pattern-b-parent-columns-as-data.md))
- ADR-0134: Identify Prefetch, LNK and Jump List Rows by Their Place in the Artifact ([0134](0134-identify-prefetch-lnk-and-jumplist-rows-by-their-place.md))
