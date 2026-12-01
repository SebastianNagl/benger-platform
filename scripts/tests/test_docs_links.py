"""Every relative link in docs/ points at a file or folder that exists."""

from __future__ import annotations

import re
from pathlib import Path

DOCS = Path(__file__).resolve().parents[2] / "docs"
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
FENCE = re.compile(r"```.*?```", re.DOTALL)


def broken_links(docs: Path) -> list[str]:
    broken = []
    for page in sorted(docs.rglob("*.md")):
        text = FENCE.sub("", page.read_text(encoding="utf-8"))
        for match in LINK.finditer(text):
            target = match.group(1)
            # Web links, anchors and site-absolute paths are not files here.
            if re.match(r"^[a-z][a-z0-9+.-]*:", target) or target.startswith(("#", "/")):
                continue
            path = target.split("#", 1)[0]
            if path and not (page.parent / path).exists():
                broken.append(f"{page.relative_to(docs.parent)}: {target}")
    return broken


def test_relative_doc_links_resolve():
    assert broken_links(DOCS) == []


def test_a_missing_target_is_reported(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "here.md").write_text("# Here\n", encoding="utf-8")
    (docs / "index.md").write_text(
        "[ok](here.md) [anchor](#x) [web](https://example.org) [gone](gone.md#part)\n"
        "```\n[in code](ignored.md)\n```\n",
        encoding="utf-8",
    )
    assert broken_links(docs) == ["docs/index.md: gone.md#part"]
