# ADR-0042: Search Evidence with ripgrep

- Status: Superseded by ADR-0153
- Date: 2026-10-06
- Scope: `docs/mcp/06-evidence-access.md`「`search_evidence`」, `docs/mcp/07-tool-catalog.md`, `docs/design/05-configuration.md`, `docs/design/11-entrypoints.md`（`setup-tools`）, `artifact_processor/mcp/evidence_search.py`, `artifact_processor/mcp/evidence_scan.py`, `artifact_processor/runners/tool_exec.py`

## Context

`search_evidence` streams the text files of an artifact through Python's `re` in a spawned worker process that the server kills at `search.timeout_seconds` (S6). The worker is correct and bounded, but it is slow, and the cost lands where the budget is: against a 1 GiB scan limit and a 30 s timeout, a large log runs out of time.

Measured on this host (ripgrep 15.1.0, Python 3.13, page cache warm, one hit at the end of the data so everything is read, `-i`, two context lines):

| Data | Python worker | `rg` | `rg --sort path` |
| --- | --- | --- | --- |
| one UTF-8 file, 220 MB, 2 M lines | 3.2 s | 0.08 s | 0.08 s |
| one UTF-16LE file, 444 MB | 4.0 s | 0.22 s | 0.22 s |
| 40 UTF-8 files, 8 MB each | 3.2 s | 0.02 s | 0.07 s |

The `rg` used throughout is `/usr/bin/rg`, version 15.1.0; the CRLF and Shift_JIS findings below were also reproduced with 15.2.0 by the reviewer. That is about 18 to 160 times faster, with the same matches on these inputs (the measurements include the time-based progress reporting already merged, so the pipe is not what the Python worker spends its time on). A search that now fills most of its 30 s budget would finish in about a second.

Replacing the engine is not a drop-in change. `search_evidence` is a public contract (`docs/mcp/06-evidence-access.md`), and what it promises is defined by the Python implementation in four places: the regular-expression dialect, how a file's encoding is decided, how the limits apply, and how the process is started. Each was examined with the installed `rg`; the findings below are measurements, not claims from the documentation.

### 1. The dialect

The contract says "正規表現" and the implementation gives callers Python's `re`. ripgrep's default engine is the Rust `regex` crate; `-P` selects PCRE2.

| Construct | Python `re` | `rg` default | `rg -P` |
| --- | --- | --- | --- |
| lookahead `(?=…)`, lookbehind `(?<=…)` | accepted | **rejected** | accepted |
| backreference `(a)\1` | accepted | **rejected** | accepted |
| atomic group `(?>…)`, conditional `(?(1)…)` | accepted | **rejected** | accepted |
| `\Z` | accepted | **rejected** (`\z`) | accepted |
| bounded repeat with no lower bound `a{,3}` | accepted | **rejected** | accepted |
| octal escape `\101` | accepted | **rejected** | accepted |
| `\p{L}` Unicode property | rejected | accepted | accepted |
| named group `(?<n>…)` | rejected | accepted | accepted |

Some patterns are accepted by both and mean different things. `[[:alpha:]]+` is a POSIX class in `rg` and, in Python, a set of the characters `[:alph` followed by a literal `]`: on the lines `abc`, `123`, `:::` and `alph` it matched lines 1 and 4 in `rg` and none in Python. `-i` folds `İ` and `ı` to `i` in Python and does not in `rg`. These differences are silent; no error tells the caller the pattern changed meaning.

The engine also decides the failure mode. A catastrophic pattern, `(a+)+$` over forty `a` and a `!`, finished in 0.00 s with the default engine, which runs in linear time in the input. With `-P`, PCRE2 gave up after 0.03 s with `match limit exceeded`, reported as an error rather than a hang, but it is a backtracking engine and its guarantee is a limit, not linear time.

### 2. Encoding

