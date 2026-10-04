"""
Text document connector for TXT, Markdown, RST, and plain text files.
"""
from __future__ import annotations

import os
import re
from typing import Any

from app.ingestion.base import BaseDocumentConnector, NormalizedDocument
from app.ingestion.chunker import TextChunker


class TxtDocumentConnector(BaseDocumentConnector):
    """
    Ingests and normalizes plain text, markdown, and structured notes.
    """

    SUPPORTED_EXTENSIONS = {".txt", ".md", ".markdown", ".rst", ".log", ".json", ".csv"}

    def __init__(self, chunk_size: int = 500, chunk_overlap: int = 80):
        self.chunker = TextChunker(chunk_size=chunk_size, chunk_overlap=chunk_overlap)

    def supports(self, filename: str, mime_type: str | None = None) -> bool:
        ext = os.path.splitext(filename.lower())[1]
        if ext in self.SUPPORTED_EXTENSIONS:
            return True
        if mime_type and ("text/plain" in mime_type or "text/markdown" in mime_type):
            return True
        return False

    def extract(
        self,
        content_bytes: bytes,
        filename: str,
        source_uri: str | None = None,
        extra_metadata: dict[str, Any] | None = None,
    ) -> NormalizedDocument:
        # Decode text with fallback
        try:
            text = content_bytes.decode("utf-8")
        except UnicodeDecodeError:
            text = content_bytes.decode("latin-1", errors="replace")

        # Extract title (first Markdown header or first non-empty line, or filename)
        title = ""
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        for line in lines:
            if line.startswith("# "):
                title = line.lstrip("# ").strip()
                break
        if not title and lines:
            title = lines[0][:100]
        if not title:
            title = os.path.splitext(filename)[0]

        words = len(text.split())
        metadata: dict[str, Any] = {
            "filename": filename,
            "char_count": len(text),
            "word_count": words,
            "line_count": len(text.splitlines()),
        }
        if extra_metadata:
            metadata.update(extra_metadata)

        ext = os.path.splitext(filename.lower())[1].lstrip(".") or "txt"
        doc_type = "markdown" if ext in ("md", "markdown") else "txt"

        chunks = self.chunker.chunk_text(text, base_metadata={"source_file": filename, "doc_type": doc_type})

        return NormalizedDocument(
            title=title,
            content=text,
            doc_type=doc_type,
            source_uri=source_uri or filename,
            metadata=metadata,
            chunks=chunks,
        )
