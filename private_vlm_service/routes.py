import asyncio
import html
import json
import re
import secrets
import time
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pymupdf
from docx import Document
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .auth import (
    allowed_email,
    consume_login,
    create_login,
    current_user,
    revoke_session,
    send_login_email,
)
from .config import (
    ACTIVE_USER_MINUTES,
    ALLOWED_EMAIL_DOMAINS,
    ALLOWED_EXTENSIONS,
    AUTH_COOKIE,
    AUTH_COOKIE_SECURE,
    AUTH_PUBLIC_BASE_URL,
    MAX_UPLOAD_MB,
    MODEL_REGISTRY,
    PROMPT_DEFINITIONS,
    SESSION_HOURS,
    SYSTEM_PROMPTS,
    UPLOAD_DIR,
    VLM_CHAT_HISTORY_ITEM_CHARS,
    VLM_CHAT_HISTORY_MESSAGES,
    VLM_CLOUD_MAX_IN_FLIGHT,
    VLM_DEFAULT_MODEL,
    VLM_JOB_MAX_ATTEMPTS,
    VLM_OCR_MAX_IN_FLIGHT,
    get_model_config,
    model_label,
)
from .db import SessionLocal, session
from .models import Conversation, Message, Session, utc_now
from .ocr import extract_ocr
from .vlm import complete, continue_chat

router = APIRouter()
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.globals["model_label"] = model_label
templates.env.globals["model_is_cloud"] = lambda key: bool(
    MODEL_REGISTRY.get(key or "", {}).get("cloud", False)
)
templates.env.globals["model_data_label"] = lambda key: (
    "общедоступная модель"
    if MODEL_REGISTRY.get(key or "", {}).get("cloud", False)
    else "конфиденциальные данные"
)


def _e(value: object) -> str:
    return html.escape(str(value or ""), quote=True)


def _result_metadata(row: Message) -> list[tuple[str, str]]:
    return [
        ("Модель", model_label(row.model_key)),
        ("Режим", "Полное извлечение" if row.answer_mode == "full" else "Краткий ответ"),
        ("Время", _format_duration(row.processing_seconds) if row.processing_seconds is not None else "Не измерено"),
        ("Страниц", f"файл: {row.source_pages or '—'}, OCR: {row.ocr_pages or '—'}, VLM: {row.processed_pages or '—'}"),
    ]


def _add_inline_markdown(paragraph, value: str) -> None:
    parts = re.split(r"(\*\*.+?\*\*|`.+?`)", value)
    for part in parts:
        if part.startswith("**") and part.endswith("**"):
            run = paragraph.add_run(part[2:-2])
            run.bold = True
        elif part.startswith("`") and part.endswith("`"):
            run = paragraph.add_run(part[1:-1])
            run.font.name = "Consolas"
        else:
            paragraph.add_run(part.replace("__", ""))


def _table_cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _is_table_separator(line: str) -> bool:
    cells = _table_cells(line)
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells)


def _add_markdown_to_docx(document: Document, content: str) -> None:
    lines = content.replace("\r\n", "\n").split("\n")
    index = 0
    paragraph_lines: list[str] = []

    def flush_paragraph() -> None:
        if not paragraph_lines:
            return
        paragraph = document.add_paragraph()
        _add_inline_markdown(paragraph, " ".join(paragraph_lines).strip())
        paragraph_lines.clear()

    while index < len(lines):
        line = lines[index].rstrip()
        stripped = line.strip()
        if not stripped:
            flush_paragraph()
            index += 1
            continue
        heading = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if heading:
            flush_paragraph()
            paragraph = document.add_heading(level=min(len(heading.group(1)) + 1, 4))
            _add_inline_markdown(paragraph, heading.group(2))
            index += 1
            continue
        if (
            "|" in stripped
            and index + 1 < len(lines)
            and _is_table_separator(lines[index + 1].strip())
        ):
            flush_paragraph()
            rows = [_table_cells(stripped)]
            index += 2
            while index < len(lines) and "|" in lines[index] and lines[index].strip():
                rows.append(_table_cells(lines[index]))
                index += 1
            column_count = max(len(row) for row in rows)
            table = document.add_table(rows=len(rows), cols=column_count)
            table.style = "Table Grid"
            for row_index, values in enumerate(rows):
                for column_index, value in enumerate(values):
                    cell_paragraph = table.cell(row_index, column_index).paragraphs[0]
                    _add_inline_markdown(cell_paragraph, value)
                    if row_index == 0:
                        for run in cell_paragraph.runs:
                            run.bold = True
            continue
        bullet = re.match(r"^(\s*)[-*+]\s+(.+)$", line)
        ordered = re.match(r"^(\s*)\d+[.)]\s+(.+)$", line)
        if bullet or ordered:
            flush_paragraph()
            match = bullet or ordered
            assert match is not None
            level = min(len(match.group(1).expandtabs(2)) // 2, 2)
            base_style = "List Bullet" if bullet else "List Number"
            style = base_style if level == 0 else f"{base_style} {level + 1}"
            paragraph = document.add_paragraph(style=style)
            _add_inline_markdown(paragraph, match.group(2))
            index += 1
            continue
        paragraph_lines.append(stripped)
        index += 1
    flush_paragraph()


def _inline_markdown_html(value: str) -> str:
    escaped = html.escape(value)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"`(.+?)`", r"<code>\1</code>", escaped)
    return escaped


