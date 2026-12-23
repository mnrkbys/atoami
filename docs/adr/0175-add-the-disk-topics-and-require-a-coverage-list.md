# ADR-0175: Add the Disk Topics to the Investigation Guide, and Require a Coverage List in Its Report

- Status: Accepted
- Date: 2026-11-17
- Scope: `artifact_processor/mcp/guide/`（`overview`・`windows_artifacts`・`disk_image`・`memory_and_disk`）, `docs/mcp/07-tool-catalog.md`「支援ツール」「`get_investigation_guide`」, `docs/mcp/05-open-issues.md`「調査ガイドのSkill等への配信」「調査の観点の取りこぼしを防ぐ手段」

## Context

ADR-0174 published the guide with four topics and left the disk topics (`windows_artifacts`, `disk_image`, `memory_and_disk`) until each had been checked by an agent that did not know the answer. Two such runs with the current guide were made on a public disk-and-memory case of one Windows 10 host: one with the disk image only, one with the disk image, the memory image and the page file.

- With the disk image only, the agent read `overview` alone and still followed the attacker's session through the disk rows. It found the logon, the tool, both persistence entries, and the files the attacker gathered into an archive and deleted.
- With both, the agent followed the memory first, confirmed each memory finding on the disk, and stopped there. It never looked at what files were touched during the attacker's session, and missed the gathered and deleted archive that the disk-only run found. `overview` only said to take the memory first and look up its names, paths and times on the disk.

The memory-only runs of GUIDE-006 had already shown that the same guide is followed differently from run to run. One run searched the strings for the Run key after the persistence capabilities and found it; another did not and missed it. The guide is read as advice, not as steps that must all be taken (`docs/mcp/05-open-issues.md`「調査の観点の取りこぼしを防ぐ手段」).

## Decision

1. Add `windows_artifacts`, `disk_image` and `memory_and_disk` to the `topic` enum. `windows_artifacts` gives the order for the disk rows (a time frame from logons, execution, persistence, files touched, network). `disk_image` covers what extraction does not cover. `memory_and_disk` says what to look up on the disk for each kind of memory row, and that after the memory leads have been followed on the disk, the attacker's time frames are to be gone through again on the disk, because file activity is only there.
2. `overview`'s report section requires a coverage list: for each of seven areas (logon, execution, persistence, injected code, file activity, network, credential access), the capability or tool checked and its result, or "未確認". The list is about which of this server's results were read, so it belongs in the guide, not in a client-side report format.

## Alternatives Considered

- **Record the investigation state and check it before the report.** Mecha Hayabusa's investigation Skill keeps a state file through a bundled script and refuses to produce the report until a coverage check passes. That needs the client to run scripts; the agents in GUIDE-006 have only this server's tools. Doing it in the server needs a tool that records state, which adds a public contract before the lighter measure has been tried.
- **Independent verification by a second agent.** It reduces confirmation bias in the findings that are reported, but it does not add the areas that were never looked at, which is what both misses were.
- **Move the tool-independent methodology into a Skill.** ADR-0174 kept the guide in the server so every client reads the same text. A Skill reaches only the clients that support it, and the misses above were not caused by where the text was delivered: in both, the agent had read a guide that mentioned the area.
- **Put the disk steps into `overview`.** `overview` is read by every investigation. The memory-and-disk run did read `overview` and `memory`; a longer `overview` does not make the agent read the disk steps at the right moment, while an entry row that names `memory_and_disk` does.

## Consequences

- Seven topics. Every topic stays under 8,000 characters.
- The coverage list does not force anything: an agent can still write "未確認" without looking. What it does is make the area that was not looked at visible in the report, to the reader and to the agent writing it.
- The guide text changes, so GUIDE-006 runs on both cases before this is merged.

## Revisit When

- GUIDE-006 runs after this change still miss whole areas. Then reconsider a state record and a check (in the server or in a client-side Skill).
- A client asks for the guide through its own mechanism (`docs/mcp/05-open-issues.md`「調査ガイドのSkill等への配信」).

## References

- ADR-0174
- [Mecha Hayabusa `skill/investigate_jp/SKILL.md`](https://github.com/Yamato-Security/mecha-hayabusa/blob/main/skill/investigate_jp/SKILL.md)
