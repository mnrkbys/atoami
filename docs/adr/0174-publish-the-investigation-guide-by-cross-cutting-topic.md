# ADR-0174: Publish the Investigation Guide by Cross-Cutting Topic, from One Packaged File per Topic

- Status: Accepted
- Date: 2026-11-17
- Scope: `docs/mcp/07-tool-catalog.md`「ツール一覧」「アノテーション方針」「ツール契約マトリクス」「支援ツール」, `docs/mcp/05-open-issues.md`「調査ガイドの残りの`topic`と配信」, `docs/mcp/04-examples.md`「調査の起点」, `docs/design/05-configuration.md`「Runner・Capabilityの追加/切り替え手順」, `docs/design/14-quality-and-ops.md` 14.8「公開ツール一覧の完全性」「調査ガイド」, `artifact_processor/mcp/guide/`

## Context

`get_investigation_guide` was designed but left out of the published tools, because its text did not exist (`docs/mcp/05-open-issues.md`「調査ガイドの内容と配信」, before this ADR). Three conditions stood between it and publication: a canonical Markdown file, a policy for how `topic` relates to capabilities (the draft enum had one value per capability and covered only some of them), and a step in the capability-addition procedure for adding a `topic`. Where the canonical file lives, and how a client-specific mechanism such as a Claude Code Skill would stay in sync with it, were open.

ADR-0173 describes an agent that did not know the answer investigating a memory image through this server alone. About a third of its calls went to working around things. ADR-0173 fixed the four obstacles that were the server's. The rest were about reading: two rows for one PID in `pstree` (its create and exit times), a 1600-era time in `threads` (not set), value sets it guessed instead of asking `summarize_records` for, the ad-hoc concurrency limit, and which order to read the memory capabilities in. The material for the guide recorded on 2026-11-15 (how to read `pe_headers` rows) is of the same kind. None of it fits one tool's description: it spans tools, or it explains what a value means.

The user decided that topics are cross-cutting situations, not capabilities (`overview`, `memory`, `disk`, `evidence_access`, `adhoc` were the examples). The user also asked whether a Skill would serve better than a tool, whether a guide that lists steps would stop an agent from trying what it does not list, and whether the output would be too large.

## Decision

1. **Publish `get_investigation_guide` with four topics: `overview`, `memory`, `adhoc` and `evidence_access`.** `overview` gives the first moves, the entry point for each kind of registered evidence, the common cautions for reading results and what to put in a report. The other three are the situations the one verified investigation covered. Topics for disk evidence (`windows_artifacts`, `disk_image`, `memory_and_disk`) are added after an investigation of a case of that kind verifies them; adding an enum value does not break clients.
2. **The tool is the main route; no Skill is shipped now.** The guide's content is how to use this server's tools and read its rows, which depends on the server's version, and every MCP client can call a tool. If a client-specific mechanism is wanted later, it is generated from the same files.
3. **The text lives in `artifact_processor/mcp/guide/<topic>.md`, one file per enum value, shipped as package data.** The server returns the file as it is, as `content` in an `ObjectEnvelope` with `topic` and `warnings`. `docs/` is not in the wheel, so the chapter cannot be the source, the same reason the query profile lives in code.
4. **One topic's text is at most 8,000 characters**, checked by a test. Clients cut tool results that are too large; a topic that would exceed this is split.
5. **The text says it is a starting point, gives the reason for each step, and names how to look further** (`list_capabilities`, `summarize_records`, `list_adhoc_tools`). It does not hold safety rules (those stay in tool descriptions, which are always in context), answers from a particular sample, tool-independent methodology, or configured limits as fixed values.
6. **A topic is published, or changed, only after an agent that does not know the answer has followed it on a real case.** The investigation is compared with one made without the guide on the same case; findings the guide does not mention must still be reached, which is how the guide is checked for narrowing the agent.
7. **Adding a capability does not add a topic.** The capability-addition procedure gains a step: check whether the guide names a renamed or removed capability, and where a new one fits in an existing topic's order.

## Alternatives Considered

- **A Claude Code Skill instead of a tool.** A Skill is loaded as instructions and may carry more weight than a tool result, and an organization can edit it without a server release. It only reaches clients that have the mechanism, has to be installed on each client, and drifts from the server it describes. The content that caused the detours is server-specific; tool-independent methodology, where a Skill fits better, is not what this guide holds.
- **One Markdown file split by headings.** This is what the design said before. It makes the heading format part of the contract and the size of each topic harder to check. One file per topic maps the enum to files directly.
- **One topic per capability.** The draft did this. Investigation steps cross capabilities (memory: `pstree`, then `malfind`, then `pe_headers`, then a dump, then file tools), so per-capability sections cannot state an order, and every capability added would have needed a topic.
- **Server `instructions` instead of, or alongside, the tool.** They are always read by clients that support them, but they are meant to be short, and the guide is several thousand characters. They are kept as the fallback if investigations show agents not calling the tool (`docs/mcp/05-open-issues.md`).
- **Write all seven topics before publishing.** The disk topics cannot be verified until investigations of disk cases are run, and holding back the verified four delays checking whether they remove the detours.

## Consequences

- The published tool count becomes 23. `get_investigation_guide` takes no `case_id`, is read-only, and records nothing.
- Each guide change needs a blind investigation before it is published, which costs a run of several minutes and a few dollars per topic.
- A capability rename can leave the guide naming a capability that no longer exists; the procedure step and review catch it, not a test.

## Revisit When

- Investigations show agents not calling the tool, or reading it and still missing what it says.
- A client-specific distribution (Skill or other) is requested.
- A topic outgrows 8,000 characters and splitting it would cut a procedure in half.

## References

- ADR-0166 (`pe_headers.PEHeaders`), ADR-0173 (the first blind investigation and its fixes)
- `docs/mcp/07-tool-catalog.md`「支援ツール」
