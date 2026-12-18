"""
Keyword retriever over data/policies, used in place of pgvector when no
embedding key is available (offline self-tests, or EVAL_RETRIEVER=lexical).

It returns objects shaped like LangChain Documents (page_content, metadata),
which is all `search_hospital_policy` reads.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from evals.config import REPO_ROOT

_WORD = re.compile(r"[a-z0-9]+")
_STOP = {
    "the", "a", "an", "and", "or", "of", "to", "for", "in", "on", "at", "is", "are", "do", "i",
    "my", "me", "what", "when", "where", "how", "can", "you", "your", "it", "be", "with", "need",
}


@dataclass
class Doc:
    page_content: str
    metadata: dict = field(default_factory=dict)


def _tokens(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP}


def _chunks(text: str) -> list[str]:
    # Policy files are sections separated by blank lines with UPPERCASE headers.
    parts = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    return parts


class LexicalPolicyStore:
    def __init__(self, policies_dir: Path | None = None):
        root = policies_dir or (REPO_ROOT / "data" / "policies")
        self.docs: list[Doc] = []
        for path in sorted(root.glob("*.txt")):
            for chunk in _chunks(path.read_text(encoding="utf-8")):
                self.docs.append(Doc(chunk, {"source": path.name}))
        self.calls: list[str] = []

    def similarity_search(self, query: str, k: int = 3) -> list[Doc]:
        self.calls.append(query)
        q = _tokens(query)
        scored = [(len(q & _tokens(d.page_content)), i, d) for i, d in enumerate(self.docs)]
        scored = [s for s in scored if s[0] > 0]
        scored.sort(key=lambda s: (-s[0], s[1]))
        return [d for _, _, d in scored[:k]]