def _markdown_html(content: str) -> str:
    output: list[str] = []
    list_type: str | None = None
    lines = content.replace("\r\n", "\n").split("\n")
    index = 0
    while index < len(lines):
        stripped = lines[index].strip()
        if not stripped:
            if list_type:
                output.append(f"</{list_type}>")
                list_type = None
            index += 1
            continue
        heading = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if heading:
            if list_type:
                output.append(f"</{list_type}>")
                list_type = None
            level = min(len(heading.group(1)) + 1, 4)
            output.append(f"<h{level}>{_inline_markdown_html(heading.group(2))}</h{level}>")
            index += 1
            continue
        if "|" in stripped and index + 1 < len(lines) and _is_table_separator(lines[index + 1].strip()):
            if list_type:
                output.append(f"</{list_type}>")
                list_type = None
            rows = [_table_cells(stripped)]
            index += 2
            while index < len(lines) and "|" in lines[index] and lines[index].strip():
                rows.append(_table_cells(lines[index]))
                index += 1
            output.append("<table><thead><tr>" + "".join(f"<th>{_inline_markdown_html(cell)}</th>" for cell in rows[0]) + "</tr></thead><tbody>")
            for row in rows[1:]:
                output.append("<tr>" + "".join(f"<td>{_inline_markdown_html(cell)}</td>" for cell in row) + "</tr>")
            output.append("</tbody></table>")
            continue
        bullet = re.match(r"^[-*+]\s+(.+)$", stripped)
        ordered = re.match(r"^\d+[.)]\s+(.+)$", stripped)
        if bullet or ordered:
            wanted = "ul" if bullet else "ol"
            if list_type != wanted:
                if list_type:
                    output.append(f"</{list_type}>")
                output.append(f"<{wanted}>")
                list_type = wanted
            match = bullet or ordered
            assert match is not None
            output.append(f"<li>{_inline_markdown_html(match.group(1))}</li>")
        else:
            if list_type:
                output.append(f"</{list_type}>")
                list_type = None
            output.append(f"<p>{_inline_markdown_html(stripped)}</p>")
        index += 1
    if list_type:
        output.append(f"</{list_type}>")
    return "".join(output)


templates.env.globals["render_markdown"] = _markdown_html


def _docx_result(row: Message) -> bytes:
    document = Document()
    document.core_properties.title = "Результат Private VLM"
    document.add_heading("Результат Private VLM", level=1)
    metadata = document.add_table(rows=0, cols=2)
    metadata.style = "Light Shading Accent 1"
    for label, value in _result_metadata(row):
        cells = metadata.add_row().cells
        cells[0].text = label
        cells[1].text = value
        cells[0].paragraphs[0].runs[0].bold = True
    document.add_heading("Ответ", level=2)
    _add_markdown_to_docx(document, row.content)
    section = document.sections[0]
    section.footer.paragraphs[0].text = "Private VLM · локальная обработка документов"
    stream = BytesIO()
    document.save(stream)
    return stream.getvalue()


def _pdf_result(row: Message) -> bytes:
    document = pymupdf.open()
    metadata = "<br>".join(
        f"<b>{html.escape(label)}:</b> {html.escape(value)}"
        for label, value in _result_metadata(row)
    )
    source_blocks = row.content.split("\n\n") or [row.content]
    pages: list[str] = []
    current: list[str] = []
    current_size = 0
    for source_block in source_blocks:
        if current and current_size + len(source_block) > 4200:
            pages.append("\n\n".join(current))
            current, current_size = [], 0
        current.append(source_block)
        current_size += len(source_block)
    if current:
        pages.append("\n\n".join(current))
    blocks = [_markdown_html(block) for block in pages]
    for index, block in enumerate(blocks):
        page = document.new_page(width=595, height=842)
        heading = f"<h1>Результат Private VLM</h1><p>{metadata}</p>" if index == 0 else ""
        page.insert_htmlbox(
            pymupdf.Rect(36, 36, 559, 806),
            f"<html><head><style>body{{font-family:sans-serif;font-size:10pt;color:#172033}}h1{{color:#0e7490}}h2,h3,h4{{margin-top:14px}}p,li{{line-height:1.45}}table{{border-collapse:collapse;width:100%;margin:8px 0}}th,td{{border:1px solid #94a3b8;padding:5px}}th{{background:#e2e8f0;text-align:left}}code{{font-family:monospace;background:#f1f5f9}}</style></head><body>{heading}{block}</body></html>",
        )
    return document.tobytes(garbage=4, deflate=True)


