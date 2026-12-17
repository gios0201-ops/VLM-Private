"""Isolated API checks. No external database, model or SMTP service required."""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from private_vlm_service import routes
from private_vlm_service.config import AUTH_COOKIE
from private_vlm_service.db import Base, session
from private_vlm_service.main import app


class SessionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "test.sqlite3"
        engine = create_async_engine(f"sqlite+aiosqlite:///{self.path}")
        factory = async_sessionmaker(engine, expire_on_commit=False)

        async def test_session():
            async with factory() as db:
                yield db

        async def init_test_db():
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)

        self.enterContext(patch.dict(app.dependency_overrides, {session: test_session}))
        self.enterContext(patch("private_vlm_service.main.init_db", init_test_db))
        self.enterContext(
            patch("private_vlm_service.main.UPLOAD_DIR", Path(directory.name))
        )
        self.enterContext(
            patch("private_vlm_service.auth.ALLOWED_EMAIL_DOMAINS", {"example.org"})
        )
        self.enterContext(
            patch.object(routes, "AUTH_PUBLIC_BASE_URL", "https://testserver")
        )
        self.send = self.enterContext(patch.object(routes, "send_login_email"))
        self.client = self.enterContext(
            TestClient(app, base_url="https://testserver", follow_redirects=False)
        )
        self.addCleanup(self.client.portal.call, engine.dispose)

    def login(self):
        result = self.client.post("/login", data={"email": "demo@example.org"})
        self.assertEqual(result.status_code, 200)
        url = urlsplit(self.send.call_args.args[1])
        link = f"{url.path}?{url.query}"
        self.assertEqual(self.client.get(link).headers["location"], "/")
        self.assertEqual(self.client.get("/").status_code, 200)
        return link

    def test_logout_revokes_only_current_session(self):
        self.login()
        first = self.client.cookies.get(AUTH_COOKIE)
        self.client.cookies.clear()
        self.login()
        second = self.client.cookies.get(AUTH_COOKIE)
        self.assertNotEqual(first, second)
        self.assertEqual(self.client.post("/logout").status_code, 303)
        self.assertNotIn(AUTH_COOKIE, self.client.cookies)
        self.assertEqual(self.client.post("/logout").status_code, 303)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 1
            )
        self.client.cookies.set(AUTH_COOKIE, second)
        self.assertEqual(self.client.get("/").headers["location"], "/login")
        self.client.cookies.set(AUTH_COOKIE, first)
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_used_link_has_visible_recovery_hint(self):
        link = self.login()
        result = self.client.get(link, follow_redirects=True)
        self.assertIn("Запросите новую", result.text)

    def test_mail_failure_keeps_server_details_private(self):
        self.send.side_effect = RuntimeError("synthetic SMTP details")
        result = self.client.post("/login", data={"email": "demo@example.org"})
        self.assertEqual(result.status_code, 500)
        self.assertNotIn("synthetic SMTP details", result.text)

    def test_search_keeps_mobile_history_open(self):
        self.login()
        result = self.client.get("/", params={"q": "тест"})
        self.assertIn('aria-controls="history-panel"', result.text)
        self.assertIn('aria-expanded="true"', result.text)
        self.assertIn('action="/logout"', result.text)
        self.assertIn('aria-label="Модель для чата"', result.text)
