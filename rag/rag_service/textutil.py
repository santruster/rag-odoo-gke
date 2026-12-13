"""Text helpers shared by ingestion, indexing and evaluation (ported from the PoC)."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass

MAX_SECTION_WORDS = 400
MIN_SECTION_WORDS = 40
CHUNK_OVERLAP = 50


@dataclass
class Chunk:
    chunk_id: int
    rel: str
    page_title: str
    heading: str
    anchor: str
    text: str

    @property
    def header(self) -> str:
        if not self.heading:
            return self.page_title
        return f"{self.page_title} › {self.heading}"


def normalize(text: str) -> str:
    """Lowercase, strip accents and collapse whitespace (for phrase matching and hashing)."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    no_accents = "".join(c for c in decomposed if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", no_accents).strip().lower()


def sha256(text: str | bytes) -> str:
    data = text.encode("utf-8") if isinstance(text, str) else text
    return hashlib.sha256(data).hexdigest()


def word_windows(words: list[str], size: int, overlap: int) -> list[list[str]]:
    if len(words) <= size:
        return [words]
    step = max(1, size - overlap)
    windows = []
    for start in range(0, len(words), step):
        windows.append(words[start : start + size])
        if start + size >= len(words):
            break
    return windows


def chunk_sections(
    pages: list[dict],
    max_words: int = MAX_SECTION_WORDS,
    min_words: int = MIN_SECTION_WORDS,
    overlap: int = CHUNK_OVERLAP,
) -> list[Chunk]:
    """One chunk per page section; long sections are split, short ones are merged into the next."""
    chunks: list[Chunk] = []
    for page in pages:
        carry = ""
        carry_section: dict | None = None
        for section in page["sections"]:
            text = f"{carry}\n{section['text']}".strip() if carry else section["text"]
            words = text.split()
            if len(words) < min_words:
                carry = f"{carry}\n{section['heading']}: {section['text']}".strip()
                carry_section = carry_section or section
                continue
            carry, carry_section = "", None
            for window in word_windows(words, max_words, overlap):
                chunks.append(
                    Chunk(len(chunks), page["rel"], page["title"], section["heading"],
                          section["anchor"], " ".join(window))
                )
        if carry_section is None:
            continue
        chunks.append(
            Chunk(len(chunks), page["rel"], page["title"], carry_section["heading"],
                  carry_section["anchor"], carry)
        )
    return chunks


def embed_text(chunk: Chunk) -> str:
    return f"{chunk.header}\n{chunk.text}"