`rg` decides a file's encoding itself unless told: it honours a BOM and otherwise reads bytes as UTF-8. The server decides it already (`evidence_text.classify`, which `read_evidence_file` and the listing use), so `search_evidence` must search each file in the encoding the server says it is, or the same file would read as text in one tool and as something else in the other. `-E <encoding>` sets one encoding per `rg` invocation.

| File | `rg` with no `-E` | `rg -E <encoding>` |
| --- | --- | --- |
| UTF-16LE with BOM | found | found, BOM not part of line 1 |
| UTF-16LE without BOM | **not found** (read as bytes) | found |
| UTF-16BE with BOM | found | found |
| UTF-8 with BOM | found | (not needed) |
| Shift_JIS / CP932 | matched as raw bytes, text not returned | `-E shift_jis` found, text returned |

`rg` has no encoding named `cp932`; `shift_jis` is the Encoding Standard's Shift_JIS, which is the Windows-31J repertoire. Every two-byte code that Python's `cp932` decodes (9,604 of them) decoded to the same character in `rg -E shift_jis`. Five single bytes decode differently: `0xA0`, `0xFD`, `0xFE` and `0xFF` become U+F8F0 to U+F8F3 in Python and U+FFFD in `rg`; `0x80` is U+0080 in both and does not differ. `evidence_text` rules these bytes out of a CP932 verdict (「未定義バイトの読み替え」), **but only within the first 8 KiB it samples**. A file whose sample is CP932 and which has an `0xA0` after that is still CP932 to the server, and `read_evidence_file` decodes all of it with Python and returns U+F8F0.

This is a difference in what *matches*, not only in the characters returned. For a file of 3,000 Japanese lines followed by `tail<0xA0>end`, a search for U+F8F0 hits in the Python worker and finds nothing in `rg`, and a search for U+FFFD finds nothing in the Python worker and hits in `rg` (both reproduced with ripgrep 15.1.0 and 15.2.0). Re-decoding the line `rg` returns cannot restore a hit it did not report or remove one it invented. The difference is confined to patterns that aim at those four code points in files with such bytes beyond the sample, but it is a contract difference and the user decides whether it is acceptable (see Consequences).

Line splitting has two separate differences. **CRLF:** `rg` splits on `\n` and leaves the `\r` at the end of the line, so `^HIT$` does not match `HIT\r\n` (0 hits with the plain arguments; 1 hit with `--crlf`, also for UTF-16 CRLF files). The Python worker strips the line ending before matching, so Windows text, the common case in this evidence, matches. `--crlf` restores that and has to be part of the arguments. **Lone CR:** a file that uses `\r` alone (old Mac line ends) is one line to `rg`, even with `--crlf`, and several lines to the Python worker, so line numbers and context differ for such files. `rg` also gives up on a file it takes for binary (a NUL) unless `-a` is passed, and a UTF-16 file contains NULs before transcoding; `-a` is needed with the encoding the server chose.

### 3. The limits

The limits of `search_evidence` are part of its contract, and `rg` implements none of them as the contract states.

| Contract (`docs/mcp/06-evidence-access.md`) | In `rg` |
| --- | --- |
| `max_scan_bytes` applies inside a file; a line the budget cut in two is not matched; binary files cost no budget | no total byte budget. `--max-filesize` skips whole files over a size, which is the semantics review rejected in S6 |
| `max_matches` / `limit` is global and the first matches in `(artifact, path, line)` order are returned | `-m` is per file. Default output order varies between runs (five runs gave five orders); `--sort path` fixes it and makes the search single-threaded (0.02 s to 0.07 s on the directory case) |
| each returned line is cut at 2,000 characters | `--max-columns` is ignored by `--json` (a 3,007-character line came back whole); the server cuts |
| two context lines either side, per match | `-C n` works and is reported as `context` messages |
| a timeout kills the search and reports how far it got | `rg` has no time limit; the process is killed, and `--json` reports progress as complete files (`end` messages with `bytes_searched`) |
| a match carries the whole file's sha256 | not reported; the server computes it for files that have a match |

