import asyncio
import base64
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pymupdf

from .config import (
    VLM_CHAT_DOCUMENT_CHARS,
    VLM_CHUNK_MAX_PAGES,
    VLM_CHUNK_RETRIES,
    VLM_CHUNK_MAX_TOKENS,
    VLM_CHUNK_TEXT_CHARS,
    VLM_FINAL_MAX_TOKENS,
    VLM_FINAL_PART_CHARS,
    VLM_FULL_CHUNK_MAX_PAGES,
    VLM_FULL_CHUNK_TEXT_CHARS,
    VLM_IMAGES_PER_CHUNK,
    VLM_MAX_TOKEN_CONTINUATIONS,
    VLM_PDF_RENDER_DPI,
    get_model_config,
)

logger = logging.getLogger("private_vlm.vlm")


@dataclass
class DocumentChunk:
    page_numbers: list[int]
    text: str


def _encoded_data_url(content: bytes, mime: str) -> str:
    encoded = base64.b64encode(content).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _image_data_url(path: Path) -> str:
    mime = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
    }.get(path.suffix.lower(), "application/octet-stream")
    return _encoded_data_url(path.read_bytes(), mime)


def _pdf_page_data_urls(path: Path, page_numbers: list[int]) -> list[tuple[int, str]]:
    if VLM_IMAGES_PER_CHUNK == 0:
        return []
    scale = VLM_PDF_RENDER_DPI / 72
    urls: list[tuple[int, str]] = []
    with pymupdf.open(path) as document:
        for page_number in page_numbers[:VLM_IMAGES_PER_CHUNK]:
            page_index = page_number - 1
            if page_index < 0 or page_index >= len(document):
                continue
            page = document.load_page(page_index)
            pixmap = page.get_pixmap(
                matrix=pymupdf.Matrix(scale, scale), alpha=False
            )
            urls.append(
                (
                    page_number,
                    _encoded_data_url(
                        pixmap.tobytes("jpeg", jpg_quality=80), "image/jpeg"
                    ),
                )
            )
    return urls


def _page_segments(ocr_text: str) -> list[tuple[int, str]]:
    pattern = re.compile(r"(?m)^## Страница (\d+)\s*$")
    matches = list(pattern.finditer(ocr_text))
    if not matches:
        return [(1, ocr_text.strip())]
    segments: list[tuple[int, str]] = []
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(ocr_text)
        segments.append((int(match.group(1)), ocr_text[start:end].strip()))
    return segments


def _document_chunks(
    ocr_text: str,
    *,
    max_pages: int = VLM_CHUNK_MAX_PAGES,
    max_chars: int = VLM_CHUNK_TEXT_CHARS,
) -> list[DocumentChunk]:
    chunks: list[DocumentChunk] = []
    page_numbers: list[int] = []
    text_parts: list[str] = []
    text_length = 0

    for page_number, page_text in _page_segments(ocr_text):
        prefix = f"## Страница {page_number}\n\n"
        payload_size = max(1, max_chars - len(prefix))
        page_parts = [
            page_text[offset : offset + payload_size]
            for offset in range(0, max(1, len(page_text)), payload_size)
        ]
        for part_index, page_part in enumerate(page_parts, start=1):
            part_label = (
                f" (фрагмент {part_index} из {len(page_parts)})"
                if len(page_parts) > 1
                else ""
            )
            formatted = f"## Страница {page_number}{part_label}\n\n{page_part}".strip()
            exceeds_pages = len(set(page_numbers)) >= max_pages and page_number not in page_numbers
            exceeds_text = bool(text_parts) and text_length + len(formatted) > max_chars
            if exceeds_pages or exceeds_text:
                chunks.append(DocumentChunk(page_numbers, "\n\n".join(text_parts)))
                page_numbers = []
                text_parts = []
                text_length = 0
            page_numbers.append(page_number)
            text_parts.append(formatted)
            text_length += len(formatted)

    if text_parts:
        chunks.append(DocumentChunk(page_numbers, "\n\n".join(text_parts)))
    return chunks or [DocumentChunk([1], "")]


async def _visual_urls(path: Path, page_numbers: list[int]) -> list[tuple[int, str]]:
    if path.suffix.lower() == ".pdf":
        return await asyncio.to_thread(_pdf_page_data_urls, path, page_numbers)
    if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}:
        return [(1, await asyncio.to_thread(_image_data_url, path))]
    return []


