"""Receive applications from the ALINQ website and deliver them to Telegram."""

import logging
import os
import re
from collections import deque
from time import monotonic
from uuid import UUID

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiohttp import web

from tutors import SUBJECTS

GOALS = {
    "school": "Подтянуть школьную программу",
    "oge": "Подготовиться к ОГЭ",
    "ege": "Подготовиться к ЕГЭ",
    "olympiad": "Подготовиться к олимпиаде",
    "language": "Улучшить разговорный английский",
    "other": "Другая цель или пока не определились",
}
log = logging.getLogger(__name__)


def normalize_contact(value: str) -> str:
    value = value.strip()
    if re.fullmatch(r"@[A-Za-z][A-Za-z0-9_]{2,31}", value):
        return value
    if not re.fullmatch(r"\+?[0-9() .-]{7,40}", value):
        raise ValueError("contact")
    digits = re.sub(r"[^0-9]", "", value)
    if not value.startswith("+"):
        if len(digits) == 10:
            digits = "7" + digits
        elif len(digits) == 11 and digits.startswith("8"):
            digits = "7" + digits[1:]
        elif len(digits) != 11 or not digits.startswith("7"):
            raise ValueError("contact")
    if not re.fullmatch(r"[1-9][0-9]{9,14}", digits):
        raise ValueError("contact")
    return "+" + digits


def application_message(fields: dict[str, str]) -> str:
    subject = SUBJECTS.get(fields.get("subject", ""))
    if not subject:
        raise ValueError("subject")
    age = fields.get("age", "")
    if not re.fullmatch(r"[0-9]{1,2}", age) or not 4 <= int(age) <= 99:
        raise ValueError("age")
    grade = fields.get("grade", "")
    if grade and grade not in {str(number) for number in range(1, 12)}:
        raise ValueError("grade")
    goal = GOALS.get(fields.get("goal", ""))
    if not goal:
        raise ValueError("goal")
    contact = normalize_contact(fields.get("contact", ""))
    lines = ["🆕 Заявка с сайта ALINQ", "", f"Предмет: {subject}", f"Возраст: {int(age)}"]
    if grade:
        lines.append(f"Класс: {grade}")
    lines.extend([f"Цель: {goal}", f"Контакт для ответа: {contact}"])
    return "\n".join(lines)


def create_app(deliver, origin: str) -> web.Application:
    app = web.Application(client_max_size=2048)
    delivered: dict[UUID, float] = {}
    pending: set[UUID] = set()
    attempts: deque[tuple[float, str]] = deque()

    async def applications(request: web.Request) -> web.Response:
        if request.headers.get("Origin") != origin:
            return web.json_response({"ok": False}, status=403)

        headers = {"Access-Control-Allow-Origin": origin, "Vary": "Origin", "Cache-Control": "no-store"}

        def result(status: int, error: str = "") -> web.Response:
            body = {"ok": not error}
            if error:
                body["error"] = error
            return web.json_response(body, status=status, headers=headers)

        if request.method == "OPTIONS":
            return web.Response(status=204, headers={
                **headers,
                "Access-Control-Allow-Methods": "POST",
                "Access-Control-Allow-Headers": "Content-Type",
            })
        if request.content_type != "application/json":
            return result(415, "format")
        try:
            fields = await request.json()
        except web.HTTPRequestEntityTooLarge:
            return result(413, "format")
        except ValueError:
            return result(400, "format")
        if not isinstance(fields, dict) or any(not isinstance(value, str) for value in fields.values()):
            return result(400, "format")
        if fields.get("website"):
            return result(400, "format")
        try:
            submission_id = UUID(fields.get("submission_id", ""))
        except ValueError:
            return result(400, "format")
        try:
            message = application_message(fields)
        except ValueError as error:
            return result(422, str(error))

        now = monotonic()
        for item, sent_at in list(delivered.items()):
            if now - sent_at >= 3600:
                del delivered[item]
        if submission_id in delivered:
            return result(200)
        if submission_id in pending:
            return result(409, "pending")
        while attempts and now - attempts[0][0] >= 60:
            attempts.popleft()
        # The loopback reverse proxy overwrites this header with its peer address.
        client = request.headers.get("X-ALINQ-Client", request.remote or "unknown")
        if len(attempts) >= 15 or sum(ip == client for _, ip in attempts) >= 3:
            return result(429, "rate")

        attempts.append((now, client))
        pending.add(submission_id)
        try:
            await deliver(message)
        except (TelegramAPIError, TimeoutError) as error:
            log.warning("Telegram delivery failed: %s", type(error).__name__)
            return result(502, "delivery")
        finally:
            pending.remove(submission_id)
        delivered[submission_id] = monotonic()
        return result(200)

    async def health(_: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    app.router.add_post("/applications", applications)
    app.router.add_route("OPTIONS", "/applications", applications)
    app.router.add_get("/healthz", health)
    return app


async def production_app() -> web.Application:
    token = os.getenv("BOT_TOKEN", "").strip()
    chat_id = int(os.getenv("ADMIN_CHAT_ID", "0").strip() or "0")
    if not token or chat_id >= 0:
        raise RuntimeError("Website applications require BOT_TOKEN and a group ADMIN_CHAT_ID")
    bot = Bot(token)

    async def deliver(message: str) -> None:
        await bot.send_message(chat_id, message, request_timeout=8)

    async def close_bot(_: web.Application) -> None:
        await bot.session.close()

    app = create_app(deliver, "https://alinq.ru")
    app.on_cleanup.append(close_bot)
    return app


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    web.run_app(production_app(), host="127.0.0.1", port=8091, access_log=None)
