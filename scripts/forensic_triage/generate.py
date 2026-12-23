#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Build the portable forensic skill from its reviewed Markdown sources."""

import argparse
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DOCS = ROOT / "docs"
SKILL = ROOT / "skills" / "forensic-triage"


def without_external_links(markdown: str) -> str:
    """Keep citation labels in the portable copies of the maintained Markdown."""
    link = r"""\[([^\]\n]+)\]\(<?https?://(?:[^()<>\s]|\([^()\s]*\))+>?(?:[ \t]+(?:"[^"\n]*"|'[^'\n]*'|\([^()\n]*\)))?\)"""
    text = re.sub(link, r"\1", markdown, flags=re.IGNORECASE)
    if re.search(r"https?://", text, flags=re.IGNORECASE):
        msg = "Use a descriptive Markdown label for each external URL in the bundled chapters."
        raise ValueError(msg)
    return text


def build() -> dict[Path, str]:
    entry = (HERE / "entry.md").read_text(encoding="utf-8").rstrip()

    report = (DOCS / "forensic-triage/report.md").read_text(encoding="utf-8")
    flow = (DOCS / "forensic-triage/investigation-flow.md").read_text(encoding="utf-8")
    linux_heading = "## Linux のホストに置き換える問い"
    _common, linux = flow.split("\n" + linux_heading + "\n")
    linux = linux.split("\n## ", 1)[0].strip()

    identity = (DOCS / "forensic-triage/windows-identity.md").read_text(encoding="utf-8")
    # Both linked chapters appear inline in the standalone skill.
    flow_id = "forensic-investigation-flow"
    identity_id = "forensic-windows-identity"
    method = flow.replace("(windows-identity.md)", f"(#{identity_id})")
    identity = identity.replace("(investigation-flow.md)", f"(#{flow_id})")
    chapters = [f'<a id="{anchor}"></a>\n\n{body.strip()}' for anchor, body in ((flow_id, method), (identity_id, identity))]
    return {
        SKILL / "SKILL.md": without_external_links("\n\n".join([entry, *chapters, report.strip()])) + "\n",
        SKILL / "references/linux.md": f"# Linux のホストに置き換える問い\n\n{without_external_links(linux)}\n",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="report missing or stale generated files")
    args = parser.parse_args()
    stale = []
    for path, content in build().items():
        if args.check:
            if not path.is_file() or path.read_text(encoding="utf-8") != content:
                stale.append(path.relative_to(ROOT))
        else:
            path.write_text(content, encoding="utf-8")
    for path in stale:
        print(f"Regenerate {path}")
    return int(bool(stale))


if __name__ == "__main__":
    raise SystemExit(main())