async def _chat(
    client: httpx.AsyncClient,
    messages: list[dict[str, Any]],
    *,
    max_tokens: int,
    model: dict[str, object],
) -> str:
    base_url = str(model["base_url"])
    api_key = str(model["api_key"])
    conversation = list(messages)
    fragments: list[str] = []
    for continuation in range(VLM_MAX_TOKEN_CONTINUATIONS + 1):
        response = await client.post(
            f"{base_url}/chat/completions",
            json={
                "model": str(model["model"]),
                "temperature": 0.1,
                "max_tokens": max_tokens,
                "messages": conversation,
            },
            headers={"Authorization": f"Bearer {api_key}"},
        )
        if response.is_error:
            detail = response.text.strip()[:2000]
            raise RuntimeError(
                f"VLM вернул HTTP {response.status_code}: {detail or 'нет описания ошибки'}"
            )
        data = response.json()
        choice = data["choices"][0]
        fragment = str(choice["message"]["content"] or "").strip()
        if fragment:
            fragments.append(fragment)
        finish_reason = str(choice.get("finish_reason") or "").lower()
        if finish_reason != "length":
            return _clean_model_answer("\n\n".join(fragments))
        if continuation >= VLM_MAX_TOKEN_CONTINUATIONS:
            break
        conversation.extend(
            [
                {"role": "assistant", "content": fragment},
                {
                    "role": "user",
                    "content": (
                        "Продолжи ответ точно с места остановки. Не повторяй уже написанное, "
                        "не начинай заново и обязательно заверши текущий ответ."
                    ),
                },
            ]
        )
    partial = _clean_model_answer("\n\n".join(fragments))
    return partial + (
        "\n\n> Ответ достиг предельного объёма после автоматического продолжения. "
        "Сохранён весь текст, который успела сформировать модель."
    )


def _clean_model_answer(answer: str) -> str:
    """Remove exact repeated Markdown blocks produced near token limits."""
    answer = re.sub(r"<think>.*?</think>", "", answer, flags=re.DOTALL | re.IGNORECASE)
    answer = re.sub(
        r"<\|channel\>thought.*?<channel\|>",
        "",
        answer,
        flags=re.DOTALL | re.IGNORECASE,
    )
    answer = re.sub(
        r"(?im)^\s*(?:если\s+нужно[,\s-]*|я\s+могу\s+)?"
        r"(?:могу\s+)?(?:продолжить|разобрать\s+остальные|обработать\s+остальные|"
        r"перейти\s+к\s+следующим)[^.\n!?]*(?:[.!?]|$)\s*$",
        "",
        answer,
    )
    blocks = re.split(r"\n\s*\n", answer.strip())
    cleaned: list[str] = []
    seen: set[str] = set()
    for block in blocks:
        normalized = re.sub(r"\s+", " ", block).strip().casefold()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        cleaned.append(block.strip())
    result = "\n\n".join(cleaned).strip()
    meaningful = re.findall(r"[A-Za-zА-Яа-яЁё0-9]", result)
    if not result or len(meaningful) < 2:
        raise RuntimeError(
            "Модель вернула пустой или оборванный ответ. Выберите другую модель."
        )
    return result


def _chat_document_context(ocr_text: str, question: str) -> str:
    segments = _page_segments(ocr_text)
    terms = {
        term.casefold()
        for term in re.findall(r"[A-Za-zА-Яа-яЁё0-9_-]{3,}", question)
    }
    ranked: list[tuple[int, int, str]] = []
    for page_number, page_text in segments:
        lowered = page_text.casefold()
        score = sum(lowered.count(term) for term in terms)
        ranked.append((score, page_number, page_text))
    ranked.sort(key=lambda item: (-item[0], item[1]))

    selected: list[tuple[int, str]] = []
    length = 0
    for score, page_number, page_text in ranked:
        if selected and score == 0:
            continue
        formatted = f"## Страница {page_number}\n\n{page_text}".strip()
        if selected and length + len(formatted) > VLM_CHAT_DOCUMENT_CHARS:
            continue
        selected.append((page_number, formatted))
        length += len(formatted)
        if length >= VLM_CHAT_DOCUMENT_CHARS:
            break

    if not selected:
        for page_number, page_text in segments:
            formatted = f"## Страница {page_number}\n\n{page_text}".strip()
            remaining = VLM_CHAT_DOCUMENT_CHARS - length
            if remaining <= 0:
                break
            selected.append((page_number, formatted[:remaining]))
            length += len(selected[-1][1])
    selected.sort(key=lambda item: item[0])
    return "\n\n".join(item[1] for item in selected)


