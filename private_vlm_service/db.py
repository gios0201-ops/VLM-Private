from collections.abc import AsyncIterator
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from .config import DATA_DIR, DATABASE_URL

DATA_DIR.mkdir(parents=True, exist_ok=True)
engine = create_async_engine(DATABASE_URL, future=True)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


async def session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as db:
        yield db


async def init_db() -> None:
    from .models import Conversation, LoginToken, Message, Session

    _ = (Conversation, LoginToken, Message, Session)
    async with engine.begin() as connection:
        if DATABASE_URL.startswith("sqlite"):
            await connection.execute(text("PRAGMA journal_mode=WAL"))
            await connection.execute(text("PRAGMA busy_timeout=30000"))
        await connection.run_sync(Base.metadata.create_all)
        columns = await connection.run_sync(
            lambda sync_connection: {
                item["name"]
                for item in inspect(sync_connection).get_columns("messages")
            }
        )
        message_additions = {
            "model_key": "VARCHAR(64)",
            "answer_mode": "VARCHAR(16)",
            "output_format": "VARCHAR(16)",
            "processing_seconds": "FLOAT",
            "job_type": "VARCHAR(24)",
            "request_prompt": "TEXT",
            "source_message_id": "VARCHAR(36)",
            "stage": "VARCHAR(32)",
            "progress_current": "INTEGER DEFAULT 0",
            "progress_total": "INTEGER DEFAULT 0",
            "source_pages": "INTEGER",
            "ocr_pages": "INTEGER",
            "processed_pages": "INTEGER",
            "retry_count": "INTEGER DEFAULT 0",
            "ocr_attempts": "INTEGER DEFAULT 0",
            "job_attempts": "INTEGER DEFAULT 0",
            "notification_sent": "BOOLEAN DEFAULT 0",
            "cancel_requested": "BOOLEAN DEFAULT 0",
            "started_at": "DATETIME",
            "completed_at": "DATETIME",
        }
        for name, sql_type in message_additions.items():
            if name not in columns:
                await connection.execute(
                    text(f"ALTER TABLE messages ADD COLUMN {name} {sql_type}")
                )
        conversation_columns = await connection.run_sync(
            lambda sync_connection: {
                item["name"]
                for item in inspect(sync_connection).get_columns("conversations")
            }
        )
        additions = {
            "document_path": "TEXT",
            "ocr_text": "TEXT",
            "model_key": "VARCHAR(64)",
        }
        for name, sql_type in additions.items():
            if name not in conversation_columns:
                await connection.execute(
                    text(f"ALTER TABLE conversations ADD COLUMN {name} {sql_type}")
                )
        session_columns = await connection.run_sync(
            lambda sync_connection: {
                item["name"]
                for item in inspect(sync_connection).get_columns("sessions")
            }
        )
        if "last_seen" not in session_columns:
            await connection.execute(
                text("ALTER TABLE sessions ADD COLUMN last_seen DATETIME")
            )
            await connection.execute(
                text("UPDATE sessions SET last_seen = CURRENT_TIMESTAMP WHERE last_seen IS NULL")
            )
