"""Split Markdown documents into chunks that follow the heading structure."""

import re
from dataclasses import dataclass

from ai_gateway.models import Chunk, Document

HEADING_PATTERN = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
FENCE_PATTERN = re.compile(r"^\s*(```|~~~)")


@dataclass
class _Section:
    """Text under one heading path, for example 'Access > StarRocks'."""

    heading: str
    lines: list[str]


class MarkdownChunker:
    """Splits a document by headings, then packs paragraphs into chunks of at most max_chars.

    Fenced code blocks are kept whole where possible. Consecutive chunks of the same
    section share overlap_chars of text so an answer split across a boundary is still found.
    """

    def __init__(self, max_chars: int, overlap_chars: int) -> None:
        if overlap_chars >= max_chars:
            raise ValueError("overlap_chars must be smaller than max_chars")
        self._max_chars = max_chars
        self._overlap_chars = overlap_chars

    def chunk(self, document: Document) -> list[Chunk]:
        """Return the chunks of one document, numbered from 0."""
        chunks: list[Chunk] = []
        for section in self._split_sections(document.content):
            blocks = self._split_blocks(section.lines)
            for body in self._pack(blocks):
                chunks.append(
                    Chunk(
                        source_id=document.source_id,
                        source_type=document.source_type,
                        title=document.title,
                        url=document.url,
                        heading=section.heading,
                        chunk_index=len(chunks),
                        content=self._with_context(document.title, section.heading, body),
                        content_hash=document.content_hash,
                        allowed_roles=document.allowed_roles,
                    )
                )
        return chunks

    def _split_sections(self, content: str) -> list[_Section]:
        """Group lines under their heading path; headings inside code fences are ignored."""
        sections: list[_Section] = []
        heading_stack: list[str] = []
        current = _Section(heading="", lines=[])
        in_fence = False

        for line in content.splitlines():
            if FENCE_PATTERN.match(line):
                in_fence = not in_fence
            match = None if in_fence else HEADING_PATTERN.match(line)
            if match is None:
                current.lines.append(line)
                continue

            if any(text.strip() for text in current.lines):
                sections.append(current)
            level = len(match.group(1))
            heading_stack = heading_stack[: level - 1]
            heading_stack.append(match.group(2))
            current = _Section(heading=" > ".join(heading_stack), lines=[])

        if any(text.strip() for text in current.lines):
            sections.append(current)
        return sections

    @staticmethod
    def _split_blocks(lines: list[str]) -> list[str]:
        """Split section lines into paragraphs at blank lines, keeping fenced code blocks together."""
        blocks: list[str] = []
        current: list[str] = []
        in_fence = False

        for line in lines:
            if FENCE_PATTERN.match(line):
                in_fence = not in_fence
            if not line.strip() and not in_fence:
                if current:
                    blocks.append("\n".join(current))
                    current = []
                continue
            current.append(line)

        if current:
            blocks.append("\n".join(current))
        return blocks

    def _pack(self, blocks: list[str]) -> list[str]:
        """Combine blocks into chunk bodies no longer than max_chars, with overlap between them."""
        bodies: list[str] = []
        current = ""

        for block in self._limit_block_sizes(blocks):
            candidate = f"{current}\n\n{block}" if current else block
            if len(candidate) <= self._max_chars:
                current = candidate
                continue
            bodies.append(current)
            overlap = self._tail(current)
            current = f"{overlap}\n\n{block}" if overlap else block
            if len(current) > self._max_chars:
                current = block

        if current:
            bodies.append(current)
        return bodies

    def _limit_block_sizes(self, blocks: list[str]) -> list[str]:
        """Hard-split any single block longer than max_chars, preferring line breaks."""
        limited: list[str] = []
        for block in blocks:
            remaining = block
            while len(remaining) > self._max_chars:
                cut = remaining.rfind("\n", 0, self._max_chars)
                if cut <= 0:
                    cut = self._max_chars
                limited.append(remaining[:cut])
                remaining = remaining[cut:].lstrip("\n")
            if remaining:
                limited.append(remaining)
        return limited

    def _tail(self, text: str) -> str:
        """Return roughly the last overlap_chars of text, starting at a word boundary."""
        if self._overlap_chars == 0 or len(text) <= self._overlap_chars:
            return ""
        tail = text[-self._overlap_chars :]
        first_space = tail.find(" ")
        if first_space == -1:
            return tail
        return tail[first_space + 1 :]

    @staticmethod
    def _with_context(title: str, heading: str, body: str) -> str:
        """Prefix the chunk with its title and heading so it is understandable on its own."""
        location = f"{title} > {heading}" if heading else title
        return f"{location}\n\n{body}"
