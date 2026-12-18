"""Small, deterministic keyword retrieval over the company documents."""
import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Passage:
    """A piece of text and the document it came from."""
    source: str
    text: str


# Common question words should not outrank subject-specific evidence.
STOP_WORDS = {"who", "what", "where", "when", "why", "how", "many", "much",
              "the", "and", "for", "can", "could", "would", "should", "are",
              "does", "did", "has", "have", "with", "from", "any", "about",
              "there", "this", "that", "which", "please", "tell", "summarise"}


def _terms(text: str) -> list[str]:
    return [word for word in re.findall(r"[a-z0-9]{3,}", text.lower())
            if word not in STOP_WORDS]


def load_passages(*folders: Path) -> list[Passage]:
    """Read safe .md/.txt files and split them into nonempty paragraphs."""
    passages = []
    for folder in folders:
        if not folder.exists():
            continue
        for path in sorted(folder.glob("*")):
            if not path.is_file() or path.is_symlink():
                continue
            if path.suffix.lower() not in (".md", ".txt"):
                continue
            for block in re.split(r"\n\s*\n", path.read_text(encoding="utf-8")):
                if block.strip():
                    passages.append(Passage(source=path.name, text=block.strip()))
    return passages


def search(question: str, passages: list[Passage], top_k: int = 3) -> list[Passage]:
    """Rank by weighted query overlap with a modest title/heading relevance bonus."""
    query = _terms(question)
    wanted = set(query)
    if not wanted:
        return []
    tokenized = [(p, set(_terms(p.text))) for p in passages]
    counts = Counter(word for _, words in tokenized for word in words)
    scored = []
    for passage, words in tokenized:
        overlap = wanted & words
        if not overlap:
            continue
        # Rare content terms carry more information than ubiquitous words like 'days'.
        score = sum(math.log((1 + len(passages)) / (1 + counts[word])) + 1
                    for word in overlap)
        score += 0.5 * len(wanted & set(_terms(passage.source)))
        heading = passage.text.splitlines()[0]
        if heading.startswith("#"):
            score += 0.6 * len(wanted & set(_terms(heading)))
        scored.append((score, passage))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [passage for _, passage in scored[:top_k]]
