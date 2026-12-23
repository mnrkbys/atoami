# ADR-0143: Type-Check the Package with mypy, and Revisit ty Once It Is Stable

- Status: Accepted
- Date: 2026-11-05
- Scope: `pyproject.toml`, `uv.lock`, `.agents/reviewctl.toml`, `.agents/references/project/development.md`, `artifact_processor/`

## Context

The project checks code with pytest and ruff (`verify full`) and no type checker. Ruff only checks how annotations are written, not whether types agree. Implementers have reported "mypy not run" in their handoffs, and the code already carries 65 `# type: ignore[...]` comments that use mypy's error codes, but nothing runs a checker.

On 2026-11-05 three checkers were run over `artifact_processor` (236 files) at commit `e318888`, with no project configuration:

| | mypy 2.4.1 | pyright 1.1.414 | ty 0.0.97 |
| --- | --- | --- | --- |
| Diagnostics | 243 (58 about imports) | 202 (10 about imports) | 217 (17 deprecation warnings, 12 about imports) |
| Lines with a non-import error | 156 | 156 | 163 |
| Run time | 8.6 s | 23.6 s | 0.35 s |
| Status | stable | stable; runs on Node.js | 0.0 series |

All three agreed on 75 of the lines; each also reported lines the others did not (mypy 44, pyright 45, ty 59). The largest groups everywhere were argument-type mismatches and attribute access on values that may be `None`, where real defects may hide.

Imports differ by checker. Installed libraries without type information (PyYAML, yarp, dissect, jsonschema, asn1crypto) produce 46 `import-untyped` errors under mypy and none under pyright or ty, which infer types from the library source. All three report the compiled `pyfwsi`/`pyfwps` modules and `volatility3`, which is not in the project environment: setup-tools installs Volatility 3 into its own environment under `tools/volatility3`, and the runners start `vol` as a separate process. Only three plugin files loaded inside that process (`runners/memory/volatility_plugins/`) and `scripts/lsass_master_keys/` import it.

## Decision

1. Adopt mypy as the project's type checker, at the version in use as the floor, in the `dev` dependency group, configured in `pyproject.toml`.
2. The target is the package `artifact_processor`, checked for the lowest supported Python (3.12).
3. Installed libraries without type information are handled with a stub package where one exists (`types-PyYAML`, `types-jsonschema`) and a per-module `ignore_missing_imports` otherwise (yarp, dissect, asn1crypto, pyfwsi, pyfwps).
4. `volatility3` stays in its own environment; its imports are ignored per module (`ignore_missing_imports`). Adding Volatility 3 to the project environment, or to the `dev` group for type information only, was considered and not chosen for now (Alternatives).
5. Existing errors are cleared in steps by package area. A step that finds a defect whose fix changes behaviour reports it to the leader before fixing it; type-only fixes do not change behaviour. `warn_unused_ignores` is on, so ignores that no longer apply are removed.
6. When the error count is zero, `mypy` joins `verify full`.
7. ty is not adopted now. It is fast, needs no configuration for installed untyped libraries, and matches the ruff and uv toolchain, but its 0.0 releases still change what they report. It is to be re-evaluated when a stable release ships.

## Alternatives Considered

- **pyright.** As thorough as mypy here and needs no ignores for installed untyped libraries, but it needs Node.js, runs about three times slower, and does not use the mypy error codes in the existing ignores.
- **ty now.** See decision 7.
- **Install Volatility 3 into the project environment.** One environment and full type checking of the plugin files, but the dependency sets already disagree (pycryptodome 3.23.0 in the project lock, 3.24.1 in Volatility's), every Volatility upgrade would have to be reconciled with the whole lock, users who never analyse memory would install capstone, yara-python and pypykatz, and the licence combination of Volatility 3 (Volatility Software License 1.0) with this AGPL-3.0 package would have to be checked. The runners would still start `vol` as a separate process.
- **Volatility 3 in the `dev` group only.** Gives type information without changing the runtime layout; kept as the next step if the in-process plugins grow.
- **Strict mode from the start.** It multiplies the initial error count; the default checks already cover the defect classes found.

## Consequences

- Type errors are found in review and in `verify full` instead of at run time.
- The plugin files that run inside Volatility are checked except for their Volatility API calls.
- Each new untyped dependency needs a stub package or an override.
- Fixing the existing errors takes several steps; real defects found on the way are reported as they appear.

## Revisit When

- ty publishes a stable release.
- The in-process Volatility plugins grow enough that checking their Volatility API use matters.

## References

- Comparison article on ty, mypy and pyright (2026-01, ty 0.0.10): https://zenn.dev/yoshi65/articles/ty-type-checker-comparison
- ADR-0129: Extract DPAPI Master Keys From a Memory Image as a Procedure Outside the Run ([0129](0129-extract-dpapi-master-keys-from-a-memory-image-outside-the-run.md))
