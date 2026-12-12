"""Tests for Markdown chunking."""

import pytest

from ai_gateway.ingestion.chunking import MarkdownChunker
from ai_gateway.ingestion.documents import build_document


def make_document(content: str):
    return build_document("git:guide.md", "git", "Guide", "https://example/guide.md", content, ["all"])


def test_chunks_follow_heading_path_and_carry_document_metadata() -> None:
    content = (
        "# Guide\n\nIntro text.\n\n## Access\n\n### StarRocks\n\nAsk for the reader role.\n\n"
        "## Grafana\n\nUse your org."
    )
    chunks = MarkdownChunker(max_chars=1000, overlap_chars=50).chunk(make_document(content))

    assert [chunk.heading for chunk in chunks] == ["Guide", "Guide > Access > StarRocks", "Guide > Grafana"]
    assert [chunk.chunk_index for chunk in chunks] == [0, 1, 2]
    assert chunks[1].content.startswith("Guide > Guide > Access > StarRocks\n\n")
    assert "Ask for the reader role." in chunks[1].content
    assert all(chunk.allowed_roles == ["all"] and chunk.url == "https://example/guide.md" for chunk in chunks)


def test_long_sections_are_split_with_overlap_and_size_limit() -> None:
    paragraphs = [f"Paragraph {number} " + "word " * 40 for number in range(10)]
    content = "# Long\n\n" + "\n\n".join(paragraphs)
    chunks = MarkdownChunker(max_chars=600, overlap_chars=100).chunk(make_document(content))

    assert len(chunks) > 1
    prefix_length = len("Guide > Long\n\n")
    assert all(len(chunk.content) - prefix_length <= 600 for chunk in chunks)
    # The second chunk starts with the tail of the first one.
    first_body = chunks[0].content[prefix_length:]
    second_body = chunks[1].content[prefix_length:]
    assert second_body.split("\n\n")[0] in first_body


def test_code_fences_are_not_split_and_hash_lines_inside_them_are_not_headings() -> None:
    content = "# Setup\n\n```bash\n# not a heading\nkubectl get pods\n\nkubectl logs app\n```\n\nDone."
    chunks = MarkdownChunker(max_chars=1000, overlap_chars=0).chunk(make_document(content))

    assert len(chunks) == 1
    assert "# not a heading\nkubectl get pods\n\nkubectl logs app" in chunks[0].content


def test_empty_document_has_no_chunks() -> None:
    assert MarkdownChunker(500, 50).chunk(make_document("# Title only\n\n")) == []


def test_overlap_must_be_smaller_than_chunk_size() -> None:
    with pytest.raises(ValueError):
        MarkdownChunker(max_chars=100, overlap_chars=100)


def test_document_hash_changes_when_roles_change() -> None:
    public = build_document("git:a.md", "git", "A", "u", "text", ["all"])
    restricted = build_document("git:a.md", "git", "A", "u", "text", ["Platform.Engineer"])
    assert public.content_hash != restricted.content_hash