Mapping the first two rows is where the cost of the change lies (see the alternatives).

### 4. Arguments

06章 requires an argument vector, never a shell, and every caller-supplied value as one element. `rg` supports it cleanly: `-e <pattern>` makes the pattern a value even when it starts with `-` (`-x` and `--json` were searched literally and found), and `--` ends the options before the paths. `--no-config` must be passed so a `RIPGREP_CONFIG_PATH` in the server's environment cannot change what a search means.

### 5. Installing it

`setup-tools` installs the external tools (one handler per tool; `ToolName` lists them). As listed on the release page when this ADR was written, ripgrep 15.2.0 publishes, for Linux, `x86_64-unknown-linux-musl`, `aarch64-unknown-linux-gnu` and `aarch64-unknown-linux-musl` (there is no x86_64 glibc archive) and, for Windows, `x86_64-pc-windows-msvc`, `x86_64-pc-windows-gnu` and `aarch64-pc-windows-msvc`, each with a `.sha256`. The musl builds are static, so ADR-0029's glibc concern does not arise. The tool would be recorded as `tools.rg`.

## Decision

**Proposed, pending the user's judgement: switch `search_evidence` to ripgrep's default engine and adopt its dialect as the contract (Option A in the discussion below).** Nothing is implemented; this ADR exists so the user can weigh the contract change against the speed.

