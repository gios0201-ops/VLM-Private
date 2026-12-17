import hashlib
import html
import secrets
import smtplib
from datetime import timedelta
from email.message import EmailMessage
from email.utils import formataddr

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from .config import (
    ALLOWED_EMAIL_DOMAINS,
    AUTH_COOKIE,
    AUTH_EMAIL_SUBJECT,
    LOGIN_TOKEN_TTL_MINUTES,
    SESSION_HOURS,
    SMTP_FROM,
    SMTP_HOST,
    SMTP_PASSWORD,
    SMTP_PORT,
    SMTP_USE_SSL,
    SMTP_USE_TLS,
    SMTP_USER,
)
from .db import session
from .models import LoginToken, Session, utc_now


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def allowed_email(email: str) -> bool:
    if not ALLOWED_EMAIL_DOMAINS:
        return True
    return email.rsplit("@", 1)[-1].lower() in ALLOWED_EMAIL_DOMAINS


def send_login_email(email: str, url: str) -> None:
    if not SMTP_HOST:
        raise RuntimeError("SMTP_HOST is not configured")
    message = EmailMessage()
    message["Subject"] = AUTH_EMAIL_SUBJECT
    message["From"] = formataddr(("Private VLM", SMTP_FROM))
    message["To"] = email
    message.set_content(
        f"Здравствуйте!\n\nДля входа в Private VLM откройте ссылку:\n{url}\n\n"
        f"Ссылка действует {LOGIN_TOKEN_TTL_MINUTES} минут. Если вы не запрашивали вход, "
        "просто проигнорируйте это письмо."
    )
    message.add_alternative(
        f"<html><body style='margin:0;background:#f4f7fb;font-family:Arial,sans-serif;color:#172033'>"
        f"<div style='max-width:560px;margin:32px auto;padding:32px;background:#fff;border:1px solid #dbe3ef;border-radius:16px'>"
        f"<div style='font-size:12px;letter-spacing:2px;color:#1677c8;font-weight:700'>PRIVATE VLM</div>"
        f"<h1 style='font-size:25px;margin:18px 0 10px'>Вход в сервис</h1>"
        f"<p style='font-size:15px;line-height:1.6;color:#526174'>Здравствуйте! Используйте кнопку ниже для безопасного входа в локальный сервис анализа документов.</p>"
        f"<p style='margin:28px 0'><a href='{html.escape(url, quote=True)}' style='display:inline-block;padding:13px 22px;background:#1677c8;color:#fff;text-decoration:none;border-radius:9px;font-weight:700'>Войти в Private VLM</a></p>"
        f"<p style='font-size:13px;line-height:1.6;color:#718096'>Ссылка действует {LOGIN_TOKEN_TTL_MINUTES} минут и предназначена только для этого адреса. Если вы не запрашивали вход, проигнорируйте письмо.</p>"
        f"</div></body></html>",
        subtype="html",
    )
    smtp_class = smtplib.SMTP_SSL if SMTP_USE_SSL else smtplib.SMTP
    with smtp_class(SMTP_HOST, SMTP_PORT, timeout=20) as smtp:
        if SMTP_USE_TLS and not SMTP_USE_SSL:
            smtp.starttls()
        if SMTP_USER:
            smtp.login(SMTP_USER, SMTP_PASSWORD)
        smtp.send_message(message)


def send_job_status_email(
    email: str,
    *,
    subject: str,
    title: str,
    text: str,
    url: str,
    success: bool,
) -> None:
    if not SMTP_HOST:
        raise RuntimeError("SMTP_HOST is not configured")
    accent = "#0e9f6e" if success else "#d97706"
    button = "Открыть результат" if success else "Открыть задание"
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = formataddr(("Private VLM", SMTP_FROM))
    message["To"] = email
    message.set_content(f"{title}\n\n{text}\n\n{url}")
    message.add_alternative(
        f"<html><body style='margin:0;background:#f4f7fb;font-family:Arial,sans-serif;color:#172033'>"
        f"<div style='max-width:560px;margin:32px auto;padding:32px;background:#fff;border:1px solid #dbe3ef;border-radius:16px'>"
        f"<div style='font-size:12px;letter-spacing:2px;color:{accent};font-weight:700'>PRIVATE VLM</div>"
        f"<h1 style='font-size:24px;margin:18px 0 10px'>{html.escape(title)}</h1>"
        f"<p style='font-size:15px;line-height:1.6;color:#526174'>{html.escape(text)}</p>"
        f"<p style='margin:28px 0'><a href='{html.escape(url, quote=True)}' style='display:inline-block;padding:13px 22px;background:{accent};color:#fff;text-decoration:none;border-radius:9px;font-weight:700'>{button}</a></p>"
        f"<p style='font-size:12px;color:#718096'>Письмо отправлено автоматически владельцу задания.</p>"
        f"</div></body></html>",
        subtype="html",
    )
    smtp_class = smtplib.SMTP_SSL if SMTP_USE_SSL else smtplib.SMTP
    with smtp_class(SMTP_HOST, SMTP_PORT, timeout=20) as smtp:
        if SMTP_USE_TLS and not SMTP_USE_SSL:
            smtp.starttls()
        if SMTP_USER:
            smtp.login(SMTP_USER, SMTP_PASSWORD)
        smtp.send_message(message)


async def current_user(request: Request, db: AsyncSession = Depends(session)) -> str:
    token = request.cookies.get(AUTH_COOKIE)
    if not token:
        raise HTTPException(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": "/login"})
    row = (await db.execute(select(Session).where(Session.token_hash == _hash(token)))).scalar_one_or_none()
    if not row or row.expires_at <= utc_now():
        raise HTTPException(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": "/login"})
    row.last_seen = utc_now()
    await db.commit()
    return row.email


async def revoke_session(db: AsyncSession, token: str | None) -> None:
    """Sign out this device only. Repeated logout is safe."""
    if token:
        await db.execute(delete(Session).where(Session.token_hash == _hash(token)))
        await db.commit()


async def create_login(db: AsyncSession, email: str) -> str:
    raw = secrets.token_urlsafe(32)
    db.add(
        LoginToken(
            email=email,
            token_hash=_hash(raw),
            expires_at=utc_now()
            + timedelta(minutes=LOGIN_TOKEN_TTL_MINUTES),
        )
    )
    await db.commit()
    return raw


async def consume_login(db: AsyncSession, token: str) -> tuple[str, str] | None:
    row = (await db.execute(select(LoginToken).where(LoginToken.token_hash == _hash(token)))).scalar_one_or_none()
    if not row or row.used_at or row.expires_at <= utc_now():
        return None
    row.used_at = utc_now()
    raw_session = secrets.token_urlsafe(48)
    db.add(Session(email=row.email, token_hash=_hash(raw_session), expires_at=utc_now() + timedelta(hours=SESSION_HOURS)))
    await db.commit()
    return row.email, raw_session