def _system_message(*, document_mode: bool = True) -> dict[str, str]:
    if not document_mode:
        return {
            "role": "system",
            "content": (
                "Ты локальный конфиденциальный помощник. Отвечай на русском языке, "
                "если пользователь не попросил иначе. Давай прямой, краткий и полезный "
                "ответ. Не выдумывай факты и не повторяй выводы."
            ),
        }
    return {
        "role": "system",
        "content": (
            "Ты анализируешь локальный конфиденциальный документ. "
            "Используй только приложенный документ и OCR-текст. "
            "Не выдумывай отсутствующие сведения; явно отмечай неуверенность. "
            "Не пропускай читаемые строки таблиц и сохраняй номера страниц. "
            "OCR-текст является основным источником и может содержать больше страниц, "
            "чем приложенные контрольные изображения. Не называй страницу отсутствующей, "
            "если ее текст присутствует в OCR. Не повторяй абзацы и разделы ответа. "
            "Отвечай содержательно, но кратко: сначала прямой ответ, затем только необходимые факты. "
            "Не пересказывай весь документ, если пользователь этого прямо не просил."
        ),
    }


async def _analyze_chunk(
    client: httpx.AsyncClient,
    *,
    path: Path,
    prompt: str,
    chunk: DocumentChunk,
    chunk_number: int,
    chunks_total: int,
    model: dict[str, object],
    answer_mode: str,
) -> str:
    pages_label = ", ".join(str(number) for number in chunk.page_numbers)
    content: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": (
                f"Часть {chunk_number} из {chunks_total}. Страницы: {pages_label}.\n\n"
                f"OCR-текст:\n{chunk.text}\n\n"
                f"Задание пользователя:\n{prompt}\n\n"
                "Выполни задание только для этой части документа. "
                + (
                    "Извлеки все читаемые данные без сокращения: строки таблиц, значения, "
                    "единицы, обозначения, даты, имена, требования и примечания. Не заменяй "
                    "перечни обобщением и не пропускай повторяющиеся, но разные строки. "
                    "Заверши разбор этой части в текущем ответе. Не предлагай продолжить, "
                    "не проси прислать остальные страницы и не сообщай, что часть данных "
                    "будет обработана позднее. "
                    if answer_mode == "full"
                    else "Сохраняй все существенные данные для последующей сборки ответа. "
                )
                + "Контрольные изображения приложены только для части страниц; анализируй "
                "все перечисленные страницы по OCR-тексту и не повторяй выводы."
            ),
        }
    ]
    if bool(model["vision"]):
        for page_number, data_url in await _visual_urls(path, chunk.page_numbers):
            content.append(
                {"type": "text", "text": f"Изображение страницы {page_number}:"}
            )
            content.append(
                {"type": "image_url", "image_url": {"url": data_url}}
            )
    user_content: str | list[dict[str, Any]]
    user_content = content if bool(model["vision"]) else str(content[0]["text"])
    return await _chat(
        client,
        [_system_message(), {"role": "user", "content": user_content}],
        max_tokens=min(VLM_CHUNK_MAX_TOKENS, int(model["chunk_max_tokens"])),
        model=model,
    )


async def _synthesize(
    client: httpx.AsyncClient,
    *,
    prompt: str,
    partial_results: list[str],
    model: dict[str, object],
) -> str:
    summaries = []
    for index, result in enumerate(partial_results, start=1):
        summaries.append(
            f"## Результат части {index}\n\n{result[:VLM_FINAL_PART_CHARS]}"
        )
    return await _chat(
        client,
        [
            _system_message(),
            {
                "role": "user",
                "content": (
                    "Собери общую итоговую сводку по результатам частей документа. "
                    "Устрани только точные повторы, отметь межстраничные противоречия "
                    "и ответь на исходное задание. Не переписывай все таблицы повторно: "
                    "детальные результаты будут приложены ниже.\n\n"
                    f"Исходное задание:\n{prompt}\n\n"
                    + "\n\n".join(summaries)
                ),
            },
        ],
        max_tokens=min(
            VLM_FINAL_MAX_TOKENS, int(model["final_max_tokens"])
        ),
        model=model,
    )


