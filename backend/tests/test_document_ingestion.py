"""
Automated tests for document ingestion, connector factory, TXT, and PDF connectors.
"""
import io
import pytest
import pypdf

from app.ingestion.base import UnsupportedDocumentError
from app.ingestion.connectors.txt_connector import TxtDocumentConnector
from app.ingestion.connectors.pdf_connector import PdfDocumentConnector
from app.ingestion.factory import get_document_connector


def test_txt_connector_supports():
    conn = TxtDocumentConnector()
    assert conn.supports("notes.txt")
    assert conn.supports("README.MD")
    assert conn.supports("doc.rst")
    assert conn.supports("data.csv")
    assert not conn.supports("archive.zip")
    assert not conn.supports("image.png")


def test_txt_connector_extraction():
    conn = TxtDocumentConnector(chunk_size=100, chunk_overlap=20)
    raw_text = "# System Architecture\n\nShopDeck implements modular connectors for ingestion.\nIt supports TXT and PDF."
    doc = conn.extract(raw_text.encode("utf-8"), filename="architecture.md")

    assert doc.title == "System Architecture"
    assert doc.doc_type == "markdown"
    assert doc.metadata["word_count"] > 5
    assert len(doc.chunks) >= 1
    assert "System Architecture" in doc.chunks[0].content


def test_pdf_connector_with_synthetic_pdf():
    # Create an in-memory 2-page PDF using pypdf
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.add_blank_page(width=200, height=200)

    # Set metadata
    writer.add_metadata({
        "/Title": "R&D Research Specification",
        "/Author": "Engineering Team",
    })

    pdf_bytes_io = io.BytesIO()
    writer.write(pdf_bytes_io)
    pdf_bytes = pdf_bytes_io.getvalue()

    conn = PdfDocumentConnector()
    assert conn.supports("whitepaper.pdf")
    assert not conn.supports("whitepaper.txt")

    doc = conn.extract(pdf_bytes, filename="spec.pdf")
    assert doc.title == "R&D Research Specification"
    assert doc.metadata["page_count"] == 2
    assert doc.metadata["author"] == "Engineering Team"
    assert doc.doc_type == "pdf"


def test_factory_connector_resolution():
    txt_conn = get_document_connector("guide.md")
    assert isinstance(txt_conn, TxtDocumentConnector)

    pdf_conn = get_document_connector("report.pdf")
    assert isinstance(pdf_conn, PdfDocumentConnector)

    with pytest.raises(UnsupportedDocumentError):
        get_document_connector("binary.exe")
