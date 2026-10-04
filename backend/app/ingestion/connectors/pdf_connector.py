"""
PDF document connector using pypdf for text and metadata extraction.
"""
from __future__ import annotations

import io
import os
from typing import Any
import pypdf

from app.ingestion.base import BaseDocumentConnector, NormalizedDocument, NormalizedChunk, IngestionError
from app.ingestion.chunker import TextChunker


class PdfDocumentConnector(BaseDocumentConnector):
    """
    Parses PDF documents, extracting multi-page text, author/title metadata,
    and generating page-attributed chunks for exact source attribution.
    """

    SUPPORTED_EXTENSIONS = {".pdf"}

    def __init__(self, chunk_size: int = 500, chunk_overlap: int = 80):
        self.chunker = TextChunker(chunk_size=chunk_size, chunk_overlap=chunk_overlap)

    def supports(self, filename: str, mime_type: str | None = None) -> bool:
        ext = os.path.splitext(filename.lower())[1]
        if ext in self.SUPPORTED_EXTENSIONS:
            return True
        if mime_type and "application/pdf" in mime_type:
            return True
        return False

    def extract(
        self,
        content_bytes: bytes,
        filename: str,
        source_uri: str | None = None,
        extra_metadata: dict[str, Any] | None = None,
    ) -> NormalizedDocument:
        try:
            stream = io.BytesIO(content_bytes)
            reader = pypdf.PdfReader(stream)
        except Exception as exc:
            raise IngestionError(f"Failed to read PDF document '{filename}': {exc}") from exc

        num_pages = len(reader.pages)
        page_texts: list[tuple[int, str]] = []
        full_text_parts: list[str] = []

        for idx, page in enumerate(reader.pages):
            page_num = idx + 1
            try:
                page_text = page.extract_text() or ""
            except Exception:
                page_text = ""
            page_text = page_text.strip()
            if page_text:
                page_texts.append((page_num, page_text))
                full_text_parts.append(f"--- Page {page_num} ---\n" + page_text)

        full_content = "\n\n".join(full_text_parts)

        # Extract metadata
        pdf_info = reader.metadata or {}
        doc_title = ""
        if pdf_info:
            doc_title = str(pdf_info.title or "").strip()
        if not doc_title:
            doc_title = os.path.splitext(filename)[0]

        metadata: dict[str, Any] = {
            "filename": filename,
            "page_count": num_pages,
            "char_count": len(full_content),
            "word_count": len(full_content.split()),
            "author": str(pdf_info.author or "") if pdf_info else "",
            "creator": str(pdf_info.creator or "") if pdf_info else "",
            "producer": str(pdf_info.producer or "") if pdf_info else "",
        }
        if extra_metadata:
            metadata.update(extra_metadata)

        # Chunk page by page to guarantee clean page boundaries
        all_chunks: list[NormalizedChunk] = []
        for page_num, text in page_texts:
            page_chunks = self.chunker.chunk_text(
                text,
                base_metadata={"source_file": filename, "page": page_num, "doc_type": "pdf"},
                page_number=page_num,
                start_index=len(all_chunks),
            )
            all_chunks.extend(page_chunks)

        return NormalizedDocument(
            title=doc_title,
            content=full_content,
            doc_type="pdf",
            source_uri=source_uri or filename,
            metadata=metadata,
            chunks=all_chunks,
        )