def _format_duration(seconds: float) -> str:
    if seconds < 60:
        return f"{seconds:.1f} с"
    minutes, remainder = divmod(seconds, 60)
    if minutes < 60:
        return f"{int(minutes)} мин {remainder:.1f} с"
    hours, minutes = divmod(int(minutes), 60)
    return f"{hours} ч {minutes} мин {remainder:.1f} с"


def _asks_for_processing_time(question: str) -> bool:
    normalized = question.casefold().replace("ё", "е")
    return any(
        phrase in normalized
        for phrase in (
            "сколько времени",
            "за какое время",
            "как долго",
            "время обработки",
            "сколько обрабатывал",
            "сколько заняла обработка",
        )
    )


async def _active_users(db: AsyncSession) -> int:
    cutoff = utc_now() - timedelta(minutes=ACTIVE_USER_MINUTES)
    return int(
        (
            await db.execute(
                select(func.count(distinct(Session.email))).where(
                    Session.last_seen >= cutoff,
                    Session.expires_at > utc_now(),
                )
            )
        ).scalar_one()
        or 0
    )


async def _conversations_for(
    db: AsyncSession, email: str, query: str = ""
) -> list[Conversation]:
    statement = select(Conversation).where(Conversation.email == email)
    if query.strip():
        statement = statement.where(Conversation.title.ilike(f"%{query.strip()}%"))
    return list(
        (await db.execute(statement.order_by(Conversation.created_at.desc())))
        .scalars()
        .all()
    )


class JobCancelled(Exception):
    pass


async def _check_cancel(db: AsyncSession, message: Message) -> None:
    await db.refresh(message)
    if message.cancel_requested:
        raise JobCancelled()


async def _process_document_ocr(message_id: str, path: Path) -> None:
    async with SessionLocal() as db:
        message = await db.get(Message, message_id)
        if not message or message.status != "processing":
            return
        if message.started_at is None:
            message.started_at = utc_now()
        message.stage = "ocr"
        await db.commit()

        async def ocr_progress(current: int, total: int) -> None:
            await _check_cancel(db, message)
            message.progress_current = current
            message.progress_total = total
            message.source_pages = total
            await db.commit()

        ocr_text = await extract_ocr(path, ocr_progress)
        await _check_cancel(db, message)
        if "## Ограничение OCR" in ocr_text:
            raise RuntimeError(
                "OCR обработал не все страницы. Increase "
                "OCR_PDF_MAX_PAGES or OCR_TEXT_MAX_CHARS and retry."
            )
        page_numbers = {
            int(value)
            for value in re.findall(r"(?m)^## Страница (\d+)\s*$", ocr_text)
        }
        message.ocr_pages = len(page_numbers) or message.source_pages or 1
        if message.source_pages is None:
            message.source_pages = message.ocr_pages
        conversation_row = await db.get(Conversation, message.conversation_id)
        if conversation_row:
            conversation_row.document_path = str(path)
            conversation_row.ocr_text = ocr_text
            conversation_row.model_key = message.model_key
        message.status = "pending"
        message.stage = "model_queued"
        message.progress_current = 0
        message.progress_total = 0
        message.error = None
        await db.commit()


