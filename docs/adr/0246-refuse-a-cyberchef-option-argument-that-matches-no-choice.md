# ADR-0246: Refuse a CyberChef Option Argument That Matches No Listed Choice

- Status: Accepted
- Date: 2026-12-08
- Scope: `docs/mcp/06-evidence-access.md`「CyberChef（`cyberchef.bake`）」のレシピ, `docs/design/14-quality-and-ops.md` CCF-001, CCF-010

## Context

ADR-0183 left the arguments of a recipe to CyberChef: the server checks the operation names and sizes, and a wrong argument fails the job with CyberChef's own sentence. A blind evaluation (`ir05-sol-skill1`) showed a wrong argument that fails nothing. The recipe `From Base64` then `SHA2` with `[256, 64, 160]` returned `9c9deb8e…` for a file whose SHA-256 is `673d4d81…`, and the same recipe with `["256", 64, 160]` returned the right value. The bytes, the range and the decoding were correct in both.

CyberChef's `SHA2` compares its `Size` argument with `===` against the strings `"256"` and `"224"` to choose the rounds (`SHA2.mjs`: `size === "256" || size === "224" ? args[1] : args[2]`). A number matches neither, so it takes the 160 rounds of the 512-bit variants and hashes with `sha256`: a SHA-256 of 160 rounds, which is not SHA-256, returned as a 64-digit hash with no error. `option` and `argSelector` arguments (453 of them in 11.6.0) are compared as strings in the same way, and CyberChef validates none of them against their lists.

## Decision

**A recipe argument of type `option` or `argSelector` is accepted only when it is one of the listed strings.** Anything else, including a number or a boolean that would print as a listed string, is refused with `E_ADHOC_PARAM_INVALID`. `details` carries `field: "recipe"`, `op`, `arg_index`, `arg_name`, `received`, `received_type` and `valid_choices` (the first 50, with `valid_choices_total`); the message says to write the choice as a string and, when the value only differs in type, says so (`a number, not the string "256"`). The server never reads the value as the string: the caller sees what it sent.

The lists come from the packaged roster, `cyberchef_operations.json`, which `cyberchef_runner.mjs --operations` now also writes as `choices` (per operation, by argument position). The existing test that compares the roster with the installed package covers it, so a version change cannot go in without the lists. An argument the recipe does not give keeps CyberChef's default. Subheadings in a list (`[Basic]`) are not choices.

Other argument types are unchanged: CyberChef checks numbers and the rest at run time, and an error there still fails the job.

## Alternatives Considered

### A. Convert a number to the string it prints as

`256` becomes `"256"`. Rejected. It is a guess about what the caller meant that the response does not show, and it holds only where the listed strings look like numbers; for the rest, a mismatch would still run another choice.

### B. Leave it and document that options are strings

Rejected. A hash that is not the SHA-256 of the evidence, returned without a warning, reads as a fact about the evidence.

### C. Read the lists from the installation at acceptance

Rejected. ADR-0183 has acceptance read the packaged roster so that what is accepted does not depend on an installation being set up.

## Consequences

### Positive

- The recipe the evaluation wrote fails at acceptance, naming the argument and the choices, instead of returning a wrong hash.
- Any other option mismatch (a misspelled encoding or delimiter) is caught before a job is started.

### Negative

- The roster file grows by about 140 KB, mostly the date-format lists.
- An `option` whose value CyberChef would accept as a string outside its list is refused. None is known in 11.6.0; CyberChef's own examples use listed strings.

## Revisit When

A pinned version adds an argument type with a fixed list, or CyberChef starts validating options itself.

## References

- `docs/adr/0183-run-cyberchef-recipes-as-an-ad-hoc-tool.md`
- `docs/mcp/06-evidence-access.md`「CyberChef（`cyberchef.bake`）」
- `docs/design/14-quality-and-ops.md` CCF-001, CCF-010
