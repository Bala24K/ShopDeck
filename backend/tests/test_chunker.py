"""
Automated unit tests for recursive and semantic text chunking.
"""
import pytest
from app.ingestion.chunker import TextChunker


def test_chunker_empty_input():
    chunker = TextChunker(chunk_size=200, chunk_overlap=30)
    assert chunker.chunk_text("") == []
    assert chunker.chunk_text("   \n\n   ") == []


def test_chunker_basic_splitting_and_overlap():
    chunker = TextChunker(chunk_size=60, chunk_overlap=15)
    text = (
        "Enterprise document ingestion parses documents. "
        "Each document is partitioned into chunks. "
        "Semantic search uses embeddings for retrieval."
    )
    chunks = chunker.chunk_text(text, base_metadata={"source": "test.txt"}, page_number=1)

    assert len(chunks) >= 2
    for c in chunks:
        assert len(c.content) <= 80  # bounded
        assert c.page_number == 1
        assert c.metadata["source"] == "test.txt"
        assert c.char_end >= c.char_start


def test_chunker_overlap_constraint():
    with pytest.raises(ValueError):
        TextChunker(chunk_size=100, chunk_overlap=100)
    with pytest.raises(ValueError):
        TextChunker(chunk_size=100, chunk_overlap=120)


def test_chunker_paragraph_preservation():
    chunker = TextChunker(chunk_size=150, chunk_overlap=20)
    text = "Paragraph one with some important details.\n\nParagraph two with additional distinct insights."
    chunks = chunker.chunk_text(text)
    assert len(chunks) >= 1
    # Check that paragraph content is not broken in half if it fits
    assert "Paragraph one" in chunks[0].content


def test_sentence_split_chunks_have_their_own_offsets():
    """Regression: chunks cut from one oversized paragraph all reported the
    paragraph's start offset (found by the product knowledge tests)."""
    from app.ingestion.chunker import TextChunker

    text = " ".join(f"Sentence number {i} talks about fabric." for i in range(30))
    chunks = TextChunker(chunk_size=120, chunk_overlap=20).chunk_text(text)
    assert len(chunks) > 3
    starts = [c.char_start for c in chunks]
    assert starts == sorted(set(starts))
    for c in chunks:
        assert text[c.char_start:c.char_end].strip() == c.content
