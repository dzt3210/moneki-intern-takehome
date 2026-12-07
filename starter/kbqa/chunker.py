"""把文档切成检索用的小块。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterator, Optional

from .loader import Document

#: 切块参数变了，索引缓存就必须失效，所以写进缓存键里。
CHUNKER_VERSION = "chunker-2"

MAX_CHARS = 420
OVERLAP_CHARS = 90
TABLE_ROWS_PER_CHUNK = 6

_HEADING = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_SEP = re.compile(r"^\s*\|[\s:|-]+\|\s*$")
_SENTENCE_END = re.compile(r"(?<=[。！？；!?;])")


@dataclass
class Chunk:
    doc_id: str
    chunk_id: str
    text: str
    """进索引与进提示词的文本，带标题路径前缀。"""
    source_text: str
    """文档里的原文片段，引用只能从这里取，保证逐字可核对。"""
    heading: str = ""
    kind: str = "text"
    table_header: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "doc_id": self.doc_id,
            "chunk_id": self.chunk_id,
            "text": self.text,
            "source_text": self.source_text,
            "heading": self.heading,
            "kind": self.kind,
            "table_header": self.table_header,
        }


def _blocks(text: str) -> Iterator[tuple[str, list[str]]]:
    """把正文切成 (类型, 行) 块：heading / table / paragraph。"""
    lines = text.splitlines()
    buffer: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if _HEADING.match(line):
            if buffer:
                yield "paragraph", buffer
                buffer = []
            yield "heading", [line]
            index += 1
            continue
        if _TABLE_ROW.match(line):
            if buffer:
                yield "paragraph", buffer
                buffer = []
            table: list[str] = []
            while index < len(lines) and _TABLE_ROW.match(lines[index]):
                table.append(lines[index])
                index += 1
            yield "table", table
            continue
        if not line.strip():
            if buffer:
                yield "paragraph", buffer
                buffer = []
            index += 1
            continue
        buffer.append(line)
        index += 1
    if buffer:
        yield "paragraph", buffer


def _split_row(row: str) -> list[str]:
    return [cell.strip() for cell in row.strip().strip("|").split("|")]


def _sentences(text: str) -> list[str]:
    parts = [part.strip() for part in _SENTENCE_END.split(text) if part.strip()]
    return parts or [text.strip()]


def _pack(paragraphs: list[str], limit: int = MAX_CHARS) -> list[str]:
    """把段落装进不超过 limit 的块，超长段落按句子再切，块之间留一点重叠。"""
    pieces: list[str] = []
    for paragraph in paragraphs:
        if len(paragraph) <= limit:
            pieces.append(paragraph)
            continue
        current = ""
        for sentence in _sentences(paragraph):
            if current and len(current) + len(sentence) > limit:
                pieces.append(current)
                current = current[-OVERLAP_CHARS:] if len(current) > OVERLAP_CHARS else current
                current = current + sentence
            else:
                current += sentence
        if current.strip():
            pieces.append(current)
    packed: list[str] = []
    current = ""
    for piece in pieces:
        if current and len(current) + len(piece) + 1 > limit:
            packed.append(current)
            current = piece
        else:
            current = (current + "\n" + piece) if current else piece
    if current.strip():
        packed.append(current)
    return packed


def chunk_document(document: Document) -> list[Chunk]:
    """一篇文档切成若干块，绝不丢尾巴。"""
    chunks: list[Chunk] = []
    heading_path: list[str] = []
    pending: list[str] = []
    counter = [0]

    def prefix() -> str:
        parts = [document.title] + heading_path
        return " > ".join(part for part in parts if part)

    def emit(source_text: str, kind: str, table_header: Optional[list[str]] = None) -> None:
        counter[0] += 1
        head = prefix()
        chunks.append(
            Chunk(
                doc_id=document.doc_id,
                chunk_id="%s#%d" % (document.doc_id, counter[0]),
                text=(head + "\n" + source_text) if head else source_text,
                source_text=source_text,
                heading=head,
                kind=kind,
                table_header=table_header or [],
            )
        )

    def flush() -> None:
        if not pending:
            return
        for piece in _pack(pending):
            emit(piece, "text")
        pending.clear()

    for kind, lines in _blocks(document.text):
        if kind == "heading":
            flush()
            match = _HEADING.match(lines[0])
            level = len(match.group(1))
            title = match.group(2)
            heading_path[:] = heading_path[: level - 1]
            while len(heading_path) < level - 1:
                heading_path.append("")
            heading_path.append(title)
            pending.append(title)
            continue
        if kind == "table":
            flush()
            header_rows = [row for row in lines[:2]]
            body_rows = lines[1:]
            header_cells: list[str] = []
            if len(lines) >= 2 and _TABLE_SEP.match(lines[1]):
                header_cells = _split_row(lines[0])
                body_rows = lines[2:]
            else:
                header_rows = []
            for start in range(0, len(body_rows), TABLE_ROWS_PER_CHUNK):
                window = body_rows[start : start + TABLE_ROWS_PER_CHUNK]
                text = "\n".join(header_rows + window) if header_rows else "\n".join(window)
                emit(text, "table", header_cells)
            continue
        pending.append("\n".join(lines))
    flush()
    if not chunks:
        emit(document.text.strip() or document.title, "text")
    return chunks


def chunk_documents(documents: list[Document]) -> list[Chunk]:
    chunks: list[Chunk] = []
    for document in documents:
        chunks.extend(chunk_document(document))
    return chunks
