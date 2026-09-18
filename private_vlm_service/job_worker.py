import asyncio
import logging
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import func, select, update

from .config import (
    AUTH_PUBLIC_BASE_URL,
    MODEL_REGISTRY,
    VLM_CLOUD_MAX_IN_FLIGHT,
    VLM_JOB_EMAIL_NOTIFICATIONS,
    VLM_JOB_EMAIL_SUBJECT,
    VLM_JOB_MAX_ATTEMPTS,
    VLM_JOB_TIMEOUT_SECONDS,
    VLM_LOCAL_CAPACITY,
    VLM_PER_USER_MAX_IN_FLIGHT,
)
from .auth import send_job_status_email
from .db import SessionLocal, init_db
from .models import Message
from .routes import _process, _process_chat

logger = logging.getLogger("private_vlm.worker")


class JobCancellationRequested(Exception):
    pass


def _is_cloud(message: Message) -> bool:
    return bool(MODEL_REGISTRY.get(message.model_key or "", {}).get("cloud"))


def _job_weight(message: Message) -> int:
    if _is_cloud(message):
        return 1
    model = MODEL_REGISTRY.get(message.model_key or "", {})
    # Vision models are exclusive on the shared GPU. Compact text models use
    # one capacity unit and may run together when memory permits.
    return VLM_LOCAL_CAPACITY if model.get("vision") else 1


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


@dataclass(frozen=True)
class ScheduledJob:
    message_id: str
    email: str
    cloud: bool
    weight: int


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
            timeout=VLM_JOB_TIMEOUT_SECONDS,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if work in done:
            cancellation.cancel()
            await asyncio.gather(cancellation, return_exceptions=True)
            await work
            return
        if cancellation in done:
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
            raise JobCancellationRequested()
        work.cancel()
        cancellation.cancel()
        await asyncio.gather(work, cancellation, return_exceptions=True)
        raise TimeoutError()
    finally:
        for task in (work, cancellation):
            if not task.done():
                task.cancel()


async def _run_job(message_id: str) -> None:
    async with SessionLocal() as db:
        claimed = await db.execute(
            update(Message)
            .where(Message.id == message_id, Message.status == "pending")
            .values(
                status="processing",
                stage="starting",
                job_attempts=func.coalesce(Message.job_attempts, 0) + 1,
            )
        )
        await db.commit()
        if claimed.rowcount != 1:
            return
        message = await db.get(Message, message_id)
        if not message:
            return
        if message.cancel_requested:
            message.status = "cancelled"
            message.stage = "cancelled"
            message.content = "Задание отменено до начала обработки."
            await db.commit()
            return
        job_type = message.job_type
        path = message.file_path
        prompt = message.request_prompt or ""
        model_key = message.model_key or "qwen3_vl_8b"
        answer_mode = message.answer_mode or "concise"
        user_message_id = message.source_message_id or ""

    try:
        if job_type in {"document", "reanalyze", "compare"} and path:
            await _run_with_controls(
                message_id,
                _process(message_id, Path(path), prompt, model_key, answer_mode),
            )
        elif job_type == "chat":
            await _run_with_controls(
                message_id,
                _process_chat(
                    message_id, user_message_id, prompt, model_key, answer_mode
                ),
            )
        else:
            async with SessionLocal() as db:
                message = await db.get(Message, message_id)
                if message:
                    message.status = "failed"
                    message.stage = "failed"
                    message.error = "Неизвестный тип задания"
                    await db.commit()
    except JobCancellationRequested:
        async with SessionLocal() as db:
            message = await db.get(Message, message_id)
            if message:
                message.status = "cancelled"
                message.stage = "cancelled"
                message.content = "Обработка отменена пользователем."
                message.error = None
                message.completed_at = datetime.utcnow()
                await db.commit()
    except TimeoutError:
        async with SessionLocal() as db:
            message = await db.get(Message, message_id)
            if message:
                if message.cancel_requested:
                    message.status = "cancelled"
                    message.stage = "cancelled"
                    message.content = "Обработка отменена пользователем."
                elif message.job_attempts < VLM_JOB_MAX_ATTEMPTS:
                    message.status = "pending"
                    message.stage = (
                        "queued" if message.job_type == "chat" else "model_queued"
                    )
                    message.progress_current = 0
                    message.progress_total = 0
                    message.processed_pages = 0
                    message.started_at = None
                    message.error = (
                        "Предыдущая попытка превысила допустимое время. "
                        "Задание автоматически возвращено в очередь."
                    )
                else:
                    message.status = "failed"
                    message.stage = "failed"
                    message.completed_at = datetime.utcnow()
                    message.content = "Обработка остановлена после повторного превышения времени."
                    message.error = (
                        f"Превышен лимит {VLM_JOB_TIMEOUT_SECONDS} секунд за попытку; "
                        f"выполнено попыток: {message.job_attempts}."
                    )
                await db.commit()

    await _notify_finished_job(message_id)