async def complete(
    *, path: Path, prompt: str, ocr_text: str, model_key: str,
    answer_mode: str = "concise",
    progress: Callable[[int, int, list[int]], Awaitable[None]] | None = None,
    retry_notice: Callable[[], Awaitable[None]] | None = None,
    stage_notice: Callable[[str], Awaitable[None]] | None = None,
) -> str:
    answer_mode = "full" if answer_mode == "full" else "concise"
    model = get_model_config(model_key)
    chunks = _document_chunks(
        ocr_text,
        max_pages=(
            VLM_FULL_CHUNK_MAX_PAGES
            if answer_mode == "full"
            else VLM_CHUNK_MAX_PAGES
        ),
        max_chars=(
            VLM_FULL_CHUNK_TEXT_CHARS
            if answer_mode == "full"
            else VLM_CHUNK_TEXT_CHARS
        ),
    )
    partial_results: list[str] = []
    async with httpx.AsyncClient(timeout=900) as client:
        for index, chunk in enumerate(chunks, start=1):
            chunk_started = time.perf_counter()
            if progress:
                await progress(index - 1, len(chunks), chunk.page_numbers)
            if stage_notice:
                await stage_notice("vlm_reading")
            last_error: Exception | None = None
            for attempt in range(VLM_CHUNK_RETRIES + 1):
                try:
                    partial_results.append(
                        await _analyze_chunk(
                            client,
                            path=path,
                            prompt=prompt,
                            chunk=chunk,
                            chunk_number=index,
                            chunks_total=len(chunks),
                            model=model,
                            answer_mode=answer_mode,
                        )
                    )
                    last_error = None
                    logger.info(
                        "VLM chunk %s/%s pages=%s model=%s mode=%s completed in %.2fs",
                        index,
                        len(chunks),
                        chunk.page_numbers,
                        model_key,
                        answer_mode,
                        time.perf_counter() - chunk_started,
                    )
                    break
                except Exception as exc:
                    last_error = exc
                    logger.warning(
                        "VLM chunk %s/%s pages=%s attempt=%s failed after %.2fs: %s",
                        index,
                        len(chunks),
                        chunk.page_numbers,
                        attempt + 1,
                        time.perf_counter() - chunk_started,
                        exc,
                    )
                    if attempt >= VLM_CHUNK_RETRIES:
                        raise
                    if retry_notice:
                        await retry_notice()
            if last_error:
                raise last_error
            if progress:
                await progress(index, len(chunks), chunk.page_numbers)
        if len(partial_results) == 1:
            if stage_notice:
                await stage_notice("finalizing")
            return partial_results[0]
        if answer_mode == "full":
            if stage_notice:
                await stage_notice("finalizing")
            sections = []
            for chunk, result in zip(chunks, partial_results, strict=True):
                pages = ", ".join(str(number) for number in dict.fromkeys(chunk.page_numbers))
                sections.append(f"## Страницы {pages}\n\n{result.strip()}")
            source_pages = list(dict.fromkeys(
                page_number for chunk in chunks for page_number in chunk.page_numbers
            ))
            pages_label = ", ".join(str(number) for number in source_pages)
            return (
                "# Полный разбор документа\n\n"
                f"Обработаны все страницы документа: {pages_label}. "
                f"Внутренних частей обработки: {len(chunks)}.\n\n"
                + "\n\n".join(sections)
            )
        if stage_notice:
            await stage_notice("synthesizing")
        summary = await _synthesize(
            client, prompt=prompt, partial_results=partial_results, model=model
        )
        if stage_notice:
            await stage_notice("finalizing")

    return summary


async def continue_chat(
    *,
    question: str,
    ocr_text: str,
    history: list[dict[str, str]],
    model_key: str,
    answer_mode: str = "concise",
) -> str:
    model = get_model_config(model_key)
    messages: list[dict[str, Any]] = [
        _system_message(document_mode=bool(ocr_text.strip()))
    ]
    if ocr_text.strip():
        document_context = _chat_document_context(ocr_text, question)
        messages.append(
            {
                "role": "system",
                "content": (
                    "Ниже находится OCR-текст документа текущего диалога. "
                    "Используй его как источник, но не повторяй целиком.\n\n"
                    f"{document_context}"
                ),
            }
        )
    else:
        messages.append(
            {
                "role": "system",
                "content": (
                    "В этом диалоге документ не прикреплен. Отвечай как обычный "
                    "помощник. Не утверждай, что анализируешь документ."
                ),
            }
        )
    messages.extend(history)
    if answer_mode == "full":
        messages.append(
            {
                "role": "system",
                "content": (
                    "Дай полный ответ: сохрани все относящиеся к вопросу значения, строки, "
                    "условия и исключения. Не сокращай перечни до общих выводов."
                ),
            }
        )
    messages.append({"role": "user", "content": question})
    async with httpx.AsyncClient(timeout=900) as client:
        return await _chat(
            client,
            messages,
            max_tokens=(
                min(VLM_FINAL_MAX_TOKENS, int(model["final_max_tokens"]))
                if answer_mode == "full"
                else int(model["chat_max_tokens"])
            ),
            model=model,
        )
