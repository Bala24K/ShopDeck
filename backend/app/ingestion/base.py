"""
General ingestion contract for document and unstructured content sources.
Preserves connector abstraction so new document formats and external sources
(TXT, PDF, Word, HTML, Confluence, S3) can be added independently.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class NormalizedChunk:
    chunk_index: int
    content: str
    char_start: int
    char_end: int
    page_number: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class NormalizedDocument:
    title: str
    content: str
    doc_type: str
    source_uri: str
    metadata: dict[str, Any] = field(default_factory=dict)
    chunks: list[NormalizedChunk] = field(default_factory=list)


class IngestionError(Exception):
    """Raised when document ingestion or parsing fails."""
    pass


class UnsupportedDocumentError(IngestionError):
    """Raised when no connector can handle the given file or format."""
    pass


class BaseDocumentConnector(ABC):
    """
    Abstract contract for document ingestion connectors.
    Connector responsibility:
        raw bytes / source stream  ->  NormalizedDocument (text + metadata)
    """

    @abstractmethod
    def supports(self, filename: str, mime_type: str | None = None) -> bool:
        """Determines if this connector can parse the given file extension or MIME type."""
        raise NotImplementedError

    @abstractmethod
    def extract(
        self,
        content_bytes: bytes,
        filename: str,
        source_uri: str | None = None,
        extra_metadata: dict[str, Any] | None = None,
    ) -> NormalizedDocument:
        """Extracts text content, document structural metadata, and page mapping."""
        raise NotImplementedError