async def _process(
    message_id: str, path: Path, prompt: str, model_key: str, answer_mode: str
) -> None:
    started_at = time.perf_counter()
    async with SessionLocal() as db:
        message = await db.get(Message, message_id)
        if not message or message.status not in {"pending", "processing"}:
            return
        message.status = "processing"
        message.stage = "vlm"
        if message.started_at is None:
            message.started_at = utc_now()
        await db.commit()
        try:
            conversation_row = await db.get(Conversation, message.conversation_id)

            if conversation_row and conversation_row.ocr_text:
                ocr_text = conversation_row.ocr_text
                message.stage = "vlm"
            else:
                raise RuntimeError(
                    "OCR text is missing. Return the document to the OCR queue."
                )
            message.ocr_pages = len(set(
                int(value) for value in re.findall(r"(?m)^## Страница (\d+)", ocr_text)
            )) or 1
            if message.source_pages is None:
                message.source_pages = message.ocr_pages
            if "## Ограничение OCR" in ocr_text:
                raise RuntimeError(
                    "OCR обработал не все страницы или превысил лимит текста. "
                    "Увеличьте OCR_PDF_MAX_PAGES/OCR_TEXT_MAX_CHARS и повторите задание."
                )
            if conversation_row:
                conversation_row.document_path = str(path)
                conversation_row.ocr_text = ocr_text
                conversation_row.model_key = model_key
            message.stage = "vlm"
            await db.commit()

            processed_page_numbers: set[int] = set()

            async def vlm_progress(current: int, total: int, pages: list[int]) -> None:
                await _check_cancel(db, message)
                if current:
                    processed_page_numbers.update(pages)
                message.stage = "vlm"
                message.progress_current = current
                message.progress_total = total
                message.processed_pages = len(processed_page_numbers)
                await db.commit()

            async def retry_notice() -> None:
                message.retry_count += 1
                await db.commit()

            async def stage_notice(stage: str) -> None:
                await _check_cancel(db, message)
                message.stage = stage
                await db.commit()

            answer = await complete(
                path=path,
                prompt=prompt,
                ocr_text=ocr_text,
                model_key=model_key,
                answer_mode=answer_mode,
                progress=vlm_progress,
                retry_notice=retry_notice,
                stage_notice=stage_notice,
            )
            await _check_cancel(db, message)
            message.content = answer
            message.stage = "finalizing"
            await db.commit()
            # HTMX polls every two seconds. Keep the final state visible long
            # enough to avoid an abrupt jump from analysis to download.
            await asyncio.sleep(2)
            await _check_cancel(db, message)
            message.status = "completed"
            message.stage = "completed"
            message.completed_at = utc_now()
            if conversation_row:
                conversation_row.document_path = str(path)
                conversation_row.ocr_text = ocr_text
                conversation_row.model_key = model_key
            if message.ocr_pages and message.processed_pages != message.ocr_pages:
                message.error = (
                    f"Контроль полноты: OCR-страниц {message.ocr_pages}, "
                    f"обработано моделью {message.processed_pages or 0}."
                )
        except JobCancelled:
            message.status = "cancelled"
            message.stage = "cancelled"
            message.content = "Обработка отменена пользователем."
            message.completed_at = utc_now()
        except Exception as exc:
            message.status = "failed"
            message.stage = "failed"
            message.error = str(exc)[:2000]
            message.content = "Обработка не выполнена. Проверьте настройки локальных OCR/VLM endpoint’ов."
            message.completed_at = utc_now()
        if message.started_at:
            message.processing_seconds = max(
                0.0, (utc_now() - message.started_at).total_seconds()
            )
        else:
            message.processing_seconds = time.perf_counter() - started_at
        await db.commit()