Run `rg` (`--json -a --no-config --crlf --sort path`, one invocation per encoding group chosen by `evidence_text.classify`, `-e <pattern> --`) and map its JSON to the existing result shape. `pattern` is documented as Rust `regex` syntax, and a construct it rejects is `E_QUERY_INVALID_PARAM` (with `rg`'s message, never the pattern echoed). There is no fallback to the Python engine when `tools.rg` is unset: that would give the same pattern two meanings depending on installation, so an installation without `rg` reports `search_evidence` as unavailable (a new error code named in the 03章 change, as `E_ADHOC_TOOL_UNAVAILABLE` is for the ad-hoc query).

The work:

- The scan limits are re-expressed on top of `rg`. The parent enumerates and classifies the files in `(artifact_id, path)` order, accumulates sizes to find the one file the byte budget ends inside, runs `rg` over the files before it, and searches the boundary file's leading bytes up to the last complete line over standard input (its path is renamed in the result). Each encoding group is a separate invocation, so the results are merged by **`(artifact_id, path, line)`**: `path` alone would put a file of one artifact before an earlier-ordered artifact's, and would collide for a same-named file on the same line. The match limit is applied to the merged list.
- A group is stopped at the match limit only once what it must return is complete. Reading stops after the `limit + 1`-th match *and* after the context the `limit`-th match returns is in: with `-C 2` and hits on lines 1 and 2, `rg` reports match 1, match 2, context 3, context 4, so stopping at match 2 would leave the first hit without its line 3. A hit that falls inside another hit's context arrives as a `match` message, so `context_after` is built by line number from `match` and `context` messages alike, and stopping waits for the line `limit`-th match's line plus the context (or that file's `end` message).
- A streaming process helper is added to `tool_exec` so the parent can stop `rg` at the match limit; `run_tool_to_file` can only wait for the process to finish.
- The search worker process (`evidence_scan.py`) goes away, and with it the ReDoS machinery. The timeout remains, for volume, and it becomes **one deadline held by the parent**, started when the search begins and applied to every stage: enumeration and classification, each `rg` run, the boundary file's input and the conversion of `rg`'s output, and the whole-file sha256 of each file with a hit. That last stage matters: the worker used to compute the hash inside the process the server kills, and it reads the whole file even when only its head was searched within the byte budget, so killing `rg` alone would not bound it. Past the deadline the parent stops `rg` and any hashing and returns `E_EVIDENCE_SEARCH_TIMEOUT` with how far the search got, as now. (Computing the hash after the matches are known, or in parallel, would shorten that stage; that is a refinement, not a requirement.)
- The 2,000-character cut and the whole-file sha256 stay with the server; the line-end rule (CRLF kept by `--crlf`, a lone `\r` no longer a line end) is stated in 06章.
- 06章 and 07章 state the dialect, the line-end rule and the unavailability behaviour; `setup-tools` gains a `rg` handler; the user-facing description of `pattern` changes in a way a client can see.

Effect: the measured 18 to 160 times. Cost: a contract change visible to every caller (the dialect), a new external tool and its setup, and a more involved implementation of the limits than the worker has.

## Alternatives Considered

Option A is the Decision above; the others are what it is weighed against.

### B. Keep the Python worker and make it faster

Sending progress less often is already done and is included in the Python column above. What remains is `re.search` and line iteration per line; reading in larger chunks or batching lines trims the Python overhead but not the interpretation per line, so the gain would be small next to the factors above. No contract change, no new dependency.

### C. Use `rg -P` to keep lookaround and backreferences

Keeps those constructs, but PCRE2's guarantee is a match limit, not linear time, and it is still a different dialect (it does not reject `\Z`; it treats `[[:alpha:]]` as a POSIX class; named groups differ), so the contract changes anyway. It gives up the property that makes the ReDoS machinery unnecessary. Rejected as a default; acceptable only as an opt-in per call, which adds a parameter and a second dialect to explain.

### D. Fall back to the Python worker when `rg` is missing

Rejected for Option A. The same `pattern` would mean different things on two installations, and an investigator comparing results across machines could not tell. If a fallback is wanted, the contract has to say that the dialect depends on the installation, which defeats having a contract.

### E. Give each caller the choice of engine

A parameter selecting `re` or `regex` per call keeps old patterns working. It doubles the surface the contract must describe and the tests must cover, and the model would have to choose between two dialects, which is the kind of decision the tool design tries not to make it carry (`docs/mcp/07-tool-catalog.md`「ツール一覧」).

## Consequences

If the Decision (Option A) is adopted:

### Positive

- Searches of the size that now exhaust the time budget finish in a fraction of a second; the budget can stay as it is or be relaxed.
- Catastrophic patterns cannot hang a search; the worker process and its protocol are removed.
- The byte-oriented work moves to a tool whose behaviour on large inputs is well established.

### Negative

- The pattern dialect changes for every caller: lookaround, backreferences, atomic groups, conditionals, `\Z`, `a{,n}` and octal escapes stop working, and a few patterns change meaning silently (`[[:alpha:]]`, `-i` on `İ`).
- A lone `\r` is no longer a line end (CRLF is kept by `--crlf`).
- For a CP932 file with `0xA0`, `0xFD`, `0xFE` or `0xFF` beyond the first 8 KiB, a search for U+F8F0 to U+F8F3 can no longer hit and a search for U+FFFD can hit where it did not. The classifier's sample cannot prevent this, and re-decoding what `rg` returns cannot repair it. It could be removed only by deciding the encoding from the whole file (reading it all) or by searching such files with the old engine; either is a larger change than the difference warrants, so the proposal is to accept and document it.
- A new external tool to install, locate and keep current, and a new unavailability state.
- The limits are re-implemented around `rg` (boundary file over standard input, merged groups), which is more code than the worker's single loop and has to be tested for the same edge cases (a line cut by the budget, a linked file counted once, binary files costing nothing).

## Revisit When

The user decides (this ADR then moves to `Accepted` with the chosen option, or to `Deprecated`). Independently, revisit if a profile of real investigations shows the time budget is rarely the limit (then B suffices), or if a client depends on lookaround or backreferences (then C or E).

## References

- `docs/mcp/06-evidence-access.md`「`search_evidence`」「上限とタイムアウト」
- `docs/design/12-open-issues.md`「`search_evidence`のripgrep採用」
- ADR-0029, ADR-0040
