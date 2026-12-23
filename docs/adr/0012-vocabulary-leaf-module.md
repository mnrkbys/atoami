# ADR-0012: Define the Shared Vocabulary Enums in a Leaf Module

- Status: Accepted
- Date: 2026-08-27
- Scope: `docs/design/03-data-model.md`「3.2.1 語彙enumの単一定義（`vocabulary.py`）」, `docs/design/02-architecture.md`（モジュール構成）

## Context

Chapter 3.2.1 used to specify a contract it called 「実装上の二重enum契約」: the conceptual enums (`ArtifactType` in `core/case.py`, `Capability` in the chapter itself) and a second set used for Pydantic validation of `config.yaml` (`ArtifactTypeName`, `CapabilityName` in `config.py`) held the same value set and had to be updated together by hand. The chapter said as much and instructed the reader to edit both.

The measured state was worse than the chapter described. `ArtifactType` existed twice — a `StrEnum` in `core/case.py` and a `Literal[...]` in `config.py`. `HostOS` existed three times — a `StrEnum` in `core/case.py`, `HostOSName` in `config.py`, and an inline `Literal["windows", "linux"]` on `ExtractProfile.os`. `Capability` existed once, but as `CapabilityName` in `config.py`, so chapter 3.1 and chapter 3.2 pointed at two different files for what the chapter presents as one kind of thing.

Nothing detected a divergence. Updating one copy and not the other produces either a `config.yaml` that still validates against a stale value set, or a new value that the config layer rejects — both at run time, neither with a message naming the cause. The four value sets happened to agree when this was written, which is evidence about attention rather than about the design.

The duplication existed for a reason: `config.py` had no dependency on `core`, and a `Literal` was the cheapest way to keep it that way. The question this ADR settles is where a single definition should live so that removing the duplication does not create a dependency the project would rather not have.

Three modules need the vocabulary and none of them needs the case manifest:

- `config.py` — validates `capabilities.*.artifact_types` and the capability keys
- `extract/profile.py` — validates `targets[].artifact_type` and `os`
- `runners/schema.py` — keys its three normalized-schema lookups by capability

`runners/schema.py` is the constraining one. It is a declaration-only module that imports nothing from `core`, and chapter 8's runner import rule exists to keep `core/__init__` — and through it the scheduler, and through that the runners — out of the runners' own import graph.

The import graph was measured rather than assumed: importing `core.case` pulls in `artifact_processor`, `.atomic_io`, `.core`, `.core.case` and `.version`, and nothing else. `core.case` does not import `config`, so `config` importing `core.case` would not have cycled today either. The choice below is about what stays true as the code changes, not about what compiles now.

## Decision

**`ArtifactType`, `HostOS` and `Capability` are defined exactly once, in `artifact_processor/vocabulary.py`.** The module imports nothing from the package, so it is safe to import from anywhere, including `runners/schema.py`. `atomic_io.py` sits outside `core` for the same reason and set the precedent.

**No second representation of a value set may exist.** `config.yaml`, the extraction profiles and `mcp.yaml` all validate against these enums directly; `ArtifactTypeName`, `HostOSName` and the `ExtractProfile.os` literal were deleted rather than re-pointed.

**`CapabilityName` was renamed back to `Capability`** so that the name in the code matches the name chapter 3.2 uses.

**The design chapter stays authoritative.** The `python` blocks in 3.1 and 3.2 are the specification; the enums follow them. A test compares the two by name, value and order, so the pairing is enforced rather than remembered. The chapter is not generated from the code.

## Alternatives Considered

### A. Keep both enum sets and add a test that compares them

Rejected. It closes the detection gap — the drift would fail a test instead of surfacing at run time — and it is the smallest possible change. It leaves the actual cost in place: adding an artifact type still means editing two enums plus the chapter, and the test's only job is to punish forgetting one. A contract that needs a test to be survivable is worth removing rather than instrumenting.

