import asyncio
import html
import json
import logging
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BotCommand,
    BusinessConnection,
    BusinessMessagesDeleted,
    CopyTextButton,
    InlineKeyboardButton,
    Message,
)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "messages.db"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("deleter-watch-bot")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_env(name: str, required: bool = False) -> str:
    value = os.getenv(name, "").strip()
    if required and not value:
        raise RuntimeError(f"Переменная окружения {name} не задана. Заполни файл .env")
    return value


def write_owner_id_to_env(owner_id: int) -> None:
    """Persist OWNER_ID in .env so the bot can notify the owner without manual editing."""
    env_path = BASE_DIR / ".env"
    lines = env_path.read_text(encoding="utf-8-sig").splitlines() if env_path.exists() else []
    found = False
    new_lines: list[str] = []
    for line in lines:
        if line.strip().startswith("OWNER_ID="):
            new_lines.append(f"OWNER_ID={owner_id}")
            found = True
        else:
            new_lines.append(line)
    if not found:
        if new_lines and new_lines[-1].strip():
            new_lines.append("")
        new_lines.append(f"OWNER_ID={owner_id}")
    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    os.environ["OWNER_ID"] = str(owner_id)


def init_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS business_messages (
            business_connection_id TEXT NOT NULL,
            chat_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            sender_id INTEGER,
            sender_name TEXT,
            sender_username TEXT,
            chat_title TEXT,
            chat_username TEXT,
            chat_type TEXT,
            date_utc TEXT,
            text TEXT,
            caption TEXT,
            content_type TEXT,
            raw_json TEXT,
            saved_at_utc TEXT NOT NULL,
            PRIMARY KEY (business_connection_id, chat_id, message_id)
        )
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_business_messages_lookup
        ON business_messages (chat_id, message_id)
        """
    )
    conn.commit()
    return conn


def _user_display_name(user: Any) -> str:
    if user is None:
        return "неизвестно"
    parts = [p for p in [getattr(user, "first_name", None), getattr(user, "last_name", None)] if p]
    name = " ".join(parts).strip() or "без имени"
    username = getattr(user, "username", None)
    user_id = getattr(user, "id", None)
    extras = []
    if username:
        extras.append(f"@{username}")
    if user_id is not None:
        extras.append(f"id={user_id}")
    if extras:
        return f"{name} ({', '.join(extras)})"
    return name


def _chat_display(chat: Any) -> str:
    if chat is None:
        return "неизвестный чат"
    title = getattr(chat, "title", None)
    full_name = getattr(chat, "full_name", None)
    username = getattr(chat, "username", None)
    first = getattr(chat, "first_name", None)
    last = getattr(chat, "last_name", None)
    name = title or full_name or " ".join([p for p in [first, last] if p]).strip() or "без названия"
    extras = [f"id={getattr(chat, 'id', 'n/a')}"]
    chat_type = getattr(chat, "type", None)
    if chat_type:
        extras.append(f"type={chat_type}")
    if username:
        extras.append(f"@{username}")
    return f"{name} ({', '.join(extras)})"


def _message_content(message: Message) -> tuple[str, str, str, str]:
    """Return (text, caption, content_type, human_summary)."""
    content_type = message.content_type or "unknown"
    text = message.text or ""
    caption = message.caption or ""

    summary_parts: list[str] = []
    if text:
        summary_parts.append(f"Текст: {text}")
    if caption:
        summary_parts.append(f"Подпись: {caption}")

    if message.photo:
        summary_parts.append("[фото]")
    if message.video:
        summary_parts.append("[видео]")
    if message.voice:
        summary_parts.append("[голосовое]")
    if message.video_note:
        summary_parts.append("[видеокружок]")
    if message.audio:
        summary_parts.append("[аудио]")
    if message.document:
        doc = message.document
        name = doc.file_name or "без имени"
        summary_parts.append(f"[документ: {name}]")
    if message.sticker:
        st = message.sticker
        summary_parts.append(f"[стикер: {st.emoji or st.set_name or st.file_id}]")
    if message.animation:
        summary_parts.append("[gif/анимация]")
    if message.contact:
        c = message.contact
        summary_parts.append(f"[контакт: {c.first_name} {c.phone_number}]")
    if message.location:
        loc = message.location
        summary_parts.append(f"[локация: {loc.latitude}, {loc.longitude}]")
    if message.poll:
        summary_parts.append(f"[опрос: {message.poll.question}]")

    if not summary_parts:
        summary_parts.append(f"[{content_type} без текста]")

    return text, caption, content_type, "\n".join(summary_parts)


def save_business_message(conn: sqlite3.Connection, message: Message) -> None:
    business_connection_id = message.business_connection_id or "unknown"

    sender = message.from_user
    chat = message.chat
    text, caption, content_type, _ = _message_content(message)

    raw = message.model_dump_json(exclude_none=True)

    conn.execute(
        """
        INSERT INTO business_messages (
            business_connection_id, chat_id, message_id,
            sender_id, sender_name, sender_username,
            chat_title, chat_username, chat_type,
            date_utc, text, caption, content_type, raw_json, saved_at_utc
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(business_connection_id, chat_id, message_id) DO UPDATE SET
            sender_id=excluded.sender_id,
            sender_name=excluded.sender_name,
            sender_username=excluded.sender_username,
            chat_title=excluded.chat_title,
            chat_username=excluded.chat_username,
            chat_type=excluded.chat_type,
            date_utc=excluded.date_utc,
            text=excluded.text,
            caption=excluded.caption,
            content_type=excluded.content_type,
            raw_json=excluded.raw_json,
            saved_at_utc=excluded.saved_at_utc
        """,
        (
            business_connection_id,
            chat.id,
            message.message_id,
            getattr(sender, "id", None),
            _user_display_name(sender),
            getattr(sender, "username", None),
            _chat_display(chat),
            getattr(chat, "username", None),
            getattr(chat, "type", None),
            message.date.astimezone(timezone.utc).isoformat() if message.date else None,
            text,
            caption,
            content_type,
            raw,
            utc_now(),
        ),
    )
    conn.commit()


def fetch_cached_message(
    conn: sqlite3.Connection,
    business_connection_id: str,
    chat_id: int,
    message_id: int,
) -> dict[str, Any] | None:
    cur = conn.execute(
        """
        SELECT business_connection_id, chat_id, message_id, sender_id, sender_name,
               sender_username, chat_title, chat_username, chat_type, date_utc,
               text, caption, content_type, raw_json, saved_at_utc
        FROM business_messages
        WHERE business_connection_id = ? AND chat_id = ? AND message_id = ?
        """,
        (business_connection_id, chat_id, message_id),
    )
    row = cur.fetchone()
    if not row:
        # Fallback: sometimes connection id may differ across events; try without it.
        cur = conn.execute(
            """
            SELECT business_connection_id, chat_id, message_id, sender_id, sender_name,
                   sender_username, chat_title, chat_username, chat_type, date_utc,
                   text, caption, content_type, raw_json, saved_at_utc
            FROM business_messages
            WHERE chat_id = ? AND message_id = ?
            ORDER BY saved_at_utc DESC
            LIMIT 1
            """,
            (chat_id, message_id),
        )
        row = cur.fetchone()
    if not row:
        return None
    keys = [
        "business_connection_id",
        "chat_id",
        "message_id",
        "sender_id",
        "sender_name",
        "sender_username",
        "chat_title",
        "chat_username",
        "chat_type",
        "date_utc",
        "text",
        "caption",
        "content_type",
        "raw_json",
        "saved_at_utc",
    ]
    return dict(zip(keys, row))


def _short_content(cached: dict[str, Any] | None) -> str:
    """Short human-readable content for the quote."""
    if not cached:
        return "сообщение не найдено в кеше"

    text = (cached.get("text") or "").strip()
    caption = (cached.get("caption") or "").strip()
    if text or caption:
        return (text or caption)[:3500]

    raw = cached.get("raw_json")
    labels = {
        "photo": "фото",
        "video": "видео",
        "voice": "голосовое",
        "video_note": "видеокружок",
        "audio": "аудио",
        "document": "документ",
        "sticker": "стикер",
        "animation": "GIF",
        "contact": "контакт",
        "location": "локация",
        "poll": "опрос",
    }
    if raw:
        try:
            payload = json.loads(raw)
            kinds = [labels[key] for key in labels if key in payload]
            if kinds:
                return f"[{', '.join(kinds)}]"
        except Exception:
            pass
    return f"[{cached.get('content_type') or 'сообщение'}]"


def _author_hint(cached: dict[str, Any] | None, message: Message | None = None) -> str:
    username = (cached or {}).get("sender_username")
    if not username and message and message.from_user:
        username = getattr(message.from_user, "username", None)
    if username:
        return f" (автор: @{html.escape(str(username))})"

    sender_name = (cached or {}).get("sender_name")
    if not sender_name and message and message.from_user:
        sender_name = _user_display_name(message.from_user)
    if sender_name:
        short_name = str(sender_name).split(" (", 1)[0].strip()
        return f" (автор: {html.escape(short_name)})"
    return ""


def format_deleted_report(cached_items: list[dict[str, Any] | None]) -> str:
    """Compact report: deletion time, who deleted, quoted text."""
    deleted_at = datetime.now().astimezone().strftime("%d.%m.%Y %H:%M:%S")

    hint = ""
    for cached in cached_items:
        if cached:
            hint = _author_hint(cached)
            if hint:
                break

    lines: list[str] = [
        f"🗑 {deleted_at}",
        f"Кто удалил: неизвестно — Telegram не сообщает{hint}",
    ]
    for cached in cached_items[:10]:
        lines.append(f"<blockquote>{html.escape(_short_content(cached))}</blockquote>")
    if len(cached_items) > 10:
        lines.append(f"<i>…и ещё {len(cached_items) - 10} сообщений</i>")
    return "\n".join(lines)


def format_edited_report(cached_old: dict[str, Any] | None, message: Message) -> str:
    """Compact report: edit time, who edited, old quote -> new quote."""
    edited_at = datetime.now().astimezone().strftime("%d.%m.%Y %H:%M:%S")
    hint = _author_hint(cached_old, message)

    new_content = _short_content(
        {
            "text": message.text,
            "caption": message.caption,
            "content_type": message.content_type,
            "raw_json": message.model_dump_json(exclude_none=True),
        }
    )

    lines: list[str] = [
        f"✏️ {edited_at}",
        f"Кто изменил: неизвестно — Telegram не сообщает{hint}",
    ]
    if cached_old:
        lines.extend(
            [
                "Было:",
                f"<blockquote>{html.escape(_short_content(cached_old))}</blockquote>",
            ]
        )
    lines.extend(
        [
            "Стало:",
            f"<blockquote>{html.escape(new_content)}</blockquote>",
        ]
    )
    return "\n".join(lines)


def bot_profile_url(username: str | None) -> str:
    if username:
        return f"https://t.me/{username}"
    return "https://t.me/BotFather"


def profile_keyboard(profile_url: str) -> InlineKeyboardBuilder:
    """Keyboard with a copyable profile link for quick paste into Telegram settings."""
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(
            text="📋 Скопировать ссылку на бота",
            copy_text=CopyTextButton(text=profile_url),
        )
    )
    builder.row(
        InlineKeyboardButton(text="🔗 Открыть профиль бота", url=profile_url),
        InlineKeyboardButton(text="🤖 BotFather", url="https://t.me/BotFather"),
    )
    return builder


async def main() -> None:
    load_dotenv(BASE_DIR / ".env")

    token = get_env("BOT_TOKEN", required=True)
    owner_id_raw = get_env("OWNER_ID", required=False)

    owner_id: int | None = None
    if owner_id_raw:
        try:
            owner_id = int(owner_id_raw)
        except ValueError as e:
            raise RuntimeError("OWNER_ID должен быть числом (Telegram user id).") from e

    state = {
        "owner_id": owner_id,
        "connections": 0,
        "business_messages": 0,
        "deleted_events": 0,
    }

    def set_owner(user_id: int, source: str) -> None:
        if state["owner_id"] == user_id:
            return
        state["owner_id"] = user_id
        try:
            write_owner_id_to_env(user_id)
            log.info("OWNER_ID set to %s from %s", user_id, source)
        except Exception:
            log.exception("Failed to save OWNER_ID to .env")

    conn = init_db()

    bot = Bot(token=token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()

    me = await bot.get_me()
    profile_url = bot_profile_url(me.username)
    secretary_ok = bool(getattr(me, "can_connect_to_business", False))

    if not secretary_ok:
        log.warning(
            "Режим секретаря НЕ включён (can_connect_to_business=false). "
            "Включите его в @BotFather: /mybots → ваш бот → Bot Settings → Secretary Mode (Режим секретаря)."
        )

    try:
        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Инструкция и ссылка на бота"),
                BotCommand(command="link", description="Ссылка на профиль бота для копирования"),
                BotCommand(command="status", description="Проверить подключение и настройки"),
            ]
        )
    except Exception:
        log.exception("Failed to set bot commands")

    def status_line() -> str:
        if secretary_ok:
            return "✅ Режим секретаря включён — можно подключать к чатам."
        return (
            "⚠️ <b>Режим секретаря пока не включён.</b>\n"
            "Включите его в @BotFather: <code>/mybots</code> → ваш бот → Bot Settings → "
            "Secretary Mode (Режим секретаря). Без этого Telegram не даст подключить бота к чатам."
        )

    @dp.message(CommandStart())
    async def on_start(message: Message) -> None:
        user_id = message.from_user.id if message.from_user else None
        owner_note = ""
        if message.chat.type == "private" and user_id is not None:
            if state["owner_id"] is None:
                set_owner(user_id, "/start")
                owner_note = "✅ Ваш ID автоматически сохранён как OWNER_ID — уведомления будут приходить сюда.\n\n"
            elif state["owner_id"] == user_id:
                owner_note = "✅ Вы владелец бота (OWNER_ID совпадает), уведомления придут сюда.\n\n"
            else:
                owner_note = (
                    f"ℹ️ Сейчас OWNER_ID=<code>{state['owner_id']}</code>. "
                    "Чтобы уведомления приходили вам, поменяйте OWNER_ID в файле .env.\n\n"
                )
        text = (
            "Привет. Я бот для уведомлений об удалённых сообщениях в Telegram Business-чатах.\n\n"
            f"<b>Ссылка на профиль бота:</b> <a href=\"{html.escape(profile_url)}\">"
            f"{html.escape(profile_url)}</a>\n"
            "Нажмите «Скопировать ссылку» ниже и вставьте её туда, где Telegram просит бота "
            "(Настройки → Telegram для бизнеса → Чат-боты / Автоматизация чатов).\n\n"
            f"{owner_note}"
            f"{status_line()}\n\n"
            f"Ваш Telegram ID: <code>{html.escape(str(user_id if user_id is not None else 'unknown'))}</code>\n\n"
            "Как подключить:\n"
            "1) В @BotFather включите режим секретаря (если ещё не включён).\n"
            "2) Настройки Telegram → Telegram для бизнеса → Чат-боты → добавьте бота по ссылке/имени.\n"
            "3) Разрешите доступ к сообщениям (иначе бот не увидит содержимое и удаления).\n\n"
            "Ограничение Telegram: Bot API не сообщает, кто именно нажал «удалить». "
            "Бот сообщает факт удаления и (если сообщение было увидено заранее) его содержимое и отправителя."
        )
        await message.answer(text, reply_markup=profile_keyboard(profile_url).as_markup())

    @dp.message(Command("link"))
    async def on_link(message: Message) -> None:
        await message.answer(
            f"<b>Ссылка на профиль бота:</b>\n<code>{html.escape(profile_url)}</code>\n\n"
            "Скопируйте кнопкой ниже и вставьте в раздел подключения бота в Telegram.",
            reply_markup=profile_keyboard(profile_url).as_markup(),
        )

    @dp.message(Command("status"))
    async def on_status(message: Message) -> None:
        cached_count = conn.execute("SELECT COUNT(*) FROM business_messages").fetchone()[0]
        owner = state["owner_id"]
        owner_text = str(owner) if owner is not None else "не задан (напишите /start в личку)"
        await message.answer(
            "📊 <b>Диагностика бота</b>\n\n"
            f"{status_line()}\n"
            f"OWNER_ID: <code>{html.escape(owner_text)}</code>\n"
            f"Business-подключений получено: <code>{state['connections']}</code>\n"
            f"Сообщений в кеше: <code>{cached_count}</code>\n"
            f"Событий удаления получено: <code>{state['deleted_events']}</code>\n\n"
            "Если подключений = 0 — бот не подключён в Настройки → Telegram для бизнеса → Чат-боты "
            "(или не выданы права на чтение сообщений).",
        )

    @dp.business_connection()
    async def on_business_connection(event: BusinessConnection) -> None:
        state["connections"] += 1
        log.info(
            "Business connection update: id=%s user=%s can_reply=%s is_enabled=%s rights=%s",
            event.id,
            event.user.id if event.user else None,
            event.can_reply,
            event.is_enabled,
            event.rights.model_dump_json(exclude_none=True) if getattr(event, "rights", None) else None,
        )
        if event.user is not None and state["owner_id"] is None:
            set_owner(event.user.id, "business_connection")

        status = "подключено" if event.is_enabled else "отключено"
        user = _user_display_name(event.user)
        target = state["owner_id"]
        if target is not None:
            try:
                await bot.send_message(
                    target,
                    (
                        f"🔌 Business-подключение {status}.\n"
                        f"Пользователь: {html.escape(user)}\n"
                        f"Connection ID: <code>{html.escape(event.id)}</code>"
                    ),
                )
            except Exception:
                log.exception("Failed to send business connection notification")

    @dp.business_message()
    async def on_business_message(message: Message) -> None:
        state["business_messages"] += 1
        log.info(
            "Cached business message: connection=%s chat=%s message_id=%s type=%s text_len=%s",
            message.business_connection_id,
            message.chat.id,
            message.message_id,
            message.content_type,
            len(message.text or message.caption or ""),
        )
        try:
            save_business_message(conn, message)
        except Exception:
            log.exception("Failed to cache business message")

    @dp.edited_business_message()
    async def on_edited_business_message(message: Message) -> None:
        log.info(
            "Edited business message: connection=%s chat=%s message_id=%s",
            message.business_connection_id,
            message.chat.id,
            message.message_id,
        )
        cached_old = fetch_cached_message(
            conn,
            message.business_connection_id or "unknown",
            message.chat.id,
            message.message_id,
        )
        owner_id = state["owner_id"]
        if owner_id is not None:
            report = format_edited_report(cached_old, message)
            try:
                await bot.send_message(owner_id, report)
            except Exception:
                log.exception("Failed to send edit report to OWNER_ID")
        try:
            save_business_message(conn, message)
        except Exception:
            log.exception("Failed to cache edited business message")

    @dp.deleted_business_messages()
    async def on_deleted_business_messages(event: BusinessMessagesDeleted) -> None:
        state["deleted_events"] += 1
        log.info(
            "Deleted business messages: connection=%s chat=%s ids=%s",
            event.business_connection_id,
            event.chat.id,
            event.message_ids,
        )

        owner_id = state["owner_id"]
        if owner_id is None:
            log.warning("OWNER_ID is not set; cannot send deletion report. Write /start to the bot in private chat.")
            return

        cached_items = [
            fetch_cached_message(conn, event.business_connection_id, event.chat.id, msg_id)
            for msg_id in event.message_ids
        ]
        report = format_deleted_report(cached_items)
        try:
            await bot.send_message(owner_id, report)
        except Exception:
            log.exception("Failed to send deletion report to OWNER_ID")

    log.info("Bot starting. DB: %s, profile: %s", DB_PATH, profile_url)
    if state["owner_id"] is None:
        log.warning(
            "OWNER_ID is not set. Bot will run but cannot send deletion reports until you write /start in private chat."
        )

    # Drop pending updates to avoid replaying stale deletions on first run.
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())
