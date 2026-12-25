# ADR-0278: Support Python 3.13 Only

- Status: Accepted
- Date: 2026-12-25
- Scope: `pyproject.toml` `requires-python`, `docs/design/05-configuration.md`「`volatility3-requirements.txt`」「`speakeasy-requirements.txt`」, `docs/design/11-entrypoints.md`「`setup-tools pin`」, `docs/design/14-quality-and-ops.md` STL-037

## Context

The project supported Python 3.12 and 3.13. The SQLite that the older official Windows builds of 3.12 come with (3.43.1, with 3.12.2) cuts a string read out of JSON at a NUL, which made a query with `in` or `not_in` on such a value return other rows. The official builds of 3.13.0 and later come with an SQLite that keeps it. Supporting two minor versions also costs code and checks for the differences between them.

## Decision

**Support Python 3.13 only** (`>=3.13,<3.14`). 3.14 is added once `dissect.target` supports it.

The query keeps handling a NUL itself: the SQLite of an interpreter is not fixed by its Python version.

## Alternatives Considered

### Keep 3.12 and require a minimum SQLite version

Rejected. It keeps the two versions to maintain and refuses interpreters by a property their user does not choose.

## Consequences

- An installation on 3.12 has to move to 3.13; `uv sync` makes the environment again.
- `setup-tools pin` checks three environments instead of six. The requirements files do not change.

## Revisit When

`dissect.target` supports 3.14.

## References

- [ADR-0150](0150-store-recmd-plugin-values-as-written.md)