### B. Define the enums in `core/case.py` and import them from there

Rejected, and it was the initial recommendation. It is a one-line change to `config.py` with no import churn, where the chosen option touched 41 files (100 insertions, 87 deletions), almost every one of them a single rewritten import line.

It puts `runners/schema.py` — today free of any `core` import — one edit away from depending on `core.case`, and blurs the boundary chapter 8's import rule draws. It also makes every consumer pull in over 700 lines of YAML I/O, sha256 computation and manifest canonicalization to reach an enum. And its acyclicity is incidental: it holds because `core.case` happens not to import `config` today, and the day someone validates an artifact type against the enabled capabilities inside `core.case`, the cycle appears. That failure is loud rather than silent, but a structure that cannot cycle is better than one that currently does not.

### C. Define the enums in `config.py` and import them from `core.case`

Rejected. It removes the duplication with no new module and no churn in the runners. It inverts the layering: the data model would depend on the configuration loader, so reading `case.yaml` would require `yaml`-parsing machinery for `config.yaml` to be importable, and chapter 3's vocabulary would be owned by chapter 5's module. `Capability` living in `config.py` is precisely the placement that made the previous contract confusing.

### D. Generate the chapter's enum blocks from the code

Rejected. It removes the duplication between chapter and code outright rather than checking it. It inverts the project's design-first rule — the code would become the source of truth for a document that is supposed to be 「あるべき姿の最終形態」 — and the blocks carry hand-written intent that generation would have to preserve or lose: why `memory_dir` and `ntfs_metadata_dir` are directories rather than files, what `file_collection` is for. Checking the correspondence keeps the document human-authored and still makes divergence impossible to ship.

## Consequences

### Positive

- Adding an artifact type or a capability is one code edit and one chapter edit, and a failing test names the missing half.
- The three duplicate declarations are gone, including the `HostOS` copy in `extract/profile.py` that the chapter never acknowledged.
- Chapter 3.1 and 3.2 now point at the same file, and that file contains nothing else.
- Typing `ExtractTarget.artifact_type` with the enum moved a class of profile typo from mid-extract to load time.
- The acyclicity is structural. `vocabulary.py` has no package imports, so no future edit to `core.case` or `config.py` can create a cycle through it.

### Negative

- One more module in a package that already asks the reader to know why `atomic_io.py` is not in `core`. The two now share a rationale, which helps, but it is still a rule to learn.
- The move touched 41 files, tests included, almost all of them a single import line. The diff is mechanical and `ruff` catches an incomplete rewrite, but it is large enough to hide an unrelated change from a reviewer.
- The parity test parses fenced `python` blocks out of a Markdown chapter, so it is coupled to that chapter's formatting. Restructuring 3.1 or 3.2 breaks the test. It raises rather than silently matching nothing, so the breakage is visible, but it is still a document edit that fails a test.
- Nothing statically enforces the annotations that now name these enums: the project runs `ruff` and `pytest` but no type checker. `RunContext.capability: Capability` documents the intent without checking it.

## Revisit When

A type checker is adopted, which would make the annotation work in this area pay for itself and may argue for typing the remaining `capability: str` carriers; or the vocabulary stops being fully static — an operator-defined capability, for example — at which point a closed enum is the wrong shape and the single-definition premise no longer holds.

## References

- `docs/design/03-data-model.md`「3.1 ArtifactType」「3.2 Capability」「3.2.1 語彙enumの単一定義（`vocabulary.py`）」
- `docs/design/05-configuration.md`「Capability割り当ての整合性検証」
- `docs/design/08-runner-contract.md`「Capability追加時の読み取り側実装ポイント」
- `docs/design/14-quality-and-ops.md`「語彙enumの単一性（3.2.1節）」
- `artifact_processor/vocabulary.py`, `artifact_processor/atomic_io.py`
- `tests/test_vocabulary_contract.py`
