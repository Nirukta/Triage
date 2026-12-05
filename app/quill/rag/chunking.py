"""Token-window chunking (spec section 6 config: `rag.chunk_size`, `rag.chunk_overlap`).

Chunks never cross a section (heading or page) boundary. Long sections are cut into windows of
`size` tokens that overlap by `overlap` tokens. Token counts use tiktoken's cl100k_base, a close
enough proxy for the NVIDIA-hosted models' own tokenizers.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from app.quill.parsing import Section


@lru_cache(maxsize=1)
def _encoding() -> Any:
    import tiktoken

    return tiktoken.get_encoding("cl100k_base")


def count_tokens(text: str) -> int:
    return len(_encoding().encode(text, disallowed_special=()))


@dataclass(frozen=True)
class Chunk:
    ord: int
    text: str
    tokens: int
    page: int | None
    section: str | None


def chunk_sections(sections: list[Section], size: int = 512, overlap: int = 64) -> list[Chunk]:
    if size <= 0:
        raise ValueError("chunk size must be positive")
    overlap = max(0, min(overlap, size - 1))
    enc = _encoding()
    chunks: list[Chunk] = []
    for section in sections:
        ids: list[int] = enc.encode(section.text, disallowed_special=())
        if not ids:
            continue
        start = 0
        while start < len(ids):
            window = ids[start : start + size]
            text = enc.decode(window).strip()
            if text:
                chunks.append(Chunk(len(chunks), text, len(window), section.page, section.heading))
            if start + size >= len(ids):
                break
            start += size - overlap
    return chunks