async def _process_chat(
    message_id: str, user_message_id: str, question: str, model_key: str,
    answer_mode: str,
) -> None:
    started_at = time.perf_counter()
    async with SessionLocal() as db:
        message = await db.get(Message, message_id)
        if not message or message.status not in {"pending", "processing"}:
            return
        message.status = "processing"
        message.stage = "chat"
        message.started_at = utc_now()
        await db.commit()
        try:
            await _check_cancel(db, message)
            conversation_row = await db.get(Conversation, message.conversation_id)
            if not conversation_row:
                raise RuntimeError("Диалог не найден")
            if _asks_for_processing_time(question):
                duration_row = (
                    await db.execute(
                        select(Message)
                        .where(
                            Message.conversation_id == message.conversation_id,
                            Message.email == message.email,
                            Message.role == "assistant",
                            Message.status == "completed",
                            Message.processing_seconds.is_not(None),
                            Message.prompt_mode != "chat",
                        )
                        .order_by(Message.created_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if duration_row and duration_row.processing_seconds is not None:
                    message.content = (
                        "Полная обработка последнего документа заняла "
                        f"{_format_duration(duration_row.processing_seconds)}. "
                        "Это фактическое время OCR и работы модели."
                    )
                else:
                    message.content = "Для этого диалога фактическое время обработки документа не сохранено."
                message.status = "completed"
                message.processing_seconds = time.perf_counter() - started_at
                await db.commit()
                return
            ocr_text = conversation_row.ocr_text or ""
            if not conversation_row.document_path:
                latest_file = (
                    await db.execute(
                        select(Message)
                        .where(
                            Message.conversation_id == message.conversation_id,
                            Message.email == message.email,
                            Message.file_path.is_not(None),
                        )
                        .order_by(Message.created_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if latest_file and latest_file.file_path:
                    conversation_row.document_path = latest_file.file_path
            if not ocr_text and conversation_row.document_path:
                ocr_text = await extract_ocr(Path(conversation_row.document_path))
                conversation_row.ocr_text = ocr_text
            rows = (
                await db.execute(
                    select(Message)
                    .where(
                        Message.conversation_id == message.conversation_id,
                        Message.email == message.email,
                        Message.status == "completed",
                        Message.id != user_message_id,
                    )
                    .order_by(Message.created_at.desc())
                    .limit(VLM_CHAT_HISTORY_MESSAGES)
                )
            ).scalars().all()
            history = [
                {
                    "role": row.role,
                    "content": row.content[-VLM_CHAT_HISTORY_ITEM_CHARS:],
                }
                for row in reversed(rows)
                if row.content.strip()
            ]
            message.content = await continue_chat(
                question=question,
                ocr_text=ocr_text,
                history=history,
                model_key=model_key,
                answer_mode=answer_mode,
            )
            message.status = "completed"
            message.stage = "completed"
            message.completed_at = utc_now()
            conversation_row.model_key = model_key
        except JobCancelled:
            message.status = "cancelled"
            message.stage = "cancelled"
            message.content = "Запрос отменен пользователем."
            message.completed_at = utc_now()
        except Exception as exc:
            message.status = "failed"
            message.stage = "failed"
            message.error = str(exc)[:2000]
            message.content = "Не удалось получить ответ на вопрос."
            message.completed_at = utc_now()
        message.processing_seconds = time.perf_counter() - started_at
        await db.commit()


@router.get("/", response_class=HTMLResponse)
async def index(request: Request, q: str = "", email: str = Depends(current_user), db: AsyncSession = Depends(session)) -> HTMLResponse:
    conversations = await _conversations_for(db, email, q)
    return templates.TemplateResponse(request=request, name="chat.html", context={"email": email, "conversations": conversations, "prompts": PROMPT_DEFINITIONS, "models": MODEL_REGISTRY, "default_model": VLM_DEFAULT_MODEL, "messages": [], "active_id": "", "active_conversation": None, "active_users": await _active_users(db), "search_query": q})


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request=request, name="login.html", context={"domains": sorted(ALLOWED_EMAIL_DOMAINS) if ALLOWED_EMAIL_DOMAINS else []})


@router.post("/login", response_class=HTMLResponse)
async def request_login(request: Request, email: str = Form(...), db: AsyncSession = Depends(session)) -> HTMLResponse:
    email = email.strip().lower()
    if not allowed_email(email) or "@" not in email:
        return HTMLResponse('<p class="error">Эта почта не разрешена.</p>', status_code=400)
    token = await create_login(db, email)
    verify_path = request.url_for("verify").path
    verify_base = AUTH_PUBLIC_BASE_URL or str(request.base_url).rstrip("/")
    url = f"{verify_base}{verify_path}?token={token}"
    try:
        await asyncio.to_thread(send_login_email, email, url)
    except Exception:
        return HTMLResponse(
            '<p class="error">Не удалось отправить письмо. Повторите попытку позже.</p>',
            status_code=500,
        )
    return HTMLResponse('<p class="success">Ссылка для входа отправлена на почту.</p>')


@router.get("/verify", name="verify")
async def verify(token: str, db: AsyncSession = Depends(session)) -> RedirectResponse:
    result = await consume_login(db, token)
    if not result:
        return RedirectResponse("/login?error=invalid", status_code=303)
    _email, raw_session = result
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(
        AUTH_COOKIE,
        raw_session,
        httponly=True,
        secure=AUTH_COOKIE_SECURE,
        samesite="lax",
        max_age=SESSION_HOURS * 3600,
        path="/",
    )
    return response


@router.post("/logout")
async def logout(request: Request, db: AsyncSession = Depends(session)) -> RedirectResponse:
    await revoke_session(db, request.cookies.get(AUTH_COOKIE))
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(AUTH_COOKIE, path="/")
    return response


@router.get("/conversation/{conversation_id}", response_class=HTMLResponse)
async def conversation(request: Request, conversation_id: str, q: str = "", email: str = Depends(current_user), db: AsyncSession = Depends(session)) -> HTMLResponse:
    conversation_row = await db.get(Conversation, conversation_id)
    if not conversation_row or conversation_row.email != email:
        raise HTTPException(404, "Диалог не найден")
    messages = (await db.execute(select(Message).where(Message.conversation_id == conversation_id, Message.email == email).order_by(Message.created_at))).scalars().all()
    conversations = await _conversations_for(db, email, q)
    return templates.TemplateResponse(request=request, name="chat.html", context={"email": email, "conversations": conversations, "prompts": PROMPT_DEFINITIONS, "models": MODEL_REGISTRY, "default_model": conversation_row.model_key or VLM_DEFAULT_MODEL, "messages": messages, "active_id": conversation_id, "active_conversation": conversation_row, "active_users": await _active_users(db), "search_query": q})


@router.post("/conversation/{conversation_id}/rename")
async def rename_conversation(
    conversation_id: str,
    title: str = Form(...),
    email: str = Depends(current_user),
    db: AsyncSession = Depends(session),
) -> RedirectResponse:
    row = await _require_conversation(db, conversation_id, email)
    title = title.strip()[:255]
    if not title:
        raise HTTPException(400, "Название не может быть пустым")
    row.title = title
    await db.commit()
    return RedirectResponse(f"/conversation/{conversation_id}", status_code=303)


@router.post("/conversation/{conversation_id}/delete")
async def delete_conversation(
    conversation_id: str,
    email: str = Depends(current_user),
    db: AsyncSession = Depends(session),
) -> RedirectResponse:
    row = await _require_conversation(db, conversation_id, email)
    message_paths = (
        await db.execute(
            select(Message.file_path).where(
                Message.conversation_id == conversation_id,
                Message.email == email,
                Message.file_path.is_not(None),
            )
        )
    ).scalars().all()
    await db.execute(delete(Message).where(Message.conversation_id == conversation_id))
    await db.delete(row)
    await db.commit()
    upload_root = UPLOAD_DIR.resolve()
    for raw_path in set(message_paths):
        path = Path(raw_path).resolve()
        if upload_root in path.parents and path.is_file():
            path.unlink(missing_ok=True)
            try:
                path.parent.rmdir()
            except OSError:
                pass
    return RedirectResponse("/", status_code=303)


def _selected_prompt(prompt_mode: str, prompt: str) -> str:
    if prompt_mode == "custom":
        return prompt.strip()
    selected = SYSTEM_PROMPTS.get(prompt_mode, "")
    if prompt.strip():
        selected += f"\n\nДополнительное указание пользователя:\n{prompt.strip()}"
    return selected


async def _require_conversation(
    db: AsyncSession, conversation_id: str, email: str
) -> Conversation:
    row = await db.get(Conversation, conversation_id)
    if not row or row.email != email:
        raise HTTPException(404, "Диалог не найден")
    return row


@router.post("/conversation/{conversation_id}/reanalyze")
async def reanalyze_conversation(
    conversation_id: str,
    prompt_mode: str = Form("document"),
    prompt: str = Form(""),
    model_key: str = Form("qwen3_vl_8b"),
    answer_mode: str = Form("concise"),
    output_format: str = Form("chat"),
    cloud_confirm: str = Form(""),
    email: str = Depends(current_user),
    db: AsyncSession = Depends(session),
) -> RedirectResponse:
    conversation_row = await _require_conversation(db, conversation_id, email)
    if not conversation_row.document_path or not conversation_row.ocr_text:
        raise HTTPException(409, "В диалоге нет готового документа для повторного анализа")
    selected_model = get_model_config(model_key)
    if bool(selected_model["cloud"]) and cloud_confirm != "yes":
        raise HTTPException(400, "Подтвердите передачу OCR-текста в DeepSeek")
    if answer_mode not in {"concise", "full"}:
        raise HTTPException(400, "Неизвестный режим ответа")
    if output_format not in {"chat", "txt", "md", "json", "docx", "pdf"}:
        raise HTTPException(400, "Неизвестный формат результата")
    selected_prompt = _selected_prompt(prompt_mode, prompt)
    if not selected_prompt:
        raise HTTPException(400, "Введите промпт")
    db.add(Message(
        conversation_id=conversation_id, email=email, role="user",
        content=prompt or selected_prompt, prompt_mode=prompt_mode,
        model_key=model_key, answer_mode=answer_mode, output_format=output_format,
        file_name=conversation_row.title, status="completed",
    ))
    db.add(Message(
        conversation_id=conversation_id, email=email, role="assistant",
        content="Повторный анализ добавлен в очередь…", prompt_mode=prompt_mode,
        model_key=model_key, answer_mode=answer_mode, output_format=output_format,
        file_name=conversation_row.title, file_path=conversation_row.document_path,
        job_type="reanalyze", request_prompt=selected_prompt, stage="queued",
        status="pending",
    ))
    await db.commit()
    return RedirectResponse(f"/conversation/{conversation_id}", status_code=303)


@router.post("/conversation/{conversation_id}/compare")
async def compare_models(
    conversation_id: str,
    prompt: str = Form(""),
    model_a: str = Form("qwen3_vl_8b"),
    model_b: str = Form("qwen3_4b"),
    cloud_confirm: str = Form(""),
    email: str = Depends(current_user),
    db: AsyncSession = Depends(session),
) -> RedirectResponse:
    conversation_row = await _require_conversation(db, conversation_id, email)
    if not conversation_row.document_path or not conversation_row.ocr_text:
        raise HTTPException(409, "Сначала обработайте документ")
    if model_a == model_b:
        raise HTTPException(400, "Выберите две разные модели")
    selected_prompt = prompt.strip() or SYSTEM_PROMPTS["document"]
    selected_models = [get_model_config(model_key) for model_key in (model_a, model_b)]
    if any(bool(model["cloud"]) for model in selected_models) and cloud_confirm != "yes":
        raise HTTPException(400, "Подтвердите передачу OCR-текста в DeepSeek")
    for model_key in (model_a, model_b):
        db.add(Message(
            conversation_id=conversation_id, email=email, role="assistant",
            content="Сравнительный анализ добавлен в очередь…",
            prompt_mode="compare", model_key=model_key, answer_mode="concise",
            output_format="chat", file_name=conversation_row.title,
            file_path=conversation_row.document_path, job_type="compare",
            request_prompt=selected_prompt, stage="queued", status="pending",
        ))
    await db.commit()
    return RedirectResponse(f"/conversation/{conversation_id}", status_code=303)


@router.post("/message", response_class=HTMLResponse)
async def message(
    request: Request,
    file: UploadFile = File(...),
    prompt_mode: str = Form("document"),
    prompt: str = Form(""),
    model_key: str = Form("qwen3_vl_8b"),
    answer_mode: str = Form("concise"),
    output_format: str = Form("chat"),
    cloud_confirm: str = Form(""),
    conversation_id: str = Form(""),
    email: str = Depends(current_user),
    db: AsyncSession = Depends(session),
) -> HTMLResponse:
    if answer_mode not in {"concise", "full"}:
        raise HTTPException(400, "Неизвестный режим ответа")
    if output_format not in {"chat", "txt", "md", "json", "docx", "pdf"}:
        raise HTTPException(400, "Неизвестный формат результата")
    try:
        selected_model = get_model_config(model_key)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if bool(selected_model["cloud"]) and cloud_confirm != "yes":
        raise HTTPException(
            400,
            "Подтвердите передачу OCR-текста во внешний API DeepSeek",
        )
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        raise HTTPException(415, "Поддерживаются PDF и изображения")
    content = await file.read()
    if len(content) > MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(413, "Файл слишком большой")
    conversation_row = await db.get(Conversation, conversation_id) if conversation_id else None
    if not conversation_row:
        conversation_row = Conversation(email=email, title=file.filename or "Новый документ")
        db.add(conversation_row)
        await db.flush()
    if conversation_row.email != email:
        raise HTTPException(403, "Нет доступа")
    safe_name = f"{uuid4().hex}{suffix}"
    target_dir = UPLOAD_DIR / secrets.token_hex(8)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / safe_name
    target.write_bytes(content)
    if prompt_mode == "custom":
        selected_prompt = prompt.strip()
    else:
        selected_prompt = SYSTEM_PROMPTS.get(prompt_mode, "")
        if prompt.strip():
            selected_prompt = (
                f"{selected_prompt}\n\nДополнительное указание пользователя:\n"
                f"{prompt.strip()}"
            )
    if not selected_prompt:
        raise HTTPException(400, "Введите собственный промпт")
    user_message = Message(conversation_id=conversation_row.id, email=email, role="user", content=prompt or selected_prompt, prompt_mode=prompt_mode, model_key=model_key, answer_mode=answer_mode, output_format=output_format, file_name=file.filename, file_path=str(target), status="completed")
    assistant = Message(conversation_id=conversation_row.id, email=email, role="assistant", content="Задание добавлено в очередь…", prompt_mode=prompt_mode, model_key=model_key, answer_mode=answer_mode, output_format=output_format, file_name=file.filename, file_path=str(target), job_type="document", request_prompt=selected_prompt, stage="ocr_queued", status="pending")
    db.add_all([user_message, assistant])
    await db.commit()
    response = templates.TemplateResponse(request=request, name="message_pair.html", context={"user_message": user_message, "assistant": assistant, "conversation_id": conversation_row.id})
    response.headers["HX-Redirect"] = f"/conversation/{conversation_row.id}"
    return response


@router.post("/chat", response_class=HTMLResponse)
async def chat_message(
    request: Request,
    conversation_id: str = Form(""),
    question: str = Form(...),
    model_key: str = Form("qwen3_vl_8b"),
    answer_mode: str = Form("concise"),
    output_format: str = Form("chat"),
    cloud_confirm: str = Form(""),
    email: str = Depends(current_user),
    db: AsyncSession = Depends(session),
) -> HTMLResponse:
    if answer_mode not in {"concise", "full"}:
        raise HTTPException(400, "Неизвестный режим ответа")
    if output_format not in {"chat", "txt", "md", "json", "docx", "pdf"}:
        raise HTTPException(400, "Неизвестный формат результата")
    question = question.strip()
    if not question:
        raise HTTPException(400, "Введите вопрос")
    conversation_row = (
        await db.get(Conversation, conversation_id) if conversation_id else None
    )
    created_conversation = conversation_row is None
    if conversation_row is None:
        title = question[:80] + ("…" if len(question) > 80 else "")
        conversation_row = Conversation(
            email=email,
            title=title,
            model_key=model_key,
        )
        db.add(conversation_row)
        await db.flush()
        conversation_id = conversation_row.id
    elif conversation_row.email != email:
        raise HTTPException(404, "Диалог не найден")
    try:
        selected_model = get_model_config(model_key)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if bool(selected_model["cloud"]) and cloud_confirm != "yes":
        raise HTTPException(
            400, "Подтвердите передачу OCR-текста во внешний API DeepSeek"
        )
    user_message = Message(
        conversation_id=conversation_id,
        email=email,
        role="user",
        content=question,
        prompt_mode="chat",
        model_key=model_key,
        answer_mode=answer_mode,
        output_format=output_format,
        status="completed",
    )
    assistant = Message(
        conversation_id=conversation_id,
        email=email,
        role="assistant",
        content="Готовлю ответ…",
        prompt_mode="chat",
        model_key=model_key,
        answer_mode=answer_mode,
        output_format=output_format,
        job_type="chat",
        request_prompt=question,
        source_message_id=user_message.id,
        stage="queued",
        status="pending",
    )
    db.add_all([user_message, assistant])
    await db.commit()
    response = templates.TemplateResponse(
        request=request,
        name="message_pair.html",
        context={
            "user_message": user_message,
            "assistant": assistant,
            "conversation_id": conversation_id,
        },
    )
    if created_conversation:
        response.headers["HX-Redirect"] = f"/conversation/{conversation_id}"
    return response


@router.get("/message/{message_id}", response_class=HTMLResponse)
async def message_status(request: Request, message_id: str, email: str = Depends(current_user), db: AsyncSession = Depends(session)) -> HTMLResponse:
    row = await db.get(Message, message_id)
    if not row or row.email != email:
        raise HTTPException(404, "Сообщение не найдено")
    queue_position = None
    queue_kind = None
    estimated_wait = None
    if row.status == "pending":
        is_ocr_queue = row.stage == "ocr_queued"
        row_is_cloud = bool(MODEL_REGISTRY.get(row.model_key or "", {}).get("cloud"))
        pending_rows = (await db.execute(
            select(Message).where(
                Message.status == "pending",
                Message.role == "assistant",
                Message.created_at <= row.created_at,
            ).order_by(Message.created_at)
        )).scalars().all()
        if is_ocr_queue:
            same_queue = [item for item in pending_rows if item.stage == "ocr_queued"]
        else:
            same_queue = [
                item for item in pending_rows
                if item.stage != "ocr_queued"
                and bool(MODEL_REGISTRY.get(item.model_key or "", {}).get("cloud")) == row_is_cloud
            ]
        queue_position = next(
            (index for index, item in enumerate(same_queue, start=1) if item.id == row.id),
            1,
        )
        queue_kind = (
            "OCR"
            if is_ocr_queue
            else ("облачной" if row_is_cloud else "локальной")
        )
        average_seconds = None
        if not is_ocr_queue:
            average_seconds = (await db.execute(
                select(func.avg(Message.processing_seconds)).where(
                    Message.status == "completed",
                    Message.model_key == row.model_key,
                    Message.job_type == row.job_type,
                    Message.processing_seconds.is_not(None),
                )
            )).scalar_one_or_none()
        if average_seconds is not None:
            parallelism = (
                VLM_OCR_MAX_IN_FLIGHT
                if is_ocr_queue
                else (VLM_CLOUD_MAX_IN_FLIGHT if row_is_cloud else 1)
            )
            estimated_wait = _format_duration(
                float(average_seconds) * max(1, queue_position) / parallelism
            )
    return templates.TemplateResponse(
        request=request,
        name="assistant_message.html",
        context={
            "message": row,
            "queue_position": queue_position,
            "queue_kind": queue_kind,
            "estimated_wait": estimated_wait,
            "job_max_attempts": VLM_JOB_MAX_ATTEMPTS,
        },
    )


@router.post("/message/{message_id}/cancel", response_class=HTMLResponse)
async def cancel_message(
    request: Request,
    message_id: str,
    email: str = Depends(current_user),
    db: AsyncSession = Depends(session),
) -> HTMLResponse:
    row = await db.get(Message, message_id)
    if not row or row.email != email or row.role != "assistant":
        raise HTTPException(404, "Задание не найдено")
    if row.status in {"pending", "processing"}:
        row.cancel_requested = True
        if row.status == "pending":
            row.status = "cancelled"
            row.stage = "cancelled"
            row.content = "Задание отменено до начала обработки."
            row.completed_at = utc_now()
        else:
            row.stage = "cancelling"
        await db.commit()
    return templates.TemplateResponse(
        request=request, name="assistant_message.html", context={"message": row}
    )


@router.get("/message/{message_id}/download")
async def download_message(
    message_id: str,
    email: str = Depends(current_user),
    db: AsyncSession = Depends(session),
) -> Response:
    row = await db.get(Message, message_id)
    if not row or row.email != email or row.role != "assistant":
        raise HTTPException(404, "Результат не найден")
    if row.status != "completed":
        raise HTTPException(409, "Результат еще не готов")
    output_format = row.output_format if row.output_format in {"txt", "md", "json", "docx", "pdf"} else "txt"
    content = row.content
    media_type = "text/plain; charset=utf-8"
    if output_format == "json":
        content = json.dumps(
            {
                "model": model_label(row.model_key),
                "answer_mode": row.answer_mode or "concise",
                "processing_seconds": row.processing_seconds,
                "response": row.content,
            },
            ensure_ascii=False,
            indent=2,
        )
        media_type = "application/json; charset=utf-8"
    elif output_format == "docx":
        content = _docx_result(row)
        media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    elif output_format == "pdf":
        content = _pdf_result(row)
        media_type = "application/pdf"
    elif output_format == "md":
        media_type = "text/markdown; charset=utf-8"
    headers = {
        "Content-Disposition": f'attachment; filename="private-vlm-result-{message_id}.{output_format}"'
    }
    return Response(content=content, media_type=media_type, headers=headers)
