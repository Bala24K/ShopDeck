"""
Connector registry and factory for document ingestion.
Enables pluggable connectors for new file types or external content platforms.
"""
from __future__ import annotations

from typing import Type
from app.config import get_settings
from app.ingestion.base import BaseDocumentConnector, UnsupportedDocumentError
from app.ingestion.connectors.txt_connector import TxtDocumentConnector
from app.ingestion.connectors.pdf_connector import PdfDocumentConnector

settings = get_settings()

# Registry of document connectors
CONNECTOR_REGISTRY: list[Type[BaseDocumentConnector]] = [
    TxtDocumentConnector,
    PdfDocumentConnector,
]


def register_document_connector(connector_cls: Type[BaseDocumentConnector]) -> None:
    """Extension point: register a new document connector at runtime."""
    if connector_cls not in CONNECTOR_REGISTRY:
        CONNECTOR_REGISTRY.append(connector_cls)


def get_document_connector(filename: str, mime_type: str | None = None) -> BaseDocumentConnector:
    """
    Finds and instantiates the first connector supporting the target document.
    """
    chunk_size = settings.chunk_size
    chunk_overlap = settings.chunk_overlap

    for cls in CONNECTOR_REGISTRY:
        connector = cls(chunk_size=chunk_size, chunk_overlap=chunk_overlap)
        if connector.supports(filename, mime_type=mime_type):
            return connector

    raise UnsupportedDocumentError(
        f"No ingestion connector available for file '{filename}' (mime: {mime_type}). "
        f"Supported types: .txt, .md, .pdf, .json, .csv, .log"
    )