async def _notify_finished_job(message_id: str) -> None:
    if not VLM_JOB_EMAIL_NOTIFICATIONS:
        return
    async with SessionLocal() as db:
        message = await db.get(Message, message_id)
        if (
            not message
            or message.job_type == "chat"
            or message.status not in {"completed", "failed"}
            or message.notification_sent
        ):
            return
        email = message.email
        conversation_id = message.conversation_id
        file_name = message.file_name or "документ"
        success = message.status == "completed"
        error = message.error

    url = (
        f"{AUTH_PUBLIC_BASE_URL}/conversation/{conversation_id}"
        if AUTH_PUBLIC_BASE_URL
        else f"/conversation/{conversation_id}"
    )
    title = "Документ обработан" if success else "Обработка документа завершилась ошибкой"
    text = (
        f"Результат для файла «{file_name}» готов."
        if success
        else f"Файл «{file_name}» не удалось обработать. {error or 'Откройте задание для подробностей.'}"
    )
    subject = VLM_JOB_EMAIL_SUBJECT if success else "Private VLM: ошибка обработки документа"
    try:
        await asyncio.to_thread(
            send_job_status_email,
            email,
            subject=subject,
            title=title,
            text=text,
            url=url,
            success=success,
        )
        async with SessionLocal() as db:
            message = await db.get(Message, message_id)
            if message:
                message.notification_sent = True
                await db.commit()
    except Exception:
        logger.exception("Could not send completion email for job %s", message_id)


async def _poll() -> None:
    running: dict[asyncio.Task[None], ScheduledJob] = {}
    scheduled_ids: set[str] = set()
    last_email: dict[str, str | None] = {"local": None, "cloud": None}
    while True:
        finished = {task for task in running if task.done()}
        for task in finished:
            job = running.pop(task)
            scheduled_ids.discard(job.message_id)
            try:
                task.result()
            except Exception:
                logger.exception("Queued job failed unexpectedly")
        async with SessionLocal() as db:
            pending = (
                await db.execute(
                    select(Message)
                    .where(
                        Message.status == "pending",
                        Message.role == "assistant",
                        (
                            (Message.stage == "model_queued")
                            | Message.job_type.in_(["chat", "reanalyze", "compare"])
                        ),
                    )
                    .order_by(Message.created_at)
                    .limit(100)
                )
            ).scalars().all()

        active_by_user = Counter(job.email for job in running.values())
        local_used = sum(job.weight for job in running.values() if not job.cloud)
        cloud_used = sum(1 for job in running.values() if job.cloud)

        for cloud in (False, True):
            queue_name = "cloud" if cloud else "local"
            candidates = [
                message
                for message in pending
                if message.id not in scheduled_ids and _is_cloud(message) == cloud
            ]
            candidates = _fair_order(candidates, last_email[queue_name])

            # An exclusive vision job needs an empty GPU. Once it is waiting,
            # stop admitting compact jobs and let current work drain.
            heavy_waiting = not cloud and any(
                _job_weight(message) >= VLM_LOCAL_CAPACITY for message in candidates
            )
            if heavy_waiting:
                if local_used:
                    continue
                candidates.sort(
                    key=lambda message: _job_weight(message) < VLM_LOCAL_CAPACITY
                )

            for message in candidates:
                if active_by_user[message.email] >= VLM_PER_USER_MAX_IN_FLIGHT:
                    continue
                weight = _job_weight(message)
                if cloud:
                    if cloud_used >= VLM_CLOUD_MAX_IN_FLIGHT:
                        break
                elif local_used + weight > VLM_LOCAL_CAPACITY:
                    continue

                task = asyncio.create_task(_run_job(message.id))
                job = ScheduledJob(message.id, message.email, cloud, weight)
                running[task] = job
                scheduled_ids.add(message.id)
                active_by_user[message.email] += 1
                last_email[queue_name] = message.email
                if cloud:
                    cloud_used += 1
                else:
                    local_used += weight
        await asyncio.sleep(1)


async def main() -> None:
    logging.basicConfig(level=logging.INFO)
    await init_db()
    async with SessionLocal() as db:
        await db.execute(
            update(Message)
            .where(
                Message.status == "processing",
                Message.stage.in_([
                    "starting",
                    "model_queued",
                    "vlm",
                    "vlm_reading",
                    "synthesizing",
                    "finalizing",
                    "chat",
                ]),
            )
            .values(status="pending", stage="model_queued")
        )
        await db.commit()
    logger.info(
        "Worker started: local capacity=%s, cloud max in flight=%s, per-user max=%s",
        VLM_LOCAL_CAPACITY,
        VLM_CLOUD_MAX_IN_FLIGHT,
        VLM_PER_USER_MAX_IN_FLIGHT,
    )
    await _poll()


if __name__ == "__main__":
    asyncio.run(main())
