# ADR-0293: Read More Persistence Locations With a RECmd Batch

- Status: Accepted
- Date: 2026-12-29
- Scope: `docs/design/05-configuration.md`「persistence.reb（同梱）」「RECmd標準マップセット」, `config/recmd_batches/persistence.reb`

## Context

`registry_entries` held no row for many places a program can register itself to be started or loaded: LSA packages, print monitors and processors, time providers, Active Setup, Netsh helpers, `BootExecute`, AppInit and AppCert DLLs, service failure commands, COM hijacking, shell extensions, Group Policy extensions, AMSI providers and others. A comparison with another tool's persistence checks on the two IR04 hosts found no row for 38 of its 49 kinds of finding.

## Decision

**A second repository-owned batch, `persistence.reb`, lists these locations**, written from the public registry locations; no code, descriptions or allow lists of other tools are copied. It repeats nothing `DFIRBatch.reb` lists. Its category is `Persistence` (stored as `persistence`), and `Description` names the kind of location.

**Values are output as they are.** No allow list and no judgment.

**COM servers and TypeLib are read from users' `UsrClass.dat` only.** The machine-wide `InprocServer32` and `LocalServer32` values were 4,414 and 6,560 rows on the IR04 hosts; the whole batch without them is a few hundred rows.

The RECmd Runner's version goes to 6.

## Alternatives Considered

- A runner of our own that walks the hives: not needed for keys and values, which a RECmd batch expresses.
- All machine-wide COM servers: several times the rows of the rest of the batch, almost all of them Windows components.

## Consequences

Not covered: machine-wide COM servers and TypeLib, associations of other extensions, registrations made by a key with no value (RECmd writes no row for it), and comparing a user's registration with the machine's. Persistence outside the registry is not part of this change.
