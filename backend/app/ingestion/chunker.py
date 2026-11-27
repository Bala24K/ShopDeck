"""
Configurable semantic & recursive text chunking engine.
Breaks continuous documents into bounded chunks with context overlap,
preserving character offsets and sentence boundaries.
"""
from __future__ import annotations

import re
from typing import Any
from app.ingestion.base import NormalizedChunk


class TextChunker:
    """
    Splits text recursively by paragraphs, sentences, and words.
    """

    def __init__(self, chunk_size: int = 500, chunk_overlap: int = 80):
        if chunk_overlap >= chunk_size:
            raise ValueError("chunk_overlap must be strictly less than chunk_size")
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap

    def chunk_text(
        self,
        text: str,
        base_metadata: dict[str, Any] | None = None,
        page_number: int | None = None,
        start_index: int = 0,
    ) -> list[NormalizedChunk]:
        """
        Chunks text into bounded segments while preserving character offsets.
        """
        if not text or not text.strip():
            return []

        base_meta = dict(base_metadata) if base_metadata else {}
        chunks: list[NormalizedChunk] = []

        # Split text into paragraphs first, then sentences if necessary
        paragraphs = re.split(r"(\n\s*\n)", text)
        current_chunk_parts: list[str] = []
        current_length = 0
        char_cursor = 0
        chunk_start = 0

        for part in paragraphs:
            part_len = len(part)
            if not part:
                continue

            if current_length + part_len <= self.chunk_size:
                if not current_chunk_parts:
                    chunk_start = char_cursor
                current_chunk_parts.append(part)
                current_length += part_len
            else:
                # If current chunk has accumulated content, flush it
                if current_chunk_parts:
                    chunk_content = "".join(current_chunk_parts).strip()
                    if chunk_content:
                        chunks.append(
                            NormalizedChunk(
                                chunk_index=start_index + len(chunks),
                                content=chunk_content,
                                char_start=chunk_start,
                                char_end=chunk_start + len("".join(current_chunk_parts)),
                                page_number=page_number,
                                metadata=dict(base_meta),
                            )
                        )
                    # Prepare next chunk with overlap if possible
                    overlap_parts = []
                    overlap_len = 0
                    for p in reversed(current_chunk_parts):
                        if overlap_len + len(p) <= self.chunk_overlap:
                            overlap_parts.insert(0, p)
                            overlap_len += len(p)
                        else:
                            break
                    current_chunk_parts = overlap_parts
                    current_length = overlap_len
                    chunk_start = char_cursor - overlap_len

                # If single part is larger than chunk_size, split by sentences or hard boundary
                if part_len > self.chunk_size:
                    sub_sentences = re.split(r"((?<=[.?!])\s+)", part)
                    sent_cursor = char_cursor  # offset of `sent` in `text` (was the paragraph start for every sentence)
                    for sent in sub_sentences:
                        if not sent:
                            continue
                        if current_length + len(sent) <= self.chunk_size:
                            if not current_chunk_parts:
                                chunk_start = sent_cursor
                            current_chunk_parts.append(sent)
                            current_length += len(sent)
                            sent_cursor += len(sent)
                        else:
                            if current_chunk_parts:
                                sub_content = "".join(current_chunk_parts).strip()
                                if sub_content:
                                    chunks.append(
                                        NormalizedChunk(
                                            chunk_index=start_index + len(chunks),
                                            content=sub_content,
                                            char_start=chunk_start,
                                            char_end=chunk_start + len("".join(current_chunk_parts)),
                                            page_number=page_number,
                                            metadata=dict(base_meta),
                                        )
                                    )
                            current_chunk_parts = [sent]
                            current_length = len(sent)
                            chunk_start = sent_cursor
                            sent_cursor += len(sent)
                else:
                    current_chunk_parts.append(part)
                    current_length += part_len

            char_cursor += part_len

        # Flush trailing content
        if current_chunk_parts:
            trailing_content = "".join(current_chunk_parts).strip()
            if trailing_content:
                chunks.append(
                    NormalizedChunk(
                        chunk_index=start_index + len(chunks),
                        content=trailing_content,
                        char_start=chunk_start,
                        char_end=chunk_start + len("".join(current_chunk_parts)),
                        page_number=page_number,
                        metadata=dict(base_meta),
                    )
                )

        return chunks
