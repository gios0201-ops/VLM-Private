import asyncio
import logging
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import func, select, update

from .config import (
    VLM_OCR_MAX_ATTEMPTS,
    VLM_OCR_MAX_IN_FLIGHT,
    VLM_OCR_PER_USER_MAX_IN_FLIGHT,
    VLM_OCR_TIMEOUT_SECONDS,
)
from .db import SessionLocal, init_db
from .job_worker import JobCancellationRequested, _notify_finished_job
from .models import Message
from .routes import _process_document_ocr

logger = logging.getLogger("private_vlm.document_worker")


@dataclass(frozen=True)
class RunningOcrJob:
    message_id: str
    email: str


def _fair_order(messages: list[Message], last_email: str | None) -> list[Message]:
    by_email: dict[str, list[Message]] = {}
    for message in messages:
        by_email.setdefault(message.email, []).append(message)
    emails = list(by_email)
    if last_email in emails:
        pivot = emails.index(last_email) + 1
        emails = emails[pivot:] + emails[:pivot]
    ordered: list[Message] = []
    while any(by_email.values()):
        for email in emails:
            if by_email[email]:
                ordered.append(by_email[email].pop(0))
    return ordered


async def _wait_for_cancellation(message_id: str) -> None:
    while True:
        await asyncio.sleep(0.5)
        async with SessionLocal() as db:
            message = await db.get(Message, message_id)
            if not message or message.cancel_requested:
                return


async def _run_with_controls(message_id: str, coroutine) -> None:
    work = asyncio.create_task(coroutine)
    cancellation = asyncio.create_task(_wait_for_cancellation(message_id))
    try:
        done, _ = await asyncio.wait(
            {work, cancellation},
            timeout=VLM_OCR_TIMEOUT_SECONDS,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if work in done:
            cancellation.cancel()
            await asyncio.gather(cancellation, return_exceptions=True)
            await work
            return
        work.cancel()
        cancellation.cancel()
        await asyncio.gather(work, cancellation, return_exceptions=True)
        if cancellation in done:
            raise JobCancellationRequested()
        raise TimeoutError()
    finally:
        for task in (work, cancellation):
            if not task.done():
                task.cancel()


async def _finish_failed_attempt(
    message_id: str, error: Exception, *, cancelled: bool = False
) -> None:
    async with SessionLocal() as db:
        message = await db.get(Message, message_id)
        if not message:
            return
        if cancelled or message.cancel_requested:
            message.status = "cancelled"
            message.stage = "cancelled"
            message.content = "Обработка отменена пользователем."
            message.error = None
            message.completed_at = datetime.utcnow()
        elif message.ocr_attempts < VLM_OCR_MAX_ATTEMPTS:
            message.status = "pending"
            message.stage = "ocr_queued"
            message.progress_current = 0
            message.progress_total = 0
            message.error = (
                f"OCR attempt {message.ocr_attempts} failed and was returned "
                f"to the queue: {str(error)[:1000]}"
            )
        else:
            message.status = "failed"
            message.stage = "failed"
            message.content = "Не удалось распознать документ."
            message.error = str(error)[:2000]
            message.completed_at = datetime.utcnow()
        await db.commit()


async def _run_job(message_id: str) -> None:
    async with SessionLocal() as db:
        claimed = await db.execute(
            update(Message)
            .where(
                Message.id == message_id,
                Message.status == "pending",
                Message.stage == "ocr_queued",
                Message.job_type == "document",
            )
            .values(
                status="processing",
                stage="ocr",
                ocr_attempts=func.coalesce(Message.ocr_attempts, 0) + 1,
            )
        )
        await db.commit()
        if claimed.rowcount != 1:
            return
        message = await db.get(Message, message_id)
        if not message or not message.file_path:
            return
        path = Path(message.file_path)

    try:
        await _run_with_controls(message_id, _process_document_ocr(message_id, path))
    except JobCancellationRequested as exc:
        await _finish_failed_attempt(message_id, exc, cancelled=True)
    except Exception as exc:
        logger.exception("OCR job %s failed", message_id)
        await _finish_failed_attempt(message_id, exc)
    await _notify_finished_job(message_id)


async def _poll() -> None:
    running: dict[asyncio.Task[None], RunningOcrJob] = {}
    scheduled_ids: set[str] = set()
    last_email: str | None = None
    while True:
        for task in {task for task in running if task.done()}:
            job = running.pop(task)
            scheduled_ids.discard(job.message_id)
            try:
                task.result()
            except Exception:
                logger.exception("OCR job failed unexpectedly")

        async with SessionLocal() as db:
            pending = (
                await db.execute(
                    select(Message)
                    .where(
                        Message.status == "pending",
                        Message.role == "assistant",
                        Message.job_type == "document",
                        Message.stage == "ocr_queued",
                    )
                    .order_by(Message.created_at)
                    .limit(100)
                )
            ).scalars().all()

        active_by_user = Counter(job.email for job in running.values())
        for message in _fair_order(list(pending), last_email):
            if len(running) >= VLM_OCR_MAX_IN_FLIGHT:
                break
            if message.id in scheduled_ids:
                continue
            if active_by_user[message.email] >= VLM_OCR_PER_USER_MAX_IN_FLIGHT:
                continue
            task = asyncio.create_task(_run_job(message.id))
            running[task] = RunningOcrJob(message.id, message.email)
            scheduled_ids.add(message.id)
            active_by_user[message.email] += 1
            last_email = message.email
        await asyncio.sleep(1)


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    await init_db()
    async with SessionLocal() as db:
        await db.execute(
            update(Message)
            .where(
                Message.status == "processing",
                Message.job_type == "document",
                Message.stage == "ocr",
            )
            .values(status="pending", stage="ocr_queued")
        )
        await db.execute(
            update(Message)
            .where(
                Message.status == "pending",
                Message.job_type == "document",
                Message.stage == "queued",
            )
            .values(stage="ocr_queued")
        )
        await db.commit()
    logger.info(
        "Document worker started: OCR max in flight=%s, per-user max=%s",
        VLM_OCR_MAX_IN_FLIGHT,
        VLM_OCR_PER_USER_MAX_IN_FLIGHT,
    )
    await _poll()


if __name__ == "__main__":
    asyncio.run(main())
