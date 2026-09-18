import asyncio
from pathlib import Path
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pymupdf
from pypdf import PdfReader

from .config import (
    OCR_PDF_MAX_PAGES,
    OCR_PDF_RENDER_DPI,
    OCR_TEXT_MAX_CHARS,
    OCR_TIMEOUT_SECONDS,
    OCR_URL,
)


def _pdf_text_layer(path: Path) -> list[str]:
    reader = PdfReader(path)
    return [(page.extract_text() or "").strip() for page in reader.pages]


def _render_pdf_page(path: Path, page_index: int) -> bytes:
    scale = OCR_PDF_RENDER_DPI / 72
    with pymupdf.open(path) as document:
        page = document.load_page(page_index)
        pixmap = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        return pixmap.tobytes("png")


def _response_lines(payload: Any) -> list[str]:
    if not isinstance(payload, dict):
        return []
    results = payload.get("results", [])
    if not isinstance(results, list):
        return []
    lines: list[str] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        value = str(item.get("text") or "").strip()
        if value:
            lines.append(value)
    return lines


async def _ocr_image_bytes(
    client: httpx.AsyncClient,
    *,
    name: str,
    content: bytes,
    content_type: str,
) -> str:
    response = await client.post(
        OCR_URL,
        files={"file": (name, content, content_type)},
        data={"profile": "general_text"},
    )
    response.raise_for_status()
    return "\n".join(_response_lines(response.json()))


async def _extract_pdf(
    path: Path,
    text_pages: list[str],
    progress: Callable[[int, int], Awaitable[None]] | None = None,
) -> str:
    page_count = len(text_pages)
    page_limit = min(page_count, OCR_PDF_MAX_PAGES)
    parts: list[str] = []
    processed_pages = 0
    truncated_by_chars = False
    async with httpx.AsyncClient(timeout=OCR_TIMEOUT_SECONDS) as client:
        for page_index in range(page_limit):
            if progress:
                await progress(page_index, page_limit)
            text = text_pages[page_index]
            if not text:
                image = await asyncio.to_thread(_render_pdf_page, path, page_index)
                text = await _ocr_image_bytes(
                    client,
                    name=f"page_{page_index + 1}.png",
                    content=image,
                    content_type="image/png",
                )
            if text:
                parts.append(f"## Страница {page_index + 1}\n\n{text}")
            processed_pages = page_index + 1
            if sum(len(part) for part in parts) >= OCR_TEXT_MAX_CHARS:
                truncated_by_chars = processed_pages < page_count
                break
        if progress:
            await progress(page_limit, page_limit)
    if page_count > processed_pages or truncated_by_chars:
        parts.append(
            f"## Ограничение OCR\n\nОбработано {processed_pages} из {page_count} страниц. "
            "Документ превысил настроенный предел OCR; результат неполный."
        )
    return "\n\n".join(parts)


async def extract_ocr(
    path: Path,
    progress: Callable[[int, int], Awaitable[None]] | None = None,
) -> str:
    if path.suffix.lower() == ".pdf":
        try:
            text_pages = await asyncio.to_thread(_pdf_text_layer, path)
        except Exception:
            with pymupdf.open(path) as document:
                text_pages = [""] * len(document)
        return await _extract_pdf(path, text_pages, progress)

    content = await asyncio.to_thread(path.read_bytes)
    async with httpx.AsyncClient(timeout=OCR_TIMEOUT_SECONDS) as client:
        if progress:
            await progress(0, 1)
        result = (
            await _ocr_image_bytes(
                client,
                name=path.name,
                content=content,
                content_type="application/octet-stream",
            )
        )[:OCR_TEXT_MAX_CHARS]
        if progress:
            await progress(1, 1)
        return result
